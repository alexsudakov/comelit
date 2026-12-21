"""Finite Test B scenarios across real loopback HTTP and WebSocket connections."""

import asyncio
from dataclasses import replace
from datetime import timedelta
import importlib.util
import json
from pathlib import Path
import struct
import sys
import time
from types import SimpleNamespace

import pytest

from test_b_h264 import IPCMDecoder, access_unit

CLIENT_PATH = Path(__file__).resolve().parents[2] / "ops" / "comelit_test_b_client.py"
_client_spec = importlib.util.spec_from_file_location("comelit_test_b_client_under_test", CLIENT_PATH)
assert _client_spec is not None and _client_spec.loader is not None
client = importlib.util.module_from_spec(_client_spec)
sys.modules[_client_spec.name] = client
_client_spec.loader.exec_module(client)

ENTITY = "camera.comelit_entrance"
MEDIA = f"/api/comelit/entrance/{ENTITY}/webcodecs"
TOKEN = "fixture-test-b"
# A-law 0x9e/0x1e decode to +/-3520. HA carries PCM16 on WSS and
# converts to PT8 at the native boundary.
TX_PCM = b"\xa1" + struct.pack("<160h", *([3520] * 10 + [-3520] * 10) * 8)
RX_PCM = b"\xa1" + struct.pack("<160h", *([8] * 160))
TIMING = client.Timing(ring=0.25, io=1, phase=0.35, terminal=0.45,
                       observation=0.15, mute=0.12, poll=0.005)


