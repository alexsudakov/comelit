"""Contract replay of exact HA 2026.12.3 RecorderOutput/core/Stream methods.

Standalone CI tool. Downloaded files are Git-blob verified, and executed
unmodified; only HA services unrelated to recorder/segment cleanup are stubbed.
No Home Assistant instance, native device, network media or credentials.
"""
from __future__ import annotations

import ast
import asyncio
from collections import defaultdict
from datetime import datetime, timezone
from fractions import Fraction
from hashlib import sha1
from io import BytesIO
import importlib.util
from pathlib import Path
import struct
import sys
import tempfile
import types
from typing import Callable
from urllib.request import urlopen

import av

ROOT = Path(__file__).resolve().parents[3]
PIN = "2026.12.3"
BLOBS = {
    "__init__.py": "b7526ebaf0824a4490ee75beccbcc7992ee91604",
    "const.py": "caba25a4da0fb97c3966c3039f425456ecc55639",
    "core.py": "ad3f66c2dc50ad5d3fadf6aa0b9e85bda693c563",
    "fmp4utils.py": "7d8f431d9056abbd101b22599e4c9ca18da43d31",
    "recorder.py": "7effd4a214a7866f6452373726ac71246d0642cb",
}


def fetch_exact(directory: Path) -> None:
    for name, expected in BLOBS.items():
        url = f"https://raw.githubusercontent.com/home-assistant/core/{PIN}/homeassistant/components/stream/{name}"
        with urlopen(url, timeout=30) as response:
            data = response.read(500_001)
        assert len(data) < 500_001
        actual = sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
        assert actual == expected, (name, actual)
        (directory / name).write_bytes(data)
        print(f"HA_PINNED_BLOB={name}:{actual}")


def module(name, **fields):
    result = types.ModuleType(name)
    result.__dict__.update(fields)
    sys.modules[name] = result
    return result


def load(name, file):
    spec = importlib.util.spec_from_file_location(name, file)
    result = importlib.util.module_from_spec(spec)
    sys.modules[name] = result
    spec.loader.exec_module(result)
    return result


class Registry(dict):
    def register(self, key):
        def decorator(cls):
            self[key] = cls
            return cls
        return decorator


def async_call_later(hass, delay, callback):
    handle = hass.loop.call_later(delay, callback, datetime.now(timezone.utc))
    return handle.cancel


class FakeHass:
    def __init__(self):
        self.loop = asyncio.get_running_loop()
        self.config = types.SimpleNamespace(is_allowed_path=lambda _: True)

    def async_create_task(self, coro):
        return asyncio.create_task(coro)

    def async_add_executor_job(self, fn, *args):
        return self.loop.run_in_executor(None, fn, *args)


def load_ha(directory):
    module("homeassistant", __path__=[])
    module("homeassistant.core", HomeAssistant=FakeHass, callback=lambda fn: fn,
           CALLBACK_TYPE=Callable)
    module("homeassistant.components", __path__=[])
    module("homeassistant.components.http", KEY_HASS="hass", HomeAssistantView=object)
    module("homeassistant.components.camera", get_dynamic_camera_stream_settings=lambda *_: None)
    module("homeassistant.helpers", __path__=[])
    module("homeassistant.helpers.event", async_call_later=async_call_later)
    module("homeassistant.util", __path__=[])
    module("homeassistant.util.decorator", Registry=Registry)
    module("homeassistant.exceptions", HomeAssistantError=RuntimeError)
    package = module("homeassistant.components.stream", __path__=[str(directory)])
    const = load(package.__name__ + ".const", directory / "const.py")
    core = load(package.__name__ + ".core", directory / "core.py")
    fmp4 = load(package.__name__ + ".fmp4utils", directory / "fmp4utils.py")
    record = load(package.__name__ + ".recorder", directory / "recorder.py")
    # Use exact upstream methods for provider registration/removal. We don't
    # run HA's unrelated stream worker or open any network stream.
    upstream = ast.parse((directory / "__init__.py").read_text())
    stream_class = next(node for node in upstream.body
                        if isinstance(node, ast.ClassDef) and node.name == "Stream")
    methods = [node for node in stream_class.body
               if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
               and node.name in ("outputs", "add_provider", "remove_provider")]
    assert len(methods) == 3
    ns = dict(vars(const), **{"PROVIDERS": core.PROVIDERS,
                             "IdleTimer": core.IdleTimer,
                             "StreamOutput": core.StreamOutput,
                             "MappingProxyType": types.MappingProxyType})
    exec(compile(ast.Module(body=methods, type_ignores=[]),
                 str(directory / "__init__.py"), "exec"), ns)
    return package, const, core, fmp4, record, ns


