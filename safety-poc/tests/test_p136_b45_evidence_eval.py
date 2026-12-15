"""Regression coverage for the offline b45 evaluator."""
from pathlib import Path
import runpy
from tempfile import TemporaryDirectory
import unittest


EVALUATOR = Path(__file__).resolve().parents[2] / "ops" / "comelit-p136-b45-evidence-eval.py"


class EvidenceEvaluatorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.evaluator = runpy.run_path(str(EVALUATOR))

    def test_colored_logs_use_readback_without_double_counting_the_overlap(self):
        owner = "2026-12-14T21:05:01Z [comelit] Comelit canary evidence CD marker=P128_ATTACHED_OWNER value=1"
        terminal = "2026-12-14T21:05:02Z [comelit] Comelit canary evidence CD marker=P128_ATTACHED_TERMINAL value=1"
        summary = (
            "2026-12-14T21:05:03Z [comelit] COMELIT_MINIAPP_WEBCODECS_SUMMARY "
            "entity=camera.comelit_entrance units=1145 keyframes=12 bytes=100 errors=0 reason=cancelled"
        )
        wss = (" [comelit] COMELIT_MINIAPP_WEBCODECS entity=camera.comelit_entrance "
               "event={event} elapsed_ms=1 units=1 bytes=1")
        with TemporaryDirectory() as directory:
            run = Path(directory)
            (run / "logs.txt").write_text(
                f"\x1b[32m{owner}\x1b[0m\n"
                + "2026-12-14T21:05:01.100Z" + wss.format(event="session_open") + "\n"
                + "2026-12-14T21:05:01.200Z" + wss.format(event="first_binary") + "\n",
                encoding="utf-8",
            )
            (run / "post_readback_logs.txt").write_text(
                f"{owner}\n\x1b[32m{terminal}\x1b[0m\n\x1b[32m{summary}\x1b[0m\n",
                encoding="utf-8",
            )
            entries = self.evaluator["load_run_logs"](run)
        markers = self.evaluator["markers"](entries)
        self.assertEqual([(m["marker"], m["value"]) for m in markers],
                         [("P128_ATTACHED_OWNER", "1"), ("P128_ATTACHED_TERMINAL", "1")])
        sessions, _ = self.evaluator["wss_sessions"](entries)
        self.assertEqual(len(sessions), 1)
        self.assertTrue(sessions[0]["first_binary"])
        self.assertEqual(sessions[0]["summary"]["units"], 1145)
        self.assertEqual(sessions[0]["summary"]["keyframes"], 12)
        self.assertEqual(sessions[0]["summary"]["errors"], 0)

    def test_handoff_gap_cannot_cover_active_ownership_or_early_cleanup_after_idle(self):
        parse_ts = self.evaluator["parse_ts"]
        gaps = self.evaluator["reservation_gaps"]

        def instant(second):
            return f"2026-12-14T21:05:{second:02d}Z"

        def tick(second, *, ringing=True, preview=False, attached=False):
            return {
                "t": instant(second),
                "reservation": {"exists": False},
                "camera": {"media_active": preview, "attached_media_active": attached},
                "call": {"state": "ringing" if ringing else "idle"},
            }

        owner, terminal, preview_end, ring = [parse_ts(instant(s)) for s in (4, 8, 2, 1)]
        handoff = tick(3, preview=True)
        self.assertEqual(gaps([handoff], owner, terminal, preview_end, ring), (0, 1))
        self.assertEqual(gaps([handoff], owner, terminal, None, ring), (1, 0))
        self.assertEqual(gaps([tick(6, ringing=False)], owner, terminal, preview_end, ring), (1, 0))
        self.assertEqual(gaps([tick(3, attached=True)], owner, terminal, preview_end, ring), (1, 0))
        self.assertEqual(gaps([tick(9, ringing=False)], owner, terminal, preview_end, ring), (0, 0))

    def test_test_b_remote_release_and_terminal_match_the_single_owner(self):
        for owner, released, terminal, expected in [
            ("1", "1", "1", "PASS"),
            ("1", "1", "2", "HOLD"),
            ("1", "2", "2", "HOLD"),
            (None, "1", "1", "HOLD"),
        ]:
            with self.subTest(owner=owner, released=released, terminal=terminal):
                markers = [
                    ("P128_ATTACHED_OWNER", owner),
                    ("R37_REMOTE_RELEASE_OBSERVED", "true"),
                    ("P128_CALL_RELEASED", released),
                    ("P128_ATTACHED_TERMINAL", terminal),
                ]
                with TemporaryDirectory() as directory:
                    run = Path(directory)
                    (run / "logs.txt").write_text(
                        "".join(
                            f"2026-12-14T21:05:0{i}Z [comelit] Comelit canary evidence B marker={name} value={value}\n"
                            for i, (name, value) in enumerate(markers) if value is not None
                        ),
                        encoding="utf-8",
                    )
                    results = self.evaluator["eval_test_b"](run)
                proof = next(result for result in results if result["name"] == "TEST_B_REMOTE_RELEASE_PROOF")
                self.assertEqual(proof["status"], expected)
