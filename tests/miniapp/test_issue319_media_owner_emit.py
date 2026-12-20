"""Issue #319 Ring dispatch and owner-bound media lifecycle."""

from __future__ import annotations

import asyncio
from pathlib import Path
import sys
import time
import types


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "miniapp" / "tools"))
from optionf_pr1a_replay import _FakeProcess, _load_component_module, _media_instance


runtime_mod = _load_component_module(str(ROOT), "runtime")
FIXTURES = ROOT / "tests" / "miniapp" / "fixtures" / "optionf_pr1a"


def _lines(name: str) -> list[str]:
    return (FIXTURES / name).read_text(encoding="utf-8").splitlines()


def _ring(generation: int) -> list[str]:
    return [
        f"P128_RING_ADOPTED={generation}",
        "V4_RING_OBSERVED=true",
        "V4_RING_DIRECTION=DEVICE_TO_CLIENT",
        "V4_RING_KIND=CALL_INIT",
        "V4_RING_DOOR=entrance",
        "V4_RING_SOURCE=00000643",
        "V4_RING_RAW_PAYLOAD_EMITTED=false",
    ]


def _listener():
    events = []
    tasks = []
    commands = []
    hass = types.SimpleNamespace(
        bus=types.SimpleNamespace(async_fire=lambda kind, data: events.append((kind, data)))
    )

    def start_task(hass, coro, name):
        task = asyncio.create_task(coro, name=name)
        tasks.append(task)
        return task

    runtime = runtime_mod.ComelitRingRuntime(
        hass, None,
        entry=types.SimpleNamespace(async_create_background_task=start_task),
        device_uuid="", vip_token="", oauth=None,
    )
    runtime._listener_ready.set()
    process = types.SimpleNamespace(
        stdout=asyncio.StreamReader(),
        returncode=None,
        stdin=types.SimpleNamespace(is_closing=lambda: False, write=commands.append),
    )
    runtime._process = process
    reader = asyncio.create_task(runtime._async_read_output(process))
    yield_to_reader = asyncio.sleep

    async def dispatch(*lines):
        if lines:
            process.stdout.feed_data(("\n".join(lines) + "\n").encode())
            await yield_to_reader(0)
            if reader.done():
                await reader
        else:
            process.stdout.feed_eof()
            await reader

    return runtime, dispatch, events, tasks, commands


def test_listener_delivers_ring_and_updates_call_state_during_preview_stop(monkeypatch):
    sleeps = []

    async def scenario():
        boundary = asyncio.Event()
        runtime, dispatch, events, tasks, commands = _listener()

        async def advance(seconds):
            sleeps.append(seconds)
            await boundary.wait()

        monkeypatch.setattr(runtime_mod.asyncio, "sleep", advance)
        observed = []

        async def start_media(event, *, owner):
            observed.append((event["event_id"], owner))
            return True

        runtime.set_ring_media_coordinator(
            types.SimpleNamespace(async_start_for_ring=start_media)
        )
        await dispatch("P135_TRANSPORT_GUARD=PASS", "P128_CONTROL_READY=true",
                       "P135_RESERVATION_RECOVERY=NO_STALE", "V4_RING_LISTENER_READY=true")
        preview = runtime.request_preview(lambda line: None)
        await dispatch("P128_PREVIEW=1 active")
        assert preview.ready
        await dispatch("P128_PREVIEW=1 stopping", *_ring(1), *_ring(1))
        assert not preview.ready and not preview.finished.is_set()
        assert len(events) == 1
        event_type, payload = events[0]
        assert event_type == runtime_mod.EVENT_RING
        assert payload["door"] == "entrance"
        assert payload["kind"] == "CALL_INIT"
        assert payload["direction"] == "DEVICE_TO_CLIENT"
        assert payload["source"] == "00000643"
        assert payload["timestamp"]
        assert runtime.call_status()["state"] == "ringing"
        assert runtime.call_status()["event_id"] == payload["event_id"]
        assert observed == []

        await dispatch("P128_PREVIEW=1 active", "P128_PREVIEW=1 released", *_ring(2), *_ring(1))
        assert preview.released and not preview.ready
        assert commands == [b"open 1\n"]
        assert len(events) == 2
        second = events[-1][1]["event_id"]
        assert second != payload["event_id"]
        assert runtime.call_status()["event_id"] == second
        await dispatch("P128_ATTACHED_OWNER=2", "P128_ATTACHED_ACTIVE=2")
        await tasks[-1]
        assert observed == [(second, runtime.attached_media_owner)]
        await dispatch("P128_CALL_RELEASED=1", "P128_ATTACHED_TERMINAL=2")
        assert runtime.call_status()["state"] == "ringing"

        before_watchdog = runtime.call_status()
        assert before_watchdog["state"] == "ringing"
        assert before_watchdog["event_id"] == second
        assert before_watchdog["last_error"] is None
        handoff = runtime._attached_call_handoff
        boundary.set()
        await runtime._call_state_timeout_task
        assert sleeps == [120.0, 120.0]
        assert runtime.call_status() == before_watchdog
        assert runtime._attached_call_handoff == handoff
        assert len(events) == 2 and commands == [b"open 1\n"]
        # The previous generation is not a terminal for the current call.
        await dispatch("P128_CALL_RELEASED=1")
        assert runtime.call_status() == before_watchdog
        # A scoped release still ends the call after the diagnostic boundary.
        await dispatch("P128_CALL_RELEASED=2")
        assert runtime.call_status()["state"] == "idle"
        assert runtime.call_status()["event_id"] is None
        assert runtime.call_status()["last_error"] is None
        assert len(events) == 2 and commands == [b"open 1\n"]
        await dispatch()

    asyncio.run(scenario())


