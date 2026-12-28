from __future__ import annotations

import asyncio
import importlib
import importlib.util
import json
from pathlib import Path
import sys
import types
import socket
import subprocess

import pytest


_HELPER_PATH = Path(__file__).with_name("test_controller_runtime.py")
_HELPER_NAME = "comelit_test_controller_runtime_multiview"
_spec = importlib.util.spec_from_file_location(_HELPER_NAME, _HELPER_PATH)
assert _spec is not None and _spec.loader is not None
base = importlib.util.module_from_spec(_spec)
sys.modules[_HELPER_NAME] = base
_spec.loader.exec_module(base)


def test_registry_reserves_four_independent_slots_and_rejoins_only_after_retirement():
    async def run():
        registry = base.webcodecs_mod.WebCodecsSessionRegistry()
        entity = "camera.comelit_entrance"
        panel = await registry.acquire(entity, attached_principal=("panel", None))
        telegram = [
            await registry.acquire(entity, attached_principal=("telegram", i))
            for i in (100, 101, 102)
        ]
        assert [x.attached_slot for x in [*telegram, panel]] == [0, 1, 2, 3]
        assert registry.active_count() == 4
        for principal in (("telegram", 103), ("telegram", 100), ("panel", None), ("ha", "ha-user"), None):
            with pytest.raises(base.webcodecs_mod.WebCodecsSourceError, match="session_limit"):
                await registry.acquire(entity, attached_principal=principal)
        await telegram[1].mark_closing()
        got_wait = asyncio.Event()
        async def closing():
            got_wait.set()
        rejoin = asyncio.create_task(registry.acquire(
            entity, attached_principal=("telegram", 101), on_wait=closing,
        ))
        await asyncio.wait_for(got_wait.wait(), timeout=1)
        assert not rejoin.done()
        await telegram[1].release()
        replaced = await asyncio.wait_for(rejoin, timeout=1)
        assert replaced.attached_slot == 1
        await telegram[1].release()
        assert registry.active_count() == 4
        for lease in (telegram[0], telegram[2], replaced, panel):
            await lease.release()
        assert registry.active_count() == 0
        ordinary = await registry.acquire(entity)
        with pytest.raises(base.webcodecs_mod.WebCodecsSourceError, match="session_limit"):
            await registry.acquire(entity, attached_principal=("panel", None))
        await ordinary.release()
        ha = await registry.acquire(entity, attached_principal=("ha", "ha-user"))
        assert ha.attached_slot == 0
        panel = await registry.acquire(entity, attached_principal=("panel", None))
        assert panel.attached_slot == 3
        await ha.release()
        await panel.release()
        available = await registry.acquire(
            entity, attached_principal=("telegram", 104), attached_slots=(1, 2, 3),
        )
        assert available.attached_slot == 1
        await available.release()
        with pytest.raises(base.webcodecs_mod.WebCodecsSourceError, match="bootstrap_not_ready"):
            await registry.acquire(entity, attached_principal=("panel", None), attached_slots=(0, 1, 2))
    asyncio.run(run())


