from __future__ import annotations

import asyncio
import logging
import types

import pytest

from test_controller_runtime import ROOT, _load


@pytest.mark.parametrize("mode", ["reopen", "unload", "refused", "missing_diag", "busy", "cleanup_failed"])
def test_p470_preopen_deadline_recovers_only_exact_clean_owner(monkeypatch, mode, caplog):
    load_component = _load(ROOT / "tests/miniapp/tools/optionf_pr1a_replay.py", "_p470_replay")._load_component_module
    runtime_mod = load_component(str(ROOT), "runtime")
    supervisor_mod = load_component(str(ROOT), "supervisor")
    transport_mod = load_component(str(ROOT), "media_transport")
    manager_mod = load_component(str(ROOT), "media_session")

    async def scenario():
        runtime = runtime_mod.ComelitRingRuntime(None, None, entry=None, device_uuid="", vip_token="", oauth=None)
        supervisor = supervisor_mod.ComelitRuntimeSupervisor(None, runtime, entry=None)
        supervisor._task = runtime._task = types.SimpleNamespace(done=lambda: False)
        supervisor._state = supervisor_mod.LISTENER_STATE_READY
        commands = []
        loop = asyncio.get_running_loop()
        transport = None

        def child(fail=False):
            child_process = types.SimpleNamespace(returncode=None)
            def write(data):
                commands.append((child_process, data))
                action, generation = data.decode().split()
                if action == "open":
                    if fail:
                        if mode != "missing_diag":
                            loop.call_soon(runtime._observe_media_control, child_process,
                                f"P470_PREVIEW_STEP={generation} INVITE 6000 6000 FLUSHED NONE NONE NONE 0 NONE 0 -1")
                        loop.call_soon(runtime._observe_media_control, child_process,
                            f"P136_PREVIEW_CAUSE={generation} STEP_DEADLINE NONE NONE NONE BEFORE_OPEN BEFORE_RTP")
                        loop.call_soon(runtime._observe_media_control, child_process,
                            f"P128_PREVIEW={generation} uncertain")
                    else:
                        loop.call_soon(runtime._observe_media_control, child_process,
                            f"P128_PREVIEW={generation} active")
                elif action == "preview-recover":
                    assert transport._preview_cleanup_confirmed
                    assert not transport.active
                elif action == "stop":
                    loop.call_soon(runtime._observe_media_control, child_process,
                        f"P128_PREVIEW={generation} released")
                else:
                    pytest.fail(f"unexpected command {action}")
            child_process.stdin = types.SimpleNamespace(is_closing=lambda: False, write=write)
            return child_process

        def prove(p, *, complete=True):
            runtime._process = p
            runtime._listener_ready.set()
            for marker in ("P135_TRANSPORT_GUARD=PASS", "P128_CONTROL_READY=true",
                           "P135_RESERVATION_RECOVERY=LOCAL_STALE_CLEARED"):
                runtime._observe_media_control(p, marker)
            if complete:
                runtime._observe_media_control(p, "V4_RING_LISTENER_READY=true")
            else:
                assert not runtime.preview_transport_ready

        p1 = child(fail=True)
        prove(p1)
        async def io_noop():
            return None
        def executor_job(*args):
            return asyncio.create_task(io_noop())
        transport = transport_mod.ComelitEntranceMediaTransport(
            types.SimpleNamespace(async_add_executor_job=executor_job), None,
            entry=None, device_uuid="", vip_token="", oauth=None, runtime=runtime,
            preview_dispatch_ready=lambda: supervisor.preview_transport_ready,
            preview_recovery_request=supervisor.request_preview_recovery,
        )
        class Shim:
            running = True
            async def async_stop(self):
                if mode == "cleanup_failed":
                    raise RuntimeError("synthetic cleanup failure")
                self.running = False
        async def shim_start():
            transport._video_recovery_shim = Shim()
        monkeypatch.setattr(transport, "_async_start_video_recovery_shim", shim_start)
        manager = manager_mod.ComelitMediaSessionManager(supervisor, transport)
        if mode == "busy":
            await supervisor._lifecycle_lock.acquire()
        try:
            with pytest.raises(manager_mod.ComelitMediaSessionError):
                await manager.async_acquire(panel="entrance", reason="test_p470")
        finally:
            if mode == "busy":
                supervisor._lifecycle_lock.release()
        owner = runtime.preview_media_owner
        assert owner.finished.is_set() and not owner.released and manager.phase == "error"
        calls = [d for _, d in commands if d.startswith(b"open ")]
        assert len(calls) == 1
        recovery = [d for _, d in commands if d.startswith(b"preview-recover ")]
        if mode in {"missing_diag", "busy", "cleanup_failed"}:
            assert recovery == []
            return
        assert len(recovery) == 1
        assert not runtime.request_preview_recovery(owner)
        assert not runtime._door_dispatch_allowed(p1)
        # Foreign/malformed results cannot clear the barrier or authorize retirement.
        runtime._observe_media_control(child(), f"P470_PREVIEW_RECOVERY={owner.generation} ACCEPTED")
        runtime._observe_media_control(p1, f"P470_PREVIEW_RECOVERY={owner.generation} INVALID")
        assert owner.preview_recovery_result is None
        if mode == "refused":
            runtime._observe_media_control(p1, f"P470_PREVIEW_RECOVERY={owner.generation} REFUSED_BUSY")
            assert owner.preview_recovery_result == "REFUSED_BUSY"
            assert runtime._door_dispatch_allowed(p1)
            assert not manager.preview_recovery_confirmed
            assert not runtime.request_preview_recovery(owner)
            return
        runtime._observe_media_control(p1, f"P470_PREVIEW_RECOVERY={owner.generation} ACCEPTED")
        runtime._observe_media_control(p1, "P136_PREVIEW_CONTROL_CLOSED=true")
        assert not runtime.preview_transport_ready and not runtime._door_dispatch_allowed(p1)
        assert not manager.preview_recovery_confirmed
        assert not owner.released
        p1.returncode = 0
        p2 = child()
        prove(p2, complete=False)
        assert not manager.preview_recovery_confirmed
        runtime._observe_media_control(p2, "V4_RING_LISTENER_READY=true")
        assert manager.preview_recovery_confirmed and manager.phase == "inactive"
        assert not owner.released and not transport.preview_teardown_confirmed
        assert len([d for _, d in commands if d.startswith(b"open ")]) == 1
        if mode == "unload":
            await manager.async_shutdown()
            assert manager.phase == "inactive" and not owner.released
            assert len(commands) == 2  # OPEN plus cooperative recovery, no remote stop/reopen
        else:
            await manager.async_acquire(panel="entrance", reason="new_explicit_intent")
            assert runtime.preview_media_owner is not owner and not owner.released
            assert manager.active
            assert len([d for _, d in commands if d.startswith(b"open ")]) == 2
            await manager.async_force_stop(reason="test_cleanup")

    with caplog.at_level(logging.INFO):
        asyncio.run(scenario())
    if mode != "missing_diag":
        assert any("Comelit preview negotiation" in rec.getMessage() for rec in caplog.records)