def test_stop_revokes_readiness_and_delayed_markers_and_cleanup_are_owner_bound():
    async def scenario():
        runtime, dispatch, _, _, commands = _listener()
        await dispatch("P128_CONTROL_READY=true", "P128_ATTACHED_OWNER=1", "P128_ATTACHED_ACTIVE=1")
        old = runtime.attached_media_owner
        assert old.ready and runtime.attached_media_open
        assert not await runtime.async_stop_attached_media(0, owner=old)
        assert not runtime.attached_media_open and runtime.attached_media_busy
        assert old.stopping and not old.finished.is_set()
        assert old.inactive.is_set()
        assert not await runtime.async_wait_attached_media_open(0.1)
        assert not await runtime.async_wait_attached_media_closed(0)
        await dispatch("R42_MEDIA_CHANNEL_CLOSED=true", "P128_ATTACHED_ACTIVE=1", "P128_ATTACHED_OWNER=2")
        assert not runtime.attached_media_open and runtime.attached_media_owner is old
        await dispatch("P134_ATTACHED_CLOSE_CONFIRMED=2")
        assert not await runtime.async_stop_attached_media(0, owner=old)
        await dispatch("P134_ATTACHED_CLOSE_CONFIRMED=1")
        assert await runtime.async_stop_attached_media(0, owner=old)
        assert not old.finished.is_set() and not old.released and runtime.attached_media_busy
        await dispatch("P128_ATTACHED_TERMINAL=1", "P128_ATTACHED_OWNER=2", "P128_ATTACHED_ACTIVE=2")
        current = runtime.attached_media_owner
        await dispatch("P128_ATTACHED_TERMINAL=1", "P128_ATTACHED_OWNER=1", "P128_ATTACHED_ACTIVE=1")
        assert await runtime.async_stop_attached_media(0.1, owner=old)
        assert not await runtime.async_wait_attached_media_closed(0)
        assert commands == [b"attached-stop 1\n"]
        assert current is runtime.attached_media_owner and current.ready
        assert runtime.attached_media_busy and runtime.attached_media_open
        await dispatch()

    asyncio.run(scenario())


