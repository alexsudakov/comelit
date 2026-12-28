"""Post-install Home Assistant event-loop and Python 3.14 regressions.

No live Comelit connection, protocol writes, or Home Assistant restart.
"""
from __future__ import annotations

import ast
import asyncio
from pathlib import Path
import sys
import threading
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests" / "miniapp" / "tools"))
from optionf_pr1a_replay import _load_component_module






def test_identity_prewarmed_before_first_camera_state():
    source = (ROOT / "custom_components/comelit/__init__.py").read_text()
    assert source.index(
        "await media_transport.async_prepare_native_identity_diagnostics()"
    ) < source.index("await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)")


def test_hls_probe_has_no_control_flow_return_in_finally():
    source = (ROOT / "custom_components/comelit/camera.py").read_text()
    tree = ast.parse(source)
    probe = next(
        node for node in ast.walk(tree)
        if isinstance(node, ast.AsyncFunctionDef)
        and node.name == "_async_probe_hls_http_boundary"
    )
    for node in ast.walk(probe):
        if isinstance(node, (ast.Try, ast.TryStar)):
            for final_stmt in node.finalbody:
                assert not any(
                    isinstance(child, (ast.Return, ast.Break, ast.Continue))
                    for child in ast.walk(final_stmt)
                ), "Python 3.14 warns and return-in-finally discards exceptions"


def test_remote_sdp_missing_reconnect_reason_is_not_unknown():
    source = (ROOT / "custom_components/comelit/supervisor.py").read_text()
    assert 'last_error == "remote_sdp_missing"' in source
    assert 'reconnect_reason = "REMOTE_SDP_MISSING"' in source


def test_unified_native_identity_is_static_and_does_not_schedule_elf_reads():
    module = _load_component_module(str(ROOT), "media_transport")
    transport = object.__new__(module.ComelitEntranceMediaTransport)
    class Hass:
        def async_add_executor_job(self, *args):
            raise AssertionError("unified preview must not read the standalone ELF")
    transport._hass = Hass()
    asyncio.run(transport.async_prepare_native_identity_diagnostics())
    identity = transport.native_runtime_identity_diagnostics()
    assert identity == {"native_transport": "comelit-v4"}
    identity["native_transport"] = "tampered"
    assert transport.native_runtime_identity_diagnostics() == {"native_transport": "comelit-v4"}
