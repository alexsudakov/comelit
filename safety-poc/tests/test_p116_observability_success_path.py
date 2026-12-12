#!/usr/bin/env python3
from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[2]
COMPONENT = ROOT / "custom_components" / "comelit"
TRANSPORT = COMPONENT / "media_transport.py"
DIAGNOSTICS = COMPONENT / "media_diagnostics.py"


def _install_stub_modules() -> None:
    custom_components = types.ModuleType("custom_components")
    custom_components.__path__ = [str(ROOT / "custom_components")]
    comelit = types.ModuleType("custom_components.comelit")
    comelit.__path__ = [str(COMPONENT)]
    sys.modules.setdefault("custom_components", custom_components)
    sys.modules.setdefault("custom_components.comelit", comelit)

    aiohttp = types.ModuleType("aiohttp")
    aiohttp.ClientSession = object
    sys.modules.setdefault("aiohttp", aiohttp)

    homeassistant = types.ModuleType("homeassistant")
    config_entries = types.ModuleType("homeassistant.config_entries")
    config_entries.ConfigEntry = object
    core = types.ModuleType("homeassistant.core")
    core.HomeAssistant = object
    sys.modules.setdefault("homeassistant", homeassistant)
    sys.modules.setdefault("homeassistant.config_entries", config_entries)
    sys.modules.setdefault("homeassistant.core", core)

    cloud = types.ModuleType("custom_components.comelit.cloud")
    cloud.ComelitCloudError = RuntimeError

    async def async_negotiate_p2p(*args: object, **kwargs: object) -> str:
        return ""

    cloud.async_negotiate_p2p = async_negotiate_p2p
    oauth = types.ModuleType("custom_components.comelit.oauth")
    oauth.ComelitOAuthError = RuntimeError
    oauth.ComelitOAuthManager = object
    sdp = types.ModuleType("custom_components.comelit.sdp")
    sdp.ComelitSdpError = RuntimeError
    sdp.transform_offer = lambda raw: raw
    sys.modules.setdefault("custom_components.comelit.cloud", cloud)
    sys.modules.setdefault("custom_components.comelit.oauth", oauth)
    sys.modules.setdefault("custom_components.comelit.sdp", sdp)


def _load_transport_module():
    _install_stub_modules()
    diag_spec = importlib.util.spec_from_file_location(
        "custom_components.comelit.media_diagnostics",
        DIAGNOSTICS,
    )
    assert diag_spec is not None and diag_spec.loader is not None
    diagnostics = importlib.util.module_from_spec(diag_spec)
    sys.modules[diag_spec.name] = diagnostics
    diag_spec.loader.exec_module(diagnostics)

    transport_spec = importlib.util.spec_from_file_location(
        "custom_components.comelit.media_transport",
        TRANSPORT,
    )
    assert transport_spec is not None and transport_spec.loader is not None
    transport = importlib.util.module_from_spec(transport_spec)
    sys.modules[transport_spec.name] = transport
    transport_spec.loader.exec_module(transport)
    return transport


media_transport = _load_transport_module()


