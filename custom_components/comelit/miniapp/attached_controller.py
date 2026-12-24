from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
import logging
from pathlib import Path
from typing import Any

from ..attached_media import ComelitAttachedMediaError
from .controller import (
    ComelitMiniAppController as _BaseComelitMiniAppController,
    MiniAppOperationError,
    MiniAppWebCodecsTarget,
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
class MiniAppAttachedWebCodecsEntranceLease:
    """Keep the native owner and the direct PyAV sink together through teardown."""

    session: Any
    native_owner: Any
    local_sdp_path: Path
    activation_task: asyncio.Task[None]
    released: bool = False

    @property
    def call_handoff(self) -> bool:
        return bool(self.native_owner.call_handoff)

    async def wait_activation(self) -> None:
        """Wait until consumer readiness and RTP output activation complete."""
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

        if not self.activation_task.done():
            self.activation_task.cancel()
        try:
            await self.activation_task
        except asyncio.CancelledError:
            pass
        except Exception:
            # The done callback already records only bounded/type-only evidence.
            pass

        try:
            await self.session.async_deactivate_miniapp_output(owner=self.native_owner)
        finally:
            await self.session.async_release(
                reason=_MINIAPP_ATTACHED_VIEW_REASON, owner=self.native_owner
            )


class ComelitMiniAppController(_BaseComelitMiniAppController):
    """Join the Ring owner's SDP directly when the call can deliver video."""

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

    def request_attached_answer(
        self, event_id: str, lease: MiniAppAttachedWebCodecsEntranceLease,
    ) -> bool:
        owner = lease.native_owner
        session, runtime, _ = self._miniapp_attached_runtime()
        return bool(
            not lease.released and runtime is not None and session is lease.session
            and owner is not None
            and self.attached_webcodecs_owner(event_id, check_sdp=False) is owner
            and runtime.request_attached_answer(owner)
        )

    async def async_exit_attached_call(
        self, event_id: str, lease: MiniAppAttachedWebCodecsEntranceLease,
    ) -> bool:
        # The authenticated WSS handler holds this lease. Check both the
        # application event and the actual native owner, not a client-supplied
        # generation or event name in the post-start exit command.
        owner = lease.native_owner
        if (
            lease.released or owner is None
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
    ) -> MiniAppAttachedWebCodecsEntranceLease:
        if target.kind != "entrance":
            raise MiniAppOperationError("invalid_webcodecs_target")

        def still_current() -> bool:
            return (
                owner is not None
                and client_current()
                and self.attached_webcodecs_owner(event_id) is owner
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
                path = Path(session._transport.miniapp_local_sdp_path)
                activation_task = self.hass.async_create_task(
                    session.async_activate_miniapp_output(
                        owner=owner, still_current=still_current
                    )
                )
                activation_task.add_done_callback(_consume_activation_result)
                return MiniAppAttachedWebCodecsEntranceLease(
                    session=session,
                    native_owner=owner,
                    local_sdp_path=path,
                    activation_task=activation_task,
                )
            except (asyncio.CancelledError, Exception):
                await session.async_release(
                    reason=_MINIAPP_ATTACHED_VIEW_REASON, owner=owner
                )
                raise
