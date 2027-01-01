from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime
import logging
import os
from pathlib import Path
import platform
import re
import signal
from time import monotonic, monotonic_ns
from uuid import uuid4

from aiohttp import ClientSession
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .call_state import ComelitCallStateTracker, parse_native_call_marker
from .cloud import (
    ComelitCloudError,
    ComelitCloudHttpError,
    async_negotiate_p2p,
)
from .const import (
    DOOR_ENTRANCE,
    DOOR_GATE,
    EVENT_DOOR_OPERATION,
    EVENT_RING,
    SUPPORTED_DOORS,
)
from .door_outcome import (
    DOOR_LOG_PATHS as _DOOR_LOG_PATHS, DOOR_LOG_STAGE_RE as _DOOR_LOG_STAGE_RE,
    DOOR_STATES as _DOOR_STATES, door_one_shot_sequence_sent, parse_native_door_marker,
)
from .media_diagnostics import MediaCallDiagnostics
from .oauth import ComelitOAuthError, ComelitOAuthManager
from .ring_event import (
    RingObservationError, collect_ring_line, is_ring_marker,
    parse_adopted_generation, parse_v4_safe_ring,
)
from .ring_probe_log import RING_PROBE_OWNER_LISTENER, RingProbeDisclosure
from .ring_shadow import RingShadowController, RingShadowHook, SHADOW_OWNER_LISTENER
from .sdp import ComelitSdpError, transform_offer
from .ring_media import RingMediaCoordinator

_LOGGER = logging.getLogger(__name__)

_NATIVE_ROOT = Path(__file__).resolve().parent / "native"
_NATIVE_BINARY = _NATIVE_ROOT / "comelit-v4"
_NATIVE_LIB = _NATIVE_ROOT / "lib"
_HELPER_SECRETS = Path("/root/.config/comelit/secrets.env")
_RUN_DIR = Path("/run/comelit-p2p")
_OFFER_FILE = _RUN_DIR / "offer.sdp"
_REMOTE_FILE = _RUN_DIR / "remote.sdp"
_STOP_FILE = _RUN_DIR / "stop"
_DOOR_TARGET_FILE = _RUN_DIR / "door-target"

_DOOR_LOG_BOOLEAN_KEYS = frozenset(
    {
        "V4_DOOR_TARGET_VALID",
        "V4_DOOR_COMMAND_ACCEPTED",
        "V4_DOOR_EXISTING_CTPP_REUSED",
        "V4_DOOR_DOOR_SPECIFIC_ACK_PROVEN",
        "V4_DOOR_AUTOMATIC_RETRY_ALLOWED",
        "V4_DOOR_PHYSICAL_EFFECT_ASSERTED",
        "V4_CALL_TIME_DOOR_COMMAND_ACCEPTED",
        "V4_CALL_TIME_DOOR_QUEUED",
        "V4_CALL_TIME_DOOR_SENT",
        "CALL_TIME_DOOR_ACK_OBSERVED",
        "CALL_TIME_DOOR_STALE_GENERATION",
        "CALL_TIME_DOOR_SEQUENCE_COMMITTED",
        "V4_PREVIEW_TIME_DOOR_QUEUED",
        "V4_PREVIEW_TIME_DOOR_SENT",
        "V4_PREVIEW_TIME_DOOR_OVERLAP_REJECTED",
        "PREVIEW_TIME_DOOR_SEQUENCE_COMMITTED",
        "PREVIEW_TIME_DOOR_STALE_GENERATION",
    }
)
_DOOR_LOG_INTEGER_KEYS = frozenset(
    {
        "V4_DOOR_WRITE_COUNT",
        "V4_DOOR_OPERATION_WRITES_SENT",
        "V4_DOOR_REJECT_RESPONSE_WORD",
        "V4_CALL_TIME_DOOR_WRITE_COUNT",
        "CALL_GENERATION",
        "CALL_SEQUENCE_BEFORE",
        "CALL_SEQUENCE_AFTER",
    }
)
_DOOR_LOG_TARGETS = frozenset({"entrance", "gate"})
_NATIVE_ENV_PASSTHROUGH = frozenset({"HOME", "LANG", "LC_ALL", "TZ", "SSL_CERT_FILE", "SSL_CERT_DIR"})
_SUPPORTED_NATIVE_ARCHITECTURES = frozenset({"x86_64", "amd64"})
_CALL_STATE_TIMEOUT_SECONDS = 120.0
_PREVIEW_RECOVERY_COOLDOWN_SECONDS = 120.0
_PREVIEW_RECOVERY_RESULTS = frozenset({
    "ACCEPTED", "REFUSED_SCOPE", "REFUSED_BUSY", "REFUSED_PENDING", "REFUSED_TRANSPORT",
})
_PREVIEW_STEP_RE = re.compile(
    r"(INVITE|PEER_CAPS|PEER_ACK|RTPC_OPEN|RTPC_REPLY|MEDIA_OPEN) "
    r"([0-9]{1,6}) ([0-9]{1,6}) (NONE|QUEUED|FLUSHED) "
    r"(NONE|PREVIEW|CONTROL_ACK|OTHER) (NONE|ZERO|PARTIAL) "
    r"(NONE|INVITE_ACK|PEER_CAPS|LOCAL_CAPS_ACK|CONTROL|RTPC_OPEN_OK|RTPC_OPEN_REJECT|PEER_RELEASE) "
    r"([0-9]{1,3}) "
    r"(NONE|BAD_ENVELOPE|OTHER_SCOPE|ACK_MISMATCH|CAPABILITY_MISMATCH|RTPC_MISMATCH|"
    r"UNEXPECTED_SCOPED|CONTROL_MISMATCH|WRITE_PENDING) ([0-9]{1,3}) (-1|[0-9]{1,6})"
)
_DOOR_LOG_WRITE_RE = re.compile(
    r"^V4_DOOR_OPERATION_WRITE_([1-5])_SENT=(true|false)$"
)

_RING_PROBE_MARKER_KEYS = frozenset(
    {
        "V4_RING_PHASE",
        "V4_RING_PEER_CONNECTION",
        "V4_RING_BODY_32_35",
        "V4_RING_PARSE_STATUS",
    }
)
_RING_SHA_MARKER_KEYS = {"V4_RING_FRAME_SHA256", "V4_RING_RETRANSMIT_SHA256"}
_RING_SHA_MARKER_VALUE_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_HEX32_RE = re.compile(r"^[0-9A-Fa-f]{32}$")
_NATIVE_MARKER_KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]{2,63}$")
_NATIVE_MARKER_SAFE_VALUE_RE = re.compile(
    r"^(?:PASS|FAIL|true|false|READY|OPEN|CLOSED|UNKNOWN_OUTCOME|"
    r"REJECTED|REJECTED_NOT_READY|FAILED_SAFE|[0-9]{1,10})$"
)
_DIAGNOSTIC_MARKER_SAFE_VALUE_RE = re.compile(
    r"^(?:PASS|FAIL|true|false|[0-9]{1,20})$"
)
_NATIVE_MARKER_PREFIXES = (
    "ICE_",
    "REMOTE_SDP_",
    "PSEUDOTCP_",
    "SELECTED_PAIR_",
    "V4_",
    "P12_",
    "R37_",
    "R42_",
    "R54_",
    "R58_",
    "R64_",
    "R67_",
    "P116_",
    "VIDEO_",
    "AUDIO_",
    "LAST_",
    "RX_",
    "RTP_",
    "CTPP_TRACE_",
)
_P134_SCOPED_MARKERS = frozenset({
    "P128_ATTACHED_OWNER", "P128_ATTACHED_ACTIVE", "P128_ATTACHED_STOPPING",
    "P128_ATTACHED_TERMINAL", "P128_CALL_RELEASED", "P128_RING_ADOPTED",
    "P136_CALL_AUTO_DUE", "P136_ATTACHED_EXIT_SENT",
    "P136_ATTACHED_EXIT_ACK", "P136_ATTACHED_EXIT_UNCONFIRMED",
    "P134_PREVIEW_HANDOFF", "P134_ATTACHED_CALL_ENDED",
    "P134_ATTACHED_STOP_FLUSHED", "P134_ATTACHED_STOP_ACK",
    "P134_ATTACHED_CLOSE_CONFIRMED", "P134_ATTACHED_RELEASE_ACK_FLUSHED",
})
_P137_RELEASE_SUMMARY_RE = re.compile(
    r"rx:[0-9]{1,10} envelope:[0-9]{1,10} current:[0-9]{1,10} retired:[0-9]{1,10} "
    r"shape:[0-9]{1,10} cursor:[0-9]{1,10} window:[0-9]{1,10} accepted:[01] "
    r"opcode:(?:NONE|UNPARSED|RELEASE|OTHER) len:(?:NONE|TWO|THREE|OTHER) "
    r"flags:(?:NONE|DATA|FIN|DATA_FIN|OTHER) ambiguity:(?:NONE|CALL|ATTACHED) "
    r"reject:(?:NONE|DEMUX|ENVELOPE|PREVIEW|OPCODE|SYN|PAIR|GENERATION|SHAPE|"
    r"CALL_AMBIGUOUS|ATTACHED_AMBIGUOUS|DUPLICATE|ALREADY_SEEN|SEQUENCE|ACK_WINDOW) "
    r"ack:(?:NONE|QUEUED|FLUSHED|SENT) proof:[01] "
    r"close:(?:UNCONFIRMED|CONFIRMED|REJECTED) "
    r"cleanup:(?:NOT_CHECKED|UNRESERVED|NO_GUARD|NO_MARKER|STAT_FAILED|"
    r"MARKER_MISMATCH|UNLINK_FAILED|REMOVED)"
)
_P137_RELEASE_MARKERS = {
    **{
        f"P137_RELDIAG_{point}": _P137_RELEASE_SUMMARY_RE
        for point in ("CANDIDATE", "STOP", "ACCEPTED", "TERMINAL", "HARD_LIMIT", "ROTATION_LIMIT")
    },
    "P137_RELDIAG_ACK": re.compile(r"(?:QUEUED|FLUSHED|SENT)"),
    "P137_RELDIAG_CLOSE": re.compile(r"(?:CONFIRMED|REJECTED)"),
}
_NATIVE_MARKER_TAIL_LIMIT = 20
_NATIVE_PUBLIC_FAILURE_MARKER_LIMIT = 20
_NATIVE_MARKER_PROTECTED_LIMIT = 40
_NATIVE_MARKER_HIGH_RATE_DIAGNOSTIC_LIMIT = 24
_NATIVE_MARKER_CTPP_TRACE_LIMIT = 24
_NATIVE_MARKER_PROTECTED_PER_KEY_LIMIT = 3
_NATIVE_MARKER_CTPP_TRACE_FRAME_LIMIT = 4
_POST_STOP_NATIVE_EVIDENCE_WINDOW_SECONDS = 10.0
_NATIVE_STOP_FLUSH_SECONDS = 5.0
_NATIVE_STOP_TERMINATE_SECONDS = 3.0
_NATIVE_STOP_KILL_SECONDS = 5.0
_OBSERVABILITY_CANARY_EVENT_LIMIT_PER_KEY = 4
_OBSERVABILITY_CANARY_EVENT_LIMIT_PER_GENERATION = 96
_OBSERVABILITY_TERMINAL_MARKER_KEYS = frozenset(
    {
        "P116_NATIVE_EXIT_CODE",
        "P116_NATIVE_FAILURE_ID",
        "P116_NATIVE_FAILURE_PHASE",
        "P116_NATIVE_FAILURE_COUNT",
        "P116_NATIVE_EXIT_INTENTIONAL_STOP",
        "R58_STOP_CLOSED",
        "R58_STOP_FAILED",
        "R58_STOP_PHASE",
        "R58_STOP_FAILURE_STAGE",
        "R42_MEDIA_CHANNEL_CLOSED",
        "POST_CALL_TRANSPORT_STATE",
        "R61_NATIVE_EXIT_CONTEXT",
        "R61_NATIVE_EXIT_POST_STOP_CONTEXT",
        "R61_NATIVE_EXIT_CLASSIFICATION",
    }
)
_R67_VALUE_AWARE_DEDUP_LIMIT_PER_GENERATION = 8

