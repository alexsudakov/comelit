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
_EXTENDED_CAPTURE_SECONDS = 120
# HA writes whole segments, so reserve a bounded timeline margin without
# admitting extra RX. Extended mode starts the real recorder without lookback.
_EXTENDED_MAX_SECONDS = 130
_MAX_VIDEO_BYTES = 48 * 1024 * 1024
_MAX_ANCHORS = 8
_MAX_VIDEO_AUDIT_PACKETS = 2000
_RECORDING_PHASES = ("pre_request", "pending", "bound", "unknown")
_MAX_TIMING_MS = 2_147_483_647
_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class VideoAnchor:
    segment: Any
    start: float


@dataclass
class _ArrivalStats:
    frames: int = 0
    first_ms: int = -1
    last_ms: int = -1
    max_gap_ms: int = 0
    reanchors: int = 0

    def observe(self, offset_ms: int, reanchored: bool) -> None:
        if self.first_ms < 0:
            self.first_ms = offset_ms
        if self.last_ms >= 0:
            self.max_gap_ms = max(self.max_gap_ms, offset_ms - self.last_ms)
        self.last_ms = offset_ms
        self.frames += 1
        self.reanchors += int(reanchored)


class RingAudioCapture:
    """One attached owner, one recording, no TX or browser microphone."""

    def __init__(self, owner: Any, current: Callable[[], bool], *,
                 clock: Callable[[], float], wall: Callable[[], float], seconds: int,
                 consent: Callable[[], bool] = lambda: True, full_clip: bool = False,
                 extended_clip: bool = False) -> None:
        self.owner = owner
        self.current = current
        self.consent = consent
        self.revoked = False
        self.clock = clock
        self.started = clock()
        self.wall_offset = self.started - wall()
        self.full_clip = full_clip
        self.max_seconds = _EXTENDED_MAX_SECONDS if full_clip and extended_clip else _MAX_SECONDS
        if full_clip and extended_clip:
            self.seconds = max(0, min(seconds, _EXTENDED_CAPTURE_SECONDS))
        else:
            self.seconds = (self.max_seconds if full_clip and seconds > 0 else
                            max(0, min(seconds, _LEGACY_MAX_SECONDS)))
        self.deadline = self.started + self.seconds
        self.frames: list[tuple[float, bytes]] = []
        self.anchors: dict[tuple[int, int], VideoAnchor] = {}
        self.next_at: float | None = None
        self.last_rtp_timestamp: int | None = None
        self.video_finished_at: float | None = None
        self.active = False
        # Recording-only, accepted PCM callback timing; not native ingress,
        # RTP timing or an estimate of dropped network packets.
        self._arrivals = {phase: _ArrivalStats() for phase in _RECORDING_PHASES}
        self._observability_reported = False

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
        self._arrivals.clear()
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
        # Anchor the actual RTP sample clock at the first admitted callback.
        # The clock is scoped to this native owner, never to the browser or
        # another call. Consecutive samples preserve burst order and losses
        # even when arrival intervals are much shorter than 20 ms.
        received_start = max(self.started, now - _SAMPLES / _RATE)
        rtp = getattr(self.owner, "audio_frame_rtp_timestamp", None)
        if type(rtp) is not int or not 0 <= rtp <= 0xFFFFFFFF:
            rtp = None
        at = self.next_at
        reanchored = False
        if at is None:
            at = received_start
        elif rtp is not None and self.last_rtp_timestamp is not None:
            delta = (rtp - self.last_rtp_timestamp) & 0xFFFFFFFF
            predicted = at + (delta - _SAMPLES) / _RATE
            # A single RTP discontinuity must not fabricate silence far into
            # the future, overwrite old PCM, or extend the capture window.
            if (0 < delta <= self.seconds * _RATE and delta % _SAMPLES == 0
                    and received_start - 0.50 <= predicted <= received_start + 0.125):
                at = predicted
            else:
                at = max(at, received_start)
                reanchored = True
        elif received_start - at > 0.10:
            # Backward-compatible legacy helper (no RTP clock); do not infer
            # individual lost packets from arrival jitter alone.
            at = received_start
            reanchored = True
        if at >= self.deadline:
            return
        self.frames.append((at, pcm))
        self.next_at = at + _SAMPLES / _RATE
        self.last_rtp_timestamp = rtp
        # Observability must not affect media or the existing arrival clock.
        try:
            phase = getattr(self.owner, "call_phase", None)
            requested = getattr(self.owner, "answer_requested", None)
            if phase == "in_call":
                key = "bound"
            elif requested is True:
                key = "pending"
            elif requested is False and phase == "ringing":
                key = "pre_request"
            else:
                key = "unknown"
            offset_ms = max(0, min(self.seconds * 1000, round((now - self.started) * 1000)))
            self._arrivals[key].observe(offset_ms, reanchored)
        except Exception:
            pass

    def report_observability(self) -> None:
        """One bounded summary; absent phases have explicit zero counts.

        Offsets are relative to this capture admission, not Ring or RTP time.
        'pending' starts at the accepted backend Answer request, while 'bound'
        requires the owner's in_call state. No media or native identifiers.
        """
        if self._observability_reported:
            return
        self._observability_reported = True
        if not self.permitted():
            return
        for phase in _RECORDING_PHASES:
            stats = self._arrivals[phase]
            _LOGGER.info(
                "Comelit ring audio capture_timing phase=%s frames=%d first_ms=%d "
                "last_ms=%d max_gap_ms=%d reanchors=%d",
                phase, stats.frames, stats.first_ms, stats.last_ms,
                stats.max_gap_ms, stats.reanchors,
            )

    def observe_segments(self, stream: Any, path: Path, *, final_recorder: Any = None) -> None:
        """Observe the existing recorder/HLS outputs; never start a stream.

        At end, capture only the exact old recorder's anchor metadata before
        removing it. Do not look at HLS or a replacement recorder when the
        old native owner is inactive; this cannot admit any additional RX.
        """
        if not self.active or not self.permitted() or len(self.anchors) >= _MAX_ANCHORS:
            return
        if final_recorder is None and not self.current():
            return
        try:
            outputs = stream.outputs()
            recorder = outputs.get("recorder")
            hls = outputs.get("hls")
            candidates = []
            if final_recorder is not None:
                if recorder is not final_recorder or recorder.video_path != str(path):
                    return
            elif hls is not None:
                # The ordinary HA async_record path may still prepend HLS.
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
        # over the actual video length (up to the selected cap). Real RX is still collected
        # only while the original HA record runs (30 s ordinary full clip, or
        # at most 120 s when explicitly opting in). The 130 s extended audio
        # timeline cap accommodates HA's segment/pre-roll margin; it does not
        # admit RX past the recording deadline.
        # Uncaptured leading/trailing intervals are silence, never speech.
        if self.full_clip:
            end = min(start + duration, start + self.max_seconds)
        else:
            end = min(start + duration, self.deadline)
        size = min(_RATE * self.max_seconds, max(0, round((end - start) * _RATE)))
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