def test_four_authenticated_ring_viewers_share_native_upstream_and_one_answer(monkeypatch):
    controller, hass = base._controller(surveillance_label="Outside")
    controller.set_entry(base._ConfigEntry(options={
        "panel_enabled": True, "miniapp_enabled": True,
        "miniapp_bot_id": "12345678",
        "miniapp_allowed_user_ids": "424242,424243,424244,424245",
        "miniapp_surveillance_label": "Outside",
    }))
    manager, _ = base._install_webcodecs_entrance_runtime(hass)
    coordinator = base._install_attached_ring_coordinator(hass, inbound_call=True)
    transport = coordinator.attached_transport
    runtime = hass.data[base.controller_mod.DOMAIN][base.controller_mod.DATA_RUNTIMES]["entry-1"]
    runtime_mod = base._load(
        base.ROOT / "tests/miniapp/tools/optionf_pr1a_replay.py", "_multiview_runtime"
    )._load_component_module(str(base.ROOT), "runtime")
    registry = base.webcodecs_mod.WebCodecsSessionRegistry()
    monkeypatch.setattr(base.webcodecs_mod, "SESSION_REGISTRY", registry)
    opened = []

    class Request(dict, base._FakeRequest):
        def __init__(self, token):
            base._FakeRequest.__init__(self, {}, token=token)
            self.query = {"av_independent": "1"}

    class Socket(base._CaptureWebSocket):
        instances = []
        next_first = base._attached_command()

        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.inbox = asyncio.Queue()

        async def __anext__(self):
            return await self.inbox.get()

        def command(self, value):
            self.inbox.put_nowait(base._FakeWSMessage(
                base.views_mod.WSMsgType.TEXT, json.dumps(value, separators=(",", ":")),
            ))

        def binary(self, value):
            self.inbox.put_nowait(base._FakeWSMessage(base.views_mod.WSMsgType.BINARY, value))

        def peer_close(self):
            self.inbox.put_nowait(base._FakeWSMessage(base.views_mod.WSMsgType.CLOSE))

    class Source(base._AsyncUnitSource):
        async def __anext__(self):
            if self.units:
                return self.units.pop(0)
            await asyncio.Event().wait()

    async def open_sdp(path):
        opened.append(path)
        return Source([unit async for unit in base._single_webcodecs_unit(path)])

    monkeypatch.setattr(base.views_mod.web, "WebSocketResponse", Socket)
    monkeypatch.setattr(base.webcodecs_mod, "open_h264_sdp_access_unit_source", open_sdp)
    entrance = "camera.comelit_entrance"

    def messages(sock, kind):
        return [row for row in base._json_texts(sock) if row["type"] == kind]

    async def wait(predicate):
        return await base._wait_for(predicate, ticks=200)

    async def run():
        owner = runtime_mod.NativeMediaReservation(None, 41)
        owner.ready = True
        owner.audio_scope = "a41"
        commands = []
        owner.audio_command = lambda cmd, data: commands.append((cmd, data)) or True
        transport.owner = runtime.attached_media_owner = owner
        answers = []
        ends = []

        def answer(candidate):
            assert candidate is owner
            if candidate.answer_requested:
                return False
            candidate.answer_requested = True
            answers.append(candidate)
            candidate.call_phase = "in_call"
            candidate.audio_tx_revision = 7
            candidate.audio_rx = "ready"
            candidate.audio_notify()
            return True

        async def end(candidate):
            assert candidate is owner
            ends.append(candidate)
            return True

        runtime.request_attached_answer = answer
        runtime.async_exit_attached_call = end
        scope = controller.panel_scope
        store = base._PanelStore()
        credential = await controller.panel.pair(store, scope, controller.panel.issue(scope))
        verifier = await controller.panel.authenticate(store, scope, credential)
        panel_token, _ = controller.sessions.panel_session(verifier)
        tokens = [controller.sessions.create(uid, 12345678)[0] for uid in (424242, 424243, 424244, 424245)]
        view = base.views_mod.MiniAppCameraWebCodecsView(controller)
        tasks = []

        ha_requests = []

        async def open_view(token=None, *, ha=False):
            index = len(Socket.instances)
            if ha:
                request = base._HAEntranceRequest()
                request["hass_user"].id = "ha-user"
                ha_requests.append(request)
                coroutine = base.views_mod.HAEntranceWebCodecsView(controller).get(request, entrance)
            else:
                coroutine = view.get(Request(token), entrance)
            task = asyncio.create_task(coroutine)
            tasks.append(task)
            sock = await wait(lambda: len(Socket.instances) > index and Socket.instances[index])
            return task, sock

        try:
            unbound = types.SimpleNamespace(
                native_owner=owner, control_identity=None, released=False,
                session=coordinator.attached_session,
            )
            assert not controller.attached_control_current(unbound)
            assert not controller.request_attached_answer("ring-1", unbound)
            request = base._HAEntranceRequest()
            request["hass_user"].id = None
            with pytest.raises(base.views_mod.web.HTTPForbidden):
                await base.views_mod.HAEntranceWebCodecsView(controller).get(request, entrance)
            assert registry.active_count() == 0 and not opened
            clients = []
            for token in [panel_token, *tokens[:3]]:
                task, sock = await open_view(token)
                await wait(lambda: bool(messages(sock, "hello")) and len(sock.binaries) == 1)
                clients.append((task, sock))
            assert registry.active_count() == 4
            assert len(set(opened)) == 4
            assert set(opened) == {str(transport.miniapp_slot_sdp_path(i)) for i in range(4)}
            assert transport.miniapp_active_slots == {0, 1, 2, 3}
            assert transport.start_calls == 0 and not manager.acquire_calls
            assert coordinator.attached_session.status()["miniapp_attached_viewers"] == 4
            assert all(messages(sock, "intercom_media_ready")[0]["audio_tx"] is False
                       for _, sock in clients)
            assert all(messages(sock, "intercom_media_ready")[0]["binding"] is None
                       for _, sock in clients)
            assert not answers and not owner.audio_mic_enabled

            # Fifth principal and another tab of the same principal are refused.
            for token in (tokens[3], tokens[0]):
                denied, sock = await open_view(token)
                await asyncio.wait_for(denied, timeout=2)
                assert messages(sock, "error") == [{
                    "type": "error", "code": "attached_webcodecs_session_limit",
                }]
            denied, ha_sock = await open_view(ha=True)
            await asyncio.wait_for(denied, timeout=2)
            assert messages(ha_sock, "error") == [{
                "type": "error", "code": "attached_webcodecs_session_limit",
            }]
            assert len(opened) == 4

            # First user's explicit Answer wins. Concurrent answer is refused;
            # only that same authenticated user receives the transmission binding.
            winner = clients[2][1]
            observer = clients[0][1]
            winner.command({"type": "answer"})
            await wait(lambda: messages(winner, "answer_result"))
            observer.command({"type": "answer"})
            await wait(lambda: messages(observer, "answer_result"))
            assert answers == [owner]
            assert messages(winner, "answer_result")[0]["accepted"] is True
            assert messages(observer, "answer_result")[0]["accepted"] is False
            await wait(lambda: any(m.get("binding") == 7 for m in messages(winner, "audio")))
            assert all(m.get("binding") is None and not m.get("tx")
                       for _, sock in clients if sock is not winner
                       for m in messages(sock, "audio"))
            assert not owner.audio_mic_enabled
            observer.command({"type": "audio", "v": 1, "action": "claim", "binding": 7})
            observer.binary(b"\xa1" + bytes(320))
            await wait(lambda: any(m.get("mic") == "unavailable" for m in messages(observer, "audio")))
            assert not owner.audio_mic_enabled
            assert not any(cmd == "t" for cmd, _ in commands)

            winner.command({"type": "audio", "v": 1, "action": "claim", "binding": 7})
            await wait(lambda: owner.audio_mic is winner and owner.audio_mic_enabled)
            winner.binary(b"\xa1" + bytes(320))
            await wait(lambda: any(cmd == "t" for cmd, _ in commands))

            # An authorized observer may explicitly listen (never automatically).
            listener = clients[3][1]
            listener.command({"type": "audio", "v": 1, "action": "listen"})
            await wait(lambda: any(m.get("subscribed") for m in messages(listener, "audio")))
            owner.audio_notify(bytes(320))
            await wait(lambda: b"\xa1" + bytes(320) in listener.binaries)

            # Observer hangup cannot terminate the winner's call or mute it.
            observer.command({"type": "hangup"})
            await wait(lambda: messages(observer, "hangup_result"))
            assert messages(observer, "hangup_result")[0]["released"] is False
            assert not ends and owner.audio_mic is winner
            # Use another observer's explicit app exit: only its sink retires.
            listener.command({"type": "app_exit"})
            await asyncio.wait_for(clients[3][0], timeout=2)
            await wait(lambda: registry.active_count() == 3)
            assert messages(listener, "app_exit_result")[0] == {
                "type": "app_exit_result", "released": True, "release_scope": "viewer",
            }
            assert not ends and owner.audio_mic is winner
            assert transport.miniapp_active_slots == {0, 1, 3}
            ha_task, ha_sock = await open_view(ha=True)
            ha_ready = await wait(lambda: messages(ha_sock, "intercom_media_ready"))
            assert ha_ready[0]["binding"] is None and not ha_ready[0]["audio_tx"]
            await wait(lambda: len(ha_sock.binaries) == 1)
            assert transport.miniapp_active_slots == {0, 1, 2, 3}
            ha_request = ha_requests[-1]
            # Read access alone never authorizes an observer to park a call.
            park_request = base._HAEntranceRequest(signed=False)
            park_request["hass_user"].id = "ha-user"
            park_request.query["event_id"] = "ring-1"
            with pytest.raises(base.views_mod.web.HTTPConflict):
                await base.views_mod.HAEntranceWebCodecsView(controller).post(park_request, entrance)
            ha_request["hass_user"].permissions.check_entity = lambda *_: False
            with pytest.raises(base.views_mod.web.HTTPForbidden):
                await asyncio.wait_for(ha_task, timeout=3)
            await wait(lambda: registry.active_count() == 3)
            assert transport.miniapp_active_slots == {0, 1, 3}
            assert owner.audio_mic is winner and not ends

            # Also exercise revocation that does not alter cached permissions:
            # disable the user, remove the token/user record and token rotation.
            for revoke in ("disabled_user", "deleted_user", "revoked_token"):
                revoked_task, revoked_socket = await open_view(ha=True)
                await wait(lambda: len(revoked_socket.binaries) == 1)
                revoked_request = ha_requests[-1]
                token_id = revoked_request["hass_refresh_token_id"]
                if revoke == "disabled_user":
                    revoked_request["hass_user"].is_active = False
                elif revoke == "deleted_user":
                    base._HA_TEST_REFRESH_TOKENS.pop(token_id)
                else:
                    # Token now absent while the request retains its cached user.
                    base._HA_TEST_REFRESH_TOKENS[token_id] = None
                with pytest.raises(base.views_mod.web.HTTPForbidden):
                    await asyncio.wait_for(revoked_task, timeout=3)
                await wait(lambda: registry.active_count() == 3)
                assert transport.miniapp_active_slots == {0, 1, 3}
                assert owner.audio_mic is winner and not ends

            # Revoking one observer's authenticated session only retires that sink.
            controller.sessions.delete(tokens[0])
            with pytest.raises(base.views_mod.web.HTTPForbidden):
                await asyncio.wait_for(clients[1][0], timeout=3)
            await wait(lambda: registry.active_count() == 2)
            assert transport.miniapp_active_slots == {1, 3}
            assert owner.audio_mic is winner and not ends

            # A socket drop releases only the mic for that socket, not the
            # answering principal. Rejoining the same user is not a takeover.
            winner.command({"type": "app_exit"})
            await asyncio.wait_for(clients[2][0], timeout=2)
            assert messages(winner, "app_exit_result")[0] == {
                "type": "app_exit_result", "released": True, "release_scope": "viewer",
            }
            await wait(lambda: registry.active_count() == 1)
            assert owner.audio_mic is None and not ends
            rejoin_task, rejoin = await open_view(tokens[1])
            ready = await wait(lambda: messages(rejoin, "intercom_media_ready"))
            assert ready[0]["binding"] == 7 and ready[0]["audio_tx"] is True
            assert owner.audio_mic is None
            rejoin.command({"type": "hangup"})
            await asyncio.wait_for(rejoin_task, timeout=2)
            assert ends == [owner]
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await wait(lambda: registry.active_count() == 0)
        assert not transport.miniapp_active_slots
        assert coordinator.attached_session.status()["leases"] == {"camera_view": 1}
        assert not manager.acquire_calls and transport.stop_calls == 0

    asyncio.run(run())


