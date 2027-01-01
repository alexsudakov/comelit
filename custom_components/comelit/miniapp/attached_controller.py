from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
import logging
from pathlib import Path
from typing import Any

from ..attached_media import ComelitAttachedMediaError
from .controller import (
    ComelitMiniAppController as _BaseComelitMiniAppController,
    MiniAppOperationError,
    MiniAppWebCodecsTarget,
    MiniAppWebCodecsEntranceLease,
    _MINIAPP_ATTACHED_VIEW_REASON,
)

_LOGGER = logging.getLogger(__name__)

_SAFE_ACTIVATION_REASONS = frozenset(
    {
        "miniapp_attached_consumer_not_ready",
        "attached_media_not_active",
    }
)


def _consume_activation_result(task: asyncio.Task[None]) -> None:
    """Retrieve background activation failures without leaking raw details."""
    if task.cancelled():
        return
    try:
        task.result()
    except ComelitAttachedMediaError as exc:
        reason = str(exc)
        if reason not in _SAFE_ACTIVATION_REASONS:
            reason = "attached_media_activation_failed"
        _LOGGER.info(
            "attached_webcodecs_output_activation_failed reason=%s",
            reason,
        )
    except Exception as exc:
        _LOGGER.warning(
            "attached_webcodecs_output_activation_failed type=%s",
            type(exc).__name__,
        )


@dataclass(slots=True)
class MiniAppWebCodecsOutputLease:
    """Common preview/Ring sink lease: retire exactly its output, then its owner ref."""

    session: Any
    native_owner: Any
    local_sdp_path: Path
    activation_task: asyncio.Task[None]
    slot: int = 0
    control_identity: object = field(default_factory=object)
    released: bool = False
    output_retired: bool = False
    output_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    restart_activation: Callable[[], asyncio.Task[None]] | None = None
    preview_lease: MiniAppWebCodecsEntranceLease | None = None

    @property
    def manager(self):
        return self.preview_lease.manager if self.preview_lease is not None else None

    @property
    def transport(self):
        return self.preview_lease.transport if self.preview_lease is not None else None

    @property
    def call_handoff(self) -> bool:
        if self.preview_lease is not None:
            return self.preview_lease.call_handoff
        return bool(self.native_owner.call_handoff)

    async def wait_activation(self) -> None:
        """Wait until the consumer is ready and its RTP admission is armed.

        With no safe cached bootstrap, the shim waits for an AU boundary;
        the existing source-open timeout owns teardown if video never arrives.
        """
        await asyncio.shield(self.activation_task)

    def decoder_seed(self) -> bytes | None:
        if self.released or not self.activation_task.done() or self.activation_task.cancelled():
            return None
        if self.activation_task.exception() is not None:
            return None
        return self.session.miniapp_decoder_seed(owner=self.native_owner)

    async def release(self) -> None:
        if self.released:
            return
        self.released = True
        if self.preview_lease is None:
            viewers = getattr(self.native_owner, "miniapp_active_viewers", {})
            if viewers.get(self.control_identity) is self:
                viewers.pop(self.control_identity, None)

        try:
            await self.retire_output()
        finally:
            if self.preview_lease is not None:
                await self.preview_lease.release()
            else:
                await self.session.async_release(
                    reason=_MINIAPP_ATTACHED_VIEW_REASON, owner=self.native_owner
                )

    async def retire_output(self) -> None:
        """Disable this exact sink before releasing its reader socket."""
        async with self.output_lock:
            if self.output_retired:
                return
            if not self.activation_task.done():
                self.activation_task.cancel()
            try:
                await self.activation_task
            except (asyncio.CancelledError, Exception):
                pass
            args = {"slot": self.slot} if self.slot else {}
            await self.session.async_deactivate_miniapp_output(owner=self.native_owner, **args)
            self.output_retired = True

    async def restart_output(self) -> None:
        async with self.output_lock:
            if self.released or not self.output_retired or self.restart_activation is None:
                raise MiniAppOperationError("attached_webcodecs_bootstrap_not_ready")
            self.activation_task = self.restart_activation()
            self.output_retired = False

    async def ensure_output_retired(self) -> bool:
        """Quarantine the registry slot until its exact old sink is off."""
        if self.output_retired:
            return True
        for delay in (0.0, 0.1, 0.5):
            if delay:
                await asyncio.sleep(delay)
            try:
                await self.retire_output()
            except Exception:
                continue
            return True
        # A non-confirmed sink is never reused while the upstream owner is live.
        await self.native_owner.finished.wait()
        try:
            await self.retire_output()
        except Exception:
            return False
        return True


# Keep the existing type name for call-control code and its tests.
MiniAppAttachedWebCodecsEntranceLease = MiniAppWebCodecsOutputLease


