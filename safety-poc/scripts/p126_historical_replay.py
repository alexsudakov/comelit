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
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[2]
BASE = "4b24e1aebef3b165cf49abb17fb74d6848168f9e"
BINARY_SHA = "b046e50bc9927c8947e9811cee20276d945c989389abe5ac37a6ee46a5416dab"
# Includes mixed legacy/current tests in their complete original baseline.
PYTEST_FILES = (
    "tests/miniapp/test_media_transport_cancel_safety.py",
    "tests/miniapp/test_media_start_recovery.py",
    "tests/miniapp/test_media_release_join_proof.py",
    "tests/miniapp/test_issue319_media_owner_emit.py",
    "tests/miniapp/test_issue319_ring_episode.py",
    "tests/miniapp/test_optionf_pr1a_shadow_batcher.py",
    "tests/miniapp/test_optionf_pr1a_shadow_containment.py",
    "tests/miniapp/test_optionf_pr1a1_shadow_containment.py",
    "tests/miniapp/test_optionf_upstream_media_observability.py",
)
UNIT_FILES = (
    "test_p126_native_proof_matrix.py",
    "test_p80_media_transport_static_contract.py",
    "test_p116_r24_recovery_shim_lifecycle.py",
    "test_p116_native_rtp_telemetry.py",
    "test_p116_ha_stream_rtp_bridge.py",
    "test_p122_door_media_single_owner.py",
)


def main() -> None:
    resolved = subprocess.check_output(
        ["git", "-C", str(ROOT), "rev-parse", f"{BASE}^{{commit}}"], text=True
    ).strip()
    if resolved != BASE:
        raise RuntimeError("pinned historical commit unavailable")
    print(f"P126_HISTORICAL_BASE={resolved}", flush=True)
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    with tempfile.TemporaryDirectory(prefix="comelit-p126-replay-") as directory:
        root = Path(directory)
        archive = root / "baseline.tar"
        with archive.open("wb") as stream:
            subprocess.run(
                ["git", "-C", str(ROOT), "archive", "--format=tar", BASE],
                stdout=stream, check=True,
            )
        snapshot = root / "snapshot"
        snapshot.mkdir()
        with tarfile.open(archive, "r") as stream:
            stream.extractall(snapshot, filter="data")
        binary = snapshot / "custom_components/comelit/native/comelit-media"
        if hashlib.sha256(binary.read_bytes()).hexdigest() != BINARY_SHA:
            raise RuntimeError("P126 binary identity mismatch")
        print("P126_HISTORICAL_BINARY=PASS", flush=True)
        subprocess.run(
            [sys.executable, "-m", "pytest", "-q", *PYTEST_FILES],
            cwd=snapshot, env=env, check=True,
        )
        safety = snapshot / "safety-poc"
        env["PYTHONPATH"] = str(safety / "src")
        for pattern in UNIT_FILES:
            subprocess.run(
                [sys.executable, "-m", "unittest", "discover", "-s", "tests",
                 "-p", pattern, "-v"],
                cwd=safety, env=env, check=True,
            )
    print("P126_HISTORICAL_REPLAY=PASS", flush=True)


if __name__ == "__main__":
    main()
