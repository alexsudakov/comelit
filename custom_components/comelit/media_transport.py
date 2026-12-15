from __future__ import annotations

import asyncio
import sys
from collections.abc import Callable
import hashlib
import logging
import os
from pathlib import Path
import platform
import re
import signal
import time
from uuid import uuid4
from typing import TYPE_CHECKING

from aiohttp import ClientSession
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .cloud import ComelitCloudError, async_negotiate_p2p
from .const import EVENT_DOOR_OPERATION
from .h264_recovery import H264RecoveryRtpShim
from .latency_timeline import (
    CameraRequestLatencyTimeline,
    G0_NATIVE_PROCESS_START_MONOTONIC_MS,
    G1_NICE_AGENT_READY_MONOTONIC_MS,
    G2_GATHER_CALL_MONOTONIC_MS,
    G3_FIRST_HOST_CANDIDATE_MONOTONIC_MS,
    G3_HOST_CANDIDATE_COUNT,
    G4_FIRST_SRFLX_CANDIDATE_MONOTONIC_MS,
    G4_SRFLX_CANDIDATE_COUNT,
    G5_GATHER_DONE_MONOTONIC_MS,
    G6_OFFER_WRITTEN_MONOTONIC_MS,
    GATHER_INITIAL_TIMEOUT_RESTORED_MS,
    GATHER_INITIAL_TIMEOUT_SET_MS,
    RSP_LOADED_MONOTONIC_MS,
    RSP_VISIBLE_MONOTONIC_MS,
    T04_TRANSPORT_START_BEGIN,
    T05_ICE_GATHER_DONE,
    T06_CLOUD_NEGOTIATE_BEGIN,
    T07_REMOTE_SDP_READY,
    T08_ICE_CONNECTED,
    T08B_ICE_READY,
    T09_PSEUDOTCP_OPEN,
    T10_CTPP_READY,
    T11_SIGNALING_ARMED,
    T12_SELF_ACTIVATION_SENT,
    T13_RTPC_BEGIN,
    T14_RTPC_CONTROL_COMPLETE,
    T15_MEDIA_ACTIVE,
    T16_FIRST_VIDEO_RTP,
    T17_FIRST_DECODABLE_FRAME,
)
from .media_diagnostics import MediaProgressDiagnostics
from .oauth import ComelitOAuthError, ComelitOAuthManager
from .ring_observation import RingObservationBuffer
from .ring_probe_log import RING_PROBE_OWNER_MEDIA, RingProbeDisclosure
from .ring_shadow import RingShadowController, RingShadowHook, SHADOW_OWNER_MEDIA
from .ring_episode import RingEpisodeLedger
from .sdp import ComelitSdpError, transform_offer

if TYPE_CHECKING:
    from .runtime import ComelitRingRuntime, NativeMediaReservation

_LOGGER = logging.getLogger(__name__)

_NATIVE_ROOT = Path(__file__).resolve().parent / "native"
_MEDIA_NATIVE_BINARY = _NATIVE_ROOT / "comelit-media"
_NATIVE_LIB = _NATIVE_ROOT / "lib"
_HELPER_SECRETS = Path("/root/.config/comelit/secrets.env")
_MEDIA_RUN_DIR = Path("/run/comelit-media")
_MEDIA_OFFER_FILE = _MEDIA_RUN_DIR / "offer.sdp"
_MEDIA_REMOTE_FILE = _MEDIA_RUN_DIR / "remote.sdp"
_MEDIA_STOP_FILE = _MEDIA_RUN_DIR / "stop"
_MEDIA_LOCAL_SDP_FILE = _MEDIA_RUN_DIR / "local-rtp.sdp"
_MEDIA_STARTUP_WINDOW_SECONDS = 45.0
_EXECUTOR_JOIN_TIMEOUT_SECONDS = 2.0
_MEDIA_TEARDOWN_UNCONFIRMED_REASON = "media_teardown_not_confirmed"
_MEDIA_STOP_MARKER_UNCONFIRMED_REASON = "media_stop_marker_not_confirmed"

_MEDIA_LOCAL_SDP_READY_REASON = "local_sdp_ready_timeout"

MEDIA_NATIVE_BINARY_SHA256 = (
    "b046e50bc9927c8947e9811cee20276d945c989389abe5ac37a6ee46a5416dab"
)
MEDIA_VIDEO_RTP_PORT = 17899
MEDIA_VIDEO_HA_RTP_PORT = 17999
MEDIA_VIDEO_MINIAPP_RTP_PORT = 18099
MEDIA_AUDIO_RTP_PORT = 17808
_PREVIEW_VIDEO_RTP_PORT = 18199
_PREVIEW_VIDEO_HA_RTP_PORT = 18299
_PREVIEW_AUDIO_RTP_PORT = 18108

_HEX32_RE = re.compile(r"^[0-9A-Fa-f]{32}$")
_NATIVE_ENV_PASSTHROUGH = frozenset({"HOME", "LANG", "LC_ALL", "TZ", "SSL_CERT_FILE", "SSL_CERT_DIR"})
_SUPPORTED_NATIVE_ARCHITECTURES = frozenset({"x86_64", "amd64"})
_MEDIA_NATIVE_MARKER_KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]{2,79}$")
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
_MEDIA_NATIVE_MARKER_SAFE_VALUE_RE = re.compile(
    r"^(?:PASS|FAIL|true|false|READY|OPEN|CLOSED|ACTIVE_MEDIA_SINGLE|"
    r"UNKNOWN_OUTCOME|REJECTED|REJECTED_NOT_READY|FAILED_SAFE|EXPECTED_TERMINAL_SHUTDOWN|"
    r"SIGNAL_STAGE|MEDIA_FORWARDING|RTPC_STAGE|PSEUDOTCP|GRACEFUL_STOP|CTPP|"
    r"TX_PENDING|REFRESH_OUTSTANDING|REFRESH_FAIL_CLOSED|INITIAL_001A|"
    r"DOOR_INFLIGHT|DOOR_ALREADY_SENT|"
    r"CALL_INIT|DEVICE_TO_CLIENT|ABSENT|AMBIGUOUS|DEFERRED|STRUCTURAL_ACK|STATE_SCOPED_STRUCTURAL|"
    r"FATAL|NONE|[0-9]{1,20}|[0-9]{1,3}(?:,[0-9]{1,3}){0,127})$"
)
_P122_DOOR_REJECT_GATES = {
    "SIGNAL_STAGE",
    "MEDIA_FORWARDING",
    "RTPC_STAGE",
    "PSEUDOTCP",
    "GRACEFUL_STOP",
    "CTPP",
    "TX_PENDING",
    "REFRESH_OUTSTANDING",
    "REFRESH_FAIL_CLOSED",
    "INITIAL_001A",
    "DOOR_INFLIGHT",
    "DOOR_ALREADY_SENT",
}
_MEDIA_NATIVE_MARKER_PREFIXES = (
    "ICE_",
    "REMOTE_SDP_",
    "PSEUDOTCP_",
    "CONVERSATION_",
    "SELECTED_PAIR_",
    "V4_",
    "V4_RING_",
    "P12_",
    "CTPP_",
    "ENTRANCE_",
    "SELF_ACTIVATION_",
    "SECOND_001A_",
    "CLIENT_VIDEO_",
    "DEVICE_VIDEO_",
    "P78_",
    "P80_",
    "P116_",
    "VIDEO_",
    "AUDIO_",
    "LAST_",
    "RX_",
    "RTP_",
    "P122_",
    # R65 bounded same-session periodic refresh (research/media/v1
    # entrance_p116_r65_production_media_refresh_transform.py, composed on
    # the live-proven R27 repeat-0x001A candidate).
    "R27_",
    "R65_",
    "REFRESH_",
)
_MEDIA_NATIVE_MARKER_TAIL_LIMIT = 40
_MEDIA_NATIVE_P116_MARKER_TAIL_LIMIT = 20
_MEDIA_NATIVE_PROTOCOL_MARKER_LIMIT = 80
_MEDIA_NATIVE_REFRESH_MARKERS = {
    "REFRESH_SENT_COUNT": ("refresh_sent_count", "int"),
    "REFRESH_INDEX": ("refresh_last_index", "int"),
    "REFRESH_CADENCE_SECONDS": ("refresh_cadence_seconds", "int"),
    "REFRESH_MONOTONIC_MS": ("refresh_last_monotonic_ms", "int"),
    "REFRESH_OVERLAP": ("refresh_overlap", "bool"),
    "REFRESH_RETRY": ("refresh_retry", "bool"),
    "REFRESH_FAIL_CLOSED": ("refresh_fail_closed", "bool"),
}
_MEDIA_NATIVE_ACK_MARKERS = {
    "P80_DEVICE_ACK_000A_OBSERVED": "p80_device_ack_000a_observed",
    "P80_DEVICE_ACK_001A_OBSERVED": "p80_device_ack_001a_observed",
}
_MEDIA_NATIVE_PROTOCOL_MARKER_PREFIXES = (
    "ICE_",
    "REMOTE_SDP_",
    "PSEUDOTCP_",
    "CONVERSATION_",
    "CTPP_",
    "V4_CTPP_",
    "V4_RING_",
    "P78_RTPC_",
    "P80_PREACTIVE_",
    "P80_DEVICE_",
    "P80_MEDIA_",
    "P80_VIDEO_RTP_PORT",
    "P80_AUDIO_RTP_PORT",
    "P80_VIDEO_RTP_FORWARDING",
    "P80_AUDIO_RTP_FORWARDING",
    "ENTRANCE_",
    "SELF_ACTIVATION_",
    "R27_",
    "R65_",
    "P122_",
    "REFRESH_",
    "SECOND_001A_",
)
_NATIVE_BINARY_IDENTITY_CACHE: tuple[tuple[int, int] | str, dict[str, object]] | None = (
    None
)
_NATIVE_BINARY_IDENTITY_LOGGED = False
_MEDIA_STATUS_NOTIFY_MIN_INTERVAL_SECONDS = 1.0

