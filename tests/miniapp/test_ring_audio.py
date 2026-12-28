"""Offline media and lifecycle proof for visitor-only Ring audio."""
from datetime import datetime, timezone
from fractions import Fraction
import importlib.util
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("ring_audio_under_test", ROOT / "custom_components/comelit/ring_audio.py")
ring = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = ring
spec.loader.exec_module(ring)


class Owner:
    def __init__(self):
        self.audio_listeners = set()
        self.ready = True
        self.answer_requested = False
        self.call_phase = "ringing"
        self.listen_calls = 0
        self.stopping = False

    def audio_listen(self):
        self.listen_calls += 1
        return True


def new_capture():
    owner = Owner()
    clock = [100.0]
    current = [True]
    cap = ring.RingAudioCapture(owner, lambda: current[0], clock=lambda: clock[0], wall=lambda: 100.0, seconds=20)
    return cap, owner, clock, current


def test_scope_and_deadline_and_gap():
    cap, owner, clock, current = new_capture()
    assert cap.start()
    assert owner.listen_calls == 1 and len(owner.audio_listeners) == 1
    pcm = bytes(320)
    clock[0] = 100.02; cap.receive(pcm)
    clock[0] = 100.04; cap.receive(b"bad"); cap.receive(pcm)
    clock[0] = 101.02; cap.receive(pcm)
    assert [round(t - 100, 2) for t, _ in cap.frames] == [0, .02, 1]
    current[0] = False; clock[0] = 102; cap.receive(pcm)
    current[0] = True; clock[0] = 120; cap.receive(pcm)
    assert len(cap.frames) == 3
    data, covered = cap.pcm_for_video(100.01, 2)
    assert covered == 400  # 10ms + 20ms + 20ms, no compressed gaps
    assert len(data) == 2 * 8000 * 2
    cap.close()
    assert not owner.audio_listeners
    cap.receive(pcm)
    assert len(cap.frames) == 3


def test_unavailable_owner_and_unrelated_output():
    cap, owner, clock, current = new_capture()
    current[0] = False
    assert not cap.start() and owner.listen_calls == 0
    current[0] = True
    owner.audio_listen = lambda: False
    assert not cap.start() and not owner.audio_listeners
    owner.audio_listen = lambda: True
    assert cap.start()
    segment = SimpleNamespace(start_time=datetime.fromtimestamp(100, timezone.utc), stream_id=2, sequence=3)
    wrong = SimpleNamespace(video_path="wrong.mp4", get_segments=lambda: [segment])
    cap.observe_segments(SimpleNamespace(outputs=lambda: {"recorder": wrong}), Path("right.mp4"))
    assert not cap.anchors
    right = SimpleNamespace(video_path="right.mp4", get_segments=lambda: [segment])
    cap.observe_segments(SimpleNamespace(outputs=lambda: {"recorder": right}), Path("right.mp4"))
    assert list(cap.anchors) == [(2, 3)]
    cap.close()


def make_video(av, path, *, frames=45):
    with av.open(str(path), mode="w", format="mp4") as dst:
        stream = dst.add_stream("libx264", rate=15)
        stream.width, stream.height, stream.pix_fmt = 160, 120, "yuv420p"
        stream.options = {"preset": "ultrafast", "tune": "zerolatency", "g": "15", "bf": "0"}
        for i in range(frames):
            frame = av.VideoFrame(160, 120, "yuv420p")
            for n, plane in enumerate(frame.planes):
                plane.update(bytes([16 + i % 200 if n == 0 else 128]) * plane.buffer_size)
            frame.pts = i
            frame.time_base = Fraction(1, 15)
            for packet in stream.encode(frame):
                dst.mux(packet)
        for packet in stream.encode(None):
            dst.mux(packet)


