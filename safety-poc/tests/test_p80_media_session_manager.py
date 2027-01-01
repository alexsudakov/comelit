#!/usr/bin/env python3
from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[2]
MODULE_PATH = ROOT / "custom_components" / "comelit" / "media_session.py"
spec = importlib.util.spec_from_file_location("comelit_media_session", MODULE_PATH)
media = importlib.util.module_from_spec(spec)
assert spec and spec.loader
spec.loader.exec_module(media)


class FakeListener:
    def __init__(self, events: list[str]) -> None:
        self._paused = False
        self.attached_media_busy = False
        self.events = events
        self.fail_resume = False

    @property
    def media_paused(self) -> bool:
        return self._paused

    async def async_pause_for_media(self) -> None:
        self.events.append("listener_pause")
        self._paused = True

    async def async_resume_after_media(self) -> None:
        self.events.append("listener_resume")
        if self.fail_resume:
            raise RuntimeError("resume failed")
        self._paused = False


class FakeTransport:
    def __init__(self, events: list[str]) -> None:
        self._active = False
        self.events = events
        self.fail_start = False
        self.fail_stop = False

    @property
    def active(self) -> bool:
        return self._active

    async def async_start(self, panel: str) -> None:
        self.events.append(f"media_start:{panel}")
        if self.fail_start:
            raise RuntimeError("start failed")
        self._active = True

    async def async_stop(self) -> None:
        self.events.append("media_stop")
        if self.fail_stop:
            raise RuntimeError("stop failed")
        self._active = False

    def simulate_process_exit(self) -> None:
        self.events.append("media_process_exit")
        self._active = False


