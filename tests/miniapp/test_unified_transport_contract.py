"""Behavioural baseline for the production preview route (no network/native spawn).

The legacy transport has its own historical proof obligations. These tests
exercise the runtime-bound transport using in-memory reservation and I/O fakes.
"""
from __future__ import annotations

import asyncio
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "miniapp" / "tools"))
from optionf_pr1a_replay import _load_component_module


def _fixture():
    media = _load_component_module(str(ROOT), "media_transport")
    process = SimpleNamespace(returncode=None)
    calls = []
    runtime = SimpleNamespace(preview_media_owner=None, call_recovery_required=False)
    owner = SimpleNamespace(process=process, ready=True, released=False,
                            opened=asyncio.Event(), inactive=asyncio.Event(),
                            terminal_cause=None)
    owner.opened.set()

    def admission():
        calls.append("admit")
        return process

    def request(callback, *, expected_process):
        assert expected_process is process
        assert callable(callback)
        calls.append("preview")
        runtime.preview_media_owner = owner
        return owner

    async def stop(which):
        assert which is owner
        calls.append("stop")
        owner.ready, owner.released = False, True
        return True

    runtime.require_preview_admission = admission
    runtime.request_preview = request
    runtime.async_stop_preview = stop
    runtime.preview_local_recovery_confirmed = lambda candidate: False

    def executor(fn, *args):
        # Deliberately never execute filesystem or device operations.
        assert fn in (media._write_preview_sdp, media._remove_local_sdp)
        calls.append("sdp-write" if fn is media._write_preview_sdp else "sdp-remove")
        done = asyncio.get_running_loop().create_future()
        done.set_result(None)
        return done

    transport = media.ComelitEntranceMediaTransport(
        SimpleNamespace(async_add_executor_job=executor), None,
        entry=None, device_uuid="", vip_token="", oauth=None, runtime=runtime,
    )

    async def shim_start():
        calls.append("shim-start")

    async def shim_stop():
        calls.append("shim-stop")

    transport._async_start_video_recovery_shim = shim_start
    transport._async_stop_video_recovery_shim = shim_stop
    return media, transport, runtime, owner, calls


async def _forbid(*args, **kwargs):
    raise AssertionError("unified preview must not negotiate or spawn another native process")


def test_unified_preview_reuses_runtime_reservation_without_another_process():
    async def scenario():
        media, transport, runtime, owner, calls = _fixture()
        with patch.object(asyncio, "create_subprocess_exec", _forbid):
            await transport.async_start("entrance")
            await transport.async_start("entrance")
            assert transport.preview_owner is owner and transport.active
            assert calls == ["admit", "shim-start", "sdp-write", "preview"]
            await transport.async_stop()
            assert transport.preview_teardown_confirmed
            assert calls == ["admit", "shim-start", "sdp-write", "preview",
                             "stop", "shim-stop", "sdp-remove"]
    asyncio.run(scenario())


def test_unified_preview_dispatch_failure_has_no_legacy_fallback():
    async def scenario():
        media, transport, runtime, owner, calls = _fixture()
        def failed_request(callback, *, expected_process):
            assert expected_process is owner.process
            calls.append("preview")
            # A write can have an ambiguous outcome after reserving a channel.
            runtime.preview_media_owner = owner
            raise OSError("synthetic transport write failure")

        runtime.request_preview = failed_request
        with patch.object(asyncio, "create_subprocess_exec", _forbid):
            try:
                await transport.async_start("entrance")
            except OSError:
                pass
            else:
                raise AssertionError("exception must propagate, not fall back")
            assert transport.preview_owner is owner
            assert not transport.preview_teardown_confirmed
            assert calls == ["admit", "shim-start", "sdp-write", "preview"]
            await transport.async_stop()
            assert transport.preview_teardown_confirmed
    asyncio.run(scenario())