def test_real_mp4_unchanged_until_verified_publish_and_fallbacks(tmp_path):
    av = pytest.importorskip("av")
    path = tmp_path / "recording.mp4"
    make_video(av, path)
    original = path.read_bytes()
    cap, owner, clock, current = new_capture()
    assert ring.stage_ring_audio(path, cap) == "no_rx"
    cap.frames = [(100.5 + .02 * i, bytes(320)) for i in range(50)]
    assert ring.stage_ring_audio(path, cap) == "no_video_anchor"
    segment = SimpleNamespace(complete=True, data_size_with_init=len(original), init=b"", get_data=lambda: original)
    cap.anchors[(1, 1)] = ring.VideoAnchor(segment, 100)
    cap.anchors[(1, 2)] = ring.VideoAnchor(segment, 101)
    assert ring.stage_ring_audio(path, cap) == "video_anchor_unverified"
    del cap.anchors[(1, 2)]
    result = ring.stage_ring_audio(path, cap)
    assert isinstance(result, ring.StagedRingAudio)
    assert path.read_bytes() == original
    assert result.path.is_file()
    with av.open(str(result.path)) as f:
        assert len(f.streams.video) == len(f.streams.audio) == 1
        assert f.streams.audio[0].codec_context.name == "aac"
        assert f.streams.audio[0].codec_context.sample_rate == 16000
    assert result.publish(path) == "aac_added"
    assert not result.path.exists()
    with av.open(str(path)) as f:
        assert f.streams.video[0].codec_context.name == "h264"
        assert len(f.streams.audio) == 1
    # Discard does not change the original. Recreate video-only test artifact.
    path.write_bytes(original)
    result = ring.stage_ring_audio(path, cap)
    assert isinstance(result, ring.StagedRingAudio)
    result.discard()
    assert path.read_bytes() == original and not result.path.exists()
    result = ring.stage_ring_audio(path, cap)
    assert isinstance(result, ring.StagedRingAudio)
    path.write_bytes(b"new generation")
    assert result.publish(path) == "video_changed"
    assert path.read_bytes() == b"new generation"


def test_fmp4_segment_fingerprint_survives_ha_style_remux(tmp_path):
    av = pytest.importorskip("av")
    source_path = tmp_path / "segment.mp4"
    make_video(av, source_path)
    fragment_path = tmp_path / "fragment.mp4"
    # HA writes fMP4 segments and remuxes them into one recording. The encoded
    # video packet bytes must still match, despite different MP4 boxes/PTS.
    with av.open(str(source_path)) as source, av.open(str(fragment_path), mode="w", format="mp4", options={"movflags": "frag_keyframe+empty_moov"}) as out:
        stream = out.add_stream_from_template(source.streams.video[0])
        for packet in source.demux(video=0):
            if packet.dts is not None:
                packet.stream = stream
                out.mux(packet)
    fragmented = fragment_path.read_bytes()
    cap, _, _, _ = new_capture()
    cap.frames = [(100.1 + .02 * i, bytes(320)) for i in range(75)]
    cap.anchors[(1, 1)] = ring.VideoAnchor(SimpleNamespace(complete=True, data_size_with_init=len(fragmented), init=b"", get_data=lambda: fragmented), 100.0)
    result = ring.stage_ring_audio(source_path, cap)
    assert isinstance(result, ring.StagedRingAudio)
    assert result.publish(source_path) == "aac_added"


def test_consent_revocation_latches_and_optional_anchor_error_is_safe():
    cap, owner, clock, current = new_capture()
    consent = [True]
    cap.consent = lambda: consent[0]
    assert cap.start()
    clock[0] = 100.02
    cap.receive(bytes(320))
    assert cap.frames
    def broken_outputs():
        raise OSError("diagnostic unavailable")
    cap.observe_segments(SimpleNamespace(outputs=broken_outputs), Path("recording.mp4"))
    consent[0] = False
    cap.receive(bytes(320))
    assert cap.revoked and not cap.frames
    consent[0] = True
    clock[0] = 100.04
    cap.receive(bytes(320))
    assert not cap.frames and not cap.permitted()
    cap.close()
    assert not owner.audio_listeners


