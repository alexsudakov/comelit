"""Pure native parsing contracts, no HA, subprocess, or network.

The runtime owns ordering and process/generation attribution; these functions
only recognize exact existing native markers and accumulate the reader's list.
"""
from __future__ import annotations

import importlib
from pathlib import Path
import sys
import types

import pytest

ROOT = Path(__file__).resolve().parents[2] / "custom_components/comelit"
package = types.ModuleType("comelit_native_parser_fixture")
package.__path__ = [str(ROOT)]
sys.modules[package.__name__] = package
door = importlib.import_module(package.__name__ + ".door_outcome")
ring = importlib.import_module(package.__name__ + ".ring_event")
call = importlib.import_module(package.__name__ + ".call_state")


@pytest.mark.parametrize(("line", "expected"), [
    ("V4_DOOR_REJECT_STAGE=REJECT_1", ("diagnostic", "reject_stage", "REJECT_1", None)),
    ("V4_DOOR_REJECT_STAGE=bad value", ("diagnostic", None, None, "reject_stage")),
    ("V4_DOOR_REJECT_STAGE=" + "A" * 49, ("diagnostic", None, None, "reject_stage")),
    ("V4_DOOR_PATH=CALL_TIME_SINGLE", ("diagnostic", "door_path", "CALL_TIME_SINGLE", None)),
    ("V4_DOOR_PATH=PREVIEW_TIME_SINGLE", ("diagnostic", "door_path", "PREVIEW_TIME_SINGLE", None)),
    ("V4_DOOR_PATH=other", ("diagnostic", None, None, None)),
    ("V4_DOOR_DOOR_SPECIFIC_ACK_PROVEN=TrUe", ("diagnostic", "door_specific_ack_proven", True, None)),
    ("CALL_TIME_DOOR_STALE_GENERATION=false", ("diagnostic", "call_time_stale_generation", False, None)),
    ("PREVIEW_TIME_DOOR_SEQUENCE_COMMITTED=unknown", ("diagnostic", None, None, "malformed")),
    ("V4_DOOR_WRITE_COUNT=+5", ("diagnostic", "write_count", 5, None)),
    ("V4_DOOR_WRITE_COUNT=-1", ("diagnostic", "write_count", -1, None)),
    ("V4_DOOR_WRITE_COUNT=bad", ("diagnostic", None, None, "malformed")),
    ("V4_DOOR_RESULT=ACKED", ("result", None, "ACKED", None)),
    ("V4_DOOR_RESULT=not_known", ("result", None, "UNKNOWN_OUTCOME", None)),
    ("V4_DOOR_RESULT_EXTRA=ACKED", None),
    ("V4_RING_OBSERVED=true", None),
])
def test_native_door_marker_exactly_preserves_existing_diagnostic_policy(line, expected):
    assert door.parse_native_door_marker(line) == expected


@pytest.mark.parametrize(("line", "generation", "expected"), [
    ("P139_CALL_ANSWERING=3", 3, "answering"),
    ("P139_CALL_BOUND=3", 3, "bound"),
    ("P139_CALL_UNCONFIRMED=3", 3, "answer_unconfirmed"),
    ("P136_ATTACHED_EXIT_SENT=3", 3, "exit_sent"),
    ("P136_ATTACHED_EXIT_UNCONFIRMED=3", 3, "hangup_unconfirmed"),
    ("P128_CALL_RELEASED=3", 3, "released"),
    ("P136_CALL_AUTO_DUE=3", 3, "auto_due"),
    ("P128_CALL_RELEASED=03", 3, None),
    ("P128_CALL_RELEASED=3 extra", 3, None),
    ("P128_CALL_RELEASED=2", 3, None),
    ("P128_CALL_RELEASED=0", 0, None),
    ("R37_REMOTE_RELEASE_OBSERVED=true", 3, None),
])
def test_native_call_marker_cannot_alias_another_generation(line, generation, expected):
    assert call.parse_native_call_marker(line, generation) == expected


@pytest.mark.parametrize(("value", "expected"), [
    ("3", 3), ("000003", 3), ("9999999999", 9999999999),
    ("10000000000", 0), ("+3", 0), ("３", 0), ("3 extra", 0), ("", 0),
])
def test_adopted_ring_generation_retains_old_bounds(value, expected):
    assert ring.parse_adopted_generation("P128_RING_ADOPTED=" + value) == expected


def test_ring_batch_reset_and_conflict_preserve_original_parser():
    batch = []
    assert ring.collect_ring_line(batch, "V4_RING_SOURCE=00000610") is None
    assert ring.collect_ring_line(batch, "V4_RING_OBSERVED=true") is None
    assert batch == ["V4_RING_OBSERVED=true"]
    for line in [
        "V4_RING_DIRECTION=DEVICE_TO_CLIENT", "UNKNOWN=ignored",
        "V4_RING_KIND=CALL_INIT", "V4_RING_DOOR=entrance",
    ]:
        assert ring.collect_ring_line(batch, line) is None
    result = ring.collect_ring_line(batch, "V4_RING_SOURCE=00000643")
    assert result is batch
    assert ring.parse_v4_safe_ring(result).door == "entrance"
    assert "UNKNOWN=ignored" not in batch
    # Contradictory duplicate values are not silently resolved by the collector.
    conflict = batch[:-1] + ["V4_RING_DOOR=gate"]
    result = ring.collect_ring_line(conflict, "V4_RING_SOURCE=00000643")
    with pytest.raises(ring.RingObservationError, match="conflicting_marker"):
        ring.parse_v4_safe_ring(result)