def test_fanout_activation_and_deactivation_are_per_slot():
    attached = base._attached_media_mod()
    shim = base._FakeAttachedShim()
    seen = []
    transport = attached.ComelitAttachedRingMediaTransport(
        base._FakeAttachedRuntime(), udp_listener_probe=lambda port: seen.append(port) or True,
    )
    transport._active = True
    transport._video_recovery_shim = shim
    async def run():
        for slot in range(4):
            await transport.async_activate_miniapp_output(slot=slot)
        await transport.async_deactivate_miniapp_output(slot=2)
    asyncio.run(run())
    ports = [attached._miniapp_slot(i)[0] for i in range(4)]
    assert len(set(ports)) == 4
    assert seen == ports and shim.activations == ports
    assert shim.deactivations == [ports[2]]


def test_slot_sdps_are_distinct_local_only_and_cleaned(monkeypatch, tmp_path):
    attached = base._attached_media_mod()
    monkeypatch.setattr(attached, "_ATTACHED_RUN_DIR", tmp_path)
    monkeypatch.setattr(attached, "_ATTACHED_LOCAL_SDP_FILE", tmp_path / "ha.sdp")
    monkeypatch.setattr(attached, "_ATTACHED_MINIAPP_SDP_FILE", tmp_path / "miniapp.sdp")
    attached._write_local_sdps()
    paths = [attached._miniapp_slot(i)[1] for i in range(4)]
    assert len(set(paths)) == 4
    for i, path in enumerate(paths):
        assert path.stat().st_mode & 0o777 == 0o600
        data = path.read_text()
        assert "c=IN IP4 127.0.0.1" in data
        assert f"m=video {attached._miniapp_slot(i)[0]} RTP/AVP 99" in data
    attached._remove_local_sdps()
    assert not list(tmp_path.iterdir())