def test_aac_decoded_audio_alignment_and_silence(tmp_path):
    import struct
    av = pytest.importorskip("av")
    path = tmp_path / "recording.mp4"
    make_video(av, path)
    original = path.read_bytes()
    cap, _, _, _ = new_capture()
    # Deterministic PCM sample fixture only; not played or exported. Two short
    # nonzero regions with a known gap and initial silence.
    raw_samples = struct.pack("<160h", *([4000] * 8 + [-4000] * 8) * 10)
    cap.frames = [(100.6 + i * .02, raw_samples) for i in range(20)]
    cap.frames += [(101.5 + i * .02, raw_samples) for i in range(20)]
    cap.anchors[(1, 1)] = ring.VideoAnchor(SimpleNamespace(complete=True, data_size_with_init=len(original), init=b"", get_data=lambda: original), 100.0)
    result = ring.stage_ring_audio(path, cap)
    assert isinstance(result, ring.StagedRingAudio)
    assert result.path.stat().st_mode & 0o777 == 0o600
    assert result.publish(path) == "aac_added"
    samples = []
    with av.open(str(path)) as f:
        for frame in f.decode(audio=0):
            assert frame.format.name == "fltp" and frame.sample_rate == 16000
            timestamps = float(frame.pts * frame.time_base)
            pcm = struct.unpack_from(f"<{frame.samples}f", bytes(frame.planes[0]))
            samples.extend((timestamps + i / frame.sample_rate, abs(value)) for i, value in enumerate(pcm))
    def peak(a, b):
        return max(v for t, v in samples if a <= t < b)
    # Avoid AAC priming/window edges; verify timing at sub-200 ms tolerance.
    assert peak(.1, .4) < .02
    assert peak(.70, .90) > .05
    assert peak(1.15, 1.35) < .02
    assert peak(1.60, 1.80) > .05
    assert peak(2.2, 2.8) < .02
    assert 2.9 <= samples[-1][0] <= 3.15


def test_full_clip_admission_covers_late_rx_and_keeps_hard_limit():
    owner = Owner()
    clock = [100.0]
    cap = ring.RingAudioCapture(owner, lambda: True, clock=lambda: clock[0], wall=lambda: 100.0, seconds=20, full_clip=True)
    assert cap.start() and cap.deadline == 130
    # The physical test began video 5.78 s after capture admission, and
    # received first RX at about 14.3 s. HA still recorded after 120.
    for i in range(600):
        clock[0] = 114.3 + i * .02
        cap.receive(bytes([1, 0]) * 160)
    assert len(cap.frames) == 600
    clock[0] = 130; cap.receive(bytes(320)); assert len(cap.frames) == 600
    cap.close()
    pcm, covered = cap.pcm_for_video(105.78, 24.40)
    assert len(pcm) == int(24.4 * 8000) * 2
    assert covered >= 590 * 160  # real RX retained even after previous 20 s cutoff
    assert pcm[:int(8.4 * 8000) * 2] == bytes(int(8.4 * 8000) * 2)
    assert any(pcm[int(15 * 8000) * 2:int(20 * 8000) * 2])
    assert pcm[-320:] == bytes(320)  # unmatched end is silence, not reconstructed
    assert len(cap.pcm_for_video(105.78, 40)[0]) == 30 * 8000 * 2
    assert not owner.audio_listeners


def test_all_video_packet_identity_and_timing_checked():
    from dataclasses import replace
    t = Fraction(1, 90000)
    identities = [ring.VideoPacketIdentity(bytes([i]), i * 3600 * t, i * 3600 * t, 3600 * t, t, i == 0) for i in range(10)]
    assert ring._video_packets_match(identities, identities)
    altered = list(identities); altered[7] = replace(altered[7], digest=b"changed")
    assert not ring._video_packets_match(identities, altered)
    altered = list(identities); altered[8] = replace(altered[8], pts=altered[8].pts+Fraction(1,10))
    assert not ring._video_packets_match(identities, altered)
    altered = list(identities); altered[8] = replace(altered[8], duration=Fraction(0))
    assert not ring._video_packets_match(identities, altered)
    # A global container timeline offset does not change media pacing.
    shifted = [replace(p, pts=p.pts+1, dts=p.dts+1) for p in identities]
    assert ring._video_packets_match(identities, shifted)


