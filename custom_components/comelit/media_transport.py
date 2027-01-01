from __future__ import annotations

import asyncio
from collections.abc import Callable
import os
from pathlib import Path
from typing import TYPE_CHECKING

from homeassistant.core import HomeAssistant
from .h264_recovery import H264RecoveryRtpShim
from .viewer_rtp import _udp_listener_bound, async_wait_for_udp_listener, viewer_slot, viewer_video_sdp
from .latency_timeline import (
    CameraRequestLatencyTimeline,
    T04_TRANSPORT_START_BEGIN,
    T05_ICE_GATHER_DONE,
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

if TYPE_CHECKING:
    from .runtime import ComelitRingRuntime, NativeMediaReservation

_MEDIA_RUN_DIR = Path("/run/comelit-media")
_MEDIA_LOCAL_SDP_FILE = _MEDIA_RUN_DIR / "local-rtp.sdp"
_MEDIA_STARTUP_WINDOW_SECONDS = 45.0
_MEDIA_TEARDOWN_UNCONFIRMED_REASON = "media_teardown_not_confirmed"
_MEDIA_STATUS_NOTIFY_MIN_INTERVAL_SECONDS = 1.0

# Retained package provenance pin for the preserved P126 compatibility ELF.
# The production preview bridge neither launches nor checks that binary.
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
# Distinct from the call-owned slots, including their RTCP neighbors.
_PREVIEW_MINIAPP_RTP_PORTS = (18699, 18799, 18899, 18999)

def _miniapp_slot(slot: int) -> tuple[int, Path]:
    return viewer_slot(_PREVIEW_MINIAPP_RTP_PORTS, _MEDIA_RUN_DIR / 'miniapp-rtp.sdp', slot)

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


class ComelitMediaTransportError(RuntimeError):
    """The native entrance media transport cannot complete safely."""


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


def _write_preview_sdp() -> None:
    sdp = _LOCAL_RTP_SDP.replace(
        f"m=video {MEDIA_VIDEO_HA_RTP_PORT} ", f"m=video {_PREVIEW_VIDEO_HA_RTP_PORT} "
    ).replace(f"m=audio {MEDIA_AUDIO_RTP_PORT} ", f"m=audio {_PREVIEW_AUDIO_RTP_PORT} ")
    _MEDIA_RUN_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    _atomic_write(_MEDIA_LOCAL_SDP_FILE, sdp.encode("ascii"))
    for slot in range(len(_PREVIEW_MINIAPP_RTP_PORTS)):
        port, path = _miniapp_slot(slot)
        _atomic_write(path, viewer_video_sdp(port).encode("ascii"))


def _remove_local_sdp() -> None:
    for path in (_MEDIA_LOCAL_SDP_FILE, *(_miniapp_slot(slot)[1] for slot in range(4))):
        try:
            path.unlink()
        except FileNotFoundError:
            pass



class ComelitEntranceMediaTransport:
    """Bridge preview through the persistent listener, never a second P2P owner."""

    def __init__(
        self,
        hass: HomeAssistant,
        session: object,
        *,
        entry: object,
        device_uuid: str,
        vip_token: str,
        oauth: object,
        runtime: ComelitRingRuntime,
        preview_dispatch_ready: Callable[[], bool] | None = None,
        preview_recovery_request: Callable[[NativeMediaReservation], bool] | None = None,
    ) -> None:
        if runtime is None:
            raise TypeError("production preview requires a persistent runtime")
        self._runtime = runtime
        self._preview_dispatch_ready = preview_dispatch_ready
        self._preview_recovery_request = preview_recovery_request
        self._preview_owner: NativeMediaReservation | None = None
        self._preview_sdp_write: asyncio.Future[None] | None = None
        self._preview_sdp_cleanup: asyncio.Future[None] | None = None
        self._preview_cleanup_complete = True
        self._preview_completed_owner: NativeMediaReservation | None = None
        self._preview_runtime_unsubscribe: Callable[[], None] | None = None
        self._hass = hass
        self._video_forwarding = asyncio.Event()
        self._audio_forwarding = asyncio.Event()
        self._stop_calls_in_flight = 0
        self._last_error: str | None = None
        self._progress = MediaProgressDiagnostics()
        self._video_recovery_shim: H264RecoveryRtpShim | None = None
        self._status_listeners: set[Callable[[], None]] = set()
        self._status_notify_handle: asyncio.TimerHandle | None = None
        self._last_status_notify_monotonic: float | None = None
        self._latency_timeline: CameraRequestLatencyTimeline | None = None

    @property
    def active(self) -> bool:
        owner = self._preview_owner
        return owner is not None and owner.ready and owner.process.returncode is None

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
    def preview_joinable(self) -> bool:
        """Positive proof for joining the active, exact preview (never OPEN)."""
        owner = self._preview_owner
        return bool(
            owner is not None and self.local_sdp_ready
            and not self._stop_calls_in_flight
            and self._runtime.preview_viewer_current(owner)
        )

    def miniapp_slot_sdp_path(self, slot: int) -> Path:
        return _miniapp_slot(slot)[1]

    def miniapp_slot_sdp_ready(self, slot: int) -> bool:
        port, path = _miniapp_slot(slot)
        shim = self._video_recovery_shim
        return bool(self.preview_joinable and shim is not None
                    and port in shim.available_output_ports and path.is_file())

    def miniapp_decoder_seed(self, *, owner: NativeMediaReservation) -> bytes | None:
        shim = self._video_recovery_shim
        if not self.preview_joinable or self._preview_owner is not owner or shim is None:
            return None
        return shim.decoder_seed()

    async def async_activate_miniapp_output(
        self, *, owner: NativeMediaReservation, still_current: Callable[[], bool], slot: int = 0,
    ) -> None:
        port, _ = _miniapp_slot(slot)
        shim = self._video_recovery_shim
        def current() -> bool:
            return (self._preview_owner is owner and self._video_recovery_shim is shim
                    and self.miniapp_slot_sdp_ready(slot) and still_current())
        if shim is None or not current():
            raise ComelitMediaTransportError("preview_media_not_active")
        if not await async_wait_for_udp_listener(
            port, probe=_udp_listener_bound, timeout_seconds=1.5, interval_seconds=0.02,
        ):
            raise ComelitMediaTransportError("miniapp_preview_consumer_not_ready")
        if not current():
            raise ComelitMediaTransportError("preview_media_not_active")
        await shim.async_activate_output_port(port, still_current=current)

    async def async_deactivate_miniapp_output(
        self, *, owner: NativeMediaReservation, slot: int = 0,
    ) -> None:
        port, _ = _miniapp_slot(slot)
        shim = self._video_recovery_shim
        if (owner is not self._preview_owner or shim is None
            or port not in shim.available_output_ports):
            return
        try:
            await shim.async_deactivate_output_port(port)
        except RuntimeError as exc:
            if str(exc) != "h264_recovery_rtp_shim_not_running":
                raise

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


    def native_runtime_identity_diagnostics(self) -> dict[str, object]:
        return {"native_transport": "comelit-v4"}

    def native_refresh_diagnostics(self) -> dict[str, int | bool | None]:
        # Preserve the shape and empty values published by unified preview.
        return {
            "refresh_sent_count": None,
            "refresh_last_index": None,
            "refresh_cadence_seconds": None,
            "refresh_last_monotonic_ms": None,
            "refresh_overlap": None,
            "refresh_retry": None,
            "refresh_fail_closed": None,
        }

    def native_marker_diagnostics(self) -> dict[str, int | float | bool | None]:
        return self.native_refresh_diagnostics()

    @property
    def last_native_exit_code(self) -> int | None:
        return None

    @property
    def last_native_failure_markers(self) -> list[str]:
        return []

    @property
    def last_error(self) -> str | None:
        return self._last_error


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


    @property
    def preview_owner(self) -> NativeMediaReservation | None:
        return getattr(self, "_preview_owner", None)


    @property
    def ring_observed(self) -> bool:
        """Whether the current preview reservation handed off to a call."""
        owner = self.preview_owner
        return owner is not None and owner.call_handoff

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


    def request_failed_preview_recovery(self) -> bool:
        """Called only after failed-start cleanup, not explicit stop/unload."""
        owner = self._preview_owner
        recovery = getattr(self, "_preview_recovery_request", None)
        if (owner is None or recovery is None or not self._preview_cleanup_confirmed
                or self.active or not owner.finished.is_set() or owner.released):
            return False
        return recovery(owner)

    @property
    def preview_recovery_shutdown_confirmed(self) -> bool:
        """Only a completed #470 local recovery can retire the old preview on unload.

        Do not claim a remote release or bypass attached-owner shutdown. The
        exact old process is dead and the replacement independently proved P135.
        """
        owner = self._preview_owner
        return bool(owner is not None and getattr(owner, "preview_recovery_result", None) == "ACCEPTED"
                    and self.preview_local_recovery_confirmed)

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
        await self._async_start_preview()

    async def async_stop(self) -> None:
        """Revoke readiness and join teardown for the current reservation."""
        self._stop_calls_in_flight += 1
        try:
            await self._async_stop_preview()
        finally:
            self._stop_calls_in_flight -= 1
            self._notify_status_bounded()

    async def _async_start_video_recovery_shim(self) -> None:
        timeline = self._latency_timeline
        on_decodable_frame = None
        if timeline is not None:

            def on_decodable_frame() -> None:
                timeline.mark(
                    T17_FIRST_DECODABLE_FRAME, asyncio.get_running_loop().time()
                )

        shim = H264RecoveryRtpShim(
            input_port=_PREVIEW_VIDEO_RTP_PORT,
            output_port=_PREVIEW_VIDEO_HA_RTP_PORT,
            output_ports=(_PREVIEW_VIDEO_HA_RTP_PORT, *_PREVIEW_MINIAPP_RTP_PORTS),
            inactive_output_ports=_PREVIEW_MINIAPP_RTP_PORTS,
            optional_output_ports=_PREVIEW_MINIAPP_RTP_PORTS,
            retain_decoder_seed=True,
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