def test_uncertain_answer_keeps_first_principal_and_no_implicit_takeover():
    controller, hass = base._controller(surveillance_label="Outside")
    coordinator = base._install_attached_ring_coordinator(hass, inbound_call=True)
    runtime = hass.data[base.controller_mod.DOMAIN][base.controller_mod.DATA_RUNTIMES]["entry-1"]
    owner = runtime.attached_media_owner
    owner.answer_requested = False
    owner.call_phase = "ringing"
    owner.audio_notify = lambda: None
    attempts = []

    def uncertain(candidate):
        attempts.append(candidate)
        candidate.answer_requested = True
        return False

    runtime.request_attached_answer = uncertain
    async def run():
        target = controller.get_webcodecs_camera_target("camera.comelit_entrance")
        a = await controller.acquire_attached_webcodecs_entrance(
            target, "ring-1", owner, lambda: True, slot=0,
            control_identity=("telegram", 12345678, 424242),
        )
        b = await controller.acquire_attached_webcodecs_entrance(
            target, "ring-1", owner, lambda: True, slot=1,
            control_identity=("telegram", 12345678, 424243),
        )
        await a.wait_activation()
        await b.wait_activation()
        assert controller.attached_may_end_call(a)
        assert not controller.attached_may_end_call(a, for_park=True)
        assert not controller.request_attached_answer("ring-1", a)
        assert not controller.request_attached_answer("ring-1", b)
        assert attempts == [owner]
        assert controller.attached_control_current(a)
        assert not controller.attached_control_current(b)
        assert not controller.attached_may_end_call(b)
        await a.release()
        assert not controller.attached_control_current(b)
        await b.release()
    asyncio.run(run())