def test_actual_24_second_clip_mux_has_full_audio_timeline(tmp_path):
    av = pytest.importorskip("av")
    path = tmp_path / "recording.mp4"
    make_video(av, path, frames=366)
    original = path.read_bytes()
    owner = Owner(); clock = [100.]
    cap = ring.RingAudioCapture(owner, lambda: True, clock=lambda: clock[0], wall=lambda: 100., seconds=20, full_clip=True)
    cap.frames = [(114.3 + i * .02, bytes(320)) for i in range(600)]
    cap.anchors[(1, 1)] = ring.VideoAnchor(SimpleNamespace(complete=True, data_size_with_init=len(original), init=b"", get_data=lambda: original), 105.78)
    result = ring.stage_ring_audio(path, cap)
    assert isinstance(result, ring.StagedRingAudio)
    assert result.publish(path) == "aac_added"
    with av.open(str(path)) as f:
        v, a = f.streams.video[0], f.streams.audio[0]
        assert abs(float(v.duration * v.time_base)-24.4) < .1
        assert abs(float(a.duration * a.time_base)-24.4) < .1


def test_full_clip_anchor_cannot_place_video_after_recorder_finish():
    owner = Owner(); clock = [100.]
    cap = ring.RingAudioCapture(owner, lambda: True, clock=lambda: clock[0], wall=lambda: 100., seconds=20, full_clip=True)
    # Match the physical b17 proportions. HA's derived timestamp was late
    # relative to the 24.4-second file's actual successful completion.
    cap.video_finished_at = 125.85
    origin = cap.video_origin(105.78, 24.4)
    assert origin == pytest.approx(101.45)
    assert cap.video_origin(101.4, 24.4) == 101.4
    # Only use a plausible earlier bound; never extend capture after finish.
    assert cap.video_origin(105.78, 100.) == 105.78
    cap.frames = [(114.3 + i * .02, bytes([1, 0]) * 160) for i in range(575)]
    pcm, covered = cap.pcm_for_video(origin, 24.4)
    assert covered >= 570 * 160 and any(pcm[-1600:])


def test_nonempty_source_packet_without_timestamp_fails_closed(tmp_path, monkeypatch):
    av = pytest.importorskip("av")
    path = tmp_path / "recording.mp4"
    path.write_bytes(b"original retained")
    cap, _, _, _ = new_capture()
    cap.full_clip = True
    cap.frames = [(100, bytes(320))]
    cap.anchors[(1, 1)] = ring.VideoAnchor(object(), 100)
    video = SimpleNamespace(codec_context=SimpleNamespace(name="h264"), time_base=Fraction(1,90000))
    class Source:
        streams = SimpleNamespace(video=[video], audio=[])
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def demux(self, **kwargs):
            yield SimpleNamespace(size=0)
            yield SimpleNamespace(size=123, pts=None, dts=0, time_base=Fraction(1,90000))
    monkeypatch.setattr(av, "open", lambda *a, **k: Source())
    assert ring.stage_ring_audio(path, cap) == "video_invalid"
    assert path.read_bytes() == b"original retained"


def test_recording_timing_is_observational_and_scoped_by_answer_request(caplog):
    import logging
    cap, owner, clock, current = new_capture()
    assert cap.start()
    pcm = bytes(320)
    clock[0] = 100.02
    cap.receive(pcm)
    clock[0] = 100.06  # small missing-frame gap is still smoothed by legacy policy
    cap.receive(pcm)
    owner.answer_requested = True
    # Until CONNECT/BOUND, owner.call_phase can still be ringing.
    clock[0] = 100.08
    cap.receive(pcm)
    owner.call_phase = "in_call"
    clock[0] = 100.10
    cap.receive(pcm)
    clock[0] = 100.30
    cap.receive(pcm)
    current[0] = False
    clock[0] = 100.32
    cap.receive(pcm)
    current[0] = True
    cap.close()
    assert [round(t - 100, 2) for t, _ in cap.frames] == [0, .02, .04, .06, .28]
    # No new frames or raw samples in diagnostic output; one row per phase.
    with caplog.at_level(logging.INFO):
        cap.report_observability()
        cap.report_observability()
    rows = [r.message for r in caplog.records if "capture_timing" in r.message]
    assert len(rows) == 4
    assert "phase=pre_request frames=2 first_ms=20 last_ms=60 max_gap_ms=40 reanchors=0" in rows[0]
    assert "phase=pending frames=1 first_ms=80 last_ms=80 max_gap_ms=0 reanchors=0" in rows[1]
    assert "phase=bound frames=2 first_ms=100 last_ms=300 max_gap_ms=200 reanchors=1" in rows[2]
    assert "phase=unknown frames=0 first_ms=-1 last_ms=-1 max_gap_ms=0 reanchors=0" in rows[3]