# R57: bounded vocabularies for the native P116NativeFailureId /
# P116NativeFailurePhase enums (see
# safety-poc/research/media/v1/entrance_p116_r57_native_failure_attribution_transform.py),
# reused verbatim so these specific keys can survive sanitization without
# opening a general free-text hole for the P116_ prefix.
_P116_FAILURE_IDS = frozenset(
    {
        "NONE",
        "STARTUP",
        "ABSOLUTE_SESSION_TIMEOUT",
        "P12_STEP_TIMEOUT",
        "UAUT_OPEN_TIMEOUT",
        "RECV_PARSE",
        "PSEUDOTCP_RECV_TRANSPORT",
        "PSEUDOTCP_WRITABLE_TRANSPORT",
        "PSEUDOTCP_CLOSED",
        "PSEUDOTCP_WRITE_PACKET",
        "PSEUDOTCP_CLOCK_CLOSED",
        "PSEUDOTCP_NOTIFY_PACKET",
        "ICE_CONNECTIVITY",
        "ICE_GATHER",
        "SDP_FILE",
        "DOOR_WRITE",
        "DOOR_TIMER",
        "P80_RTP_FORWARD",
        "OTHER",
    }
)
_P116_FAILURE_PHASES = frozenset(
    {
        "STARTUP",
        "LISTENER_READY",
        "CALL_ADOPTION_LOCAL",
        "WAIT_PEER_CAPABILITIES",
        "PEER_ACK",
        "MEDIA_OPEN",
        "MEDIA_ACTIVE",
        "MEDIA_STOP",
        "GENERATION_END",
    }
)
# The only `kind` literal p116_emit_timeout_observability() is ever called
# with (the R56 TX-wait timeout callback). Bounded, not a general enum.
_P116_TIMEOUT_KINDS = frozenset({"R54_TX_WAIT_TIMEOUT"})
# P116_TIMEOUT_PHASE prints p116_failure_phase_name(), the same enum as
# P116_NATIVE_FAILURE_PHASE.
_R58_STOP_PHASES = frozenset(
    {
        "NONE",
        "REQUESTED",
        "WAIT_TX_SLOT",
        "ENQUEUED",
        "FLUSHED",
        "RTP_DISARMED",
        "DISPOSED",
        "CLOSED",
        "REMOTE_RELEASE",
        "FAILED",
    }
)
_R58_STOP_FAILURE_STAGES = frozenset(
    {
        "NONE",
        "SIGNAL",
        "STALE_CALL",
        "QUEUE",
        "WRITE",
        "FLUSH_TIMEOUT",
        "DISPOSE",
        "REMOTE_RACE",
        "OTHER",
    }
)
_R58_CLOSED_BOUNDARIES = frozenset({"LOCAL_DISPOSAL_AFTER_STOP_FLUSH"})
_R37_PROTOCOL_STOP_RESULTS = frozenset({"STOP_SENT", "NO_OP"})
_R37_BOUNDED_STOP_RESULTS = frozenset({"STOP_SENT", "REJECTED"})
_R54_TX_STATES = frozenset(
    {
        "IDLE",
        "NEED_INVITE_ACK",
        "WAIT_INVITE_ACK_FLUSH",
        "NEED_LOCAL_CAPABILITIES",
        "WAIT_LOCAL_CAPABILITIES_FLUSH",
        "NEED_LOCAL_ALERTING",
        "WAIT_LOCAL_ALERTING_FLUSH",
        "WAIT_PEER_CAPABILITIES",
        "NEED_PEER_DATA_ACK",
        "WAIT_PEER_DATA_ACK_FLUSH",
        "MEDIA_TRIGGER_READY",
        "TERMINAL_FAILURE",
    }
)
_R54_TX_SUBJECTS = frozenset(
    {
        "NONE",
        "INVITE_ACK",
        "LOCAL_CAPABILITIES",
        "LOCAL_ALERTING",
        "PEER_DATA_ACK",
        "MEDIA_OPEN",
        "MEDIA_STOP",
        "OTHER_EXISTING",
    }
)
_POST_CALL_TRANSPORT_STATES = frozenset(
    {
        "NONE",
        "MEDIA_CLOSED_CALL_OPEN",
        "MEDIA_CLOSED_REMOTE_RELEASE",
        "MEDIA_CLOSED_TEARDOWN_COMPLETE",
        "TRANSPORT_CLOSED",
        "UNKNOWN",
    }
)
_R61_NATIVE_EXIT_CONTEXTS = frozenset(
    {"COOPERATIVE_PAUSE_REQUESTED"}
)
_R61_NATIVE_EXIT_POST_STOP_CONTEXTS = frozenset(
    {
        "POST_STOP_R58_CLOSED",
        "POST_STOP_MEDIA_CHANNEL_CLOSED",
        "POST_STOP_R58_AND_MEDIA_CLOSED",
    }
)
_R61_NATIVE_EXIT_CLASSIFICATIONS = frozenset({"POST_STOP_NATIVE_FAILURE"})
_R67_ATTACHED_REFRESH_RESULTS = frozenset(
    {"NONE", "SENT", "BUSY_DEFERRED", "FAIL_CLOSED", "CANCELLED", "STOPPED"}
)
_CTPP_TRACE_DIRECTIONS = frozenset({"IN", "OUT"})
_RX_STALLED_STATES = frozenset({"true", "false"})
_OBSERVABILITY_PROTECTED_MARKER_KEYS = frozenset(
    {
        *_P137_RELEASE_MARKERS,
        "PSEUDOTCP_CLOSED_CALLBACK_ERROR",
        "P116_NATIVE_EXIT_CODE",
        "P116_NATIVE_FAILURE_ID",
        "P116_NATIVE_FAILURE_COUNT",
        "P116_NATIVE_EXIT_INTENTIONAL_STOP",
        "VIDEO_PACKET_COUNT_AT_REPEAT",
        "AUDIO_PACKET_COUNT_AT_REPEAT",
        "LAST_VIDEO_RTP_MONOTONIC_MS",
        "LAST_AUDIO_RTP_MONOTONIC_MS",
        "RX_STALLED",
        "RTP_STALL_SECONDS",
        "VIDEO_RX_STALLED",
        "VIDEO_RTP_STALL_SECONDS",
        "CTPP_TRACE_DIRECTION",
        "CTPP_TRACE_OPCODE",
        "CTPP_TRACE_TYPE",
        "CTPP_TRACE_CHANNEL",
        "CTPP_TRACE_LENGTH",
        "CTPP_TRACE_MONOTONIC_MS",
        "V4_RING_MONOTONIC_MS",
        "R61_NATIVE_EXIT_CONTEXT",
        "R61_NATIVE_EXIT_POST_STOP_CONTEXT",
        "R61_NATIVE_EXIT_CLASSIFICATION",
    }
)
_OBSERVABILITY_PROTECTED_LONG_NUMERIC_KEYS = frozenset(
    {
        "PSEUDOTCP_CLOSED_CALLBACK_ERROR",
        "VIDEO_PACKET_COUNT_AT_REPEAT",
        "AUDIO_PACKET_COUNT_AT_REPEAT",
        "LAST_VIDEO_RTP_MONOTONIC_MS",
        "LAST_AUDIO_RTP_MONOTONIC_MS",
        "RTP_STALL_SECONDS",
        "VIDEO_RTP_STALL_SECONDS",
        "CTPP_TRACE_OPCODE",
        "CTPP_TRACE_TYPE",
        "CTPP_TRACE_CHANNEL",
        "CTPP_TRACE_LENGTH",
        "CTPP_TRACE_MONOTONIC_MS",
        "V4_RING_MONOTONIC_MS",
    }
)
_HIGH_RATE_DIAGNOSTIC_MARKER_KEYS = frozenset(
    {
        "VIDEO_PACKET_COUNT_AT_REPEAT",
        "AUDIO_PACKET_COUNT_AT_REPEAT",
        "LAST_VIDEO_RTP_MONOTONIC_MS",
        "LAST_AUDIO_RTP_MONOTONIC_MS",
        "RX_STALLED",
        "RTP_STALL_SECONDS",
        "VIDEO_RX_STALLED",
        "VIDEO_RTP_STALL_SECONDS",
        "V4_RING_MONOTONIC_MS",
    }
)
_R67_ATTACHED_REFRESH_REASONS = frozenset(
    {
        "NONE",
        "precondition",
        "tx-busy",
        "overlap",
        "serialize",
        "queue",
        "transport",
        "timer",
        "stale-generation",
        "no-outstanding",
        "cancelled",
        "call-teardown",
        "attached-media-stop",
        "new-session",
        "attached-media-active",
        "unknown",
        "tx-complete",
    }
)
_R67_ATTACHED_REFRESH_OPCODES = frozenset({"0x0011"})
_R67_ATTACHED_REFRESH_FRAMES = frozenset({"MEDIAREQ26_OPEN", "EMPTY_DATA"})
_R67_ATTACHED_REFRESH_MARKERS = frozenset(
    {
        "R67_ATTACHED_REFRESH_SESSION_RESET",
        "R67_ATTACHED_REFRESH_SESSION_RESET_REASON",
        "R67_ATTACHED_REFRESH_CALL_GENERATION",
        "R67_ATTACHED_REFRESH_CHANNEL_GENERATION",
        "R67_ATTACHED_REFRESH_TIMER_ARMED",
        "R67_ATTACHED_REFRESH_TIMER_SOURCE_ID",
        "R67_ATTACHED_REFRESH_QUEUED",
        "R67_ATTACHED_REFRESH_QUEUED_COUNT",
        "R67_ATTACHED_REFRESH_SENT_COUNT",
        "R67_ATTACHED_REFRESH_FIRST_AGE_SECONDS",
        "R67_ATTACHED_REFRESH_LAST_AGE_SECONDS",
        "R67_ATTACHED_REFRESH_LAST_RESULT",
        "R67_ATTACHED_REFRESH_LAST_ERROR",
        "R67_ATTACHED_REFRESH_OUTSTANDING",
        "R67_ATTACHED_REFRESH_OPCODE",
        "R67_ATTACHED_REFRESH_FRAME",
        "R67_ATTACHED_REFRESH_TIMER_REMOVED",
        "R67_ATTACHED_REFRESH_TIMER_REMOVE_REASON",
        "R67_ATTACHED_REFRESH_CANCELLED",
        "R67_ATTACHED_REFRESH_CANCEL_REASON",
        "R67_ATTACHED_REFRESH_STALE_TIMER_IGNORED",
        "R67_ATTACHED_REFRESH_CANCELLED_COMPLETION_IGNORED",
        "R67_ATTACHED_REFRESH_STALE_GENERATION",
    }
)
_R67_VALUE_AWARE_DEDUP_KEYS = frozenset(
    {
        "R67_ATTACHED_REFRESH_QUEUED_COUNT",
        "R67_ATTACHED_REFRESH_SENT_COUNT",
        "R67_ATTACHED_REFRESH_FIRST_AGE_SECONDS",
        "R67_ATTACHED_REFRESH_LAST_AGE_SECONDS",
        "R67_ATTACHED_REFRESH_TIMER_SOURCE_ID",
    }
)
_P116_MARKER_VOCABULARIES: dict[str, frozenset[str]] = {
    "P116_NATIVE_FAILURE_ID": _P116_FAILURE_IDS,
    "P116_NATIVE_FAILURE_PHASE": _P116_FAILURE_PHASES,
    "P116_TIMEOUT_KIND": _P116_TIMEOUT_KINDS,
    "P116_TIMEOUT_PHASE": _P116_FAILURE_PHASES,
    "R37_PROTOCOL_STOP_RESULT": _R37_PROTOCOL_STOP_RESULTS,
    "R37_BOUNDED_STOP_RESULT": _R37_BOUNDED_STOP_RESULTS,
    "R54_TX_STATE": _R54_TX_STATES,
    "R54_TX_SUBJECT": _R54_TX_SUBJECTS,
    "R64_POST_CALL_TX_STATE": _R54_TX_STATES,
    "R64_TERMINAL_TX_STATE": _R54_TX_STATES,
    "R64_POST_CALL_TX_SUBJECT": _R54_TX_SUBJECTS,
    "R64_TERMINAL_TX_SUBJECT": _R54_TX_SUBJECTS,
    "R58_STOP_PHASE": _R58_STOP_PHASES,
    "R58_STOP_FAILURE_STAGE": _R58_STOP_FAILURE_STAGES,
    "R58_CLOSED_BOUNDARY": _R58_CLOSED_BOUNDARIES,
    "POST_CALL_TRANSPORT_STATE": _POST_CALL_TRANSPORT_STATES,
    "R61_NATIVE_EXIT_CONTEXT": _R61_NATIVE_EXIT_CONTEXTS,
    "R61_NATIVE_EXIT_POST_STOP_CONTEXT": _R61_NATIVE_EXIT_POST_STOP_CONTEXTS,
    "R61_NATIVE_EXIT_CLASSIFICATION": _R61_NATIVE_EXIT_CLASSIFICATIONS,
    "R67_ATTACHED_REFRESH_SESSION_RESET_REASON": _R67_ATTACHED_REFRESH_REASONS,
    "R67_ATTACHED_REFRESH_LAST_RESULT": _R67_ATTACHED_REFRESH_RESULTS,
    "R67_ATTACHED_REFRESH_LAST_ERROR": _R67_ATTACHED_REFRESH_REASONS,
    "R67_ATTACHED_REFRESH_OPCODE": _R67_ATTACHED_REFRESH_OPCODES,
    "R67_ATTACHED_REFRESH_FRAME": _R67_ATTACHED_REFRESH_FRAMES,
    "R67_ATTACHED_REFRESH_TIMER_REMOVE_REASON": _R67_ATTACHED_REFRESH_REASONS,
    "R67_ATTACHED_REFRESH_CANCEL_REASON": _R67_ATTACHED_REFRESH_REASONS,
    "CTPP_TRACE_DIRECTION": _CTPP_TRACE_DIRECTIONS,
    "RX_STALLED": _RX_STALLED_STATES,
}
_CALL_ADOPTION_FAILURE_STAGES = frozenset(
    {
        "NONE",
        "ACK_BUILD_FAILED",
        "ACK_WRITE_FAILED",
        "CAPABILITIES_BUILD_FAILED",
        "CAPABILITIES_WRITE_FAILED",
        "ALERTING_BUILD_FAILED",
        "ALERTING_WRITE_FAILED",
        "WAITING_PEER_CAPABILITIES",
        "PEER_CAPABILITIES_REJECTED",
        "MEDIA_TRIGGER_REJECTED",
        "TX_INVITE_ACK_FAILED",
        "TX_LOCAL_CAPABILITIES_FAILED",
        "TX_LOCAL_ALERTING_FAILED",
        "TX_PEER_ACK_FAILED",
        "TX_MEDIA_TRIGGER_FAILED",
        "TX_WAIT_TIMEOUT",
        "TX_GENERATION_REPLACED",
        "TX_LISTENER_TEARDOWN",
    }
)
_CANARY_OBSERVABILITY_MARKERS = {
    **{key: key for key in _P134_SCOPED_MARKERS},
    **{key: key for key in _P137_RELEASE_MARKERS},
    "R42_CALL_GENERATION": "CALL_INIT_SEEN",
    "R54_CALL_ADOPTION_STARTED": "CALL_ADOPTION_STARTED",
    "R54_INVITE_ACK_SENT": "INVITE_ACK_SENT",
    "R54_LOCAL_CAPABILITIES_SENT": "LOCAL_CAPABILITIES_SENT",
    "R54_LOCAL_CAPABILITY_WORD": "LOCAL_CAPABILITY_WORD",
    "R54_LOCAL_ALERTING_SENT": "LOCAL_ALERTING_SENT",
    "R54_WAITING_PEER_CAPABILITIES": "WAITING_PEER_CAPABILITIES",
    "R54_PEER_CAPABILITIES_SEEN": "PEER_CAPABILITIES_SEEN",
    "R54_PEER_CAPABILITY_WORD": "PEER_CAPABILITY_WORD",
    "R54_PEER_VIDEO_REQUESTED": "PEER_VIDEO_REQUESTED",
    "R54_PEER_DATA_ACK_ENQUEUED": "PEER_DATA_ACK_ENQUEUED",
    "R54_PEER_DATA_ACK_FLUSHED": "PEER_DATA_ACK_FLUSHED",
    "R54_PEER_DATA_ACK_SENT": "PEER_DATA_ACK_SENT",
    "R54_CALL_ADOPTION_FAILURE_STAGE": "CALL_ADOPTION_FAILURE_STAGE",
    "R42_MEDIAREQ26_OPEN_CHANNEL": "MEDIAREQ26_OPEN_SENT",
    "P80_VIDEO_RTP_FORWARDING": "RTP_RECEIVED",
    "R42_ATTACHED_MEDIA_STOP_SENT": "STOP_SENT",
    "R42_LISTENER_RTP_FORWARDING_ARMED": "CLEANUP_COMPLETE",
    "P116_NATIVE_EXIT_CODE": "NATIVE_EXIT_CODE",
    "P116_NATIVE_FAILURE_ID": "NATIVE_FAILURE_ID",
    "P116_NATIVE_FAILURE_PHASE": "NATIVE_FAILURE_PHASE",
    "P116_NATIVE_FAILURE_COUNT": "NATIVE_FAILURE_COUNT",
    "P116_NATIVE_EXIT_INTENTIONAL_STOP": "NATIVE_EXIT_INTENTIONAL_STOP",
    "PSEUDOTCP_CLOSED_CALLBACK_ERROR": "PSEUDOTCP_CLOSED_CALLBACK_ERROR",
    "VIDEO_PACKET_COUNT_AT_REPEAT": "VIDEO_PACKET_COUNT_AT_REPEAT",
    "AUDIO_PACKET_COUNT_AT_REPEAT": "AUDIO_PACKET_COUNT_AT_REPEAT",
    "LAST_VIDEO_RTP_MONOTONIC_MS": "LAST_VIDEO_RTP_MONOTONIC_MS",
    "LAST_AUDIO_RTP_MONOTONIC_MS": "LAST_AUDIO_RTP_MONOTONIC_MS",
    "RX_STALLED": "RX_STALLED",
    "RTP_STALL_SECONDS": "RTP_STALL_SECONDS",
    "VIDEO_RX_STALLED": "VIDEO_RX_STALLED",
    "VIDEO_RTP_STALL_SECONDS": "VIDEO_RTP_STALL_SECONDS",
    "CTPP_TRACE_DIRECTION": "CTPP_TRACE_DIRECTION",
    "CTPP_TRACE_OPCODE": "CTPP_TRACE_OPCODE",
    "CTPP_TRACE_TYPE": "CTPP_TRACE_TYPE",
    "CTPP_TRACE_CHANNEL": "CTPP_TRACE_CHANNEL",
    "CTPP_TRACE_LENGTH": "CTPP_TRACE_LENGTH",
    "CTPP_TRACE_MONOTONIC_MS": "CTPP_TRACE_MONOTONIC_MS",
    "V4_RING_MONOTONIC_MS": "V4_RING_MONOTONIC_MS",
    "P116_TIMEOUT_KIND": "TIMEOUT_KIND",
    "P116_TIMEOUT_PHASE": "TIMEOUT_PHASE",
    "R37_REMOTE_RELEASE_OBSERVED": "REMOTE_RELEASE_OBSERVED",
    "R37_CAPABILITY_CLEARED_OBSERVED": "CAPABILITY_CLEARED_OBSERVED",
    "R54_TX_STATE": "TX_STATE_AT_EXIT",
    "R54_TX_SUBJECT": "TX_SUBJECT_AT_EXIT",
    "R58_STOP_CLOSED": "STOP_CLOSED",
    "R58_STOP_FAILED": "STOP_FAILED",
    "R42_MEDIA_CHANNEL_CLOSED": "CHANNEL_CLOSED",
    "R58_STOP_PHASE": "STOP_PHASE",
    "POST_CALL_TRANSPORT_STATE": "POST_CALL_TRANSPORT_STATE",
    "R61_NATIVE_EXIT_CONTEXT": "NATIVE_EXIT_CONTEXT",
    "R61_NATIVE_EXIT_POST_STOP_CONTEXT": "NATIVE_EXIT_POST_STOP_CONTEXT",
    "R61_NATIVE_EXIT_CLASSIFICATION": "NATIVE_EXIT_CLASSIFICATION",
    "PSEUDOTCP_CLOSED_BEFORE_OPEN": "PSEUDOTCP_CLOSED_BEFORE_OPEN",
    "PSEUDOTCP_CLOSED_AFTER_OPEN": "PSEUDOTCP_CLOSED_AFTER_OPEN",
    "R64_POST_CALL_REMOTE_RELEASE_OBSERVED": "POST_CALL_REMOTE_RELEASE_OBSERVED",
    "R64_POST_CALL_CAPABILITY_CLEARED_OBSERVED": "POST_CALL_CAPABILITY_CLEARED_OBSERVED",
    "R64_POST_CALL_TX_STATE": "POST_CALL_TX_STATE",
    "R64_POST_CALL_TX_SUBJECT": "POST_CALL_TX_SUBJECT",
    "R64_POST_CALL_TX_PENDING": "POST_CALL_TX_PENDING",
    "R64_POST_CALL_CALL_READY": "POST_CALL_CALL_READY",
    "R64_POST_CALL_PSEUDOTCP_OPEN": "POST_CALL_PSEUDOTCP_OPEN",
    "R64_POST_CALL_SNAPSHOT": "POST_CALL_SNAPSHOT",
    "R64_TERMINAL_REMOTE_RELEASE_OBSERVED": "TERMINAL_REMOTE_RELEASE_OBSERVED",
    "R64_TERMINAL_CAPABILITY_CLEARED_OBSERVED": "TERMINAL_CAPABILITY_CLEARED_OBSERVED",
    "R64_TERMINAL_TX_STATE": "TERMINAL_TX_STATE",
    "R64_TERMINAL_TX_SUBJECT": "TERMINAL_TX_SUBJECT",
    "R64_TERMINAL_TX_PENDING": "TERMINAL_TX_PENDING",
    "R64_TERMINAL_CALL_READY": "TERMINAL_CALL_READY",
    "R64_TERMINAL_PSEUDOTCP_OPEN": "TERMINAL_PSEUDOTCP_OPEN",
    "R64_TERMINAL_SNAPSHOT": "TERMINAL_SNAPSHOT",
    "R67_ATTACHED_REFRESH_SESSION_RESET": "R67_ATTACHED_REFRESH_SESSION_RESET",
    "R67_ATTACHED_REFRESH_SESSION_RESET_REASON": "R67_ATTACHED_REFRESH_SESSION_RESET_REASON",
    "R67_ATTACHED_REFRESH_CALL_GENERATION": "R67_ATTACHED_REFRESH_CALL_GENERATION",
    "R67_ATTACHED_REFRESH_CHANNEL_GENERATION": "R67_ATTACHED_REFRESH_CHANNEL_GENERATION",
    "R67_ATTACHED_REFRESH_TIMER_ARMED": "R67_ATTACHED_REFRESH_TIMER_ARMED",
    "R67_ATTACHED_REFRESH_TIMER_SOURCE_ID": "R67_ATTACHED_REFRESH_TIMER_SOURCE_ID",
    "R67_ATTACHED_REFRESH_QUEUED": "R67_ATTACHED_REFRESH_QUEUED",
    "R67_ATTACHED_REFRESH_QUEUED_COUNT": "R67_ATTACHED_REFRESH_QUEUED_COUNT",
    "R67_ATTACHED_REFRESH_SENT_COUNT": "R67_ATTACHED_REFRESH_SENT_COUNT",
    "R67_ATTACHED_REFRESH_FIRST_AGE_SECONDS": "R67_ATTACHED_REFRESH_FIRST_AGE_SECONDS",
    "R67_ATTACHED_REFRESH_LAST_AGE_SECONDS": "R67_ATTACHED_REFRESH_LAST_AGE_SECONDS",
    "R67_ATTACHED_REFRESH_LAST_RESULT": "R67_ATTACHED_REFRESH_LAST_RESULT",
    "R67_ATTACHED_REFRESH_LAST_ERROR": "R67_ATTACHED_REFRESH_LAST_ERROR",
    "R67_ATTACHED_REFRESH_OUTSTANDING": "R67_ATTACHED_REFRESH_OUTSTANDING",
    "R67_ATTACHED_REFRESH_OPCODE": "R67_ATTACHED_REFRESH_OPCODE",
    "R67_ATTACHED_REFRESH_FRAME": "R67_ATTACHED_REFRESH_FRAME",
    "R67_ATTACHED_REFRESH_TIMER_REMOVED": "R67_ATTACHED_REFRESH_TIMER_REMOVED",
    "R67_ATTACHED_REFRESH_TIMER_REMOVE_REASON": "R67_ATTACHED_REFRESH_TIMER_REMOVE_REASON",
    "R67_ATTACHED_REFRESH_CANCELLED": "R67_ATTACHED_REFRESH_CANCELLED",
    "R67_ATTACHED_REFRESH_CANCEL_REASON": "R67_ATTACHED_REFRESH_CANCEL_REASON",
    "R67_ATTACHED_REFRESH_STALE_TIMER_IGNORED": "R67_ATTACHED_REFRESH_STALE_TIMER_IGNORED",
    "R67_ATTACHED_REFRESH_CANCELLED_COMPLETION_IGNORED": "R67_ATTACHED_REFRESH_CANCELLED_COMPLETION_IGNORED",
    "R67_ATTACHED_REFRESH_STALE_GENERATION": "R67_ATTACHED_REFRESH_STALE_GENERATION",
}
_H264_CANARY_MARKERS = frozenset(
    {
        "P116_VIDEO_SPS_COUNT",
        "P116_VIDEO_PPS_COUNT",
        "P116_VIDEO_SINGLE_NAL_COUNT",
        "P116_VIDEO_FUA_COUNT",
    }
)