class Harness:
    def __init__(self, case, *, deferred=False, clock=None):
        self.case = case
        self.deferred = deferred
        self.clock = clock
        self.call = self.call_state("idle", None, None)
        self.ready_at = (client.utcnow() - timedelta(seconds=1)).isoformat()
        self.reconnects = 0
        self.listener_phase = "ready"
        self.listener_cycle = 3300
        self.observer = None
        self.armed = asyncio.Event()
        self.observer_closed = asyncio.Event()
        self.pings = asyncio.Queue()
        self.cancelled = False
        self.logs_alive = True
        self.second_ring = False
        self.tasks = set()
        self.writers = set()
        self.operations = []
        self.tx_times = []
        self.rx = 0
        self.tx = 0
        self.sent = 0
        self.binding = None
        self.reservation = False
        self.mic = "off"
        self.subscribed = False
        self.signature = False
        self.records = client.LogEvidence()
        self.preview = False
        self.video_units = 0
        if case == "before_arm":
            self.call = self.call_state("ringing", "older", self.ready_at)

    @staticmethod
    def call_state(phase, event, started, attached=False):
        return {"entity_id": client.CALL, "state": phase, "attributes": {
            "event_id": event, "started_at": started, "media_attached": attached,
            "panel": "entrance" if event else None,
            "conversation_active": phase == "in_call",
        }}

    def listener_state(self):
        return {"entity_id": client.LISTENER, "state": self.listener_phase, "attributes": {
            "last_ready": self.ready_at, "reconnect_count": self.reconnects,
            "listener_ready": self.listener_phase == "ready", "supervisor_running": True,
            "runtime_running": self.listener_phase != "reconnecting",
            "preview_transport_ready": True, "media_paused": False,
            "cycle_duration_seconds": 2 if self.case == "rotation" else self.listener_cycle,
        }}

    async def probe(self, scope):
        if self.case == "unavailable_evidence":
            return None
        receipt = {"reservation": self.reservation, **self.records.sample(scope)}
        if scope is not None:
            if self.case == "pre_native_only":
                receipt["native_rx_packets"] = 1
            if self.case == "pre_ws_only":
                receipt["first_ws_rx"] = True
            if self.case == "incomplete_evidence":
                del receipt["native_rx_packets"]
            if self.case == "contradictory_evidence":
                receipt["native_rx_packets"] = 0
        return receipt

    def log(self, message):
        self.records.record(client.utcnow().isoformat(), message)

    def session_log(self, event, units=0):
        self.log(f"COMELIT_MINIAPP_WEBCODECS entity={ENTITY} event={event} "
                 f"elapsed_ms=3 units={units} bytes=0")

    def audio_log(self, marker):
        self.log(f"Comelit audio scope=a1 {marker}")

    async def send(self, writer, value):
        opcode = 2 if isinstance(value, bytes) else 1
        data = value if opcode == 2 else json.dumps(value).encode()
        writer.write(client.wire_frame(opcode, data, mask=False))
        await writer.drain()

    async def read(self, reader):
        opcode, payload = await client.read_frame(reader, masked=True)
        if opcode == 8:
            return None
        assert opcode in {1, 2}
        return json.loads(payload) if opcode == 1 else payload

    async def change(self, value, *, replace=False):
        previous = self.call
        if replace:
            previous = self.call_state("idle", None, None)
        self.call = value
        await self.state_event(previous, value)

    async def state_event(self, previous, value):
        await self.send(self.observer, {"id": 1, "type": "event", "event": {
            "event_type": "state_changed", "time_fired": client.utcnow().isoformat(),
            "data": {"entity_id": value["entity_id"], "old_state": previous, "new_state": value},
        }})

    async def roll_call(self):
        await self.armed.wait()
        if self.deferred:
            await self.deferred_events()
            return
        if self.case in {"no_call", "before_arm"}:
            return
        await asyncio.sleep(0.02)
        started = client.utcnow().isoformat()
        await self.change(self.call_state("ringing", "one", started))
        self.reservation = True
        self.audio_log("native_ipc=available")
        await self.change(self.call_state("ringing", "one", started, attached=True))

    async def listener_event(self, phase, *, reconnect=False, new_ready=False):
        old = self.listener_state()
        self.listener_phase = phase
        self.reconnects += int(reconnect)
        if new_ready:
            self.ready_at = client.utcnow().isoformat()
        await self.state_event(old, self.listener_state())

    async def deferred_events(self):
        if self.case in {"success", "cancel_after_ring"}:
            for count in range(3, 6):
                self.clock.offset += 3300
                await self.listener_event("ready", reconnect=True)
                await self.listener_event("reconnecting")
                await self.listener_event("starting")
                await self.listener_event("ready", new_ready=True)
                assert await self.pings.get() == count
                assert not self.operations and not self.reservation and not self.signature

        if self.case == "closed_ws":
            self.observer.close()
            return
        if self.case == "listener_error":
            await self.listener_event("error")
            return
        if self.case in {"expired", "missing_pong", "logs_eof", "cancel_before_ring"}:
            if self.case == "expired":
                self.clock.offset += self.timing.ring + 0.1
            elif self.case == "missing_pong":
                self.clock.offset += self.timing.ping
            elif self.case == "logs_eof":
                self.logs_alive = False
            else:
                self.cancelled = True
            await self.change(self.call)
            return

        if self.case == "rotation_budget":
            self.clock.offset += 3299
        if self.case == "rotation_before_ready":
            await self.listener_event("ready", reconnect=True)
        started = (client.utcnow() - timedelta(seconds=int(self.case == "stale"))).isoformat()
        if self.case == "missed_transition":
            await self.state_event(self.call_state("ringing", "one", started),
                                   self.call_state("ringing", "one", started, attached=True))
            return
        if self.case == "contradictory_idle":
            await self.change(self.call_state("idle", None, None, attached=True))
            return
        if self.case == "cancel_with_ring":
            self.cancelled = True
        await self.change(self.call_state("ringing", "one", started))
        self.reservation = True
        self.audio_log("native_ipc=available")
        await self.change(self.call_state("ringing", "one", started, attached=True))
        if self.case == "duplicate":
            await self.change(self.call)
        if self.case == "replacement":
            await self.change(self.call_state("ringing", "two", started, attached=True))
        if self.case == "rotation_on_ring":
            await self.listener_event("ready", reconnect=True)
        if self.case == "viewer_then_second":
            await self.observer_closed.wait()
            self.call = self.call_state("ringing", "two", client.utcnow().isoformat(), attached=True)
            self.second_ring = True

    async def http(self, reader, writer):
        first, headers = await client.read_head(reader)
        method, raw_path, _ = first.decode().split()
        assert method == "GET"
        if raw_path.startswith("/api/states/"):
            if self.unix:
                assert b"authorization" not in headers
            else:
                assert headers[b"authorization"] == f"Bearer {TOKEN}".encode()
            entity = raw_path.removeprefix("/api/states/")
            states = {client.CALL: self.call, client.LISTENER: self.listener_state(), ENTITY: {
                "entity_id": ENTITY, "state": "idle", "attributes": {
                    "camera_view_owner": "ha_stream" if self.case == "viewer_conflict" or
                    (self.case == "viewer_then_second" and self.reservation) else None,
                    "media_active": self.preview or self.case == "media_owner_conflict" or
                    (self.case == "admission_media_owner" and self.reservation),
                    "media_phase": "active" if self.preview else "inactive",
                    "media_recovery_admitted": False, "video_forwarding": self.preview,
                    "attached_media_active": self.call["attributes"]["media_attached"],
                },
            }}
            state = states[entity]
            body = json.dumps(state).encode()
            writer.write(f"HTTP/1.1 200 OK\r\nContent-Length: {len(body)}\r\n\r\n".encode() + body)
            await writer.drain()
            return
        assert headers.get(b"upgrade") == b"websocket"
        assert headers.get(b"origin") == self.origin.encode()
        assert b"authorization" not in headers
        key = client.ws_accept(headers[b"sec-websocket-key"])
        writer.write(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n"
                     b"Connection: Upgrade\r\nSec-WebSocket-Accept: " + key + b"\r\n\r\n")
        await writer.drain()
        if raw_path == "/api/websocket":
            await self.command_socket(reader, writer)
        else:
            assert raw_path == MEDIA + "?authSig=fixture.signature" and self.signature
            self.signature = False
            await self.media_socket(reader, writer)

    async def command_socket(self, reader, writer):
        if not self.unix:
            await self.send(writer, {"type": "auth_required"})
            assert await self.read(reader) == {"type": "auth", "access_token": TOKEN}
        await self.send(writer, {"type": "auth_ok"})
        message = await self.read(reader)
        if message["type"] == "auth/sign_path":
            assert message == {"id": 1, "type": "auth/sign_path", "path": MEDIA, "expires": 120}
            self.signature = True
            await self.send(writer, {"id": 1, "type": "result", "success": True,
                                     "result": {"path": MEDIA + "?authSig=fixture.signature"}})
            assert await self.read(reader) is None
            return
        assert message == {"id": 1, "type": "subscribe_events", "event_type": "state_changed"}
        self.observer = writer
        await self.send(writer, {"id": 1, "type": "result", "success": True, "result": None})
        message = await self.read(reader)
        if message is not None:
            assert message == {"id": 2, "type": "ping"}
            if self.case == "race":
                await self.change(self.call_state("ringing", "race", client.utcnow().isoformat()))
            await self.send(writer, {"id": 2, "type": "pong"})
            if not self.deferred:
                assert await self.read(reader) is None
                return
            ping_id = 3
            while (message := await self.read(reader)) is not None:
                assert message == {"id": ping_id, "type": "ping"}
                if self.case != "missing_pong":
                    await self.send(writer, {"id": ping_id, "type": "pong"})
                self.pings.put_nowait(ping_id)
                ping_id += 1
            self.observer_closed.set()

    async def audio_status(self, writer):
        rx = "ready" if self.subscribed else "off"
        if self.subscribed and self.case == "pre_pending":
            rx = "pending"
        await self.send(writer, {
            "type": "audio", "v": 1, "audio_scope": "a1", "subscribed": self.subscribed,
            "rx": rx, "mic": self.mic,
            "tx": self.binding is not None, "binding": self.binding,
            "call_phase": self.call["state"],
        })

    async def media_stream(self, writer, attached):
        if attached and self.case == "no_frames":
            return
        await self.send(writer, {
            "type": "hello", "protocol": 2, "entity_id": ENTITY, "codec": "avc1.42C00A",
            "source_kind": "comelit_attached_miniapp_rtp" if attached else "comelit_entrance_rtp",
            "comelit_media_started": True, **({"attached_webcodecs": True} if attached else {}),
        })
        sequence = 0
        while True:
            sequence += 1
            if not (attached and self.case == "video_stops" and sequence > 2):
                payload = access_unit(sequence)
                header = client.HEADER.pack(2, 1, 0, sequence, 0, sequence * 20000,
                                            sequence * 20000, len(payload))
                await self.send(writer, header + payload)
                self.video_units = sequence
            phase = self.call["state"]
            no_rx = ((phase == "ringing" and self.case in {
                "no_pre_rx", "pre_pending", "pre_native_only", "pre_ws_only"})
                     or (phase == "in_call" and self.case == "no_post_rx"))
            if attached and self.subscribed and not no_rx:
                self.rx += 1
                self.audio_log(f"native_rx_packets={self.rx}")
                await self.send(writer, RX_PCM)
                self.sent += 1
                if self.sent == 1:
                    self.audio_log("viewer=first_ws_rx")
            await asyncio.sleep(0.020)

    async def media_socket(self, reader, writer):
        opened = await self.read(reader)
        assert opened is not None
        event = opened.get("event_id")
        attached = event is not None
        assert opened == {"type": "webcodecs", "value": "h264",
                          **({"event_id": "one"} if attached else {})}
        self.operations.append("attached_open" if attached else "preview_open")
        if attached and self.case == "cancel_after_ring":
            self.cancelled = True
        self.video_units = 0
        if not attached and self.case == "success":
            await self.send(writer, {"type": "session_closing"})
        self.session_log("session_open")
        if attached and self.case == "ws_before_answer":
            return
        self.reservation = True
        if not attached:
            self.preview = True
        self.session_log("intercom_media_ready")
        await self.send(writer, {
            "type": "intercom_media_ready", **({"hangup": True, "call_phase": "ringing", "audio": 1,
                                               "talk": True, "audio_tx": False, "binding": None,
                                               "audio_scope": "a1"} if attached else {}),
        })
        if attached and self.case == "open_failed":
            for event_name in ("source_open", "source_open_failed"):
                self.session_log(event_name)
            self.log("COMELIT_MINIAPP_WEBCODECS_SOURCE_TERMINAL "
                     "terminal_cause=source_transport_closed:FixtureError")
            await self.send(writer, {"type": "source_open", "server_elapsed_ms": 3})
            await self.send(writer, {"type": "error", "code": "attached_webcodecs_transport_closed"})
            self.close_log("attached_webcodecs_transport_closed", errors=1)
            return
        await self.send(writer, {"type": "source_open", "server_elapsed_ms": 1})
        stream = asyncio.create_task(self.media_stream(writer, attached))
        try:
            while (message := await self.read(reader)) is not None:
                if isinstance(message, bytes):
                    assert attached and message == TX_PCM
                    self.tx_times.append(time.monotonic())
                    if self.mic == "ready" and not (
                        self.case == "tx_after_mute" and len(self.tx_times) == client.TX_FRAMES
                    ):
                        self.tx += 1
                        self.audio_log(f"revision=1 native_tx_packets={self.tx} state=sending")
                    if self.tx == 4 and self.case in {"binding_changed", "mic_revoke"}:
                        if self.case == "binding_changed":
                            self.binding = 2
                        self.mic = "unavailable"
                        await self.audio_status(writer)
                    continue
                kind = message["type"]
                if kind == "audio":
                    await self.audio_command(writer, message)
                    continue
                self.operations.append(kind)
                assert self.operations.count(kind) == 1 and attached
                if kind == "answer":
                    if not await self.answer(writer, event):
                        return
                elif kind == "hangup":
                    await self.hangup(reader, writer, stream)
                    return
                else:
                    pytest.fail(f"unexpected command {kind}")
        finally:
            stream.cancel()
            await asyncio.gather(stream, return_exceptions=True)
            if not attached:
                self.reservation = False
                self.preview = False
                self.close_log("client_close")

    def close_log(self, reason, *, errors=0):
        self.session_log("session_close", self.video_units)
        self.log(f"COMELIT_MINIAPP_WEBCODECS_SUMMARY entity={ENTITY} "
                 f"units={self.video_units} keyframes=1 bytes=1 errors={errors} reason={reason}")

    async def audio_command(self, writer, message):
        assert message.get("v") == 1
        action = message["action"]
        self.operations.append(action)
        assert self.operations.count(action) == 1
        if action == "listen":
            self.subscribed = self.case != "pre_unsubscribed"
            if self.case == "repeated_ring":
                await self.change(self.call, replace=True)
            if self.case == "replacement":
                await self.change(self.call_state("ringing", "two", client.utcnow().isoformat(),
                                                  attached=True))
            if self.case == "listener_change":
                self.ready_at = client.utcnow().isoformat()
            if self.case == "reconnect":
                self.reconnects += 1
        elif action == "claim":
            assert message["binding"] == self.binding == 1
            self.mic = "ready"
        elif action == "mute":
            self.mic = "muted"
            self.audio_log(f"revision=1 native_tx_packets={self.tx} state=flushed")
        elif action == "release":
            self.mic = "off"
            if self.case == "tx_after_mute":
                asyncio.get_running_loop().call_later(0.05, self.late_tx)
        else:
            pytest.fail(f"unexpected audio action {action}")
        await self.audio_status(writer)

    def late_tx(self):
        self.tx += 1
        self.audio_log(f"revision=1 native_tx_packets={self.tx} state=sending")

    async def answer(self, writer, event):
        assert self.tx == 0
        await self.send(writer, {"type": "answer_result", "accepted": True})
        if self.case == "ws_after_answer":
            return False
        started = self.call["attributes"]["started_at"]
        await self.change(self.call_state("answering", event, started, True))
        if self.case != "answer_unbound":
            await self.change(self.call_state("in_call", event, started, True))
            if self.case != "no_binding":
                self.binding = 1
                self.audio_log("native_tx=bound revision=1 reason=bound")
            await self.audio_status(writer)
        return True

    async def hangup(self, reader, writer, stream):
        assert self.mic == "off"
        if self.case == "hangup_unconfirmed":
            await self.send(writer, {"type": "hangup_result", "released": False})
            return
        stream.cancel()
        await asyncio.gather(stream, return_exceptions=True)
        event = self.call["attributes"]["event_id"]
        await self.change(self.call_state("ending", event, self.call["attributes"]["started_at"], True))
        await self.change(self.call_state("idle", None, None))
        self.reservation = self.case == "no_terminal_cleanup"
        await self.send(writer, {"type": "hangup_result", "released": True})
        await self.send(writer, {"type": "eos", "reason": "intercom_media_ended"})
        close = struct.pack(">H", 1000)
        writer.write(client.wire_frame(8, close, mask=False))
        await writer.drain()
        async with asyncio.timeout(TIMING.io):
            assert await client.read_frame(reader, masked=True) == (8, close)
        if self.case != "no_terminal_audio":
            self.audio_log(f"viewer=closed ws_rx_frames={self.sent} ipc_rx_frames={self.rx}")
        self.close_log("intercom_media_ended")

    def connected(self, reader, writer):
        task = asyncio.create_task(self.http(reader, writer))
        self.tasks.add(task)
        self.writers.add(writer)
        task.add_done_callback(lambda _: writer.close())

    async def run(self, unix=False):
        self.unix = unix
        if unix:
            server = await asyncio.start_unix_server(self.connected, client.CORE_SOCKET)
            self.origin = "http://127.0.0.1:8123"
        else:
            server = await asyncio.start_server(self.connected, "127.0.0.1", 0)
            self.origin = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}"
        trigger = asyncio.create_task(self.roll_call())
        self.timing = replace(TIMING, ring=86400) if self.deferred else TIMING
        ha = client.HA(self.origin, None if unix else TOKEN, self.timing.io, supervisor=unix)

        def emit(row):
            if row["phase"] == "ready":
                self.ready_row = row
                self.armed.set()

        try:
            async with server, asyncio.timeout(9):
                scenario = client.TestB(ha, ENTITY, IPCMDecoder, self.probe, self.timing, emit,
                                        deferred=self.deferred, cancel=lambda: self.cancelled,
                                        observer_alive=lambda: self.logs_alive)
                report = await scenario.run()
                if self.deferred:
                    assert all(socket.writer.is_closing() and socket.receiving.done()
                               for socket in scenario.sockets)
                if self.case == "viewer_then_second":
                    await trigger
                return report
        finally:
            trigger.cancel()
            await asyncio.gather(trigger, return_exceptions=True)
            for writer in self.writers:
                await client.close_writer(writer)
            async with asyncio.timeout(2):
                results = await asyncio.gather(*self.tasks, return_exceptions=True)
            for result in results:
                if isinstance(result, Exception) and not isinstance(result, (OSError, EOFError)):
                    raise result