def fragmented_segment_data(fmp4):
    buffer = BytesIO()
    with av.open(buffer, mode="w", format="mp4",
                 options={"movflags": "frag_keyframe+empty_moov"}) as output:
        stream = output.add_stream("libx264", rate=15)
        stream.width, stream.height, stream.pix_fmt = 160, 120, "yuv420p"
        stream.options = {"preset": "ultrafast", "tune": "zerolatency", "g": "15", "bf": "0"}
        for n in range(30):
            frame = av.VideoFrame(160, 120, "yuv420p")
            for i, plane in enumerate(frame.planes):
                plane.update(bytes([16 + n if i == 0 else 128]) * plane.buffer_size)
            frame.pts = n
            frame.time_base = Fraction(1, 15)
            for packet in stream.encode(frame):
                output.mux(packet)
        for packet in stream.encode(None):
            output.mux(packet)
    buffer.seek(0)
    init = fmp4.read_init(buffer)
    return init, buffer.read()


async def run(directory: Path, work: Path) -> None:
    package, const, core, fmp4, record, ns = load_ha(directory)
    init, data = fragmented_segment_data(fmp4)

    class StreamFixture:
        outputs = ns["outputs"]
        add_provider = ns["add_provider"]
        _ha_remove_provider = ns["remove_provider"]

        def __init__(self, *, late=False, with_hls=True):
            self.hass = FakeHass()
            self.hls = types.SimpleNamespace(get_segments=lambda: [])
            self._outputs = {"hls": self.hls} if with_hls else {}
            self.with_hls = with_hls
            self.stop_count = 0
            self.dynamic_stream_settings = types.SimpleNamespace(
                preload_stream=False, orientation=core.Orientation.NO_TRANSFORM)
            self._stream_settings = core.STREAM_SETTINGS_NON_LL_HLS
            self.started = asyncio.Event()
            self.late = late
            self.late_rearmed = False

        def check_idle(self):
            pass

        async def stop(self):
            assert not self.with_hls, "existing HLS output was stopped"
            self.stop_count += 1

        async def start(self):
            self.started.set()

        async def async_record(self, *_args, **_kwargs):
            raise AssertionError("extended path must not enter HA HLS wait")

        def segment(self, recorder, sequence, *, put):
            seg = core.Segment(sequence=sequence, init=init, stream_id=sequence,
                start_time=datetime.now(timezone.utc), _stream_outputs=[recorder] if put else [])
            seg.async_add_part(core.Part(duration=2., has_keyframe=True, data=data), 2.)
            return seg

        async def remove_provider(self, recorder):
            await self._ha_remove_provider(recorder)
            if self.late:
                # Model the worker having scheduled a stale callback when
                # its Segment captured the old StreamOutput list before
                # cleanup. Actual StreamOutput._async_put rearms the timer.
                self.late = False
                late_segment = self.segment(recorder, 2, put=False)
                def stale_put():
                    recorder._async_put(late_segment)
                    self.late_rearmed = not recorder.idle
                self.hass.loop.call_soon(stale_put)

    package.ATTR_SETTINGS = const.ATTR_SETTINGS
    package.ATTR_STREAMS = const.ATTR_STREAMS
    package.DOMAIN = const.DOMAIN
    package.Stream = StreamFixture

    # Load actual Comelit provider without HA config entry setup.
    source = ROOT / "custom_components/comelit"
    module("custom_components", __path__=[str(source.parent)])
    module("custom_components.comelit", __path__=[str(source)])
    module("custom_components.comelit.media_session", ComelitMediaSessionError=RuntimeError)
    load("custom_components.comelit.const", source / "const.py")
    load("custom_components.comelit.ring_audio", source / "ring_audio.py")
    comelit = load("custom_components.comelit.ring_media", source / "ring_media.py")

    async def one(name, *, with_segment, late=False, with_hls=True, visitor_rx=False, inactive_first=None):
        stream = StreamFixture(late=late, with_hls=with_hls)
        owner = types.SimpleNamespace(ready=visitor_rx, stopping=False, inactive=asyncio.Event(),
            call_ended=asyncio.Event(), audio_listeners=set(), audio_listen=lambda: True,
            call_phase="in_call" if visitor_rx else "ringing")
        provider = comelit.HAStreamMediaProvider(
            stream.hass, types.SimpleNamespace(owner=owner), object(),
            record_visitor_audio=lambda: True, record_visitor_audio_full_clip=lambda: True,
            record_visitor_audio_extended_clip=lambda: True,
            record_visitor_audio_revision=lambda: 1)
        provider._stream = stream
        path = work / name / "recording.mp4"
        pending = asyncio.create_task(provider.async_record_mp4(
            path, target_seconds=120, stop_event=asyncio.Event(), owner=owner))
        await asyncio.wait_for(stream.started.wait(), 2.)
        recorder = stream.outputs()["recorder"]
        assert isinstance(recorder, record.RecorderOutput)
        # Allow actual recorder.async_record to reach its first recv.
        await asyncio.sleep(.02)
        if with_segment:
            stream.segment(recorder, 1, put=True)
            await asyncio.sleep(.02)
        if visitor_rx:
            listener, = owner.audio_listeners
            capture = listener.__self__
            pcm = struct.pack("<160h", *([4000] * 8 + [-4000] * 8) * 10)
            for index in range(10):
                await asyncio.sleep(.02)
                owner.audio_frame_rtp_timestamp = index * 160
                listener(pcm)
            assert len(capture.frames) == 10
        release_task = None
        if inactive_first is None:
            owner.call_ended.set()
        else:
            owner.inactive.set()
            if inactive_first >= 0:
                async def release():
                    await asyncio.sleep(inactive_first)
                    owner.call_ended.set()
                release_task = asyncio.create_task(release())
        if visitor_rx:
            # Immediate post-release RX is not admitted even before local
            # recorder cleanup is scheduled.
            listener(pcm)
            assert len(capture.frames) == 10
        result = await asyncio.wait_for(pending, 5.)
        assert stream.outputs() == ({"hls": stream.hls} if with_hls else {})
        assert stream.stop_count == int(not with_hls)
        assert owner.inactive.is_set() == (inactive_first is not None)
        assert not provider._extended_finalizers
        if with_segment:
            assert result == "completed"
            assert provider.last_recording_ended_normally == (
                inactive_first is None or inactive_first >= 0)
            with av.open(path) as output:
                assert bool(output.streams.audio) == visitor_rx
                frames = list(output.decode(video=0))
            assert len(frames) >= 30
            if visitor_rx:
                with av.open(path) as output:
                    audio = list(output.decode(audio=0))
                assert audio and any(abs(frame.to_ndarray()).max() > 0.0001 for frame in audio)
                assert not owner.audio_listeners
            if late:
                assert stream.late_rearmed and recorder.idle
            print(f"HA_RECORDER_CONTRACT={name}:PASS:frames={len(frames)}")
        else:
            assert result == "failed" and not path.exists()
            print(f"HA_RECORDER_CONTRACT={name}:PASS:no_video")
        assert not list(path.parent.glob(".ring-video-*"))
        if release_task is not None:
            await release_task

    await one("short_release", with_segment=True)
    await one("queued_old_callback", with_segment=True, late=True)
    await one("before_first_segment", with_segment=False)
    await one("last_output_only", with_segment=True, with_hls=False)
    await one("short_release_visitor_rx", with_segment=True, visitor_rx=True)
    for delay_ms in (5, 89, 150):
        await one(f"inactive_first_{delay_ms}ms", with_segment=True, visitor_rx=True,
                  inactive_first=delay_ms/1000)
    await one("inactive_without_release", with_segment=True, visitor_rx=True, inactive_first=-1)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        source = root / "pinned_ha"
        source.mkdir()
        fetch_exact(source)
        asyncio.run(run(source, root))