def test_rejected_unified_admission_does_not_start_media():
    async def scenario():
        media, transport, runtime, owner, calls = _fixture()
        def rejected():
            calls.append("reject")
            raise RuntimeError("synthetic admission failure")

        runtime.require_preview_admission = rejected
        with patch.object(asyncio, "create_subprocess_exec", _forbid):
            try:
                await transport.async_start("entrance")
            except RuntimeError as err:
                assert str(err) == "synthetic admission failure"
            else:
                raise AssertionError("admission failure must propagate")
            assert calls == ["reject"]
            assert runtime.preview_media_owner is None
            assert not transport.active
    asyncio.run(scenario())


def test_runtime_less_production_transport_fails_closed():
    async def scenario():
        media, transport, _, _, _ = _fixture()
        try:
            media.ComelitEntranceMediaTransport(
                transport._hass, None, entry=None, device_uuid="",
                vip_token="", oauth=None, runtime=None,
            )
        except TypeError as err:
            assert "persistent runtime" in str(err)
        else:
            raise AssertionError("standalone production transport must not be constructible")
    asyncio.run(scenario())


def test_unconfirmed_unified_stop_preserves_owner_and_blocks_next_start():
    async def scenario():
        media, transport, runtime, owner, calls = _fixture()
        await transport.async_start("entrance")
        attempts = 0

        async def unconfirmed(which):
            nonlocal attempts
            assert which is owner
            attempts += 1
            owner.ready = False
            return False

        runtime.async_stop_preview = unconfirmed
        try:
            await transport.async_stop()
        except media.ComelitMediaTransportError:
            pass
        else:
            raise AssertionError("unconfirmed stop must fail closed")
        assert transport.preview_owner is owner
        assert not transport.preview_teardown_confirmed
        try:
            await transport.async_start("entrance")
        except media.ComelitMediaTransportError:
            pass
        else:
            raise AssertionError("unreleased reservation cannot admit another preview")
        assert calls.count("preview") == 1
        assert attempts == 1
    asyncio.run(scenario())


def test_failed_dispatch_without_new_reservation_does_not_claim_old_owner():
    async def scenario():
        media, transport, runtime, old, _ = _fixture()
        runtime.preview_media_owner = old

        def rejected(callback, *, expected_process):
            raise OSError("no new reservation")

        runtime.request_preview = rejected
        try:
            await transport.async_start("entrance")
        except OSError:
            pass
        else:
            raise AssertionError("dispatch failure must propagate")
        assert runtime.preview_media_owner is old
        assert transport.preview_owner is None
        await transport.async_stop()
        assert runtime.preview_media_owner is old
        assert not transport.preview_teardown_confirmed

    asyncio.run(scenario())


def test_cancelled_preview_sdp_write_remains_tracked_until_cleanup():
    async def scenario():
        media, transport, runtime, owner, calls = _fixture()
        write = asyncio.get_running_loop().create_future()
        cleaned = []
        original = transport._hass.async_add_executor_job

        def executor(fn, *args):
            if fn is media._write_preview_sdp:
                cleaned.append("write")
                return write
            assert fn is media._remove_local_sdp
            cleaned.append("remove")
            return original(fn, *args)

        transport._hass.async_add_executor_job = executor
        start = asyncio.create_task(transport.async_start("entrance"))
        await asyncio.sleep(0)
        assert transport._preview_sdp_write is write
        start.cancel()
        try:
            await start
        except asyncio.CancelledError:
            pass
        else:
            raise AssertionError("cancelled start must propagate")
        assert not write.cancelled() and transport._preview_sdp_write is write
        assert "preview" not in calls
        stop = asyncio.create_task(transport.async_stop())
        await asyncio.sleep(0)
        assert not stop.done() and cleaned == ["write"]
        write.set_result(None)
        await stop
        assert cleaned == ["write", "remove"]
        assert transport._preview_sdp_write is None
        assert transport._preview_sdp_cleanup is None
        assert not transport.preview_teardown_confirmed

    asyncio.run(scenario())


