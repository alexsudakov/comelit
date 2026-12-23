"""Single PanelPRO credential and transient owner-initiated pairing."""
from __future__ import annotations

import asyncio
import hashlib
import secrets
import time

from .session import MiniAppSessionError


PAIRING_SECONDS = 300
PAIRING_ATTEMPTS = 5


class PanelCredentials:
    """Persist only a verifier bound to the current HA options generation."""

    def __init__(self) -> None:
        self.lock = asyncio.Lock()
        self.verifier: str | None = None
        self.scope: str | None = None
        self._pairing: tuple[str, str, float, int] | None = None

    @staticmethod
    def _digest(scope: str, credential: str) -> str:
        return hashlib.sha256(f"{scope}:{credential}".encode()).hexdigest()

    def issue(self, scope: str, *, now: float | None = None) -> str:
        code = f"{secrets.randbelow(100_000_000):08d}"
        now = time.monotonic() if now is None else now
        self._pairing = (scope, code, now + PAIRING_SECONDS, PAIRING_ATTEMPTS)
        return code

    async def pair(self, store, scope: str, code: str, *, now: float | None = None) -> str:
        async with self.lock:
            now = time.monotonic() if now is None else now
            pairing = self._pairing
            if pairing is None or pairing[0] != scope or pairing[2] <= now:
                raise MiniAppSessionError("Pairing unavailable")
            _, expected, deadline, attempts = pairing
            self._pairing = (
                (scope, expected, deadline, attempts - 1) if attempts > 1 else None
            )
            if not code.isascii() or not secrets.compare_digest(expected, code):
                raise MiniAppSessionError("Pairing rejected")
            self._pairing = None
            credential = secrets.token_urlsafe(32)
            verifier = self._digest(scope, credential)
            await store.async_save({"verifier": verifier})
            self.verifier, self.scope = verifier, scope
            return credential

    async def authenticate(self, store, scope: str, credential: str) -> str:
        if len(credential) != 43 or not credential.isascii():
            raise MiniAppSessionError("Panel credential rejected")
        async with self.lock:
            expected = self.verifier
            if self.scope != scope:
                data = await store.async_load()
                expected = (data or {}).get("verifier")
            verifier = self._digest(scope, credential)
            if not isinstance(expected, str) or not secrets.compare_digest(expected, verifier):
                raise MiniAppSessionError("Panel credential rejected")
            self.verifier, self.scope = verifier, scope
            return verifier
