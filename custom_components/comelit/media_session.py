from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from datetime import UTC, datetime, timedelta
import math
import re
from typing import Any, NamedTuple, Protocol

try:
    from .ring_shadow import RingShadowController, RingShadowHook, SHADOW_OWNER_MEDIA
except ImportError:
    RingShadowController = object
    SHADOW_OWNER_MEDIA = "on_demand_media"

    class RingShadowHook:
        def __init__(self, controller: object | None, owner: str) -> None:
            self._latched = True

        def note_state(self, state: str) -> None:
            return None

        def note_stop_reason(self, reason: str) -> None:
            return None

        def note_teardown(self, confirmed: bool) -> tuple[int, int] | None:
            return None

        def seal_episode(
            self, reason: str, handle: tuple[int, int] | None
        ) -> None:
            return None

        def note_listener_resume(self, resumed: bool) -> None:
            return None

# Literal boundary keys duplicated from latency_timeline.py rather than
# imported: this module is loaded standalone (no package context) by some
# existing tests, and it previously had zero intra-package imports. A
# CameraRequestLatencyTimeline.mark() call only needs the string value, not
# the constant object, so no import is required here.
_T02_LISTENER_PAUSE_REQUESTED = "T02_LISTENER_PAUSE_REQUESTED"
_T03_LISTENER_PAUSED_CONFIRMED = "T03_LISTENER_PAUSED_CONFIRMED"

MEDIA_SESSION_HARD_LIMIT_SECONDS = 600
MEDIA_START_RECOVERY_TIMEOUT_SECONDS = 20.0
MEDIA_TRANSPORT_WATCH_INTERVAL_SECONDS = 0.5
MEDIA_PHASE_INACTIVE = "inactive"
MEDIA_PHASE_STARTING = "starting"
MEDIA_PHASE_ACTIVE = "active"
MEDIA_PHASE_STOPPING = "stopping"
MEDIA_PHASE_ERROR = "error"
MEDIA_PHASES = (
    MEDIA_PHASE_INACTIVE,
    MEDIA_PHASE_STARTING,
    MEDIA_PHASE_ACTIVE,
    MEDIA_PHASE_STOPPING,
    MEDIA_PHASE_ERROR,
)

_MEDIA_START_STAGE_LISTENER_PAUSE = "listener_pause"
_MEDIA_START_STAGE_TRANSPORT_START = "transport_start"
_SAFE_FAILURE_TYPE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}$")
_SAFE_NATIVE_EXIT_ERROR_RE = re.compile(
    r"^media_native_(?:exit|exited_before_(?:offer|active)):-?[0-9]{1,10}$"
)
_SAFE_TYPED_TRANSPORT_ERROR_RE = re.compile(
    r"^(?:unexpected|media_native_reader_failed):[A-Za-z][A-Za-z0-9_]{0,63}$"
)
_SAFE_TRANSPORT_LAST_ERRORS = frozenset(
    {
        "media_active_timeout",
        "media_door_not_ready",
        "media_door_signal_failed",
        "media_local_sdp_not_ready",
        "media_native_binary_chmod_failed",
        "media_native_binary_missing",
        "media_native_binary_not_executable",
        "media_native_binary_sha256_mismatch",
        "media_native_binary_sha256_unreadable",
        "media_native_reader_missing",
        "media_native_reader_stopped",
        "media_native_reader_stuck_after_exit",
        "media_native_stdout_missing",
        "media_offer_timeout",
        "media_signaling_timeout",
        "local_sdp_ready_timeout",
        "media_transport_ended_before_active",
        "media_transport_ended_before_local_sdp",
        "media_transport_start_in_progress",
        "native_library_dir_missing",
        "oauth_reauth_required",
        "p80_rtp_forward_send=fail",
        "p80_rtp_forward_socket=fail",
        "p80_wrapper_profile_mismatch=true",
        "unsupported_media_panel",
        "unsupported_native_architecture",
        "video_recovery_shim_bind_failed",
        "vip_token_shape_invalid",
    }
)


class _MediaStartFailure(NamedTuple):
    """Bounded, privacy-safe evidence from the most recent failed start."""

    reason: str
    stage: str
    at: str
    transport_last_error: str | None
    transport_native_exit_code: int | None


def _safe_start_failure_reason(exc: BaseException) -> str:
    failure_type = type(exc).__name__
    if _SAFE_FAILURE_TYPE_RE.fullmatch(failure_type) is None:
        failure_type = "Exception"
    return f"start_failed:{failure_type}"