class P80MediaSessionManagerTests(unittest.IsolatedAsyncioTestCase):
    def make_manager(
        self,
        *,
        hard_limit_seconds: float = media.MEDIA_SESSION_HARD_LIMIT_SECONDS,
        watch_interval_seconds: float = 0.01,
        task_factory: media.TaskFactory | None = None,
    ):
        events: list[str] = []
        listener = FakeListener(events)
        transport = FakeTransport(events)
        manager = media.ComelitMediaSessionManager(
            listener,
            transport,
            hard_limit_seconds=hard_limit_seconds,
            transport_watch_interval_seconds=watch_interval_seconds,
            task_factory=task_factory,
        )
        return manager, listener, transport, events

    async def test_attached_inbound_media_blocks_on_demand_pause(self) -> None:
        manager, listener, transport, events = self.make_manager()
        listener.attached_media_busy = True

        with self.assertRaisesRegex(
            media.ComelitMediaSessionError,
            "attached_inbound_media_busy",
        ):
            await manager.async_acquire(panel="entrance", reason="manual")

        self.assertFalse(listener.media_paused)
        self.assertFalse(transport.active)
        self.assertEqual(manager.phase, media.MEDIA_PHASE_INACTIVE)
        self.assertEqual(events, [])

    async def test_listener_is_never_paused_or_restarted_by_preview(self) -> None:
        manager, listener, transport, events = self.make_manager()

        await manager.async_acquire(panel="entrance", reason="manual")
        self.assertTrue(manager.active)
        self.assertFalse(listener.media_paused)
        self.assertEqual(events, ["media_start:entrance"])

        await manager.async_force_stop(reason="manual_off")
        self.assertFalse(manager.active)
        self.assertFalse(listener.media_paused)
        self.assertEqual(events[-1], "media_stop")
        self.assertNotIn("listener_pause", events)
        self.assertNotIn("listener_resume", events)
        self.assertEqual(manager.phase, media.MEDIA_PHASE_INACTIVE)

    async def test_new_lease_does_not_extend_absolute_deadline(self) -> None:
        manager, _, _, _ = self.make_manager()
        first = await manager.async_acquire(panel="entrance", reason="manual")
        await asyncio.sleep(0)
        second = await manager.async_acquire(panel="entrance", reason="snapshot")

        self.assertEqual(first["expires_at"], second["expires_at"])
        self.assertEqual(second["leases"], {"manual": 1, "snapshot": 1})

        await manager.async_force_stop(reason="test_cleanup")

    async def test_default_hard_limit_is_600_and_deadline_is_not_rearmed(
        self,
    ) -> None:
        created_tasks = []

        def task_factory(coro, name):
            task = asyncio.create_task(coro, name=name)
            created_tasks.append(task)
            return task

        manager, _, _, _ = self.make_manager(task_factory=task_factory)
        self.assertEqual(manager.hard_limit_seconds, 600)

        first = await manager.async_acquire(panel="entrance", reason="manual")
        first_deadline = manager._deadline_monotonic
        first_expires_at = manager._expires_at
        first_task_count = len(created_tasks)

        second = await manager.async_acquire(panel="entrance", reason="snapshot")

        self.assertEqual(manager.hard_limit_seconds, media.MEDIA_SESSION_HARD_LIMIT_SECONDS)
        self.assertEqual(first["expires_at"], second["expires_at"])
        self.assertEqual(manager._deadline_monotonic, first_deadline)
        self.assertEqual(manager._expires_at, first_expires_at)
        self.assertEqual(len(created_tasks), first_task_count)
        self.assertEqual(first_task_count, 2)
        self.assertIs(manager._expiry_task, created_tasks[0])
        self.assertIs(manager._watchdog_task, created_tasks[1])
        self.assertTrue(all(not task.done() for task in created_tasks))

        await manager.async_force_stop(reason="test_cleanup")
        await asyncio.gather(*created_tasks, return_exceptions=True)
        self.assertTrue(all(task.done() for task in created_tasks))

    async def test_last_lease_release_tears_down_without_listener_restart(self) -> None:
        manager, listener, _, events = self.make_manager()
        await manager.async_acquire(panel="entrance", reason="manual")
        await manager.async_acquire(panel="entrance", reason="snapshot")

        await manager.async_release(reason="snapshot")
        self.assertTrue(manager.active)
        self.assertFalse(listener.media_paused)

        await manager.async_release(reason="manual")
        self.assertFalse(manager.active)
        self.assertFalse(listener.media_paused)
        self.assertEqual(events[-1], "media_stop")
        self.assertNotIn("listener_pause", events)
        self.assertNotIn("listener_resume", events)

    async def test_failed_start_cleans_up_without_listener_restart(self) -> None:
        manager, listener, transport, events = self.make_manager()
        transport.fail_start = True

        with self.assertRaises(media.ComelitMediaSessionError):
            await manager.async_acquire(panel="entrance", reason="manual")

        self.assertFalse(listener.media_paused)
        self.assertFalse(transport.active)
        self.assertEqual(manager.phase, media.MEDIA_PHASE_INACTIVE)
        self.assertEqual(events, ["media_start:entrance", "media_stop"])

    async def test_failed_teardown_keeps_owner_fail_closed(self) -> None:
        manager, listener, transport, events = self.make_manager()
        await manager.async_acquire(panel="entrance", reason="manual")
        transport.fail_stop = True

        status = await manager.async_force_stop(reason="manual_off")

        self.assertEqual(status["phase"], media.MEDIA_PHASE_ERROR)
        self.assertFalse(listener.media_paused)
        self.assertTrue(transport.active)
        self.assertNotIn("listener_resume", events)

    async def test_hard_timeout_is_absolute_and_forces_teardown(self) -> None:
        manager, listener, transport, _ = self.make_manager(hard_limit_seconds=0.02)
        await manager.async_acquire(panel="entrance", reason="manual")
        await asyncio.sleep(0.06)

        self.assertEqual(manager.phase, media.MEDIA_PHASE_INACTIVE)
        self.assertFalse(listener.media_paused)
        self.assertFalse(transport.active)

    async def test_confirmed_transport_exit_cleans_up_before_hard_timeout(self) -> None:
        manager, listener, transport, events = self.make_manager(
            hard_limit_seconds=10,
            watch_interval_seconds=0.005,
        )
        await manager.async_acquire(panel="entrance", reason="manual")
        transport.simulate_process_exit()
        await asyncio.sleep(0.03)

        self.assertEqual(manager.phase, media.MEDIA_PHASE_INACTIVE)
        self.assertFalse(listener.media_paused)
        self.assertFalse(transport.active)
        self.assertIn("media_process_exit", events)
        self.assertEqual(events[-1], "media_stop")
        self.assertNotIn("listener_resume", events)

    async def test_unsupported_panel_fails_before_listener_pause(self) -> None:
        manager, listener, transport, events = self.make_manager()
        with self.assertRaises(media.ComelitMediaSessionError):
            await manager.async_acquire(panel="gate", reason="manual")
        self.assertFalse(listener.media_paused)
        self.assertFalse(transport.active)
        self.assertEqual(events, [])

    async def test_shutdown_stops_media_without_listener_restart(self) -> None:
        manager, listener, transport, events = self.make_manager()
        await manager.async_acquire(panel="entrance", reason="manual")

        await manager.async_shutdown()

        self.assertFalse(manager.active)
        self.assertFalse(transport.active)
        self.assertFalse(listener.media_paused)
        self.assertEqual(manager.phase, media.MEDIA_PHASE_INACTIVE)
        self.assertEqual(events[-1], "media_stop")
        self.assertNotIn("listener_resume", events)

    async def test_status_listener_observes_lifecycle_changes(self) -> None:
        manager, _, _, _ = self.make_manager()
        phases: list[str] = []
        remove = manager.async_add_status_listener(lambda: phases.append(manager.phase))

        await manager.async_acquire(panel="entrance", reason="manual")
        await manager.async_force_stop(reason="manual_off")
        remove()

        self.assertIn(media.MEDIA_PHASE_STARTING, phases)
        self.assertIn(media.MEDIA_PHASE_ACTIVE, phases)
        self.assertIn(media.MEDIA_PHASE_STOPPING, phases)
        self.assertEqual(phases[-1], media.MEDIA_PHASE_INACTIVE)


if __name__ == "__main__":
    unittest.main()
