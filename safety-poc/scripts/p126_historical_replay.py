#!/usr/bin/env python3
"""Replay preserved legacy evidence against an immutable, local Git snapshot.

Never invokes a packaged network helper or contacts a Comelit device.
Requires the pinned commit to be present in the local repository; no fetch.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
BASE = "4b24e1aebef3b165cf49abb17fb74d6848168f9e"
BINARY_SHA = "b046e50bc9927c8947e9811cee20276d945c989389abe5ac37a6ee46a5416dab"
# Includes mixed legacy/current tests in their complete original baseline.
PYTEST_FILES = (
    "tests/miniapp/test_controller_runtime.py",
    "tests/miniapp/test_media_session_start_failure_diagnostics.py",
    "tests/miniapp/test_listener_release_recovery.py",
    "tests/miniapp/test_media_owner_exclusivity_paths.py",
    "tests/miniapp/test_media_transport_cancel_safety.py",
    "tests/miniapp/test_media_start_recovery.py",
    "tests/miniapp/test_media_release_join_proof.py",
    "tests/miniapp/test_issue319_media_owner_emit.py",
    "tests/miniapp/test_issue319_ring_episode.py",
    "tests/miniapp/test_optionf_pr1a_shadow_batcher.py",
    "tests/miniapp/test_optionf_pr1a_shadow_containment.py",
    "tests/miniapp/test_optionf_pr1a1_shadow_containment.py",
    "tests/miniapp/test_optionf_upstream_media_observability.py",
    "tests/miniapp/test_optionf_round2b_probe_disclosure.py",
    "tests/miniapp/test_postinstall_warnings.py",
    "tests/miniapp/test_ring_sha_observability.py",
)
UNIT_FILES = (
    "test_p116_r60_door_gate_contract.py",
    "test_p15_hacs_persistent_ctpp_release_contract.py",
    "test_door_dispatch_lifecycle_busy.py",
    "test_door_dispatch_listener_ready_guard.py",
    "test_p116_r65_recovery_state_correction.py",
    "test_p116_r67_attached_media_refresh.py",
    "test_p80_media_exclusivity_static_contract.py",
    "test_p80_media_session_manager.py",
    "test_p126_native_proof_matrix.py",
    "test_p80_media_transport_static_contract.py",
    "test_p116_r24_recovery_shim_lifecycle.py",
    "test_p116_native_rtp_telemetry.py",
    "test_p116_ha_stream_rtp_bridge.py",
    "test_p122_door_media_single_owner.py",
    "test_mvp1_local_sdp_readiness_corrective.py",
    "test_mvp1_ring_telegram_offline_build.py",
    "test_optionf_marker_retention_evidence.py",
    "test_optionf_ring_control_marker_observability.py",
    "test_p107_musl_package_provenance.py",
    "test_p116_handoff_analysis.py",
    "test_p116_observability_success_path.py",
    "test_p116_r18_hls_runtime_diagnostics.py",
    "test_p116_r20_hls_http_boundary_diagnostics.py",
    "test_p117_camera_e2e_latency_timeline.py",
    "test_p119_remote_sdp_l1_gather_diag.py",
    "test_p121_gather_initial_timeout.py",
    "test_p122_active_media_eligibility.py",
    "test_p122_on_demand_media_door.py",
    "test_p87_unexpected_clean_media_exit_diagnostics.py",
    "test_runtime_reliability_hardening.py",
)


def main() -> None:
    resolved = subprocess.check_output(
        ["git", "-C", str(ROOT), "rev-parse", f"{BASE}^{{commit}}"], text=True
    ).strip()
    if resolved != BASE:
        raise RuntimeError("pinned historical commit unavailable")
    print(f"P126_HISTORICAL_BASE={resolved}", flush=True)
    env = os.environ.copy()
    for key in ("PYTHONPATH", "PYTHONHOME", "PYTEST_ADDOPTS", "PYTEST_PLUGINS"):
        env.pop(key, None)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    with tempfile.TemporaryDirectory(prefix="comelit-p126-replay-") as directory:
        root = Path(directory)
        # A local, isolated checkout also preserves access to older build
        # input commits required by provenance tests (git archive cannot).
        snapshot = root / "snapshot"
        subprocess.run(
            ["git", "-c", "core.hooksPath=/dev/null", "clone", "--local",
             "--shared", "--no-checkout", "--no-tags", str(ROOT), str(snapshot)],
            env=env, check=True,
        )
        subprocess.run(
            ["git", "-c", "core.hooksPath=/dev/null", "-C", str(snapshot),
             "checkout", "--detach", BASE], env=env, check=True,
        )
        head = subprocess.check_output(
            ["git", "-C", str(snapshot), "rev-parse", "HEAD"], env=env, text=True
        ).strip()
        if head != BASE:
            raise RuntimeError("historical checkout identity mismatch")
        binary = snapshot / "custom_components/comelit/native/comelit-media"
        if hashlib.sha256(binary.read_bytes()).hexdigest() != BINARY_SHA:
            raise RuntimeError("P126 binary identity mismatch")
        print("P126_HISTORICAL_BINARY=PASS", flush=True)
        for filename in PYTEST_FILES:
            if not (snapshot / filename).is_file():
                raise RuntimeError(f"missing historical test: {filename}")
        subprocess.run(
            [sys.executable, "-m", "pytest", "-q", *PYTEST_FILES],
            cwd=snapshot, env=env, check=True,
        )
        safety = snapshot / "safety-poc"
        env["PYTHONPATH"] = str(safety / "src")
        unittest_runner = (
            "import sys, unittest; "
            "suite = unittest.defaultTestLoader.discover('tests', pattern=sys.argv[1]); "
            "count = suite.countTestCases(); "
            "count or sys.exit('empty historical test suite'); "
            "result = unittest.TextTestRunner(verbosity=2).run(suite); "
            "sys.exit(not result.wasSuccessful())"
        )
        for pattern in UNIT_FILES:
            if not (safety / "tests" / pattern).is_file():
                raise RuntimeError(f"missing historical test: {pattern}")
            subprocess.run(
                [sys.executable, "-c", unittest_runner, pattern],
                cwd=safety, env=env, check=True,
            )
    print("P126_HISTORICAL_REPLAY=PASS", flush=True)


if __name__ == "__main__":
    main()