@pytest.mark.skipif(sys.platform != "linux", reason="Linux procfs socket ownership proof")
def test_udp_probe_refuses_unrelated_late_listener():
    attached = base._attached_media_mod()
    # Real unicast socket owned by this process is recognized.
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as own:
        own.bind(("127.0.0.1", 0))
        assert attached._udp_listener_bound(own.getsockname()[1])

    # The previously unbound port now belongs to another process. A procfs
    # port-only probe would incorrectly authorize activation; inode proof must not.
    proc = subprocess.Popen(
        [sys.executable, "-c",
         "import socket,sys; s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM); "
         "s.bind(('127.0.0.1',0)); print(s.getsockname()[1],flush=True); sys.stdin.read()"],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
    )
    try:
        assert proc.stdout is not None
        port = int(proc.stdout.readline().strip())
        assert not attached._udp_listener_bound(port)
    finally:
        if proc.stdin is not None:
            proc.stdin.close()
        proc.wait(timeout=3)


def test_failed_sink_retirement_stays_quarantined_until_proven_off():
    controller, hass = base._controller(surveillance_label="Outside")
    coordinator = base._install_attached_ring_coordinator(hass, inbound_call=True)
    transport = coordinator.attached_transport
    owner = transport.owner
    attempts = []
    can_retire = False
    original = transport.async_deactivate_miniapp_output

    async def flaky(*, owner, slot=0):
        attempts.append(slot)
        if not can_retire:
            raise RuntimeError("deactivation_uncertain")
        await original(owner=owner, slot=slot)

    transport.async_deactivate_miniapp_output = flaky

    async def run():
        nonlocal can_retire
        lease = await controller.acquire_attached_webcodecs_entrance(
            controller.get_webcodecs_camera_target("camera.comelit_entrance"),
            "ring-1", owner, lambda: True, slot=2,
        )
        await lease.wait_activation()
        assert 2 in transport.miniapp_active_slots
        with pytest.raises(RuntimeError, match="deactivation_uncertain"):
            await lease.release()
        assert not lease.output_retired
        task = asyncio.create_task(lease.ensure_output_retired())
        # All bounded retries failed; the old native owner's terminal signal is
        # required before trying once more. Until then the slot is quarantined.
        for _ in range(20):
            if len(attempts) >= 4:
                break
            await asyncio.sleep(0.05)
        assert len(attempts) == 4 and not task.done()
        assert 2 in transport.miniapp_active_slots and not lease.output_retired
        can_retire = True
        owner.finished.set()
        assert await asyncio.wait_for(task, timeout=1)
        assert lease.output_retired and 2 not in transport.miniapp_active_slots

    asyncio.run(run())
