"""One-shot Comelit Test B scenario and loopback HA client."""

import asyncio
import base64
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import math
import re
import secrets
import struct
import time
from urllib.parse import quote, urlsplit

CALL = "sensor.comelit_call_state"
LISTENER = "sensor.comelit_listener_status"
HEADER = struct.Struct(">BBHIQQQI")
MAX_FRAME = 1024 * 1024 + HEADER.size
GUID = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
FRAME_SECONDS = 0.020
TX_FRAMES = 100
EVENT_ID = re.compile(r"[a-zA-Z0-9_-]{1,64}")
SCOPE = re.compile(r"a[1-9][0-9]*")
READY_FIELDS = ("supervisor_running", "runtime_running", "listener_ready")


class Hold(Exception):
    """Safety or evidence ambiguity."""


class Fail(Exception):
    """Observed functional failure."""


class WaitCancelled(Exception):
    """Cancellation observed before accepting a Ring."""


def require(condition, reason):
    if not condition:
        raise Hold(reason)


def utcnow():
    return datetime.now(timezone.utc)


def timestamp(value):
    try:
        result = datetime.fromisoformat(value)
        if result.tzinfo is not None:
            return result
    except (ValueError, TypeError):
        pass
    raise Hold("invalid_timestamp")


def ws_accept(key):
    return base64.b64encode(hashlib.sha1(key + GUID).digest())


def wire_frame(opcode, payload, *, mask):
    length = len(payload)
    prefix = bytes((0x80 | opcode,))
    flag = 0x80 if mask else 0
    if length < 126:
        prefix += bytes((flag | length,))
    elif length < 65536:
        prefix += bytes((flag | 126,)) + struct.pack(">H", length)
    else:
        prefix += bytes((flag | 127,)) + struct.pack(">Q", length)
    if not mask:
        return prefix + payload
    key = secrets.token_bytes(4)
    return prefix + key + bytes(byte ^ key[i % 4] for i, byte in enumerate(payload))


async def read_frame(reader, *, masked):
    first, second = await reader.readexactly(2)
    opcode = first & 15
    require(first == 0x80 | opcode and opcode in {1, 2, 8, 9, 10},
            "unsupported_websocket_frame")
    require(bool(second & 0x80) == masked, "invalid_websocket_mask")
    length = second & 127
    if length == 126:
        length = struct.unpack(">H", await reader.readexactly(2))[0]
    elif length == 127:
        length = struct.unpack(">Q", await reader.readexactly(8))[0]
    require(length <= (125 if opcode >= 8 else MAX_FRAME), "oversized_websocket_frame")
    key = await reader.readexactly(4) if masked else None
    payload = await reader.readexactly(length)
    if key is not None:
        payload = bytes(byte ^ key[i % 4] for i, byte in enumerate(payload))
    return opcode, payload


async def read_head(reader):
    raw = await reader.readuntil(b"\r\n\r\n")
    first, *lines = raw[:-4].split(b"\r\n")
    headers = dict((key.strip().lower(), value.strip())
                   for key, value in (line.split(b":", 1) for line in lines))
    return first, headers


async def close_writer(writer):
    writer.close()
    try:
        async with asyncio.timeout(1):
            await writer.wait_closed()
    except (OSError, TimeoutError):
        pass


class WebSocket:
    def __init__(self, reader, writer, timeout):
        self.reader = reader
        self.writer = writer
        self.timeout = timeout
        self.pending = asyncio.Queue(maxsize=64)
        self.closing = False
        self.receiving = asyncio.create_task(self.receive())

    async def send(self, value, opcode=1):
        if opcode == 1:
            value = json.dumps(value, separators=(",", ":")).encode()
        async with asyncio.timeout(self.timeout):
            self.writer.write(wire_frame(opcode, value, mask=True))
            await self.writer.drain()

    async def receive(self):
        try:
            while True:
                opcode, payload = await read_frame(self.reader, masked=False)
                if opcode == 8:
                    if not self.closing:
                        self.closing = True
                        await self.send(payload, 8)
                    break
                if opcode == 9:
                    await self.send(payload, 10)
                if opcode in {1, 2} and not self.closing:
                    value = json.loads(payload) if opcode == 1 else payload
                    require(opcode != 1 or isinstance(value, dict), "invalid_websocket_json")
                    await self.pending.put(value)
        except (OSError, EOFError, ValueError, Hold, TimeoutError):
            pass
        await self.pending.put(None)

    async def next(self, timeout=None):
        async with asyncio.timeout(self.timeout if timeout is None else timeout):
            item = await self.pending.get()
        require(item is not None, "websocket_closed")
        return item

    async def close(self):
        try:
            if not self.closing:
                self.closing = True
                while not self.pending.empty():
                    self.pending.get_nowait()
                await self.send(struct.pack(">H", 1000), 8)
            await asyncio.wait({self.receiving}, timeout=min(1, self.timeout))
        except (OSError, TimeoutError):
            pass
        finally:
            self.receiving.cancel()
            await asyncio.gather(self.receiving, return_exceptions=True)
            await close_writer(self.writer)


CORE_SOCKET = "/run/supervisor/core.sock"


