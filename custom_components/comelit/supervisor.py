from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime
import logging
import time

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import DOOR_ENTRANCE, DOOR_GATE, LISTENER_CYCLE_SECONDS
from .media_transport import ComelitEntranceMediaTransport
from .ring_shadow import (
    RingShadowController,
    RingShadowHook,
    SHADOW_OWNER_LISTENER,
    SHADOW_OWNER_MEDIA,
)
from .runtime import ComelitRingRuntime

_LOGGER = logging.getLogger(__name__)

RECONNECT_INITIAL_DELAY_SECONDS = 5
RECONNECT_MAX_DELAY_SECONDS = 300
RECONNECT_NORMAL_DELAY_SECONDS = 1
POLL_INTERVAL_SECONDS = 1
DOOR_LIFECYCLE_LOCK_TIMEOUT_SECONDS = 0.5
MEDIA_RELEASE_RECOVERY_MAX_ATTEMPTS = 3
MEDIA_RELEASE_RECOVERY_DEADLINE_SECONDS = 90
MEDIA_RELEASE_SAFE_STOP_DEADLINE_SECONDS = 20

LISTENER_STATE_STARTING = "starting"
LISTENER_STATE_READY = "ready"
LISTENER_STATE_RECONNECTING = "reconnecting"
LISTENER_STATE_PAUSED_MEDIA = "paused_media"
LISTENER_STATE_STOPPED = "stopped"
LISTENER_STATE_ERROR = "error"
ATTACHED_STOP_RECOVERY_ERROR = "attached_stop_recovery_failed"
_ATTACHED_STOP_FAILURE_STAGES = frozenset(
    {
        "NONE",
        "SIGNAL",
        "STALE_CALL",
        "QUEUE",
        "WRITE",
        "FLUSH_TIMEOUT",
        "DISPOSE",
        "REMOTE_RACE",
        "OTHER",
    }
)
LISTENER_STATES = (
    LISTENER_STATE_STARTING,
    LISTENER_STATE_READY,
    LISTENER_STATE_RECONNECTING,
    LISTENER_STATE_PAUSED_MEDIA,
    LISTENER_STATE_STOPPED,
    LISTENER_STATE_ERROR,
)