def test_empty_rx_summary_and_consent_revocation(caplog):
    import logging
    cap, owner, clock, _ = new_capture()
    assert cap.start()
    cap.close()
    with caplog.at_level(logging.INFO):
        cap.report_observability()
    rows = [r.message for r in caplog.records if "capture_timing" in r.message]
    assert len(rows) == 4 and all("frames=0 first_ms=-1" in row for row in rows)
    caplog.clear()
    cap, owner, clock, _ = new_capture()
    assert cap.start()
    clock[0] = 100.02
    cap.receive(bytes(320))
    cap.consent = lambda: False
    cap.close()
    with caplog.at_level(logging.INFO):
        cap.report_observability()
    assert cap.revoked and not cap.frames and not cap._arrivals
    assert not any("capture_timing" in r.message for r in caplog.records)


def test_source_timing_observes_display_and_decode_order_without_raw_values(caplog):
    import logging
    timing = ring._SourceVideoTiming()
    tick = Fraction(1, 1000)
    # PTS reordered by decode order, duplicate, large display gap and missing values.
    for pts, dts, duration in [(0, 0, 40), (80, 40, 40), (40, 80, 40),
                               (80, 80, 0), (200, 200, 40), (None, None, None)]:
        timing.observe(SimpleNamespace(time_base=tick, pts=pts, dts=dts, duration=duration))
    with caplog.at_level(logging.INFO):
        timing.report("complete")
    row = next(r.message for r in caplog.records if "source_timing" in r.message)
    assert "packets=6 pts_missing=1 dts_missing=1 pts_duplicate=1 pts_backwards=1" in row
    assert "dts_nonincreasing=1 pts_max_gap_ms=120 dts_max_gap_ms=120" in row
    assert "duration_invalid=2 duration_max_ms=40" in row
    for _ in range(ring._MAX_VIDEO_AUDIT_PACKETS):
        timing.observe(SimpleNamespace(time_base=tick, pts=200, dts=200, duration=40))
    assert timing.packets == ring._MAX_VIDEO_AUDIT_PACKETS
    assert len(timing._pts) <= ring._MAX_VIDEO_AUDIT_PACKETS


def test_audit_completed_video_even_with_no_rx_preserves_original(tmp_path, caplog):
    import logging
    av = pytest.importorskip("av")
    path = tmp_path / "recording.mp4"
    make_video(av, path)
    original = path.read_bytes()
    cap, _, _, _ = new_capture()
    assert cap.start()
    cap.close()
    with caplog.at_level(logging.INFO):
        assert ring.stage_ring_audio(path, cap) == "no_rx"
    assert path.read_bytes() == original
    assert not list(tmp_path.glob(".ring-audio-*"))
    assert not any("source_audit=" in r.message for r in caplog.records)
    assert any("source_timing status=packet_only_complete packets=" in r.message for r in caplog.records)


def test_rtp_sample_clock_preserves_burst_gap_wrap_and_fallback():
    cap, owner, clock, current = new_capture()
    assert cap.start()
    pcm = bytes([1, 0]) * 160
    # Three valid frames, first pair arrives within 1 ms; a later packet
    # advances by two frames, leaving an actual 20 ms RTP hole.
    for now, timestamp in [(100.02, 0xFFFFFF60), (100.021, 0),
                           (100.06, 160), (100.10, 480)]:
        clock[0] = now
        owner.audio_frame_rtp_timestamp = timestamp
        cap.receive(pcm)
    assert [round(t - 100, 4) for t, _ in cap.frames] == [0, .02, .04, .08]
    data, covered = cap.pcm_for_video(100, .1)
    assert covered == 4 * 160
    assert data[960:1280] == bytes(320)
    # A bad/discontinuous sample clock must not move existing data or put
    # speech outside the capture deadline; use conservative arrival fallback.
    clock[0] = 100.12
    owner.audio_frame_rtp_timestamp = 0x80000000
    cap.receive(pcm)
    assert round(cap.frames[-1][0] - 100, 4) == .1
    clock[0] = 101.02
    owner.audio_frame_rtp_timestamp = None
    cap.receive(pcm)
    assert round(cap.frames[-1][0] - 100, 4) == 1
    before = len(cap.frames)
    current[0] = False
    clock[0] = 101.04
    owner.audio_frame_rtp_timestamp = 160
    cap.receive(pcm)
    assert len(cap.frames) == before
    cap.close()


