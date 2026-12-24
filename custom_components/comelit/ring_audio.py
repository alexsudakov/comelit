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
_LEGACY_MAX_SECONDS = 20
_MAX_SECONDS = 30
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
                 consent: Callable[[], bool] = lambda: True, full_clip: bool = False) -> None:
        self.owner = owner
        self.current = current
        self.consent = consent
        self.revoked = False
        self.clock = clock
        self.started = clock()
        self.wall_offset = self.started - wall()
        self.full_clip = full_clip
        self.seconds = (_MAX_SECONDS if full_clip and seconds > 0 else
                        max(0, min(seconds, _LEGACY_MAX_SECONDS)))
        self.deadline = self.started + self.seconds
        self.frames: list[tuple[float, bytes]] = []
        self.anchors: dict[tuple[int, int], VideoAnchor] = {}
        self.next_at: float | None = None
        self.video_finished_at: float | None = None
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

    def video_origin(self, anchor: float, duration: float) -> float:
        """Keep the matched HA timestamp unless it implies future video.

        HA segment start_time uses the stream muxer clock, which can be late
        relative to packets buffered before it. Every recorded video packet
        must have arrived by the recorder's successful return. This provides
        a conservative upper bound on the origin when its estimated end lies
        in the future. Still an approximate alignment, not an RTP audio PTS.
        """
        finished = self.video_finished_at
        if (self.full_clip and finished is not None and math.isfinite(finished)
                and math.isfinite(duration) and duration > 0
                and anchor + duration > finished + 0.50):
            bound = finished - duration
            if self.started - self.seconds <= bound <= anchor:
                return bound
        return anchor

    def pcm_for_video(self, start: float, duration: float) -> tuple[bytes, int]:
        """Clip to the actual video and authorised capture interval; retain gaps."""
        if self.revoked or not math.isfinite(duration) or duration <= 0:
            return b"", 0
        # In the explicitly authorised full-clip mode reserve audio timeline
        # over the actual video length (up to 30 s). Real RX is still collected
        # only while the original HA record runs, at most 30 s from admission.
        # Uncaptured leading/trailing intervals are silence, never speech.
        if self.full_clip:
            end = min(start + duration, start + _MAX_SECONDS)
        else:
            end = min(start + duration, self.deadline)
        size = min(_RATE * _MAX_SECONDS, max(0, round((end - start) * _RATE)))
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


@dataclass(frozen=True)
class VideoPacketIdentity:
    digest: bytes
    pts: Fraction
    dts: Fraction
    duration: Fraction
    tick: Fraction
    keyframe: bool


def _video_packet_identity(packet: Any) -> VideoPacketIdentity:
    tb = Fraction(packet.time_base)
    return VideoPacketIdentity(
        sha256(bytes(packet)).digest(), packet.pts * tb, packet.dts * tb,
        (packet.duration or 0) * tb, tb, bool(packet.is_keyframe),
    )


def _video_packets_match(original: list[VideoPacketIdentity], output: list[VideoPacketIdentity]) -> bool:
    """Verify ALL packet bytes and timestamp deltas (allow mux tick rounding)."""
    if not original or len(original) != len(output):
        return False
    origin, staged_origin = original[0].dts, output[0].dts
    for a, b in zip(original, output):
        tolerance = max(a.tick, b.tick)
        if a.digest != b.digest or a.keyframe != b.keyframe:
            return False
        if (abs((a.pts - origin) - (b.pts - staged_origin)) > tolerance
                or abs((a.dts - origin) - (b.dts - staged_origin)) > tolerance):
            return False
        if bool(a.duration) != bool(b.duration) or abs(a.duration - b.duration) > tolerance:
            return False
    return True


