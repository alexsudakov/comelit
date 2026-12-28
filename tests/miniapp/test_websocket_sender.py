"""Current output invariants independent of HA, media source and native process."""
from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location(
    "websocket_sender_test",
    Path(__file__).resolve().parents[2] / "custom_components/comelit/miniapp/websocket_sender.py",
)
assert SPEC and SPEC.loader
module = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(module)


class Socket:
    closed = False

    def __init__(self):
        self.sent = []
        self.failure = None

    async def send_json(self, payload):
        if self.failure:
            await self.failure()
        self.sent.append(("json", payload))

    async def send_bytes(self, payload):
        if self.failure:
            await self.failure()
        self.sent.append(("bytes", payload))


def fixture():
    socket = Socket()
    peer = asyncio.Event()
    state = {"authorized": True, "reason": "cancelled"}
    calls = []

    def authorize():
        calls.append("authorize")
        return state["authorized"]

    def note_peer():
        calls.append("peer")
        if state["reason"] == "cancelled":
            state["reason"] = "client_close"

    sender = module.WebCodecsSender(
        socket, peer_closed=peer, access_current=authorize,
        note_peer_closed=note_peer, timeout_seconds=lambda: 0.02,
        send_errors=(ConnectionError, RuntimeError),
    )
    return socket, peer, state, calls, sender


def test_principal_loss_allows_only_terminal_json_not_media():
    async def scenario():
        socket, _, state, calls, sender = fixture()
        assert await sender.send_json({"type": "hello"})
        assert await sender.send_bytes(b"pcm")
        state["authorized"] = False
        for kind in ("hello", "audio", "video", "session_closing"):
            assert not await sender.send_json({"type": kind})
        assert not await sender.send_bytes(b"video")
        for kind in ("error", "eos", "hangup_result"):
            assert await sender.send_json({"type": kind})
        assert socket.sent == [
            ("json", {"type": "hello"}), ("bytes", b"pcm"),
            ("json", {"type": "error"}), ("json", {"type": "eos"}),
            ("json", {"type": "hangup_result"}),
        ]
        assert calls == ["authorize"] * 10
    asyncio.run(scenario())


@pytest.mark.parametrize("terminal", ["cancelled", "intercom_media_ended"])
def test_socket_closed_is_not_peer_evidence_and_terminal_reason_survives(terminal):
    async def scenario():
        socket, peer, state, calls, sender = fixture()
        state["reason"] = terminal
        socket.closed = True
        assert not await sender.send_json({"type": "eos"})
        assert state["reason"] == terminal and "peer" not in calls
        socket.closed = False
        peer.set()
        assert not await sender.send_bytes(b"pcm")
        assert state["reason"] == ("client_close" if terminal == "cancelled" else terminal)
        assert not socket.sent
    asyncio.run(scenario())


def test_failed_send_checks_receive_evidence_and_cancel_is_not_swallowed():
    async def scenario():
        socket, peer, state, calls, sender = fixture()

        async def broken():
            raise ConnectionError
        socket.failure = broken
        assert not await sender.send_bytes(b"pcm")
        assert state["reason"] == "cancelled" and "peer" not in calls

        async def peer_failure():
            peer.set()
            raise RuntimeError
        socket.failure = peer_failure
        assert not await sender.send_json({"type": "hello"})
        assert state["reason"] == "client_close"

        peer.clear()
        async def cancelled():
            raise asyncio.CancelledError
        socket.failure = cancelled
        with pytest.raises(asyncio.CancelledError):
            await sender.send_bytes(b"pcm")
        assert not sender.stalled
    asyncio.run(scenario())


@pytest.mark.parametrize("method,payload", [("send_json", {"type": "hello"}), ("send_bytes", b"pcm")])
def test_send_timeout_marks_stall_without_inventing_peer_close(method, payload):
    async def scenario():
        socket, peer, state, calls, sender = fixture()
        block = asyncio.Event()
        socket.failure = block.wait
        assert not await getattr(sender, method)(payload)
        assert sender.stalled and state["reason"] == "cancelled"
        assert not socket.sent and not peer.is_set() and "peer" not in calls
    asyncio.run(scenario())
