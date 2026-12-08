"""Scalar regression from protocol reference section 18.2."""
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "comelit_live_check.py"
SPEC = importlib.util.spec_from_file_location("comelit_live_check", SCRIPT)
observer = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(observer)


def event(index, milliseconds, direction, flags, seq, ack, body):
    """Construct an anonymized decoded event, with synthetic routing values."""
    roles = (b"local", b"peer") if direction == 0 else (b"peer", b"local")
    connection = 1 if direction == 0 else 0x8001
    message = (flags, connection, seq, ack, len(body),
               int.from_bytes(body[:2], "big") if body else -1, body, *roles)
    return (index, milliseconds / 1000, index, direction, 7, message)


class LiveControlObservationTest(unittest.TestCase):
    def test_b31_late_control_and_unacknowledged_short_request(self):
        capabilities = bytes.fromhex("0003490000000000")
        connect = bytes.fromhex("000c")
        short = bytes.fromhex("00111800000000001200")
        video = bytes.fromhex("001114") + bytes(23)
        rows = [
            (737, 1, 0x40, 0, 2, capabilities),
            (793, 0, 0, 2, 1, b""),
            (993, 0, 0x40, 2, 1, video),
            (1001, 1, 0x40, 1, 2, connect),
            (1110, 1, 0, 1, 3, b""),
            (1440, 1, 0x40, 1, 3, connect),
            (1440, 0, 0, 3, 2, b""),
            *((t, 1, 0x40, 2, 3, short) for t in (1629, 2138, 3129, 5119, 9120)),
            (16001, 0, 0x40, 3, 2, video),
            (16028, 1, 0, 2, 4, b""),
            (27207, 0, 0x40, 4, 2, bytes.fromhex("000e00")),
        ]
        ctx = [event(i, *row) for i, row in enumerate(rows)]
        with patch.object(observer, "emit") as emit:
            observer.control_observations(ctx, ctx[2], [], 0)
        fields = {call.args[0]: call.kwargs for call in emit.call_args_list}
        self.assertEqual(fields["H2_CONTROL"]["before_open"]["unique"], 0)
        self.assertEqual(fields["H2_CONTROL"]["after_open"],
                         {"unique": 1, "retransmissions": 1, "matching_ack": 1})
        self.assertEqual(fields["H3_SHORT_MEDIAREQ"]["rx"],
                         {"unique": 1, "retransmissions": 4, "matching_ack": 0})
        self.assertEqual(fields["PEER_DATA_ACK"], {
            "status": "FIRST_WITHOUT_EXACT_EMPTY_ACK", "t_ms": 1629,
            "opcode": "0x11", "sequence": 2, "expected": 3,
            "actual_outgoing": [2], "retries": 4,
        })
        self.assertFalse(fields["H3_SHORT_MEDIAREQ"]["pt8"])
        with patch.object(observer, "emit") as emit:
            observer.control_observations(ctx, ctx[2], [(2, 0, 1, 18, 8, 0, 0, 0)], 0)
        fields = {call.args[0]: call.kwargs for call in emit.call_args_list}
        self.assertTrue(fields["H3_SHORT_MEDIAREQ"]["pt8"])