@pytest.mark.parametrize(("case", "outcome", "reason", "opened", "answered", "hung_up"), [
    ("success", "PASS", None, True, True, True),
    ("no_call", "FAIL", "no_call_in_window", False, False, False),
    ("before_arm", "HOLD", "call_not_idle_at_arm", False, False, False),
    ("race", "HOLD", "call_during_arm", False, False, False),
    ("repeated_ring", "HOLD", "call_event_discontinuity", True, False, False),
    ("replacement", "HOLD", "repeated_or_replaced_ring", True, False, False),
    ("open_failed", "FAIL", "media_open_failed", True, False, False),
    ("no_frames", "FAIL", "first_video_missing", True, False, False),
    ("video_stops", "FAIL", "video_stalled", True, False, False),
    ("no_pre_rx", "PASS", None, True, True, True),
    ("pre_pending", "HOLD", "pre_answer_rx_not_ready", True, False, False),
    ("pre_unsubscribed", "HOLD", "pre_answer_rx_not_ready", True, False, False),
    ("pre_native_only", "HOLD", "contradictory_rx_evidence", True, False, False),
    ("pre_ws_only", "HOLD", "contradictory_rx_evidence", True, False, False),
    ("no_post_rx", "FAIL", None, True, True, True),
    ("answer_unbound", "HOLD", "answer_or_binding_unconfirmed", True, True, False),
    ("no_binding", "HOLD", "answer_or_binding_unconfirmed", True, True, False),
    ("binding_changed", "HOLD", "binding_changed", True, True, False),
    ("mic_revoke", "HOLD", "mic_authorization_revoked", True, True, False),
    ("tx_after_mute", "HOLD", "native_tx_after_mute_or_stop_unproven", True, True, False),
    ("ws_before_answer", "HOLD", "websocket_closed", True, False, False),
    ("ws_after_answer", "HOLD", "websocket_closed", True, True, False),
    ("hangup_unconfirmed", "HOLD", "hangup_unconfirmed", True, True, True),
    ("no_terminal_cleanup", "HOLD", "terminal_cleanup_unconfirmed", True, True, True),
    ("no_terminal_audio", "HOLD", "terminal_evidence_incomplete", True, True, True),
    ("listener_change", "HOLD", "listener_changed_or_reconnected", True, False, False),
    ("reconnect", "HOLD", "listener_changed_or_reconnected", True, False, False),
    ("rotation", "HOLD", "listener_rotation_too_close", False, False, False),
    ("viewer_conflict", "HOLD", "conflicting_viewer", False, False, False),
    ("media_owner_conflict", "HOLD", "conflicting_media_owner", False, False, False),
    ("unavailable_evidence", "HOLD", "ownership_evidence_missing", False, False, False),
    ("incomplete_evidence", "HOLD", "rx_evidence_missing", True, False, False),
    ("contradictory_evidence", "HOLD", "contradictory_rx_evidence", True, False, False),
])
def test_one_call(case, outcome, reason, opened, answered, hung_up):
    harness = Harness(case)
    report = asyncio.run(harness.run())
    assert report["outcome"] == outcome, report
    assert report.get("reason") == reason
    assert {name: harness.operations.count(name) for name in report["operations"]} == {
        "attached_open": int(opened), "answer": int(answered), "hangup": int(hung_up),
        "preview_open": int(case in {"success", "no_pre_rx", "no_post_rx"}),
    } == report["operations"]
    assert report["client_tx_frames"] == len(harness.tx_times)
    if case == "no_pre_rx":
        assert report["functional_failures"] == []
        phases = {row["phase"]: row for row in report["phases"]}
        assert phases["before_answer"]["client_rx_frames"] == 0
        assert phases["after_answer"]["client_rx_frames"] > 0
        assert phases["tx_window"]["client_rx_frames"] > 0
        assert phases["muted_and_released"]["native_tx_stopped"] is True
        assert report["phases"][-1]["phase"] == "preview_closed"
    if case == "no_post_rx":
        assert "after_answer_rx_missing" in report["functional_failures"]
    if case in {"binding_changed", "mic_revoke"}:
        assert 4 <= len(harness.tx_times) < 100
    if case in {"success", "no_pre_rx", "no_post_rx", "tx_after_mute"}:
        assert len(harness.tx_times) == 100
        assert 1.90 <= harness.tx_times[-1] - harness.tx_times[0] <= 3
        assert harness.operations.count("mute") == harness.operations.count("release") == 1
    if case == "success":
        assert report["phases"][-1]["phase"] == "preview_closed"
        assert any(row["phase"] == "preview_waiting_for_server_teardown" for row in report["phases"])
        assert any(row["phase"] == "muted_and_released" and row["native_tx_packets"] == 100
                   for row in report["phases"])
    if case in {"hangup_unconfirmed", "no_terminal_cleanup", "ws_after_answer"}:
        assert "Remote release is unproven" in report["operator_action"]
    if case == "no_terminal_audio":
        assert any(row["phase"] == "terminal" for row in report["phases"])
        assert "operator_action" not in report
    if case == "hangup_unconfirmed":
        assert any(row["phase"] == "hangup_result" and row["released"] is False
                   for row in report["phases"])
    if case == "open_failed":
        assert any(row["phase"] == "source_open" and row["units"] == 0 for row in report["phases"])
        assert any(row.get("cause") == "attached_webcodecs_transport_closed" for row in report["phases"])
        timeline = report["phases"][-1]["timeline"]
        assert [row["marker"] for row in timeline] == [
            "session_open", "intercom_media_ready", "source_open", "source_open_failed", "pyav_source_terminal",
            "session_close", "attached_webcodecs_transport_closed",
        ]


