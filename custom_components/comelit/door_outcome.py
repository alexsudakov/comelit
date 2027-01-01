from __future__ import annotations

import re
from typing import NamedTuple

DOOR_ONE_SHOT_WRITE_COUNT = 5
CALL_TIME_DOOR_WRITE_COUNT = 1
CALL_TIME_DOOR_PATH = "CALL_TIME_SINGLE"
PREVIEW_TIME_DOOR_PATH = "PREVIEW_TIME_SINGLE"
_DOOR_SEQUENCE_SENT_STATES = frozenset({"ACKED", "UNKNOWN_OUTCOME"})


def door_one_shot_sequence_sent(
    *,
    state: object,
    write_count: object,
    existing_ctpp_reused: object,
    door_path: object = None,
    call_time_sequence_committed: object = None,
    preview_time_sequence_committed: object = None,
) -> bool:
    """Return whether one validated Door TX profile left HA locally.

    This is deliberately weaker than protocol acknowledgement and must never be
    used to assert a physical door effect.

    Standalone Door requires all five validated persistent-CTPP writes.
    Active-call Entrance Door uses the separately validated CALL_TIME_SINGLE
    profile: one frame on the existing call transaction, with proof that the
    saved call sequence was still current when TX completed.
    """
    if (
        not isinstance(state, str)
        or state not in _DOOR_SEQUENCE_SENT_STATES
        or not isinstance(write_count, int)
        or isinstance(write_count, bool)
        or existing_ctpp_reused is not True
    ):
        return False

    if door_path is None:
        return write_count == DOOR_ONE_SHOT_WRITE_COUNT

    if door_path == CALL_TIME_DOOR_PATH:
        return (
            write_count == CALL_TIME_DOOR_WRITE_COUNT
            and call_time_sequence_committed is True
        )
    if door_path == PREVIEW_TIME_DOOR_PATH:
        return (
            write_count == CALL_TIME_DOOR_WRITE_COUNT
            and preview_time_sequence_committed is True
        )

    return False


# Shared allowlists for the ordered reader and diagnostic log observer.
DOOR_STATES = frozenset({
    "ACKED", "REJECTED", "REJECTED_NOT_READY", "FAILED_SAFE", "UNKNOWN_OUTCOME",
})
DOOR_LOG_PATHS = frozenset({CALL_TIME_DOOR_PATH, PREVIEW_TIME_DOOR_PATH})
DOOR_LOG_STAGE_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,47}$")
_DOOR_BOOLEAN_DIAGNOSTICS = {
    "V4_DOOR_DOOR_SPECIFIC_ACK_PROVEN": "door_specific_ack_proven",
    "V4_DOOR_EXISTING_CTPP_REUSED": "existing_ctpp_reused",
    "CALL_TIME_DOOR_SEQUENCE_COMMITTED": "call_time_sequence_committed",
    "CALL_TIME_DOOR_STALE_GENERATION": "call_time_stale_generation",
    "PREVIEW_TIME_DOOR_SEQUENCE_COMMITTED": "preview_time_sequence_committed",
    "PREVIEW_TIME_DOOR_STALE_GENERATION": "preview_time_stale_generation",
}
_DOOR_NUMERIC_DIAGNOSTICS = {
    "V4_DOOR_REJECT_RESPONSE_WORD": "reject_response_word",
    "V4_DOOR_REQUESTED_CHANNEL_ID": "requested_channel_id",
    "V4_DOOR_RESPONSE_CHANNEL_ID": "response_channel_id",
    "V4_DOOR_WRITE_COUNT": "write_count",
    "V4_DOOR_CTPP_CHANNEL_ID": "ctpp_channel_id",
}


class DoorMarker(NamedTuple):
    kind: str
    key: str | None = None
    value: str | int | bool | None = None
    warning: str | None = None


def parse_native_door_marker(line: str) -> DoorMarker | None:
    """Parse only the reader's existing Door diagnostics/result vocabulary.

    Unknown and malformed diagnostics are consumed exactly as before, but
    never update the runtime's diagnostic state. This function has no side
    effects: the reader alone resolves the current operation's future.
    """
    key, separator, raw = line.partition("=")
    if not separator:
        return None
    if key == "V4_DOOR_REJECT_STAGE":
        if DOOR_LOG_STAGE_RE.fullmatch(raw):
            return DoorMarker("diagnostic", "reject_stage", raw)
        return DoorMarker("diagnostic", warning="reject_stage")
    if key == "V4_DOOR_PATH":
        if raw in DOOR_LOG_PATHS:
            return DoorMarker("diagnostic", "door_path", raw)
        return DoorMarker("diagnostic")
    if key in _DOOR_BOOLEAN_DIAGNOSTICS:
        value = raw.lower()
        if value not in {"true", "false"}:
            return DoorMarker("diagnostic", warning="malformed")
        return DoorMarker("diagnostic", _DOOR_BOOLEAN_DIAGNOSTICS[key], value == "true")
    if key in _DOOR_NUMERIC_DIAGNOSTICS:
        try:
            return DoorMarker("diagnostic", _DOOR_NUMERIC_DIAGNOSTICS[key], int(raw))
        except ValueError:
            return DoorMarker("diagnostic", warning="malformed")
    if key == "V4_DOOR_RESULT":
        return DoorMarker("result", value=raw if raw in DOOR_STATES else "UNKNOWN_OUTCOME")
    return None
