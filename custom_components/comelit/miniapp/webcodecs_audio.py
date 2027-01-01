"""Per-viewer audio state. Authority remains in the current native owner and session."""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import logging
import time

from .panel_audio import PanelAudioPacer, parse_panel_audio

_LOGGER = logging.getLogger("custom_components.comelit.miniapp.views")
AUDIO_V1 = b"\xa1"
AUDIO_PCM_BYTES = 320


class WebCodecsViewerAudio:
    """Audio subscriptions, pacing, microphone binding and bounded RX.

    No native ownership, registry or permission is stored here. Every action
    checks the live authority supplied by the owning viewer session.
    """

    def __init__(
        self, websocket, queue: asyncio.Queue[object], *,
        panel: bool, current: Callable[[], bool],
        independent_current: Callable[[], bool],
        av_independent: Callable[[], bool],
        tx_authorized: Callable[[], bool],
        tx_binding: Callable[[], int | None],
        attached_fields: Callable[[], dict[str, object]],
    ) -> None:
        self.websocket = websocket
        self.queue = queue
        self.current = current
        self.independent_current = independent_current
        self.av_independent = av_independent
        self.tx_authorized = tx_authorized
        self.tx_binding = tx_binding
        self.attached_fields = attached_fields
        self.owner = None
        self.listening = False
        self.listen_failed = False
        self.muted = True
        self.status = "off"
        self.latest: tuple[float, bytes] | None = None
        self.queued = False
        self.status_pending = False
        self.ws_rx_frames = 0
        self.panel_pacer = (
            PanelAudioPacer(asyncio.get_running_loop(), self.panel_current, self.panel_send)
            if panel else None
        )

    def attach(self, owner) -> None:
        self.owner = owner
        self.owner.audio_listeners.add(self.notify)

    def panel_current(self, binding: int) -> bool:
        return (not self.muted
                and (self.independent_current() if self.av_independent() else self.current())
                and self.tx_authorized()
                and self.owner.audio_mic is self.websocket
                and self.owner.audio_mic_enabled
                and self.owner.audio_tx_revision == binding)

    def panel_send(self, pcm: bytes) -> bool:
        if self.owner.audio_frame(self.websocket, pcm):
            return True
        self.owner.audio_release_mic(self.websocket)
        self.status_failed()
        return False

    def notify(self, frame: bytes | None = None) -> None:
        if frame is not None:
            if not self.listening:
                return
            self.latest = (time.monotonic(), frame)
        else:
            self.status_pending = True
        if not self.queued and not self.queue.full():
            self.queue.put_nowait(("audio", "audio"))
            self.queued = True

    def revoke(self, *, detach: bool = False, cause: str = "off") -> None:
        if self.owner is not None and (self.listening or self.status in {"ready", "muted"}):
            _LOGGER.info("Comelit audio scope=%s viewer=revoked reason=%s ws_rx_frames=%d",
                         self.owner.audio_scope, cause, self.ws_rx_frames)
        if self.panel_pacer is not None:
            self.panel_pacer.clear()
        self.listening = False
        self.listen_failed = False
        self.muted = True
        self.latest = None
        self.status = "off"
        if self.owner is not None:
            self.owner.audio_release_mic(self.websocket)
            if detach:
                self.owner.audio_listeners.discard(self.notify)

    def control(self, action: str, binding: object = None) -> None:
        if self.panel_pacer is not None and action in {"claim", "mute", "unmute", "release", "off"}:
            self.panel_pacer.clear()
        if action == "off":
            self.revoke()
            self.notify()
            return
        if not self.current():
            self.revoke(cause="scope_or_authorization_lost")
            self.status = "unavailable"
        elif action == "listen":
            if not self.listening:
                self.listening = self.owner.audio_listen()
                self.listen_failed = not self.listening
        elif action == "unlisten":
            self.listening = False
            self.listen_failed = False
            self.latest = None
        elif action == "claim":
            self.status = (
                self.owner.audio_claim_mic(self.websocket)
                if self.tx_authorized() and type(binding) is int and binding == self.tx_binding()
                else "unavailable"
            )
            self.muted = self.status != "ready"
            if self.muted:
                self.owner.audio_release_mic(self.websocket)
        elif self.tx_authorized() and self.owner.audio_mic is self.websocket:
            if action == "mute":
                self.muted = True
                self.owner.audio_release_mic(self.websocket, mute=True)
                self.status = "muted"
            elif action == "unmute":
                self.muted = not self.owner.audio_unmute_mic(self.websocket)
                self.status = "unavailable" if self.muted else "ready"
            elif action == "release":
                self.owner.audio_release_mic(self.websocket)
                self.muted = True
                self.status = "off"
        _LOGGER.info("Comelit audio scope=%s viewer_action=%s subscribed=%s backend_mic=%s",
                     self.owner.audio_scope, action, self.listening, self.status)
        self.notify()

    def status_failed(self) -> None:
        self.muted = True
        self.status = "unavailable"
        self.notify()

    def receive_binary(self, data: bytes) -> None:
        if self.panel_pacer is not None and data[:1] == b"\xa2":
            batch = parse_panel_audio(data)
            if batch is not None:
                self.panel_pacer.add(*batch)
            return
        if len(data) != 1 + AUDIO_PCM_BYTES or data[:1] != AUDIO_V1:
            return
        if not self.muted and self.current() and self.tx_authorized():
            if not self.owner.audio_frame(self.websocket, data[1:]):
                _LOGGER.info("Comelit audio scope=%s backend_mic=revoked reason=frame_rejected",
                             self.owner.audio_scope)
                self.owner.audio_release_mic(self.websocket)
                self.status_failed()
        elif not self.muted:
            self.revoke(cause="scope_or_authorization_lost")
            self.status_failed()

    def reschedule_pending_status(self) -> None:
        if self.status_pending and not self.queued:
            self.notify()

    async def flush(
        self,
        send_json: Callable[[dict[str, object]], Awaitable[bool]],
        send_bytes: Callable[[bytes], Awaitable[bool]],
    ) -> bool:
        self.queued = False
        if not self.current():
            notify_revoked = self.status_pending or self.listening or not self.muted
            self.status_pending = False
            self.revoke(detach=True, cause="scope_or_authorization_lost")
            if notify_revoked and not await send_json({
                "type": "audio", "v": 1, "rx": "unavailable",
                "tx": False, "mic": "unavailable",
            }):
                return False
            return True
        if self.status_pending:
            self.status_pending = False
            if (self.status in {"ready", "muted"}
                and self.owner.audio_mic is not self.websocket):
                self.muted = True
                self.status = "unavailable"
            if not await send_json({
                "type": "audio", "v": 1,
                "rx": self.owner.audio_rx or (
                    "pending" if self.listening else
                    "unavailable" if self.listen_failed else "off"
                ),
                "tx": self.tx_binding() is not None,
                "binding": self.tx_binding(),
                "mic": self.status,
                "audio_scope": self.owner.audio_scope,
                "subscribed": self.listening,
                **self.attached_fields(),
            }):
                return False
        latest, self.latest = self.latest, None
        if (self.listening and self.owner.audio_rx == "ready"
            and latest is not None
            and time.monotonic() - latest[0] < 0.06 and self.current()):
            if not await send_bytes(AUDIO_V1 + latest[1]):
                return False
            self.ws_rx_frames += 1
            if self.ws_rx_frames == 1:
                _LOGGER.info("Comelit audio scope=%s viewer=first_ws_rx", self.owner.audio_scope)
        return True

    def close(self) -> None:
        self.revoke(detach=True, cause="viewer_teardown")
        if self.panel_pacer is not None and self.owner is not None:
            _LOGGER.info("Comelit audio scope=%s panel_tx_pacer=%d,%d,%d,%d,%d",
                self.owner.audio_scope, self.panel_pacer.accepted, self.panel_pacer.sent,
                self.panel_pacer.expired, self.panel_pacer.overflow, self.panel_pacer.cleared)
        if self.owner is not None:
            _LOGGER.info("Comelit audio scope=%s viewer=closed ws_rx_frames=%d ipc_rx_frames=%d",
                         self.owner.audio_scope, self.ws_rx_frames, self.owner.audio_ipc_rx_frames)