def test_cancelled_preview_sdp_cleanup_reuses_exact_pending_job():
    async def scenario():
        media, transport, runtime, owner, _ = _fixture()
        await transport.async_start("entrance")
        cleanup = asyncio.get_running_loop().create_future()
        original = transport._hass.async_add_executor_job
        removals = []

        def executor(fn, *args):
            if fn is media._remove_local_sdp:
                removals.append(fn)
                return cleanup
            return original(fn, *args)

        transport._hass.async_add_executor_job = executor
        stop = asyncio.create_task(transport.async_stop())
        await asyncio.sleep(0)
        assert transport._preview_sdp_cleanup is cleanup
        stop.cancel()
        try:
            await stop
        except asyncio.CancelledError:
            pass
        else:
            raise AssertionError("cancelled cleanup must propagate")
        assert not cleanup.cancelled()
        assert transport.preview_owner is owner
        assert not transport.preview_teardown_confirmed
        retry = asyncio.create_task(transport.async_stop())
        await asyncio.sleep(0)
        assert len(removals) == 1
        cleanup.set_result(None)
        await retry
        assert len(removals) == 1
        assert transport.preview_teardown_confirmed

    asyncio.run(scenario())


def test_ring_observation_is_scoped_to_the_current_preview_reservation():
    async def scenario():
        media, transport, runtime, old, calls = _fixture()
        old.call_handoff = True
        await transport.async_start("entrance")
        assert transport.ring_observed
        await transport.async_stop()
        assert not transport.ring_observed
        # Late evidence on a released reservation cannot attribute a new preview.
        old.call_handoff = True
        assert not transport.ring_observed

    asyncio.run(scenario())


def test_sdp_readiness_requires_owner_and_running_recovery_shim(tmp_path):
    async def scenario():
        media, transport, runtime, owner, _ = _fixture()
        path = tmp_path / "synthetic.sdp"
        path.write_text("synthetic loopback-only SDP")
        owner.ready = False
        owner.opened.clear()
        shim = SimpleNamespace(running=True)

        async def start_shim():
            transport._video_recovery_shim = shim

        transport._async_start_video_recovery_shim = start_shim
        with patch.object(media, "_MEDIA_LOCAL_SDP_FILE", path):
            task = asyncio.create_task(transport.async_start("entrance"))
            # The file exists before the native reservation confirms readiness.
            for _ in range(10):
                await asyncio.sleep(0)
                if runtime.preview_media_owner is owner:
                    break
            assert runtime.preview_media_owner is owner and not task.done()
            assert not transport.local_sdp_ready
            owner.ready = True
            owner.opened.set()
            await task
            assert transport.local_sdp_ready
            shim.running = False
            assert not transport.local_sdp_ready
    asyncio.run(scenario())


def test_preview_sdp_contains_only_local_receive_ports_and_codecs(monkeypatch):
    media = _load_component_module(str(ROOT), "media_transport")
    packets = []
    monkeypatch.setattr(media, "_MEDIA_RUN_DIR", Path("/unused"))
    monkeypatch.setattr(media.Path, "mkdir", lambda *_a, **_kw: None)
    monkeypatch.setattr(media, "_atomic_write", lambda path, data: packets.append(data))
    media._write_preview_sdp()
    assert len(packets) == 5
    for port, packet in zip((18699, 18799, 18899, 18999), packets[1:]):
        viewer_sdp = packet.decode("ascii")
        assert f"m=video {port} RTP/AVP 99\r\n" in viewer_sdp
        assert "m=audio" not in viewer_sdp
        assert viewer_sdp.count("c=IN IP4 127.0.0.1") == 1
    sdp = packets[0].decode("ascii")
    assert sdp.count("c=IN IP4 127.0.0.1") == 1
    assert "m=video 18299 RTP/AVP 99\r\n" in sdp
    assert "m=audio 18108 RTP/AVP 8\r\n" in sdp
    assert "a=fmtp:99 packetization-mode=1\r\n" in sdp
    assert "a=rtpmap:8 PCMA/8000/1\r\n" in sdp
    assert sdp.count("a=recvonly") == 2
    assert "a=ssrc" not in sdp


