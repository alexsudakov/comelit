"""Regression tests for local media teardown before listener recovery.

Uses the public session boundary plus a real transport stop method; no network,
HA reload, live Ring or native helper is invoked.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
import sys
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "miniapp" / "tools"))
from optionf_pr1a_replay import _load_component_module


class Listener:
    def __init__(self):
        self.media_paused = False
        self.resume_count = 0
        self.proofs = []

    async def async_pause_for_media(self):
        self.media_paused = True

    async def async_resume_after_media(self):
        self.resume_count += 1
        self.media_paused = False

    async def async_confirm_media_owner_released(self, **values):
        self.proofs.append(values)


class ExitDuringCleanupTransport:
    """Simulates a dead native process with async cleanup still running."""
    def __init__(self, *, fail_cleanup=False):
        self.active = False
        self.stop_called = False
        self.cleanup_finished = asyncio.Event()
        self.cleanup_allowed = asyncio.Event()
        self.fail_cleanup = fail_cleanup

    async def async_start(self, panel):
        self.active = True

    async def async_stop(self):
        self.stop_called = True
        self.active = False  # native already exited
        await self.cleanup_allowed.wait()
        if self.fail_cleanup:
            raise RuntimeError("local_cleanup_failed")
        self.cleanup_finished.set()


def test_native_exit_does_not_resume_listener_before_transport_cleanup():
    async def run():
        media = _load_component_module(str(ROOT), "media_session")
        listener = Listener()
        transport = ExitDuringCleanupTransport()
        manager = media.ComelitMediaSessionManager(listener, transport)
        await manager.async_acquire(panel="entrance", reason="camera")
        transport.active = False  # process exits before background cleanup
        release = asyncio.create_task(manager.async_release(reason="camera"))
        try:
            for _ in range(100):
                if transport.stop_called:
                    break
                await asyncio.sleep(0)
            assert transport.stop_called
            assert listener.resume_count == 0
            assert listener.proofs == []
        finally:
            transport.cleanup_allowed.set()
        await release
        assert transport.cleanup_finished.is_set()
        assert listener.resume_count == 1
        assert listener.proofs[0]["teardown_confirmed"] is True
        assert manager.phase == media.MEDIA_PHASE_INACTIVE
    asyncio.run(run())


def test_failed_cleanup_after_native_exit_never_issues_release_proof():
    async def run():
        media = _load_component_module(str(ROOT), "media_session")
        listener = Listener()
        transport = ExitDuringCleanupTransport(fail_cleanup=True)
        transport.cleanup_allowed.set()
        manager = media.ComelitMediaSessionManager(listener, transport)
        await manager.async_acquire(panel="entrance", reason="camera")
        transport.active = False
        await manager.async_release(reason="camera")
        assert transport.stop_called
        assert listener.resume_count == 0
        assert listener.proofs == []
        assert manager.phase == media.MEDIA_PHASE_ERROR
        assert listener.media_paused
    asyncio.run(run())


def test_failed_start_still_requires_cleanup_even_when_native_inactive():
    class FailedStartTransport(ExitDuringCleanupTransport):
        async def async_start(self, panel):
            self.active = False
            raise RuntimeError("failed_to_start")
    async def run():
        media = _load_component_module(str(ROOT), "media_session")
        listener = Listener()
        transport = FailedStartTransport(fail_cleanup=True)
        transport.cleanup_allowed.set()
        manager = media.ComelitMediaSessionManager(listener, transport)
        try:
            await manager.async_acquire(panel="entrance", reason="camera")
        except media.ComelitMediaSessionError:
            pass
        else:
            raise AssertionError("start unexpectedly succeeded")
        assert transport.stop_called
        assert manager.phase == media.MEDIA_PHASE_ERROR
        assert listener.resume_count == 0
        assert listener.proofs == []
    asyncio.run(run())






class UnconfirmedMarkerTransport:
    """Transport whose stop marker failed: the channel is not proven released."""

    def __init__(self):
        self.active = False
        self.start_calls = 0
        self.stop_calls = 0

    async def async_start(self, panel):
        self.start_calls += 1
        self.active = True

    async def async_stop(self):
        self.stop_calls += 1
        self.active = False
        # mirrors media_transport.async_stop() when _touch_stop failed
        raise RuntimeError("media_teardown_not_confirmed")


def test_an_unconfirmed_marker_stop_keeps_the_reopen_gate_closed():
    """No inactive state, no listener resume, no second owner.

    This is the physical failure of 2026-11-22: the helper stopped, the marker
    was never confirmed, the session still reported a clean release and the
    reopening camera was admitted onto a channel the device still held.
    """

    async def run():
        media = _load_component_module(str(ROOT), "media_session")
        listener = Listener()
        transport = UnconfirmedMarkerTransport()
        manager = media.ComelitMediaSessionManager(listener, transport)

        await manager.async_acquire(panel="entrance", reason="camera")
        assert manager.phase == media.MEDIA_PHASE_ACTIVE

        await manager.async_release(reason="camera")

        # fail closed: explicit error, not a false inactive
        assert manager.phase == media.MEDIA_PHASE_ERROR, manager.phase
        assert manager.status()["last_error"], manager.status()
        # the listener is not resumed next to an unproven release
        assert listener.resume_count == 0
        assert listener.proofs == []

        # and the reopen gate stays shut for a new upstream owner
        try:
            await manager.async_acquire(panel="entrance", reason="camera")
        except media.ComelitMediaSessionError as exc:
            assert str(exc) == "media_teardown_unconfirmed", str(exc)
        else:
            raise AssertionError(
                "a new media owner was admitted after an unconfirmed stop"
            )
        assert transport.start_calls == 1

    asyncio.run(run())
