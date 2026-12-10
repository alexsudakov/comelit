from __future__ import annotations

from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
COMPONENT = ROOT / "custom_components" / "comelit"
if str(COMPONENT) not in sys.path:
    sys.path.insert(0, str(COMPONENT))

from call_state import (  # noqa: E402
    CALL_STATE_ERROR,
    CALL_STATE_IDLE,
    CALL_STATE_RINGING,
    CALL_STATES,
    ComelitCallStateTracker,
)


class CallStateTrackerTests(unittest.TestCase):
    def test_initial_state_is_idle(self) -> None:
        tracker = ComelitCallStateTracker()
        snapshot = tracker.snapshot()

        self.assertEqual(snapshot.state, CALL_STATE_IDLE)
        self.assertIsNone(snapshot.panel)
        self.assertIsNone(snapshot.event_id)
        self.assertIsNone(snapshot.started_at)
        self.assertFalse(snapshot.conversation_active)
        self.assertIsNone(snapshot.last_error)

    def test_begin_ring_preserves_only_safe_identity(self) -> None:
        tracker = ComelitCallStateTracker()

        changed = tracker.begin(
            panel="entrance",
            event_id="event-123",
            started_at="2026-09-24T19:00:00+00:00",
        )

        self.assertTrue(changed)
        snapshot = tracker.snapshot()
        self.assertEqual(snapshot.state, CALL_STATE_RINGING)
        self.assertEqual(snapshot.panel, "entrance")
        self.assertEqual(snapshot.event_id, "event-123")
        self.assertEqual(snapshot.started_at, "2026-09-24T19:00:00+00:00")
        self.assertFalse(snapshot.conversation_active)
        self.assertIsNone(snapshot.last_error)

    def test_gate_is_a_valid_call_panel(self) -> None:
        tracker = ComelitCallStateTracker()
        tracker.begin(
            panel="gate",
            event_id="gate-event",
            started_at="2026-09-24T19:00:00+00:00",
        )
        self.assertEqual(tracker.snapshot().panel, "gate")

    def test_invalid_panel_fails_closed(self) -> None:
        tracker = ComelitCallStateTracker()
        with self.assertRaisesRegex(ValueError, "unsupported_call_panel"):
            tracker.begin(
                panel="unknown",
                event_id="event",
                started_at="2026-09-24T19:00:00+00:00",
            )

    def test_remote_release_is_authoritative_terminal_boundary(self) -> None:
        tracker = ComelitCallStateTracker()
        tracker.begin(
            panel="entrance",
            event_id="event-123",
            started_at="2026-09-24T19:00:00+00:00",
        )

        self.assertTrue(tracker.remote_release())
        snapshot = tracker.snapshot()
        self.assertEqual(snapshot.state, CALL_STATE_IDLE)
        self.assertIsNone(snapshot.panel)
        self.assertIsNone(snapshot.event_id)
        self.assertIsNone(snapshot.started_at)

    def test_listener_failure_is_bounded_and_only_applies_to_active_call(self) -> None:
        tracker = ComelitCallStateTracker()
        self.assertFalse(tracker.fail_active("listener_failure"))

        tracker.begin(
            panel="entrance",
            event_id="event-123",
            started_at="2026-09-24T19:00:00+00:00",
        )
        self.assertTrue(tracker.fail_active("listener_failure"))
        snapshot = tracker.snapshot()
        self.assertEqual(snapshot.state, CALL_STATE_ERROR)
        self.assertEqual(snapshot.last_error, "listener_failure")

        with self.assertRaisesRegex(ValueError, "unsupported_call_error"):
            fresh = ComelitCallStateTracker()
            fresh.begin(
                panel="entrance",
                event_id="event-456",
                started_at="2026-09-24T19:00:00+00:00",
            )
            fresh.fail_active("raw_exception_text")

    def test_future_full_duplex_states_are_reserved_but_not_synthesized(self) -> None:
        self.assertEqual(
            CALL_STATES,
            (
                "idle",
                "ringing",
                "answering",
                "in_call",
                "ending",
                "error",
            ),
        )


class CallStateIntegrationContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.runtime = (COMPONENT / "runtime.py").read_text(encoding="utf-8")
        cls.sensor = (COMPONENT / "sensor.py").read_text(encoding="utf-8")
        cls.const = (COMPONENT / "const.py").read_text(encoding="utf-8")

    def test_runtime_begins_only_non_synthetic_ring_state(self) -> None:
        self.assertIn('event.get("synthetic") is not True', self.runtime)
        self.assertIn("self._call_state_tracker().begin(", self.runtime)

    def test_runtime_terminal_state_comes_from_remote_release_markers(self) -> None:
        import asyncio
        import types

        tools = str(ROOT / "tests" / "miniapp" / "tools")
        if tools not in sys.path:
            sys.path.insert(0, tools)
        from optionf_pr1a_replay import _FakeProcess, _load_component_module

        runtime = _load_component_module(str(ROOT), "runtime")
        events = []
        hass = types.SimpleNamespace(
            bus=types.SimpleNamespace(async_fire=lambda kind, data: events.append(kind))
        )

        def adopted(generation):
            return [
                f"P128_RING_ADOPTED={generation}",
                "V4_RING_OBSERVED=true",
                "V4_RING_DIRECTION=DEVICE_TO_CLIENT",
                "V4_RING_KIND=CALL_INIT",
                "V4_RING_DOOR=entrance",
                "V4_RING_SOURCE=00000643",
                "V4_RING_RAW_PAYLOAD_EMITTED=false",
            ]

        async def run(release):
            entry = types.SimpleNamespace(
                async_create_background_task=lambda hass, coro, name: asyncio.create_task(coro)
            )
            instance = runtime.ComelitRingRuntime(
                hass, None, entry=entry, device_uuid="", vip_token="", oauth=None
            )
            process = _FakeProcess([
                *adopted(1), *adopted(2),
                "R37_REMOTE_RELEASE_OBSERVED=true",
                "R64_TERMINAL_REMOTE_RELEASE_OBSERVED=true",
                f"P128_CALL_RELEASED={release}",
            ])
            instance._process = process
            await instance._async_read_output(process)
            instance._cancel_call_state_timeout()
            return instance.call_status()["state"]

        self.assertEqual(asyncio.run(run(1)), CALL_STATE_RINGING)
        self.assertEqual(asyncio.run(run(2)), CALL_STATE_IDLE)
        self.assertEqual(events.count(runtime.EVENT_RING), 4)

    def test_watchdog_is_diagnostic_for_current_active_call(self) -> None:
        import asyncio
        import types
        from unittest.mock import Mock, patch

        tools = str(ROOT / "tests" / "miniapp" / "tools")
        if tools not in sys.path:
            sys.path.insert(0, tools)
        from optionf_pr1a_replay import _load_component_module

        runtime = _load_component_module(str(ROOT), "runtime")

        async def run():
            hass = types.SimpleNamespace()
            entry = types.SimpleNamespace(
                async_create_background_task=lambda hass, coro, name: asyncio.create_task(coro)
            )
            instance = runtime.ComelitRingRuntime(
                hass, None, entry=entry, device_uuid="", vip_token="", oauth=None
            )
            tracker = instance._call_state_tracker()
            tracker.begin(panel="entrance", event_id="watchdog-old", started_at="t0")
            instance._attached_media_open.set()
            instance._attached_media_busy.set()
            instance._attached_call_handoff = True
            boundary = Mock()
            with patch.object(runtime, "_CALL_STATE_TIMEOUT_SECONDS", 0), \
                    patch.object(instance, "_shadow_hook", types.SimpleNamespace(
                        note_watchdog_boundary_crossed=boundary)), \
                    patch.object(instance, "_notify_status") as notify:
                before = instance.call_status()
                with self.assertLogs(runtime._LOGGER, level="WARNING") as log:
                    instance._schedule_call_state_timeout("watchdog-old")
                    task = instance._call_state_timeout_task
                    await task
                self.assertIn("call state unchanged", " ".join(log.output))
                self.assertEqual(instance.call_status(), before)
                self.assertEqual(tracker.state, CALL_STATE_RINGING)
                self.assertTrue(instance.attached_media_busy)
                self.assertTrue(instance.attached_call_handoff)
                self.assertIsNone(instance._call_state_timeout_task)
                boundary.assert_called_once_with()
                notify.assert_not_called()

                # The old event cannot affect a new call or consume its watchdog.
                tracker.begin(panel="entrance", event_id="watchdog-new", started_at="t1")
                before = instance.call_status()
                await instance._async_expire_call_state("watchdog-old")
                self.assertEqual(instance.call_status(), before)
                boundary.assert_called_once_with()
                notify.assert_not_called()

                # A terminal event can still end a call after the watchdog.
                self.assertTrue(tracker.remote_release())
                self.assertEqual(tracker.state, CALL_STATE_IDLE)

                # Actual loss, unlike elapsed time, still produces error.
                tracker.begin(panel="entrance", event_id="watchdog-loss", started_at="t2")
                self.assertTrue(tracker.fail_active("listener_failure"))
                await instance._async_expire_call_state("watchdog-loss")
                self.assertEqual(tracker.state, CALL_STATE_ERROR)
                self.assertEqual(tracker.snapshot().last_error, "listener_failure")
                boundary.assert_called_once_with()
                self.assertTrue(tracker.remote_release())
                self.assertEqual(tracker.state, CALL_STATE_IDLE)

        asyncio.run(run())

    def test_media_close_does_not_end_call_state(self) -> None:
        close_block = self.runtime.split(
            'if line == "R42_MEDIA_CHANNEL_CLOSED=true":', 1
        )[1].split("continue", 1)[0]
        self.assertIn("self._attached_media_open.clear()", close_block)
        self.assertIn("self._notify_status()", close_block)
        self.assertNotIn("remote_release", close_block)
        self.assertNotIn("_call_state.reset", close_block)

    def test_no_frontend_or_runtime_wallclock_call_timeout(self) -> None:
        tracker = (COMPONENT / "call_state.py").read_text(encoding="utf-8")
        combined = tracker + "\n" + self.runtime
        self.assertNotIn("call_timeout", combined)
        self.assertNotIn("ring_timeout", combined)

    def test_sensor_identity_and_attributes_are_stable(self) -> None:
        self.assertIn('CALL_STATE_UNIQUE_ID = "comelit_call_state"', self.const)
        self.assertIn('CALL_STATE_ENTITY_ID = "sensor.comelit_call_state"', self.const)
        self.assertIn("class ComelitCallStateSensor", self.sensor)
        for attribute in (
            '"panel"',
            '"event_id"',
            '"started_at"',
            '"media_attached"',
            '"conversation_active"',
            '"last_error"',
        ):
            self.assertIn(attribute, self.sensor)


if __name__ == "__main__":
    unittest.main()