class HA:
    def __init__(self, base_url, token, timeout, *, supervisor=False):
        parsed = urlsplit(base_url)
        if (parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "::1"}
                or parsed.path not in {"", "/"} or parsed.query or parsed.fragment
                or parsed.username is not None or parsed.password is not None):
            raise ValueError("HA URL must use a numeric loopback address")
        self.supervisor = supervisor
        if supervisor:
            if token is not None:
                raise ValueError("unexpected token for supervisor socket")
        elif not isinstance(token, str) or re.fullmatch(r"[!-~]{1,4096}", token) is None:
            raise ValueError("invalid HA authentication input")
        self.host = parsed.hostname
        self.port = parsed.port or 80
        self.origin = f"http://{parsed.netloc}"
        self.authority = parsed.netloc
        self.token = token
        self.timeout = timeout

    async def request(self, path, headers):
        require(path.startswith("/") and not path.startswith("//") and
                all(33 <= ord(char) <= 126 for char in path), "invalid_ha_path")
        if self.supervisor:
            reader, writer = await asyncio.open_unix_connection(CORE_SOCKET, limit=65536)
        else:
            reader, writer = await asyncio.open_connection(self.host, self.port, limit=65536)
        try:
            lines = [f"GET {path} HTTP/1.1", f"Host: {self.authority}"]
            lines.extend(f"{name}: {value}" for name, value in headers.items())
            writer.write(("\r\n".join(lines) + "\r\n\r\n").encode("ascii"))
            await writer.drain()
            first, response = await read_head(reader)
            return int(first.split()[1]), response, reader, writer
        except BaseException:
            await close_writer(writer)
            raise

    async def state(self, entity):
        async with asyncio.timeout(self.timeout):
            code, headers, reader, writer = await self.request(
                f"/api/states/{entity}",
                {"Connection": "close"} if self.supervisor else
                {"Authorization": f"Bearer {self.token}", "Connection": "close"},
            )
            try:
                require(code == 200 and b"content-length" in headers, "state_unavailable")
                size = int(headers[b"content-length"])
                require(0 < size <= 65536, "invalid_state_length")
                value = json.loads(await reader.readexactly(size))
                require(isinstance(value, dict) and value.get("entity_id") == entity
                        and isinstance(value.get("attributes"), dict), "invalid_state_evidence")
                return value
            finally:
                await close_writer(writer)

    async def ws(self, path):
        key = base64.b64encode(secrets.token_bytes(16))
        async with asyncio.timeout(self.timeout):
            code, headers, reader, writer = await self.request(path, {
                "Origin": self.origin,
                "Connection": "Upgrade",
                "Upgrade": "websocket",
                "Sec-WebSocket-Version": "13",
                "Sec-WebSocket-Key": key.decode(),
            })
            try:
                require(code == 101 and headers.get(b"upgrade", b"").lower() == b"websocket"
                        and hmac.compare_digest(headers.get(b"sec-websocket-accept", b""),
                                                ws_accept(key)), "websocket_upgrade_failed")
            except BaseException:
                await close_writer(writer)
                raise
            return WebSocket(reader, writer, self.timeout)

    async def authenticated(self):
        ws = await self.ws("/api/websocket")
        try:
            greeting = (await ws.next()).get("type")
            if self.supervisor:
                require(greeting == "auth_ok", "supervisor_auth_failed")
                return ws
            require(greeting == "auth_required", "ha_auth_required")
            await ws.send({"type": "auth", "access_token": self.token})
            require((await ws.next()).get("type") == "auth_ok", "ha_auth_failed")
            return ws
        except BaseException:
            await ws.close()
            raise

    async def media(self, entity):
        path = f"/api/comelit/entrance/{quote(entity, safe='')}/webcodecs"
        command = await self.authenticated()
        try:
            await command.send({"id": 1, "type": "auth/sign_path", "path": path, "expires": 120})
            reply = await command.next()
            require(reply.get("type") == "result" and reply.get("id") == 1
                    and reply.get("success") is True
                    and isinstance(reply.get("result"), dict), "sign_path_failed")
            signed = reply["result"].get("path")
            require(isinstance(signed, str) and signed.startswith(path + "?authSig=")
                    and re.fullmatch(r"[a-zA-Z0-9_.-]+", signed[len(path) + 9:]),
                    "invalid_signed_path")
        finally:
            await command.close()
        return await self.ws(signed)


@dataclass(frozen=True)
class Timing:
    ring: float = 45
    io: float = 8
    phase: float = 8
    terminal: float = 20
    observation: float = 3
    mute: float = 6
    poll: float = 0.02
    ping: float = 5

    def __post_init__(self):
        if any(not math.isfinite(value) or value <= 0 for value in vars(self).values()):
            raise ValueError("timeouts must be finite and positive")

    def run_budget(self):
        return (self.ring + 9 * self.phase + 4 * self.observation + 2 * self.terminal
                + self.mute + TX_FRAMES * FRAME_SECONDS)

    def call_budget(self):
        return self.run_budget() - self.ring


class PyAVDecoder:
    def __init__(self):
        import av

        self.av = av
        self.codec = av.CodecContext.create("h264", "r")

    def __call__(self, data):
        decoded = []
        for frame in self.codec.decode(self.av.Packet(data)):
            gray = frame.reformat(width=32, height=24, format="gray")
            plane = gray.planes[0]
            raw = bytes(plane)
            decoded.append(b"".join(raw[row:row + gray.width] for row in
                                    range(0, gray.height * plane.line_size, plane.line_size)))
        return decoded


def _pcma_decode(code):
    value = code ^ 0x55
    exponent = (value >> 4) & 7
    sample = ((value & 15) << 4) + 8
    if exponent:
        sample = (sample + 256) << (exponent - 1)
    return sample if value & 128 else -sample