def test_extended_clip_has_explicit_capture_cap_and_late_answer_coverage():
    owner = Owner()
    clock = [100.0]
    consent = [True]
    cap = ring.RingAudioCapture(owner, lambda: True, clock=lambda: clock[0],
        wall=lambda: 100., seconds=120, full_clip=True, extended_clip=True,
        consent=lambda: consent[0])
    assert cap.start() and cap.deadline == 220.
    pcm = bytes([1, 0]) * 160
    # Match the trial: no early media; first RX 23 s after Ring admission.
    for i in range(600):
        clock[0] = 123.02 + i * .02
        owner.audio_frame_rtp_timestamp = i * 160
        cap.receive(pcm)
    assert len(cap.frames) == 600
    data, covered = cap.pcm_for_video(100., 40.)
    assert covered == 600 * 160
    assert data[:23 * 8000 * 2] == bytes(23 * 8000 * 2)
    assert len(data) == 40 * 8000 * 2
    clock[0] = 219.98
    owner.audio_frame_rtp_timestamp = 9999 * 160
    cap.receive(pcm)
    assert len(cap.frames) == 601
    clock[0] = 220.
    cap.receive(pcm)
    assert len(cap.frames) == 601
    consent[0] = False
    assert not cap.permitted() and not cap.frames
    cap.close()
    # Selecting extended without explicit full-clip consent is insufficient.
    legacy = ring.RingAudioCapture(owner, lambda: True, clock=lambda: 100.,
        wall=lambda: 100., seconds=120, extended_clip=True)
    assert legacy.deadline == 120.


def test_extended_clip_real_mp4_retains_late_visitor_audio_and_video(tmp_path):
    import struct
    av = pytest.importorskip("av")
    path = tmp_path / "extended-recording.mp4"
    make_video(av, path, frames=1050)  # 70 s, real H.264 mux, beyond old 45 s cap
    original = path.read_bytes()
    owner = Owner()
    clock = [100.]
    cap = ring.RingAudioCapture(owner, lambda: True, clock=lambda: clock[0],
        wall=lambda: 100., seconds=120, full_clip=True, extended_clip=True)
    assert cap.start()
    pcm = struct.pack("<160h", *([4000] * 8 + [-4000] * 8) * 10)
    for i in range(1600):
        clock[0] = 131.02 + i * .02
        owner.audio_frame_rtp_timestamp = i * 160
        cap.receive(pcm)
    cap.anchors[(1, 1)] = ring.VideoAnchor(
        SimpleNamespace(complete=True, data_size_with_init=len(original),
                        init=b"", get_data=lambda: original), 100.)
    result = ring.stage_ring_audio(path, cap)
    assert isinstance(result, ring.StagedRingAudio)
    assert path.read_bytes() == original
    assert result.publish(path) == "aac_added"
    with av.open(str(path)) as f:
        assert len(f.streams.video) == len(f.streams.audio) == 1
        assert abs(float(f.streams.video[0].duration * f.streams.video[0].time_base) - 70.) < .1
        levels = []
        last = 0.
        for frame in f.decode(audio=0):
            timestamp = float(frame.pts * frame.time_base)
            last = timestamp + frame.samples / frame.sample_rate
            amplitudes = struct.unpack_from(f"<{frame.samples}f", bytes(frame.planes[0]))
            levels.append((timestamp, max(map(abs, amplitudes))))
        assert 69.9 <= last <= 70.1
    def peak(a, b):
        return max(v for t, v in levels if a <= t < b)
    assert peak(29, 30) < .02
    assert peak(32, 33) > .05
    assert peak(55, 56) > .05  # previously discarded beyond 45 seconds
    assert peak(64, 69) < .02