# Diagnostic-only: exact native stdout marker lines observed in existing live
# evidence (safety-poc/research/media/v1/P116_R30H_D_REPEAT_001A_LIVE_PROOF_RESULT.md)
# and confirmed present verbatim in the pinned native binary's string table,
# mapped to the first-observation latency boundary they stamp. Never used to
# drive control flow; only to timestamp an already-happening event.
#
# V4_CTPP_REGISTRATION=PASS (inside p12_tx_completed's P12_TX_V4_ACK_PAIR
# case) is the true CTPP registration completion. P78_CTPP_REGISTERED_REUSED
# is printed later, inside p78_begin_rtpc_control(), and marks the start of
# the RTPC control stage, not CTPP readiness.
_NATIVE_MARKER_LATENCY_BOUNDARIES = {
    "ICE_GATHER=PASS": T05_ICE_GATHER_DONE,
    "ICE_CONNECTED=PASS": T08_ICE_CONNECTED,
    "ICE_READY=PASS": T08B_ICE_READY,
    "PSEUDOTCP_OPEN=PASS": T09_PSEUDOTCP_OPEN,
    "V4_CTPP_REGISTRATION=PASS": T10_CTPP_READY,
    "ENTRANCE_SIGNALING_ARMED=true": T11_SIGNALING_ARMED,
    "ENTRANCE_SELF_ACTIVATION_SENT=PASS": T12_SELF_ACTIVATION_SENT,
    "P78_CTPP_REGISTERED_REUSED=true": T13_RTPC_BEGIN,
    "P78_RTPC_SIGNALING_RESULT=PASS": T14_RTPC_CONTROL_COMPLETE,
    "P80_MEDIA_ACTIVE=true": T15_MEDIA_ACTIVE,
    "P80_VIDEO_RTP_FORWARDING=PASS": T16_FIRST_VIDEO_RTP,
}

# Diagnostic-only: the P119 native gathering-stage stage markers (integer
# monotonic ms or counts, never IPs/candidates/ports/credentials/SDP -- see
# safety-poc/research/door/v1_5_7/comelit-v4-persistent-ctpp-door.c). Unlike
# _NATIVE_MARKER_LATENCY_BOUNDARIES above, these are NOT observation-time
# boundaries: the numeric value carried on the line itself is the native
# process's own monotonic timestamp/count, fed into the timeline verbatim via
# CameraRequestLatencyTimeline.mark_native() instead of loop.time().
_NATIVE_STAGE_MARKER_KEYS = (
    G0_NATIVE_PROCESS_START_MONOTONIC_MS,
    G1_NICE_AGENT_READY_MONOTONIC_MS,
    G2_GATHER_CALL_MONOTONIC_MS,
    G3_FIRST_HOST_CANDIDATE_MONOTONIC_MS,
    G3_HOST_CANDIDATE_COUNT,
    G4_FIRST_SRFLX_CANDIDATE_MONOTONIC_MS,
    G4_SRFLX_CANDIDATE_COUNT,
    G5_GATHER_DONE_MONOTONIC_MS,
    G6_OFFER_WRITTEN_MONOTONIC_MS,
    RSP_VISIBLE_MONOTONIC_MS,
    RSP_LOADED_MONOTONIC_MS,
    # P121: gather-only stun-initial-timeout override markers.
    GATHER_INITIAL_TIMEOUT_SET_MS,
    GATHER_INITIAL_TIMEOUT_RESTORED_MS,
)
_NATIVE_STAGE_MARKER_RE = re.compile(
    r"^(" + "|".join(_NATIVE_STAGE_MARKER_KEYS) + r")=([0-9]{1,20})$"
)

_LOCAL_RTP_SDP = f"""v=0\r
o=- 0 0 IN IP4 127.0.0.1\r
s=Comelit entrance media\r
c=IN IP4 127.0.0.1\r
t=0 0\r
m=video {MEDIA_VIDEO_HA_RTP_PORT} RTP/AVP 99\r
a=rtpmap:99 H264/90000\r
a=fmtp:99 packetization-mode=1\r
a=recvonly\r
m=audio {MEDIA_AUDIO_RTP_PORT} RTP/AVP 8\r
a=rtpmap:8 PCMA/8000/1\r
a=recvonly\r
"""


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


class ComelitMediaTransportError(RuntimeError):
    """The native entrance media transport cannot complete safely."""


def _prepare_helper_secret(vip_token: str) -> None:
    if not _HEX32_RE.fullmatch(vip_token):
        raise ComelitMediaTransportError("vip_token_shape_invalid")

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


def _prepare_run_dir() -> None:
    _MEDIA_RUN_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(_MEDIA_RUN_DIR, 0o700)
    for path in (
        _MEDIA_OFFER_FILE,
        _MEDIA_REMOTE_FILE,
        _MEDIA_STOP_FILE,
        _MEDIA_LOCAL_SDP_FILE,
    ):
        try:
            path.unlink()
        except FileNotFoundError:
            pass


def _read_offer() -> bytes:
    return _MEDIA_OFFER_FILE.read_bytes()


def _atomic_write(path: Path, data: bytes) -> None:
    _MEDIA_RUN_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_suffix(path.suffix + ".tmp")
    old_umask = os.umask(0o077)
    try:
        tmp.write_bytes(data)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    finally:
        os.umask(old_umask)
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass


def _write_remote(remote: str) -> None:
    _atomic_write(_MEDIA_REMOTE_FILE, remote.encode("utf-8"))


def _write_local_sdp() -> None:
    _atomic_write(_MEDIA_LOCAL_SDP_FILE, _LOCAL_RTP_SDP.encode("ascii"))


def _write_preview_sdp() -> None:
    sdp = _LOCAL_RTP_SDP.replace(
        f"m=video {MEDIA_VIDEO_HA_RTP_PORT} ", f"m=video {_PREVIEW_VIDEO_HA_RTP_PORT} "
    ).replace(f"m=audio {MEDIA_AUDIO_RTP_PORT} ", f"m=audio {_PREVIEW_AUDIO_RTP_PORT} ")
    _MEDIA_RUN_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    _atomic_write(_MEDIA_LOCAL_SDP_FILE, sdp.encode("ascii"))


def _remove_local_sdp() -> None:
    try:
        _MEDIA_LOCAL_SDP_FILE.unlink()
    except FileNotFoundError:
        pass


def _touch_stop() -> None:
    _MEDIA_RUN_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    _MEDIA_STOP_FILE.touch(mode=0o600, exist_ok=True)
    os.chmod(_MEDIA_STOP_FILE, 0o600)


def _consume_marker_result(task: asyncio.Task[None]) -> None:
    """Retrieve a finished marker job's result without changing its outcome."""

    if task.cancelled():
        return
    try:
        task.exception()
    except asyncio.CancelledError:
        pass


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _native_binary_identity_diagnostics() -> dict[str, object]:
    global _NATIVE_BINARY_IDENTITY_CACHE, _NATIVE_BINARY_IDENTITY_LOGGED

    try:
        stat = _MEDIA_NATIVE_BINARY.stat()
        cache_key: tuple[int, int] | str = (stat.st_size, stat.st_mtime_ns)
    except OSError:
        cache_key = "unreadable"

    if (
        _NATIVE_BINARY_IDENTITY_CACHE is not None
        and _NATIVE_BINARY_IDENTITY_CACHE[0] == cache_key
    ):
        return dict(_NATIVE_BINARY_IDENTITY_CACHE[1])

    actual_sha256 = "unreadable"
    if cache_key != "unreadable":
        try:
            actual_sha256 = _sha256_file(_MEDIA_NATIVE_BINARY)
        except OSError:
            actual_sha256 = "unreadable"

    diagnostics: dict[str, object] = {
        "native_binary_sha256": actual_sha256,
        "native_binary_expected_sha256": MEDIA_NATIVE_BINARY_SHA256,
        "native_binary_sha256_match": actual_sha256 == MEDIA_NATIVE_BINARY_SHA256,
    }
    _NATIVE_BINARY_IDENTITY_CACHE = (cache_key, diagnostics)
    if not _NATIVE_BINARY_IDENTITY_LOGGED:
        _NATIVE_BINARY_IDENTITY_LOGGED = True
        _LOGGER.info(
            "Comelit native media identity: "
            "native_binary_sha256=%s native_binary_expected_sha256=%s "
            "native_binary_sha256_match=%s",
            diagnostics["native_binary_sha256"],
            diagnostics["native_binary_expected_sha256"],
            diagnostics["native_binary_sha256_match"],
        )
    return dict(diagnostics)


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
        raise ComelitMediaTransportError("unsupported_native_architecture")
    if not _MEDIA_NATIVE_BINARY.is_file():
        raise ComelitMediaTransportError("media_native_binary_missing")
    try:
        actual_sha256 = _sha256_file(_MEDIA_NATIVE_BINARY)
    except OSError as exc:
        raise ComelitMediaTransportError("media_native_binary_sha256_unreadable") from exc
    if actual_sha256 != MEDIA_NATIVE_BINARY_SHA256:
        raise ComelitMediaTransportError("media_native_binary_sha256_mismatch")
    if not _NATIVE_LIB.is_dir():
        raise ComelitMediaTransportError("native_library_dir_missing")
    if not os.access(_MEDIA_NATIVE_BINARY, os.X_OK):
        try:
            os.chmod(_MEDIA_NATIVE_BINARY, 0o700)
        except OSError as exc:
            raise ComelitMediaTransportError("media_native_binary_chmod_failed") from exc
    if not os.access(_MEDIA_NATIVE_BINARY, os.X_OK):
        raise ComelitMediaTransportError("media_native_binary_not_executable")