def test_start_is_rejected_while_ready_owner_stop_is_still_in_flight():
    async def scenario():
        media, transport, runtime, old, calls = _fixture()
        await transport.async_start("entrance")
        entered = asyncio.Event()
        release = asyncio.Event()

        async def delayed_stop(which):
            assert which is old
            entered.set()
            await release.wait()
            old.ready, old.released = False, True
            return True

        runtime.async_stop_preview = delayed_stop
        stop = asyncio.create_task(transport.async_stop())
        await entered.wait()
        assert transport.active and transport.preview_owner is old
        before = list(calls)
        try:
            await transport.async_start("entrance")
        except media.ComelitMediaTransportError as exc:
            assert str(exc) == "media_teardown_not_confirmed"
        else:
            raise AssertionError("ready owner must not bypass in-flight stop guard")
        assert calls == before
        assert transport.preview_owner is old and not old.released
        release.set()
        await stop
        assert transport.preview_teardown_confirmed

        fresh = SimpleNamespace(process=old.process, ready=True, released=False,
                                opened=asyncio.Event(), inactive=asyncio.Event())
        fresh.opened.set()
        def request(callback, *, expected_process):
            assert expected_process is old.process
            calls.append("fresh-preview")
            runtime.preview_media_owner = fresh
            return fresh
        runtime.request_preview = request
        await transport.async_start("entrance")
        assert transport.preview_owner is fresh
        assert calls.count("preview") == 1 and calls.count("fresh-preview") == 1
    asyncio.run(scenario())


def test_status_subscriptions_and_notifications_are_bounded():
    async def scenario():
        media, transport, runtime, _, _ = _fixture()
        registered, unsubscribed, events = [], [], []
        def subscribe(cb):
            registered.append(cb)
            return lambda: unsubscribed.append(cb)
        runtime.async_add_status_listener = subscribe

        class Timer:
            cancelled = False
            def __init__(self, callback):
                self.callback = callback
            def cancel(self):
                self.cancelled = True

        class Clock:
            now = 0.0
            timers = []
            def time(self):
                return self.now
            def call_later(self, delay, callback):
                assert delay > 0
                t = Timer(callback)
                self.timers.append(t)
                return t

        clock = Clock()
        remove_first = transport.async_add_status_listener(lambda: events.append("first"))
        remove_second = transport.async_add_status_listener(lambda: events.append("second"))
        assert len(registered) == 1
        with patch.object(media.asyncio, "get_running_loop", lambda: clock):
            registered[0]()
            assert sorted(events) == ["first", "second"]
            clock.now = 0.1
            for _ in range(10):
                registered[0]()
            assert len(clock.timers) == 1
            assert len(events) == 2
            pending = clock.timers[0]
            clock.now = 1.0
            pending.callback()
            assert sorted(events) == ["first", "first", "second", "second"]
            assert transport._status_notify_handle is None
            remove_first()
            assert not unsubscribed
            clock.now = 1.1
            registered[0]()
            assert len(clock.timers) == 2
            second_pending = clock.timers[-1]
            remove_second()
            assert second_pending.cancelled
            assert transport._status_notify_handle is None
            assert unsubscribed == registered
            remove_second()
            assert len(unsubscribed) == 1
    asyncio.run(scenario())


def test_new_preview_resets_progress_from_the_previous_session():
    async def scenario():
        _, transport, runtime, old, _ = _fixture()
        await transport.async_start("entrance")
        transport._observe_preview_progress("P80_VIDEO_RTP_PACKETS=7")
        assert transport.video_packet_count == 7
        await transport.async_stop()
        fresh = SimpleNamespace(process=old.process, ready=True, released=False,
                                opened=asyncio.Event(), inactive=asyncio.Event())
        fresh.opened.set()
        def request(callback, *, expected_process):
            runtime.preview_media_owner = fresh
            return fresh
        runtime.request_preview = request
        await transport.async_start("entrance")
        assert transport.preview_owner is fresh
        assert transport.video_packet_count == 0
        assert transport.last_video_progress_monotonic is None
        assert not transport.video_forwarding
    asyncio.run(scenario())