def test_extended_video_publication_bound_is_actual_packet_span(tmp_path):
    av = pytest.importorskip("av")
    path = tmp_path / "bound.mp4"
    make_video(av, path, frames=30)  # two seconds, 15 fps
    assert ring.validate_extended_video_bound(path, 2)
    assert not ring.validate_extended_video_bound(path, 1)
    invalid = tmp_path / "incomplete.mp4"
    invalid.write_bytes(b"not media")
    assert not ring.validate_extended_video_bound(invalid, 130)


def test_exact_final_recorder_anchor_cannot_admit_post_end_audio():
    owner = Owner()
    clock = [100.]
    current = [True]
    cap = ring.RingAudioCapture(owner, lambda: current[0], clock=lambda: clock[0],
        wall=lambda: 100., seconds=120, full_clip=True, extended_clip=True)
    assert cap.start()
    current[0] = False
    anchor = SimpleNamespace(start_time=datetime.fromtimestamp(100, timezone.utc),
                             stream_id=2, sequence=3)
    recorder = SimpleNamespace(video_path="private.mp4", get_segments=lambda: [anchor])
    other = SimpleNamespace(video_path="private.mp4", get_segments=lambda: [
        SimpleNamespace(start_time=datetime.fromtimestamp(102, timezone.utc), stream_id=9, sequence=9)])
    stream = SimpleNamespace(outputs=lambda: {"recorder": recorder, "hls": other})
    cap.observe_segments(stream, Path("private.mp4"), final_recorder=other)
    assert not cap.anchors
    cap.observe_segments(stream, Path("private.mp4"), final_recorder=recorder)
    assert list(cap.anchors) == [(2, 3)]
    cap.receive(bytes(320))
    assert not cap.frames
    cap.close()

def test_exact_130_second_boundary_rejects_aac_overhang(tmp_path):
    av = pytest.importorskip("av")
    raw = tmp_path / "exact-130.mp4"
    mux = tmp_path / "audio-overhang.mp4"
    # 130 one-second video frames make the bound exact at the packet level.
    with av.open(str(raw), mode="w", format="mp4") as output:
        video = output.add_stream("libx264", rate=1)
        video.width, video.height, video.pix_fmt = 160, 120, "yuv420p"
        video.options = {"preset": "ultrafast", "tune": "zerolatency", "g": "1", "bf": "0"}
        for n in range(130):
            frame = av.VideoFrame(160, 120, "yuv420p")
            for i, plane in enumerate(frame.planes):
                plane.update(bytes([16 + n if i == 0 else 128]) * plane.buffer_size)
            frame.pts = n
            frame.time_base = Fraction(1, 1)
            for packet in video.encode(frame):
                output.mux(packet)
        for packet in video.encode(None):
            output.mux(packet)
    assert ring.validate_extended_video_bound(raw, 130)
    with av.open(str(raw)) as source, av.open(str(mux), mode="w", format="mp4") as output:
        video = output.add_stream_from_template(source.streams.video[0])
        audio = output.add_stream("aac", rate=16000)
        audio.layout = "mono"
        audio.bit_rate = 32000
        # A single AAC frame of overhang beyond the exact video bound.
        encoded = []
        total = 130 * 16000 + 1024
        for offset in range(0, total, 1024):
            samples = min(1024, total - offset)
            frame = av.AudioFrame(format="s16", layout="mono", samples=samples)
            frame.sample_rate = 16000
            frame.time_base = Fraction(1, 16000)
            frame.pts = offset
            frame.planes[0].update(bytes(samples * 2))
            encoded.extend(audio.encode(frame))
        encoded.extend(audio.encode(None))
        pos = 0
        for packet in source.demux(video=0):
            if not packet.size:
                continue
            while pos < len(encoded) and encoded[pos].dts * encoded[pos].time_base <= packet.dts * packet.time_base:
                output.mux(encoded[pos])
                pos += 1
            packet.stream = video
            output.mux(packet)
        for packet in encoded[pos:]:
            output.mux(packet)
    with av.open(str(mux)) as result:
        assert float(result.streams.audio[0].duration * result.streams.audio[0].time_base) > 130
    assert not ring.validate_extended_video_bound(mux, 130)
