"""Bounded microphone ingress for authenticated wall-panel viewers only."""
from collections import deque
import struct
import time

PANEL_AUDIO_TAG = 0xA2
PANEL_AUDIO_BATCH_LIMIT = 8
PANEL_AUDIO_MSG_LIMIT = 5 + PANEL_AUDIO_BATCH_LIMIT * 322
PANEL_AUDIO_QUEUE_LIMIT = 12
PANEL_AUDIO_LEAD = 0.12


def parse_panel_audio(data: bytes):
    """Return exact binding and (remaining freshness ms, PCM) pairs."""
    if (len(data) < 327 or len(data) > PANEL_AUDIO_MSG_LIMIT
            or data[0] != PANEL_AUDIO_TAG or (len(data) - 5) % 322):
        return None
    binding = struct.unpack_from('>I', data, 1)[0]
    frames = []
    for pos in range(5, len(data), 322):
        remaining = struct.unpack_from('>H', data, pos)[0]
        if not 1 <= remaining <= 180:
            return None
        frames.append((remaining, data[pos + 2:pos + 322]))
    return binding, frames


class PanelAudioPacer:
    """No catch-up burst, no unbounded buffering, no work after scope loss."""
    def __init__(self, loop, current, send, *, clock=time.monotonic):
        self.loop = loop
        self.current = current
        self.send = send
        self.clock = clock
        self.queue = deque()
        self.handle = None
        self.next_at = None
        self.accepted = self.sent = self.expired = self.overflow = self.cleared = 0

    def clear(self):
        if self.handle is not None:
            self.handle.cancel()
        self.handle = None
        self.next_at = None
        self.cleared += len(self.queue)
        self.queue.clear()

    def add(self, binding, frames):
        if not self.current(binding):
            self.clear()
            return
        now = self.clock()
        if not self.queue and (self.next_at is None or self.next_at < now - 0.02):
            self.next_at = now + PANEL_AUDIO_LEAD
        for remaining, pcm in frames:
            self.accepted += 1
            if len(self.queue) >= PANEL_AUDIO_QUEUE_LIMIT:
                self.queue.popleft()
                self.overflow += 1
            self.queue.append((binding, now + remaining / 1000 + PANEL_AUDIO_LEAD, pcm))
        self._schedule()

    def _schedule(self):
        if self.handle is None and self.queue:
            self.handle = self.loop.call_later(max(0, self.next_at - self.clock()), self._drain)

    def _drain(self):
        self.handle = None
        now = self.clock()
        if not self.queue:
            return
        if not self.current(self.queue[0][0]):
            self.clear()
            return
        while self.queue and self.queue[0][1] <= now:
            self.queue.popleft()
            self.expired += 1
        if not self.queue:
            self.next_at = None
            return
        binding, _, pcm = self.queue.popleft()
        if not self.current(binding) or not self.send(pcm):
            self.cleared += 1
            self.clear()
            return
        self.sent += 1
        self.next_at = max(now + 0.015, self.next_at + 0.02)
        self._schedule()
