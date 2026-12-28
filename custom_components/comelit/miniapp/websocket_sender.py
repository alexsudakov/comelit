"""Bounded output for a single WebCodecs viewer.

The receive watcher, not aiohttp's socket state, supplies peer-close evidence.
An expired HA principal may receive terminal JSON only and never media bytes.
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Protocol


class _Socket(Protocol):
    closed: bool

    async def send_json(self, payload: dict[str, object]) -> None: ...
    async def send_bytes(self, payload: bytes) -> None: ...


class WebCodecsSender:
    """Own only output gating and stall accounting, not viewer teardown."""

    def __init__(
        self,
        websocket: _Socket,
        *,
        peer_closed: asyncio.Event,
        access_current: Callable[[], bool],
        note_peer_closed: Callable[[], None],
        timeout_seconds: Callable[[], float],
        send_errors: tuple[type[Exception], ...],
    ) -> None:
        self._websocket = websocket
        self._peer_closed = peer_closed
        self._access_current = access_current
        self._note_peer_closed = note_peer_closed
        self._timeout_seconds = timeout_seconds
        self._send_errors = send_errors
        self.stalled = False

    def _record_peer_close(self) -> None:
        if self._peer_closed.is_set():
            self._note_peer_closed()

    async def send_json(self, payload: dict[str, object]) -> bool:
        if not self._access_current() and payload.get("type") not in {
            "error", "eos", "hangup_result",
        }:
            return False
        return await self._send(self._websocket.send_json, payload)

    async def send_bytes(self, payload: bytes) -> bool:
        if not self._access_current():
            return False
        return await self._send(self._websocket.send_bytes, payload)

    async def _send(self, send, payload) -> bool:
        if self._websocket.closed or self._peer_closed.is_set():
            self._record_peer_close()
            return False
        try:
            async with asyncio.timeout(self._timeout_seconds()):
                await send(payload)
        except TimeoutError:
            self.stalled = True
            return False
        except self._send_errors:
            self._record_peer_close()
            return False
        return True
