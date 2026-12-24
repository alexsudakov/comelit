"""Bounded visitor-RX mux for the existing HA Ring recording (opt-in only)."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction
from hashlib import sha256
from io import BytesIO
import math
import logging
import os
from pathlib import Path
import tempfile
from collections.abc import Callable
from typing import Any

_RATE = 8000
_SAMPLES = 160
_FRAME_BYTES = _SAMPLES * 2
_MAX_SECONDS = 20
_MAX_VIDEO_BYTES = 48 * 1024 * 1024
_MAX_ANCHORS = 8
_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class VideoAnchor:
    segment: Any
    start: float


class RingAudioCapture:
    """One attached owner, one recording, no TX or browser microphone."""

    def __init__(self, owner: Any, current: Callable[[], bool], *,
                 clock: Callable[[], float], wall: Callable[[], float], seconds: int,
                 consent: Callable[[], bool] = lambda: True) -> None:
        self.owner = owner
        self.current = current
        self.consent = consent
        self.revoked = False
        self.clock = clock
        self.started = clock()
        self.wall_offset = self.started - wall()
        self.seconds = max(0, min(seconds, _MAX_SECONDS))
        self.deadline = self.started + self.seconds
        self.frames: list[tuple[float, bytes]] = []
        self.anchors: dict[tuple[int, int], VideoAnchor] = {}
        self.next_at: float | None = None
        self.active = False

    def permitted(self) -> bool:
        if self.revoked:
            return False
        try:
            if self.consent():
                return True
        except Exception:
            pass
        self.revoked = True
        self.frames.clear()
        return False

    def start(self) -> bool:
        if not self.permitted() or not self.current() or self.seconds <= 0 or not self.owner.ready:
            return False
        self.owner.audio_listeners.add(self.receive)
        self.active = True
        try:
            if self.owner.audio_listen():  # native RX request only, never Answer or TX
                return True
        except Exception:
            pass
        self.close()
        return False

    def close(self) -> None:
        self.active = False
        self.owner.audio_listeners.discard(self.receive)

    def receive(self, pcm: bytes | None) -> None:
        # Runtime passes only verified, current-owner decoded native RX. This
        # listener cannot consume outgoing PCM or claim a microphone.
        if not self.active or not self.permitted() or not self.current() or not self.owner.ready:
            return
        now = self.clock()
        if (now >= self.deadline or not isinstance(pcm, bytes)
                or len(pcm) != _FRAME_BYTES or len(self.frames) >= self.seconds * 50):
            return
        # The existing IPC has no RTP PTS. Use 20 ms frames, preserving arrival
        # gaps larger than jitter, and never compress or extend the capture.
        received_start = max(self.started, now - _SAMPLES / _RATE)
        at = self.next_at
        if at is None or received_start - at > 0.10:
            at = received_start
        if at >= self.deadline:
            return
        self.frames.append((at, pcm))
        self.next_at = at + _SAMPLES / _RATE

    def observe_segments(self, stream: Any, path: Path) -> None:
        """Observe only the existing recording/HLS outputs; do not start a stream."""
        if not self.active or not self.permitted() or not self.current() or len(self.anchors) >= _MAX_ANCHORS:
            return
        try:
            outputs = stream.outputs()
            recorder = outputs.get("recorder")
            hls = outputs.get("hls")
            # Include the potential HA lookback segment even with lookback=0.
            candidates = []
            if hls is not None:
                candidates.extend(list(hls.get_segments())[-2:])
            if recorder is not None and recorder.video_path == str(path):
                candidates.extend(list(recorder.get_segments())[:2])
            for seg in candidates:
                ts = seg.start_time
                if not isinstance(ts, datetime) or ts.tzinfo is None:
                    continue
                at = ts.timestamp() + self.wall_offset
                # Reject an implausible clock or an unrelated historical segment.
                if not math.isfinite(at) or not self.started - self.seconds <= at <= self.deadline:
                    continue
                key = (seg.stream_id, seg.sequence)
                if key not in self.anchors and len(self.anchors) < _MAX_ANCHORS:
                    self.anchors[key] = VideoAnchor(seg, at)
        except Exception:
            # HA API mismatch is a video-only fallback, not recorder failure.
            return

    async def watch_segments(self, stream: Any, path: Path) -> None:
        while self.active and self.permitted() and self.current() and self.clock() < self.deadline:
            self.observe_segments(stream, path)
            await asyncio.sleep(0.025)

    def pcm_for_video(self, start: float, duration: float) -> tuple[bytes, int]:
        """Clip to the actual video and authorised capture interval; retain gaps."""
        if self.revoked or not math.isfinite(duration) or duration <= 0:
            return b"", 0
        # Do not extend recording audio past the physical Ring capture deadline.
        end = min(start + duration, self.deadline)
        size = min(_RATE * (2 * _MAX_SECONDS), max(0, round((end - start) * _RATE)))
        if size <= 0:
            return b"", 0
        pcm = bytearray(size * 2)
        covered = 0
        for at, frame in self.frames:
            offset = round((at - start) * _RATE)
            first = max(0, -offset)
            last = min(_SAMPLES, size - offset, round((self.deadline - at) * _RATE))
            if last > first:
                dest = (offset + first) * 2
                pcm[dest:dest + (last - first) * 2] = frame[first * 2:last * 2]
                covered += last - first
        return (bytes(pcm), covered) if covered else (b"", 0)


def _fingerprint(packets: list[Any]) -> tuple[bytes, ...]:
    return tuple(sha256(bytes(packet)).digest() for packet in packets[:3])


def _segment_fingerprint(av: Any, segment: Any) -> tuple[bytes, ...]:
    if not segment.complete or segment.data_size_with_init > _MAX_VIDEO_BYTES:
        return ()
    with av.open(BytesIO(segment.init + segment.get_data()), mode="r", format="mp4") as source:
        packets = []
        for packet in source.demux(video=0):
            if packet.dts is not None and packet.pts is not None and packet.size:
                packets.append(packet)
                if len(packets) == 3:
                    break
        return _fingerprint(packets)


@dataclass(frozen=True)
class StagedRingAudio:
    path: Path
    original_identity: tuple[int, int, int]
    original_mode: int

    def discard(self) -> None:
        try:
            self.path.unlink(missing_ok=True)
        except OSError:
            _LOGGER.warning("Comelit ring audio staging cleanup failed")

    def publish(self, target: Path) -> str:
        try:
            now = target.stat()
            if (now.st_ino, now.st_size, now.st_mtime_ns) != self.original_identity:
                return "video_changed"
            os.replace(self.path, target)
            try:
                os.chmod(target, self.original_mode)
            except OSError:
                _LOGGER.warning("Comelit ring audio output mode unchanged from private staging mode")
            return "aac_added"
        except OSError:
            return "mux_publish_failed"
        finally:
            self.discard()


def stage_ring_audio(path: Path, capture: RingAudioCapture) -> str | StagedRingAudio:
    """Copy H.264 and add AAC to a staged MP4, without modifying original.

    Run in an executor after the original HA recorder finished. No audio files
    are produced; a failed/ambiguous mux always leaves the original intact.
    """
    if not capture.frames:
        return "no_rx"
    if not capture.anchors:
        return "no_video_anchor"
    staged: Path | None = None
    keep_staged = False
    try:
        # HA Stream already depends on PyAV. No new runtime dependency.
        import av

        stat = path.stat()
        if not 0 < stat.st_size <= _MAX_VIDEO_BYTES:
            return "video_size_unsupported"
        with av.open(str(path), mode="r") as source:
            if len(source.streams.video) != 1 or source.streams.audio:
                return "video_stream_unsupported"
            video = source.streams.video[0]
            if video.codec_context.name != "h264" or video.time_base is None:
                return "video_stream_unsupported"
            packets = [packet for packet in source.demux(video=0)
                       if packet.pts is not None and packet.dts is not None and packet.size]
            if len(packets) < 3 or not packets[0].is_keyframe:
                return "video_invalid"
            key = _fingerprint(packets)
            matches = []
            for anchor in capture.anchors.values():
                try:
                    if _segment_fingerprint(av, anchor.segment) == key:
                        matches.append(anchor.start)
                except Exception:
                    continue
            if len(matches) != 1:
                return "video_anchor_unverified"
            start_pts = min(p.pts for p in packets)
            end_pts = max(p.pts + max(1, p.duration or 0) for p in packets)
            duration = float((end_pts - start_pts) * video.time_base)
            pcm, covered = capture.pcm_for_video(matches[0], duration)
            if not covered:
                return "no_rx_overlap"
            fd, name = tempfile.mkstemp(prefix=".ring-audio-", suffix=".mp4", dir=path.parent)
            os.close(fd)
            staged = Path(name)
            with av.open(str(staged), mode="w", format="mp4", options={"movflags": "+faststart"}) as out:
                output_video = out.add_stream_from_template(video)
                output_audio = out.add_stream("aac", rate=16000)
                output_audio.layout = "mono"
                output_audio.bit_rate = 32000
                # The container video timestamps are unchanged. Audio starts
                # on the matching first video packet's timeline.
                audio_pts = round(float(start_pts * video.time_base) * _RATE)
                encoded = []
                for offset in range(0, len(pcm), 2048):
                    data = pcm[offset:offset + 2048]
                    frame = av.AudioFrame(format="s16", layout="mono", samples=len(data) // 2)
                    frame.sample_rate = _RATE
                    frame.time_base = Fraction(1, _RATE)
                    frame.pts = audio_pts + offset // 2
                    frame.planes[0].update(data)
                    encoded.extend(output_audio.encode(frame))
                encoded.extend(output_audio.encode(None))
                if not encoded:
                    return "aac_encoder_empty"
                pos = 0
                for packet in packets:
                    when = packet.dts * packet.time_base
                    while pos < len(encoded) and encoded[pos].dts * encoded[pos].time_base <= when:
                        out.mux(encoded[pos])
                        pos += 1
                    packet.stream = output_video
                    out.mux(packet)
                for packet in encoded[pos:]:
                    out.mux(packet)
        with av.open(str(staged), mode="r") as result:
            if len(result.streams.video) != 1 or len(result.streams.audio) != 1:
                return "mux_validation_failed"
            if (result.streams.video[0].codec_context.name != "h264"
                    or result.streams.audio[0].codec_context.name != "aac"):
                return "mux_validation_failed"
            counts = {"video": 0, "audio": 0}
            output_first = []
            for packet in result.demux():
                if packet.dts is None or not packet.size:
                    continue
                if packet.stream.type in counts:
                    counts[packet.stream.type] += 1
                if packet.stream.type == "video" and len(output_first) < 3:
                    output_first.append(packet)
            if (counts["video"] != len(packets) or counts["audio"] <= 0
                    or _fingerprint(output_first) != key):
                return "mux_validation_failed"
        # Protect against an external writer/replaced original. Maintain the
        # original permission bits for the already authorised delivery route.
        keep_staged = True
        return StagedRingAudio(staged, (stat.st_ino, stat.st_size, stat.st_mtime_ns), stat.st_mode & 0o777)
    except Exception:
        return "mux_failed"
    finally:
        if staged is not None and not keep_staged:
            try:
                staged.unlink(missing_ok=True)
            except OSError:
                _LOGGER.warning("Comelit ring audio staging cleanup failed")