def test_unified_manager_uses_one_runtime_for_two_leases_and_never_pauses_listener():
    async def scenario():
        _, transport, runtime, old, calls = _fixture()
        manager_module = _load_component_module(str(ROOT), "media_session")

        class Listener:
            attached_media_busy = False
            preview_transport_ready = True
            media_paused = False
            async def async_pause_for_media(self):
                raise AssertionError("unified preview must never pause the persistent listener")
            async def async_resume_after_media(self):
                raise AssertionError("unified preview must never resume another listener")
            async def async_cancel_listener_recovery_for_media(self):
                raise AssertionError("unified preview must not cancel listener recovery")

        manager = manager_module.ComelitMediaSessionManager(
            Listener(), transport, requires_listener_pause=False,
        )
        try:
            a = await manager.async_acquire(panel="entrance", reason="camera")
            b = await manager.async_acquire(panel="entrance", reason="recording")
            assert a["active"] and b["active"] and b["listener_paused"] is False
            assert b["leases"] == {"camera": 1, "recording": 1}
            assert calls.count("preview") == 1
            await manager.async_release(reason="camera")
            assert manager.active and transport.preview_owner is old
            assert calls.count("stop") == 0
            status = await manager.async_release(reason="recording")
            assert status["phase"] == manager_module.MEDIA_PHASE_INACTIVE
            assert calls.count("stop") == 1
            assert transport.preview_teardown_confirmed
        finally:
            await manager.async_shutdown()
    asyncio.run(scenario())


def test_unified_supervisor_dispatches_explicit_ambiguous_door_once():
    async def scenario():
        supervisor_module = _load_component_module(str(ROOT), "supervisor")
        intent = object()
        calls = []

        async def unknown_result(door, *, event_id=None, preview_intent=None):
            calls.append((door, event_id, preview_intent))
            return {"state": "UNKNOWN_OUTCOME", "physical_effect_asserted": False,
                    "automatic_retry_allowed": False}

        runtime = SimpleNamespace(
            running=True, listener_ready=True,
            capture_entrance_door_intent=lambda: intent,
            async_open_door=unknown_result,
        )
        supervisor = supervisor_module.ComelitRuntimeSupervisor(
            SimpleNamespace(), runtime, entry=SimpleNamespace(),
        )
        supervisor._state = supervisor_module.LISTENER_STATE_READY
        result = await supervisor.async_open_entrance_door(event_id="one-test")
        assert result["state"] == "UNKNOWN_OUTCOME"
        assert not result["physical_effect_asserted"] and not result["automatic_retry_allowed"]
        assert calls == [(supervisor_module.DOOR_ENTRANCE, "one-test", intent)]
        gate = await supervisor.async_open_gate_door(event_id="gate-test")
        assert gate["state"] == "UNKNOWN_OUTCOME"
        assert calls == [
            (supervisor_module.DOOR_ENTRANCE, "one-test", intent),
            (supervisor_module.DOOR_GATE, "gate-test", None),
        ]

    asyncio.run(scenario())


def test_unified_supervisor_status_keeps_retired_keys_without_reading_media_shadow():
    supervisor_module = _load_component_module(str(ROOT), "supervisor")
    def forbidden():
        raise AssertionError("retired standalone media ledger must not supply status")
    runtime = SimpleNamespace(
        running=True, listener_ready=True, preview_transport_ready=True,
        status=lambda: {"running": True, "listener_ready": True, "attached_media_busy": False},
    )
    supervisor = supervisor_module.ComelitRuntimeSupervisor(
        SimpleNamespace(), runtime, entry=SimpleNamespace(),
        ring_shadow=SimpleNamespace(snapshot_view=forbidden),
    )
    supervisor._state = supervisor_module.LISTENER_STATE_READY
    status = supervisor.status()
    assert status["ring_episode"] is None
    assert status["media_paused"] is False
    assert status["recovery_pending"] is False
    assert status["recovery_attempts"] == status["recovery_deadline_seconds"] == 0
    assert status["preview_transport_ready"] is True


def test_unified_manager_rejects_retired_pause_option():
    import pytest
    manager_module = _load_component_module(str(ROOT), "media_session")
    with pytest.raises(ValueError, match="standalone listener pause"):
        manager_module.ComelitMediaSessionManager(
            SimpleNamespace(), SimpleNamespace(), requires_listener_pause=True,
        )