def _bounded_chronological_markers(
    markers: list[str],
    limit: int,
    is_protected: Callable[[str], bool],
) -> list[str]:
    """Bound a marker snapshot to ``limit`` entries in chronological order.

    Markers whose key ``is_protected`` are kept in preference to other
    markers (newest first within each group), so a full tail of fresher
    markers cannot cut the retained protected copies; survivors keep their
    original relative order.
    """
    if len(markers) <= limit:
        return list(markers)
    protected = [
        index
        for index, marker in enumerate(markers)
        if is_protected(marker.partition("=")[0])
    ]
    keep = set(protected[-limit:]) if limit > 0 else set()
    remaining = limit - len(keep)
    if remaining > 0:
        others = [index for index in range(len(markers)) if index not in keep]
        keep.update(others[-remaining:])
    return [markers[index] for index in sorted(keep)]


class ComelitRingRuntimeError(RuntimeError):
    """Direct incoming-ring runtime cannot complete safely."""


def _prepare_helper_secret(vip_token: str) -> None:
    if not _HEX32_RE.fullmatch(vip_token):
        raise ComelitRingRuntimeError("vip_token_shape_invalid")

    _HELPER_SECRETS.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(_HELPER_SECRETS.parent, 0o700)

    tmp = _HELPER_SECRETS.with_suffix(".tmp")
    old_umask = os.umask(0o077)
    try:
        tmp.write_text(f"COMELIT_VIP_TOKEN={vip_token}\n", encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, _HELPER_SECRETS)
    finally:
        os.umask(old_umask)
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass


def _remove_helper_secret() -> None:
    try:
        _HELPER_SECRETS.unlink()
    except FileNotFoundError:
        pass


def _read_offer() -> bytes:
    return _OFFER_FILE.read_bytes()


def _write_remote(remote: str) -> None:
    _RUN_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = _REMOTE_FILE.with_suffix(".tmp")
    old_umask = os.umask(0o077)
    try:
        tmp.write_text(remote, encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, _REMOTE_FILE)
    finally:
        os.umask(old_umask)
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass


def _touch_stop() -> None:
    _RUN_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    _STOP_FILE.touch(mode=0o600, exist_ok=True)


def _write_door_target(door: str, preview_generation: int | None = None) -> None:
    if door not in {DOOR_ENTRANCE, DOOR_GATE}:
        raise ComelitRingRuntimeError("unsupported_door")
    target = door
    if preview_generation is not None:
        if (
            door != DOOR_ENTRANCE or type(preview_generation) is not int
            or not 0 < preview_generation <= 0xFFFFFFFFFFFFFFFF
        ):
            raise ComelitRingRuntimeError("invalid_door_preview_scope")
        target = f"entrance-preview:{preview_generation}"

    _RUN_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = _DOOR_TARGET_FILE.with_suffix(".tmp")
    old_umask = os.umask(0o077)
    try:
        tmp.write_text(f"{target}\n", encoding="ascii")
        os.chmod(tmp, 0o600)
        os.replace(tmp, _DOOR_TARGET_FILE)
    finally:
        os.umask(old_umask)
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass


def _remove_door_target() -> None:
    try:
        _DOOR_TARGET_FILE.unlink()
    except FileNotFoundError:
        pass


def _native_child_env() -> dict[str, str]:
    env = {
        "LD_LIBRARY_PATH": str(_NATIVE_LIB),
        "PATH": os.environ.get(
            "PATH",
            "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
        ),
    }
    for key in _NATIVE_ENV_PASSTHROUGH:
        value = os.environ.get(key)
        if value:
            env[key] = value
    return env


def _native_gate() -> None:
    if platform.machine().lower() not in _SUPPORTED_NATIVE_ARCHITECTURES:
        raise ComelitRingRuntimeError("unsupported_native_architecture")
    if not _NATIVE_BINARY.is_file():
        raise ComelitRingRuntimeError("native_binary_missing")
    # The previous packaged helper autonomously opens RTPC without the P128
    # reservation file. Refuse to spawn it against this ownership contract.
    native = _NATIVE_BINARY.read_bytes()
    if b"P128_CALL_RELEASED=%u" not in native or b"P135_RESERVATION_RECOVERY=%s" not in native:
        raise ComelitRingRuntimeError("unified_native_build_required")
    if not _NATIVE_LIB.is_dir():
        raise ComelitRingRuntimeError("native_library_dir_missing")
    if not os.access(_NATIVE_BINARY, os.X_OK):
        try:
            os.chmod(_NATIVE_BINARY, 0o700)
        except OSError as exc:
            raise ComelitRingRuntimeError("native_binary_chmod_failed") from exc
    if not os.access(_NATIVE_BINARY, os.X_OK):
        raise ComelitRingRuntimeError("native_binary_not_executable")


# PCM16 little endian at 8 kHz on WebSocket, PCMA on the native pipe.
_AUDIO_SAMPLES = 160
_AUDIO_NATIVE_REASONS = frozenset({
    "answer_failed", "bound", "existing", "flushed", "ice_lost", "media_ended",
    "no_frames", "not_current", "open_failed", "open_timeout", "peer_binding_changed",
    "peer_rejected", "peer_stop", "send_failed", "started", "sending", "transport_error",
})


def _audio_counter(value: str) -> bool:
    return 0 < len(value) <= 10 and value.isascii() and value.isdecimal()


def _pcma_decode(code: int) -> int:
    code ^= 0x55
    segment = (code >> 4) & 7
    value = ((code & 15) << 4) + (8 if segment == 0 else 0x108)
    if segment > 1:
        value <<= segment - 1
    return value if code & 0x80 else -value


_PCMA_PCM = tuple(_pcma_decode(code).to_bytes(2, "little", signed=True) for code in range(256))


def _pcma_encode(sample: int) -> int:
    mask = 0xD5 if sample >= 0 else 0x55
    magnitude = sample if sample >= 0 else -sample - 1
    segment = max(0, magnitude.bit_length() - 8)
    return ((segment << 4) | ((magnitude >> max(4, segment + 3)) & 15)) ^ mask


class NativeMediaReservation:
    def __init__(
        self,
        process: asyncio.subprocess.Process,
        generation: int,
        progress: Callable[[str], None] | None = None,
    ) -> None:
        self.process = process
        self.generation = generation
        self.progress = progress
        self.terminal_notify: Callable[[], None] | None = None
        self.opened = asyncio.Event()
        self.finished = asyncio.Event()
        self.inactive = asyncio.Event()
        # Only the existing exact-generation remote-release path sets idle.
        self.call_ended = asyncio.Event()
        self.media_stop_done = asyncio.Event()
        self.media_close_confirmed = False
        self.ready = False
        self.stopping = False
        self.released = False
        self.terminal_cause: str | None = None
        self.preview_preopen_deadline = False
        self.preview_step_diagnostic = False
        self.preview_recovery_requested = False
        self.preview_recovery_result: str | None = None
        # Diagnostic provenance for this reservation, never admission proof.
        self.call_handoff = False
        # A distinct, explicit user operation; never retry an uncertain write.
        self.app_exit_requested = False
        self.answer_requested = False
        self.call_phase = "ringing"
        self.audio_scope: str | None = None
        self.audio_command: Callable[[str, str], bool] | None = None
        self.audio_rx: str | None = None
        self.audio_tx_revision: int | None = None
        self.audio_native_revision = 0
        self.audio_rx_packets = 0
        self.audio_ipc_rx_frames = 0
        # Scoped to one synchronous RX callback; not sent to browser clients.
        self.audio_frame_rtp_timestamp: int | None = None
        self.audio_tx_packets = 0
        self.audio_mic_enabled = False
        self.audio_mic: object | None = None
        self.audio_listeners: set[Callable[[bytes | None], None]] = set()
        self._audio_needs_flush = False

    def audio_listen(self) -> bool:
        if self.audio_command is None:
            return False
        if self.audio_rx is not None:
            return self.audio_rx != "unavailable"
        if not self.audio_command("r", ""):
            return False
        self.audio_rx = "pending"
        _LOGGER.info("Comelit audio scope=%s native_rx=pending", self.audio_scope)
        return True

    def audio_notify(self, frame: bytes | None = None) -> None:
        for notify in self.audio_listeners:
            notify(frame)

    def audio_claim_mic(self, client: object) -> str:
        if (
            not self.ready or self.app_exit_requested or self.audio_tx_revision is None
            or (self.audio_scope and self.audio_scope.startswith("a") and self.call_phase != "in_call")
        ):
            return "unavailable"
        if self.audio_mic is not None and self.audio_mic is not client:
            return "busy"
        self.audio_mic = client
        self.audio_mic_enabled = True
        return "ready"

    def audio_unmute_mic(self, client: object) -> bool:
        if self.audio_mic is not client:
            return False
        return self.audio_claim_mic(client) == "ready"

    def audio_release_mic(self, client: object, *, mute: bool = False) -> None:
        if self.audio_mic is client:
            self.audio_mic_enabled = False
            if not mute:
                self.audio_mic = None
            if self._audio_needs_flush and self.audio_command is not None:
                self._audio_needs_flush = False
                self.audio_command("m", "")

    def audio_frame(self, client: object, pcm: bytes) -> bool:
        command = self.audio_command
        revision = self.audio_tx_revision
        if (
            client is not self.audio_mic or not self.audio_mic_enabled
            or not self.ready or self.app_exit_requested or revision is None or command is None
            or len(pcm) != 2 * _AUDIO_SAMPLES
        ):
            return False
        # A browser can complete frames on consecutive capture callbacks.
        # The native FIFO owns pacing and drops only expired or excess frames.
        now = monotonic_ns() // 1000
        frame = bytes(
            _pcma_encode(int.from_bytes(pcm[i:i + 2], "little", signed=True))
            for i in range(0, len(pcm), 2)
        )
        accepted = command("t", f" {revision} {now + 60_000} {frame.hex()}")
        self._audio_needs_flush |= accepted
        return accepted

    def revoke_readiness(self) -> None:
        if self.audio_mic is not None:
            self.audio_release_mic(self.audio_mic)
        self.stopping = True
        self.ready = False
        self.audio_tx_revision = None
        self.audio_rx = "unavailable"
        if self.audio_scope is not None and not self.inactive.is_set():
            _LOGGER.info(
                "Comelit audio scope=%s backend=owner_inactive ipc_rx_frames=%d",
                self.audio_scope, self.audio_ipc_rx_frames,
            )
        self.audio_notify()
        self.opened.set()
        self.inactive.set()

    def set_audio_call_phase(self, phase: str) -> None:
        self.call_phase = phase
        if phase != "in_call":
            if self.audio_mic is not None:
                self.audio_release_mic(self.audio_mic)
            self.audio_tx_revision = None
        self.audio_notify()

    def finish(self, *, released: bool) -> None:
        self.revoke_readiness()
        self.released = released
        self.progress = None
        self.finished.set()
        self.media_stop_done.set()
        notify, self.terminal_notify = self.terminal_notify, None
        if notify is not None:
            notify()