class ComelitMiniAppController(_BaseComelitMiniAppController):
    """Attach independent viewer sinks to the current native preview or Ring."""

    def preview_viewer_slots(self) -> tuple[int, ...] | None:
        """Filter reserved outputs when the preview exists; cold admission opens it."""
        try:
            manager, transport = self._webcodecs_entrance_runtime()
        except MiniAppOperationError:
            return None
        if not manager.active or not transport.preview_joinable:
            return None
        return tuple(slot for slot in range(4) if transport.miniapp_slot_sdp_ready(slot))

    async def acquire_webcodecs_entrance(
        self, target: MiniAppWebCodecsTarget, *, slot: int = 0,
        client_current: Callable[[], bool] = lambda: True,
    ) -> MiniAppWebCodecsOutputLease:
        preview = await super().acquire_webcodecs_entrance(target, client_current=client_current)
        owner = preview.native_owner
        transport = preview.transport

        def still_current() -> bool:
            return (client_current() and not preview.released
                    and getattr(transport, "preview_owner", None) is owner
                    and transport.miniapp_slot_sdp_ready(slot))

        try:
            if not still_current():
                raise MiniAppOperationError("intercom_media_unavailable")
            def start_activation() -> asyncio.Task[None]:
                if not still_current():
                    raise MiniAppOperationError("intercom_media_unavailable")
                task = self.hass.async_create_task(
                    transport.async_activate_miniapp_output(
                        owner=owner, slot=slot, still_current=still_current,
                    )
                )
                task.add_done_callback(_consume_activation_result)
                return task

            path = Path(transport.miniapp_slot_sdp_path(slot))
            return MiniAppWebCodecsOutputLease(
                session=transport, native_owner=owner, local_sdp_path=path,
                activation_task=start_activation(), slot=slot,
                restart_activation=start_activation, preview_lease=preview,
            )
        except (asyncio.CancelledError, Exception):
            await preview.release()
            raise


    def attached_webcodecs_owner(self, event_id: str, *, check_sdp: bool = True) -> Any:
        session, runtime, coordinator = self._miniapp_attached_runtime()
        if session is None or runtime is None or coordinator is None or not session.active:
            return None
        owner = session.owner
        transport = session._transport
        if (
            owner is None
            or owner is not runtime.attached_media_owner
            or coordinator.active_event_id != event_id
            or (check_sdp and (
                not transport.miniapp_local_sdp_ready or not transport.miniapp_local_sdp_path
            ))
        ):
            return None
        call = runtime.call_status()
        if (
            (call["state"] in {"ringing", "answering", "in_call"}
             or call.get("last_error") == "answer_unconfirmed")
            and call["panel"] == "entrance"
            and call["event_id"] == event_id
            and call["media_attached"] is True
        ):
            return owner
        return None

    def attached_viewer_slots(self, event_id: str, owner: Any) -> tuple[int, ...]:
        """Only ready per-port SDP sinks of the current native generation."""
        if owner is None or self.attached_webcodecs_owner(event_id, check_sdp=False) is not owner:
            return ()
        session, _, _ = self._miniapp_attached_runtime()
        if session is None:
            return ()
        transport = session._transport
        return tuple(slot for slot in range(4) if (
            transport.miniapp_slot_sdp_ready(slot) if slot else transport.miniapp_local_sdp_ready
        ))

    def attached_viewer_for_identity(
        self, event_id: str, identity: object,
    ) -> MiniAppAttachedWebCodecsEntranceLease | None:
        owner = self.attached_webcodecs_owner(event_id, check_sdp=False)
        if owner is None:
            return None
        lease = getattr(owner, "miniapp_active_viewers", {}).get(identity)
        if lease is None or lease.released or lease.native_owner is not owner:
            return None
        return lease

    def attached_control_current(
        self, lease: MiniAppAttachedWebCodecsEntranceLease,
    ) -> bool:
        """Only the explicit answering principal may transmit or end its call."""
        owner = lease.native_owner
        return (
            not lease.released and owner is not None and lease.control_identity is not None
            and getattr(owner, "miniapp_active_viewers", {}).get(lease.control_identity) is lease
            and getattr(owner, "miniapp_answer_identity", None) is not None
            and getattr(owner, "miniapp_answer_identity", None) == lease.control_identity
        )

    def attached_may_end_call(
        self, lease: MiniAppAttachedWebCodecsEntranceLease, *, for_park: bool = False,
    ) -> bool:
        owner = lease.native_owner
        if (lease.released or owner is None or lease.control_identity is None
            or getattr(owner, "miniapp_active_viewers", {}).get(lease.control_identity) is not lease):
            return False
        if getattr(owner, "miniapp_answer_identity", None) is not None:
            return self.attached_control_current(lease)
        # A manual decline before Answer remains available. A parked
        # observer may not add an extra lease to a call shared with peers.
        if getattr(owner, "answer_requested", False) or getattr(
            owner, "call_phase", "ringing"
        ) not in {"ringing", "error"}:
            return False
        if for_park and lease.session.status()["miniapp_attached_viewers"] > 1:
            return False
        return True

    def request_attached_answer(
        self, event_id: str, lease: MiniAppAttachedWebCodecsEntranceLease,
    ) -> bool:
        owner = lease.native_owner
        session, runtime, _ = self._miniapp_attached_runtime()
        if (
            lease.released or runtime is None or session is not lease.session
            or lease.control_identity is None or owner is None
            or getattr(owner, "miniapp_active_viewers", {}).get(lease.control_identity) is not lease
            or self.attached_webcodecs_owner(event_id, check_sdp=False) is not owner
            or getattr(owner, "miniapp_answer_identity", None) is not None
            or getattr(owner, "answer_requested", False)
            or getattr(owner, "app_exit_requested", False)
        ):
            return False
        accepted = runtime.request_attached_answer(owner)
        # The runtime marks an uncertain one-shot write as requested too.
        # Fail closed: never let another principal take over that operation.
        if accepted or getattr(owner, "answer_requested", False):
            owner.miniapp_answer_identity = lease.control_identity
            notify = getattr(owner, "audio_notify", None)
            if notify is not None:
                notify()
        return bool(accepted)

    async def async_exit_attached_call(
        self, event_id: str, lease: MiniAppAttachedWebCodecsEntranceLease,
    ) -> bool:
        # The authenticated WSS handler holds this lease. Check both the
        # application event and the actual native owner, not a client-supplied
        # generation or event name in the post-start exit command.
        owner = lease.native_owner
        if (
            not self.attached_may_end_call(lease) or owner is None
            or self.attached_webcodecs_owner(event_id, check_sdp=False) is not owner
        ):
            _LOGGER.info("Comelit call_exit rejected=lease_or_owner")
            return False
        session, runtime, _ = self._miniapp_attached_runtime()
        if session is not lease.session or runtime is None:
            _LOGGER.info("Comelit call_exit rejected=session_or_runtime")
            return False
        return await runtime.async_exit_attached_call(owner)

    async def acquire_attached_webcodecs_entrance(
        self,
        target: MiniAppWebCodecsTarget,
        event_id: str,
        owner: Any,
        client_current: Callable[[], bool],
        *, slot: int = 0, control_identity: object | None = None,
    ) -> MiniAppAttachedWebCodecsEntranceLease:
        if target.kind != "entrance":
            raise MiniAppOperationError("invalid_webcodecs_target")

        def still_current() -> bool:
            return (
                owner is not None
                and client_current()
                and slot in self.attached_viewer_slots(event_id, owner)
            )

        async with self._attached_webcodecs_lock:
            if not still_current():
                raise MiniAppOperationError("attached_webcodecs_bootstrap_not_ready")
            session, _, _ = self._miniapp_attached_runtime()
            try:
                await session.async_acquire(
                    panel="entrance",
                    reason=_MINIAPP_ATTACHED_VIEW_REASON,
                    require_active=True,
                    owner=owner,
                    still_current=still_current,
                )
            except ComelitAttachedMediaError as exc:
                raise MiniAppOperationError(
                    "attached_webcodecs_bootstrap_not_ready"
                ) from exc
            try:
                if not still_current():
                    raise MiniAppOperationError("attached_webcodecs_bootstrap_not_ready")
                transport = session._transport
                if slot and not transport.miniapp_slot_sdp_ready(slot):
                    raise MiniAppOperationError("attached_webcodecs_bootstrap_not_ready")
                path = Path(
                    transport.miniapp_slot_sdp_path(slot) if slot
                    else transport.miniapp_local_sdp_path
                )
                args = {"slot": slot} if slot else {}
                def start_activation() -> asyncio.Task[None]:
                    if not still_current():
                        raise MiniAppOperationError("attached_webcodecs_bootstrap_not_ready")
                    task = self.hass.async_create_task(
                        session.async_activate_miniapp_output(
                            owner=owner, still_current=still_current, **args
                        )
                    )
                    task.add_done_callback(_consume_activation_result)
                    return task

                activation_task = start_activation()
                lease = MiniAppAttachedWebCodecsEntranceLease(
                    session=session,
                    native_owner=owner,
                    local_sdp_path=path,
                    activation_task=activation_task, slot=slot, restart_activation=start_activation,
                    control_identity=control_identity if control_identity is not None else object(),
                )
                if not hasattr(owner, "miniapp_active_viewers"):
                    owner.miniapp_active_viewers = {}
                owner.miniapp_active_viewers[lease.control_identity] = lease
                return lease
            except (asyncio.CancelledError, Exception):
                await session.async_release(
                    reason=_MINIAPP_ATTACHED_VIEW_REASON, owner=owner
                )
                raise