def validate_extended_video_bound(path: Path, maximum_seconds: int) -> bool:
    """Bound the *published* extended MP4, video AND any AAC presentation.

    HA may retain the final whole segment. Refuse an unverified/malformed
    duration or oversized presentation rather than silently exceed the
    explicit bounded margin. Packet-only walk; no video decoding. Check
    container and each declared stream duration when present as well as all
    actual packet ranges. Conservative on encoder priming/padding: a mux
    over the bound is discarded and the verified raw video can still publish.
    """
    try:
        import av
        with av.open(str(path), mode="r") as source:
            if len(source.streams.video) != 1 or len(source.streams.audio) > 1:
                return False
            if len(source.streams) != 1 + len(source.streams.audio):
                return False
            if source.duration is not None and not 0 < Fraction(source.duration, av.time_base) <= maximum_seconds:
                return False
            first: Fraction | None = None
            end: Fraction | None = None
            count = 0
            counts: dict[int, int] = {}
            for stream in source.streams:
                if stream.duration is not None:
                    tick = Fraction(stream.time_base)
                    if tick <= 0 or not 0 < stream.duration * tick <= maximum_seconds:
                        return False
                counts[stream.index] = 0
            for packet in source.demux():
                if not packet.size:
                    continue
                count += 1
                if (count > 12000 or packet.pts is None or packet.dts is None
                        or packet.time_base is None or packet.duration is None or packet.duration <= 0):
                    return False
                tick = Fraction(packet.time_base)
                if tick <= 0 or packet.stream.index not in counts:
                    return False
                counts[packet.stream.index] += 1
                pts = packet.pts * tick
                packet_end = (packet.pts + packet.duration) * tick
                first = pts if first is None else min(first, pts)
                end = packet_end if end is None else max(end, packet_end)
                if end - first > maximum_seconds:
                    return False
            return (first is not None and end is not None
                    and all(counts.values()) and 0 < end - first <= maximum_seconds)
    except Exception:
        return False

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


def _bounded_ms(delta: Fraction) -> int:
    return min(_MAX_TIMING_MS, max(0, round(delta * 1000)))


