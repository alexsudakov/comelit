"""Per-viewer audio boundary, without HA, native subprocess or network."""
from __future__ import annotations

import asyncio
import importlib
from pathlib import Path
import struct
import sys
import types

ROOT = Path(__file__).resolve().parents[2] / "custom_components/comelit/miniapp"
package = types.ModuleType("comelit_audio_boundary_fixture")
package.__path__ = [str(ROOT)]
sys.modules[package.__name__] = package
module = importlib.import_module(package.__name__ + ".webcodecs_audio")


class Owner:
    audio_scope = "attached"
    audio_ipc_rx_frames = 0
    audio_rx = "ready"
    call_phase = "in_call"

    def __init__(self):
        self.audio_mic = None
        self.audio_mic_enabled = False
        self.audio_tx_revision = 7
        self.audio_listeners = set()
        self.frames = []
        self.claims = []
        self.listen_calls = 0

    def audio_listen(self):
        self.listen_calls += 1
        return True

    def audio_claim_mic(self, client):
        self.claims.append(client)
        self.audio_mic = client
        self.audio_mic_enabled = True
        return "ready"

    def audio_release_mic(self, client, mute=False):
        if client is self.audio_mic:
            self.audio_mic_enabled = False
            if not mute:
                self.audio_mic = None

    def audio_unmute_mic(self, client):
        if client is self.audio_mic:
            self.audio_mic_enabled = True
            return True
        return False

    def audio_frame(self, client, pcm):
        assert self.audio_mic is client and self.audio_mic_enabled
        self.frames.append((client, pcm))
        return True


def make(owner, *, panel=False, maxsize=2):
    queue = asyncio.Queue(maxsize=maxsize)
    client = object()
    authority = {"current": True, "tx": True, "independent": True}
    audio = module.WebCodecsViewerAudio(
        client, queue, panel=panel, current=lambda: authority["current"],
        independent_current=lambda: authority["current"] and authority["independent"],
        av_independent=lambda: True, tx_authorized=lambda: authority["tx"],
        tx_binding=lambda: owner.audio_tx_revision if authority["tx"] else None,
        attached_fields=lambda: {"call_phase": owner.call_phase, "hangup": authority["tx"]},
    )
    audio.attach(owner)
    return audio, client, queue, authority


def test_explicit_claim_requires_current_principal_and_binding():
    async def scenario():
        owner = Owner()
        audio, client, _, authority = make(owner)
        frame = b"\xa1" + bytes(320)
        audio.receive_binary(frame)
        assert not owner.claims and not owner.frames and audio.muted
        for binding in (6, True, "7", None):
            audio.control("claim", binding)
            assert not owner.claims
        authority["tx"] = False
        audio.control("claim", 7)
        assert not owner.claims
        authority["tx"] = True
        audio.control("claim", 7)
        assert owner.claims == [client] and not audio.muted
        audio.receive_binary(frame)
        assert owner.frames == [(client, bytes(320))]
        audio.control("mute")
        audio.receive_binary(frame)
        assert len(owner.frames) == 1
        audio.control("unmute")
        audio.receive_binary(frame)
        assert len(owner.frames) == 2
        authority["current"] = False
        audio.receive_binary(frame)
        assert len(owner.frames) == 2 and audio.muted
        assert owner.audio_mic is None
        audio.close()
        assert not owner.audio_listeners
    asyncio.run(scenario())


def test_non_answering_viewer_cannot_take_or_release_the_answering_mic():
    async def scenario():
        owner = Owner()
        first, client, _, _ = make(owner)
        second, _, _, authority = make(owner)
        first.control("claim", 7)
        authority["tx"] = False
        second.control("listen")
        second.control("claim", 7)
        second.control("mute")
        second.receive_binary(b"\xa1" + bytes(320))
        second.close()
        assert owner.audio_mic is client and owner.audio_mic_enabled
        assert not owner.frames and owner.claims == [client]
        assert owner.audio_listeners == {first.notify}
        first.close()
    asyncio.run(scenario())


def test_panel_pending_pcm_is_bound_to_exact_revision_and_cleared_on_revoke():
    async def scenario():
        owner = Owner()
        audio, _, _, authority = make(owner, panel=True)
        audio.control("claim", 7)
        batch = b"\xa2" + struct.pack(">I", 7) + struct.pack(">H", 180) + bytes(320)
        audio.receive_binary(batch)
        assert len(audio.panel_pacer.queue) == 1
        owner.audio_tx_revision = 8
        audio.receive_binary(batch)
        assert not audio.panel_pacer.queue and not owner.frames
        audio.control("claim", 8)
        fresh = b"\xa2" + struct.pack(">I", 8) + struct.pack(">H", 180) + bytes(320)
        audio.receive_binary(fresh)
        assert len(audio.panel_pacer.queue) == 1
        authority["independent"] = False
        assert not audio.panel_current(8)
        audio.revoke(detach=True)
        assert not audio.panel_pacer.queue and not owner.audio_listeners
        assert not owner.frames and owner.audio_mic is None
    asyncio.run(scenario())


def test_rx_queue_coalesces_latest_and_rechecks_authorization_before_flush():
    async def scenario():
        owner = Owner()
        audio, _, queue, authority = make(owner, maxsize=1)
        json_frames, pcm_frames = [], []
        async def send_json(payload):
            json_frames.append(payload)
            return True
        async def send_bytes(payload):
            pcm_frames.append(payload)
            return True

        audio.control("listen")
        audio.notify(bytes([1]) * 320)
        audio.notify(bytes([2]) * 320)
        assert queue.qsize() == 1
        assert await queue.get() == ("audio", "audio")
        assert await audio.flush(send_json, send_bytes)
        assert pcm_frames == [b"\xa1" + bytes([2]) * 320]
        assert json_frames[-1]["subscribed"] is True
        audio.notify(bytes([3]) * 320)
        authority["current"] = False
        assert await queue.get() == ("audio", "audio")
        assert await audio.flush(send_json, send_bytes)
        assert len(pcm_frames) == 1
        assert json_frames[-1] == {
            "type": "audio", "v": 1, "rx": "unavailable",
            "tx": False, "mic": "unavailable",
        }
        assert not owner.audio_listeners
    asyncio.run(scenario())
