#!/usr/bin/env python3
from __future__ import annotations

import ast
import hashlib
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[2]
COMPONENT = ROOT / "custom_components" / "comelit"
CAMERA = COMPONENT / "camera.py"
TRANSPORT = COMPONENT / "media_transport.py"
SESSION = COMPONENT / "media_session.py"
NATIVE_BINARY = COMPONENT / "native" / "comelit-media"

EXPECTED_MEDIA_TRANSPORT_SHA256 = (
    "ec5758b44da60ba1c191a948019d0dcf7875a00198ee969c1492ab9f74af3998"
)
EXPECTED_NATIVE_SHA256 = (
    "b046e50bc9927c8947e9811cee20276d945c989389abe5ac37a6ee46a5416dab"
)

DIAGNOSTIC_FIELDS = (
    "ha_stream_created",
    "ha_stream_available",
    "ha_stream_worker_error_count",
    "ha_stream_start_worker_count",
    "ha_stream_container_format",
    "ha_stream_video_codec",
    "hls_provider_present",
    "hls_segment_count",
    "hls_part_count",
    "hls_init_bytes",
    "hls_first_part_bytes",
    "hls_first_part_has_keyframe",
    "hls_first_segment_complete",
    "hls_second_segment_created",
)

DIAGNOSTIC_METHODS = (
    "_hls_runtime_diagnostics",
    "_log_hls_runtime_diagnostics_if_changed",
)

EXISTING_EXTRA_STATE_KEYS = (
    "media_active",
    "media_phase",
    "expires_at",
    "remaining_seconds",
    "listener_paused",
    "video_forwarding",
    "audio_forwarding",
    "video_packet_count",
    "audio_packet_count",
    "video_last_packet_age_seconds",
    "audio_last_packet_age_seconds",
    "automatic_session_start",
    "hard_limit_seconds",
)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _parent_map(tree: ast.AST) -> dict[ast.AST, ast.AST]:
    parents: dict[ast.AST, ast.AST] = {}
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            parents[child] = parent
    return parents


def _is_direct_len_arg(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> bool:
    parent = parents.get(node)
    return (
        isinstance(parent, ast.Call)
        and isinstance(parent.func, ast.Name)
        and parent.func.id == "len"
        and len(parent.args) == 1
        and parent.args[0] is node
    )


def _function_source(tree: ast.AST, source: str, name: str) -> str:
    node = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == name
    )
    return ast.get_source_segment(source, node) or ""


class P116R18HlsRuntimeDiagnosticsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.camera = CAMERA.read_text(encoding="utf-8")
        cls.tree = ast.parse(cls.camera)
        cls.parents = _parent_map(cls.tree)
        cls.diagnostic_source = _function_source(
            cls.tree, cls.camera, "_hls_runtime_diagnostics"
        )

    def test_all_14_diagnostic_fields_are_present(self) -> None:
        for field in DIAGNOSTIC_FIELDS:
            self.assertIn(f'"{field}"', self.camera)
        self.assertIn("_HLS_DIAGNOSTIC_FIELDS", self.camera)
        self.assertIn("attrs.update(self._hls_runtime_diagnostics())", self.camera)

    def test_ha_2026_9_1_stream_diagnostics_keys_are_exact(self) -> None:
        self.assertIn("stream.get_diagnostics()", self.diagnostic_source)
        self.assertIn('stream_diagnostics.get("container_format")', self.diagnostic_source)
        self.assertIn('stream_diagnostics.get("video_codec")', self.diagnostic_source)
        self.assertIn('stream_diagnostics.get("worker_error")', self.diagnostic_source)
        self.assertIn('stream_diagnostics.get("start_worker")', self.diagnostic_source)
        for obsolete in (
            "stream_worker_error_count",
            "worker_error_count",
            "error_count",
            "start_worker_count",
            "stream_start_worker_count",
            "worker_start_count",
        ):
            self.assertNotIn(
                f'stream_diagnostics.get("{obsolete}")', self.diagnostic_source
            )

    def test_hls_provider_is_resolved_from_stream_outputs(self) -> None:
        self.assertIn("stream.outputs()", self.diagnostic_source)
        self.assertIn("outputs.get(HLS_PROVIDER)", self.diagnostic_source)
        self.assertIn("provider.get_segments()", self.diagnostic_source)
        self.assertNotIn("self.hass.data[STREAM_DOMAIN]", self.diagnostic_source)
        self.assertNotIn("output.get_diagnostics()", self.diagnostic_source)

    def test_init_and_part_data_lengths_are_exported_without_bytes(self) -> None:
        for node in ast.walk(self.tree):
            if not isinstance(node, ast.Attribute) or node.attr not in {"init", "data"}:
                continue
            segment = ast.get_source_segment(self.camera, node) or ""
            if segment.endswith("hass.data"):
                continue
            self.assertTrue(_is_direct_len_arg(node, self.parents), segment)

    def test_has_keyframe_is_exported_only_as_bool(self) -> None:
        seen = False
        for node in ast.walk(self.tree):
            if not isinstance(node, ast.Attribute) or node.attr != "has_keyframe":
                continue
            seen = True
            parent = self.parents.get(node)
            self.assertIsInstance(parent, ast.Call)
            self.assertIsInstance(parent.func, ast.Name)
            self.assertEqual(parent.func.id, "bool")
        self.assertTrue(seen)

    def test_sensitive_strings_and_protocol_paths_are_absent_from_diagnostics(self) -> None:
        diagnostic_source = "\n".join(
            _function_source(self.tree, self.camera, name) for name in DIAGNOSTIC_METHODS
        )
        for forbidden in (
            "open_door",
            "gate",
            "CTPP",
            "RTPC",
            "pseudo",
            "socket",
            "SDP",
            "oauth",
            "access_token",
            "endpoint_url",
            "requests",
            "subprocess",
            "urllib",
            "aiohttp",
        ):
            self.assertNotIn(forbidden, diagnostic_source)

    def test_logger_payload_is_bounded_scalars_only(self) -> None:
        log_source = _function_source(
            self.tree, self.camera, "_log_hls_runtime_diagnostics_if_changed"
        )
        self.assertIn('payload["video_packet_count"]', log_source)
        self.assertNotIn(".init", log_source)
        self.assertNotIn(".data", log_source)
        self.assertNotIn("repr(", log_source)
        self.assertIn("_format_diagnostic_value(value)", log_source)
        self.assertIn('" ".join(', log_source)

    def test_observation_boundary_has_no_media_mutators_or_entity_identity_changes(self) -> None:
        for key in EXISTING_EXTRA_STATE_KEYS:
            self.assertIn(f'"{key}"', self.camera)
        for identity in (
            "_attr_name",
            "_attr_unique_id = ENTRANCE_CAMERA_UNIQUE_ID",
            '_attr_icon = "mdi:video"',
            "self.entity_id = ENTRANCE_CAMERA_ENTITY_ID",
        ):
            self.assertIn(identity, self.camera)
        diagnostic_source = "\n".join(
            _function_source(self.tree, self.camera, name) for name in DIAGNOSTIC_METHODS
        )
        for forbidden in (
            "request_keyframe",
            "generate_idr",
            "StreamSettings(",
            "configure_ll_hls",
            "async_acquire",
            "async_pause_for_media",
            "async_resume_after_media",
        ):
            self.assertNotIn(forbidden, diagnostic_source)
        self.assertIn("self._transport.video_packet_count", self.camera)

    def test_r18_owned_transport_and_native_binary_are_unchanged(self) -> None:
        # Later phases may add bounded media-owned Door control. R18's real
        # invariant is that HLS diagnostics do not create another media
        # bootstrap/process and do not own listener lifecycle.
        transport = TRANSPORT.read_text(encoding="utf-8")
        self.assertEqual(transport.count("async_negotiate_p2p("), 0)
        self.assertEqual(transport.count("asyncio.create_subprocess_exec("), 0)
        self.assertNotIn("async_pause_for_media", transport)
        self.assertNotIn("async_resume_after_media", transport)
        self.assertEqual(_sha256(NATIVE_BINARY), EXPECTED_NATIVE_SHA256)

        # The generic session manager may evolve in later phases. R18 only
        # requires that its HLS diagnostics do not own or mutate session
        # lifecycle behavior.
        session = SESSION.read_text(encoding="utf-8")
        self.assertIn("MEDIA_SESSION_HARD_LIMIT_SECONDS = 600", session)
        self.assertNotIn("await self._listener.async_pause_for_media()", session)
        self.assertIn("await self._transport.async_start(panel)", session)


if __name__ == "__main__":
    unittest.main()