class _SourceVideoTiming:
    """Bounded packet-time observations, not a decoded-frame loss estimate."""

    def __init__(self) -> None:
        self.packets = 0
        self.pts_missing = 0
        self.dts_missing = 0
        self.pts_backwards = 0
        self.dts_nonincreasing = 0
        self.duration_invalid = 0
        self.duration_max_ms = 0
        self.dts_max_gap_ms = 0
        self._pts: list[Fraction] = []
        self._last_dts: Fraction | None = None

    def observe(self, packet: Any) -> None:
        if self.packets >= _MAX_VIDEO_AUDIT_PACKETS:
            return
        self.packets += 1
        try:
            tick = Fraction(packet.time_base)
            if tick <= 0:
                raise ValueError("invalid tick")
        except (ValueError, TypeError, ZeroDivisionError, OverflowError):
            self.pts_missing += 1
            self.dts_missing += 1
            self.duration_invalid += 1
            return
        if packet.pts is None:
            self.pts_missing += 1
        else:
            pts = packet.pts * tick
            if self._pts and pts < self._pts[-1]:
                # Demux order differs from display order for B-frames.
                self.pts_backwards += 1
            self._pts.append(pts)
        if packet.dts is None:
            self.dts_missing += 1
        else:
            dts = packet.dts * tick
            if self._last_dts is not None:
                delta = dts - self._last_dts
                if delta <= 0:
                    self.dts_nonincreasing += 1
                else:
                    self.dts_max_gap_ms = max(self.dts_max_gap_ms, _bounded_ms(delta))
            self._last_dts = dts
        if packet.duration is None or packet.duration <= 0:
            self.duration_invalid += 1
        else:
            self.duration_max_ms = max(self.duration_max_ms, _bounded_ms(packet.duration * tick))

    def report(self, status: str) -> None:
        display_order = sorted(set(self._pts))
        max_pts_gap_ms = max(
            (_bounded_ms(b - a) for a, b in zip(display_order, display_order[1:])),
            default=0,
        )
        _LOGGER.info(
            "Comelit ring video source_timing status=%s packets=%d pts_missing=%d "
            "dts_missing=%d pts_duplicate=%d pts_backwards=%d dts_nonincreasing=%d "
            "pts_max_gap_ms=%d dts_max_gap_ms=%d duration_invalid=%d duration_max_ms=%d",
            status, self.packets, self.pts_missing, self.dts_missing,
            len(self._pts) - len(display_order), self.pts_backwards,
            self.dts_nonincreasing, max_pts_gap_ms, self.dts_max_gap_ms,
            self.duration_invalid, self.duration_max_ms,
        )


def _audit_source_video(av: Any, path: Path) -> None:
    """Decode the local source once; log only counts, never decoded imagery.

    This is deliberately separate from packet identity. Corrupt input must
    remain deliverable as available video; it is not evidence that AAC mux
    corrupted H.264. No re-encoding or reconstruction of missing frames.
    """
    frames = corrupt = errors = 0
    timing = _SourceVideoTiming()
    status = "unavailable"
    try:
        with av.open(str(path), mode="r") as source:
            if len(source.streams.video) != 1:
                return
            video = source.streams.video[0]
            if video.codec_context.name != "h264":
                return
            if video.width * video.height > 1920 * 1080:
                status = "skipped_resolution"
                _LOGGER.info("Comelit ring video source_audit=skipped_resolution")
                return
            video.codec_context.thread_count = 1
            with av.logging.Capture(local=True) as messages:
                for packet in source.demux(video=0):
                    if packet.size:
                        if timing.packets >= _MAX_VIDEO_AUDIT_PACKETS:
                            status = "bounded"
                            _LOGGER.info("Comelit ring video source_audit=bounded frames=%d corrupt=%d", frames, corrupt)
                            return
                        timing.observe(packet)
                    try:
                        for frame in packet.decode():
                            frames += 1
                            corrupt += int(bool(frame.is_corrupt))
                            if frames > 1000:
                                status = "bounded"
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
            status = "complete"
            _LOGGER.info("Comelit ring video source_audit=complete frames=%d corrupt=%d errors=%d decoder_warnings=%d",
                         frames, corrupt, errors, logged_errors)
    except Exception:
        status = "unavailable"
        _LOGGER.info("Comelit ring video source_audit=unavailable frames=%d corrupt=%d errors=%d", frames, corrupt, errors)
    finally:
        try:
            timing.report(status)
        except Exception:
            pass


def _audit_source_packet_timing(av: Any, path: Path) -> None:
    """Cheap demux-only fallback for completed clips without usable RX/anchor.

    Never introduce a decoder pass in the former fast video-only path.
    """
    timing = _SourceVideoTiming()
    status = "packet_only_unavailable"
    try:
        with av.open(str(path), mode="r") as source:
            if len(source.streams.video) != 1 or source.streams.video[0].codec_context.name != "h264":
                return
            for packet in source.demux(video=0):
                if not packet.size:
                    continue
                if timing.packets >= _MAX_VIDEO_AUDIT_PACKETS:
                    status = "packet_only_bounded"
                    return
                timing.observe(packet)
            status = "packet_only_complete"
    except Exception:
        pass
    finally:
        try:
            timing.report(status)
        except Exception:
            pass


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
    if not capture.frames or not capture.anchors:
        # Same completed, already-authorised source MP4, same bounded audit
        # worker. No RX/anchor must still leave the original video untouched.
        outcome = "no_rx" if not capture.frames else "no_video_anchor"
        try:
            if 0 < path.stat().st_size <= _MAX_VIDEO_BYTES:
                import av
                _audit_source_packet_timing(av, path)
        except Exception:
            pass
        return outcome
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
