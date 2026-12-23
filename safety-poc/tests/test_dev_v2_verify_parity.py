"""Require offline-safety parity and strict DEV v2 manifest-v1 syntax."""
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[2]


class DevV2VerifyParity(unittest.TestCase):
    def test_manifest_is_strict_subset_and_nine_checks(self):
        text = (ROOT / ".dev/hermes-dev.yaml").read_text(encoding="utf-8")
        lines = [s for s in text.splitlines() if s.strip() and not s.strip().startswith("#")]
        self.assertEqual(lines[0], "version: 1")

        # Independent-review contract: a strict, single-line path list.
        checks_at = lines.index("checks:")
        critic = lines[1:checks_at]
        self.assertEqual(critic[:2], ["critic:", "  required_paths:"])
        self.assertEqual(critic[2:], [
            "    - 'safety-poc/**'",
            "    - 'custom_components/comelit/**'",
            "    - '.github/workflows/**'",
            "    - '.dev/**'",
        ])

        checks = lines[checks_at:]
        self.assertEqual(checks[0], "checks:")
        self.assertRegex(checks[1], r"\A  image: 'comelit-verify@sha256:[0-9a-f]{64}'\Z")
        self.assertEqual(checks[2], "  required:")
        check_lines = checks[3:]
        self.assertEqual(check_lines, [
            "    - 'node --test tests/miniapp/browser-runner.test.cjs'",
            "    - 'node tests/miniapp/run-browser-tests.cjs'",
            "    - 'python3.12 -m pytest -q tests/miniapp'",
            "    - 'python3.12 -m compileall -q custom_components/comelit/miniapp tests/miniapp'",
            "    - 'node --check custom_components/comelit/frontend/miniapp/host.js'",
            "    - 'node --check custom_components/comelit/frontend/miniapp/webcodecs.js'",
            "    - 'node --check custom_components/comelit/frontend/miniapp/vendor/hls.min.js'",
            "    - 'node --check custom_components/comelit/frontend/comelit-card.js'",
            "    - 'sh safety-poc/scripts/dev_v2_offline_safety.sh'",
        ])
        for line in critic[2:] + check_lines:
            self.assertTrue(line.startswith("    - '") and line.endswith("'"), line)
            self.assertNotIn("\t", line)
            self.assertNotIn("|", line)
        self.assertIn("    - 'sh safety-poc/scripts/dev_v2_offline_safety.sh'", text)

    def test_offline_safety_steps_are_base_owned(self):
        manifest = (ROOT / ".dev/hermes-dev.yaml").read_text(encoding="utf-8")
        workflow = (ROOT / ".github/workflows/offline-safety.yml").read_text(encoding="utf-8")
        script = (ROOT / "safety-poc/scripts/dev_v2_offline_safety.sh").read_text(encoding="utf-8")
        self.assertIn("name: offline-safety", workflow)
        self.assertIn("sh safety-poc/scripts/dev_v2_offline_safety.sh", manifest)
        self.assertTrue(script.startswith("#!/bin/sh\nset -eu\n") or script.startswith("#!/bin/sh\n#"))
        for marker in (
            "scripts/static_safety_check.py",
            "-m py_compile scripts/*.py",
            "-m compileall -q ../custom_components/comelit",
            "node --check ../custom_components/comelit/frontend/comelit-card.js",
            "bash -n",
            "-m unittest discover -s tests -v",
            "ci-ack", "ci-amb", "ci-crash", "crash_after_arm", "UNKNOWN_OUTCOME",
            "PYTHONPATH=", "PYTHONDONTWRITEBYTECODE=1",
        ):
            with self.subTest(marker=marker):
                self.assertIn(marker, script)
        for marker in ("Static safety scan", "Repository-only unit tests", "Repository-only CLI safety scenarios"):
            self.assertIn(marker, workflow)


if __name__ == "__main__":
    unittest.main()
