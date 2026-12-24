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


def make_video(av, path):
    with av.open(str(path), mode="w", format="mp4") as dst:
        stream = dst.add_stream("libx264", rate=15)
        stream.width, stream.height, stream.pix_fmt = 160, 120, "yuv420p"
        stream.options = {"preset": "ultrafast", "tune": "zerolatency", "g": "15", "bf": "0"}
        for i in range(45):
            frame = av.VideoFrame(160, 120, "yuv420p")
            for n, plane in enumerate(frame.planes):
                plane.update(bytes([16 + i if n == 0 else 128]) * plane.buffer_size)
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
