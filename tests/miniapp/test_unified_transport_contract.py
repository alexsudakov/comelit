"""Behavioural baseline for the production preview route (no network/native spawn).

The legacy transport has its own historical proof obligations. These tests
exercise the runtime-bound transport using in-memory reservation and I/O fakes.
"""
from __future__ import annotations

import asyncio
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "miniapp" / "tools"))
from optionf_pr1a_replay import _load_component_module


def _fixture():
    media = _load_component_module(str(ROOT), "media_transport")
    process = SimpleNamespace(returncode=None)
    calls = []
    runtime = SimpleNamespace(preview_media_owner=None, call_recovery_required=False)
    owner = SimpleNamespace(process=process, ready=True, released=False,
                            opened=asyncio.Event(), inactive=asyncio.Event(),
                            terminal_cause=None)
    owner.opened.set()

    def admission():
        calls.append("admit")
        return process

    def request(callback, *, expected_process):
        assert expected_process is process
        assert callable(callback)
        calls.append("preview")
        runtime.preview_media_owner = owner
        return owner

    async def stop(which):
        assert which is owner
        calls.append("stop")
        owner.ready, owner.released = False, True
        return True

    runtime.require_preview_admission = admission
    runtime.request_preview = request
    runtime.async_stop_preview = stop

    def executor(fn, *args):
        # Deliberately never execute filesystem or device operations.
        assert fn in (media._write_preview_sdp, media._remove_local_sdp)
        calls.append("sdp-write" if fn is media._write_preview_sdp else "sdp-remove")
        done = asyncio.get_running_loop().create_future()
        done.set_result(None)
        return done

    transport = media.ComelitEntranceMediaTransport(
        SimpleNamespace(async_add_executor_job=executor), None,
        entry=None, device_uuid="", vip_token="", oauth=None, runtime=runtime,
    )

    async def shim_start():
        calls.append("shim-start")

    async def shim_stop():
        calls.append("shim-stop")

    transport._async_start_video_recovery_shim = shim_start
    transport._async_stop_video_recovery_shim = shim_stop
    return media, transport, runtime, owner, calls


async def _forbid(*args, **kwargs):
    raise AssertionError("unified preview must not negotiate or spawn another native process")


def test_unified_preview_reuses_runtime_reservation_without_another_process():
    async def scenario():
        media, transport, runtime, owner, calls = _fixture()
        with patch.object(asyncio, "create_subprocess_exec", _forbid):
            await transport.async_start("entrance")
            await transport.async_start("entrance")
            assert transport.preview_owner is owner and transport.active
            assert calls == ["admit", "shim-start", "sdp-write", "preview"]
            await transport.async_stop()
            assert transport.preview_teardown_confirmed
            assert calls == ["admit", "shim-start", "sdp-write", "preview",
                             "stop", "shim-stop", "sdp-remove"]
    asyncio.run(scenario())


def test_unified_preview_dispatch_failure_has_no_legacy_fallback():
    async def scenario():
        media, transport, runtime, owner, calls = _fixture()
        def failed_request(callback, *, expected_process):
            assert expected_process is owner.process
            calls.append("preview")
            # A write can have an ambiguous outcome after reserving a channel.
            runtime.preview_media_owner = owner
            raise OSError("synthetic transport write failure")

        runtime.request_preview = failed_request
        with patch.object(asyncio, "create_subprocess_exec", _forbid):
            try:
                await transport.async_start("entrance")
            except OSError:
                pass
            else:
                raise AssertionError("exception must propagate, not fall back")
            assert transport.preview_owner is owner
            assert not transport.preview_teardown_confirmed
            assert calls == ["admit", "shim-start", "sdp-write", "preview"]
            await transport.async_stop()
            assert transport.preview_teardown_confirmed
    asyncio.run(scenario())


def test_rejected_unified_admission_does_not_start_media():
    async def scenario():
        media, transport, runtime, owner, calls = _fixture()
        def rejected():
            calls.append("reject")
            raise RuntimeError("synthetic admission failure")

        runtime.require_preview_admission = rejected
        with patch.object(asyncio, "create_subprocess_exec", _forbid):
            try:
                await transport.async_start("entrance")
            except RuntimeError as err:
                assert str(err) == "synthetic admission failure"
            else:
                raise AssertionError("admission failure must propagate")
            assert calls == ["reject"]
            assert runtime.preview_media_owner is None
            assert not transport.active
    asyncio.run(scenario())