def test_native_auto_due_defers_only_for_current_attached_viewers_and_warm_lease():
    async def scenario():
        runtime, dispatch, events, _, commands = _listener()
        attached_mod = _load_component_module(str(ROOT), "attached_media")

        async def start_media(event, *, owner):
            return True

        runtime.set_ring_media_coordinator(
            types.SimpleNamespace(async_start_for_ring=start_media)
        )
        await dispatch(
            "P128_CONTROL_READY=true", "P136_APP_EXIT_READY=true", *_ring(1),
            "P128_ATTACHED_OWNER=1", "P128_ATTACHED_ACTIVE=1",
        )
        owner = runtime.attached_media_owner
        session = attached_mod.ComelitAttachedRingMediaSession(
            types.SimpleNamespace(owner=owner, active=True)
        )
        runtime.set_call_auto_deferral(session.defers_call_auto_completion)
        session.set_call_auto_reconsider(runtime.reconsider_call_auto_completion)
        await session.async_acquire(panel="entrance", reason="ring")
        await session.async_acquire(panel="entrance", reason="camera_view")
        await session.async_release(reason="camera_view", owner=owner)
        assert commands == []
        for _ in range(2):
            await session.async_acquire(
                panel="entrance", reason="miniapp_attached_view", owner=owner,
                require_active=True,
            )
        await dispatch("P136_CALL_AUTO_DUE=1")
        await session.async_release(reason="miniapp_attached_view", owner=owner)
        assert commands == [] and owner.ready
        await session.async_acquire(
            panel="entrance", reason="miniapp_webcodecs_park", owner=owner,
            require_active=True, warm_until=asyncio.get_running_loop().time() + 60,
        )
        await session.async_release(reason="miniapp_attached_view", owner=owner)
        assert commands == [] and owner.ready
        # At expiry the timer rechecks before it takes the controller lock
        # to remove the park lease. A stale held lease cannot defer the call.
        session._warm_until = asyncio.get_running_loop().time()
        session.reconsider_call_auto_completion()
        assert commands == [b"call-auto 1\n"]
        await session.async_release(reason="miniapp_webcodecs_park", owner=owner)
        assert commands == [b"call-auto 1\n"]
        assert runtime.call_active and runtime.attached_media_busy
        assert not owner.ready and not owner.finished.is_set()
        await dispatch("P136_CALL_AUTO_DUE=1", "P134_ATTACHED_CLOSE_CONFIRMED=1")
        assert commands == [b"call-auto 1\n"]
        assert runtime.call_active and not owner.released
        await dispatch("P128_CALL_RELEASED=1", "P128_ATTACHED_TERMINAL=1",
                       *_ring(2), "P136_CALL_AUTO_DUE=1")
        assert len(events) == 2 and commands == [b"call-auto 1\n"]
        await dispatch("P136_CALL_AUTO_DUE=2")
        assert commands == [b"call-auto 1\n", b"call-auto 2\n"]
        assert runtime.call_active
        event_id = runtime.call_status()["event_id"]
        await dispatch("P136_ATTACHED_EXIT_SENT=1")
        assert runtime.call_status()["state"] == "ringing"
        await dispatch("P136_ATTACHED_EXIT_SENT=2")
        assert runtime.call_status()["state"] == "ending"
        assert runtime.call_status()["event_id"] == event_id
        await dispatch("P136_ATTACHED_EXIT_UNCONFIRMED=2")
        assert runtime.call_status()["state"] == "error"
        assert runtime.call_status()["last_error"] == "hangup_unconfirmed"
        assert runtime.call_status()["event_id"] == event_id
        assert commands == [b"call-auto 1\n", b"call-auto 2\n"]
        await dispatch("P128_CALL_RELEASED=2")
        assert runtime.call_status()["state"] == "idle"
        assert not runtime.call_active
        await dispatch(
            "P139_AUDIO_READY=true", *_ring(3), "P128_ATTACHED_OWNER=3",
            "P128_ATTACHED_ACTIVE=3",
        )
        owner = runtime.attached_media_owner
        event_id = runtime.call_status()["event_id"]
        await dispatch("P139_AUDIO_TX=a3 1 1")
        assert owner.audio_tx_revision is None
        assert runtime.request_attached_answer(owner)
        assert not runtime.request_attached_answer(owner)
        assert commands[-2:] == [b"audio r a3\n", b"call-answer 3\n"]
        await dispatch("P139_CALL_ANSWERING=2", "P139_CALL_BOUND=3")
        assert runtime.call_status()["state"] == "ringing"
        await dispatch("P139_CALL_ANSWERING=3")
        assert runtime.call_status()["state"] == "answering"
        assert not runtime.call_status()["conversation_active"]
        await dispatch("P139_CALL_BOUND=3", "P139_AUDIO_TX=a3 1 1")
        assert runtime.call_status()["state"] == "in_call"
        assert runtime.call_status()["conversation_active"]
        assert runtime.call_status()["event_id"] == event_id
        assert runtime._call_state_timeout_task is None
        first, second = object(), object()
        assert owner.audio_mic is None
        assert not owner.audio_frame(first, bytes(320))
        assert owner.audio_claim_mic(first) == "ready"
        assert owner.audio_claim_mic(second) == "busy"
        await dispatch("P139_AUDIO_TX=a3 2 0")
        assert owner.audio_mic is None
        assert owner.audio_claim_mic(second) == "unavailable"
        await dispatch("P128_ATTACHED_STOPPING=3", "P136_ATTACHED_EXIT_SENT=3")
        assert runtime.call_status()["state"] == "ending"
        assert not runtime.call_status()["conversation_active"]
        assert runtime.call_status()["event_id"] == event_id
        assert runtime.attached_media_busy
        await dispatch("P128_CALL_RELEASED=3")
        assert runtime.call_status()["state"] == "idle"
        assert runtime.attached_media_busy
        await dispatch("P128_ATTACHED_TERMINAL=3")
        assert not runtime.attached_media_busy
        await dispatch()

    asyncio.run(scenario())