@pytest.mark.parametrize("mode", ["healthy", "malformed", "stale", "post_open", "local_stop", "ring", "door", "cooldown"])
def test_p470_native_recovery_refuses_unproven_or_competing_operation(monkeypatch, mode, caplog):
    runtime_mod = _load(ROOT / "tests/miniapp/tools/optionf_pr1a_replay.py", "_p470_gate")._load_component_module(str(ROOT), "runtime")
    async def scenario():
        runtime = runtime_mod.ComelitRingRuntime(None, None, entry=None, device_uuid="", vip_token="", oauth=None)
        commands = []
        p = types.SimpleNamespace(returncode=None, stdin=types.SimpleNamespace(is_closing=lambda: False, write=commands.append))
        runtime._process = p
        runtime._listener_ready.set()
        for marker in ("P135_TRANSPORT_GUARD=PASS", "P128_CONTROL_READY=true",
                       "P135_RESERVATION_RECOVERY=NO_STALE", "V4_RING_LISTENER_READY=true"):
            runtime._observe_media_control(p, marker)
        owner = runtime.request_preview(lambda _: None)
        gen = owner.generation
        diag = f"P470_PREVIEW_STEP={gen} INVITE 6000 6000 FLUSHED NONE NONE NONE 0 NONE 0 -1"
        if mode == "malformed":
            diag = f"P470_PREVIEW_STEP={gen} SECRET_VALUE 6000 999999 FLUSHED NONE NONE NONE 900 NONE 0 -1"
        elif mode == "stale":
            diag = diag.replace(f"={gen} ", f"={gen + 1} ")
        runtime._observe_media_control(p, diag)
        cause = "LOCAL_STOP" if mode == "local_stop" else "STEP_DEADLINE"
        open_state = "OPEN_FLUSHED" if mode == "post_open" else "BEFORE_OPEN"
        runtime._observe_media_control(p, f"P136_PREVIEW_CAUSE={gen} {cause} NONE NONE NONE {open_state} BEFORE_RTP")
        runtime._observe_media_control(p, f"P128_PREVIEW={gen} uncertain")
        if mode == "ring":
            tracker = types.SimpleNamespace(state="ringing", active=True)
            monkeypatch.setattr(runtime, "_call_state_tracker", lambda: tracker)
        if mode == "cooldown":
            runtime._preview_recovery_last_attempt = runtime_mod.monotonic()
        if mode == "door":
            await runtime._door_lock.acquire()
        try:
            allowed = runtime.request_preview_recovery(owner)
        finally:
            if mode == "door":
                runtime._door_lock.release()
        assert allowed is (mode == "healthy")
        assert len(commands) == (2 if mode == "healthy" else 1)
        assert not owner.released
    with caplog.at_level(logging.INFO):
        asyncio.run(scenario())
    assert all("SECRET_VALUE" not in rec.getMessage() for rec in caplog.records)