def _audit_source_video(av: Any, path: Path) -> None:
    """Decode the local source once; log only counts, never decoded imagery.

    This is deliberately separate from packet identity. Corrupt input must
    remain deliverable as available video; it is not evidence that AAC mux
    corrupted H.264. No re-encoding or reconstruction of missing frames.
    """
    frames = corrupt = errors = 0
    try:
        with av.open(str(path), mode="r") as source:
            video = source.streams.video[0]
            if video.width * video.height > 1920 * 1080:
                _LOGGER.info("Comelit ring video source_audit=skipped_resolution")
                return
            video.codec_context.thread_count = 1
            with av.logging.Capture(local=True) as messages:
                for packet in source.demux(video=0):
                    try:
                        for frame in packet.decode():
                            frames += 1
                            corrupt += int(bool(frame.is_corrupt))
                            if frames > 1000:
                                _LOGGER.info("Comelit ring video source_audit=bounded frames=%d corrupt=%d", frames, corrupt)
                                return
                    except Exception:
                        errors += 1
                # PyAV's decoder may conceal broken macroblocks without an
                # exception. Keep only a count of the known error diagnostics.
                logged_errors = sum(1 for _, _, message in messages
                                    if any(mark in str(message).lower() for mark in (
                                        "error while decoding", "corrupted macroblock",
                                        "out of range intra", "invalid nal", "concealing")))
            _LOGGER.info("Comelit ring video source_audit=complete frames=%d corrupt=%d errors=%d decoder_warnings=%d",
                         frames, corrupt, errors, logged_errors)
    except Exception:
        _LOGGER.info("Comelit ring video source_audit=unavailable frames=%d corrupt=%d errors=%d", frames, corrupt, errors)


def _segment_fingerprint(av: Any, segment: Any) -> tuple[bytes, ...]:
    if not segment.complete or segment.data_size_with_init > _MAX_VIDEO_BYTES:
        return ()
    with av.open(BytesIO(segment.init + segment.get_data()), mode="r", format="mp4") as source:
        packets = []
        for packet in source.demux(video=0):
            if not packet.size:
                continue
            if packet.dts is None or packet.pts is None or packet.time_base is None:
                return ()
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
            packets = []
            for packet in source.demux(video=0):
                if not packet.size:
                    continue  # demux flush packet only
                if packet.pts is None or packet.dts is None or packet.time_base is None:
                    _LOGGER.warning("Comelit ring video packet_validation=source_timestamp_missing")
                    return "video_invalid"
                packets.append(packet)
            if len(packets) < 3 or not packets[0].is_keyframe:
                return "video_invalid"
            key = _fingerprint(packets)
            original_packets = [_video_packet_identity(packet) for packet in packets]
            original_extradata = bytes(video.codec_context.extradata or b"")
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
            origin = capture.video_origin(matches[0], duration)
            pcm, covered = capture.pcm_for_video(origin, duration)
            if not covered:
                return "no_rx_overlap"
            _LOGGER.info("Comelit ring audio timeline video_ms=%d audio_ms=%d rx_ms=%d anchor_offset_ms=%d anchor_correction_ms=%d capture_limit_ms=%d",
                         round(duration * 1000), round(len(pcm) / 2 / _RATE * 1000),
                         round(covered / _RATE * 1000), round((matches[0] - capture.started) * 1000),
                         round((origin - matches[0]) * 1000), capture.seconds * 1000)
            # Observe source decoder integrity before creating the output. The
            # audit is read-only and optional, so a decoder error cannot
            # destroy video or suppress the otherwise valid visitor audio.
            _audit_source_video(av, path)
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
            if bytes(result.streams.video[0].codec_context.extradata or b"") != original_extradata:
                _LOGGER.warning("Comelit ring video packet_validation=extradata_mismatch")
                return "mux_validation_failed"
            counts = {"video": 0, "audio": 0}
            output_packets = []
            for packet in result.demux():
                if not packet.size:
                    continue
                if packet.stream.type in counts:
                    if packet.pts is None or packet.dts is None or packet.time_base is None:
                        _LOGGER.warning("Comelit ring video packet_validation=output_timestamp_missing")
                        return "mux_validation_failed"
                    counts[packet.stream.type] += 1
                if packet.stream.type == "video":
                    output_packets.append(_video_packet_identity(packet))
            if counts["audio"] <= 0 or not _video_packets_match(original_packets, output_packets):
                _LOGGER.warning("Comelit ring video packet_validation=failed original=%d output=%d",
                                len(original_packets), len(output_packets))
                return "mux_validation_failed"
            _LOGGER.info("Comelit ring video packet_validation=pass packets=%d", len(output_packets))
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