def test_legacy_media_reader_keeps_diagnostics_during_teardown():
    transport = _load_component_module(str(ROOT), "media_transport")
    instance, events, _, _ = _media_instance(transport, shadow_enabled=False)
    instance._stopping = True
    instance._session_started_at = 0.0
    asyncio.run(instance._async_read_output(_FakeProcess(_lines("03_media_owner_ring.golden.txt"))))
    assert instance.ring_observed
    assert instance._media_active.is_set()
    assert events == []


def test_production_preview_uses_the_listener_ring_reader():
    source = (ROOT / "custom_components" / "comelit" / "__init__.py").read_text(
        encoding="utf-8"
    )
    setup = source.split("media_transport = ComelitEntranceMediaTransport(", 1)[1]
    transport, setup = setup.split("media_manager = ComelitMediaSessionManager(", 1)
    assert "runtime=runtime" in transport
    assert "requires_listener_pause=False" in setup.split("attached_transport =", 1)[0]
    assert "set_ring_event_sink" not in source
    assert "media_manager.active" not in source


def test_ring_observed_is_scoped_to_the_current_session():
    transport = _load_component_module(str(ROOT), "media_transport")
    instance = object.__new__(transport.ComelitEntranceMediaTransport)
    instance._ring_observed = True
    instance._ring_observed_at = time.monotonic() - 5
    instance._session_started_at = time.monotonic() - 1
    assert instance.ring_observed is False
    instance._ring_observed_at = time.monotonic()
    assert instance.ring_observed is True


def test_preview_release_diagnostics_log_only_current_owner(caplog):
    caplog.set_level("INFO")

    async def scenario():
        runtime, dispatch, _, _, _ = _listener()
        await dispatch("P135_TRANSPORT_GUARD=PASS", "P128_CONTROL_READY=true",
                       "P135_RESERVATION_RECOVERY=NO_STALE", "V4_RING_LISTENER_READY=true")
        preview = runtime.request_preview(lambda line: None)
        await dispatch("P128_PREVIEW=1 active",
                       "P136_PREVIEW_CAUSE=2 LOCAL_STOP NONE NONE NONE OPEN_FLUSHED BEFORE_RTP",
                       "P136_PREVIEW_CAUSE=1 PEER_RELEASE SCOPED_FIN LONG EXTENDED OPEN_FLUSHED BEFORE_RTP",
                       "P128_PREVIEW=1 stopping",
                       "P136_PREVIEW_CAUSE=1 LOCAL_STOP NONE NONE NONE OPEN_FLUSHED BEFORE_RTP")
        await dispatch(
            "P130_PREVIEW_RELEASE_DIAG=2 9 0 9 9",
            "P130_PREVIEW_RELEASE_DIAG=1 x 0 0 0",
            "P130_PREVIEW_RELEASE_DIAG=1 5 1 3 2",
            "P128_PREVIEW_RELEASE_TIMEOUT=1 0000",
            "P128_PREVIEW=1 uncertain",
            "P130_PREVIEW_RELEASE_DIAG=1 9 0 9 9",
        )
        messages = [r.getMessage() for r in caplog.records]
        diagnostics = [msg for msg in messages if "preview control ACK" in msg]
        assert diagnostics == [
            "Comelit preview control ACK (seen=5, rejected=1, queued=3, flushed=2)"
        ]
        assert any("preview RELEASE unconfirmed" in msg for msg in messages)
        assert preview.finished.is_set() and not preview.released
        assert preview.terminal_cause == "PEER_RELEASE"
        assert sum("preview first terminal" in msg for msg in messages) == 1
        await dispatch()

    asyncio.run(scenario())