class ComelitEntranceMediaTransport:
    """Bridge on-demand Entrance media into HA Stream.

    Integration setup binds this bridge to the persistent listener. The
    standalone transport is kept for the historical native harnesses.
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
        runtime: ComelitRingRuntime | None = None,
        preview_dispatch_ready: Callable[[], bool] | None = None,
    ) -> None:
        self._runtime = runtime
        self._preview_dispatch_ready = preview_dispatch_ready
        self._preview_owner: NativeMediaReservation | None = None
        self._preview_sdp_write: asyncio.Future[None] | None = None
        self._preview_sdp_cleanup: asyncio.Future[None] | None = None
        self._preview_cleanup_complete = True
        self._preview_completed_owner: NativeMediaReservation | None = None
        self._preview_runtime_unsubscribe: Callable[[], None] | None = None
        self._hass = hass
        self._entry = entry
        self._session = session
        self._device_uuid = device_uuid
        self._vip_token = vip_token
        self._oauth = oauth
        self._task: asyncio.Task[None] | None = None
        self._reader_task: asyncio.Task[None] | None = None
        # Executor jobs cannot be cancelled once they started: cancelling the
        # Future that waits for one only detaches the wait. Both the stop
        # marker and the runtime-file cleanup are kept as tasks so a later
        # stop observes the same work instead of starting a second one.
        self._stop_signal_task: asyncio.Task[None] | None = None
        self._cleanup_task: asyncio.Task[None] | None = None
        self._process: asyncio.subprocess.Process | None = None
        self._offer_ready = asyncio.Event()
        self._media_active = asyncio.Event()
        self._local_sdp_ready_event = asyncio.Event()
        self._video_forwarding = asyncio.Event()
        self._audio_forwarding = asyncio.Event()
        self._stopping = False
        self._stop_calls_in_flight = 0
        self._last_error: str | None = None
        # Tri-state proof of the stop marker for the current owner:
        # ``None`` = no marker needed yet, ``True`` = the marker job completed,
        # ``False`` = it failed or outlived its bound.  Only ``True`` proves the
        # release; ``False`` stays sticky for every later stop of this owner so
        # a dead child is never mistaken for a released channel.
        self._stop_marker_confirmed: bool | None = None
        self._stop_marker_error: BaseException | None = None
        # Type name of a second runtime-file removal failure; the first one
        # stays primary in the raised error.
        self._teardown_secondary_error: str | None = None
        # Cleanup failure observed on one specific cycle task.  A later stop
        # must not attach a stale marker to a different, clean cycle.
        self._cycle_cleanup_failure: tuple[asyncio.Task[object] | None, BaseException] | None = None
        self._native_marker_tail: list[str] = []
        self._native_p116_marker_tail: list[str] = []
        self._native_protocol_markers: list[str] = []
        self._native_protocol_markers_seen_total: int = 0
        self._native_protocol_markers_evicted: int = 0
        self._native_refresh_diagnostics: dict[str, int | bool | None] = {}
        self._native_ack_diagnostics: dict[str, bool] = {}
        self._last_native_exit_code: int | None = None
        self._last_native_failure_markers: list[str] = []
        self._progress = MediaProgressDiagnostics()
        self._video_recovery_shim: H264RecoveryRtpShim | None = None
        self._status_listeners: set[Callable[[], None]] = set()
        self._status_notify_handle: asyncio.TimerHandle | None = None
        self._last_status_notify_monotonic: float | None = None
        self._latency_timeline: CameraRequestLatencyTimeline | None = None
        self._door_lock = asyncio.Lock()
        self._door_result_future: asyncio.Future[str] | None = None
        self._door_diagnostics: dict[str, object] = {}
        self._shadow_hook = RingShadowHook(ring_shadow, SHADOW_OWNER_MEDIA)
        self._ring_episode = RingEpisodeLedger()
        attach = getattr(ring_shadow, "attach_ring_episode", None)
        if callable(attach):
            attach(self._ring_episode)
        self._ring_probe_disclosure = RingProbeDisclosure(RING_PROBE_OWNER_MEDIA)
        self._ring_observation = RingObservationBuffer()
        self._ring_observed = False
        self._ring_observed_at = None

    @property
    def active(self) -> bool:
        if getattr(self, "_runtime", None) is not None:
            owner = self._preview_owner
            return owner is not None and owner.ready and owner.process.returncode is None
        process = self._process
        return (
            self._media_active.is_set()
            and process is not None
            and process.returncode is None
        )

    async def async_open_door(
        self,
        *,
        event_id: str | None = None,
    ) -> dict[str, object]:
        """Send one Entrance Door command on the active on-demand media CTPP."""
        if getattr(self, "_runtime", None) is not None:
            return await self._runtime.async_open_door("entrance", event_id=event_id)
        async with self._door_lock:
            process = self._process
            if (
                not self.active
                or process is None
                or process.returncode is not None
                or process.pid is None
            ):
                raise ComelitMediaTransportError("media_door_not_ready")

            operation_id = f"comelit-media-{uuid4()}"
            loop = asyncio.get_running_loop()
            future: asyncio.Future[str] = loop.create_future()
            self._door_result_future = future
            self._door_diagnostics = {
                "command_accepted": False,
                "queued": False,
                "sent": False,
                "write_count": None,
                "ack_observed": False,
                "relay_event_observed": False,
                "existing_ctpp_reused": False,
                "reject_gate": None,
            }

            _LOGGER.warning(
                "Comelit on-demand media Door attempt started "
                "operation_id=%s media_active=%s",
                operation_id,
                self.active,
            )

            try:
                os.kill(process.pid, signal.SIGUSR1)
            except OSError as exc:
                self._door_result_future = None
                raise ComelitMediaTransportError(
                    "media_door_signal_failed"
                ) from exc

            native_timeout = False
            try:
                state = await asyncio.wait_for(
                    asyncio.shield(future),
                    timeout=5.0,
                )
            except TimeoutError:
                native_timeout = True
                state = "UNKNOWN_OUTCOME"
                _LOGGER.warning(
                    "Comelit on-demand media Door native result timeout "
                    "operation_id=%s",
                    operation_id,
                )
            finally:
                if self._door_result_future is future:
                    self._door_result_future = None

            diagnostics = dict(self._door_diagnostics)
            diagnostic_write_count = diagnostics.get("write_count")
            write_count = (
                diagnostic_write_count
                if isinstance(diagnostic_write_count, int)
                and not isinstance(diagnostic_write_count, bool)
                else None
            )
            one_shot_sent = bool(
                diagnostics.get("sent") is True and write_count == 1
            )
            result: dict[str, object] = {
                "operation_id": operation_id,
                "door": "entrance",
                "path": "ON_DEMAND_MEDIA_SINGLE",
                "state": state,
                "protocol_acked": False,
                "door_specific_ack_proven": False,
                "ack_observed": diagnostics.get("ack_observed") is True,
                "relay_event_observed": (
                    diagnostics.get("relay_event_observed") is True
                ),
                "write_count": write_count,
                "existing_ctpp_reused": (
                    diagnostics.get("existing_ctpp_reused") is True
                ),
                "one_shot_sequence_sent": one_shot_sent,
                "automatic_retry_allowed": False,
                "physical_effect_asserted": False,
                "native_result_timeout": native_timeout,
            }
            if diagnostics.get("reject_gate") in _P122_DOOR_REJECT_GATES:
                result["reject_gate"] = diagnostics["reject_gate"]
            if event_id:
                result["event_id"] = event_id
            self._hass.bus.async_fire(EVENT_DOOR_OPERATION, dict(result))
            _LOGGER.warning(
                "Comelit on-demand media Door attempt completed "
                "operation_id=%s state=%s write_count=%s "
                "ack_observed=%s relay_event_observed=%s reject_gate=%s",
                operation_id,
                state,
                write_count,
                result["ack_observed"],
                result["relay_event_observed"],
                result.get("reject_gate"),
            )
            return result

    @property
    def local_sdp_path(self) -> Path:
        return _MEDIA_LOCAL_SDP_FILE

    @property
    def local_sdp_ready(self) -> bool:
        shim = self._video_recovery_shim
        return (
            self.active
            and shim is not None
            and shim.running
            and _MEDIA_LOCAL_SDP_FILE.is_file()
        )

    @property
    def video_forwarding(self) -> bool:
        return self._video_forwarding.is_set()

    @property
    def audio_forwarding(self) -> bool:
        return self._audio_forwarding.is_set()

    @property
    def video_packet_count(self) -> int:
        return self._progress.video_packet_count

    @property
    def audio_packet_count(self) -> int:
        return self._progress.audio_packet_count

    @property
    def last_video_progress_monotonic(self) -> float | None:
        return self._progress.last_video_progress_monotonic

    @property
    def last_audio_progress_monotonic(self) -> float | None:
        return self._progress.last_audio_progress_monotonic

    @property
    def video_last_packet_age_seconds(self) -> float | None:
        return self._progress.video_last_packet_age_seconds

    @property
    def audio_last_packet_age_seconds(self) -> float | None:
        return self._progress.audio_last_packet_age_seconds

    @property
    def video_recovery_shim_running(self) -> bool:
        shim = self._video_recovery_shim
        return shim is not None and shim.running

    def video_recovery_diagnostics(self) -> dict[str, int | str | bool | None]:
        shim = self._video_recovery_shim
        if shim is None:
            return {
                "video_recovery_shim_running": False,
                "video_recovery_input_packets": 0,
                "video_recovery_output_packets": 0,
                "video_recovery_eligible_nonidr_i_count": 0,
                "video_recovery_injected_count": 0,
                "video_recovery_existing_recovery_count": 0,
                "video_recovery_idr_count": 0,
                "video_recovery_unsupported_packet_count": 0,
                "video_recovery_malformed_count": 0,
                "video_recovery_last_error": None,
            }
        diagnostics = shim.diagnostics()
        return {
            "video_recovery_shim_running": diagnostics.running,
            "video_recovery_input_packets": diagnostics.input_packets,
            "video_recovery_output_packets": diagnostics.output_packets,
            "video_recovery_eligible_nonidr_i_count": diagnostics.eligible_nonidr_i_count,
            "video_recovery_injected_count": diagnostics.injected_count,
            "video_recovery_existing_recovery_count": diagnostics.existing_recovery_count,
            "video_recovery_idr_count": diagnostics.idr_count,
            "video_recovery_unsupported_packet_count": diagnostics.unsupported_packet_count,
            "video_recovery_malformed_count": diagnostics.malformed_count,
            "video_recovery_last_error": diagnostics.last_error,
        }

    async def async_prepare_native_identity_diagnostics(self) -> None:
        """Refresh native identity outside HA's event loop during entry setup."""
        if getattr(self, "_runtime", None) is None:
            await self._hass.async_add_executor_job(_native_binary_identity_diagnostics)

    def native_runtime_identity_diagnostics(self) -> dict[str, object]:
        """Return a cached snapshot: HA state attributes must not touch disk."""
        if getattr(self, "_runtime", None) is not None:
            return {"native_transport": "comelit-v4"}
        cache = _NATIVE_BINARY_IDENTITY_CACHE
        if cache is None:
            return {
                "native_binary_sha256": "not_checked",
                "native_binary_expected_sha256": MEDIA_NATIVE_BINARY_SHA256,
                "native_binary_sha256_match": False,
            }
        return dict(cache[1])

    def native_refresh_diagnostics(self) -> dict[str, int | bool | None]:
        diagnostics: dict[str, int | bool | None] = {
            "refresh_sent_count": None,
            "refresh_last_index": None,
            "refresh_cadence_seconds": None,
            "refresh_last_monotonic_ms": None,
            "refresh_overlap": None,
            "refresh_retry": None,
            "refresh_fail_closed": None,
        }
        diagnostics.update(self._native_refresh_diagnostics)
        return diagnostics

    def native_marker_diagnostics(self) -> dict[str, int | float | bool | None]:
        diagnostics = self.native_refresh_diagnostics()
        diagnostics.update(self._native_ack_diagnostics)
        return diagnostics

    @property
    def last_error(self) -> str | None:
        return self._last_error

    @property
    def last_native_exit_code(self) -> int | None:
        return self._last_native_exit_code

    @property
    def last_native_failure_markers(self) -> list[str]:
        return self._operator_native_markers(
            self._last_native_failure_markers[-_MEDIA_NATIVE_MARKER_TAIL_LIMIT:]
        )

    @staticmethod
    def _operator_native_markers(markers: list[str]) -> list[str]:
        """Qualify producer-wide stall evidence in operator-facing output."""
        projected = []
        for marker in markers:
            if marker.startswith("RX_STALLED="):
                marker = marker.replace("RX_STALLED=", "RX_STALLED_RAW=", 1)
            elif marker.startswith("RTP_STALL_SECONDS="):
                marker = marker.replace(
                    "RTP_STALL_SECONDS=", "RTP_STALL_SECONDS_RAW=", 1
                )
            projected.append(marker)
        return projected

    def set_latency_timeline(
        self, timeline: CameraRequestLatencyTimeline | None
    ) -> None:
        """Bind (or clear) the bounded diagnostic timeline for the next cold start.

        Diagnostic-only: never read by any lifecycle/safety decision here.
        Cleared in :meth:`async_stop` so it never leaks into an unrelated
        later session sharing this same transport instance.
        """
        self._latency_timeline = timeline

    def async_add_status_listener(self, callback: Callable[[], None]) -> Callable[[], None]:
        """Register a bounded diagnostics status listener and return its remover."""
        self._status_listeners.add(callback)
        runtime = getattr(self, "_runtime", None)
        subscribe = getattr(runtime, "async_add_status_listener", None)
        if callable(subscribe) and self._preview_runtime_unsubscribe is None:
            self._preview_runtime_unsubscribe = subscribe(self._notify_status_bounded)

        def remove() -> None:
            self._status_listeners.discard(callback)
            if not self._status_listeners:
                unsubscribe = getattr(self, "_preview_runtime_unsubscribe", None)
                if unsubscribe is not None:
                    unsubscribe()
                    self._preview_runtime_unsubscribe = None
                self._cancel_status_notify()

        return remove

    def _cancel_status_notify(self) -> None:
        handle = self._status_notify_handle
        if handle is not None:
            handle.cancel()
        self._status_notify_handle = None

    def _notify_status_now(self) -> None:
        self._status_notify_handle = None
        loop = asyncio.get_running_loop()
        self._last_status_notify_monotonic = loop.time()
        for callback in tuple(self._status_listeners):
            callback()
        if self.active and self._status_listeners:
            self._status_notify_handle = loop.call_later(
                _MEDIA_STATUS_NOTIFY_MIN_INTERVAL_SECONDS,
                self._notify_status_now,
            )

    def _notify_status_bounded(self) -> None:
        loop = asyncio.get_running_loop()
        now = loop.time()
        last = self._last_status_notify_monotonic
        if last is None or now - last >= _MEDIA_STATUS_NOTIFY_MIN_INTERVAL_SECONDS:
            self._cancel_status_notify()
            self._notify_status_now()
            return
        if self._status_notify_handle is None:
            delay = _MEDIA_STATUS_NOTIFY_MIN_INTERVAL_SECONDS - (now - last)
            self._status_notify_handle = loop.call_later(delay, self._notify_status_now)

    def _safe_native_marker(self, line: str) -> tuple[str, str] | None:
        if "=" not in line:
            return None
        key, value = line.split("=", 1)
        if not _MEDIA_NATIVE_MARKER_KEY_RE.fullmatch(key):
            return None
        if not key.startswith(_MEDIA_NATIVE_MARKER_PREFIXES):
            return None
        if (
            key in _RING_SHA_MARKER_KEYS
            and _RING_SHA_MARKER_VALUE_RE.fullmatch(value)
        ):
            _LOGGER.info("Comelit ring fingerprint marker; %s=%s", key, value)
            safe_value = "<redacted>"
        elif key in _RING_PROBE_MARKER_KEYS:
            # Owner-authorized bounded disclosure of the two probe scalars.
            # ``safe_value`` stays <redacted> so the value can never appear in
            # the marker tail, the protocol marker list or a success summary.
            disclosure = getattr(self, "_ring_probe_disclosure", None)
            if disclosure is None:
                disclosure = RingProbeDisclosure(RING_PROBE_OWNER_MEDIA)
                self._ring_probe_disclosure = disclosure
            probe_message = disclosure.observe(key, value)
            if probe_message is not None:
                _LOGGER.info("%s", probe_message)
            safe_value = "<redacted>"
        else:
            safe_value = (
                value
                if _MEDIA_NATIVE_MARKER_SAFE_VALUE_RE.fullmatch(value)
                else "<redacted>"
            )
        return key, f"{key}={safe_value}"

    def _observe_native_scalar_marker(self, key: str, marker: str) -> None:
        _marker_key, _sep, value = marker.partition("=")
        if value == "<redacted>":
            return
        refresh = _MEDIA_NATIVE_REFRESH_MARKERS.get(key)
        if refresh is not None:
            diagnostic_key, value_type = refresh
            if value_type == "bool":
                if value in {"true", "false"}:
                    self._native_refresh_diagnostics[diagnostic_key] = (
                        value == "true"
                    )
            elif value.isdigit():
                self._native_refresh_diagnostics[diagnostic_key] = int(value)
            return
        ack_key = _MEDIA_NATIVE_ACK_MARKERS.get(key)
        if ack_key is not None and value == "PASS":
            self._native_ack_diagnostics[ack_key] = True

    def _remember_native_marker(self, line: str) -> None:
        safe_marker = self._safe_native_marker(line)
        if safe_marker is None:
            return
        key, marker = safe_marker
        self._observe_native_scalar_marker(key, marker)
        if key in _RING_PROBE_MARKER_KEYS:
            return
        self._native_marker_tail.append(marker)
        if len(self._native_marker_tail) > _MEDIA_NATIVE_MARKER_TAIL_LIMIT:
            del self._native_marker_tail[:-_MEDIA_NATIVE_MARKER_TAIL_LIMIT]
        if key.startswith("P116_"):
            p116_tail = getattr(self, "_native_p116_marker_tail", None)
            if p116_tail is None:
                p116_tail = []
                self._native_p116_marker_tail = p116_tail
            p116_tail.append(marker)
            if len(p116_tail) > _MEDIA_NATIVE_P116_MARKER_TAIL_LIMIT:
                del p116_tail[:-_MEDIA_NATIVE_P116_MARKER_TAIL_LIMIT]
        if key.startswith(_MEDIA_NATIVE_PROTOCOL_MARKER_PREFIXES):
            self._native_protocol_markers_seen_total += 1
            self._native_protocol_markers.append(marker)
            overflow = (
                len(self._native_protocol_markers)
                - _MEDIA_NATIVE_PROTOCOL_MARKER_LIMIT
            )
            if overflow > 0:
                del self._native_protocol_markers[
                    :-_MEDIA_NATIVE_PROTOCOL_MARKER_LIMIT
                ]
                # Invariant: seen_total == len(_native_protocol_markers) + evicted.
                self._native_protocol_markers_evicted += overflow

    def _observe_latency_marker(self, line: str) -> None:
        timeline = self._latency_timeline
        if timeline is None:
            return
        boundary = _NATIVE_MARKER_LATENCY_BOUNDARIES.get(line)
        if boundary is not None:
            timeline.mark(boundary, asyncio.get_running_loop().time())
            return
        if line.startswith("P80_VIDEO_RTP_PACKETS="):
            # Parsed directly from this line rather than read from
            # self._progress: this runs before the existing
            # self._progress.update_marker(line) call below, so the
            # counter has not advanced for this line yet.
            raw_count = line[len("P80_VIDEO_RTP_PACKETS=") :]
            if raw_count.isdigit() and int(raw_count) > 0:
                timeline.mark(T16_FIRST_VIDEO_RTP, asyncio.get_running_loop().time())

    def _observe_native_stage_marker(self, line: str) -> None:
        timeline = self._latency_timeline
        if timeline is None:
            return
        match = _NATIVE_STAGE_MARKER_RE.fullmatch(line)
        if match is None:
            return
        timeline.mark_native(match.group(1), int(match.group(2)))

    def _capture_native_failure(self, returncode: int) -> None:
        self._last_native_exit_code = returncode
        hook = getattr(self, "_shadow_hook", None)
        if hook is not None:
            hook.note_native_exit(returncode)
        tail_markers = list(self._native_marker_tail)
        # P116 copies no longer in the shared tail were evicted from it, so
        # they are older than every tail entry and go first.
        markers = [
            marker
            for marker in getattr(self, "_native_p116_marker_tail", [])
            if marker not in tail_markers
        ]
        markers.extend(tail_markers)
        self._last_native_failure_markers = _bounded_chronological_markers(
            markers,
            _MEDIA_NATIVE_MARKER_TAIL_LIMIT,
            lambda key: key.startswith("P116_"),
        )

    def _native_protocol_marker_retention_evidence(self) -> str:
        first = "none"
        last = "none"
        if self._native_protocol_markers:
            first = self._native_protocol_markers[0].split("=", 1)[0]
            last = self._native_protocol_markers[-1].split("=", 1)[0]
        return (
            f"PROTOCOL_MARKERS_SEEN_TOTAL={self._native_protocol_markers_seen_total} "
            f"PROTOCOL_MARKERS_PRESERVED={len(self._native_protocol_markers)} "
            f"PROTOCOL_MARKERS_EVICTED={self._native_protocol_markers_evicted} "
            f"PROTOCOL_MARKER_FIRST_PRESERVED={first} "
            f"PROTOCOL_MARKER_LAST_PRESERVED={last}"
        )

    def _emit_native_success_summary(self) -> None:
        protocol_markers = list(dict.fromkeys(self._native_protocol_markers))
        p116_markers = list(dict.fromkeys(getattr(self, "_native_p116_marker_tail", [])))
        _LOGGER.info(
            "Comelit entrance media transport completed: "
            "protocol_native_markers=%s p116_native_markers=%s "
            "safe_native_markers=%s protocol_marker_retention=%s "
            "refresh_diagnostics=%s ack_diagnostics=%s",
            protocol_markers,
            p116_markers,
            self._operator_native_markers(
                list(dict.fromkeys(self._native_marker_tail))
            ),
            self._native_protocol_marker_retention_evidence(),
            self.native_refresh_diagnostics(),
            dict(self._native_ack_diagnostics),
        )

    @property
    def preview_owner(self) -> NativeMediaReservation | None:
        return getattr(self, "_preview_owner", None)

    @property
    def ring_observed(self) -> bool:
        """Whether the current session saw a confirmed Ring.

        Scoped to the session: the observation has to belong to the attempt
        that is running now.  It is used only to explain that session's end;
        it is not call identity and never starts a media session.
        """
        if getattr(self, "_runtime", None) is not None:
            owner = self.preview_owner
            return owner is not None and owner.call_handoff
        if not getattr(self, "_ring_observed", False):
            return False
        observed_at = getattr(self, "_ring_observed_at", None)
        started_at = getattr(self, "_session_started_at", None)
        if observed_at is None or started_at is None:
            return False
        return observed_at >= started_at

    def _observe_preview_progress(self, line: str) -> None:
        if line == "P80_VIDEO_RTP_FORWARDING=PASS":
            self._video_forwarding.set()
        elif line == "P80_AUDIO_RTP_FORWARDING=PASS":
            self._audio_forwarding.set()
        if self._progress.update_marker(line):
            self._notify_status_bounded()
        self._observe_latency_marker(line)

    @property
    def call_active(self) -> bool:
        return getattr(getattr(self, "_runtime", None), "call_active", False) is True

    @property
    def call_recovery_required(self) -> bool:
        return getattr(getattr(self, "_runtime", None), "call_recovery_required", False) is True

    @property
    def call_recovery_admission_confirmed(self) -> bool:
        return (
            self.call_recovery_required and self._preview_cleanup_confirmed
            and self._runtime.call_recovery_admission_confirmed
        )

    async def _async_start_preview(self) -> None:
        if self._stop_calls_in_flight:
            raise ComelitMediaTransportError(_MEDIA_TEARDOWN_UNCONFIRMED_REASON)
        if self.active:
            return
        if not self._preview_cleanup_complete or (
            self._preview_owner is not None and not self._preview_owner.released
            and not self.preview_local_recovery_confirmed
        ):
            raise ComelitMediaTransportError(_MEDIA_TEARDOWN_UNCONFIRMED_REASON)
        assert self._runtime is not None
        if self.call_recovery_required and not self.call_recovery_admission_confirmed:
            raise ComelitMediaTransportError("call_preview_admission_blocked")
        process = self._runtime.require_preview_admission()
        self._preview_cleanup_complete = False
        self._preview_completed_owner = None
        self._last_error = None
        self._progress.reset()
        self._video_forwarding.clear()
        self._audio_forwarding.clear()
        self._cancel_status_notify()
        self._last_status_notify_monotonic = None
        timeline = self._latency_timeline
        if timeline is not None:
            timeline.mark(T04_TRANSPORT_START_BEGIN, asyncio.get_running_loop().time())
        await self._async_start_video_recovery_shim()
        write = self._hass.async_add_executor_job(_write_preview_sdp)
        self._preview_sdp_write = write
        await asyncio.shield(write)

        if self._preview_dispatch_ready is not None and not self._preview_dispatch_ready():
            raise ComelitMediaTransportError("listener_preview_not_ready")
        previous = self._runtime.preview_media_owner
        try:
            owner = self._runtime.request_preview(
                self._observe_preview_progress, expected_process=process
            )
        except Exception:
            # A failed stdin write can already have allocated a reservation.
            # Keep that exact identity; do not recover using an older owner.
            attempted = self._runtime.preview_media_owner
            if attempted is not previous:
                self._preview_owner = attempted
            raise
        self._preview_owner = owner
        loop = asyncio.get_running_loop()

        def notify_terminal() -> None:
            if self._preview_owner is owner:
                self._notify_status_bounded()

        owner.terminal_notify = lambda: loop.call_soon(notify_terminal)
        try:
            await asyncio.wait_for(owner.opened.wait(), timeout=_MEDIA_STARTUP_WINDOW_SECONDS)
        except TimeoutError as exc:
            self._last_error = "media_active_timeout"
            raise ComelitMediaTransportError(self._last_error) from exc
        if not self.active:
            self._last_error = {
                "REJECTED_NOT_READY": "listener_preview_not_ready",
                "REJECTED_BUSY": "media_preview_owner_busy",
                "REJECTED_RESERVATION": "media_reservation_failed",
                "REJECTED": "media_start_not_confirmed",
            }.get(owner.terminal_cause, "media_preview_ended" if owner.inactive.is_set()
                  else "media_start_not_confirmed")
            raise ComelitMediaTransportError(self._last_error)

    @property
    def _preview_cleanup_confirmed(self) -> bool:
        return (
            getattr(self, "_preview_cleanup_complete", False)
            and not self._stop_calls_in_flight and self._video_recovery_shim is None
            and self._preview_sdp_write is None and self._preview_sdp_cleanup is None
        )

    @property
    def preview_teardown_confirmed(self) -> bool:
        # A completed detached stop may have cleared the active pointer.
        # Only the actual released reservation counts as remote terminal.
        owner = self._preview_owner or self._preview_completed_owner
        return (owner is not None and owner.released and self._preview_cleanup_confirmed
                and self._runtime is not None and self._runtime.preview_media_owner is owner)

    @property
    def preview_local_recovery_confirmed(self) -> bool:
        owner = self._preview_owner
        return (owner is not None and self._preview_cleanup_confirmed
                and self._runtime is not None
                and self._runtime.preview_local_recovery_confirmed(owner))

    async def _async_stop_preview(self) -> None:
        assert self._runtime is not None
        owner = self._preview_owner
        self._preview_cleanup_complete = False
        try:
            if owner is not None and not await self._runtime.async_stop_preview(owner):
                self._last_error = _MEDIA_TEARDOWN_UNCONFIRMED_REASON
                raise ComelitMediaTransportError(self._last_error)
        finally:
            self._cancel_status_notify()
            self._video_forwarding.clear()
            self._audio_forwarding.clear()
            await self._async_stop_video_recovery_shim()
            write = self._preview_sdp_write
            if write is not None:
                try:
                    await asyncio.shield(write)
                finally:
                    if write.done():
                        cleanup = self._preview_sdp_cleanup
                        if cleanup is None:
                            cleanup = self._hass.async_add_executor_job(_remove_local_sdp)
                            self._preview_sdp_cleanup = cleanup
                        await asyncio.shield(cleanup)
                        self._preview_sdp_write = None
                        self._preview_sdp_cleanup = None
            self._preview_cleanup_complete = True
        # Never discard an uncertain reservation. A released owner is retained
        # separately for a manager waiting on a timed-out cleanup.
        if owner is not None:
            self._preview_completed_owner = owner
        self._preview_owner = None

    async def async_start(self, panel: str) -> None:
        if panel != "entrance":
            raise ComelitMediaTransportError("unsupported_media_panel")
        if getattr(self, "_runtime", None) is not None:
            await self._async_start_preview()
            return
        if getattr(self, "_stop_calls_in_flight", 0):
            # A stop is still running: its verdict belongs to this owner, so a
            # new owner must not start underneath it — not even as a silent
            # no-op while the child is still active.
            raise ComelitMediaTransportError(_MEDIA_TEARDOWN_UNCONFIRMED_REASON)
        if self._stop_marker_unproven():
            # A stop for this owner ran but never proved the release: the
            # channel may still be held upstream, so no new owner is admitted
            # even when the child process and its tasks are already gone.
            raise ComelitMediaTransportError(_MEDIA_TEARDOWN_UNCONFIRMED_REASON)
        if self.active:
            return
        if self._task is not None and not self._task.done():
            raise ComelitMediaTransportError("media_transport_start_in_progress")
        cleanup = getattr(self, "_cleanup_task", None)
        if cleanup is not None and not self._cleanup_confirmed(cleanup):
            raise ComelitMediaTransportError(_MEDIA_TEARDOWN_UNCONFIRMED_REASON)

        self._stopping = False
        self._last_error = None
        self._stop_marker_confirmed = None
        self._stop_marker_error = None
        # A new owner starts with no marker job of its own: the previous job
        # (already resolved by the admission gate above) must not stand in as
        # proof for this owner's later stops.
        self._stop_signal_task = None
        self._native_marker_tail.clear()
        self._native_p116_marker_tail.clear()
        self._native_protocol_markers.clear()
        self._native_protocol_markers_seen_total = 0
        self._native_protocol_markers_evicted = 0
        self._native_refresh_diagnostics.clear()
        self._native_ack_diagnostics.clear()
        self._last_native_exit_code = None
        self._last_native_failure_markers = []
        self._cancel_status_notify()
        self._progress.reset()
        if getattr(self, "_ring_observation", None) is not None:
            self._ring_observation.reset()
        self._ring_observed = False
        self._ring_observed_at = None
        self._session_started_at = time.monotonic()
        self._last_status_notify_monotonic = None
        self._offer_ready.clear()
        self._media_active.clear()
        self._local_sdp_ready_event.clear()
        self._video_forwarding.clear()
        self._audio_forwarding.clear()
        self._video_recovery_shim = None
        timeline = self._latency_timeline
        if timeline is not None:
            timeline.mark(
                T04_TRANSPORT_START_BEGIN, asyncio.get_running_loop().time()
            )
        self._shadow_hook.note_state("media_transport_start")
        self._task = self._entry.async_create_background_task(
            self._hass,
            self._async_run_once(),
            "comelit entrance media transport",
        )

        active_wait = asyncio.create_task(self._media_active.wait())
        sdp_wait: asyncio.Task[bool] | None = None
        task = self._task
        loop = asyncio.get_running_loop()
        deadline = loop.time() + _MEDIA_STARTUP_WINDOW_SECONDS
        try:
            remaining = max(0.0, deadline - loop.time())
            done, _ = await asyncio.wait(
                {active_wait, task},
                timeout=remaining,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if task.done():
                await task
                raise ComelitMediaTransportError(
                    self._last_error or "media_transport_ended_before_active"
                )
            if active_wait not in done or not active_wait.result() or not self.active:
                raise ComelitMediaTransportError("media_active_timeout")

            remaining = max(0.0, deadline - loop.time())
            sdp_wait = asyncio.create_task(self._local_sdp_ready_event.wait())
            done, _ = await asyncio.wait(
                {sdp_wait, task},
                timeout=remaining,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if task.done():
                await task
                raise ComelitMediaTransportError(
                    self._last_error or "media_transport_ended_before_local_sdp"
                )
            if sdp_wait in done and sdp_wait.result() and self.local_sdp_ready:
                # Final admission check: a stop can start while this start was
                # waiting, and a successful start must never overlap it.
                if getattr(self, "_stop_calls_in_flight", 0) or (
                    self._stop_marker_unproven()
                ):
                    raise ComelitMediaTransportError(
                        _MEDIA_TEARDOWN_UNCONFIRMED_REASON
                    )
                return
            self._last_error = _MEDIA_LOCAL_SDP_READY_REASON
            raise ComelitMediaTransportError(_MEDIA_LOCAL_SDP_READY_REASON)
        except Exception:
            await self.async_stop()
            raise
        finally:
            if not active_wait.done():
                active_wait.cancel()
                try:
                    await active_wait
                except asyncio.CancelledError:
                    pass
            if sdp_wait is not None and not sdp_wait.done():
                sdp_wait.cancel()
                try:
                    await sdp_wait
                except asyncio.CancelledError:
                    pass

    async def async_stop(self) -> None:
        """Revoke readiness and join teardown for the current transport."""
        if getattr(self, "_runtime", None) is not None:
            self._stop_calls_in_flight += 1
            try:
                await self._async_stop_preview()
            finally:
                self._stop_calls_in_flight -= 1
                self._notify_status_bounded()
            return

        self._stop_calls_in_flight = getattr(self, "_stop_calls_in_flight", 0) + 1
        try:
            await self._async_stop_owner()
        finally:
            self._stop_calls_in_flight -= 1

    async def _async_stop_owner(self) -> None:
        self._stopping = True
        self._shadow_hook.note_state("media_transport_stop")
        process = self._process
        marker_error: BaseException | None = None
        verdict = self._stop_marker_verdict()
        if process is not None and process.returncode is None:
            if verdict is False:
                # A negative verdict is final for this owner: repeating the
                # marker would retry the same signal, not prove that the first
                # attempt released the channel.
                marker_error = getattr(self, "_stop_marker_error", None)
            elif verdict is True:
                # The release was already proven for this owner; a second write
                # would only let a late failure downgrade a healthy release.
                marker_error = None
            else:
                try:
                    await self._async_run_stop_signal()
                except asyncio.CancelledError:
                    # Cancelled before the marker job proved the release.  The
                    # verdict stays unresolved (or negative) so no new owner is
                    # admitted, and a later stop can still join the same job.
                    self._stop_marker_verdict()
                    raise
                except Exception as exc:
                    # A marker job that failed or outlived its bound must not
                    # skip the child teardown, but it must also never be read
                    # as a release: the verdict is recorded and fails this stop.
                    self._record_stop_marker_failure(exc)
                    if self._stop_marker_confirmed is False:
                        self._last_error = _MEDIA_STOP_MARKER_UNCONFIRMED_REASON
                else:
                    self._confirm_stop_marker()
            try:
                await asyncio.wait_for(process.wait(), timeout=8)
            except TimeoutError:
                process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), timeout=3)
                except TimeoutError:
                    process.kill()
                    await process.wait()
        elif verdict is False:
            # The child is gone, but an earlier stop never proved the release.
            # Absence of the process is not evidence for the upstream channel,
            # so the unconfirmed verdict stays sticky for this owner.
            marker_error = getattr(self, "_stop_marker_error", None)
        if process is not None and process.returncode is not None:
            hook = getattr(self, "_shadow_hook", None)
            if hook is not None:
                hook.note_native_exit(process.returncode)

        task = self._task
        cycle_error: BaseException | None = None
        if task is not None and not task.done():
            # Never await the child task directly: its own result (including a
            # cleanup failure raised from its finally) would escape from this
            # stop as a raw error instead of the canonical unconfirmed
            # teardown, and its CancelledError is indistinguishable from the
            # caller's cancellation. ``asyncio.wait`` returns without raising
            # either, and still lets our cancellation propagate.
            done, _ = await asyncio.wait(
                {task}, timeout=_EXECUTOR_JOIN_TIMEOUT_SECONDS
            )
            if not done:
                task.cancel()
                await asyncio.wait(
                    {task}, timeout=_EXECUTOR_JOIN_TIMEOUT_SECONDS
                )
        if task is not None and task.done() and not task.cancelled():
            # Retrieve the result even when the task had already finished, and
            # keep a teardown failure visible: a successful retry must not hide
            # a cleanup failure that this stop observed.
            cycle_error = task.exception()

        reader = self._reader_task
        if reader is not None and reader.done():
            # Same path as the cancelled case: a finished reader's result is
            # retrieved before the reference is dropped.
            await self._async_stop_reader()

        # Forget a resource only when its release is confirmed: a task that
        # still runs (or a child whose exit code is unknown) must stay
        # referenced so a later stop cannot report a finished teardown.
        if task is None or task.done():
            self._task = None
        current_process = self._process
        if current_process is None or current_process.returncode is not None:
            self._process = None
        self._media_active.clear()
        self._local_sdp_ready_event.clear()
        self._offer_ready.clear()
        self._video_forwarding.clear()
        self._audio_forwarding.clear()
        future = self._door_result_future
        if future is not None and not future.done():
            future.set_result("UNKNOWN_OUTCOME")
        self._door_result_future = None
        self._door_diagnostics = {}
        self._cancel_status_notify()
        await self._async_stop_video_recovery_shim()
        # Only a cleanup failure observed on *this* cycle task is sticky; a
        # stale marker from an earlier stop must not fail a clean teardown.
        record = getattr(self, "_cycle_cleanup_failure", None)
        cycle_failure = record[1] if record is not None and record[0] is task else None
        cleanup_error = await self._async_cleanup_teardown()
        if cleanup_error is None and cycle_failure is not None:
            cleanup_error = cycle_failure or cycle_error
        self._latency_timeline = None
        if (
            (process is not None and process.returncode is None)
            or (task is not None and not task.done())
            or self._task is not None
            or self._process is not None
            or self._reader_task is not None
            or self._video_recovery_shim is not None
            or (
                getattr(self, "_stop_signal_task", None) is not None
                and not self._stop_signal_task.done()
            )
            or (
                getattr(self, "_cleanup_task", None) is not None
                and not self._cleanup_task.done()
            )
            or cleanup_error is not None
            or self._stop_marker_verdict() is False
        ):
            raise ComelitMediaTransportError(
                "media_teardown_not_confirmed"
            ) from (cleanup_error or marker_error)

    async def _async_start_video_recovery_shim(self) -> None:
        timeline = self._latency_timeline
        on_decodable_frame = None
        if timeline is not None:

            def on_decodable_frame() -> None:
                timeline.mark(
                    T17_FIRST_DECODABLE_FRAME, asyncio.get_running_loop().time()
                )

        preview = getattr(self, "_runtime", None) is not None
        shim = H264RecoveryRtpShim(
            input_port=_PREVIEW_VIDEO_RTP_PORT if preview else MEDIA_VIDEO_RTP_PORT,
            output_port=_PREVIEW_VIDEO_HA_RTP_PORT if preview else MEDIA_VIDEO_HA_RTP_PORT,
            on_decodable_frame=on_decodable_frame,
        )
        self._video_recovery_shim = shim
        try:
            await shim.async_start()
        except OSError as exc:
            await self._async_stop_video_recovery_shim()
            raise ComelitMediaTransportError("video_recovery_shim_bind_failed") from exc
        except BaseException:
            await self._async_stop_video_recovery_shim()
            raise

    async def _async_run_stop_signal(self) -> None:
        """Signal the native helper to stop, at most once per teardown."""

        task = getattr(self, "_stop_signal_task", None)
        if task is None or task.done():
            task = asyncio.create_task(
                self._hass.async_add_executor_job(_touch_stop)
            )
            # Retrieve a late failure even when no later join observes it, so
            # the loop does not report an unobserved Task exception.
            task.add_done_callback(_consume_marker_result)
            self._stop_signal_task = task
        # The executor job keeps running even if this coroutine is cancelled,
        # so the shield keeps it referenced and the completion joinable.
        await self._async_join_executor_task(task)

    def _stop_marker_verdict(self) -> bool | None:
        """Resolve the release proof from the record and the marker job.

        ``None`` only while the outcome is genuinely unknown (no stop ran yet,
        or its job is still in flight).  Recording the job's own result here
        keeps a stop that was cancelled mid-join from hiding a later failure:
        the job outlives the cancelled wait.
        """

        confirmed = getattr(self, "_stop_marker_confirmed", None)
        if confirmed is not None:
            # A terminal verdict stands, but a job that finished later still
            # has to have its exception retrieved so the loop does not report
            # an unobserved Task exception for this owner.
            task = getattr(self, "_stop_signal_task", None)
            if task is not None and task.done() and not task.cancelled():
                try:
                    task.exception()
                except asyncio.CancelledError:
                    pass
            return confirmed
        task = getattr(self, "_stop_signal_task", None)
        if task is None or not task.done() or task.cancelled():
            return None
        try:
            error = task.exception()
        except asyncio.CancelledError:
            return None
        if error is None:
            self._stop_marker_confirmed = True
            return True
        self._stop_marker_confirmed = False
        self._stop_marker_error = error
        return False

    def _record_stop_marker_failure(self, error: BaseException) -> None:
        """Record a marker failure unless a terminal verdict already exists.

        A concurrent join can observe the job's outcome from its own deadline;
        whichever terminal verdict is recorded first is the owner's answer, and
        the other join must not overwrite it in either direction.
        """

        if getattr(self, "_stop_marker_confirmed", None) is not None:
            return
        self._stop_marker_confirmed = False
        self._stop_marker_error = error

    def _confirm_stop_marker(self) -> None:
        """Record a successful marker without overwriting a negative verdict.

        A concurrent join can observe a late success of the same job after
        another stop already recorded the failure its own bound produced; that
        late write is not fresh proof for this owner, so ``False`` stays final.
        """

        if getattr(self, "_stop_marker_confirmed", None) is False:
            return
        self._stop_marker_confirmed = True

    def _stop_marker_unproven(self) -> bool:
        """True when a stop ran but never proved the upstream release.

        A transport that never attempted a marker is untouched (the owner may
        start normally); every attempted stop must end with a confirmed marker
        before the next owner is admitted.
        """

        if (
            getattr(self, "_stop_marker_confirmed", None) is None
            and getattr(self, "_stop_signal_task", None) is None
        ):
            return False
        return self._stop_marker_verdict() is not True

    async def _async_join_executor_task(self, task: asyncio.Task[None]) -> None:
        """Wait for an executor job without detaching from it.

        Cancelling the wait leaves the thread job running, so the caller keeps
        its reference and reports an unconfirmed teardown instead of a release.
        """

        try:
            await asyncio.wait_for(
                asyncio.shield(task), timeout=_EXECUTOR_JOIN_TIMEOUT_SECONDS
            )
        except TimeoutError as exc:
            raise ComelitMediaTransportError(
                "media_teardown_not_confirmed"
            ) from exc

    @staticmethod
    def _cleanup_confirmed(task: asyncio.Task[None]) -> bool:
        """True only when the cleanup finished without a failure."""

        if not task.done() or task.cancelled():
            return False
        try:
            return task.exception() is None
        except asyncio.CancelledError:
            return False

    async def _async_cleanup_teardown(self) -> BaseException | None:
        """Remove the runtime files and report an unconfirmed teardown.

        A cleanup failure, a cleanup timeout and a cancellation of the join all
        leave the teardown unconfirmed. The first failure is returned so the
        caller can chain it; the value stays ``None`` only when the cleanup is
        confirmed.
        """

        try:
            await self._async_join_cleanup()
        except asyncio.CancelledError:
            if not self._cleanup_confirmed_cleanup():
                self._last_error = _MEDIA_TEARDOWN_UNCONFIRMED_REASON
            raise
        except Exception as exc:
            self._last_error = _MEDIA_TEARDOWN_UNCONFIRMED_REASON
            return exc
        return None

    def _cleanup_confirmed_cleanup(self) -> bool:
        """True when no runtime-file cleanup is pending or failed."""

        task = getattr(self, "_cleanup_task", None)
        return task is None or self._cleanup_confirmed(task)

    async def _async_stop_reader(self) -> None:
        """Cancel the helper output reader and forget it only once it is done.

        A cancelled ``await`` does not prove that the reader returned: it can
        delay or suppress the cancellation, so the reference stays until the
        task is finished and a later stop still sees an unfinished teardown.
        """

        reader = self._reader_task
        if reader is None:
            return
        if not reader.done():
            reader.cancel()
        # The reader's own CancelledError must not be raised here: it would be
        # indistinguishable from the caller's cancellation and would mask an
        # error that is already propagating. ``asyncio.wait`` completes
        # without raising the reader's result.
        await asyncio.wait({reader}, timeout=_EXECUTOR_JOIN_TIMEOUT_SECONDS)
        if reader.done():
            if not reader.cancelled():
                # Retrieve the reader's result before forgetting the task.
                try:
                    reader.exception()
                except Exception:
                    pass
            self._reader_task = None

    async def _async_remove_runtime_files(self) -> None:
        """Remove both runtime files, keeping the first failure primary."""

        primary: BaseException | None = None
        secondary: BaseException | None = None
        try:
            await self._hass.async_add_executor_job(_remove_helper_secret)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            primary = exc
        try:
            await self._hass.async_add_executor_job(_remove_local_sdp)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            secondary = exc
        if secondary is not None:
            # Only the type name is kept: the messages may carry paths.
            self._teardown_secondary_error = type(secondary).__name__
        if primary is not None:
            raise primary
        if secondary is not None:
            raise secondary

    async def _async_join_cleanup(self) -> None:
        """Remove the helper secret and the local SDP exactly once."""

        task = getattr(self, "_cleanup_task", None)
        if task is not None and task.done():
            if not task.cancelled():
                # Retrieve the previous result before replacing the reference.
                task.exception()
            task = None
        if task is None:
            task = asyncio.create_task(self._async_remove_runtime_files())
            self._cleanup_task = task
        await self._async_join_executor_task(task)

    async def _async_stop_video_recovery_shim(self) -> None:
        shim = self._video_recovery_shim
        if shim is None:
            return
        # Keep the reference until its stop is confirmed: dropping it first
        # would let a retried teardown find nothing to stop and report a
        # release that never happened.
        await shim.async_stop()
        if self._video_recovery_shim is shim:
            self._video_recovery_shim = None

    async def _async_run_once(self) -> None:
        try:
            await self._async_run_cycle()
        except asyncio.CancelledError:
            raise
        except (
            ComelitMediaTransportError,
            ComelitCloudError,
            ComelitOAuthError,
            ComelitSdpError,
        ) as exc:
            self._last_error = str(exc)
            if not self._stopping:
                if str(exc).startswith(
                    (
                        "media_native_exited_before_offer:",
                        "media_native_exited_before_active:",
                        "media_native_exit:",
                    )
                ):
                    _LOGGER.error(
                        "Comelit entrance media transport stopped: %s; "
                        "safe_native_markers=%s protocol_native_markers=%s "
                        "protocol_marker_retention=%s",
                        exc,
                        self.last_native_failure_markers,
                        list(dict.fromkeys(self._native_protocol_markers)),
                        self._native_protocol_marker_retention_evidence(),
                    )
                else:
                    _LOGGER.error("Comelit entrance media transport stopped: %s", exc)
        except Exception as exc:
            self._last_error = f"unexpected:{type(exc).__name__}"
            if not self._stopping:
                _LOGGER.exception("Unexpected Comelit entrance media failure")
        finally:
            self._media_active.clear()
            self._local_sdp_ready_event.clear()
            pending_error = sys.exc_info()[1]
            process = self._process
            if process is None or process.returncode is not None:
                self._process = None
            await self._async_stop_video_recovery_shim()
            cleanup_error = await self._async_cleanup_teardown()
            if cleanup_error is not None:
                # Remember which cycle failed to clean up, even when the cycle
                # itself ends cancelled: a stop joining this task must not
                # report a confirmed teardown.
                self._cycle_cleanup_failure = (
                    asyncio.current_task(), cleanup_error,
                )
                if pending_error is None:
                    # Nothing else is propagating: surface the cleanup failure.
                    raise cleanup_error

    async def _async_run_cycle(self) -> None:
        await self._hass.async_add_executor_job(_native_gate)
        await self._hass.async_add_executor_job(_prepare_run_dir)
        await self._async_start_video_recovery_shim()
        await self._hass.async_add_executor_job(_prepare_helper_secret, self._vip_token)

        child_env = _native_child_env()
        process = await asyncio.create_subprocess_exec(
            str(_MEDIA_NATIVE_BINARY),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env=child_env,
        )
        self._process = process
        self._reader_task = self._entry.async_create_background_task(
            self._hass,
            self._async_read_output(process),
            "comelit entrance media helper output",
        )

        try:
            offer_wait = asyncio.create_task(self._offer_ready.wait())
            process_wait = asyncio.create_task(process.wait())
            done, pending = await asyncio.wait(
                {offer_wait, process_wait},
                timeout=15,
                return_when=asyncio.FIRST_COMPLETED,
            )
            for pending_task in pending:
                pending_task.cancel()
            if offer_wait not in done or not offer_wait.result():
                if process.returncode is not None:
                    reader = self._reader_task
                    if reader is not None:
                        await reader
                    self._capture_native_failure(process.returncode)
                    raise ComelitMediaTransportError(
                        f"media_native_exited_before_offer:{process.returncode}"
                    )
                raise ComelitMediaTransportError("media_offer_timeout")

            raw_offer = await self._hass.async_add_executor_job(_read_offer)
            comelit_offer = transform_offer(raw_offer).decode("ascii")
            oauth_access_token = await self._oauth.async_get_access_token()
            timeline = self._latency_timeline
            if timeline is not None:
                timeline.mark(
                    T06_CLOUD_NEGOTIATE_BEGIN, asyncio.get_running_loop().time()
                )
            # No generic automatic retry here. The media lifecycle owns one
            # bootstrap attempt; token refresh is handled before this call by
            # ComelitOAuthManager according to persisted expiry metadata.
            remote = await async_negotiate_p2p(
                self._session,
                device_uuid=self._device_uuid,
                vip_token=self._vip_token,
                oauth_access_token=oauth_access_token,
                offer_sdp=comelit_offer,
            )
            await self._hass.async_add_executor_job(_write_remote, remote)
            if timeline is not None:
                timeline.mark(
                    T07_REMOTE_SDP_READY, asyncio.get_running_loop().time()
                )

            active_wait = asyncio.create_task(self._media_active.wait())
            process_wait = asyncio.create_task(process.wait())
            done, pending = await asyncio.wait(
                {active_wait, process_wait},
                timeout=30,
                return_when=asyncio.FIRST_COMPLETED,
            )
            for pending_task in pending:
                pending_task.cancel()
            if active_wait not in done or not active_wait.result():
                if process.returncode is not None:
                    reader = self._reader_task
                    if reader is not None:
                        await reader
                    self._capture_native_failure(process.returncode)
                    raise ComelitMediaTransportError(
                        f"media_native_exited_before_active:{process.returncode}"
                    )
                raise ComelitMediaTransportError("media_signaling_timeout")

            await self._hass.async_add_executor_job(_write_local_sdp)
            if self.local_sdp_ready:
                self._local_sdp_ready_event.set()

            process_completion = asyncio.create_task(
                process.wait(),
                name="wait Comelit media helper",
            )
            reader = self._reader_task
            if reader is None:
                raise ComelitMediaTransportError("media_native_reader_missing")
            done, _ = await asyncio.wait(
                {process_completion, reader},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if reader in done and process_completion not in done:
                reader_error = reader.exception()
                if reader_error is not None:
                    raise ComelitMediaTransportError(
                        f"media_native_reader_failed:{type(reader_error).__name__}"
                    ) from reader_error
                try:
                    rc = await asyncio.wait_for(
                        asyncio.shield(process_completion),
                        timeout=0.5,
                    )
                except TimeoutError as exc:
                    raise ComelitMediaTransportError(
                        "media_native_reader_stopped"
                    ) from exc
            else:
                rc = await process_completion
            try:
                await asyncio.wait_for(asyncio.shield(reader), timeout=2.0)
            except TimeoutError as exc:
                raise ComelitMediaTransportError(
                    "media_native_reader_stuck_after_exit"
                ) from exc
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if rc == 0:
                    raise ComelitMediaTransportError(
                        f"media_native_reader_failed:{type(exc).__name__}"
                    ) from exc
                _LOGGER.warning(
                    "Comelit media output reader failed while native exited; "
                    "reader_failure=%s rc=%s",
                    type(exc).__name__,
                    rc,
                )
            if self._stopping:
                self._emit_native_success_summary()
            if not self._stopping:
                self._capture_native_failure(rc)
                raise ComelitMediaTransportError(f"media_native_exit:{rc}")
        finally:
            await self._async_finish_cycle(process)

    async def _async_finish_cycle(self, process: asyncio.subprocess.Process) -> None:
        """Stop the child, the marker and the reader after one cycle.

        A marker job that outlived its bound must not skip the rest of the
        teardown: the child is still terminated and reaped below, the cycle
        error stays in ``_last_error``, and the unfinished marker keeps the
        teardown unconfirmed for any later stop.
        """

        if process.returncode is None:
            if self._stop_marker_verdict() is None:
                try:
                    await self._async_run_stop_signal()
                except Exception as exc:
                    # Marker failures (including a filesystem error in _touch_stop)
                    # must not skip the child termination below or mask the cycle
                    # error already recorded in _last_error, but they stay on the
                    # record so a later stop cannot confirm this release.
                    self._record_stop_marker_failure(exc)
                else:
                    self._confirm_stop_marker()
            try:
                await asyncio.wait_for(process.wait(), timeout=8)
            except TimeoutError:
                process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), timeout=3)
                except TimeoutError:
                    process.kill()
                    await process.wait()
        await self._async_stop_reader()

    async def _async_read_output(self, process: asyncio.subprocess.Process) -> None:
        if process.stdout is None:
            raise ComelitMediaTransportError("media_native_stdout_missing")

        if not hasattr(self, "_shadow_hook"):
            self._shadow_hook = RingShadowHook(None, SHADOW_OWNER_MEDIA)
        shadow_previous_line: str | None = None
        while True:
            raw = await process.stdout.readline()
            if not raw:
                self._shadow_hook.observe_line(shadow_previous_line)
                return
            line = raw.decode("utf-8", errors="replace").strip()
            if shadow_previous_line is not None:
                self._shadow_hook.observe_line(shadow_previous_line)
            shadow_previous_line = line
            observation = getattr(self, "_ring_observation", None)
            if observation is None:
                observation = RingObservationBuffer()
                self._ring_observation = observation
            try:
                ring_event = observation.feed(line)
            except Exception:
                _LOGGER.warning("Comelit ring observation parse failed", exc_info=True)
                ring_event = None
            if ring_event is not None:
                self._ring_observed = True
                self._ring_observed_at = time.monotonic()
            self._remember_native_marker(line)
            self._observe_latency_marker(line)
            self._observe_native_stage_marker(line)

            if line.startswith("P122_ONDEMAND_DOOR_"):
                key, sep, value = line.partition("=")
                if sep:
                    if key == "P122_ONDEMAND_DOOR_COMMAND_ACCEPTED":
                        self._door_diagnostics["command_accepted"] = value == "true"
                    elif key == "P122_ONDEMAND_DOOR_QUEUED":
                        self._door_diagnostics["queued"] = value == "true"
                    elif key == "P122_ONDEMAND_DOOR_SENT":
                        self._door_diagnostics["sent"] = value == "true"
                    elif key == "P122_ONDEMAND_DOOR_WRITE_COUNT" and value.isdigit():
                        self._door_diagnostics["write_count"] = int(value)
                    elif key == "P122_ONDEMAND_DOOR_ACK_OBSERVED":
                        self._door_diagnostics["ack_observed"] = value == "true"
                    elif key == "P122_ONDEMAND_DOOR_RELAY_EVENT_OBSERVED":
                        self._door_diagnostics["relay_event_observed"] = value == "true"
                    elif key == "P122_ONDEMAND_DOOR_EXISTING_CTPP_REUSED":
                        self._door_diagnostics["existing_ctpp_reused"] = value == "true"
                    elif (
                        key == "P122_ONDEMAND_DOOR_REJECT_GATE"
                        and value in _P122_DOOR_REJECT_GATES
                    ):
                        self._door_diagnostics["reject_gate"] = value
                    elif key == "P122_ONDEMAND_DOOR_RESULT":
                        if value in {
                            "UNKNOWN_OUTCOME",
                            "REJECTED_NOT_READY",
                            "FAILED_SAFE",
                        }:
                            future = self._door_result_future
                            if future is not None and not future.done():
                                future.set_result(value)
                _LOGGER.warning("Comelit on-demand Door evidence %s", line)

            if line == "ICE_GATHER=PASS":
                self._offer_ready.set()
            elif line == "P80_MEDIA_ACTIVE=true":
                self._media_active.set()
                _LOGGER.info("Comelit entrance media session ACTIVE")
            elif line == "P80_VIDEO_RTP_FORWARDING=PASS":
                self._video_forwarding.set()
            elif line == "P80_AUDIO_RTP_FORWARDING=PASS":
                self._audio_forwarding.set()
            elif line.startswith((
                "P80_VIDEO_RTP_PACKETS=",
                "P80_AUDIO_RTP_PACKETS=",
            )):
                if self._progress.update_marker(line):
                    self._notify_status_bounded()
            elif line in {
                "P80_WRAPPER_PROFILE_MISMATCH=true",
                "P80_RTP_FORWARD_SOCKET=FAIL",
                "P80_RTP_FORWARD_SEND=FAIL",
            }:
                self._last_error = line.lower()