@pytest.mark.parametrize(("case", "outcome", "reason"), [
    ("success", "PASS", None),
    ("stale", "HOLD", "ring_predates_ready_or_wrong_panel"),
    ("duplicate", "HOLD", "repeated_or_replaced_ring"),
    ("replacement", "HOLD", "repeated_or_replaced_ring"),
    ("closed_ws", "HOLD", None),
    ("missing_pong", "HOLD", "observer_ws_barrier_failed"),
    ("logs_eof", "HOLD", "ha_log_stream_eof"),
    ("listener_error", "HOLD", "listener_not_ready"),
    ("missed_transition", "HOLD", "call_event_discontinuity"),
    ("contradictory_idle", "HOLD", "contradictory_call_state"),
    ("rotation_before_ready", "HOLD", "listener_not_ready"),
    ("rotation_on_ring", "HOLD", "listener_changed_or_reconnected"),
    ("rotation_budget", "HOLD", "listener_rotation_too_close"),
    ("viewer_then_second", "HOLD", "conflicting_viewer"),
    ("admission_media_owner", "HOLD", "conflicting_media_owner"),
    ("expired", "EXPIRED", "wait_expired"),
    ("cancel_before_ring", "CANCELLED", "cancelled_before_ring"),
    ("cancel_with_ring", "CANCELLED", "cancelled_before_ring"),
    ("cancel_after_ring", "PASS", None),
])
def test_deferred_wait(case, outcome, reason, monkeypatch):
    clock = SimpleNamespace(offset=0)
    utcnow = client.utcnow
    monkeypatch.setattr(client, "utcnow", lambda: utcnow() + timedelta(seconds=clock.offset))
    monkeypatch.setattr(client, "time", SimpleNamespace(monotonic=lambda: time.monotonic() + clock.offset))
    harness = Harness(case, deferred=True, clock=clock)
    report = asyncio.run(harness.run())
    assert report["outcome"] == outcome, report
    if case == "closed_ws":
        assert report["reason"] in {"observer_disconnected", "websocket_closed"}
    else:
        assert report.get("reason") == reason
    assert harness.ready_row["deferred"] is True
    assert harness.ready_row["reservation"] is False
    assert harness.ready_row["wait_seconds"] == 86400
    assert (client.timestamp(harness.ready_row["ring_until"])
            - client.timestamp(harness.ready_row["at"]) - timedelta(days=1)).total_seconds() == (
                pytest.approx(0, abs=0.1))
    assert report.get("cancel_ignored", False) == (case == "cancel_after_ring")
    if outcome == "PASS":
        assert report["operations"] == dict.fromkeys(report["operations"], 1)
        assert all(harness.operations.count(operation) == 1 for operation in report["operations"])
        assert report["client_tx_frames"] == len(harness.tx_times) == 100
        terminal = next(row for row in report["phases"] if row["phase"] == "terminal")
        assert terminal["reconnect_count"] == 3 and terminal["reservation"] is False
        assert report["phases"][-1]["phase"] == "preview_closed"
    else:
        assert report["operations"] == dict.fromkeys(report["operations"], 0)
        assert not harness.operations and not harness.signature
        assert report["client_tx_frames"] == 0
    if case == "viewer_then_second":
        assert harness.second_ring and harness.observer_closed.is_set()
    if case == "missing_pong":
        assert harness.pings.get_nowait() == 3


