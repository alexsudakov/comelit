#!/usr/bin/env python3
from __future__ import annotations

import ast
import hashlib
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[2]
TRANSPORT = ROOT / "custom_components" / "comelit" / "media_transport.py"
BINARY = ROOT / "custom_components" / "comelit" / "native" / "comelit-media"
EXPECTED_SHA256 = "b046e50bc9927c8947e9811cee20276d945c989389abe5ac37a6ee46a5416dab"


class P80MediaTransportStaticContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.source = TRANSPORT.read_text(encoding="utf-8")
        cls.tree = ast.parse(cls.source)


    def test_packaged_binary_sha256_is_pinned_and_matches_repository_artifact(self) -> None:
        self.assertIn("MEDIA_NATIVE_BINARY_SHA256 = (", self.source)
        self.assertIn(EXPECTED_SHA256, self.source)
        self.assertTrue(BINARY.is_file())
        self.assertEqual(hashlib.sha256(BINARY.read_bytes()).hexdigest(), EXPECTED_SHA256)













if __name__ == "__main__":
    unittest.main()