def tone():
    # A-law-representable samples. HA takes linear PCM16 and encodes PT8.
    samples = [_pcma_decode(0x9E), _pcma_decode(0x1E)]
    return b"\xa1" + struct.pack("<160h", *(samples[i // 10 % 2] for i in range(160)))


def call_identity(state):
    phase = state.get("state")
    require(phase in {"idle", "ringing", "answering", "in_call", "ending", "error"},
            "unknown_call_state")
    attributes = state.get("attributes")
    require(isinstance(attributes, dict) and "event_id" in attributes
            and type(attributes.get("media_attached")) is bool
            and type(attributes.get("conversation_active")) is bool, "incomplete_call_state")
    event = attributes["event_id"]
    require((phase == "idle" and event is None
             and not attributes["conversation_active"])
            or (phase != "idle" and isinstance(event, str) and EVENT_ID.fullmatch(event)
                and attributes["conversation_active"] == (phase == "in_call")),
            "contradictory_call_state")
    return phase, event


class Observer:
    def __init__(self, socket, *, deferred=False, cancel=None):
        self.socket = socket
        self.event = None
        self.state = None
        self.prepared_at = None
        self.ring_until = None
        self.ending = False
        self.started_at = None
        self.attached = False
        self.listener_epoch = None
        self.deferred = deferred
        self.cancel = cancel
        self.waiting_ready = False
        self.ready_epoch = None

    async def barrier(self, ping_id, timeout):
        await self.socket.send({"type": "ping", "id": ping_id})
        async with asyncio.timeout(timeout):
            while (pong := await self.socket.next()) != {"id": ping_id, "type": "pong"}:
                self.change(pong)
        self.drain()

    def change(self, message):
        require(isinstance(message, dict) and message.get("type") == "event"
                and message.get("id") == 1, "invalid_subscription_message")
        event = message.get("event")
        require(isinstance(event, dict) and event.get("event_type") == "state_changed"
                and isinstance(event.get("data"), dict), "invalid_state_event")
        data = event["data"]
        if data.get("entity_id") == LISTENER and self.listener_epoch is not None:
            listener = data.get("new_state")
            require(isinstance(listener, dict) and listener.get("entity_id") == LISTENER
                    and isinstance(listener.get("attributes"), dict), "listener_not_ready")
            attrs = listener["attributes"]
            phase = listener.get("state")
            epoch = attrs.get("last_ready"), attrs.get("reconnect_count")
            if self.deferred and self.prepared_at is not None and self.event is None:
                require(phase in {"ready", "reconnecting", "starting"}
                        and attrs.get("media_paused") is False, "listener_not_ready")
                require(type(epoch[1]) is int and epoch[1] >= self.listener_epoch[1],
                        "listener_evidence_missing")
                ready_at = timestamp(epoch[0])
                # The supervisor publishes the new count before the next ready
                # timestamp. That intermediate ready cannot admit a Ring.
                self.waiting_ready = (
                    phase == "ready" and all(attrs.get(key) is True for key in READY_FIELDS)
                    and (ready_at > timestamp(self.ready_epoch[0]) or epoch == self.ready_epoch)
                )
                if self.waiting_ready:
                    self.ready_epoch = epoch
                self.listener_epoch = epoch
                return
            require(phase == "ready", "listener_not_ready")
            require(epoch == self.listener_epoch
                    and attrs.get("listener_ready") is True
                    and attrs.get("runtime_running") is True
                    and attrs.get("supervisor_running") is True
                    and attrs.get("media_paused") is False, "listener_changed_or_reconnected")
            return
        if data.get("entity_id") != CALL:
            return
        old, new = data.get("old_state"), data.get("new_state")
        require(isinstance(old, dict) and isinstance(new, dict)
                and old.get("entity_id") == new.get("entity_id") == CALL,
                "invalid_call_event")
        fired = timestamp(event.get("time_fired"))
        require(self.prepared_at is not None and fired > self.prepared_at, "call_during_arm")
        previous, current = call_identity(old), call_identity(new)
        require(previous == self.state, "call_event_discontinuity")
        phase, event_id = current
        require(phase != "error", "call_state_error")
        if self.deferred and self.event is None:
            require(old["attributes"]["media_attached"] == self.attached
                    and (phase != "idle" or not new["attributes"]["media_attached"]),
                    "contradictory_call_state")
        started = new["attributes"].get("started_at")
        if phase == "ringing":
            if self.event is None:
                require(previous == ("idle", None) and self.prepared_at < timestamp(started)
                        <= fired <= self.ring_until
                        and new["attributes"].get("panel") == "entrance", "ring_predates_ready_or_wrong_panel")
                require(not self.deferred or self.waiting_ready, "listener_not_ready")
                if self.cancel is not None and self.cancel():
                    raise WaitCancelled
                self.event, self.started_at = event_id, started
            else:
                require(previous == current and event_id == self.event
                        and started == self.started_at and old["attributes"] != new["attributes"],
                        "repeated_or_replaced_ring")
        elif phase == "idle":
            require(previous == current or self.ending, "unexpected_call_terminal")
        else:
            require(event_id == self.event and started == self.started_at, "call_identity_changed")
        require(phase == "idle" or new["attributes"].get("panel") == "entrance",
                "call_panel_changed")
        self.state = current
        self.attached = new["attributes"]["media_attached"]

    def drain(self):
        for _ in range(self.socket.pending.qsize()):
            item = self.socket.pending.get_nowait()
            require(item is not None, "observer_disconnected")
            self.change(item)
        require(not self.socket.receiving.done(), "observer_disconnected")


class Media:
    def __init__(self, socket, decoder, attached, marker):
        self.socket = socket
        self.decoder = decoder
        self.attached = attached
        self.marker = marker
        self.scope = None
        self.audio = {}
        self.source = False
        self.hello = False
        self.sequence = 0
        self.decoded = 0
        self.changes = 0
        self.digest = None
        self.rx = 0
        self.reply = {}
        self.last_frame = None
        self.eos = False
        self.binding = None
        self.guard_mic = False
        self.claimed = False
        self.listening = False
        self.expect_release = False
        self.admitted = False
        self.closing_notice = False
        self.requested = set()

    def consume(self, value):
        if isinstance(value, bytes):
            if value.startswith(b"\xa1"):
                require(self.listening and self.scope is not None and len(value) == 321,
                        "invalid_rx_pcm")
                self.rx += 1
                return
            if len(value) < HEADER.size:
                raise Fail("truncated_video_header")
            version, flags, reserved, number, pts, _, _, size = HEADER.unpack_from(value)
            if (not self.hello or version != 2 or reserved or flags not in {1, 2, 5, 6}
                    or not flags & 4 and pts or number != self.sequence + 1
                    or size != len(value) - HEADER.size or not size):
                raise Fail("invalid_video_frame")
            self.sequence = number
            try:
                frames = self.decoder(value[HEADER.size:])
            except Exception:
                raise Fail("h264_decode_failed") from None
            for pixels in frames:
                digest = hashlib.sha256(pixels).digest()
                self.changes += self.digest is not None and self.digest != digest
                self.digest = digest
                self.decoded += 1
                self.last_frame = time.monotonic()
            return

        kind = value.get("type")
        if kind == "intercom_media_ready":
            require(not self.admitted and (value.get("hangup") is True) == self.attached,
                    "invalid_media_admission")
            self.admitted = True
            if self.attached:
                scope = value.get("audio_scope")
                require(isinstance(scope, str) and SCOPE.fullmatch(scope)
                        and value.get("audio") == 1 and value.get("talk") is True
                        and value.get("call_phase") == "ringing"
                        and value.get("binding") is None and value.get("audio_tx") is False,
                        "invalid_attached_admission")
                self.scope = scope
            self.marker("admission", audio_scope=self.scope)
        elif kind == "source_open":
            require(not self.source, "duplicate_source_open")
            self.source = True
            self.marker("source_open", units=self.sequence)
        elif kind == "hello":
            expected = "comelit_attached_miniapp_rtp" if self.attached else "comelit_entrance_rtp"
            require(self.admitted and self.source and not self.hello and value.get("protocol") == 2
                    and value.get("source_kind") == expected
                    and (value.get("attached_webcodecs") is True) == self.attached
                    and value.get("comelit_media_started") is True, "invalid_video_hello")
            self.hello = True
        elif kind == "audio" and self.attached:
            binding = value.get("binding")
            mic = value.get("mic")
            require(value.get("v") == 1 and self.scope is not None
                    and value.get("audio_scope") == self.scope
                    and value.get("rx") in {"off", "pending", "ready", "unavailable"}
                    and type(value.get("subscribed")) is bool
                    and value.get("tx") is (type(binding) is int and binding > 0)
                    and (binding is None or type(binding) is int and binding > 0)
                    and mic in {"off", "unavailable", "ready", "muted"}, "invalid_audio_evidence")
            if self.binding is not None and not self.expect_release:
                require(binding == self.binding, "binding_changed")
            if self.guard_mic:
                require(mic == "ready", "mic_authorization_revoked")
            if not self.claimed:
                require(mic != "ready", "mic_enabled_without_claim")
            self.audio = value
        elif kind in {"answer_result", "hangup_result"}:
            require(kind.removesuffix("_result") in self.requested and kind not in self.reply,
                    "unexpected_control_reply")
            key = "accepted" if kind == "answer_result" else "released"
            require(type(value.get(key)) is bool, "invalid_control_reply")
            self.reply[kind] = value
            self.marker(kind, **{key: value[key]})
        elif kind == "eos":
            require(self.expect_release and value.get("reason") == "intercom_media_ended",
                    "unexpected_media_end")
            self.eos = True
        elif kind == "error":
            code = value.get("code")
            if code in {"session_cleanup_timeout", "intercom_media_busy",
                        "intercom_media_uncertain", "attached_webcodecs_session_limit",
                        "session_limit", "attached_webcodecs_bootstrap_not_ready"}:
                self.marker("media_error", cause=code)
                raise Hold("media_ownership_unavailable")
            if code in {"source_open_failed",
                        "attached_webcodecs_transport_closed",
                        "attached_webcodecs_source_failed",
                        "attached_webcodecs_decoder_init_failed", "intercom_media_start_failed"}:
                self.marker("media_error", cause=code)
            raise Fail("media_open_failed" if not self.decoded else "media_stream_failed")
        elif kind == "session_closing":
            require(not self.attached and not self.admitted and not self.source
                    and not self.closing_notice,
                    "conflicting_viewer")
            self.closing_notice = True
            self.marker("preview_waiting_for_server_teardown")

    async def command(self, kind, **fields):
        if kind in {"answer", "hangup"}:
            require(kind not in self.requested, "duplicate_control_request")
            self.requested.add(kind)
        await self.socket.send({"type": kind, **fields})

    async def audio_action(self, action, **fields):
        await self.command("audio", v=1, action=action, **fields)


class LogEvidence:
    """Project the existing P139F INFO records without retaining raw logs."""

    def __init__(self):
        self.audio = {}
        self.sessions = deque(maxlen=128)
        self.release_uncertain = False

    def record(self, at, message):
        if (message == "Comelit native admission: P135_RESERVATION_RECOVERY=LOCAL_STALE_CLEARED"
                or message.startswith("Comelit preview RELEASE unconfirmed")):
            self.release_uncertain = True
        if message.startswith(("COMELIT_MINIAPP_WEBCODECS ",
                               "COMELIT_MINIAPP_WEBCODECS_SUMMARY ",
                               "COMELIT_MINIAPP_WEBCODECS_SOURCE_TERMINAL ",
                               "Comelit attached WebCodecs owner=")):
            self.sessions.append((at, message))
        match = re.fullmatch(r"Comelit audio scope=(a[1-9][0-9]*) (.+)", message)
        if match is None:
            return
        scope, marker = match.groups()
        if scope not in self.audio:
            require(len(self.audio) < 8, "too_many_audio_scopes")
            self.audio[scope] = {}
        data = self.audio[scope]
        if marker == "native_ipc=available":
            require("native_tx_packets" not in data, "duplicate_audio_scope")
            data.update(native_ipc=True, native_rx_packets=0, native_tx_packets=0, binding=None,
                        first_ws_rx=False, tx_stopped=False)
        if match := re.fullmatch(r"native_rx_packets=([0-9]{1,10})", marker):
            count = int(match[1])
            require(count >= data.get("native_rx_packets", 0), "native_rx_counter_regressed")
            data["native_rx_packets"] = count
        if marker == "viewer=first_ws_rx":
            data["first_ws_rx"] = True
        if match := re.fullmatch(r"native_tx=(bound|unavailable) revision=([0-9]{1,10}) reason=\w+", marker):
            revision = int(match[2])
            require(revision > data.get("revision", 0), "native_binding_revision_regressed")
            data.update(revision=revision, binding=revision if match[1] == "bound" else None,
                        native_tx_packets=0, tx_stopped=False)
        if match := re.fullmatch(r"revision=([0-9]{1,10}) native_tx_packets=([0-9]{1,10}) state=(\w+)", marker):
            count = int(match[2])
            require(int(match[1]) == data.get("revision")
                    and count >= data.get("native_tx_packets", 0), "native_tx_evidence_conflict")
            data.update(native_tx_packets=count, tx_stopped=match[3] in {"flushed", "no_frames"})
        if match := re.fullmatch(r"viewer=closed ws_rx_frames=([0-9]{1,10}) ipc_rx_frames=([0-9]{1,10})", marker):
            require("ws_rx_frames" not in data, "duplicate_audio_viewer_close")
            data.update(ws_rx_frames=int(match[1]), ipc_rx_frames=int(match[2]))

    def sample(self, scope):
        audio = self.audio.get(scope, {})
        return {**(audio if audio.get("native_ipc") else {}), "open_logs": list(self.sessions),
                "release_uncertain": self.release_uncertain}


def open_timeline(logs, entity, opened_at):
    """Project only BASE markers from the time of this one OPEN."""
    if not isinstance(logs, (tuple, list)):
        return []
    result = []
    for item in logs[:128]:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            continue
        at, message = item
        try:
            when = timestamp(at)
        except Hold:
            continue
        if not isinstance(message, str) or when < opened_at:
            continue
        prefix = f"COMELIT_MINIAPP_WEBCODECS entity={entity} "
        if message.startswith(prefix):
            match = re.fullmatch(
                r"event=(session_open|intercom_media_ready|source_open|source_open_failed|"
                r"source_task_joined|pyav_owner_closed|session_close) elapsed_ms=([0-9]{1,9}) "
                r"units=([0-9]{1,9}) bytes=[0-9]+", message[len(prefix):],
            )
            if match:
                marker, elapsed, units = match.groups()
                result.append({"at": when.isoformat(), "marker": marker,
                               "elapsed_ms": int(elapsed), "units": int(units)})
        elif message.startswith(f"COMELIT_MINIAPP_WEBCODECS_SUMMARY entity={entity} "):
            match = re.fullmatch(
                r"units=([0-9]{1,9}) keyframes=[0-9]+ bytes=[0-9]+ "
                r"errors=([0-9]{1,9}) reason=([a-z_]{1,64})",
                message.split(" ", 2)[2],
            )
            if match:
                marker = ("attached_webcodecs_transport_closed" if
                          match[3] == "attached_webcodecs_transport_closed" else "summary")
                result.append({"at": when.isoformat(), "marker": marker,
                               "units": int(match[1]), "errors": int(match[2]), "reason": match[3]})
        elif message.startswith("COMELIT_MINIAPP_WEBCODECS_SOURCE_TERMINAL terminal_cause="):
            cause = message.split("=", 1)[1].split(":", 1)[0]
            if cause in {"source_eof", "source_transport_closed"}:
                result.append({"at": when.isoformat(), "marker": "pyav_source_terminal",
                               "cause": cause})
        elif match := re.fullmatch(
            r"Comelit attached WebCodecs owner=[0-9]+ cause="
            r"(source_open_failed|source_dependency_missing|source_error|source_access_unit_invalid|"
            r"current_owner_guard_failed|native_owner_inactive|unexpected_source_exception|source_not_h264_sdp|"
            r"source_not_h264_rtsp) elapsed_ms=([0-9]{1,9}) ready=(True|False) "
            r"inactive=(True|False) finished=(True|False) activation_done=(True|False) "
            r"units=([0-9]{1,9})", message,
        ):
            cause, elapsed, ready, inactive, finished, activation, units = match.groups()
            result.append({"at": when.isoformat(), "marker": "attached_source", "cause": cause,
                           "elapsed_ms": int(elapsed), "units": int(units), "ready": ready == "True",
                           "inactive": inactive == "True", "finished": finished == "True",
                           "activation_done": activation == "True"})
    if sum(row["marker"] == "session_open" for row in result) != 1:
        return []
    return result


class TestB:
    """One finite run. Probe returns independent reservation, owner and log evidence."""

    __test__ = False

    def __init__(self, ha, entity, decoder, probe, timing=Timing(), emit=None, *,
                 deferred=False, cancel=None, observer_alive=None):
        require(isinstance(entity, str) and re.fullmatch(r"camera\.[a-z0-9_]+", entity),
                "invalid_entrance_entity")
        self.ha, self.entity, self.decoder, self.probe = ha, entity, decoder, probe
        self.time = timing
        self.emit = emit
        self.deferred = deferred
        self.cancel = cancel
        self.observer_alive = observer_alive
        self.ping_id = 2
        if deferred and (timing.ring > 86400 or timing.ping > 60):
            raise ValueError("deferred wait or ping interval exceeds its limit")
        self.report = {"outcome": "HOLD", "phases": [], "functional_failures": [],
                       "operations": {"attached_open": 0, "answer": 0, "hangup": 0,
                                      "preview_open": 0}, "client_tx_frames": 0}
        self.sockets = []
        self.listener_epoch = None
        self.obs = None
        self.media = None
        self.terminal = False
        self.opened_at = None
        self.preview_at = None
        self.first_video = False

    def mark(self, phase, **fields):
        row = {"phase": phase, "at": utcnow().isoformat(), **fields}
        self.report["phases"].append(row)
        if self.emit is not None:
            self.emit(row)

    async def listener(self, budget=0, *, preview_ready=False):
        status = await self.ha.state(LISTENER)
        data = status["attributes"]
        require(status.get("state") == "ready" and all(data.get(key) is True for key in READY_FIELDS)
                and data.get("media_paused") is False, "listener_not_ready")
        if preview_ready:
            require(data.get("preview_transport_ready") is True, "preview_transport_not_ready")
        epoch = data.get("last_ready"), data.get("reconnect_count")
        ready_at = timestamp(epoch[0])
        cycle = data.get("cycle_duration_seconds")
        age = (utcnow() - ready_at).total_seconds()
        require(type(epoch[1]) is int and epoch[1] >= 0 and type(cycle) in {int, float}
                and math.isfinite(cycle) and age >= 0, "listener_evidence_missing")
        require(self.listener_epoch in {None, epoch}, "listener_changed_or_reconnected")
        self.listener_epoch = epoch
        if self.obs is not None and (not self.deferred or self.obs.prepared_at is None):
            self.obs.listener_epoch = epoch
        remaining = cycle - age
        require(budget is None or remaining > budget, "listener_rotation_too_close")
        return remaining

    async def evidence(self, scope=None):
        camera = (await self.ha.state(self.entity))["attributes"]
        require("camera_view_owner" in camera and isinstance(camera.get("media_phase"), str)
                and all(type(camera.get(key)) is bool for key in
                        ("media_active", "media_recovery_admitted",
                         "attached_media_active", "video_forwarding")),
                "camera_ownership_evidence_missing")
        require(camera["camera_view_owner"] is None and not camera["media_recovery_admitted"],
                "conflicting_viewer")
        preview_active = (camera["media_active"] or camera["video_forwarding"]
                          or camera["media_phase"] != "inactive")
        require(self.preview_at is not None or not preview_active, "conflicting_media_owner")
        async with asyncio.timeout(self.time.io):
            data = await self.probe(scope)
        require(isinstance(data, dict) and type(data.get("reservation")) is bool,
                "ownership_evidence_missing")
        require(not data.get("release_uncertain"), "server_release_uncertain")
        return {**data, "camera_idle": not preview_active and not camera["attached_media_active"]}

    async def state(self):
        value = await self.ha.state(CALL)
        self.obs.drain()
        identity = call_identity(value)
        attributes = value["attributes"]
        require(identity == self.obs.state and attributes["media_attached"] == self.obs.attached
                and (identity[0] == "idle" or (attributes.get("started_at") == self.obs.started_at
                                             and attributes.get("panel") == "entrance")),
                "call_readback_disagrees")
        return value

    async def wait(self, condition, seconds, *, media=True):
        deadline = time.monotonic() + seconds
        while True:
            if self.obs is not None:
                self.obs.drain()
            if media and self.media is not None:
                queue = self.media.socket.pending
                # Bound each drain to let deadlines and the other socket advance.
                for _ in range(queue.qsize()):
                    value = queue.get_nowait()
                    if value is None and (self.media.eos or
                                          self.media.expect_release and "hangup_result" in self.media.reply):
                        # A reply survives EOF. The call sensor and reservation
                        # still have to prove remote release independently.
                        break
                    require(value is not None, "websocket_closed")
                    self.media.consume(value)
            if condition():
                return True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            await asyncio.sleep(min(remaining, self.time.poll))

    async def arm(self):
        socket = await self.ha.authenticated()
        self.sockets.append(socket)
        self.obs = Observer(socket, deferred=self.deferred,
                            cancel=self.cancel if self.deferred else None)
        await socket.send({"type": "subscribe_events", "event_type": "state_changed", "id": 1})
        ack = await socket.next()
        require(ack.get("id") == 1 and ack.get("type") == "result"
                and ack.get("success") is True, "subscription_failed")
        baseline = await self.ha.state(CALL)
        require(call_identity(baseline) == ("idle", None)
                and baseline["attributes"]["media_attached"] is False, "call_not_idle_at_arm")
        self.obs.state = ("idle", None)
        remaining = await self.listener(None if self.deferred else self.time.run_budget(),
                                        preview_ready=True)
        data = await self.evidence()
        require(not data["reservation"] and data["camera_idle"], "reservation_at_arm")
        # A same-socket barrier exposes events queued during the baseline reads.
        await self.barrier()
        if self.deferred:
            self.check_observer()
        self.obs.prepared_at = utcnow()
        self.obs.ring_until = self.obs.prepared_at + timedelta(seconds=self.time.ring)
        self.obs.waiting_ready = True
        self.obs.ready_epoch = self.listener_epoch
        if self.deferred:
            self.wait_deadline = time.monotonic() + self.time.ring
        self.mark("ready", ring_window_seconds=self.time.ring, rotation_seconds=int(remaining),
                  ring_until=self.obs.ring_until.isoformat(),
                  listener_last_ready=self.listener_epoch[0], reconnect_count=self.listener_epoch[1],
                  reservation=False, **({"deferred": True, "wait_seconds": self.time.ring}
                                        if self.deferred else {}))

    def check_observer(self):
        require(self.observer_alive is None or self.observer_alive(), "ha_log_stream_eof")
        self.obs.drain()

    async def barrier(self):
        await self.obs.barrier(self.ping_id, self.time.io)
        self.ping_id += 1

    async def wait_deferred(self):
        next_ping = min(self.wait_deadline, time.monotonic() + self.time.ping)
        while True:
            self.check_observer()
            if self.obs.event is not None:
                return True
            if self.cancel is not None and self.cancel():
                raise WaitCancelled
            now = time.monotonic()
            if now >= next_ping:
                try:
                    await self.barrier()
                except (OSError, EOFError, TimeoutError) as exc:
                    raise Hold("observer_ws_barrier_failed") from exc
                self.check_observer()
                if self.obs.event is not None:
                    return True
                if now >= self.wait_deadline:
                    return False
                next_ping = min(self.wait_deadline, now + self.time.ping)
                continue
            try:
                item = await self.obs.socket.next(next_ping - now)
            except TimeoutError:
                continue
            self.obs.change(item)

    async def finish_deferred_wait(self):
        # Freeze the observed generation for the final idle proof.
        require(self.obs.waiting_ready, "listener_not_ready")
        self.listener_epoch = self.obs.listener_epoch
        state = await self.state()
        require(call_identity(state) == ("idle", None) and not self.obs.attached,
                "ring_readback_disagrees")
        await self.listener(None)
        data = await self.evidence()
        require(not data["reservation"] and data["camera_idle"], "reservation_after_wait")
        await self.barrier()
        self.check_observer()
        require(self.obs.waiting_ready and self.obs.listener_epoch == self.listener_epoch
                and self.obs.event is None, "wait_final_state_changed")
        self.report.update(outcome="EXPIRED", reason="wait_expired")

    async def open(self, event=None, *, rotation_limit=None):
        require(rotation_limit is None or time.monotonic() < rotation_limit,
                "listener_rotation_too_close")
        socket = await self.ha.media(self.entity)
        self.sockets.append(socket)
        self.media = Media(socket, self.decoder(), event is not None, self.mark)
        if self.deferred and event is not None:
            self.check_observer()
            require(self.obs.attached, "ring_changed_before_open")
            require(time.monotonic() < rotation_limit, "listener_rotation_too_close")
        else:
            self.obs.drain()
        require(self.obs.state == (("ringing", event) if event is not None else ("idle", None)),
                "call_changed_before_open")
        label = "attached_open" if event is not None else "preview_open"
        self.report["operations"][label] += 1
        if event is not None:
            self.opened_at = utcnow()
            self.mark("attached_open")
        else:
            self.preview_at = utcnow()
        await self.media.command("webcodecs", value="h264",
                                 **({"event_id": event} if event is not None else {}))

    async def watch_media(self, label, *, audio):
        before = self.media.decoded, self.media.changes, self.media.rx
        deadline = time.monotonic() + self.time.observation
        max_gap = min(self.time.observation * 0.75, 1)
        stalled = False

        def observe():
            nonlocal stalled
            last = self.media.last_frame
            if last is None or time.monotonic() - last > max_gap:
                stalled = True
            return stalled or time.monotonic() >= deadline

        await self.wait(observe, self.time.observation)
        video, changes, rx = (after - initial for after, initial in
                              zip((self.media.decoded, self.media.changes, self.media.rx), before))
        self.mark(label, decoded=video, image_changes=changes, client_rx_frames=rx)
        if stalled or video < 2:
            raise Fail("video_stalled")
        if changes == 0:
            raise Fail(f"{label}_static_video")
        if audio:
            await self.rx_evidence(label, rx)

    async def rx_evidence(self, label, rx):
        data = await self.evidence(self.media.scope)
        native = data.get("native_rx_packets")
        first = data.get("first_ws_rx")
        require(type(native) is int and native >= 0 and type(first) is bool,
                "rx_evidence_missing")
        require(data["reservation"], "attached_reservation_lost")
        before_answer = label == "before_answer"
        if before_answer:
            require(self.media.audio.get("subscribed") is True
                    and self.media.audio.get("rx") == "ready", "pre_answer_rx_not_ready")
        if rx > 0:
            require(native > 0 and first and self.media.audio.get("subscribed") is True,
                    "contradictory_rx_evidence")
        elif before_answer:
            # A silent ringing panel is valid only with consistent upstream evidence.
            require(native == 0 and not first, "contradictory_rx_evidence")
        else:
            self.report["functional_failures"].append(f"{label}_rx_missing")
        self.mark("rx_evidence", window=label, native_rx_packets=native, first_ws_rx=first,
                  rx=self.media.audio.get("rx"), subscribed=self.media.audio.get("subscribed"))

    async def bound(self):
        require(await self.wait(
            lambda: self.obs.state == ("in_call", self.obs.event)
            and self.media.audio.get("call_phase") == "in_call"
            and self.media.audio.get("tx") is True, self.time.phase),
            "answer_or_binding_unconfirmed")
        self.media.binding = self.media.audio["binding"]
        require(self.media.audio["mic"] == "off", "unexpected_mic_authorization")
        state = await self.state()
        require(state["attributes"]["media_attached"], "attached_owner_missing")
        await self.listener()
        self.mark("answer_bound", binding=self.media.binding)

    async def send_audio(self):
        self.media.claimed = True
        await self.media.audio_action("claim", binding=self.media.binding)
        require(await self.wait(lambda: self.media.audio.get("mic") == "ready", self.time.phase),
                "mic_claim_unconfirmed")
        self.media.guard_mic = True
        frame = tone()
        first = time.monotonic()
        deadline = first + TX_FRAMES * FRAME_SECONDS + 0.5
        before_video, before_rx = self.media.decoded, self.media.rx
        due = first
        for _ in range(TX_FRAMES):
            await self.wait(lambda: False, max(0, due - time.monotonic()))
            require(self.obs.state == ("in_call", self.obs.event) and self.obs.attached,
                    "call_lost_during_tx")
            now = time.monotonic()
            require(now - due <= FRAME_SECONDS and now < deadline, "tx_pacing_late")
            sent_at = time.monotonic()
            await self.media.socket.send(frame, 2)
            self.report["client_tx_frames"] += 1
            due = sent_at + FRAME_SECONDS
        await self.wait(lambda: False, max(0, due - time.monotonic()))
        self.media.guard_mic = False
        self.mark("tx_window", client_tx_frames=self.report["client_tx_frames"],
                  decoded_video=self.media.decoded - before_video,
                  client_rx_frames=self.media.rx - before_rx,
                  duration_seconds=round(time.monotonic() - first, 3))
        if self.media.decoded - before_video < 2 or self.media.rx == before_rx:
            self.report["functional_failures"].append("full_duplex_media_missing")
        self.mark("mute_requested", binding=self.media.binding)
        await self.media.audio_action("mute")
        require(await self.wait(lambda: self.media.audio.get("mic") == "muted", self.time.phase),
                "mute_unconfirmed")
        self.media.claimed = False
        await self.media.audio_action("release")
        require(await self.wait(lambda: self.media.audio.get("mic") == "off", self.time.phase),
                "mic_release_unconfirmed")

        async def sample_tx():
            data = await self.evidence(self.media.scope)
            count = data.get("native_tx_packets")
            require(data["reservation"] and type(count) is int
                    and 0 <= count <= self.report["client_tx_frames"]
                    and data.get("binding") == self.media.binding, "tx_evidence_missing")
            return count, data.get("tx_stopped")

        mute_deadline = time.monotonic() + self.time.mute
        count, stopped = await sample_tx()
        # The WSS mute response can precede the native flush log. Start
        # counting stability when that receipt reaches the observer.
        receipt_deadline = time.monotonic() + min(self.time.mute / 2, 1)
        while not stopped and time.monotonic() < receipt_deadline:
            await self.wait(lambda: False, self.time.poll)
            count, stopped = await sample_tx()
        require(stopped is True, "native_tx_after_mute_or_stop_unproven")
        await self.wait(lambda: False, max(0, mute_deadline - time.monotonic()))
        final, stopped = await sample_tx()
        require(final == count and stopped is True, "native_tx_after_mute_or_stop_unproven")
        if final == 0:
            self.report["functional_failures"].append("native_tx_missing")
        self.mark("muted_and_released", native_tx_packets=final, binding=self.media.binding,
                  native_tx_stopped=stopped, mic=self.media.audio.get("mic"))

    async def cleanup(self, scope):
        deadline = time.monotonic() + self.time.terminal
        while True:
            await self.listener()
            state = await self.state()
            data = await self.evidence(scope)
            if (self.obs.state == ("idle", None)
                    and state["attributes"]["media_attached"] is False
                    and not data["reservation"] and data["camera_idle"]):
                if scope is not None and not self.terminal:
                    self.terminal = True
                    self.mark("terminal", call_state="idle", reservation=False, listener="ready",
                              listener_last_ready=self.listener_epoch[0],
                              reconnect_count=self.listener_epoch[1])
                started = self.preview_at if scope is None else self.opened_at
                timeline = open_timeline(data.get("open_logs"), self.entity, started)
                closes = [row for row in timeline if row["marker"] == "summary"]
                if closes and any(row["marker"] == "session_close" for row in timeline):
                    expected = "client_close" if scope is None else "intercom_media_ended"
                    require(len(closes) == 1 and closes[0]["reason"] == expected
                            and closes[0]["errors"] == 0
                            and closes[0]["units"] >= self.media.sequence > 0,
                            "server_close_evidence_conflict")
                    if scope is None or "ws_rx_frames" in data:
                        return {**data, "server_units": closes[0]["units"]}
            require(time.monotonic() < deadline, "terminal_evidence_incomplete"
                    if self.terminal and scope is not None else "terminal_cleanup_unconfirmed")
            await asyncio.sleep(10 * self.time.poll)

    async def scenario(self):
        await self.arm()
        if self.deferred:
            if not await self.wait_deferred():
                await self.finish_deferred_wait()
                return
            self.listener_epoch = self.obs.listener_epoch
        elif not await self.wait(lambda: self.obs.event is not None, self.time.ring):
            require(call_identity(await self.state()) == ("idle", None), "ring_readback_disagrees")
            await self.listener()
            data = await self.evidence()
            require(not data["reservation"] and data["camera_idle"], "reservation_after_wait")
            raise Fail("no_call_in_window")
        self.mark("ring", event_id=self.obs.event, ring_started_at=self.obs.started_at)
        if not await self.wait(lambda: self.obs.attached, self.time.phase):
            require(not self.deferred, "attached_owner_not_ready")
            raise Fail("attached_owner_not_ready")
        state = await self.state()
        require(call_identity(state) == ("ringing", self.obs.event)
                and state["attributes"]["media_attached"], "ring_readback_disagrees")
        call_budget = self.time.call_budget() if self.deferred else 0
        remaining = await self.listener(call_budget)
        rotation_limit = time.monotonic() + remaining - call_budget if self.deferred else None
        data = await self.evidence()
        require(data["reservation"], "attached_reservation_missing")
        if self.deferred:
            require(data.get("release_uncertain") is False, "server_release_uncertain")
            await self.barrier()
            self.check_observer()
        else:
            self.obs.drain()
        require(self.obs.state == ("ringing", self.obs.event) and self.obs.attached,
                "ring_changed_before_open")
        await self.open(self.obs.event, rotation_limit=rotation_limit)
        if not await self.wait(lambda: self.media.decoded > 0, self.time.phase):
            raise Fail("first_video_missing")
        self.first_video = True
        await self.watch_media("first_video", audio=False)
        self.media.listening = True
        await self.media.audio_action("listen")
        await self.watch_media("before_answer", audio=True)
        require(self.media.audio.get("mic") in {"off", "unavailable"}
                and self.media.audio.get("binding") is None and self.media.audio.get("tx") is False,
                "pre_answer_mic_or_tx_available")
        data = await self.evidence(self.media.scope)
        require(type(data.get("native_tx_packets")) is int and data["native_tx_packets"] == 0
                and data.get("binding") is None,
                "pre_answer_native_tx_not_zero")
        require(call_identity(await self.state()) == ("ringing", self.obs.event), "call_not_ringing")
        await self.listener()
        self.mark("pre_answer_tx", native_tx_packets=0, client_tx_frames=0)
        await self.wait(lambda: True, 0)
        require(self.obs.state == ("ringing", self.obs.event) and self.obs.attached
                and self.media.audio.get("binding") is None, "answer_admission_changed")
        self.report["operations"]["answer"] += 1
        await self.media.command("answer")
        require(await self.wait(lambda: "answer_result" in self.media.reply, self.time.phase)
                and self.media.reply["answer_result"].get("accepted") is True,
                "answer_not_confirmed")
        self.mark("answer_accepted")
        await self.bound()
        await self.watch_media("after_answer", audio=True)
        require(self.media.audio.get("mic") == "off", "mic_enabled_without_claim")
        await self.listener()
        require(call_identity(await self.state()) == ("in_call", self.obs.event), "call_not_in_call")
        data = await self.evidence(self.media.scope)
        require(data.get("binding") == self.media.binding and data["reservation"]
                and type(data.get("native_tx_packets")) is int and data["native_tx_packets"] == 0,
                "pre_claim_native_tx_not_zero")
        await self.wait(lambda: True, 0)
        require(self.obs.state == ("in_call", self.obs.event) and self.obs.attached
                and self.media.audio.get("mic") == "off", "mic_admission_changed")
        await self.send_audio()

        await self.listener()
        require(call_identity(await self.state()) == ("in_call", self.obs.event), "call_not_in_call")
        await self.wait(lambda: True, 0)
        require(self.obs.state == ("in_call", self.obs.event) and self.obs.attached
                and self.media.audio.get("mic") == "off", "hangup_admission_changed")
        self.obs.ending = True
        self.media.expect_release = True
        self.report["operations"]["hangup"] += 1
        await self.media.command("hangup")
        require(await self.wait(lambda: "hangup_result" in self.media.reply, self.time.terminal)
                and self.media.reply["hangup_result"].get("released") is True, "hangup_unconfirmed")
        self.mark("hangup_acknowledged")
        scope = self.media.scope
        data = await self.cleanup(scope)
        ipc, ws = data.get("ipc_rx_frames"), data.get("ws_rx_frames")
        require(type(ipc) is int and type(ws) is int and ipc >= ws >= self.media.rx >= 0,
                "contradictory_terminal_rx_evidence")
        self.mark("terminal_audio", audio_scope=scope, ipc_rx_frames=ipc, ws_rx_frames=ws)
        await self.media.socket.close()
        self.sockets.remove(self.media.socket)
        await self.listener(preview_ready=True)
        require(call_identity(await self.state()) == ("idle", None), "preview_requires_idle")
        data = await self.evidence()
        require(data["camera_idle"] and not data["reservation"], "preview_requires_idle")
        await self.open()
        if not await self.wait(lambda: self.media.decoded > 0, self.time.phase):
            raise Fail("preview_first_video_missing")
        await self.watch_media("preview", audio=False)
        require((await self.evidence())["reservation"], "preview_reservation_unproven")
        await self.media.socket.close()
        self.sockets.remove(self.media.socket)
        preview = await self.cleanup(None)
        self.obs.drain()
        self.mark("preview_closed", reservation=False, call_state="idle",
                  server_units=preview["server_units"])

    async def run(self):
        try:
            await self.scenario()
            if self.report["outcome"] != "EXPIRED":
                self.report["outcome"] = "FAIL" if self.report["functional_failures"] else "PASS"
        except WaitCancelled:
            self.report.update(outcome="CANCELLED", reason="cancelled_before_ring")
        except Fail as exc:
            self.report["reason"] = str(exc)
            self.report["outcome"] = "FAIL"
        except Hold as exc:
            self.report["reason"] = str(exc)
        except (OSError, EOFError, TimeoutError, ValueError, TypeError, AttributeError, KeyError) as exc:
            self.report["reason"] = type(exc).__name__
        finally:
            for socket in reversed(self.sockets):
                await socket.close()
            if self.opened_at is not None and not self.first_video:
                try:
                    deadline = time.monotonic() + min(self.time.phase, 2)
                    while True:
                        async with asyncio.timeout(self.time.io):
                            data = await self.probe(self.media.scope if self.media else None)
                        timeline = open_timeline(data.get("open_logs") if isinstance(data, dict)
                                                 else None, self.entity, self.opened_at)
                        if (any(row["marker"] in {"summary", "attached_webcodecs_transport_closed"}
                                for row in timeline) or time.monotonic() >= deadline):
                            break
                        await asyncio.sleep(5 * self.time.poll)
                    self.mark("first_open_postflight", timeline=timeline)
                except (Hold, OSError, TimeoutError, ValueError):
                    self.mark("first_open_postflight", timeline=[])
            if self.obs is not None and self.obs.event is not None and not self.terminal:
                self.report["operator_action"] = (
                    "Remote release is unproven. Check the current call in Home Assistant and "
                    "end it with the normal controls if still active. Confirm idle and reservation "
                    "clear before another run."
                )
            if (self.deferred and self.obs is not None and self.obs.event is not None
                    and self.cancel is not None and self.cancel()):
                self.report["cancel_ignored"] = True
        return self.report