class ComelitRuntimeSupervisor:
    """Keep the direct Comelit listener alive inside Home Assistant.

    Reconnects only the passive Ring/P2P session. It never invokes a Door
    action and therefore cannot retry an actuation attempt.

    The media lifecycle may acquire an exclusive pause. While that pause is
    held, the persistent native listener is fully stopped and automatic
    reconnect is disabled. The listener is restarted only after media teardown
    is confirmed by the media-session owner.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        runtime: ComelitRingRuntime,
        *,
        entry: ConfigEntry,
        ring_shadow: RingShadowController | None = None,
    ) -> None:
        self._hass = hass
        self._entry = entry
        self._runtime = runtime
        self._task: asyncio.Task[None] | None = None
        self._stopping = False
        self._shutdown_requested = False
        self._media_paused = False
        self._lifecycle_lock = asyncio.Lock()
        self._reconnect_count = 0
        self._consecutive_failures = 0
        self._reconnect_delay_seconds = 0
        self._state = LISTENER_STATE_STOPPED
        self._last_ready: datetime | None = None
        self._status_listeners: set[Callable[[], None]] = set()
        self._attached_stop_recovery_required = False
        self._last_attached_stop_recovery_error: str | None = None
        self._last_attached_stop_failure_stage: str | None = None
        self._media_release_proven = False
        self._recovery_task: asyncio.Task[object] | None = None
        self._recovery_attempts = 0
        self._recovery_deadline: float | None = None
        self._recovery_last_reason: str | None = None
        # Read-only diagnostics source.  Lifecycle code must never consult it.
        self._ring_shadow = ring_shadow
        self._shadow_hook = RingShadowHook(ring_shadow, SHADOW_OWNER_LISTENER)

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    @property
    def media_paused(self) -> bool:
        return self._media_paused

    @property
    def listener_dispatch_ready(self) -> bool:
        return (
            self._state == LISTENER_STATE_READY
            and self._runtime.running
            and self._runtime.listener_ready
        )

    @property
    def preview_transport_ready(self) -> bool:
        return (
            self.listener_dispatch_ready and not self._stopping
            and not self._shutdown_requested and not self._media_paused
            and getattr(self._runtime, "preview_transport_ready", False)
        )

    @property
    def attached_media_busy(self) -> bool:
        return self._runtime.attached_media_busy

    @property
    def reconnect_count(self) -> int:
        return self._reconnect_count

    @property
    def state(self) -> str:
        return self._state

    def status(self) -> dict[str, object]:
        runtime_status = self._runtime.status()
        runtime_stop_failure_stage = runtime_status.get(
            "last_attached_stop_failure_stage"
        )
        if (
            isinstance(runtime_stop_failure_stage, str)
            and runtime_stop_failure_stage in _ATTACHED_STOP_FAILURE_STAGES
        ):
            last_attached_stop_failure_stage = runtime_stop_failure_stage
        else:
            last_attached_stop_failure_stage = self._last_attached_stop_failure_stage
        deadline = self._recovery_deadline
        deadline_seconds = (
            max(
                0,
                min(
                    MEDIA_RELEASE_RECOVERY_DEADLINE_SECONDS,
                    int(deadline - time.monotonic()),
                ),
            )
            if deadline is not None
            else 0
        )
        return {
            "state": self._state,
            "supervisor_running": self.running,
            "runtime_running": bool(runtime_status.get("running")),
            "listener_ready": bool(runtime_status.get("listener_ready")),
            "preview_transport_ready": self.preview_transport_ready,
            "attached_media_busy": bool(
                runtime_status.get("attached_media_busy")
            ),
            "media_paused": self._media_paused,
            "reconnect_count": self._reconnect_count,
            "consecutive_failures": self._consecutive_failures,
            "reconnect_delay_seconds": self._reconnect_delay_seconds,
            "last_ready": self._last_ready.isoformat() if self._last_ready else None,
            "last_error": runtime_status.get("last_error"),
            "last_native_exit_code": runtime_status.get("last_native_exit_code"),
            "last_native_failure_markers": runtime_status.get(
                "last_native_failure_markers"
            ),
            "native_exit_context": runtime_status.get("native_exit_context"),
            "native_exit_classification": runtime_status.get(
                "native_exit_classification"
            ),
            "media_diagnostics": runtime_status.get("media_diagnostics"),
            "last_attached_stop_failure_stage": last_attached_stop_failure_stage,
            "attached_stop_recovery_required": (
                self._attached_stop_recovery_required
            ),
            "last_attached_stop_recovery_error": (
                self._last_attached_stop_recovery_error
            ),
            "recovery_pending": (
                self._recovery_task is not None
                and not self._recovery_task.done()
            ),
            "recovery_attempts": self._recovery_attempts,
            "recovery_deadline_seconds": deadline_seconds,
            "recovery_last_reason": self._recovery_last_reason,
            "cycle_duration_seconds": LISTENER_CYCLE_SECONDS,
            "ring_episode": self._ring_episode_status(),
        }

    def _ring_episode_status(self) -> dict[str, object] | None:
        """Return a bounded allowlisted projection of the last sealed episode."""
        controller = self._ring_shadow
        if controller is None:
            return None
        try:
            # ``snapshot()`` intentionally does not contain ring_episode.  The
            # HA readback must use the sanitized public diagnostics view.
            view = controller.snapshot_view()
            source = view.get("ring_episode")
            if not isinstance(source, dict):
                return None
            episodes = source.get("episodes")
            latest = None
            if isinstance(episodes, (list, tuple)):
                latest = next(
                    (
                        episode
                        for episode in reversed(episodes)
                        if isinstance(episode, dict)
                        and episode.get("sealed") is True
                    ),
                    None,
                )
            if not isinstance(latest, dict):
                return None
            episode_keys = (
                "episode_id",
                "generation",
                "opened_offset_ms",
                "sealed_offset_ms",
                "seal_reason",
                "ring_observed_offset_ms",
                "second_001a_response",
                "ack_classification",
                "refresh_fail_closed",
                "last_video_rtp_packets",
                "video_progress_after_ring",
                "native_exit_code",
                "stop_reason",
                "teardown_confirmed",
                "listener_resumed",
                "sealed",
            )
            accounting_source = source.get("accounting")
            accounting_keys = (
                "episodes_seen_total",
                "episodes_evicted",
                "events_seen_total",
                "events_evicted",
                "dropped_invalid",
                "unattributed",
            )
            accounting = (
                {
                    key: accounting_source.get(key)
                    for key in accounting_keys
                    if key in accounting_source
                }
                if isinstance(accounting_source, dict)
                else {}
            )
            events = source.get("latest_sealed_events")
            episode_id = latest.get("episode_id")
            event_keys = ("seq", "kind", "value", "offset_ms")
            projected_events = tuple(
                {
                    key: event.get(key)
                    for key in event_keys
                    if key in event
                }
                for event in (
                    events if isinstance(events, (list, tuple)) else ()
                )
                if isinstance(event, dict)
                and event.get("episode_id") == episode_id
            )
            last_event = projected_events[-1] if projected_events else None
            projected_episode = {
                key: latest.get(key) for key in episode_keys
            }
            projected_episode.update(
                {
                    "owner_kind": SHADOW_OWNER_MEDIA,
                    "ring_marker": (
                        "CALL_INIT"
                        if latest.get("ring_observed_offset_ms") is not None
                        else None
                    ),
                    "last_event_seq": (
                        last_event.get("seq")
                        if isinstance(last_event, dict)
                        else None
                    ),
                    "last_event_offset_ms": (
                        last_event.get("offset_ms")
                        if isinstance(last_event, dict)
                        else None
                    ),
                }
            )
            return {
                "episodes": (projected_episode,),
                "events": projected_events,
                "active_episode_id": source.get("active_episode_id"),
                "active_generation": source.get("active_generation"),
                "accounting": accounting,
                "production_effect": False,
                "protocol_write_performed": False,
                "call_identity_claimed": False,
            }
        except Exception:
            return None

    def async_add_status_listener(
        self, callback: Callable[[], None], *, include_runtime: bool = False,
    ) -> Callable[[], None]:
        """Register an in-process HA status listener and return its remover."""
        self._status_listeners.add(callback)
        remove_runtime = (
            self._runtime.async_add_status_listener(callback) if include_runtime else None
        )

        def remove() -> None:
            self._status_listeners.discard(callback)
            if remove_runtime is not None:
                remove_runtime()

        return remove

    def _notify_status(self) -> None:
        for callback in tuple(self._status_listeners):
            callback()

    def notify_diagnostic_status(self) -> None:
        """Publish a diagnostics-only change without changing listener state."""
        self._notify_status()

    def _set_state(self, state: str) -> None:
        if state == LISTENER_STATE_READY:
            self._consecutive_failures = 0
            self._reconnect_delay_seconds = 0
        if state == self._state:
            return
        self._state = state
        if state == LISTENER_STATE_READY:
            self._last_ready = datetime.now(UTC)
        self._notify_status()

    def _capture_attached_stop_failure_stage(self) -> None:
        """Retain the bounded native stop-failure cause across runtime recycle."""
        value = self._runtime.status().get("last_attached_stop_failure_stage")
        if isinstance(value, str) and value in _ATTACHED_STOP_FAILURE_STAGES:
            self._last_attached_stop_failure_stage = value

    def _raise_if_attached_stop_recovery_blocked(self) -> None:
        if not self._attached_stop_recovery_required:
            return
        self._set_state(LISTENER_STATE_ERROR)
        raise RuntimeError(ATTACHED_STOP_RECOVERY_ERROR)

    async def _async_acquire_door_lifecycle_lock(self, door: str) -> None:
        """Acquire the shared connection-owner lock or fail the one-shot request."""
        try:
            await asyncio.wait_for(
                self._lifecycle_lock.acquire(),
                timeout=DOOR_LIFECYCLE_LOCK_TIMEOUT_SECONDS,
            )
        except TimeoutError as exc:
            _LOGGER.warning(
                "DOOR_DISPATCH_REJECT_REASON=LIFECYCLE_BUSY door=%s",
                door,
            )
            raise RuntimeError("lifecycle_busy") from exc
        _LOGGER.warning("DOOR_LIFECYCLE_LOCK_ACQUIRED door=%s", door)

    async def async_start(self) -> None:
        async with self._lifecycle_lock:
            if self.running or self._media_paused:
                return
            self._raise_if_attached_stop_recovery_blocked()
            self._shutdown_requested = False
            await self._async_start_locked()

    async def _async_start_locked(self) -> None:
        if self.running or self._media_paused or self._shutdown_requested:
            return

        self._stopping = False
        self._set_state(LISTENER_STATE_STARTING)
        self._shadow_hook.note_state("supervisor_spawn")
        await self._runtime.async_start()
        self._task = self._entry.async_create_background_task(
            self._hass,
            self._async_run(),
            "comelit runtime supervisor",
        )

    async def async_stop(self) -> None:
        """Stop the listener for config-entry unload/shutdown."""
        async with self._lifecycle_lock:
            self._shutdown_requested = True
            self._media_release_proven = False
            self._recovery_deadline = None
            self._recovery_last_reason = "shutdown"
            self._media_paused = False
            await self._async_stop_locked(LISTENER_STATE_STOPPED)

    async def async_prepare_for_shutdown(self) -> None:
        """Stop listener admission before another owner waits on its lock.

        Config-entry unload tears the media manager down before its supervisor.
        A media release can be awaiting listener recovery while it still owns
        the media lock, so shutdown must become visible to that recovery before
        the media manager attempts to acquire the lock.
        """
        async with self._lifecycle_lock:
            self._shutdown_requested = True
            self._media_release_proven = False
            self._recovery_last_reason = "shutdown"
            self._recovery_deadline = None
            await self._async_stop_locked(LISTENER_STATE_STOPPED)
            self._notify_status()

    async def async_pause_for_media(self) -> None:
        """Acquire the exclusive listener pause required by media bootstrap."""
        async with self._lifecycle_lock:
            self._raise_if_attached_stop_recovery_blocked()
            if self._shutdown_requested:
                raise RuntimeError("listener_shutdown_in_progress")
            if self._media_paused:
                return

            self._media_release_proven = False

            self._shadow_hook.note_state("supervisor_pause")
            self._media_paused = True
            try:
                await self._async_stop_locked(LISTENER_STATE_PAUSED_MEDIA)
            except Exception:
                self._media_paused = False
                self._set_state(LISTENER_STATE_ERROR)
                raise

            if self._runtime.running or self._runtime.listener_ready:
                self._media_paused = False
                self._set_state(LISTENER_STATE_ERROR)
                raise RuntimeError("listener_pause_not_confirmed")

    async def async_open_entrance_door(
        self,
        media_transport: ComelitEntranceMediaTransport | None,
        *,
        event_id: str | None = None,
    ) -> dict[str, object]:
        """Open Entrance through the current exclusive connection owner."""
        _LOGGER.warning("DOOR_DISPATCH_REQUESTED door=%s", DOOR_ENTRANCE)
        # Preserve the caller's connection/preview intent across this outer
        # lifecycle await as well as the runtime's inner one-shot lock.
        media_paused_at_entry = self._media_paused
        capture = getattr(self._runtime, "capture_entrance_door_intent", None)
        preview_intent = capture() if callable(capture) and not media_paused_at_entry else None
        await self._async_acquire_door_lifecycle_lock(DOOR_ENTRANCE)
        try:
            if self._attached_stop_recovery_required:
                _LOGGER.warning(
                    "DOOR_DISPATCH_REJECT_REASON=RECOVERY_BLOCKED door=%s",
                    DOOR_ENTRANCE,
                )
                self._raise_if_attached_stop_recovery_blocked()
            if self._media_paused != media_paused_at_entry:
                _LOGGER.warning("DOOR_DISPATCH_REJECT_REASON=MEDIA_NOT_READY door=%s", DOOR_ENTRANCE)
                raise RuntimeError("media_door_not_ready")
            if self._media_paused:
                if media_transport is None or not media_transport.active:
                    _LOGGER.warning(
                        "DOOR_DISPATCH_REJECT_REASON=MEDIA_NOT_READY door=%s",
                        DOOR_ENTRANCE,
                    )
                    raise RuntimeError("media_door_not_ready")
                _LOGGER.warning(
                    "DOOR_DISPATCH_OWNER=ON_DEMAND_MEDIA door=%s",
                    DOOR_ENTRANCE,
                )
                return await media_transport.async_open_door(event_id=event_id)
            if not self.listener_dispatch_ready:
                _LOGGER.warning(
                    "DOOR_DISPATCH_REJECT_REASON=LISTENER_NOT_READY door=%s",
                    DOOR_ENTRANCE,
                )
                raise RuntimeError("listener_not_ready")
            _LOGGER.warning("DOOR_DISPATCH_OWNER=LISTENER door=%s", DOOR_ENTRANCE)
            if preview_intent is not None:
                return await self._runtime.async_open_door(
                    DOOR_ENTRANCE, event_id=event_id, preview_intent=preview_intent
                )
            return await self._runtime.async_open_door(DOOR_ENTRANCE, event_id=event_id)
        finally:
            self._lifecycle_lock.release()

    async def async_open_gate_door(
        self,
        *,
        event_id: str | None = None,
    ) -> dict[str, object]:
        """Open Gate only when the persistent listener owns the connection."""
        _LOGGER.warning("DOOR_DISPATCH_REQUESTED door=%s", DOOR_GATE)
        await self._async_acquire_door_lifecycle_lock(DOOR_GATE)
        try:
            if self._attached_stop_recovery_required:
                _LOGGER.warning(
                    "DOOR_DISPATCH_REJECT_REASON=RECOVERY_BLOCKED door=%s",
                    DOOR_GATE,
                )
                self._raise_if_attached_stop_recovery_blocked()
            if self._media_paused:
                _LOGGER.warning(
                    "DOOR_DISPATCH_REJECT_REASON=MEDIA_NOT_READY door=%s",
                    DOOR_GATE,
                )
                raise RuntimeError("media_owns_connection")
            if not self.listener_dispatch_ready:
                _LOGGER.warning(
                    "DOOR_DISPATCH_REJECT_REASON=LISTENER_NOT_READY door=%s",
                    DOOR_GATE,
                )
                raise RuntimeError("listener_not_ready")
            _LOGGER.warning("DOOR_DISPATCH_OWNER=LISTENER door=%s", DOOR_GATE)
            return await self._runtime.async_open_door(DOOR_GATE, event_id=event_id)
        finally:
            self._lifecycle_lock.release()

    async def async_recover_attached_media_stop_failure(self) -> None:
        """Recycle the listener after attached media stop was not confirmed."""
        async with self._lifecycle_lock:
            self._attached_stop_recovery_required = True
            self._last_attached_stop_recovery_error = None
            self._capture_attached_stop_failure_stage()
            self._set_state(LISTENER_STATE_ERROR)
            self._notify_status()

            try:
                await self._async_stop_locked(LISTENER_STATE_ERROR)
            except Exception as exc:
                self._last_attached_stop_recovery_error = (
                    "runtime_stop_not_confirmed"
                )
                self._set_state(LISTENER_STATE_ERROR)
                self._notify_status()
                raise RuntimeError(ATTACHED_STOP_RECOVERY_ERROR) from exc
            if self._runtime.running or self._runtime.listener_ready:
                self._last_attached_stop_recovery_error = (
                    "runtime_stop_not_confirmed"
                )
                self._set_state(LISTENER_STATE_ERROR)
                self._notify_status()
                raise RuntimeError(ATTACHED_STOP_RECOVERY_ERROR)

            if self._shutdown_requested:
                self._set_state(LISTENER_STATE_STOPPED)
                return

            try:
                await self._async_start_locked()
            except Exception as exc:
                self._last_attached_stop_recovery_error = "listener_start_failed"
                self._set_state(LISTENER_STATE_ERROR)
                self._notify_status()
                raise RuntimeError(ATTACHED_STOP_RECOVERY_ERROR) from exc

            ready = await self._runtime.async_wait_ready(timeout=30.0)
            if not ready:
                try:
                    await self._async_stop_locked(LISTENER_STATE_ERROR)
                except Exception as exc:
                    self._last_attached_stop_recovery_error = (
                        "listener_ready_not_confirmed_stop_failed"
                    )
                    self._set_state(LISTENER_STATE_ERROR)
                    self._notify_status()
                    raise RuntimeError(ATTACHED_STOP_RECOVERY_ERROR) from exc
                self._last_attached_stop_recovery_error = (
                    "listener_ready_not_confirmed"
                )
                self._set_state(LISTENER_STATE_ERROR)
                self._notify_status()
                raise RuntimeError(ATTACHED_STOP_RECOVERY_ERROR)

            self._attached_stop_recovery_required = False
            self._last_attached_stop_recovery_error = None
            self._set_state(LISTENER_STATE_READY)
            self._notify_status()

    async def async_confirm_media_owner_released(
        self,
        *,
        phase: str,
        transport_active: bool,
        leases_empty: bool,
        teardown_confirmed: bool,
    ) -> None:
        """Accept a one-shot, local-only proof that media ownership ended."""
        async with self._lifecycle_lock:
            runtime_status = self._runtime.status()
            self._media_release_proven = bool(
                phase == "stopping"
                and transport_active is False
                and leases_empty is True
                and teardown_confirmed is True
                and self._media_paused
                and not self._shutdown_requested
                and not self._attached_stop_recovery_required
                and not bool(runtime_status.get("running"))
                and not bool(runtime_status.get("listener_ready"))
                and not bool(runtime_status.get("attached_media_busy"))
            )

    async def async_cancel_listener_recovery_for_media(self) -> None:
        """Give a new media acquire priority over a pending listener retry."""
        async with self._lifecycle_lock:
            task = self._recovery_task
            if task is None or task.done():
                return
            self._media_release_proven = False
            if not self._media_paused:
                self._media_paused = True
                await self._async_stop_locked(LISTENER_STATE_PAUSED_MEDIA)
            self._recovery_last_reason = "media_acquire"
            self._notify_status()

    @staticmethod
    def _transient_release_recovery_reason(value: object) -> str | None:
        """Classify a listener-start failure the bounded budget may retry.

        Only cloud/bootstrap 5xx (exactly three ASCII digits, 500-599) and a
        missing remote SDP are transient.  Auth, 4xx, malformed and any other
        cause stay terminal so a rejected authorization is never retried and
        media ownership cannot be re-acquired by a blind loop.
        """
        if isinstance(value, str) and value.startswith("http_status:"):
            status = value[len("http_status:"):]
            if (
                len(status) == 3
                and status.isascii()
                and status.isdigit()
                and status[0] == "5"
            ):
                return value
        if value == "remote_sdp_missing":
            return "remote_sdp_missing"
        return None

    async def _async_acquire_lifecycle(self, deadline: float | None) -> bool:
        """Acquire ``_lifecycle_lock`` without ever exceeding ``deadline``.

        ``asyncio.Lock`` is fair: after a release the lock may already be
        committed to a previously queued waiter while ``locked()`` still reads
        ``False``, so a check-then-acquire pair is *not* a no-suspend
        guarantee.  The acquisition therefore runs inside an explicit
        timeout and the deadline is re-checked after ownership, instead of
        assuming that an unlocked lock is granted immediately.
        """
        if deadline is None:
            await self._lifecycle_lock.acquire()
            return True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        acquired = False
        try:
            async with asyncio.timeout(remaining):
                await self._lifecycle_lock.acquire()
                acquired = True
        except TimeoutError:
            if acquired:
                self._lifecycle_lock.release()
            return False
        if not acquired:
            return False
        if time.monotonic() >= deadline:
            # Ownership was handed over at the very edge of the budget: never
            # keep it, the caller would start work beyond its deadline.
            self._lifecycle_lock.release()
            return False
        return True

    async def _async_teardown_within(self, deadline: float) -> bool:
        """Prove safe teardown inside ``deadline``; ``False`` means fail closed."""
        if not await self._async_acquire_lifecycle(deadline):
            return False
        try:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            # The safe-stop budget covers the WHOLE teardown, not just the
            # lock wait: a stuck stop must still fail closed before the
            # budget is exceeded.
            async with asyncio.timeout(remaining):
                await self._async_stop_locked(LISTENER_STATE_ERROR)
                return not (
                    self._runtime.running or self._runtime.listener_ready
                )
        except Exception:
            return False
        finally:
            self._lifecycle_lock.release()

    async def _async_recover_released_listener(self, reason: str) -> None:
        """Retry a listener bootstrap within a small, observable budget."""
        self._recovery_task = asyncio.current_task()
        self._recovery_attempts = 0
        self._recovery_deadline = (
            time.monotonic() + MEDIA_RELEASE_RECOVERY_DEADLINE_SECONDS
        )
        self._recovery_last_reason = reason
        self._notify_status()
        try:
            while self._recovery_attempts < MEDIA_RELEASE_RECOVERY_MAX_ATTEMPTS:
                if time.monotonic() >= self._recovery_deadline:
                    break
                delay = min(
                    RECONNECT_INITIAL_DELAY_SECONDS
                    * (2 ** self._recovery_attempts),
                    RECONNECT_MAX_DELAY_SECONDS,
                    max(0, self._recovery_deadline - time.monotonic()),
                )
                await asyncio.sleep(delay)
                if not await self._async_acquire_lifecycle(
                    self._recovery_deadline
                ):
                    break
                try:
                    if (
                        self._shutdown_requested
                        or self._media_paused
                        or self._attached_stop_recovery_required
                        or not self._media_release_proven
                    ):
                        self._set_state(
                            LISTENER_STATE_STOPPED
                            if self._shutdown_requested
                            else LISTENER_STATE_PAUSED_MEDIA
                            if self._media_paused
                            else LISTENER_STATE_ERROR
                        )
                        return
                    # The lock may have been acquired just before the budget
                    # expired: never admit another start after the deadline.
                    if time.monotonic() >= self._recovery_deadline:
                        break
                    self._recovery_attempts += 1
                    self._set_state(LISTENER_STATE_RECONNECTING)
                    self._notify_status()
                    try:
                        await self._async_start_locked()
                    except RuntimeError as exc:
                        if str(exc) != "runtime_previous_owner_unconfirmed":
                            raise
                        # The previous native owner never proved its exit.  A
                        # new start here would create a second owner, so the
                        # release stays unproven and recovery stops.
                        self._media_release_proven = False
                        self._recovery_last_reason = "teardown_unconfirmed"
                        self._set_state(LISTENER_STATE_ERROR)
                        self._notify_status()
                        return
                finally:
                    self._lifecycle_lock.release()

                remaining = self._recovery_deadline - time.monotonic()
                if remaining <= 0:
                    # An attempt has already been started: never declare
                    # exhaustion while its native owner may still be alive or
                    # reconnecting.  Either the teardown is proven inside the
                    # safe-stop budget or the release stays unproven.
                    if not await self._async_teardown_within(
                        time.monotonic()
                        + MEDIA_RELEASE_SAFE_STOP_DEADLINE_SECONDS
                    ):
                        self._media_release_proven = False
                        self._recovery_last_reason = "teardown_unconfirmed"
                        self._set_state(LISTENER_STATE_ERROR)
                        self._notify_status()
                        return
                    break
                ready = await self._runtime.async_wait_ready(
                    timeout=min(30.0, remaining)
                )
                if ready:
                    if (
                        self._media_paused
                        or self._shutdown_requested
                        or not self._media_release_proven
                    ):
                        return
                    self._media_release_proven = False
                    self._recovery_deadline = None
                    self._set_state(LISTENER_STATE_READY)
                    self._notify_status()
                    return

                if (
                    self._media_paused
                    or self._shutdown_requested
                    or not self._media_release_proven
                ):
                    return
                runtime_status = self._runtime.status()
                next_reason = self._transient_release_recovery_reason(
                    runtime_status.get("last_error")
                )
                teardown_deadline = (
                    time.monotonic() + MEDIA_RELEASE_SAFE_STOP_DEADLINE_SECONDS
                )
                if not await self._async_teardown_within(teardown_deadline):
                    self._media_release_proven = False
                    self._recovery_last_reason = "teardown_unconfirmed"
                    self._set_state(LISTENER_STATE_ERROR)
                    self._notify_status()
                    return
                if next_reason is None:
                    self._recovery_last_reason = "non_transient"
                    self._notify_status()
                    return
                self._recovery_last_reason = next_reason
                self._notify_status()

            self._recovery_last_reason = "budget_exhausted"
            self._set_state(LISTENER_STATE_ERROR)
            self._notify_status()
        finally:
            self._recovery_deadline = None
            self._recovery_task = None
            self._notify_status()

    async def async_resume_after_media(self) -> None:
        """Release media exclusivity and restore a READY persistent listener.

        Returning before readiness would let the media owner seal its diagnostic
        episode as successfully resumed while the listener was still merely
        starting.  Keep this readiness gate on the existing listener lifecycle;
        the diagnostic ledger remains a write-only observer of the outcome.
        """
        async with self._lifecycle_lock:
            self._raise_if_attached_stop_recovery_blocked()
            if not self._media_paused:
                return

            self._media_paused = False
            if self._shutdown_requested:
                self._set_state(LISTENER_STATE_STOPPED)
                return

            self._shadow_hook.note_state("supervisor_resume")
            await self._async_start_locked()

        try:
            ready = await self._runtime.async_wait_ready(timeout=30.0)
        except Exception:
            self._media_release_proven = False
            async with self._lifecycle_lock:
                await self._async_stop_locked(LISTENER_STATE_ERROR)
            raise
        if ready:
            async with self._lifecycle_lock:
                if self._shutdown_requested:
                    self._media_release_proven = False
                    await self._async_stop_locked(LISTENER_STATE_STOPPED)
                    return
                if self._media_paused:
                    self._media_release_proven = False
                    await self._async_stop_locked(LISTENER_STATE_PAUSED_MEDIA)
                    raise RuntimeError("listener_recovery_cancelled")
                self._media_release_proven = False
                self._set_state(LISTENER_STATE_READY)
                return

        runtime_status = self._runtime.status()
        reason = self._transient_release_recovery_reason(
            runtime_status.get("last_error")
        )
        async with self._lifecycle_lock:
            await self._async_stop_locked(LISTENER_STATE_ERROR)
        if reason is None or not self._media_release_proven:
            self._media_release_proven = False
            self._recovery_last_reason = (
                "release_not_proven" if reason is not None else "non_transient"
            )
            self._notify_status()
            raise RuntimeError("listener_ready_not_confirmed")

        existing = self._recovery_task
        if existing is not None and existing is not asyncio.current_task():
            await asyncio.shield(existing)
            return
        await self._async_recover_released_listener(reason)
        if self._state != LISTENER_STATE_READY:
            raise RuntimeError("listener_recovery_failed")

    async def _async_stop_locked(self, final_state: str) -> None:
        self._stopping = True
        self._shadow_hook.note_state("supervisor_stop")

        if final_state == LISTENER_STATE_PAUSED_MEDIA:
            note_pause = getattr(
                self._runtime, "note_cooperative_pause_requested", None
            )
            if callable(note_pause):
                note_pause()

        task = self._task
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                # Only the child task's own cancellation is expected here.
                # A pending cancellation of THIS task (for example the
                # safe-stop budget in asyncio.timeout) must propagate, or the
                # bounded teardown would silently lose its deadline.
                current = asyncio.current_task()
                if current is not None and current.cancelling():
                    raise

        self._task = None
        await self._runtime.async_stop()
        self._set_state(final_state)

    async def _async_run(self) -> None:
        try:
            while not self._stopping and not self._media_paused:
                while (
                    self._runtime.running
                    and not self._stopping
                    and not self._media_paused
                ):
                    if self._runtime.listener_ready:
                        self._set_state(LISTENER_STATE_READY)
                    else:
                        self._set_state(LISTENER_STATE_STARTING)
                    await asyncio.sleep(POLL_INTERVAL_SECONDS)

                if self._stopping or self._media_paused:
                    return
                if self._attached_stop_recovery_required:
                    self._set_state(LISTENER_STATE_ERROR)
                    return

                self._reconnect_count += 1
                runtime_status = self._runtime.status()
                last_error = runtime_status.get("last_error")
                if (
                    isinstance(last_error, str)
                    and last_error.startswith(
                        ("native_exit:", "native_exited_before_offer:")
                    )
                ):
                    reconnect_reason = "NATIVE_FAILURE_EXIT"
                elif last_error == "remote_sdp_missing":
                    reconnect_reason = "REMOTE_SDP_MISSING"
                elif last_error:
                    reconnect_reason = "UNKNOWN"
                else:
                    reconnect_reason = "LISTENER_CYCLE_ENDED"
                if last_error == "oauth_reauth_required":
                    self._set_state(LISTENER_STATE_ERROR)
                    self._reconnect_delay_seconds = 0
                    self._notify_status()
                    _LOGGER.error(
                        "Comelit listener requires OAuth reauthentication; "
                        "automatic reconnect stopped"
                    )
                    return

                if runtime_status.get("last_error"):
                    self._set_state(LISTENER_STATE_ERROR)
                    self._consecutive_failures += 1
                    self._reconnect_delay_seconds = min(
                        RECONNECT_INITIAL_DELAY_SECONDS
                        * (2 ** max(0, self._consecutive_failures - 1)),
                        RECONNECT_MAX_DELAY_SECONDS,
                    )
                else:
                    self._set_state(LISTENER_STATE_RECONNECTING)
                    self._consecutive_failures = 0
                    self._reconnect_delay_seconds = RECONNECT_NORMAL_DELAY_SECONDS
                # reconnect_count/delay may change even when visible state does not.
                self._notify_status()

                _LOGGER.warning("RECONNECT_ATTEMPT=%s", self._reconnect_count)
                _LOGGER.warning("RECONNECT_REASON=%s", reconnect_reason)
                _LOGGER.warning(
                    "Comelit listener cycle ended; reconnecting in %ss (count=%s)",
                    self._reconnect_delay_seconds,
                    self._reconnect_count,
                )
                await asyncio.sleep(self._reconnect_delay_seconds)

                if (
                    self._stopping
                    or self._media_paused
                    or self._attached_stop_recovery_required
                ):
                    return
                self._set_state(LISTENER_STATE_STARTING)
                async with self._lifecycle_lock:
                    if (
                        self._stopping
                        or self._media_paused
                        or self._attached_stop_recovery_required
                    ):
                        return
                    await self._runtime.async_start()
        except asyncio.CancelledError:
            raise
        except Exception:
            _LOGGER.exception("Comelit runtime supervisor stopped unexpectedly")
            self._set_state(LISTENER_STATE_ERROR)