def _sanitize_transport_last_error(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        return "<redacted>"
    if value in _SAFE_TRANSPORT_LAST_ERRORS:
        return value
    if len(value) <= 96 and (
        _SAFE_NATIVE_EXIT_ERROR_RE.fullmatch(value)
        or _SAFE_TYPED_TRANSPORT_ERROR_RE.fullmatch(value)
    ):
        return value
    return "<redacted>"


def _sanitize_transport_native_exit_code(value: object) -> int | None:
    if type(value) is not int or not -(2**31) <= value < 2**31:
        return None
    return value


class ComelitMediaSessionError(RuntimeError):
    """The on-demand Comelit media lifecycle cannot complete safely."""


class ListenerController(Protocol):
    """Minimal listener lifecycle contract required by media."""

    @property
    def media_paused(self) -> bool: ...

    async def async_pause_for_media(self) -> None: ...

    async def async_resume_after_media(self) -> None: ...


class MediaTransport(Protocol):
    """Upstream media transport owned exclusively by the session manager."""

    @property
    def active(self) -> bool: ...

    async def async_start(self, panel: str) -> None: ...

    async def async_stop(self) -> None: ...


TaskFactory = Callable[
    [Coroutine[Any, Any, None], str],
    asyncio.Task[None],
]


def _consume_task_result(task: asyncio.Task[Any]) -> None:
    """Mark a detached task's exception as retrieved."""

    if task.cancelled():
        return
    task.exception()


def _default_task_factory(
    coro: Coroutine[Any, Any, None],
    name: str,
) -> asyncio.Task[None]:
    return asyncio.create_task(coro, name=name)


async def _await_shielded(task: asyncio.Task[Any]) -> asyncio.CancelledError | None:
    """Await a detached task even after the caller has been cancelled.

    ``asyncio.shield`` alone re-raises ``CancelledError`` in the caller while
    the child keeps running, so a cancelled startup would leave the recovery
    unfinished and the manager wedged in its transitional phase.  The caller
    of this helper has already decided that the child must finish; keep
    awaiting it and return the cancellation that was absorbed so the caller
    can re-raise it afterwards.
    """

    absorbed: asyncio.CancelledError | None = None
    while True:
        try:
            await asyncio.shield(task)
            return absorbed
        except asyncio.CancelledError as exc:
            if task.done():
                raise
            absorbed = exc
            continue


class ComelitMediaSessionManager:
    """Lease a bounded on-demand media session and join its teardown."""

    def __init__(
        self,
        listener: ListenerController,
        transport: MediaTransport,
        *,
        hard_limit_seconds: float = MEDIA_SESSION_HARD_LIMIT_SECONDS,
        transport_watch_interval_seconds: float = (
            MEDIA_TRANSPORT_WATCH_INTERVAL_SECONDS
        ),
        recovery_timeout_seconds: float = MEDIA_START_RECOVERY_TIMEOUT_SECONDS,
        task_factory: TaskFactory | None = None,
        ring_shadow: RingShadowController | None = None,
        diagnostic_status_notify: Callable[[], None] | None = None,
        requires_listener_pause: bool = True,
    ) -> None:
        if hard_limit_seconds <= 0:
            raise ValueError("hard_limit_seconds must be positive")
        if transport_watch_interval_seconds <= 0:
            raise ValueError("transport_watch_interval_seconds must be positive")
        if recovery_timeout_seconds <= 0:
            raise ValueError("recovery_timeout_seconds must be positive")

        self._listener = listener
        self._requires_listener_pause = requires_listener_pause
        self._transport = transport
        self._hard_limit_seconds = hard_limit_seconds
        self._transport_watch_interval_seconds = transport_watch_interval_seconds
        self._recovery_timeout_seconds = recovery_timeout_seconds
        self._task_factory = task_factory or _default_task_factory
        self._lock = asyncio.Lock()
        self._phase = MEDIA_PHASE_INACTIVE
        self._panel: str | None = None
        self._leases: dict[str, int] = {}
        self._started_at: datetime | None = None
        self._expires_at: datetime | None = None
        self._deadline_monotonic: float | None = None
        self._expiry_task: asyncio.Task[None] | None = None
        self._watchdog_task: asyncio.Task[None] | None = None
        self._last_error: str | None = None
        self._last_start_failure: _MediaStartFailure | None = None
        self._teardown_unconfirmed = False
        self._shutdown_requested = False
        self._stop_task: asyncio.Task[Any] | None = None
        self._resume_task: asyncio.Task[None] | None = None
        self._status_listeners: set[Callable[[], None]] = set()
        self._latency_timeline: Any | None = None
        self._shadow_hook = RingShadowHook(ring_shadow, SHADOW_OWNER_MEDIA)
        self._diagnostic_status_notify = diagnostic_status_notify

    @property
    def phase(self) -> str:
        # An admissible local recovery is an inactive local media lane, not a
        # claim that the old remote resource was released. Recheck on acquire.
        return MEDIA_PHASE_INACTIVE if self.preview_recovery_confirmed else self._phase

    @property
    def preview_recovery_confirmed(self) -> bool:
        return (
            self._phase == MEDIA_PHASE_ERROR and self._teardown_unconfirmed
            and not self._requires_listener_pause and not self._shutdown_requested
            and self._stop_task is None and not self._transport.active
            and all(task is None or task.done() for task in (
                self._expiry_task, self._watchdog_task, self._resume_task))
            and (getattr(self._transport, "preview_teardown_confirmed", False)
                 or getattr(self._transport, "preview_local_recovery_confirmed", False))
        )

    @property
    def call_recovery_admission_confirmed(self) -> bool:
        """Projected permit for a new explicit OPEN, not call termination."""
        return (
            not self._requires_listener_pause and not self._shutdown_requested
            and self.phase == MEDIA_PHASE_INACTIVE and not self._transport.active
            and self._stop_task is None
            and not getattr(self._listener, "attached_media_busy", False)
            and all(task is None or task.done() for task in (
                self._expiry_task, self._watchdog_task, self._resume_task))
            and (not self._leases or self.preview_recovery_confirmed)
            and getattr(self._transport, "call_recovery_admission_confirmed", False) is True
        )

    @property
    def panel(self) -> str | None:
        return self._panel

    @property
    def active(self) -> bool:
        return self._phase == MEDIA_PHASE_ACTIVE and self._transport.active

    @property
    def last_error(self) -> str | None:
        return self._last_error

    @property
    def last_start_failure(self) -> dict[str, object] | None:
        """Return a defensive copy of the most recent failed-start record."""
        if self._last_start_failure is None:
            return None
        return self._last_start_failure._asdict()

    @property
    def hard_limit_seconds(self) -> float:
        return self._hard_limit_seconds

    @property
    def remaining_seconds(self) -> int:
        deadline = self._deadline_monotonic
        if deadline is None or self._phase != MEDIA_PHASE_ACTIVE:
            return 0
        remaining = deadline - asyncio.get_running_loop().time()
        return max(0, math.ceil(remaining))

    def status(self) -> dict[str, object]:
        recovered = self.preview_recovery_confirmed
        return {
            "panel": None if recovered else self._panel,
            "phase": MEDIA_PHASE_INACTIVE if recovered else self._phase,
            "active": self.active,
            "started_at": self._started_at.isoformat() if self._started_at and not recovered else None,
            "expires_at": self._expires_at.isoformat() if self._expires_at and not recovered else None,
            "remaining_seconds": self.remaining_seconds,
            "leases": {} if recovered else dict(self._leases),
            "last_error": self._last_error,
            "last_start_failure": self.last_start_failure,
            "listener_paused": self._listener.media_paused,
        }

    def set_latency_timeline(self, timeline: Any | None) -> None:
        """Bind (or clear) the bounded diagnostic timeline for the next acquire only.

        Diagnostic-only: never read by any lifecycle/safety decision here.
        """
        self._latency_timeline = timeline

    def async_add_status_listener(self, callback: Callable[[], None]) -> Callable[[], None]:
        """Register an in-process entity status listener and return its remover."""
        self._status_listeners.add(callback)

        def remove() -> None:
            self._status_listeners.discard(callback)

        return remove

    def _notify_status(self) -> None:
        for callback in tuple(self._status_listeners):
            callback()

    def _notify_diagnostic_terminal(self) -> None:
        """Publish only terminal ledger changes, contained from lifecycle."""
        callback = self._diagnostic_status_notify
        if callback is None:
            return
        try:
            callback()
        except Exception:
            return

    def _set_phase(self, phase: str) -> None:
        if phase == self._phase:
            return
        self._phase = phase
        self._notify_status()

    async def async_acquire(
        self, *, panel: str, reason: str, expected_owner: object | None = None
    ) -> dict[str, object]:
        self._shadow_hook.note_state("media_session_start")
        if panel != "entrance":
            raise ComelitMediaSessionError("unsupported_media_panel")
        if not reason or len(reason) > 64:
            raise ComelitMediaSessionError("invalid_media_reason")

        # Cheap admission checks before any await that can block on the
        # listener supervisor lock; they are repeated under the media lock.
        if self._teardown_unconfirmed and self._requires_listener_pause:
            raise ComelitMediaSessionError("media_teardown_unconfirmed")
        if self._resume_task is not None and not self._resume_task.done():
            raise ComelitMediaSessionError("media_listener_recovery_busy")

        cancel_recovery = getattr(
            self._listener, "async_cancel_listener_recovery_for_media", None
        )
        if self._requires_listener_pause and callable(cancel_recovery):
            await cancel_recovery()

        async with self._lock:
            if expected_owner is not None and (
                self._phase != MEDIA_PHASE_ACTIVE
                or getattr(self._transport, "preview_owner", None) is not expected_owner
            ):
                raise ComelitMediaSessionError("media_session_state_mismatch")
            if self._shutdown_requested:
                raise ComelitMediaSessionError("media_shutdown_in_progress")
            if getattr(self._listener, "attached_media_busy", False):
                raise ComelitMediaSessionError("attached_inbound_media_busy")
            if (
                not self._requires_listener_pause and self._phase != MEDIA_PHASE_ACTIVE
                and getattr(self._transport, "call_active", False) is True
            ):
                # Preserve the existing HA camera attached-claim race path:
                # no fresh preview may compete with the newly attributed Ring.
                raise ComelitMediaSessionError("attached_inbound_media_busy")
            if (
                not self._requires_listener_pause and self._phase != MEDIA_PHASE_ACTIVE
                and getattr(self._transport, "call_recovery_required", False) is True
                and not self.call_recovery_admission_confirmed
            ):
                raise ComelitMediaSessionError("call_preview_admission_blocked")
            if self._teardown_unconfirmed:
                if not self.preview_recovery_confirmed:
                    raise ComelitMediaSessionError("media_teardown_unconfirmed")
                self._reset_inactive()
            if self._resume_task is not None and not self._resume_task.done():
                # A timed-out listener resume is still running; starting media
                # now would let it resume the listener next to an active
                # session (two upstream owners).
                raise ComelitMediaSessionError("media_listener_recovery_busy")

            if self._phase == MEDIA_PHASE_ACTIVE:
                if self._panel != panel or not self._transport.active:
                    raise ComelitMediaSessionError("media_session_state_mismatch")
                self._leases[reason] = self._leases.get(reason, 0) + 1
                self._notify_status()
                return self.status()

            if self._phase in {MEDIA_PHASE_STARTING, MEDIA_PHASE_STOPPING}:
                raise ComelitMediaSessionError("media_session_transition_busy")

            if (
                not self._requires_listener_pause
                and getattr(self._listener, "preview_transport_ready", None) is False
            ):
                raise ComelitMediaSessionError("listener_preview_not_ready")

            self._panel = panel
            self._leases = {reason: 1}
            self._last_error = None
            self._set_phase(MEDIA_PHASE_STARTING)

            timeline = self._latency_timeline
            start_stage = _MEDIA_START_STAGE_TRANSPORT_START
            start_ok = False
            transport_start_attempted = False
            try:
                if self._requires_listener_pause:
                    start_stage = _MEDIA_START_STAGE_LISTENER_PAUSE
                    if timeline is not None:
                        timeline.mark(
                            _T02_LISTENER_PAUSE_REQUESTED,
                            asyncio.get_running_loop().time(),
                        )
                    await self._listener.async_pause_for_media()
                    if not self._listener.media_paused:
                        raise ComelitMediaSessionError("listener_pause_not_confirmed")
                    if timeline is not None:
                        timeline.mark(
                            _T03_LISTENER_PAUSED_CONFIRMED,
                            asyncio.get_running_loop().time(),
                        )

                start_stage = _MEDIA_START_STAGE_TRANSPORT_START
                transport_start_attempted = True
                await self._transport.async_start(panel)
                if not self._transport.active:
                    raise ComelitMediaSessionError("media_start_not_confirmed")
                start_ok = True
            except asyncio.CancelledError as exc:
                # Cancellation during startup is delivered as BaseException, so
                # the generic handler below never sees it.  Recover before
                # unwinding: the transport must be stopped and the manager must
                # reach a terminal phase, otherwise the card gate stays closed
                # until HA restarts.
                self._teardown_unconfirmed = (
                    self._teardown_unconfirmed or transport_start_attempted
                )
                await self._async_abort_failed_start(exc, start_stage)
                raise
            except Exception as exc:
                self._teardown_unconfirmed = (
                    self._teardown_unconfirmed or transport_start_attempted
                )
                self._last_start_failure = _MediaStartFailure(
                    reason=_safe_start_failure_reason(exc),
                    stage=start_stage,
                    at=datetime.now(UTC).isoformat(),
                    transport_last_error=_sanitize_transport_last_error(
                        getattr(self._transport, "last_error", None)
                    ),
                    transport_native_exit_code=_sanitize_transport_native_exit_code(
                        getattr(self._transport, "last_native_exit_code", None)
                    ),
                )
                absorbed = await self._async_recover_start_failure(exc)
                if absorbed is not None:
                    # The recovery finished, but the caller was cancelled while
                    # waiting for it: propagate the cancellation, not a start
                    # error, so the WebSocket handler unwinds normally.
                    raise absorbed
                if not self._requires_listener_pause:
                    if str(exc) == "listener_preview_not_ready":
                        # This attempt never sent OPEN. Preserve any older
                        # uncertain ownership behind the recovery barrier.
                        raise ComelitMediaSessionError("listener_preview_not_ready") from exc
                    if self._teardown_unconfirmed:
                        raise ComelitMediaSessionError("media_teardown_unconfirmed") from exc
                    if str(exc) in {
                        "media_preview_owner_busy",
                        "attached_inbound_media_busy", "call_preview_admission_blocked",
                        "media_teardown_not_confirmed", "media_reservation_failed",
                        "media_preview_ended",
                    }:
                        raise ComelitMediaSessionError(str(exc)) from exc
                raise ComelitMediaSessionError(self._last_error or "media_start_failed") from exc
            except BaseException as exc:
                # Anything else (GeneratorExit, SystemExit, KeyboardInterrupt)
                # must not leave the manager in STARTING either.
                self._teardown_unconfirmed = (
                    self._teardown_unconfirmed or transport_start_attempted
                )
                await self._async_abort_failed_start(exc, start_stage)
                raise
            finally:
                if not start_ok and self._phase == MEDIA_PHASE_STARTING:
                    # Fail closed: a transitional phase must never survive the
                    # acquire call, even if an error handler was interrupted.
                    self._last_error = self._last_error or "media_start_aborted"
                    self._set_phase(MEDIA_PHASE_ERROR)

            now = datetime.now(UTC)
            self._started_at = now
            self._expires_at = now + timedelta(seconds=self._hard_limit_seconds)
            self._deadline_monotonic = (
                asyncio.get_running_loop().time() + self._hard_limit_seconds
            )
            self._set_phase(MEDIA_PHASE_ACTIVE)
            self._expiry_task = self._task_factory(
                self._async_expire_after_deadline(),
                "comelit media hard timeout",
            )
            self._watchdog_task = self._task_factory(
                self._async_watch_transport(),
                "comelit media transport watchdog",
            )
            for task in (self._expiry_task, self._watchdog_task):
                task.add_done_callback(self._preview_background_done)
            return self.status()

    def _preview_background_done(self, task: asyncio.Task[Any]) -> None:
        if (not self._requires_listener_pause and self._phase == MEDIA_PHASE_ERROR
                and task in (self._expiry_task, self._watchdog_task)):
            self._notify_status()

    async def async_release_preview_owner(self, *, reason: str, owner: object) -> dict[str, object]:
        return await self.async_release(reason=reason, expected_owner=owner)

    async def async_release(self, *, reason: str, expected_owner: object | None = None) -> dict[str, object]:
        self._shadow_hook.note_state("media_session_stop")
        async with self._lock:
            if expected_owner is not None and getattr(self._transport, "preview_owner", None) is not expected_owner:
                return self.status()
            count = self._leases.get(reason, 0)
            if count <= 1:
                self._leases.pop(reason, None)
            else:
                self._leases[reason] = count - 1

            if self._phase == MEDIA_PHASE_ACTIVE and not self._leases:
                await self._async_stop_locked("last_lease_released")
            else:
                self._notify_status()
            return self.status()

    async def async_force_stop(self, *, reason: str) -> dict[str, object]:
        if not reason or len(reason) > 64:
            raise ComelitMediaSessionError("invalid_stop_reason")
        async with self._lock:
            self._leases.clear()
            await self._async_stop_locked(reason)
            return self.status()

    async def async_shutdown(self) -> None:
        """Tear media down for config-entry unload without restarting listener."""
        self._shutdown_requested = True
        try:
            await self._async_shutdown()
        except BaseException:
            self._shutdown_requested = False
            self._notify_status()
            raise

    async def _async_shutdown(self) -> None:
        self._shadow_hook.note_stop_reason("shutdown")
        prepare_listener_shutdown = getattr(
            self._listener, "async_prepare_for_shutdown", None
        )
        # Unified preview needs its existing helper to receive RELEASE/CLOSE.
        if self._requires_listener_pause and callable(prepare_listener_shutdown):
            # This must happen before taking the media lock.  A concurrent
            # release may own that lock while awaiting bounded listener
            # recovery; publishing shutdown first makes it stop admitting new
            # cloud/listener attempts and lets the release complete promptly.
            await prepare_listener_shutdown()
        async with self._lock:
            self._leases.clear()
            expiry_task = self._expiry_task
            watchdog_task = self._watchdog_task
            # Clear each reference only after its task is confirmed cancelled
            # and finished, so a failed unload can still join it next time.
            await self._cancel_background_task(expiry_task)
            self._forget_background_task("_expiry_task", expiry_task)
            await self._cancel_background_task(watchdog_task)
            self._forget_background_task("_watchdog_task", watchdog_task)

            if self._phase != MEDIA_PHASE_INACTIVE:
                self._set_phase(MEDIA_PHASE_STOPPING)
            # A stop left running by a recovery timeout still owns native and
            # shim resources; unload must not report success while it runs.
            await self._await_pending_stop()
            resume_task = self._resume_task
            if resume_task is not None and not resume_task.done():
                # A resume left running by a recovery timeout may still touch
                # the supervisor; unload must not report success while it runs.
                try:
                    await asyncio.wait_for(
                        asyncio.shield(resume_task),
                        timeout=self._recovery_timeout_seconds,
                    )
                except TimeoutError as exc:
                    self._teardown_unconfirmed = True
                    self._last_error = "shutdown_listener_recovery_in_flight"
                    self._set_phase(MEDIA_PHASE_ERROR)
                    self._notify_diagnostic_terminal()
                    raise ComelitMediaSessionError(
                        "media_listener_recovery_busy"
                    ) from exc
            try:
                await self._transport.async_stop()
                if self._transport.active:
                    raise ComelitMediaSessionError("media_stop_not_confirmed")
            except Exception as exc:
                # Unload keeps its pre-change contract: a teardown that cannot
                # be confirmed fails the unload instead of being reported as a
                # success, so reload cannot create a competing owner.
                self._teardown_unconfirmed = True
                self._last_error = f"shutdown_teardown_failed:{type(exc).__name__}"
                teardown_handle = self._shadow_hook.note_teardown(False)
                self._set_phase(MEDIA_PHASE_ERROR)
                self._shadow_hook.seal_episode(
                    "teardown_failed", teardown_handle
                )
                self._notify_diagnostic_terminal()
                raise
            self._shadow_hook.note_teardown(True)
            self._reset_inactive()

    async def _async_expire_after_deadline(self) -> None:
        try:
            deadline = self._deadline_monotonic
            if deadline is None:
                return
            delay = max(0.0, deadline - asyncio.get_running_loop().time())
            await asyncio.sleep(delay)
            await self.async_force_stop(reason="hard_timeout")
        except asyncio.CancelledError:
            raise

    async def _async_watch_transport(self) -> None:
        """Restore the listener promptly when the native media process is gone."""
        try:
            while True:
                await asyncio.sleep(self._transport_watch_interval_seconds)
                async with self._lock:
                    if self._phase != MEDIA_PHASE_ACTIVE:
                        return
                    if self._transport.active:
                        continue

                    # Readiness can disappear before terminal evidence.
                    # Run the transport's teardown before clearing the lease.
                    self._leases.clear()
                    self._last_error = "transport_ended"
                    await self._async_stop_locked("transport_ended")
                    return
        except asyncio.CancelledError:
            raise

    async def _async_recover_start_failure(
        self,
        exc: BaseException,
    ) -> asyncio.CancelledError | None:
        """Run failed-start recovery to completion, surviving caller cancellation."""

        recovery_coro = self._recover_failed_start(exc)
        try:
            recovery = self._task_factory(
                recovery_coro,
                "comelit media failed-start recovery",
            )
        except BaseException:
            recovery_coro.close()
            raise
        try:
            return await _await_shielded(recovery)
        except Exception:
            self._last_error = self._last_error or "media_start_aborted"
            self._set_phase(MEDIA_PHASE_ERROR)
            return None

    async def _async_abort_failed_start(
        self,
        exc: BaseException,
        stage: str,
    ) -> None:
        """Recover a startup that was cancelled or aborted by a BaseException.

        The recovery runs in its own task and is awaited to completion even
        though the caller is already being cancelled; otherwise the manager
        would stay in ``STARTING`` and the UI gate would never reopen.
        """

        self._last_start_failure = _MediaStartFailure(
            reason=_safe_start_failure_reason(exc),
            stage=stage,
            at=datetime.now(UTC).isoformat(),
            transport_last_error=_sanitize_transport_last_error(
                getattr(self._transport, "last_error", None)
            ),
            transport_native_exit_code=_sanitize_transport_native_exit_code(
                getattr(self._transport, "last_native_exit_code", None)
            ),
        )
        recovery_coro = self._recover_failed_start(exc)
        try:
            recovery = self._task_factory(
                recovery_coro,
                "comelit media aborted-start recovery",
            )
        except BaseException:
            recovery_coro.close()
            raise
        try:
            await _await_shielded(recovery)
        except asyncio.CancelledError:
            if recovery.done():
                raise
        except Exception:
            self._set_phase(MEDIA_PHASE_ERROR)
        finally:
            if self._phase == MEDIA_PHASE_STARTING:
                # Fail closed: never leave a transitional phase behind, and
                # never claim a release that was not confirmed.
                self._last_error = self._last_error or "media_start_aborted"
                self._set_phase(MEDIA_PHASE_ERROR)

    async def _recover_failed_start(self, exc: BaseException) -> None:
        self._last_error = f"start_failed:{type(exc).__name__}"
        self._shadow_hook.note_stop_reason("start_failed")

        # active=False only means native media is no longer producing RTP.
        # The transport background task may still be reaping the child,
        # stopping the recovery shim, and removing temporary SDP/credentials.
        # async_stop() is idempotent and must finish even after native exit.
        def _finish_stop(task: asyncio.Task[Any]) -> None:
            _consume_task_result(task)
            if self._stop_task is not task:
                # A newer recovery owns the guard now; a late stop from an
                # older one must not clear it.
                return
            self._stop_task = None
            if not self._requires_listener_pause:
                # In unified preview, project the exact transport proof even
                # if the original start recovery already timed out.
                if self._phase == MEDIA_PHASE_ERROR:
                    self._notify_status()
                return
            if task.cancelled() or task.exception() is not None:
                return
            if not self._transport.active:
                self._teardown_unconfirmed = False

        stop_task = self._stop_task
        if stop_task is None or stop_task.done():
            stop_task = asyncio.create_task(self._transport.async_stop())
            self._stop_task = stop_task
            stop_task.add_done_callback(_finish_stop)

        # Until this stop returns cleanly the upstream owner is unconfirmed:
        # a later acquire must not start a second one, even if this recovery
        # is itself cancelled.
        done, _ = await asyncio.wait(
            {stop_task}, timeout=self._recovery_timeout_seconds
        )
        try:
            if stop_task not in done:
                raise TimeoutError
            stop_task.result()
            if self._transport.active:
                raise ComelitMediaSessionError("media_stop_not_confirmed")
        except TimeoutError:
            # The stop keeps running detached; releasing the listener now could
            # create a second upstream owner, so stay failed closed.
            teardown_handle = self._shadow_hook.note_teardown(False)
            self._last_error = "start_cleanup_timeout"
            self._teardown_unconfirmed = True
            self._set_phase(MEDIA_PHASE_ERROR)
            self._shadow_hook.seal_episode("teardown_failed", teardown_handle)
            self._notify_diagnostic_terminal()
            return
        except Exception as stop_exc:
            teardown_handle = self._shadow_hook.note_teardown(False)
            self._last_error = f"start_cleanup_failed:{type(stop_exc).__name__}"
            self._teardown_unconfirmed = True
            self._set_phase(MEDIA_PHASE_ERROR)
            self._shadow_hook.seal_episode("teardown_failed", teardown_handle)
            self._notify_diagnostic_terminal()
            return
        self._shadow_hook.note_teardown(True)
        self._teardown_unconfirmed = False

        if not self._requires_listener_pause:
            self._reset_inactive()
            self._notify_diagnostic_terminal()
            return

        resume_task = asyncio.create_task(self._listener.async_resume_after_media())
        self._resume_task = resume_task

        def _finish_resume(task: asyncio.Task[Any]) -> None:
            _consume_task_result(task)
            if self._resume_task is task:
                self._resume_task = None

        resume_task.add_done_callback(_finish_resume)
        done, _ = await asyncio.wait(
            {resume_task}, timeout=self._recovery_timeout_seconds
        )
        try:
            if resume_task not in done:
                raise TimeoutError
            resume_task.result()
        except TimeoutError:
            self._shadow_hook.note_listener_resume(False)
            self._last_error = "listener_restore_timeout"
            self._set_phase(MEDIA_PHASE_ERROR)
            self._notify_diagnostic_terminal()
            return
        except Exception as resume_exc:
            self._shadow_hook.note_listener_resume(False)
            self._last_error = f"listener_restore_failed:{type(resume_exc).__name__}"
            self._set_phase(MEDIA_PHASE_ERROR)
            self._notify_diagnostic_terminal()
            return

        self._shadow_hook.note_listener_resume(True)

        self._reset_inactive()
        self._notify_diagnostic_terminal()

    async def _await_pending_stop(self) -> None:
        """Wait for a stop left running by a recovery timeout.

        Both unload and a later release must observe the same teardown: a
        second stop that returns earlier would clear the guard while the first
        one can still touch the transport.
        """

        pending = self._stop_task
        if pending is None or pending.done():
            return
        try:
            await asyncio.wait_for(
                asyncio.shield(pending),
                timeout=self._recovery_timeout_seconds,
            )
        except TimeoutError as exc:
            self._teardown_unconfirmed = True
            self._last_error = "teardown_in_flight"
            self._set_phase(MEDIA_PHASE_ERROR)
            self._notify_diagnostic_terminal()
            raise ComelitMediaSessionError("media_teardown_in_flight") from exc

    def _forget_background_task(
        self,
        attribute: str,
        task: asyncio.Task[Any] | None,
    ) -> None:
        """Drop a background-task reference only once it cannot run again."""

        if task is None or getattr(self, attribute) is not task:
            return
        if task is asyncio.current_task() or not task.done():
            # Self-cancel: the task is still executing this release; keep it
            # tracked until it finishes.
            return
        setattr(self, attribute, None)

    async def _cancel_background_task(
        self,
        task: asyncio.Task[None] | None,
    ) -> None:
        current_task = asyncio.current_task()
        if task is None or task is current_task:
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    async def _async_stop_locked(self, reason: str) -> None:
        # Diagnostic sink only. No lifecycle branch consults ring-episode data.
        self._shadow_hook.note_stop_reason(reason)
        if self._phase == MEDIA_PHASE_INACTIVE:
            if self._requires_listener_pause and self._listener.media_paused:
                try:
                    await self._listener.async_resume_after_media()
                except Exception:
                    self._shadow_hook.note_listener_resume(False)
                    self._notify_diagnostic_terminal()
                    raise
                self._shadow_hook.note_listener_resume(True)
                self._notify_diagnostic_terminal()
            return

        self._set_phase(MEDIA_PHASE_STOPPING)
        expiry_task = self._expiry_task
        watchdog_task = self._watchdog_task
        # Clear each reference only after its task is confirmed cancelled, so a
        # failed or cancelled release can still join it on the next attempt.
        await self._cancel_background_task(expiry_task)
        self._forget_background_task("_expiry_task", expiry_task)
        await self._cancel_background_task(watchdog_task)
        self._forget_background_task("_watchdog_task", watchdog_task)

        # A stop still running from an earlier recovery owns the transport:
        # join it first, otherwise a quicker second stop would clear the guard
        # while the first one can still touch the session.
        await self._await_pending_stop()
        try:
            # A dead native child is not proof that its owner task and local
            # cleanup finished. Always join the transport before allowing a
            # listener resume, including on unexpected native exits.
            await self._transport.async_stop()
            if self._transport.active:
                raise ComelitMediaSessionError("media_stop_not_confirmed")
        except asyncio.CancelledError:
            self._teardown_unconfirmed = True
            self._last_error = "teardown_cancelled"
            self._set_phase(MEDIA_PHASE_ERROR)
            raise
        except Exception as exc:
            # Fail closed: if upstream media teardown is not confirmed, do not
            # restart the persistent listener and create two concurrent Comelit
            # sessions. Manual recovery can inspect the error state instead.
            self._teardown_unconfirmed = True
            self._last_error = f"teardown_failed:{type(exc).__name__}"
            teardown_handle = self._shadow_hook.note_teardown(False)
            self._set_phase(MEDIA_PHASE_ERROR)
            self._shadow_hook.seal_episode("teardown_failed", teardown_handle)
            self._notify_diagnostic_terminal()
            return

        self._shadow_hook.note_teardown(True)

        if not self._requires_listener_pause:
            self._reset_inactive()
            self._notify_diagnostic_terminal()
            return

        confirm_release = getattr(
            self._listener, "async_confirm_media_owner_released", None
        )
        if callable(confirm_release):
            await confirm_release(
                phase=self._phase,
                transport_active=self._transport.active,
                leases_empty=not self._leases,
                teardown_confirmed=True,
            )

        try:
            await self._listener.async_resume_after_media()
        except Exception as exc:
            self._shadow_hook.note_listener_resume(False)
            self._last_error = f"listener_restore_failed:{type(exc).__name__}"
            self._set_phase(MEDIA_PHASE_ERROR)
            self._notify_diagnostic_terminal()
            return

        self._shadow_hook.note_listener_resume(True)

        self._reset_inactive()
        self._notify_diagnostic_terminal()

    def _reset_inactive(self) -> None:
        self._panel = None
        self._leases.clear()
        self._started_at = None
        self._expires_at = None
        self._deadline_monotonic = None
        self._forget_background_task("_expiry_task", self._expiry_task)
        self._forget_background_task("_watchdog_task", self._watchdog_task)
        self._last_error = None
        self._teardown_unconfirmed = False
        self._set_phase(MEDIA_PHASE_INACTIVE)