def test_refuses_non_loopback_before_connect(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("attempted network connection")

    monkeypatch.setattr(asyncio, "open_connection", forbidden)
    for url in ("http://192.0.2.1:8123", "http://localhost:8123", "http://127.0.0.1.example:8123",
                "http://127.0.0.1@192.0.2.1:8123"):
        with pytest.raises(ValueError, match="numeric loopback"):
            client.HA(url, TOKEN, 1)


def test_ipcm_pixels_and_corruption():
    decoder = IPCMDecoder()
    assert decoder(access_unit(1)) == [bytes([128]) * 256]
    assert decoder(access_unit(2)) == [bytes([64]) * 256]
    with pytest.raises(ValueError):
        decoder(access_unit(1)[:-1])


def test_fixture_pyav():
    pytest.importorskip("av")
    decoder = client.PyAVDecoder()
    first = decoder(access_unit(1))
    second = decoder(access_unit(2))
    assert first and second and first != second


def test_supervisor_socket_one_call(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(client, "CORE_SOCKET", "core.sock")
    report = asyncio.run(Harness("success").run(unix=True))
    assert report["outcome"] == "PASS", report
    assert report["client_tx_frames"] == 100
    assert report["phases"][-1]["phase"] == "preview_closed"


def test_supervisor_requires_pre_authenticated_socket(monkeypatch):
    ha = client.HA("http://127.0.0.1", None, 1, supervisor=True)

    async def connect(path):
        async def greeting():
            return {"type": "auth_required"}

        async def close():
            pass

        from types import SimpleNamespace
        return SimpleNamespace(next=greeting, close=close)

    monkeypatch.setattr(ha, "ws", connect)
    with pytest.raises(client.Hold, match="supervisor_auth_failed"):
        asyncio.run(ha.authenticated())
    with pytest.raises(ValueError):
        client.HA("http://127.0.0.1", TOKEN, 1, supervisor=True)