class P116ObservabilitySuccessPathTests(unittest.TestCase):
    def setUp(self) -> None:
        settings = MagicMock()
        settings.enable_live_media = False
        settings.enable_door = False
        settings.enable_gate = False
        self.transport = media_transport.ComelitEntranceMediaTransport(
            MagicMock(),
            MagicMock(),
            entry=MagicMock(),
            device_uuid="device",
            vip_token="0123456789abcdef0123456789abcdef",
            oauth=MagicMock(),
        )

    def tearDown(self) -> None:
        media_transport._NATIVE_BINARY_IDENTITY_CACHE = None
        media_transport._NATIVE_BINARY_IDENTITY_LOGGED = False

    def test_success_summary_emits_one_bounded_ha_log_after_sanitized_tail(self) -> None:
        protocol_markers = (
            "V4_CTPP_OPEN_SENT=PASS",
            "P78_RTPC_OPEN_1_SENT=PASS",
            "P78_RTPC_OPEN_2_SENT=PASS",
            "ICE_GATHER=PASS",
            "ICE_CONNECTED=PASS",
            "ICE_READY=PASS",
            "ICE_CONNECTED_FINAL=true",
            "ICE_READY_FINAL=true",
            "P80_PREACTIVE_MEDIA_PROFILE_ACCEPT=PASS",
            "P80_MEDIA_ACTIVE=true",
            "PSEUDOTCP_STATE=READY",
            "CONVERSATION_STATE=OPEN",
            "REMOTE_SDP_BYTES=1234",
        )
        for marker in protocol_markers:
            self.transport._remember_native_marker(marker)
        for index in range(45):
            self.transport._remember_native_marker(f"P116_VIDEO_COUNT={index}")
        self.transport._remember_native_marker("P116_VIDEO_PT_SET=8,99")
        self.transport._remember_native_marker("P116_UNKNOWN=token secret")

        self.assertLessEqual(
            len(self.transport._native_marker_tail),
            media_transport._MEDIA_NATIVE_MARKER_TAIL_LIMIT,
        )
        self.assertIn("P116_UNKNOWN=<redacted>", self.transport._native_marker_tail)

        with self.assertLogs(
            "custom_components.comelit.media_transport",
            level="INFO",
        ) as captured:
            self.transport._emit_native_success_summary()

        self.assertEqual(len(captured.records), 1)
        message = captured.records[0].getMessage()
        self.assertIn("protocol_native_markers=", message)
        self.assertIn("p116_native_markers=", message)
        for marker in protocol_markers:
            self.assertIn(marker, message)
        self.assertIn("P116_VIDEO_PT_SET=8,99", message)
        self.assertIn("P116_UNKNOWN=<redacted>", message)
        self.assertNotIn("token secret", message)

    def test_refresh_aggregates_survive_tail_eviction_and_summary(self) -> None:
        refresh_markers = {
            "REFRESH_SENT_COUNT=3",
            "REFRESH_INDEX=2",
            "REFRESH_CADENCE_SECONDS=15",
            "REFRESH_MONOTONIC_MS=123456",
            "REFRESH_OVERLAP=false",
            "REFRESH_RETRY=true",
            "REFRESH_FAIL_CLOSED=false",
        }
        for marker in refresh_markers:
            self.transport._remember_native_marker(marker)
        for index in range(media_transport._MEDIA_NATIVE_MARKER_TAIL_LIMIT + 10):
            self.transport._remember_native_marker(f"P116_VIDEO_COUNT={index}")

        self.assertTrue(
            refresh_markers.isdisjoint(set(self.transport._native_marker_tail))
        )
        self.assertEqual(
            self.transport.native_refresh_diagnostics(),
            {
                "refresh_sent_count": 3,
                "refresh_last_index": 2,
                "refresh_cadence_seconds": 15,
                "refresh_last_monotonic_ms": 123456,
                "refresh_overlap": False,
                "refresh_retry": True,
                "refresh_fail_closed": False,
            },
        )

        with self.assertLogs(
            "custom_components.comelit.media_transport",
            level="INFO",
        ) as captured:
            self.transport._emit_native_success_summary()

        message = captured.records[0].getMessage()
        self.assertIn("refresh_diagnostics=", message)
        for key in (
            "refresh_sent_count",
            "refresh_last_index",
            "refresh_cadence_seconds",
            "refresh_last_monotonic_ms",
            "refresh_overlap",
            "refresh_retry",
            "refresh_fail_closed",
        ):
            self.assertIn(key, message)

    def test_refresh_aggregates_are_scalars_and_reset_per_generation(self) -> None:
        self.transport._remember_native_marker("REFRESH_SENT_COUNT=1")
        self.transport._remember_native_marker("REFRESH_SENT_COUNT=2")
        self.transport._remember_native_marker("REFRESH_OVERLAP=true")
        diagnostics = self.transport.native_marker_diagnostics()

        self.assertEqual(diagnostics["refresh_sent_count"], 2)
        self.assertIs(diagnostics["refresh_overlap"], True)
        self.assertTrue(
            all(not isinstance(value, list) for value in diagnostics.values())
        )

        self.transport._native_refresh_diagnostics.clear()
        self.assertIsNone(
            self.transport.native_marker_diagnostics()["refresh_sent_count"]
        )

    def test_existing_ack_completion_scalars_are_optional_bounded_values(self) -> None:
        self.transport._remember_native_marker("P80_DEVICE_ACK_000A_OBSERVED=PASS")
        self.transport._remember_native_marker("P80_DEVICE_ACK_001A_OBSERVED=PASS")

        self.assertEqual(
            {
                "p80_device_ack_000a_observed": True,
                "p80_device_ack_001a_observed": True,
            },
            self.transport._native_ack_diagnostics,
        )
        self.assertTrue(
            all(
                not isinstance(value, list)
                for value in self.transport.native_marker_diagnostics().values()
            )
        )

    def test_protocol_markers_survive_later_p116_progress_flood(self) -> None:
        self.transport._remember_native_marker("V4_CTPP_OPEN_SENT=PASS")
        self.transport._remember_native_marker("P78_RTPC_OPEN_1_SENT=PASS")
        self.transport._remember_native_marker("ICE_READY_FINAL=true")
        self.transport._remember_native_marker("REMOTE_SDP_BYTES=1234")
        for index in range(media_transport._MEDIA_NATIVE_MARKER_TAIL_LIMIT + 25):
            self.transport._remember_native_marker(f"P116_VIDEO_COUNT={index}")

        self.assertNotIn(
            "V4_CTPP_OPEN_SENT=PASS",
            self.transport._native_marker_tail,
        )
        self.assertLessEqual(
            len(self.transport._native_protocol_markers),
            media_transport._MEDIA_NATIVE_PROTOCOL_MARKER_LIMIT,
        )

        with self.assertLogs(
            "custom_components.comelit.media_transport",
            level="INFO",
        ) as captured:
            self.transport._emit_native_success_summary()

        message = captured.records[0].getMessage()
        self.assertIn("V4_CTPP_OPEN_SENT=PASS", message)
        self.assertIn("P78_RTPC_OPEN_1_SENT=PASS", message)
        self.assertIn("ICE_READY_FINAL=true", message)
        self.assertIn("REMOTE_SDP_BYTES=1234", message)

    def test_protocol_summary_storage_and_line_are_bounded(self) -> None:
        limit = media_transport._MEDIA_NATIVE_PROTOCOL_MARKER_LIMIT
        for index in range(limit + 20):
            self.transport._remember_native_marker(f"REMOTE_SDP_BYTES={index}")

        self.assertEqual(len(self.transport._native_protocol_markers), limit)
        with self.assertLogs(
            "custom_components.comelit.media_transport",
            level="INFO",
        ) as captured:
            self.transport._emit_native_success_summary()

        self.assertEqual(len(captured.records), 1)
        self.assertLess(len(captured.records[0].getMessage()), 4096)

    def test_native_markers_do_not_emit_per_packet_logs(self) -> None:
        with patch.object(media_transport._LOGGER, "info") as info:
            for index in range(10):
                self.transport._remember_native_marker(f"P116_VIDEO_COUNT={index}")
            info.assert_not_called()

            self.transport._emit_native_success_summary()
            info.assert_called_once()

    def test_failure_capture_still_preserves_safe_native_markers(self) -> None:
        self.transport._remember_native_marker("P116_VIDEO_COUNT=1")
        self.transport._remember_native_marker("P116_VIDEO_PAYLOAD=deadbeef")
        self.transport._remember_native_marker("REMOTE_SDP_LOADED=token secret")
        self.transport._capture_native_failure(7)

        self.assertEqual(self.transport.last_native_exit_code, 7)
        self.assertEqual(
            self.transport.last_native_failure_markers,
            [
                "P116_VIDEO_COUNT=1",
                "P116_VIDEO_PAYLOAD=<redacted>",
                "REMOTE_SDP_LOADED=<redacted>",
            ],
        )

    def test_p116_markers_are_not_media_activation_drivers(self) -> None:
        self.transport._remember_native_marker("P116_VIDEO_COUNT=1")
        self.transport._remember_native_marker("P116_AUDIO_COUNT=1")
        self.transport._remember_native_marker("ICE_READY=PASS")
        self.transport._remember_native_marker("REMOTE_SDP_BYTES=1234")

        self.assertFalse(self.transport._media_active.is_set())
        self.assertFalse(self.transport.active)
        self.assertEqual(self.transport._progress.video_packet_count, 0)
        self.assertEqual(self.transport._progress.audio_packet_count, 0)

    def test_success_path_waits_for_reader_before_summary_emission(self) -> None:
        source = TRANSPORT.read_text(encoding="utf-8")
        run_cycle = source.split("async def _async_run_cycle", 1)[1].split(
            "async def _async_read_output", 1
        )[0]

        self.assertLess(
            run_cycle.index("await reader"),
            run_cycle.index("self._emit_native_success_summary()"),
        )
        self.assertLess(
            run_cycle.index("self._emit_native_success_summary()"),
            run_cycle.index("self._capture_native_failure(rc)"),
        )
        self.assertIn("if self._stopping:", run_cycle)


class NativeRuntimeIdentityDiagnosticTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.tmpdir = Path(temporary.name)
        media_transport._NATIVE_BINARY_IDENTITY_CACHE = None
        media_transport._NATIVE_BINARY_IDENTITY_LOGGED = False

    def tearDown(self) -> None:
        media_transport._NATIVE_BINARY_IDENTITY_CACHE = None
        media_transport._NATIVE_BINARY_IDENTITY_LOGGED = False

    def test_identity_match_mismatch_and_unreadable_are_sanitized(self) -> None:
        path = self.tmpdir / "tmp-native-identity-test"
        path.write_bytes(b"native")
        try:
            with patch.object(media_transport, "_MEDIA_NATIVE_BINARY", path):
                with patch.object(
                    media_transport,
                    "_sha256_file",
                    return_value=media_transport.MEDIA_NATIVE_BINARY_SHA256,
                ):
                    match = media_transport._native_binary_identity_diagnostics()
                self.assertEqual(
                    match["native_binary_sha256"],
                    media_transport.MEDIA_NATIVE_BINARY_SHA256,
                )
                self.assertIs(match["native_binary_sha256_match"], True)

                media_transport._NATIVE_BINARY_IDENTITY_CACHE = None
                with patch.object(
                    media_transport,
                    "_sha256_file",
                    return_value="0" * 64,
                ):
                    mismatch = media_transport._native_binary_identity_diagnostics()
                self.assertEqual(mismatch["native_binary_sha256"], "0" * 64)
                self.assertIs(mismatch["native_binary_sha256_match"], False)

                media_transport._NATIVE_BINARY_IDENTITY_CACHE = None
                with patch.object(
                    media_transport,
                    "_sha256_file",
                    side_effect=OSError("secret /tmp/native"),
                ):
                    unreadable = media_transport._native_binary_identity_diagnostics()
                self.assertEqual(unreadable["native_binary_sha256"], "unreadable")
                self.assertIs(unreadable["native_binary_sha256_match"], False)
                self.assertNotIn("/tmp/native", str(unreadable))
                self.assertNotIn("secret", str(unreadable))
        finally:
            path.unlink(missing_ok=True)

    def test_identity_uses_size_mtime_cache_before_rehashing(self) -> None:
        path = self.tmpdir / "tmp-native-identity-cache-test"
        path.write_bytes(b"native-one")
        calls = 0

        def fake_hash(_path: Path) -> str:
            nonlocal calls
            calls += 1
            return f"{calls:064d}"[-64:]

        try:
            with patch.object(media_transport, "_MEDIA_NATIVE_BINARY", path):
                with patch.object(media_transport, "_sha256_file", fake_hash):
                    first = media_transport._native_binary_identity_diagnostics()
                    second = media_transport._native_binary_identity_diagnostics()
                    self.assertEqual(first, second)
                    self.assertEqual(calls, 1)

                    path.write_bytes(b"native-two")
                    third = media_transport._native_binary_identity_diagnostics()
                    self.assertNotEqual(first["native_binary_sha256"], third["native_binary_sha256"])
                    self.assertEqual(calls, 2)
        finally:
            path.unlink(missing_ok=True)

    def test_identity_info_line_emits_once_per_process(self) -> None:
        path = self.tmpdir / "tmp-native-identity-log-test"
        path.write_bytes(b"native")
        try:
            with patch.object(media_transport, "_MEDIA_NATIVE_BINARY", path):
                with patch.object(media_transport, "_sha256_file", return_value="0" * 64):
                    with self.assertLogs(
                        "custom_components.comelit.media_transport",
                        level="INFO",
                    ) as captured:
                        media_transport._native_binary_identity_diagnostics()
                        media_transport._native_binary_identity_diagnostics()
            self.assertEqual(len(captured.records), 1)
            message = captured.records[0].getMessage()
            self.assertIn("native_binary_sha256=", message)
            self.assertIn("native_binary_expected_sha256=", message)
            self.assertIn("native_binary_sha256_match=", message)
        finally:
            path.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
