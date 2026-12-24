import importlib.util
from pathlib import Path
import struct

P = Path(__file__).resolve().parents[2] / 'custom_components/comelit/miniapp/panel_audio.py'
spec = importlib.util.spec_from_file_location('panel_audio_test', P)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class Clock:
    def __init__(self):
        self.now = 0.0
        self.handles = []

    def call_later(self, delay, callback):
        class Handle:
            cancelled = False
            def cancel(self):
                self.cancelled = True
        h = Handle()
        self.handles.append((self.now + delay, h, callback))
        return h

    def advance(self, end):
        while self.handles:
            self.handles.sort(key=lambda t: t[0])
            at, h, callback = self.handles[0]
            if at > end + 1e-10:
                break
            self.handles.pop(0)
            if not h.cancelled:
                self.now = max(self.now, at)
                callback()
        self.now = end


def test_exact_batch_parser():
    frame = bytes(320)
    batch = b'\xa2' + struct.pack('>I', 7) + (struct.pack('>H', 180) + frame) * 8
    assert module.parse_panel_audio(batch) == (7, [(180, frame)] * 8)
    for invalid in [batch[:-1], batch + batch[5:], b'\xa1' + batch[1:], batch[:5], batch[:5] + b'\x00\x00' + frame,
                    batch[:5] + struct.pack('>H', 181) + frame]:
        assert module.parse_panel_audio(invalid) is None


def test_133ms_burst_preserves_order_and_paces():
    clock = Clock()
    sent = []
    pacer = module.PanelAudioPacer(clock, lambda binding: binding == 7,
        lambda pcm: sent.append((clock.now, pcm)) or True, clock=lambda: clock.now)
    seq = 0
    for i in range(20):
        # 6/7 alternating frames in near-133ms capture batches; no synthetic audio output.
        clock.advance(i * 0.13)
        frames = []
        for j in range(6 + i % 2):
            frames.append((180 - (5 + i % 2 - j) * 20, bytes([seq % 256]) * 320))
            seq += 1
        pacer.add(7, frames)
    clock.advance(3.0)
    assert pacer.accepted == seq == pacer.sent == len(sent)
    assert not pacer.expired and not pacer.overflow
    assert [pcm[0] for _, pcm in sent] == list(range(seq))
    assert all(b[0] - a[0] >= 0.01499 for a, b in zip(sent, sent[1:]))


def test_scope_loss_and_mute_and_congestion_discard_pending():
    clock = Clock()
    binding = 7
    sent = []
    pacer = module.PanelAudioPacer(clock, lambda rev: rev == binding,
        lambda pcm: sent.append(pcm) or True, clock=lambda: clock.now)
    frames = [(180, bytes(320))] * 8
    pacer.add(7, frames)
    pacer.add(7, frames)
    assert len(pacer.queue) == 12 and pacer.overflow == 4
    pacer.clear()
    clock.advance(1.0)
    assert sent == []
    pacer.add(7, frames)
    binding = 8
    clock.advance(2.0)
    assert sent == [] and not pacer.queue
    pacer.add(8, frames)
    # Simulate event-loop pause beyond the age bound.
    clock.now = 3.0
    clock.advance(3.0)
    assert sent == [] and pacer.expired == 8