class ComelitRingRuntime:
    """Direct-HA incoming-ring listener runtime.

    The persistent helper keeps one registered Comelit session for up to
    3300 seconds and may emit multiple CALL_INIT events during that session.
    Automatic reconnect is handled separately by the runtime supervisor.
    """

    def __init__(
        self,
        hass: HomeAssistant,
        session: ClientSession,
        *,
        entry: ConfigEntry,
        device_uuid: str,
        vip_token: str,
        oauth: ComelitOAuthManager,
        ring_shadow: RingShadowController | None = None,
    ) -> None:
        self._hass = hass
        self._entry = entry
        self._session = session
        self._device_uuid = device_uuid
        self._vip_token = vip_token
        self._oauth = oauth
        self._task: asyncio.Task[None] | None = None
        self._process: asyncio.subprocess.Process | None = None
        # True once a native stop could not be confirmed.  The process handle
        # is then retained on purpose: it is the only proof of the still
        # possible owner and prevents a second helper from being admitted.
        self._stop_unconfirmed = False
        self._offer_ready = asyncio.Event()
        self._listener_ready = asyncio.Event()
        self._preview_control_process: asyncio.subprocess.Process | None = None
        self._preview_admission_proof: tuple[asyncio.subprocess.Process, str] | None = None
        self._preview_generation = 0
        self._preview_recovery_last_attempt: float | None = None
        self._preview_owner: NativeMediaReservation | None = None
        self._attached_owner: NativeMediaReservation | None = None
        self._attached_media_busy = asyncio.Event()
        self._attached_media_open = asyncio.Event()
        # Set when a confirmed remote release ends a live call; used only to
        # explain the end of the attached viewer session.
        self._attached_call_handoff = False
        self._attached_media_closed = asyncio.Event()
        self._ring_lines: list[str] = []
        self._last_ring_event: dict[str, str] | None = None
        self._last_error: str | None = None
        self._stopping = False
        self._door_lock = asyncio.Lock()
        self._door_result_future: asyncio.Future[str] | None = None
        self._last_door_result: dict[str, object] | None = None
        self._door_diagnostic: dict[str, object] = {}
        self._native_marker_tail: list[str] = []
        self._native_marker_protected_tail: list[str] = []
        self._native_marker_high_rate_tail: list[str] = []
        self._native_marker_ctpp_trace_tail: list[str] = []
        self._native_marker_ctpp_trace_frames: list[list[str]] = []
        self._native_marker_call_generation: int | None = None
        self._native_marker_generation_tail: list[tuple[str, float]] = []
        self._canary_log_generation: int | None = None
        self._canary_log_seen: set[str] = set()
        self._canary_log_value_emissions: dict[str, int] = {}
        self._canary_video_packet_count: int | None = None
        self._canary_video_rx_stalled = False
        self._post_call_transport_flags: dict[str, bool] = {}
        self._post_call_transport_emitted = False
        self._post_call_transport_emitted_state: str | None = None
        self._r64_post_call_snapshot: dict[str, object] = {}
        self._r64_terminal_snapshot: dict[str, object] = {}
        self._r64_pseudotcp_closed_before_open = False
        self._r64_pseudotcp_closed_after_open = False
        self._last_native_exit_code: int | None = None
        self._last_native_failure_markers: list[str] = []
        self._last_attached_stop_failure_stage: str | None = None
        self._terminal_native_failure_observed = False
        self._cooperative_pause_requested = False
        self._cooperative_pause_preceded_failure = False
        self._ring_media: RingMediaCoordinator | None = None
        self._synthetic_ring_media: RingMediaCoordinator | None = None
        self._media_diagnostics = MediaCallDiagnostics()
        self._status_listeners: set[Callable[[], None]] = set()
        self._call_state = ComelitCallStateTracker()
        # Exact child that emitted the unresolved attributed call. Retain
        # through reconnect/stop; never infer a remote terminal from exit.
        self._call_transport_process: asyncio.subprocess.Process | None = None
        self._call_auto_due: tuple[asyncio.subprocess.Process, int] | None = None
        self._call_auto_dispatched = False
        self._call_auto_deferred: Callable[[NativeMediaReservation], bool] | None = None
        self._call_state_timeout_task: asyncio.Task[None] | None = None
        self._shadow_hook = RingShadowHook(ring_shadow, SHADOW_OWNER_LISTENER)
        self._ring_probe_disclosure = RingProbeDisclosure(RING_PROBE_OWNER_LISTENER)

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    @property
    def listener_ready(self) -> bool:
        return self._listener_ready.is_set()

    @property
    def attached_media_busy(self) -> bool:
        event = getattr(self, "_attached_media_busy", None)
        return event is not None and event.is_set()

    @property
    def attached_call_handoff(self) -> bool:
        """Whether a confirmed release ended a live call for the attached viewer."""
        return bool(getattr(self, "_attached_call_handoff", False))

    @property
    def attached_media_open(self) -> bool:
        event = getattr(self, "_attached_media_open", None)
        return event is not None and event.is_set()

    @property
    def ring_observed(self) -> bool:
        return self._last_ring_event is not None

    @property
    def last_door_result(self) -> dict[str, object] | None:
        return dict(self._last_door_result) if self._last_door_result else None

    def async_add_status_listener(self, callback: Callable[[], None]) -> Callable[[], None]:
        """Register an in-process runtime status listener and return its remover."""
        listeners = getattr(self, "_status_listeners", None)
        if listeners is None:
            listeners = set()
            self._status_listeners = listeners
        listeners.add(callback)

        def remove() -> None:
            listeners.discard(callback)

        return remove

    def _notify_status(self) -> None:
        for callback in tuple(getattr(self, "_status_listeners", ())):
            callback()

    def _call_state_tracker(self) -> ComelitCallStateTracker:
        tracker = getattr(self, "_call_state", None)
        if tracker is None:
            tracker = ComelitCallStateTracker()
            self._call_state = tracker
        return tracker

    def _cancel_call_state_timeout(self) -> None:
        task = getattr(self, "_call_state_timeout_task", None)
        if task is not None and not task.done():
            task.cancel()
        self._call_state_timeout_task = None

    def _schedule_call_state_timeout(self, event_id: str) -> None:
        self._cancel_call_state_timeout()
        self._call_state_timeout_task = self._entry.async_create_background_task(
            self._hass,
            self._async_expire_call_state(event_id),
            "comelit call-state watchdog",
        )

    async def _async_expire_call_state(self, event_id: str) -> None:
        current = asyncio.current_task()
        try:
            await asyncio.sleep(_CALL_STATE_TIMEOUT_SECONDS)
            tracker = self._call_state_tracker()
            snapshot = tracker.snapshot()
            if snapshot.event_id != event_id or not tracker.active:
                return
            # A local observation deadline is neither a call terminal nor
            # evidence of transport failure. Keep the active call and media
            # ownership unchanged until an attributed lifecycle event.
            shadow_hook = getattr(self, "_shadow_hook", None)
            if shadow_hook is not None:
                shadow_hook.note_watchdog_boundary_crossed()
            _LOGGER.warning(
                "Comelit call-state watchdog reached %ss; "
                "remote release was not observed; call state unchanged",
                int(_CALL_STATE_TIMEOUT_SECONDS),
            )
        except asyncio.CancelledError:
            return
        finally:
            if getattr(self, "_call_state_timeout_task", None) is current:
                self._call_state_timeout_task = None

    def call_status(self) -> dict[str, object]:
        """Return bounded user-facing call state reconstructed from runtime evidence."""
        snapshot = self._call_state_tracker().snapshot()
        return {
            "state": snapshot.state,
            "panel": snapshot.panel,
            "event_id": snapshot.event_id,
            "started_at": snapshot.started_at,
            "media_attached": self.attached_media_open,
            "conversation_active": snapshot.conversation_active,
            "last_error": snapshot.last_error,
            "state_timeout_seconds": int(_CALL_STATE_TIMEOUT_SECONDS),
        }

    def status(self) -> dict[str, object]:
        event = self._last_ring_event or {}
        r64_post_call_snapshot = getattr(self, "_r64_post_call_snapshot", {})
        r64_terminal_snapshot = getattr(self, "_r64_terminal_snapshot", {})
        r64_closed_before_open = getattr(
            self, "_r64_pseudotcp_closed_before_open", False
        )
        r64_closed_after_open = getattr(
            self, "_r64_pseudotcp_closed_after_open", False
        )
        native_exit_context = None
        native_exit_post_stop_context = None
        native_exit_classification = None
        for marker in self._public_native_failure_markers():
            if marker.startswith("R61_NATIVE_EXIT_CONTEXT="):
                native_exit_context = marker.split("=", 1)[1]
            elif marker.startswith("R61_NATIVE_EXIT_POST_STOP_CONTEXT="):
                native_exit_post_stop_context = marker.split("=", 1)[1]
            elif marker.startswith("R61_NATIVE_EXIT_CLASSIFICATION="):
                native_exit_classification = marker.split("=", 1)[1]
        if native_exit_classification is None and self._last_native_exit_code:
            native_exit_classification = "NATIVE_FAILURE"
        return {
            "running": self.running,
            "listener_ready": self.listener_ready,
            "attached_media_busy": self.attached_media_busy,
            "attached_media_open": self.attached_media_open,
            "ring_observed": self.ring_observed,
            "call_state": self.call_status(),
            "ring_door": event.get("door"),
            "ring_source": event.get("source"),
            "ring_kind": event.get("kind"),
            "ring_direction": event.get("direction"),
            "event_id": event.get("event_id"),
            "timestamp": event.get("timestamp"),
            "last_error": self._last_error,
            "last_native_exit_code": self._last_native_exit_code,
            "last_native_failure_markers": self._public_native_failure_markers(),
            "native_exit_context": native_exit_context,
            "native_exit_post_stop_context": native_exit_post_stop_context,
            "native_exit_classification": native_exit_classification,
            "last_attached_stop_failure_stage": (
                getattr(self, "_last_attached_stop_failure_stage", None)
            ),
            "post_call_observability": {
                "transport_state": self._derive_post_call_transport_state(),
                "snapshot": dict(r64_post_call_snapshot),
                "terminal_snapshot": dict(r64_terminal_snapshot),
                "pseudotcp_closed_before_open": r64_closed_before_open,
                "pseudotcp_closed_after_open": r64_closed_after_open,
            },
            "door_last_operation_id": (self._last_door_result or {}).get("operation_id"),
            "door_last_state": (self._last_door_result or {}).get("state"),
            "ring_media": (
                self._ring_media.status() if self._ring_media is not None else None
            ),
            "media_diagnostics": self._media_diagnostics.snapshot(),
        }

    def set_ring_media_coordinator(
        self,
        coordinator: RingMediaCoordinator | None,
    ) -> None:
        self._ring_media = coordinator
        self._bind_attach_failure_recorder(coordinator)

    def set_synthetic_ring_media_coordinator(
        self,
        coordinator: RingMediaCoordinator | None,
    ) -> None:
        self._synthetic_ring_media = coordinator
        self._bind_attach_failure_recorder(coordinator)

    def _bind_attach_failure_recorder(
        self,
        coordinator: RingMediaCoordinator | None,
    ) -> None:
        """Bind the ring-media coordinator's attach-failure recorder.

        Only the bounded diagnostics setter is handed over; the coordinator
        keeps owning its own failure handling, and a coordinator object
        without the hook (older build, test double) is left untouched.
        """
        binder = getattr(coordinator, "set_attach_failure_recorder", None)
        if binder is not None:
            binder(self._media_diagnostics.set_attach_failure_reason)

    def _ring_media_for_event(
        self,
        event: dict[str, object],
    ) -> RingMediaCoordinator | None:
        synthetic = getattr(self, "_synthetic_ring_media", None)
        if event.get("synthetic") is True and synthetic is not None:
            return synthetic
        return self._ring_media

    async def _async_start_ring_media(
        self, event: dict[str, object], owner: NativeMediaReservation
    ) -> None:
        if owner is not self.attached_media_owner or owner.stopping or owner.finished.is_set():
            return
        coordinator = self._ring_media_for_event(event)
        try:
            if coordinator is not None and await coordinator.async_start_for_ring(event, owner=owner):
                return
        except asyncio.CancelledError:
            self.request_attached_stop(owner)
            raise
        except Exception:
            _LOGGER.exception("Failed to schedule Comelit ring media lifecycle")
        self.request_attached_stop(owner)

    async def _async_emit_ring_event(
        self,
        event: dict[str, object],
        *,
        require_media_start: bool = False,
    ) -> dict[str, object]:
        if "event_id" not in event:
            event["event_id"] = str(uuid4())
        if "timestamp" not in event:
            event["timestamp"] = datetime.now(UTC).isoformat()

        if event.get("synthetic") is not True:
            panel = event.get("door")
            event_id = event.get("event_id")
            started_at = event.get("timestamp")
            if (
                isinstance(panel, str)
                and isinstance(event_id, str)
                and isinstance(started_at, str)
            ):
                changed = self._call_state_tracker().begin(
                    panel=panel,
                    event_id=event_id,
                    started_at=started_at,
                )
                self._schedule_call_state_timeout(event_id)
                if changed:
                    self._notify_status()

        self._last_ring_event = dict(event)
        self._hass.bus.async_fire(EVENT_RING, dict(event))

        if require_media_start:
            coordinator = self._ring_media_for_event(event)
            if coordinator is None:
                raise ComelitRingRuntimeError("ring_media_unavailable")
            started = await coordinator.async_start_for_ring(dict(event))
            if not started:
                raise ComelitRingRuntimeError("synthetic_ring_media_not_started")
        return dict(event)

    async def async_simulate_entrance_ring(self) -> dict[str, object]:
        """Emit one synthetic entrance ring and start the normal media lifecycle."""
        if not self.running or not self.listener_ready:
            raise ComelitRingRuntimeError("listener_not_ready")
        synthetic = getattr(self, "_synthetic_ring_media", None)
        coordinator = synthetic or self._ring_media
        if coordinator is None:
            raise ComelitRingRuntimeError("ring_media_unavailable")
        if coordinator.running or (
            self._ring_media is not None and self._ring_media.running
        ):
            raise ComelitRingRuntimeError("ring_media_busy")

        event: dict[str, object] = {
            "door": "entrance",
            "source": "synthetic_test",
            "kind": "CALL_INIT",
            "direction": "DEVICE_TO_CLIENT",
            "synthetic": True,
        }
        event = await self._async_emit_ring_event(event, require_media_start=True)
        _LOGGER.warning(
            "Synthetic Comelit entrance ring emitted for bounded test: event_id=%s",
            event["event_id"],
        )
        return dict(event)

    def _remember_native_marker(self, line: str) -> None:
        if "=" not in line:
            return

        key, value = line.split("=", 1)
        if not _NATIVE_MARKER_KEY_RE.fullmatch(key):
            return
        if key in _P134_SCOPED_MARKERS:
            if not (value.isascii() and value.isdecimal() and 0 < len(value) <= 20):
                return
        elif not key.startswith(_NATIVE_MARKER_PREFIXES):
            return
        if key.startswith("R67_") and key not in _R67_ATTACHED_REFRESH_MARKERS:
            return
        if (
            key.startswith("CTPP_TRACE_")
            and key not in _OBSERVABILITY_PROTECTED_MARKER_KEYS
        ):
            return

        vocabulary = _P116_MARKER_VOCABULARIES.get(key)
        if key in _P134_SCOPED_MARKERS:
            safe_value = value
        elif vocabulary is not None:
            safe_value = value if value in vocabulary else "<redacted>"
        elif key in _RING_PROBE_MARKER_KEYS:
            # Owner-authorized bounded disclosure of the two probe scalars.
            # The value itself still never reaches the marker tail, a summary
            # line or a failure dump: ``safe_value`` stays <redacted> and the
            # caller still returns before the tail append below.
            disclosure = getattr(self, "_ring_probe_disclosure", None)
            if disclosure is None:
                disclosure = RingProbeDisclosure(RING_PROBE_OWNER_LISTENER)
                self._ring_probe_disclosure = disclosure
            probe_message = disclosure.observe(key, value)
            if probe_message is not None:
                _LOGGER.info("%s", probe_message)
            safe_value = "<redacted>"
        elif (
            key in _RING_SHA_MARKER_KEYS
            and _RING_SHA_MARKER_VALUE_RE.fullmatch(value)
        ):
            _LOGGER.info("Comelit ring fingerprint marker; %s=%s", key, value)
            safe_value = "<redacted>"
        elif key in _OBSERVABILITY_PROTECTED_LONG_NUMERIC_KEYS:
            safe_value = (
                value
                if _DIAGNOSTIC_MARKER_SAFE_VALUE_RE.fullmatch(value)
                else "<redacted>"
            )
        else:
            safe_value = (
                value
                if _NATIVE_MARKER_SAFE_VALUE_RE.fullmatch(value)
                else "<redacted>"
            )
        if (
            (key == "P116_NATIVE_FAILURE_COUNT" and safe_value not in {"", "0"})
            or (key == "P116_NATIVE_FAILURE_ID" and safe_value not in {"", "NONE"})
            or (key == "P116_NATIVE_EXIT_CODE" and safe_value not in {"", "0"})
        ):
            self._terminal_native_failure_observed = True
        if key in _RING_PROBE_MARKER_KEYS:
            return
        marker = f"{key}={safe_value}"
        if key in _OBSERVABILITY_PROTECTED_MARKER_KEYS and key.startswith("CTPP_TRACE_"):
            self._remember_ctpp_trace_marker(key, marker)
            return
        if key in _HIGH_RATE_DIAGNOSTIC_MARKER_KEYS:
            self._remember_high_rate_diagnostic_marker(marker)
            return
        if key == "R42_CALL_GENERATION":
            if safe_value.isdigit():
                generation = int(safe_value)
                if generation != getattr(
                    self, "_native_marker_call_generation", None
                ):
                    self._native_marker_call_generation = generation
                    self._native_marker_generation_tail = []
            else:
                # An invalid generation marker makes the call boundary
                # ambiguous.  Invalidate the attribution tail rather than
                # carrying close evidence from the previously proven call.
                self._native_marker_call_generation = None
                self._native_marker_generation_tail = []
        generation_tail = getattr(self, "_native_marker_generation_tail", None)
        if (
            generation_tail is not None
            and getattr(self, "_native_marker_call_generation", None) is not None
        ):
            generation_tail.append((marker, monotonic()))
            if len(generation_tail) > _NATIVE_MARKER_TAIL_LIMIT:
                del generation_tail[:-_NATIVE_MARKER_TAIL_LIMIT]
        self._native_marker_tail.append(marker)
        if len(self._native_marker_tail) > _NATIVE_MARKER_TAIL_LIMIT:
            del self._native_marker_tail[:-_NATIVE_MARKER_TAIL_LIMIT]
        if key in _OBSERVABILITY_PROTECTED_MARKER_KEYS:
            self._remember_protected_marker(key, marker)
        if key == "R58_STOP_FAILURE_STAGE":
            self._last_attached_stop_failure_stage = (
                safe_value if safe_value in _R58_STOP_FAILURE_STAGES else None
            )

    def _remember_high_rate_diagnostic_marker(self, marker: str) -> None:
        high_rate_tail = getattr(self, "_native_marker_high_rate_tail", None)
        if high_rate_tail is None:
            high_rate_tail = []
            self._native_marker_high_rate_tail = high_rate_tail
        high_rate_tail.append(marker)
        if len(high_rate_tail) > _NATIVE_MARKER_HIGH_RATE_DIAGNOSTIC_LIMIT:
            del high_rate_tail[:-_NATIVE_MARKER_HIGH_RATE_DIAGNOSTIC_LIMIT]

    def _remember_protected_marker(self, key: str, marker: str) -> None:
        protected_tail = getattr(self, "_native_marker_protected_tail", None)
        if protected_tail is None:
            protected_tail = []
            self._native_marker_protected_tail = protected_tail
        protected_tail.append(marker)

        same_key = [
            index
            for index, existing in enumerate(protected_tail)
            if existing.split("=", 1)[0] == key
        ]
        overflow = len(same_key) - _NATIVE_MARKER_PROTECTED_PER_KEY_LIMIT
        if overflow > 0:
            remove_indexes = set(same_key[:overflow])
            protected_tail[:] = [
                existing
                for index, existing in enumerate(protected_tail)
                if index not in remove_indexes
            ]
        if len(protected_tail) > _NATIVE_MARKER_PROTECTED_LIMIT:
            del protected_tail[:-_NATIVE_MARKER_PROTECTED_LIMIT]

    def _remember_ctpp_trace_marker(self, key: str, marker: str) -> None:
        frames = getattr(self, "_native_marker_ctpp_trace_frames", None)
        if frames is None:
            frames = []
            self._native_marker_ctpp_trace_frames = frames
        if key == "CTPP_TRACE_DIRECTION" or not frames:
            frames.append([])
        frames[-1].append(marker)
        if len(frames) > _NATIVE_MARKER_CTPP_TRACE_FRAME_LIMIT:
            del frames[:-_NATIVE_MARKER_CTPP_TRACE_FRAME_LIMIT]
        flattened = [line for frame in frames for line in frame]
        if len(flattened) > _NATIVE_MARKER_CTPP_TRACE_LIMIT:
            flattened = flattened[-_NATIVE_MARKER_CTPP_TRACE_LIMIT:]
        self._native_marker_ctpp_trace_tail = flattened

    def _safe_native_marker_value(self, key: str, value: str) -> str | None:
        release_pattern = _P137_RELEASE_MARKERS.get(key)
        if release_pattern is not None:
            return value if release_pattern.fullmatch(value) else None
        if key in _P134_SCOPED_MARKERS:
            return value if (
                value.isascii() and value.isdecimal() and 0 < len(value) <= 20
            ) else None
        if key.startswith("R67_") and key not in _R67_ATTACHED_REFRESH_MARKERS:
            return None
        if (
            key.startswith("CTPP_TRACE_")
            and key not in _OBSERVABILITY_PROTECTED_MARKER_KEYS
        ):
            return None
        vocabulary = _P116_MARKER_VOCABULARIES.get(key)
        if vocabulary is not None:
            return value if value in vocabulary else None
        if key in _OBSERVABILITY_PROTECTED_LONG_NUMERIC_KEYS:
            return value if _DIAGNOSTIC_MARKER_SAFE_VALUE_RE.fullmatch(value) else None
        if _NATIVE_MARKER_SAFE_VALUE_RE.fullmatch(value):
            return value
        if _DIAGNOSTIC_MARKER_SAFE_VALUE_RE.fullmatch(value):
            return value
        if key == "R54_CALL_ADOPTION_FAILURE_STAGE":
            if value in _CALL_ADOPTION_FAILURE_STAGES:
                return value
        return None

    def _reset_canary_log_generation(self, generation: int) -> None:
        self._canary_log_generation = generation
        self._canary_log_seen = set()
        self._canary_log_value_emissions = {}
        self._canary_log_emissions = 0
        self._canary_video_packet_count = None
        self._canary_video_rx_stalled = False
        self._post_call_transport_flags = {}
        self._post_call_transport_emitted = False
        self._post_call_transport_emitted_state = None
        self._r64_post_call_snapshot = {}
        self._r64_terminal_snapshot = {}
        self._r64_pseudotcp_closed_before_open = False
        self._r64_pseudotcp_closed_after_open = False

    def _observe_canary_log_marker(self, line: str) -> None:
        if "=" not in line:
            return

        key, value = line.split("=", 1)
        if not _NATIVE_MARKER_KEY_RE.fullmatch(key):
            return

        safe_value = self._safe_native_marker_value(key, value)
        if safe_value is None:
            return

        if key == "R42_CALL_GENERATION":
            try:
                generation = int(safe_value)
            except ValueError:
                return
            if generation != getattr(self, "_canary_log_generation", None):
                self._reset_canary_log_generation(generation)
        elif key == "R67_ATTACHED_REFRESH_CALL_GENERATION":
            try:
                generation = int(safe_value)
            except ValueError:
                return
            if generation != getattr(self, "_canary_log_generation", None):
                self._reset_canary_log_generation(generation)

        if (
            key in _HIGH_RATE_DIAGNOSTIC_MARKER_KEYS
            and getattr(self, "_canary_log_generation", None) is None
        ):
            return

        if key == "VIDEO_PACKET_COUNT_AT_REPEAT":
            count = int(safe_value)
            previous = getattr(self, "_canary_video_packet_count", None)
            self._canary_video_packet_count = count
            if previous is not None:
                stalled = count <= previous
                self._canary_video_rx_stalled = stalled
                self._observe_canary_log_marker(
                    f"VIDEO_RX_STALLED={'true' if stalled else 'false'}"
                )
                if not stalled:
                    self._observe_canary_log_marker(
                        "VIDEO_RTP_STALL_SECONDS=0"
                    )
        elif key == "RTP_STALL_SECONDS" and getattr(
            self, "_canary_video_rx_stalled", False
        ):
            self._observe_canary_log_marker(
                f"VIDEO_RTP_STALL_SECONDS={safe_value}"
            )

        criterion = _CANARY_OBSERVABILITY_MARKERS.get(key)
        if key in _H264_CANARY_MARKERS:
            try:
                if int(safe_value) <= 0:
                    return
            except ValueError:
                return
            criterion = "H264_DETECTED"
        elif key in {
            "R54_CALL_ADOPTION_STARTED",
            "R54_INVITE_ACK_SENT",
            "R54_LOCAL_CAPABILITIES_SENT",
            "R54_LOCAL_ALERTING_SENT",
            "R54_WAITING_PEER_CAPABILITIES",
            "R54_PEER_CAPABILITIES_SEEN",
            "R54_PEER_VIDEO_REQUESTED",
            "R54_PEER_DATA_ACK_ENQUEUED",
            "R54_PEER_DATA_ACK_FLUSHED",
            "R54_PEER_DATA_ACK_SENT",
            "R42_ATTACHED_MEDIA_STOP_SENT",
            "R58_STOP_CLOSED",
            "R58_STOP_FAILED",
            "R42_MEDIA_CHANNEL_CLOSED",
            "R37_REMOTE_RELEASE_OBSERVED",
            "R37_CAPABILITY_CLEARED_OBSERVED",
        } and safe_value != "true":
            return
        elif key == "P80_VIDEO_RTP_FORWARDING" and safe_value != "PASS":
            return
        elif key == "R42_LISTENER_RTP_FORWARDING_ARMED" and safe_value != "false":
            return

        if criterion is None:
            return

        seen = getattr(self, "_canary_log_seen", None)
        if seen is None:
            seen = set()
            self._canary_log_seen = seen
        value_emissions = getattr(self, "_canary_log_value_emissions", None)
        if value_emissions is None:
            value_emissions = {}
            self._canary_log_value_emissions = value_emissions
        if key in _OBSERVABILITY_PROTECTED_MARKER_KEYS:
            # Release evidence uses the per-key cap without consuming the
            # shared budget for existing transport evidence.
            release_evidence = key in _P137_RELEASE_MARKERS
            if (
                value_emissions.get(key, 0)
                >= _OBSERVABILITY_CANARY_EVENT_LIMIT_PER_KEY
                or (
                    not release_evidence
                    and key not in _OBSERVABILITY_TERMINAL_MARKER_KEYS
                    and getattr(self, "_canary_log_emissions", 0)
                    >= _OBSERVABILITY_CANARY_EVENT_LIMIT_PER_GENERATION
                )
            ):
                return
            value_emissions[key] = value_emissions.get(key, 0) + 1
            if not release_evidence:
                self._canary_log_emissions = getattr(self, "_canary_log_emissions", 0) + 1
            displayed_key = {
                "RX_STALLED": "RX_STALLED_RAW",
                "RTP_STALL_SECONDS": "RTP_STALL_SECONDS_RAW",
            }.get(key, key)
            displayed_criterion = {
                "RX_STALLED": "RX_STALLED_RAW",
                "RTP_STALL_SECONDS": "RTP_STALL_SECONDS_RAW",
            }.get(key, criterion)
            _LOGGER.info(
                "Comelit canary evidence %s marker=%s value=%s",
                displayed_criterion,
                displayed_key,
                safe_value,
            )
            return
        if key in _P134_SCOPED_MARKERS:
            if value_emissions.get(key, 0) >= _OBSERVABILITY_CANARY_EVENT_LIMIT_PER_KEY:
                return
            dedup_key = f"{criterion}={safe_value}"
        elif key in _R67_VALUE_AWARE_DEDUP_KEYS:
            if (
                value_emissions.get(key, 0)
                >= _R67_VALUE_AWARE_DEDUP_LIMIT_PER_GENERATION
            ):
                return
            dedup_key = f"{criterion}={safe_value}"
        else:
            dedup_key = (
                f"{criterion}={safe_value}"
                if key in {"R58_STOP_PHASE", "POST_CALL_TRANSPORT_STATE"}
                else criterion
            )
        if dedup_key in seen:
            return
        seen.add(dedup_key)
        if key in _R67_VALUE_AWARE_DEDUP_KEYS or key in _P134_SCOPED_MARKERS:
            value_emissions[key] = value_emissions.get(key, 0) + 1

        _LOGGER.info(
            "Comelit canary evidence %s marker=%s value=%s",
            criterion,
            key,
            safe_value,
        )

    def _observe_door_log_marker(self, line: str) -> None:
        """Log only bounded, allowlisted Door evidence from native stdout."""
        write_match = _DOOR_LOG_WRITE_RE.fullmatch(line)
        if write_match is not None:
            _LOGGER.warning(
                "Comelit Door evidence marker=V4_DOOR_OPERATION_WRITE_%s_SENT value=%s",
                write_match.group(1),
                write_match.group(2),
            )
            return

        if "=" not in line:
            return
        key, value = line.split("=", 1)

        if key in _DOOR_LOG_BOOLEAN_KEYS:
            if value not in {"true", "false"}:
                return
        elif key in _DOOR_LOG_INTEGER_KEYS:
            if not value.isdigit():
                return
            number = int(value)
            if key in {"V4_DOOR_WRITE_COUNT", "V4_DOOR_OPERATION_WRITES_SENT"}:
                if not 0 <= number <= 5:
                    return
            elif key == "V4_CALL_TIME_DOOR_WRITE_COUNT":
                if number != 1:
                    return
            elif key in {"CALL_SEQUENCE_BEFORE", "CALL_SEQUENCE_AFTER"}:
                if not 0 <= number <= 255:
                    return
            elif key == "CALL_GENERATION":
                if not 0 <= number <= 9999999999:
                    return
            elif not 0 <= number <= 65535:
                return
        elif key == "V4_DOOR_TARGET":
            if value not in _DOOR_LOG_TARGETS:
                return
        elif key == "V4_DOOR_PATH":
            if value not in _DOOR_LOG_PATHS:
                return
        elif key == "V4_DOOR_RESULT":
            if value not in _DOOR_STATES:
                return
        elif key == "V4_DOOR_REJECT_STAGE":
            if not _DOOR_LOG_STAGE_RE.fullmatch(value):
                return
        else:
            return

        _LOGGER.warning(
            "Comelit Door evidence marker=%s value=%s",
            key,
            value,
        )

    def _record_r64_snapshot_marker(self, line: str) -> None:
        """Retain only bounded R64 snapshot scalars for read-only status."""
        if "=" not in line:
            return
        key, value = line.split("=", 1)
        safe_value = self._safe_native_marker_value(key, value)
        if safe_value is None:
            return

        if key == "PSEUDOTCP_CLOSED_BEFORE_OPEN" and safe_value == "true":
            self._r64_pseudotcp_closed_before_open = True
            return
        if key == "PSEUDOTCP_CLOSED_AFTER_OPEN" and safe_value == "true":
            self._r64_pseudotcp_closed_after_open = True
            return

        if key.startswith("R64_POST_CALL_"):
            target = self._r64_post_call_snapshot
            field = key.removeprefix("R64_POST_CALL_").lower()
        elif key.startswith("R64_TERMINAL_"):
            target = self._r64_terminal_snapshot
            field = key.removeprefix("R64_TERMINAL_").lower()
        else:
            return

        if safe_value == "true":
            normalized: object = True
        elif safe_value == "false":
            normalized = False
        else:
            normalized = safe_value
        target[field] = normalized

    def _record_post_call_transport_marker(self, line: str) -> None:
        if "=" not in line:
            return
        key, value = line.split("=", 1)
        if not _NATIVE_MARKER_KEY_RE.fullmatch(key):
            return

        flags = getattr(self, "_post_call_transport_flags", None)
        if flags is None:
            flags = {}
            self._post_call_transport_flags = flags

        if key == "R42_MEDIA_CHANNEL_CLOSED" and value == "true":
            flags["media_closed"] = True
        elif key == "R58_STOP_CLOSED" and value == "true":
            flags["stop_closed"] = True
        elif key == "R37_REMOTE_RELEASE_OBSERVED" and value == "true":
            flags["remote_release"] = True
        elif key == "R37_CAPABILITY_CLEARED_OBSERVED" and value == "true":
            flags["capability_cleared"] = True
        elif key in {
            "P116_NATIVE_FAILURE_ID",
        } and value == "PSEUDOTCP_CLOSED":
            if flags.get("intentional_stop") is not True:
                flags["transport_closed"] = True
        elif key in {
            "PSEUDOTCP_CLOSED_BEFORE_OPEN",
            "PSEUDOTCP_CLOSED_AFTER_OPEN",
        } and value == "true":
            if flags.get("intentional_stop") is not True:
                flags["transport_closed"] = True
        elif key == "R64_POST_CALL_REMOTE_RELEASE_OBSERVED":
            flags["remote_release"] = value == "true"
        elif key == "R64_POST_CALL_CAPABILITY_CLEARED_OBSERVED":
            flags["capability_cleared"] = value == "true"
        elif key == "P116_NATIVE_EXIT_INTENTIONAL_STOP":
            flags["intentional_stop"] = value == "true"
            if value == "true":
                flags.pop("transport_closed", None)

    def _derive_post_call_transport_state(self) -> str:
        """Derive only from HA-observed native markers.

        NONE means this generation has no observed post-call media close.
        With a media close, R37_REMOTE_RELEASE_OBSERVED proves the remote
        RELEASE handler ran; R58_STOP_CLOSED then upgrades that to the
        teardown-complete bucket. A PSEUDOTCP_CLOSED failure after media
        close is transport-closed. A media close without those markers is
        only HA-observed as media-closed/call-open. Conflicting capability
        clear without remote release is UNKNOWN. No ids/payloads are emitted.
        """
        flags = getattr(self, "_post_call_transport_flags", {})
        media_closed = flags.get("media_closed") is True
        if not media_closed:
            return "NONE"
        if (
            flags.get("capability_cleared") is True
            and flags.get("remote_release") is not True
        ):
            return "UNKNOWN"
        if flags.get("transport_closed") is True:
            return "TRANSPORT_CLOSED"
        if flags.get("remote_release") is True and flags.get("stop_closed") is True:
            return "MEDIA_CLOSED_TEARDOWN_COMPLETE"
        if flags.get("remote_release") is True:
            return "MEDIA_CLOSED_REMOTE_RELEASE"
        return "MEDIA_CLOSED_CALL_OPEN"

    def _emit_post_call_transport_state_once(self) -> None:
        if getattr(self, "_post_call_transport_emitted", False):
            return
        state = self._derive_post_call_transport_state()
        self._post_call_transport_emitted = True
        self._post_call_transport_emitted_state = state
        self._observe_canary_log_marker(f"POST_CALL_TRANSPORT_STATE={state}")

    def _capture_native_failure(self, returncode: int) -> None:
        self._last_native_exit_code = returncode
        tail_markers = [
            marker
            for marker in getattr(self, "_native_marker_tail", [])
            if not marker.startswith("CTPP_TRACE_")
        ]
        tail_keys = {marker.split("=", 1)[0] for marker in tail_markers}
        markers = [
            marker
            for marker in getattr(self, "_native_marker_protected_tail", [])
            if marker.split("=", 1)[0] not in tail_keys
        ]
        markers.extend(tail_markers)
        for marker in getattr(self, "_native_marker_high_rate_tail", []):
            markers.append(marker)
        for marker in getattr(self, "_native_marker_ctpp_trace_tail", []):
            markers.append(marker)
        if getattr(self, "_cooperative_pause_preceded_failure", False):
            cooperative_marker = (
                "R61_NATIVE_EXIT_CONTEXT=COOPERATIVE_PAUSE_REQUESTED"
            )
            markers = [
                marker
                for marker in markers
                if not marker.startswith("R61_NATIVE_EXIT_CONTEXT=")
            ]
            markers.append(cooperative_marker)
            self._observe_canary_log_marker(cooperative_marker)
        # Classify a failure as post-stop only from positive native ordering
        # evidence in the same bounded call-generation tail and close enough
        # to the first failure marker to be part of the same terminal
        # sequence.  A Python pause request is intent, not proof.  Any failure
        # evidence before the close markers, an absent call generation, or a
        # stale close from an earlier completed call remains unclassified
        # (fail closed).
        generation_events = list(
            getattr(self, "_native_marker_generation_tail", [])
        )
        failure_index = None
        failure_time = None
        close_times: dict[str, float] = {}
        for index, (marker, observed_at) in enumerate(generation_events):
            key, _separator, value = marker.partition("=")
            is_failure = (
                (key == "P116_NATIVE_EXIT_CODE" and value not in {"", "0"})
                or (key == "P116_NATIVE_FAILURE_ID" and value not in {"", "NONE"})
                or (key == "P116_NATIVE_FAILURE_COUNT" and value not in {"", "0"})
            )
            if is_failure and failure_index is None:
                failure_index = index
                failure_time = observed_at
            if failure_index is None and value == "true" and key in {
                "R58_STOP_CLOSED",
                "R42_MEDIA_CHANNEL_CLOSED",
            }:
                close_times[key] = observed_at
        close_keys = {
            key
            for key, close_time in close_times.items()
            if failure_time is not None
            and 0.0
            <= failure_time - close_time
            <= _POST_STOP_NATIVE_EVIDENCE_WINDOW_SECONDS
        }
        if returncode != 0 and failure_index is not None and close_keys:
            if close_keys == {"R58_STOP_CLOSED", "R42_MEDIA_CHANNEL_CLOSED"}:
                context = "POST_STOP_R58_AND_MEDIA_CLOSED"
            elif "R58_STOP_CLOSED" in close_keys:
                context = "POST_STOP_R58_CLOSED"
            else:
                context = "POST_STOP_MEDIA_CHANNEL_CLOSED"
            attribution = (
                f"R61_NATIVE_EXIT_POST_STOP_CONTEXT={context}",
                "R61_NATIVE_EXIT_CLASSIFICATION=POST_STOP_NATIVE_FAILURE",
            )
            markers = [
                marker
                for marker in markers
                if not marker.startswith(
                    (
                        "R61_NATIVE_EXIT_POST_STOP_CONTEXT=",
                        "R61_NATIVE_EXIT_CLASSIFICATION=",
                    )
                )
            ]
            markers.extend(attribution)
            for marker in attribution:
                self._observe_canary_log_marker(marker)
        self._last_native_failure_markers = markers

    def note_cooperative_pause_requested(self) -> None:
        """Record pause intent without treating it as native-exit evidence."""
        self._cooperative_pause_requested = True
        self._cooperative_pause_preceded_failure = not getattr(
            self, "_terminal_native_failure_observed", False
        )

    def _public_native_failure_markers(self) -> list[str]:
        public_source = list(getattr(self, "_last_native_failure_markers", []))
        public_markers = []
        for marker in public_source:
            key, _separator, value = marker.partition("=")
            if key == "P116_NATIVE_FAILURE_COUNT" and value == "0":
                continue
            if key.startswith("CTPP_TRACE_"):
                continue
            if "_MONOTONIC_MS=" in marker:
                continue
            if key in _HIGH_RATE_DIAGNOSTIC_MARKER_KEYS:
                continue
            public_markers.append(marker)
        return _bounded_chronological_markers(
            public_markers,
            _NATIVE_PUBLIC_FAILURE_MARKER_LIMIT,
            lambda key: key in _OBSERVABILITY_PROTECTED_MARKER_KEYS,
        )

    async def _async_stop_native_process(
        self,
        process: asyncio.subprocess.Process,
    ) -> bool:
        if process.returncode is not None:
            return True
        await self._hass.async_add_executor_job(_touch_stop)
        try:
            await asyncio.wait_for(
                process.wait(), timeout=_NATIVE_STOP_FLUSH_SECONDS
            )
        except TimeoutError:
            process.terminate()
            try:
                await asyncio.wait_for(
                    process.wait(), timeout=_NATIVE_STOP_TERMINATE_SECONDS
                )
            except TimeoutError:
                process.kill()
                try:
                    await asyncio.wait_for(
                        process.wait(), timeout=_NATIVE_STOP_KILL_SECONDS
                    )
                except TimeoutError:
                    return False
        return process.returncode is not None

    async def async_start(self) -> None:
        if self._stop_unconfirmed:
            # The previous helper never proved its exit (bounded kill failed).
            raise ComelitRingRuntimeError("runtime_previous_owner_unconfirmed")
        if self.running:
            return
        if self._process is not None and self._process.returncode is None:
            # Belt and braces: a live handle must never be joined by a second
            # helper, even if the flag was not observed.
            raise ComelitRingRuntimeError("runtime_previous_owner_unconfirmed")
        self._stopping = False
        self._cooperative_pause_requested = False
        self._cooperative_pause_preceded_failure = False
        self._terminal_native_failure_observed = False
        self._offer_ready.clear()
        self._listener_ready.clear()
        self._attached_media_busy.clear()
        self._attached_media_open.clear()
        self._attached_call_handoff = False
        self._attached_media_closed.clear()
        self._ring_lines.clear()
        self._native_marker_tail.clear()
        self._native_marker_protected_tail.clear()
        self._native_marker_high_rate_tail.clear()
        self._native_marker_ctpp_trace_tail.clear()
        self._native_marker_ctpp_trace_frames.clear()
        self._native_marker_call_generation = None
        self._native_marker_generation_tail.clear()
        self._canary_log_generation = None
        self._canary_log_seen = set()
        self._post_call_transport_flags = {}
        self._post_call_transport_emitted = False
        self._post_call_transport_emitted_state = None
        self._r64_post_call_snapshot = {}
        self._r64_terminal_snapshot = {}
        self._r64_pseudotcp_closed_before_open = False
        self._r64_pseudotcp_closed_after_open = False
        self._last_attached_stop_failure_stage = None
        self._last_ring_event = None
        self._last_error = None
        self._media_diagnostics.reset()
        self._cancel_call_state_timeout()
        self._call_auto_due = None
        self._call_state_tracker().fail_active("listener_stopped_during_call")
        self._notify_status()
        self._shadow_hook.note_state("listener_start")
        self._task = self._entry.async_create_background_task(
            self._hass,
            self._async_run_once(),
            "comelit direct ring listener",
        )

    async def async_wait_ready(self, timeout: float = 30.0) -> bool:
        if self.listener_ready:
            return True

        task = self._task
        if task is None or task.done():
            return False

        ready_wait = asyncio.create_task(self._listener_ready.wait())
        try:
            done, _ = await asyncio.wait(
                {ready_wait, task},
                timeout=timeout,
                return_when=asyncio.FIRST_COMPLETED,
            )
            return ready_wait in done and ready_wait.result()
        finally:
            if not ready_wait.done():
                ready_wait.cancel()
                try:
                    await ready_wait
                except asyncio.CancelledError:
                    pass

    async def async_wait_attached_media_open(self, timeout: float = 15.0) -> bool:
        owner = self.attached_media_owner
        if owner is not None:
            if not owner.opened.is_set():
                try:
                    await asyncio.wait_for(owner.opened.wait(), timeout=timeout)
                except TimeoutError:
                    return False
            return owner is self.attached_media_owner and owner.ready
        if self.attached_media_open:
            return True
        task = self._task
        if task is None or task.done():
            return False

        open_wait = asyncio.create_task(self._attached_media_open.wait())
        try:
            done, _ = await asyncio.wait(
                {open_wait, task},
                timeout=timeout,
                return_when=asyncio.FIRST_COMPLETED,
            )
            return open_wait in done and open_wait.result()
        finally:
            if not open_wait.done():
                open_wait.cancel()
                try:
                    await open_wait
                except asyncio.CancelledError:
                    pass

    async def async_wait_attached_media_closed(self, timeout: float) -> bool:
        """Wait for the remote/native attached media channel to close."""
        owner = self.attached_media_owner
        if owner is not None:
            return await self._async_wait_media_terminal(owner, timeout)
        if not self.attached_media_busy:
            return True

        task = self._task
        if task is None or task.done():
            return False

        closed_wait = asyncio.create_task(self._attached_media_closed.wait())
        try:
            done, _ = await asyncio.wait(
                {closed_wait, task},
                timeout=timeout,
                return_when=asyncio.FIRST_COMPLETED,
            )
            return closed_wait in done and closed_wait.result()
        finally:
            if not closed_wait.done():
                closed_wait.cancel()
                try:
                    await closed_wait
                except asyncio.CancelledError:
                    pass

    @property
    def attached_media_owner(self) -> NativeMediaReservation | None:
        return getattr(self, "_attached_owner", None)

    def _configure_audio(self, owner: NativeMediaReservation, *, attached: bool) -> None:
        process = owner.process
        if getattr(self, "_audio_control_process", None) is not process:
            return
        scope = f"{'a' if attached else 'p'}{owner.generation}"

        def command(operation: str, arguments: str) -> bool:
            current = self.attached_media_owner if attached else self.preview_media_owner
            if (
                current is not owner or not owner.ready
                or (owner.app_exit_requested and operation != "m")
                or not self._preview_control_ready(process)
            ):
                return False
            writer = process.stdin
            if writer is None:
                return False
            if operation == "t" and writer.transport.get_write_buffer_size():
                return True
            try:
                writer.write(f"audio {operation} {scope}{arguments}\n".encode("ascii"))
            except (BrokenPipeError, ConnectionResetError):
                return False
            return True

        owner.audio_scope = scope
        owner.audio_command = command
        _LOGGER.info("Comelit audio scope=%s native_ipc=available", scope)

    def _observe_audio(self, process: asyncio.subprocess.Process, line: str) -> None:
        if process is not self._process or process is not self._preview_control_process:
            return
        if line == "P139_AUDIO_READY=true":
            self._audio_control_process = process
            _LOGGER.info("Comelit audio native_ipc=ready")
            return
        key, _, value = line.partition("=")
        scope, _, payload = value.partition(" ")
        if not scope or scope[0] not in "ap":
            return
        owner = self.attached_media_owner if scope[0] == "a" else self.preview_media_owner
        if owner is None or owner.process is not process or owner.audio_scope != scope:
            return
        if key == "P139_AUDIO_RX_DIAG":
            # Attached-only, fixed scalar payload. Keep scope internal and do
            # not treat diagnostic records as authorization or media events.
            if scope[0] != "a" or len(payload) > 256:
                return
            fields = payload.split(" ")
            if len(fields) != 21 or fields[0] not in {"pre", "pending", "bound"}:
                return
            counters, offsets, max_gap = fields[1:17], fields[17:20], fields[20]
            if (not all(_audio_counter(v) and int(v) <= 1_000_000_000 for v in counters)
                    or not all(v == "-1" or (_audio_counter(v) and int(v) <= 1_000_000_000)
                               for v in offsets)
                    or not _audio_counter(max_gap) or int(max_gap) > 1_000_000_000):
                return
            _LOGGER.info(
                "Comelit attached RX diagnostic phase=%s seen=%s shape=%s stage=%s wrong_channel=%s "
                "stale=%s rate_drop=%s ssrc_drop=%s duplicate=%s reordered=%s accepted=%s "
                "ipc_blocked=%s ipc_failed=%s ipc_ok=%s seq_holes=%s ts_mismatch=%s burst=%s "
                "first_ingress_ms=%s first_accept_ms=%s first_ipc_ms=%s max_ingress_gap_ms=%s "
                "python_ipc_total=%d",
                fields[0], *counters, *offsets, max_gap, owner.audio_ipc_rx_frames,
            )
            return
        if key == "P139_AUDIO_RX":
            samples, separator, timestamp_text = payload.partition(" ")
            if (owner.stopping or owner.app_exit_requested or owner.audio_rx != "ready"
                    or len(samples) != 2 * _AUDIO_SAMPLES):
                return
            timestamp = None
            if separator:
                if not _audio_counter(timestamp_text) or int(timestamp_text) > 0xFFFFFFFF:
                    return
                timestamp = int(timestamp_text)
            try:
                frame = bytes.fromhex(samples)
            except ValueError:
                return
            if len(frame) == _AUDIO_SAMPLES:
                owner.audio_ipc_rx_frames += 1
                if owner.audio_listeners:
                    owner.audio_frame_rtp_timestamp = timestamp
                    try:
                        owner.audio_notify(b"".join(_PCMA_PCM[code] for code in frame))
                    finally:
                        owner.audio_frame_rtp_timestamp = None
            return

        first, _, tail = payload.partition(" ")
        second, _, reason = tail.partition(" ")
        if key == "P139_AUDIO_STATE" and first in {"ready", "unavailable"}:
            if owner.stopping or owner.app_exit_requested or owner.audio_rx == first:
                return
            owner.audio_rx = first
            owner.audio_notify()
            _LOGGER.info("Comelit audio scope=%s native_rx=%s reason=%s", scope, first,
                         second if second in _AUDIO_NATIVE_REASONS else "unspecified")
        elif key == "P139_AUDIO_RX_COUNT" and _audio_counter(first) and not tail:
            count = int(first)
            if count > owner.audio_rx_packets:
                owner.audio_rx_packets = count
                _LOGGER.info("Comelit audio scope=%s native_rx_packets=%d", scope, count)
        elif key == "P139_AUDIO_TX" and _audio_counter(first) and second in {"0", "1"}:
            revision = int(first)
            if owner.stopping or revision <= owner.audio_native_revision:
                return
            binding = revision if second == "1" else None
            if binding is not None and (
                owner.app_exit_requested or (scope[0] == "a" and owner.call_phase != "in_call")
            ):
                return
            owner.audio_native_revision = revision
            owner.audio_tx_revision = binding
            owner.audio_tx_packets = 0
            owner.audio_mic = None
            owner.audio_mic_enabled = False
            owner._audio_needs_flush = False  # Native discards its frame on rebinding.
            owner.audio_notify()
            _LOGGER.info("Comelit audio scope=%s native_tx=%s revision=%d reason=%s",
                         scope, "bound" if binding is not None else "unavailable", revision,
                         reason if reason in _AUDIO_NATIVE_REASONS else "unspecified")
        elif (key == "P139_AUDIO_TX_COUNT" and first == str(owner.audio_native_revision)
              and owner.audio_native_revision and _audio_counter(second)
              and reason in _AUDIO_NATIVE_REASONS):
            count = int(second)
            if count < owner.audio_tx_packets:
                return
            owner.audio_tx_packets = count
            _LOGGER.info("Comelit audio scope=%s revision=%s native_tx_packets=%d state=%s",
                         scope, first, count, reason)

    def _send_media_command(self, owner: NativeMediaReservation, action: str) -> bool:
        return self._send_native_command(owner.process, owner.generation, action)

    def _send_native_command(
        self, process: asyncio.subprocess.Process, generation: int, action: str,
    ) -> bool:
        if (
            process is not self._process
            or process is not self._preview_control_process
            or process.returncode is not None
            or process.stdin is None
            or process.stdin.is_closing()
        ):
            return False
        try:
            process.stdin.write(f"{action} {generation}\n".encode("ascii"))
        except (BrokenPipeError, ConnectionResetError):
            return False
        return True

    @property
    def preview_media_owner(self) -> NativeMediaReservation | None:
        return self._preview_owner

    def _preview_control_ready(self, process: asyncio.subprocess.Process) -> bool:
        owner = getattr(self, "_preview_owner", None)
        retiring = (owner is not None and owner.process is process
                    and getattr(owner, "preview_recovery_result", None) == "ACCEPTED")
        return (
            not retiring and process is self._process and process is self._preview_control_process
            and self.listener_ready and not self._stopping
            and not self._stop_unconfirmed and process.returncode is None
            and process.stdin is not None and not process.stdin.is_closing()
        )

    def preview_local_recovery_confirmed(self, owner: NativeMediaReservation) -> bool:
        """P135 admission proof, never a remote terminal or call-state verdict."""
        process = self._process
        if (
            process is None or owner is not self._preview_owner or owner.released
            or not owner.finished.is_set() or owner.process is process
            or owner.process.returncode is None or not self._preview_control_ready(process)
        ):
            return False
        proof = getattr(self, "_preview_admission_proof", None)
        if proof is None or proof[0] is not process or proof[1] != "ready":
            return False
        # A new attributed attached owner is independent of the dead preview.
        # It may be joined, but request_preview below will not compete with it.
        attached = self.attached_media_owner
        if self.attached_media_busy:
            return (attached is not None and attached.process is process
                    and not attached.released and not attached.finished.is_set())
        return (attached is None or attached.released or
                (attached.process is not process and attached.process.returncode is not None))

    def _observe_preview_admission(self, process: asyncio.subprocess.Process, line: str) -> None:
        """Consume only the existing ordered native startup evidence for this child."""
        proof = getattr(self, "_preview_admission_proof", None)
        stage = proof[1] if proof is not None and proof[0] is process else None
        if line in {"P136_LISTENER_ROTATION=IDLE", "P136_LISTENER_ROTATION=DRAINED",
                    "P136_LISTENER_ROTATION=BOUND_EXPIRED"}:
            self._preview_admission_proof = (process, "rotation")
            self._notify_status()
        elif line in {"P135_TRANSPORT_GUARD=BLOCKED", "P135_RESERVATION_RECOVERY=BLOCKED",
                      "P136_PREVIEW_CONTROL_CLOSED=true", "ICE_HOLDER_STOP=true"}:
            if stage != "rotation":
                self._preview_admission_proof = (process, "blocked")
                self._notify_status()
        elif line == "P135_TRANSPORT_GUARD=PASS" and stage is None:
            self._preview_admission_proof = (process, "guard")
        elif line == "P128_CONTROL_READY=true" and stage == "guard":
            self._preview_admission_proof = (process, "control")
        elif (line in {"P135_RESERVATION_RECOVERY=LOCAL_STALE_CLEARED",
                      "P135_RESERVATION_RECOVERY=NO_STALE"} and stage == "control"):
            self._preview_admission_proof = (process, "admitted")
        elif line == "V4_RING_LISTENER_READY=true" and stage == "admitted":
            self._preview_admission_proof = (process, "ready")
        elif line in {"P128_CONTROL_READY=true", "P135_RESERVATION_RECOVERY=LOCAL_STALE_CLEARED",
                      "P135_RESERVATION_RECOVERY=NO_STALE", "V4_RING_LISTENER_READY=true"} and stage not in {"ready", "rotation"}:
            # Missing/out-of-order evidence cannot be repaired by a repeat READY.
            self._preview_admission_proof = (process, "blocked")

    @property
    def call_recovery_required(self) -> bool:
        return self._call_state_tracker().state == "error"

    def _call_recovery_transport_confirmed(self) -> bool:
        """Prove recovery of the old call transport, independently of preview."""
        if not self.call_recovery_required:
            return False
        old = getattr(self, "_call_transport_process", None)
        process = self._process
        if (
            old is None or process is None or old is process
            or getattr(old, "returncode", None) is None
            or not self._preview_control_ready(process)
        ):
            return False
        proof = getattr(self, "_preview_admission_proof", None)
        if proof is None or proof[0] is not process or proof[1] != "ready":
            return False
        attached = self.attached_media_owner
        if self.attached_media_busy or (
            attached is not None and not attached.released and (
                attached.process is process or attached.process.returncode is None
                or not attached.finished.is_set()
            )
        ):
            return False
        return True

    @property
    def call_recovery_admission_confirmed(self) -> bool:
        """Local admission after an unresolved call's exact transport died."""
        if not self._call_recovery_transport_confirmed():
            return False
        preview = self._preview_owner
        return (
            preview is None or preview.released
            or self.preview_local_recovery_confirmed(preview)
        )

    def preview_viewer_current(self, owner: NativeMediaReservation) -> bool:
        """Join only a positively admitted live preview on this exact child."""
        return bool(
            owner is self._preview_owner and owner.ready
            and not owner.stopping and not owner.released
            and not owner.finished.is_set() and not owner.inactive.is_set()
            and not owner.call_handoff
            and self._preview_control_ready(owner.process)
            and not self.call_active and not self.attached_media_busy
            and (not self.call_recovery_required or self._call_recovery_transport_confirmed())
        )

    @property
    def call_active(self) -> bool:
        return self._call_state_tracker().active

    @property
    def ordinary_preview_blocked(self) -> bool:
        # A fresh attributed Ring revokes ordinary OPEN. Existing attached
        # consumers use their join-only path, not this new native reservation.
        return self.call_active or (
            self.call_recovery_required and not self.call_recovery_admission_confirmed
        )

    @property
    def preview_transport_ready(self) -> bool:
        process = getattr(self, "_process", None)
        proof = getattr(self, "_preview_admission_proof", None)
        return (
            process is not None and proof is not None
            and proof[0] is process and proof[1] == "ready"
            and self._preview_control_ready(process)
        )

    def require_preview_admission(self) -> asyncio.subprocess.Process:
        process = self._process
        if process is None or not self.preview_transport_ready:
            raise ComelitRingRuntimeError("listener_preview_not_ready")
        if self.call_active:
            raise ComelitRingRuntimeError("attached_inbound_media_busy")
        if self.ordinary_preview_blocked:
            raise ComelitRingRuntimeError("call_preview_admission_blocked")
        current = self._preview_owner
        if current is not None and not current.released:
            if not self.preview_local_recovery_confirmed(current):
                raise ComelitRingRuntimeError(
                    "media_teardown_not_confirmed" if current.finished.is_set()
                    else "media_preview_owner_busy"
                )
        attached = self.attached_media_owner
        if self.attached_media_busy or (
            attached is not None and not attached.released
            and (attached.process is process or attached.process.returncode is None)
        ):
            raise ComelitRingRuntimeError("attached_inbound_media_busy")

        return process

    def request_preview(
        self, progress: Callable[[str], None], *,
        expected_process: asyncio.subprocess.Process | None = None,
    ) -> NativeMediaReservation:
        process = self.require_preview_admission()
        if expected_process is not None and process is not expected_process:
            raise ComelitRingRuntimeError("listener_preview_not_ready")

        self._preview_generation += 1
        owner = NativeMediaReservation(process, self._preview_generation, progress)
        self._preview_owner = owner
        self._configure_audio(owner, attached=False)
        if not self._send_media_command(owner, "open"):
            owner.terminal_cause = "CONTROL_WRITE"
            owner.finish(released=False)
            raise ComelitRingRuntimeError("media_teardown_not_confirmed")
        return owner

    def request_preview_recovery(self, owner: NativeMediaReservation) -> bool:
        """One cooperative local retirement request, never a stop/kill or OPEN.

        The native loop owns the final call/door/transport admission decision.
        A refused or lost response is not a retry or a remote release.
        """
        if (
            owner is not self._preview_owner or owner.released or not owner.finished.is_set()
            or owner.terminal_cause != "STEP_DEADLINE" or not owner.preview_preopen_deadline
            or not owner.preview_step_diagnostic or owner.preview_recovery_requested
            or owner.call_handoff or not self.preview_transport_ready
            or not self._preview_control_ready(owner.process)
            or self._call_state_tracker().state != "idle" or self.attached_media_busy
            or self._door_lock.locked()
        ):
            return False
        attached = self.attached_media_owner
        if attached is not None and not attached.released:
            return False
        now = monotonic()
        previous = self._preview_recovery_last_attempt
        if previous is not None and now - previous < _PREVIEW_RECOVERY_COOLDOWN_SECONDS:
            _LOGGER.info("Comelit preview recovery owner=%d outcome=COOLDOWN", owner.generation)
            return False
        # Mark intent first: even an ambiguous stdin failure cannot be retried.
        owner.preview_recovery_requested = True
        self._preview_recovery_last_attempt = now
        sent = self._send_media_command(owner, "preview-recover")
        if not sent:
            owner.preview_recovery_result = "WRITE_FAILED"
        _LOGGER.info("Comelit preview recovery owner=%d outcome=%s", owner.generation,
                     "REQUESTED" if sent else "WRITE_FAILED")
        self._notify_status()
        return sent

    async def async_stop_preview(self, owner: NativeMediaReservation) -> bool:
        if (
            owner is self._preview_owner and not owner.finished.is_set() and not owner.stopping
        ):
            owner.revoke_readiness()
            if not self._send_media_command(owner, "stop"):
                return False
        return await self._async_wait_media_terminal(owner, timeout=16.0)

    @staticmethod
    async def _async_wait_media_terminal(owner: NativeMediaReservation, timeout: float) -> bool:
        if not owner.finished.is_set():
            try:
                await asyncio.wait_for(owner.finished.wait(), timeout=timeout)
            except TimeoutError:
                return False
        return owner.released

    def set_call_auto_deferral(
        self, check: Callable[[NativeMediaReservation], bool],
    ) -> None:
        self._call_auto_deferred = check

    def reconsider_call_auto_completion(self) -> None:
        due = getattr(self, "_call_auto_due", None)
        if due is None or self._call_auto_dispatched:
            return
        process, generation = due
        if not self._preview_control_ready(process):
            return
        owner = self.attached_media_owner
        if owner is not None and (owner.process is not process or owner.generation != generation):
            owner = None
        if (
            owner is not None and owner.ready and not owner.stopping
            and (owner.answer_requested or (
                self._call_auto_deferred is not None and self._call_auto_deferred(owner)
            ))
        ):
            return

        # A pipe write is one attempt. Only native scoped proof can end the
        # call. Synchronously close the join window for the selected owner.
        self._call_auto_dispatched = True
        if self._send_native_command(process, generation, "call-auto") and owner is not None:
            owner.revoke_readiness()
            self._attached_media_open.clear()
            self._notify_status()

    def request_attached_answer(self, owner: NativeMediaReservation) -> bool:
        if (
            owner is not self._attached_owner or owner.stopping or not owner.ready
            or owner.answer_requested or owner.app_exit_requested
            or owner.process is not getattr(self, "_call_transport_process", None)
            or owner.audio_command is None or self._call_auto_dispatched
            or self._call_state_tracker().state != "ringing"
        ):
            return False
        owner.answer_requested = True
        owner.audio_listen()
        return self._send_media_command(owner, "call-answer")

    async def async_exit_attached_call(self, owner: NativeMediaReservation) -> bool:
        """End only the current incoming call owned by this admitted viewer.

        Delivery to stdin is not remote proof. The native helper independently
        scopes the operation and owns completion even if this waiter is lost.
        """
        process = owner.process
        rejection = None
        if owner is not self._attached_owner or owner.finished.is_set():
            rejection = "stale_owner"
        elif owner.stopping or not owner.ready:
            rejection = "not_ready"
        elif owner.app_exit_requested:
            rejection = "already_requested"
        elif (getattr(self, "_attached_exit_control_process", None) is not process
              or not self._preview_control_ready(process)):
            rejection = "control_unavailable"
        elif not (self.call_active or owner.call_phase == "error"):
            rejection = "inactive_call"
        if rejection:
            _LOGGER.info("Comelit call_exit rejected=%s", rejection)
            return False
        owner.app_exit_requested = True
        if owner.audio_mic is not None:
            owner.audio_release_mic(owner.audio_mic)
        owner.audio_tx_revision = None
        owner.audio_rx = "unavailable"
        owner.audio_notify()
        if not self._send_media_command(owner, "attached-exit"):
            _LOGGER.info("Comelit call_exit control_write=failed")
            return False
        _LOGGER.info("Comelit call_exit control_write=queued")
        released = await self._async_wait_media_terminal(owner, timeout=16.0)
        _LOGGER.info("Comelit call_exit terminal=%s", "confirmed" if released else "unconfirmed")
        return released

    async def async_stop_attached_media(
        self, timeout: float = 10.0, *, owner: NativeMediaReservation | None = None,
    ) -> bool:
        if owner is None:
            return not self.attached_media_busy
        if not self.request_attached_stop(owner):
            return False
        if not owner.media_stop_done.is_set():
            try:
                await asyncio.wait_for(owner.media_stop_done.wait(), timeout=timeout)
            except TimeoutError:
                return False
        return owner.media_close_confirmed or owner.released

    def request_attached_stop(self, owner: NativeMediaReservation) -> bool:
        if (
            owner is self._attached_owner and not owner.finished.is_set() and not owner.stopping
        ):
            owner.revoke_readiness()
            self._attached_media_open.clear()
            self._notify_status()
            sent = self._send_media_command(owner, "attached-stop")
            self.reconsider_call_auto_completion()
            return sent
        return True

    def _observe_media_control(self, process: asyncio.subprocess.Process, line: str) -> None:
        if process is not getattr(self, "_process", None):
            return
        self._observe_preview_admission(process, line)
        if line == "P128_CONTROL_READY=true":
            self._preview_control_process = process
        if process is not getattr(self, "_preview_control_process", None):
            return

        if line == "P136_APP_EXIT_READY=true":
            self._attached_exit_control_process = process
            return
        key, _, value = line.partition("=")
        if key == "P128_PREVIEW":
            generation, _, state = value.partition(" ")
            owner = self._preview_owner
            if (
                owner is None or owner.process is not process
                or generation != str(owner.generation) or owner.finished.is_set()
            ):
                return
            if state == "active" and not owner.stopping:
                owner.ready = True
                if owner.progress is not None:
                    owner.progress("P80_MEDIA_ACTIVE=true")
                owner.opened.set()
            elif state == "stopping":
                owner.revoke_readiness()
            elif state in {"released", "rejected", "rejected_not_ready", "rejected_busy",
                            "rejected_reservation", "uncertain"}:
                if owner.terminal_cause is None:
                    owner.terminal_cause = state.upper()
                owner.finish(released=state != "uncertain")
                _LOGGER.info("Comelit preview terminal owner=%d cause=%s outcome=%s",
                             owner.generation, owner.terminal_cause, state)
        elif key in {"P470_PREVIEW_STEP", "P470_PREVIEW_RECOVERY"}:
            generation, _, detail = value.partition(" ")
            owner = self._preview_owner
            if owner is None or owner.process is not process or generation != str(owner.generation):
                return
            if key == "P470_PREVIEW_STEP":
                if owner.finished.is_set() or owner.preview_step_diagnostic:
                    return
                match = _PREVIEW_STEP_RE.fullmatch(detail)
                if match is None or any(int(match[index]) > 600000 for index in (2, 3, 11)) or any(
                    int(match[index]) > 255 for index in (8, 10)
                ):
                    return
                owner.preview_step_diagnostic = True
                _LOGGER.info("Comelit preview negotiation owner=%d %s", owner.generation, detail)
            elif (owner.finished.is_set() and not owner.released and owner.preview_recovery_requested
                  and owner.preview_recovery_result is None and detail in _PREVIEW_RECOVERY_RESULTS):
                owner.preview_recovery_result = detail
                _LOGGER.info("Comelit preview recovery owner=%d outcome=%s", owner.generation, detail)
                self._notify_status()
        elif key in {"P136_PREVIEW_CAUSE", "P136_PREVIEW_PEER_RELEASE", "P136_PREVIEW_FAILURE"}:
            generation, _, detail = value.partition(" ")
            owner = self._preview_owner
            if (owner is None or owner.process is not process or owner.finished.is_set()
                or generation != str(owner.generation)):
                return
            cause = re.fullmatch(
                r"(PEER_RELEASE|LOCAL_STOP|STDIN_EOF|STDIN_READ|HARD_DEADLINE|REFRESH_DEADLINE|"
                r"STEP_DEADLINE|OPEN_REJECTED|QUEUE_WRITE|WRITE_FAILURE|CLOSE_REJECTED|"
                r"RESERVATION|AMBIGUOUS_SCOPE|CALL_HANDOFF|PROCESS_EXIT) "
                r"(NONE|SCOPED_(?:DATA|FIN|DATA_FIN|LEGACY)) (NONE|TWO|THREE|LONG|LEGACY_14) "
                r"(NONE|ABSENT|ZERO|OTHER|EXTENDED|LEGACY_SHAPE) "
                r"(OPEN_FLUSHED|BEFORE_OPEN) (AFTER_RTP|BEFORE_RTP)", detail,
            ) if key != "P136_PREVIEW_FAILURE" else None
            if cause is not None:
                if key == "P136_PREVIEW_CAUSE" and owner.terminal_cause is None:
                    owner.terminal_cause = cause[1]
                    owner.preview_preopen_deadline = (
                        cause[1] == "STEP_DEADLINE" and cause[5] == "BEFORE_OPEN"
                        and cause[6] == "BEFORE_RTP" and not owner.stopping and not owner.ready
                    )
                    _LOGGER.info("Comelit preview first terminal owner=%d %s", owner.generation, detail)
                elif key == "P136_PREVIEW_PEER_RELEASE" and cause[1] == "PEER_RELEASE":
                    _LOGGER.info("Comelit preview crossed terminal owner=%d %s", owner.generation, detail)
            elif key == "P136_PREVIEW_FAILURE" and detail in {
                "QUEUE_WRITE", "WRITE_FAILURE", "CLOSE_REJECTED", "RESERVATION",
                "STEP_DEADLINE", "AMBIGUOUS_SCOPE",
            }:
                _LOGGER.warning("Comelit preview teardown owner=%d failure=%s", owner.generation, detail)
        elif key in {"P134_PREVIEW_HANDOFF", "P134_ATTACHED_CALL_ENDED"}:
            owner = (
                self._preview_owner if key == "P134_PREVIEW_HANDOFF"
                else self._attached_owner
            )
            if (
                owner is not None and owner.process is process
                and value == str(owner.generation) and not owner.finished.is_set()
            ):
                owner.call_handoff = True
        elif key == "P130_PREVIEW_RELEASE_DIAG":
            fields = value.split()
            owner = self._preview_owner
            if (
                owner is not None
                and owner.process is process
                and not owner.finished.is_set()
                and len(fields) == 5
                and fields[0] == str(owner.generation)
                and all(
                    field.isascii() and field.isdecimal() and len(field) <= 10
                    for field in fields[1:]
                )
            ):
                _LOGGER.warning(
                    "Comelit preview control ACK (seen=%s, rejected=%s, "
                    "queued=%s, flushed=%s)",
                    *fields[1:],
                )
        elif key == "P131_PREVIEW_REFRESH":
            fields = value.split()
            owner = self._preview_owner
            if (
                owner is not None
                and owner.process is process
                and not owner.finished.is_set()
                and len(fields) == 4
                and fields[0] == str(owner.generation)
                and all(
                    field.isascii() and field.isdecimal() and len(field) <= 10
                    for field in fields[1:3]
                )
                and fields[3] in {"0", "1"}
            ):
                _LOGGER.warning(
                    "Comelit preview refresh summary (sent=%s, acknowledged=%s, "
                    "pending_at_stop=%s)",
                    *fields[1:],
                )
        elif key == "P131_PREVIEW_CONTROL_REJECT":
            fields = value.split()
            owner = self._preview_owner
            masks = {"0", "1", "2", "3", "4", "5", "6", "7"}
            if (
                owner is not None
                and owner.process is process
                and not owner.finished.is_set()
                and len(fields) == 3
                and fields[0] == str(owner.generation)
                and fields[1] in masks
                and fields[2] in masks
            ):
                _LOGGER.warning(
                    "Comelit preview control rejection categories "
                    "(before_release=%s, during_release=%s)",
                    fields[1], fields[2],
                )
        elif key == "P128_PREVIEW_RELEASE_TIMEOUT":
            generation, _, flags = value.partition(" ")
            owner = self._preview_owner
            if (
                owner is not None
                and owner.process is process
                and generation == str(owner.generation)
                and not owner.finished.is_set()
                and len(flags) == 4
                and set(flags) <= {"0", "1"}
            ):
                _LOGGER.warning(
                    "Comelit preview RELEASE unconfirmed "
                    "(invalid envelope=%s, other transaction=%s, "
                    "unexpected ACK=%s, other response=%s)",
                    *[flag == "1" for flag in flags],
                )
        elif key == "P128_ATTACHED_OWNER":
            current = self.attached_media_owner
            if value.isascii() and value.isdecimal() and 0 < len(value) <= 10 and (
                current is None or current.process is not process
                or (current.released and int(value) > current.generation)
            ):
                self._attached_owner = NativeMediaReservation(process, int(value))
                self._configure_audio(self._attached_owner, attached=True)
                self._attached_media_busy.set()
                self._attached_media_open.clear()
                self._attached_media_closed.clear()
        elif key in {
            "P128_ATTACHED_ACTIVE", "P128_ATTACHED_STOPPING",
            "P134_ATTACHED_CLOSE_CONFIRMED", "P128_ATTACHED_TERMINAL",
        }:
            owner = self._attached_owner
            if (
                owner is None or owner.process is not process or owner.finished.is_set()
                or value != str(owner.generation)
            ):
                return
            if key == "P128_ATTACHED_ACTIVE":
                if not owner.stopping:
                    owner.ready = True
                    owner.opened.set()
                    self._attached_call_handoff = False
                    self._attached_media_open.set()
                    self._notify_status()
                return
            owner.revoke_readiness()
            self._attached_media_open.clear()
            if key == "P134_ATTACHED_CLOSE_CONFIRMED":
                # The native scoped CLOSE parser requires STOP flush or a
                # channel for which MEDIAREQ OPEN was never queued.
                owner.media_close_confirmed = True
                owner.media_stop_done.set()
            if key == "P128_ATTACHED_TERMINAL":
                owner.finish(released=True)
                self._attached_media_busy.clear()
                self._attached_media_closed.set()
            self.reconsider_call_auto_completion()
            self._notify_status()
        elif key.startswith("P80_"):
            owner = self._preview_owner
            if owner is not None and owner.process is process and owner.ready and owner.progress:
                owner.progress(line)

    async def async_stop(self) -> None:
        recovery_was_admitted = self.call_recovery_admission_confirmed
        self._stopping = True
        if recovery_was_admitted:
            self._notify_status()
        self._shadow_hook.note_state("listener_stop")
        self._call_auto_due = None
        self._cancel_call_state_timeout()
        process = self._process
        if process is not None and process.returncode is None:
            stopped = await self._async_stop_native_process(process)
            if not stopped:
                self._last_native_failure_markers = list(self._native_marker_tail)
                # The handle must survive this failure and admission must stay
                # closed: a second helper here would be a second media owner.
                self._stop_unconfirmed = True
                raise ComelitRingRuntimeError("runtime_stop_not_confirmed")
            if process.returncode not in {None, 0}:
                # The main run loop deliberately does not raise native_exit
                # while stopping.  It must still reconcile and retain the
                # terminal evidence for the cooperative-pause contract.
                self._capture_native_failure(process.returncode)

        task = self._task
        if task is not None and not task.done():
            try:
                await asyncio.wait_for(asyncio.shield(task), timeout=2.0)
            except TimeoutError:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    current = asyncio.current_task()
                    if current is not None and current.cancelling():
                        raise
            except asyncio.CancelledError:
                current = asyncio.current_task()
                if current is not None and current.cancelling():
                    raise
        self._task = None
        self._process = None
        self._stop_unconfirmed = False
        self._listener_ready.clear()
        self._attached_media_busy.clear()
        self._attached_media_open.clear()
        self._attached_call_handoff = False
        self._attached_media_closed.clear()
        self._call_state_tracker().fail_active("listener_stopped_during_call")
        self._notify_status()
        await self._hass.async_add_executor_job(_remove_door_target)
        await self._hass.async_add_executor_job(_remove_helper_secret)

    def _finalize_door_operation(
        self,
        result: dict[str, object],
        *,
        event_id: str | None = None,
    ) -> dict[str, object]:
        """Store and emit the safe result for one completed Door attempt."""
        final = dict(result)
        if event_id:
            final["event_id"] = event_id
        final["automatic_retry_allowed"] = False
        final["physical_effect_asserted"] = False
        self._last_door_result = dict(final)
        self._hass.bus.async_fire(EVENT_DOOR_OPERATION, dict(final))
        return final

    def capture_entrance_door_intent(self) -> tuple[
        asyncio.subprocess.Process | None, NativeMediaReservation | None, int | None, str
    ]:
        """Snapshot exact preview context before any dispatch lock/await."""
        process = getattr(self, "_process", None)
        owner = getattr(self, "_preview_owner", None)
        return (
            process, owner, owner.generation if owner is not None else None,
            self._door_preview_context(process),
        )

    def _entrance_door_intent_current(self, intent: tuple[
        asyncio.subprocess.Process | None, NativeMediaReservation | None, int | None, str
    ]) -> bool:
        process, owner, generation, context = intent
        current = getattr(self, "_preview_owner", None)
        return (
            context in {"NONE", "ACTIVE"}
            and process is getattr(self, "_process", None) and owner is current
            and (current is None or current.generation == generation)
            and self._door_preview_context(process) == context
        )

    async def async_open_door(
        self,
        door: str,
        *,
        event_id: str | None = None,
        preview_intent: tuple[
            asyncio.subprocess.Process | None, NativeMediaReservation | None, int | None, str
        ] | None = None,
    ) -> dict[str, object]:
        """Execute exactly one direct Door attempt on the persistent session."""
        if door not in SUPPORTED_DOORS:
            raise ComelitRingRuntimeError("unsupported_door")

        # Direct callers pin here; supervisor callers already pinned before
        # their lifecycle lock. No later owner may inherit this explicit click.
        if door == DOOR_ENTRANCE:
            if preview_intent is None:
                preview_intent = self.capture_entrance_door_intent()
        else:
            preview_intent = None

        def intent_current() -> bool:
            return preview_intent is None or self._entrance_door_intent_current(preview_intent)

        def reject_intent() -> dict[str, object]:
            _LOGGER.warning("Comelit Door intent scope lost door=%s", door)
            return self._finalize_door_operation({
                "operation_id": None, "door": door, "state": "FAILED_SAFE",
                "protocol_acked": False, "write_count": 0,
                "door_specific_ack_proven": False, "existing_ctpp_reused": False,
                "one_shot_sequence_sent": False, "reject_stage": "PREVIEW_NOT_READY",
            }, event_id=event_id)

        _LOGGER.warning(
            "Comelit Door dispatch requested door=%s listener_ready=%s running=%s",
            door,
            self.listener_ready,
            self.running,
        )
        async with self._door_lock:
            if not intent_current():
                return reject_intent()
            if not await self.async_wait_ready(timeout=30):
                result = {
                    "operation_id": None,
                    "door": door,
                    "state": "FAILED_SAFE",
                    "protocol_acked": False,
                    "write_count": None,
                    "door_specific_ack_proven": False,
                    "existing_ctpp_reused": False,
                    "one_shot_sequence_sent": False,
                    "automatic_retry_allowed": False,
                    "physical_effect_asserted": False,
                }
                return self._finalize_door_operation(result, event_id=event_id)

            if not intent_current():
                return reject_intent()
            process = self._process
            if process is None or not self._door_dispatch_allowed(process):
                result = {
                    "operation_id": None,
                    "door": door,
                    "state": "FAILED_SAFE",
                    "protocol_acked": False,
                    "write_count": None,
                    "door_specific_ack_proven": False,
                    "existing_ctpp_reused": False,
                    "one_shot_sequence_sent": False,
                    "automatic_retry_allowed": False,
                    "physical_effect_asserted": False,
                }
                return self._finalize_door_operation(result, event_id=event_id)

            # Diagnostics are scoped to this one-shot Door operation.
            # Clearing this mapping cannot cause a retry or protocol action.
            self._door_diagnostic = {}
            loop = asyncio.get_running_loop()
            future: asyncio.Future[str] = loop.create_future()
            self._door_result_future = future

            # Generate the operation id immediately before the irreversible
            # one-shot boundary. It is HA-local and is never caller supplied.
            operation_id = f"comelit-ha-{uuid4()}"
            preview_context = self._door_preview_context(process)
            # Use only the captured generation, never sample a replacement.
            preview_generation = (
                preview_intent[2] if preview_intent is not None and preview_intent[3] == "ACTIVE"
                else None
            )
            _LOGGER.warning(
                "Comelit Door attempt started operation_id=%s door=%s "
                "attached_media_open=%s attached_media_busy=%s listener_ready=%s "
                "preview_context=%s",
                operation_id,
                door,
                self.attached_media_open,
                self.attached_media_busy,
                self.listener_ready,
                preview_context,
            )

            # R63 binds the requested target to the existing SIGUSR1 one-shot
            # boundary through a root-only, exact-vocabulary control file.
            # Native consumes and unlinks it before any CTPP Door write.
            if not intent_current():
                self._door_result_future = None
                return reject_intent()
            if preview_generation is None:
                await self._hass.async_add_executor_job(_write_door_target, door)
            else:
                await self._hass.async_add_executor_job(
                    _write_door_target, door, preview_generation
                )
            signalled = False
            try:
                if intent_current() and self._door_dispatch_allowed(process):
                    os.kill(process.pid, signal.SIGUSR1)
                    signalled = True
            except ProcessLookupError:
                pass
            if not signalled:
                await self._hass.async_add_executor_job(_remove_door_target)
                self._door_result_future = None
                result = {
                    "operation_id": operation_id,
                    "door": door,
                    "state": "FAILED_SAFE",
                    "protocol_acked": False,
                    "write_count": None,
                    "door_specific_ack_proven": False,
                    "existing_ctpp_reused": False,
                    "one_shot_sequence_sent": False,
                    "automatic_retry_allowed": False,
                    "physical_effect_asserted": False,
                }
                return self._finalize_door_operation(result, event_id=event_id)

            try:
                state = await asyncio.wait_for(asyncio.shield(future), timeout=10)
            except TimeoutError:
                state = "UNKNOWN_OUTCOME"
                _LOGGER.warning(
                    "Comelit Door native result timeout operation_id=%s "
                    "attached_media_open=%s",
                    operation_id,
                    self.attached_media_open,
                )
            finally:
                if self._door_result_future is future:
                    self._door_result_future = None
                await self._hass.async_add_executor_job(_remove_door_target)

            diagnostic = dict(self._door_diagnostic)

            door_specific_ack_proven = (
                diagnostic.get("door_specific_ack_proven") is True
            )
            existing_ctpp_reused = (
                diagnostic.get("existing_ctpp_reused") is True
            )

            write_count = diagnostic.get("write_count")
            if (
                not isinstance(write_count, int)
                or isinstance(write_count, bool)
                or not 0 <= write_count <= 5
            ):
                write_count = None

            result = {
                "operation_id": operation_id,
                "door": door,
                "state": state,
                # ACKED is not sufficient by itself. The native profile
                # must also have proven a Door-specific acknowledgement.
                "protocol_acked": (
                    state == "ACKED"
                    and door_specific_ack_proven
                ),
                "write_count": write_count,
                "door_specific_ack_proven": door_specific_ack_proven,
                "existing_ctpp_reused": existing_ctpp_reused,
                "one_shot_sequence_sent": door_one_shot_sequence_sent(
                    state=state,
                    write_count=write_count,
                    existing_ctpp_reused=existing_ctpp_reused,
                    door_path=diagnostic.get("door_path"),
                    call_time_sequence_committed=diagnostic.get(
                        "call_time_sequence_committed"
                    ),
                    preview_time_sequence_committed=diagnostic.get(
                        "preview_time_sequence_committed"
                    ),
                ),
                "automatic_retry_allowed": False,
                "physical_effect_asserted": False,
            }
            result.update(diagnostic)

            # Diagnostics may add metadata, but may never replace fields
            # that were validated or normalized above.
            result["write_count"] = write_count
            result["door_specific_ack_proven"] = (
                door_specific_ack_proven
            )
            result["existing_ctpp_reused"] = existing_ctpp_reused
            result["one_shot_sequence_sent"] = door_one_shot_sequence_sent(
                state=state,
                write_count=write_count,
                existing_ctpp_reused=existing_ctpp_reused,
                door_path=result.get("door_path"),
                call_time_sequence_committed=result.get(
                    "call_time_sequence_committed"
                ),
                preview_time_sequence_committed=result.get(
                    "preview_time_sequence_committed"
                ),
            )

            # A raw ACKED state is never enough by itself.
            result["protocol_acked"] = (
                state == "ACKED"
                and result.get("door_specific_ack_proven") is True
            )

            _LOGGER.warning(
                "Comelit Door attempt completed operation_id=%s door=%s "
                "state=%s write_count=%s ack_proven=%s existing_ctpp_reused=%s "
                "attached_media_open=%s preview_context_start=%s preview_context_end=%s",
                operation_id,
                door,
                state,
                write_count,
                door_specific_ack_proven,
                existing_ctpp_reused,
                self.attached_media_open,
                preview_context,
                self._door_preview_context(process),
            )
            return self._finalize_door_operation(result, event_id=event_id)

    def _door_preview_context(self, process: asyncio.subprocess.Process | None) -> str:
        """Classify only exact current preview-owner evidence, not Door eligibility.

        Keep this read-only and bounded. An unconfirmed terminal or another
        process is never classified as idle. No generation, connection id,
        signalling payload or addresses are logged.
        """
        owner = getattr(self, "_preview_owner", None)
        if owner is None or (owner.finished.is_set() and owner.released):
            return "NONE"
        if process is None or owner.process is not process or process is not getattr(self, "_process", None):
            return "FOREIGN"
        if owner.finished.is_set() or process.returncode is not None:
            return "UNCERTAIN"
        if owner.stopping or owner.inactive.is_set() or owner.call_handoff:
            return "STOPPING"
        if owner.ready and owner.opened.is_set():
            return "ACTIVE"
        return "STARTING"

    def _door_dispatch_allowed(self, process: asyncio.subprocess.Process) -> bool:
        # READY can remain set while the current child drains its transport.
        proof = self._preview_admission_proof
        owner = getattr(self, "_preview_owner", None)
        recovery_pending = (
            owner is not None and owner.process is process
            and getattr(owner, "preview_recovery_requested", False)
            and getattr(owner, "preview_recovery_result", None) in {None, "ACCEPTED", "WRITE_FAILED"}
        )
        return (
            not recovery_pending and process is self._process and process.returncode is None
            and self.listener_ready and not self._stopping
            and not self._stop_unconfirmed
            and not (proof is not None and proof[0] is process and proof[1] == "rotation")
        )

    async def _async_run_once(self) -> None:
        try:
            await self._async_run_cycle()
        except asyncio.CancelledError:
            raise
        except (
            ComelitRingRuntimeError,
            ComelitCloudError,
            ComelitOAuthError,
            ComelitSdpError,
        ) as exc:
            self._last_error = str(exc)
            if self._call_state_tracker().fail_active("listener_failure"):
                self._notify_status()
            if (
                isinstance(exc, ComelitRingRuntimeError)
                and str(exc).startswith(
                    ("native_exit:", "native_exited_before_offer:")
                )
            ):
                _LOGGER.error(
                    "Comelit ring listener stopped: %s; safe_native_markers=%s",
                    exc,
                    self._public_native_failure_markers(),
                )
            else:
                _LOGGER.error("Comelit ring listener stopped: %s", exc)
        except Exception as exc:
            self._last_error = f"unexpected:{type(exc).__name__}"
            if self._call_state_tracker().fail_active("listener_failure"):
                self._notify_status()
            _LOGGER.exception("Unexpected Comelit ring listener failure")
        finally:
            self._cancel_call_state_timeout()
            if (
                self._last_error is None
                and self._call_state_tracker().fail_active("listener_stopped_during_call")
            ):
                self._notify_status()
            if not self._stop_unconfirmed:
                self._process = None
            self._listener_ready.clear()
            self._attached_media_busy.clear()
            self._attached_media_open.clear()
            self._attached_call_handoff = False
            future = self._door_result_future
            if future is not None and not future.done():
                future.set_result("UNKNOWN_OUTCOME")
            await self._hass.async_add_executor_job(_remove_helper_secret)

    async def _async_run_cycle(self) -> None:
        await self._hass.async_add_executor_job(_native_gate)
        await self._hass.async_add_executor_job(
            _prepare_helper_secret, self._vip_token
        )

        child_env = _native_child_env()
        child_env["COMELIT_MEDIA_RESERVATION"] = self._hass.config.path(
            ".storage", "comelit.media-reservation"
        )

        process = await asyncio.create_subprocess_exec(
            str(_NATIVE_BINARY),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env=child_env,
        )
        self._process = process
        self._stop_unconfirmed = False
        reader_task = self._entry.async_create_background_task(
            self._hass,
            self._async_read_output(process),
            "comelit ring helper output",
        )

        try:
            offer_wait = asyncio.create_task(self._offer_ready.wait())
            process_wait = asyncio.create_task(process.wait())
            done, pending = await asyncio.wait(
                {offer_wait, process_wait},
                timeout=15,
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in pending:
                task.cancel()

            if offer_wait not in done or not offer_wait.result():
                if process.returncode is not None:
                    self._capture_native_failure(process.returncode)
                    raise ComelitRingRuntimeError(
                        f"native_exited_before_offer:{process.returncode}"
                    )
                raise ComelitRingRuntimeError("offer_timeout")

            raw_offer = await self._hass.async_add_executor_job(_read_offer)
            comelit_offer = transform_offer(raw_offer).decode("ascii")
            oauth_access_token = await self._oauth.async_get_access_token()
            try:
                remote = await async_negotiate_p2p(
                    self._session,
                    device_uuid=self._device_uuid,
                    vip_token=self._vip_token,
                    oauth_access_token=oauth_access_token,
                    offer_sdp=comelit_offer,
                )
            except ComelitCloudHttpError as exc:
                if exc.status != 401:
                    raise
                # A 401 is still before any Door one-shot boundary. Refresh
                # OAuth once and retry only the cloud P2P bootstrap request.
                oauth_access_token = await self._oauth.async_get_access_token(
                    force_refresh=True
                )
                remote = await async_negotiate_p2p(
                    self._session,
                    device_uuid=self._device_uuid,
                    vip_token=self._vip_token,
                    oauth_access_token=oauth_access_token,
                    offer_sdp=comelit_offer,
                )
            await self._hass.async_add_executor_job(_write_remote, remote)

            process_completion = asyncio.create_task(
                process.wait(),
                name="wait Comelit ring helper",
            )
            done, _ = await asyncio.wait(
                {process_completion, reader_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if reader_task in done and process_completion not in done:
                reader_error = reader_task.exception()
                if reader_error is not None:
                    raise ComelitRingRuntimeError(
                        f"native_reader_failed:{type(reader_error).__name__}"
                    ) from reader_error
                try:
                    rc = await asyncio.wait_for(
                        asyncio.shield(process_completion),
                        timeout=0.5,
                    )
                except TimeoutError as exc:
                    raise ComelitRingRuntimeError("native_reader_stopped") from exc
            else:
                rc = await process_completion

            try:
                await asyncio.wait_for(asyncio.shield(reader_task), timeout=2.0)
            except TimeoutError as exc:
                raise ComelitRingRuntimeError("native_reader_stuck_after_exit") from exc
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if rc == 0:
                    raise ComelitRingRuntimeError(
                        f"native_reader_failed:{type(exc).__name__}"
                    ) from exc
                _LOGGER.warning(
                    "Comelit ring output reader failed while native exited; "
                    "reader_failure=%s rc=%s",
                    type(exc).__name__,
                    rc,
                )
            proof = getattr(self, "_preview_admission_proof", None)
            if proof is not None and proof[0] is process and proof[1] == "rotation":
                _LOGGER.info("Comelit native rotation process outcome exit_code=%d", rc)
            if rc != 0 and not self._stopping:
                self._capture_native_failure(rc)
                raise ComelitRingRuntimeError(f"native_exit:{rc}")
        finally:
            if getattr(self, "_preview_control_process", None) is process:
                self._preview_control_process = None
                self._preview_admission_proof = None
                self._notify_status()
                for owner in (self._preview_owner, self._attached_owner):
                    if owner is not None and owner.process is process and not owner.finished.is_set():
                        if owner.terminal_cause is None:
                            owner.terminal_cause = "PROCESS_EXIT"
                        owner.finish(released=False)
            if process.returncode is None:
                self._stopping = True
                stopped = await self._async_stop_native_process(process)
                if not stopped:
                    self._last_native_failure_markers = list(self._native_marker_tail)
                    # Keep the handle: the caller must not lose the identity of
                    # a helper that may still be alive.
                    self._stop_unconfirmed = True
                    raise ComelitRingRuntimeError("runtime_stop_not_confirmed")
            if not reader_task.done():
                reader_task.cancel()
                try:
                    await reader_task
                except asyncio.CancelledError:
                    pass

    async def _async_read_output(self, process: asyncio.subprocess.Process) -> None:
        if process.stdout is None:
            raise ComelitRingRuntimeError("native_stdout_missing")

        if not hasattr(self, "_shadow_hook"):
            self._shadow_hook = RingShadowHook(None, SHADOW_OWNER_LISTENER)
        shadow_previous_line: str | None = None
        ring_generation = 0
        native_generation = 0
        dispatched_generation = 0
        scoped_ring = False
        pending_ring: dict[str, object] | None = None
        while True:
            raw = await process.stdout.readline()
            if not raw:
                if getattr(self, "_process", None) is process:
                    self._call_auto_due = None
                    self._observe_preview_admission(process, "P136_PREVIEW_CONTROL_CLOSED=true")
                    owner = getattr(self, "_preview_owner", None)
                    if owner is not None and owner.process is process and not owner.finished.is_set():
                        if owner.terminal_cause is None:
                            owner.terminal_cause = "OUTPUT_EOF"
                        owner.finish(released=False)
                self._shadow_hook.observe_line(shadow_previous_line)
                return
            line = raw.decode("utf-8", errors="replace").strip()
            current_process = getattr(self, "_process", None)
            if current_process is not None and current_process is not process:
                return
            if line.startswith("P139_AUDIO_"):
                self._observe_audio(process, line)
                continue
            if shadow_previous_line is not None:
                self._shadow_hook.observe_line(shadow_previous_line)
            shadow_previous_line = line
            old_owner = self.attached_media_owner
            self._observe_media_control(process, line)
            owner = self.attached_media_owner
            if (
                pending_ring is not None and owner is not None and owner is not old_owner
                and owner.generation == dispatched_generation
            ):
                self._entry.async_create_background_task(
                    self._hass,
                    self._async_start_ring_media(pending_ring, owner),
                    "comelit ring media scheduler",
                )
                pending_ring = None
            if line == "P128_CONTROL_READY=true":
                scoped_ring = True
            if line.startswith("P128_RING_ADOPTED="):
                scoped_ring = True
                ring_generation = parse_adopted_generation(line)
                if ring_generation > dispatched_generation:
                    pending_ring = None
                if ring_generation > native_generation:
                    native_generation = ring_generation
                    self._call_auto_due = None
                    self._call_auto_dispatched = False
                self._ring_lines.clear()
            self._remember_native_marker(line)
            self._media_diagnostics.observe_line(line)
            self._observe_canary_log_marker(line)
            self._observe_door_log_marker(line)
            self._record_r64_snapshot_marker(line)
            self._record_post_call_transport_marker(line)
            if (
                native_generation and current_process is process
                and getattr(self, "_attached_exit_control_process", None) is process
            ):
                native_marker = parse_native_call_marker(line, native_generation)
                if native_marker == "auto_due":
                    self._call_auto_due = (process, native_generation)
                    self.reconsider_call_auto_completion()
                elif native_marker == "released":
                    self._call_auto_due = None
                    self._call_auto_dispatched = True
            if (
                scoped_ring and dispatched_generation == native_generation
                and dispatched_generation and current_process is process
                and getattr(self, "_call_transport_process", None) is process
            ):
                tracker = self._call_state_tracker()
                changed = False
                call_marker = parse_native_call_marker(line, dispatched_generation)
                if call_marker == "answering":
                    changed = tracker.answer_acknowledged()
                elif call_marker == "bound":
                    changed = tracker.answer_bound()
                    if changed:
                        self._call_auto_due = None
                        self._cancel_call_state_timeout()
                elif call_marker == "answer_unconfirmed":
                    changed = tracker.fail_active("answer_unconfirmed")
                elif call_marker == "exit_sent":
                    changed = tracker.release_flushed()
                elif call_marker == "hangup_unconfirmed":
                    changed = tracker.fail_active("hangup_unconfirmed")
                if changed:
                    self._notify_status()
                    if owner is not None and owner.generation == dispatched_generation:
                        owner.set_audio_call_phase(tracker.state)
            if (
                scoped_ring and dispatched_generation
                and current_process is process
                and getattr(self, "_call_transport_process", None) is process
                and parse_native_call_marker(line, dispatched_generation) == "released"
            ):
                pending_ring = None
                self._cancel_call_state_timeout()
                if self._call_state_tracker().remote_release():
                    if (owner is not None and owner.process is process
                            and owner.generation == dispatched_generation):
                        owner.set_audio_call_phase("idle")
                        owner.call_ended.set()
                    self._call_transport_process = None
                    self._attached_call_handoff = True
                    self._notify_status()
            elif (
                not scoped_ring and line == "R37_REMOTE_RELEASE_OBSERVED=true"
            ):
                # Legacy diagnostic reader fixtures have no call attribution.
                self._attached_media_open.clear()
                self._attached_call_handoff = self._call_state_tracker().active
            if (
                line == "R64_POST_CALL_SNAPSHOT=true"
                or line == "P116_NATIVE_EXIT_INTENTIONAL_STOP=true"
                or line.startswith("P116_NATIVE_FAILURE_COUNT=")
            ):
                self._emit_post_call_transport_state_once()

            if line == "ICE_GATHER=PASS":
                self._offer_ready.set()
                continue

            if line in {
                "P135_TRANSPORT_GUARD=PASS",
                "P135_RESERVATION_RECOVERY=NO_STALE",
                "P135_RESERVATION_RECOVERY=LOCAL_STALE_CLEARED",
            }:
                _LOGGER.info("Comelit native admission: %s", line)
                continue
            if line in {
                "P135_TRANSPORT_GUARD=BLOCKED",
                "P135_RESERVATION_RECOVERY=BLOCKED",
            }:
                _LOGGER.warning("Comelit native admission: %s", line)
                continue

            if line in {
                "P136_LISTENER_ROTATION=DEFERRED",
                "P136_LISTENER_ROTATION=DRAINED",
                "P136_LISTENER_ROTATION=IDLE",
                "PSEUDOTCP_GRACEFUL_CLOSE_REQUESTED=true",
                "PSEUDOTCP_GRACEFUL_CLOSE_COMPLETE=true",
                "PSEUDOTCP_GRACEFUL_CLOSE_COMPLETE=false",
                "PSEUDOTCP_GRACEFUL_CLOSE_TIMEOUT=true",
            }:
                _LOGGER.info("Comelit native listener: %s", line)
                continue
            if line == "P136_LISTENER_ROTATION=BOUND_EXPIRED":
                _LOGGER.warning("Comelit native listener: %s", line)
                continue

            if line == "V4_RING_LISTENER_READY=true":
                self._listener_ready.set()
                self._notify_status()
                _LOGGER.info(
                    "Comelit ring listener READY for persistent 3300s cycle"
                )
                continue

            if line == "R42_MEDIA_CHANNEL_ALLOCATED=true":
                if getattr(self, "_preview_control_process", None) is not process:
                    self._attached_media_busy.set()
                _LOGGER.info("Comelit attached inbound media channel allocated")
                continue

            if line == "R42_ATTACHED_MEDIA_ACTIVE=true":
                if getattr(self, "_preview_control_process", None) is process:
                    continue
                owner = self.attached_media_owner
                if owner is not None:
                    if owner.process is not process or owner.stopping or owner.finished.is_set():
                        continue
                    owner.ready = True
                    owner.opened.set()
                self._attached_call_handoff = False
                self._attached_media_busy.set()
                self._attached_media_closed.clear()
                self._attached_media_open.set()
                self._notify_status()
                _LOGGER.info("Comelit attached inbound media ACTIVE")
                continue

            if line == "R42_MEDIA_CHANNEL_CLOSED=true":
                if self.attached_media_owner is None:
                    self._attached_media_busy.clear()
                    self._attached_media_open.clear()
                    self._attached_media_closed.set()
                    self._notify_status()
                    _LOGGER.info("Comelit attached inbound media CLOSED")
                continue

            door_marker = parse_native_door_marker(line)
            if door_marker is not None:
                if door_marker.kind == "result":
                    state = door_marker.value
                    future = self._door_result_future
                    if future is not None and not future.done():
                        future.set_result(state)
                    _LOGGER.warning("Comelit Door protocol result: %s", state)
                elif door_marker.warning == "reject_stage":
                    _LOGGER.warning("Ignoring malformed Comelit Door reject stage")
                elif door_marker.warning == "malformed":
                    _LOGGER.warning("Ignoring malformed Comelit Door diagnostic: %s", line)
                elif door_marker.key is not None:
                    self._door_diagnostic[door_marker.key] = door_marker.value
                continue

            if not is_ring_marker(line):
                continue
            batch = collect_ring_line(self._ring_lines, line)
            if batch is None:
                continue
            self._ring_lines = []

            try:
                ring = parse_v4_safe_ring(batch)
            except RingObservationError as exc:
                _LOGGER.warning(
                    "Ignoring malformed Comelit ring observation: %s",
                    type(exc).__name__,
                )
                continue

            if ring is None or (scoped_ring and ring_generation <= dispatched_generation):
                continue
            event = ring.as_dict()
            # Record actual child identity before publishing the call state.
            # Unscoped/unknown ownership is deliberately not recovery proof.
            self._call_transport_process = (
                process if scoped_ring and current_process is process else None
            )
            emitted = await self._async_emit_ring_event(event)
            if scoped_ring:
                dispatched_generation = ring_generation
                pending_ring = emitted
            _LOGGER.warning(
                "Comelit ring event emitted: door=%s source=%s",
                ring.door,
                ring.source,
            )
