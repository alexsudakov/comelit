from __future__ import annotations

import asyncio
import logging
from pathlib import Path
import time
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Protocol

from .h264_recovery import H264RecoveryRtpShim
from .media_transport import (
    MEDIA_AUDIO_RTP_PORT,
    MEDIA_VIDEO_HA_RTP_PORT,
    MEDIA_VIDEO_MINIAPP_RTP_PORT,
    MEDIA_VIDEO_RTP_PORT,
)

if TYPE_CHECKING:
    from .runtime import NativeMediaReservation

_LOGGER = logging.getLogger(__name__)
_ATTACHED_RUN_DIR = Path("/run/comelit-p2p")
_ATTACHED_LOCAL_SDP_FILE = _ATTACHED_RUN_DIR / "attached-local-rtp.sdp"
_ATTACHED_MINIAPP_SDP_FILE = _ATTACHED_RUN_DIR / "attached-miniapp-rtp.sdp"
# One authenticated Telegram principal per slot 0–2, plus the paired panel
# (slot 3). The upstream remains the original call-owned RTP shim.
_ATTACHED_MINIAPP_RTP_PORTS = (MEDIA_VIDEO_MINIAPP_RTP_PORT, 18399, 18499, 18599)

def _miniapp_slot(slot: int) -> tuple[int, Path]:
    if type(slot) is not int or not 0 <= slot < len(_ATTACHED_MINIAPP_RTP_PORTS):
        raise ValueError("invalid_miniapp_slot")
    path = (_ATTACHED_MINIAPP_SDP_FILE if slot == 0 else
            _ATTACHED_MINIAPP_SDP_FILE.with_name(
                f"{_ATTACHED_MINIAPP_SDP_FILE.stem}-{slot}{_ATTACHED_MINIAPP_SDP_FILE.suffix}"
            ))
    return _ATTACHED_MINIAPP_RTP_PORTS[slot], path
_ATTACHED_MEDIA_OPEN_TIMEOUT_SECONDS = 15.0
_ATTACHED_MEDIA_STOP_TIMEOUT_SECONDS = 10.0
_MINIAPP_UDP_LISTENER_WAIT_TIMEOUT_SECONDS = 1.5
_MINIAPP_UDP_LISTENER_WAIT_INTERVAL_SECONDS = 0.02

_LOCAL_RTP_SDP = f"""v=0\r
o=- 0 0 IN IP4 127.0.0.1\r
s=Comelit attached inbound ring media\r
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

_MINIAPP_RTP_SDP = f"""v=0\r
o=- 0 0 IN IP4 127.0.0.1\r
s=Comelit Mini App attached inbound ring media\r
c=IN IP4 127.0.0.1\r
t=0 0\r
m=video {MEDIA_VIDEO_MINIAPP_RTP_PORT} RTP/AVP 99\r
a=rtpmap:99 H264/90000\r
a=fmtp:99 packetization-mode=1\r
a=recvonly\r
"""


class AttachedRingRuntime(Protocol):
    @property
    def running(self) -> bool: ...

    @property
    def listener_ready(self) -> bool: ...

    @property
    def attached_media_open(self) -> bool: ...

    @property
    def attached_media_owner(self) -> NativeMediaReservation | None: ...

    async def async_wait_attached_media_open(self, timeout: float) -> bool: ...

    async def async_wait_attached_media_closed(self, timeout: float) -> bool: ...

    def request_attached_stop(self, owner: NativeMediaReservation) -> bool: ...

    async def async_stop_attached_media(
        self, timeout: float, *, owner: NativeMediaReservation | None = None
    ) -> bool: ...


class ComelitAttachedMediaError(RuntimeError):
    """The call-bound attached inbound media lifecycle failed safely."""


def _write_local_sdps() -> None:
    _ATTACHED_RUN_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = _ATTACHED_LOCAL_SDP_FILE.with_suffix(".tmp")
    tmp.write_text(_LOCAL_RTP_SDP, encoding="ascii")
    tmp.chmod(0o600)
    tmp.replace(_ATTACHED_LOCAL_SDP_FILE)
    for slot in range(len(_ATTACHED_MINIAPP_RTP_PORTS)):
        port, path = _miniapp_slot(slot)
        miniapp_tmp = path.with_suffix(".tmp")
        miniapp_tmp.write_text(_MINIAPP_RTP_SDP.replace(
            f"m=video {MEDIA_VIDEO_MINIAPP_RTP_PORT} ", f"m=video {port} "
        ), encoding="ascii")
        miniapp_tmp.chmod(0o600)
        miniapp_tmp.replace(path)


def _remove_local_sdps() -> None:
    paths = (_ATTACHED_LOCAL_SDP_FILE, *(_miniapp_slot(slot)[1]
             for slot in range(len(_ATTACHED_MINIAPP_RTP_PORTS))))
    for path in paths:
        try:
            path.unlink()
        except FileNotFoundError:
            pass


def _udp_listener_bound(port: int) -> bool:
    """Prove the local SDP receiver is in this HA process, not another app.

    A preflight bind is not ownership: another process may claim the port
    before PyAV. Reject any matching UDP socket that is not one of our open
    descriptors (including shared/reused socket cases).
    """
    expected = f":{port:04X}"
    owned_inodes: set[str] = set()
    try:
        for fd in Path("/proc/self/fd").iterdir():
            try:
                link = str(fd.readlink())
            except OSError:
                continue
            if link.startswith("socket:[") and link.endswith("]"):
                owned_inodes.add(link[8:-1])
    except OSError:
        return False

    bound_inodes: set[str] = set()
    for path in ("/proc/net/udp", "/proc/net/udp6"):
        try:
            lines = Path(path).read_text(encoding="ascii").splitlines()
        except OSError:
            return False
        for line in lines[1:]:
            fields = line.split()
            if len(fields) > 1 and fields[1].upper().endswith(expected):
                if len(fields) <= 9 or not fields[9].isdecimal():
                    return False
                bound_inodes.add(fields[9])
    return bool(bound_inodes) and bound_inodes <= owned_inodes


async def async_wait_for_udp_listener(
    port: int,
    *,
    probe: Callable[[int], bool],
    timeout_seconds: float,
    interval_seconds: float,
    monotonic_clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> bool:
    deadline = monotonic_clock() + timeout_seconds
    while True:
        try:
            if probe(port):
                return True
        except OSError:
            return False
        if monotonic_clock() >= deadline:
            return False
        await sleep(min(interval_seconds, max(0.0, deadline - monotonic_clock())))


class ComelitAttachedRingMediaTransport:
    """Bridge the persistent listener's call-bound RTP into HA Stream.

    The native persistent listener owns the upstream Comelit call and opens
    the call-bound RX media channel. This transport owns only the local
    loopback RTP consumer and H264 recovery shim. It never pauses/restarts the
    listener and never performs a second cloud/P2P bootstrap.
    """

    def __init__(
        self,
        runtime: AttachedRingRuntime,
        *,
        udp_listener_probe: Callable[[int], bool] | None = None,
    ) -> None:
        self._runtime = runtime
        self._udp_listener_probe = udp_listener_probe or _udp_listener_bound
        self._active = False
        self._owner: NativeMediaReservation | None = None
        self._video_recovery_shim: H264RecoveryRtpShim | None = None
        self._lock = asyncio.Lock()
        self._last_error: str | None = None
        self._last_video_observability: dict[str, object] = {}

    @property
    def active(self) -> bool:
        return (
            self._active
            and self._runtime.running
            and self._runtime.attached_media_open
            and (self._owner is None or self._owner.ready)
        )

    @property
    def owner(self) -> NativeMediaReservation | None:
        return self._owner

    @property
    def local_sdp_path(self) -> Path:
        return _ATTACHED_LOCAL_SDP_FILE

    @property
    def miniapp_local_sdp_path(self) -> Path:
        return _ATTACHED_MINIAPP_SDP_FILE

    @property
    def local_sdp_ready(self) -> bool:
        shim = self._video_recovery_shim
        return (
            self.active
            and shim is not None
            and shim.running
            and _ATTACHED_LOCAL_SDP_FILE.is_file()
        )

    @property
    def miniapp_local_sdp_ready(self) -> bool:
        return self.miniapp_slot_sdp_ready(0)

    def miniapp_slot_sdp_path(self, slot: int) -> Path:
        return _miniapp_slot(slot)[1]

    def miniapp_slot_sdp_ready(self, slot: int) -> bool:
        shim = self._video_recovery_shim
        return (
            self.active and shim is not None and shim.running
            and _miniapp_slot(slot)[0] in shim.available_output_ports
            and self.miniapp_slot_sdp_path(slot).is_file()
        )

    @property
    def last_error(self) -> str | None:
        return self._last_error

    def video_observability_diagnostics(self) -> dict[str, object]:
        """Expose bounded attached RTP evidence, retaining the last stopped session."""
        shim = self._video_recovery_shim
        if shim is None:
            cached = dict(self._last_video_observability)
            return {
                "attached_video_shim_running": False,
                "attached_video_input_packets": cached.get("input_packets", 0),
                "attached_video_output_packets": cached.get("output_packets", 0),
                "attached_video_first_rtp_at": cached.get("first_rtp_at"),
                "attached_video_last_rtp_at": cached.get("last_rtp_at"),
                "attached_video_last_rtp_age_ms": cached.get("last_rtp_age_ms"),
                "attached_video_last_error": cached.get("last_error", self._last_error),
            }

        timing = shim.input_rtp_diagnostics()
        recovery = shim.diagnostics()
        return {
            "attached_video_shim_running": recovery.running,
            "attached_video_input_packets": timing["input_packets"],
            "attached_video_output_packets": recovery.output_packets,
            "attached_video_first_rtp_at": timing["first_rtp_at"],
            "attached_video_last_rtp_at": timing["last_rtp_at"],
            "attached_video_last_rtp_age_ms": timing["last_rtp_age_ms"],
            "attached_video_last_error": recovery.last_error,
        }

    async def async_start(
        self, panel: str, *, owner: NativeMediaReservation | None = None
    ) -> None:
        if panel != "entrance":
            raise ComelitAttachedMediaError("unsupported_attached_media_panel")

        async with self._lock:
            if self.active:
                if owner is not None and owner is not self._owner:
                    raise ComelitAttachedMediaError("attached_media_state_mismatch")
                return
            if not self._runtime.running or not self._runtime.listener_ready:
                raise ComelitAttachedMediaError("listener_not_ready")
            if owner is None and hasattr(self._runtime, "attached_media_owner"):
                raise ComelitAttachedMediaError("attached_media_not_active")
            if owner is not None and (
                owner is not self._runtime.attached_media_owner
                or owner.stopping or owner.finished.is_set()
            ):
                raise ComelitAttachedMediaError("attached_media_open_not_confirmed")

            self._last_error = None
            self._last_video_observability = {}
            shim = H264RecoveryRtpShim(
                input_port=MEDIA_VIDEO_RTP_PORT,
                output_port=MEDIA_VIDEO_HA_RTP_PORT,
                output_ports=(MEDIA_VIDEO_HA_RTP_PORT, *_ATTACHED_MINIAPP_RTP_PORTS),
                inactive_output_ports=_ATTACHED_MINIAPP_RTP_PORTS,
                optional_output_ports=_ATTACHED_MINIAPP_RTP_PORTS,
                retain_decoder_seed=True,
            )
            try:
                await shim.async_start()
                await asyncio.to_thread(_write_local_sdps)
                _LOGGER.info("attached_rtp_fanout_started")
                if owner is None:
                    ready = await self._runtime.async_wait_attached_media_open(
                        _ATTACHED_MEDIA_OPEN_TIMEOUT_SECONDS
                    )
                else:
                    try:
                        await asyncio.wait_for(
                            owner.opened.wait(), _ATTACHED_MEDIA_OPEN_TIMEOUT_SECONDS
                        )
                    except TimeoutError:
                        pass
                    ready = owner.ready and owner is self._runtime.attached_media_owner
                if not ready:
                    raise ComelitAttachedMediaError(
                        "attached_media_open_not_confirmed"
                    )
                self._owner = owner
            except (Exception, asyncio.CancelledError) as exc:
                self._last_error = str(exc)
                if owner is not None:
                    self._runtime.request_attached_stop(owner)
                await shim.async_stop()
                await asyncio.to_thread(_remove_local_sdps)
                raise

            self._video_recovery_shim = shim
            self._active = True

    def miniapp_decoder_seed(self, *, owner: NativeMediaReservation) -> bytes | None:
        """Read only the current, call-bound shim; never activate a media sink."""
        shim = self._video_recovery_shim
        if not self.active or owner is not self._owner or shim is None or not shim.running:
            return None
        return shim.decoder_seed()

    async def async_activate_miniapp_output(
        self, *, owner: NativeMediaReservation | None = None,
        still_current: Callable[[], bool] | None = None,
        slot: int = 0,
    ) -> None:
        port, _path = _miniapp_slot(slot)
        async with self._lock:
            if (
                not self.active
                or self._video_recovery_shim is None
                or port not in self._video_recovery_shim.available_output_ports
                or (owner is not None and owner is not self._owner)
                or (still_current is not None and not still_current())
            ):
                raise ComelitAttachedMediaError("attached_media_not_active")
            shim = self._video_recovery_shim
        ready = await async_wait_for_udp_listener(
            port,
            probe=self._udp_listener_probe,
            timeout_seconds=_MINIAPP_UDP_LISTENER_WAIT_TIMEOUT_SECONDS,
            interval_seconds=_MINIAPP_UDP_LISTENER_WAIT_INTERVAL_SECONDS,
        )
        if ready:
            _LOGGER.info("miniapp_sink_ready")
        else:
            _LOGGER.info(
                "miniapp_sink_ready_failed reason=miniapp_attached_consumer_not_ready"
            )
            raise ComelitAttachedMediaError("miniapp_attached_consumer_not_ready")
        async with self._lock:
            if (
                not self.active
                or self._video_recovery_shim is not shim
                or (owner is not None and owner is not self._owner)
                or (still_current is not None and not still_current())
            ):
                raise ComelitAttachedMediaError("attached_media_not_active")
            def activation_current() -> bool:
                return (
                    self.active and self._video_recovery_shim is shim
                    and (owner is None or owner is self._owner)
                    and (still_current is None or still_current())
                )
            await shim.async_activate_output_port(port, still_current=activation_current)

    async def async_deactivate_miniapp_output(
        self, *, owner: NativeMediaReservation | None = None, slot: int = 0,
    ) -> None:
        port, _path = _miniapp_slot(slot)
        async with self._lock:
            shim = self._video_recovery_shim
            if (shim is None or port not in shim.available_output_ports
                or (owner is not None and owner is not self._owner)):
                return
            try:
                await shim.async_deactivate_output_port(port)
            except RuntimeError as exc:
                if str(exc) != "h264_recovery_rtp_shim_not_running":
                    raise
                return

    async def async_wait_inactive(self, timeout: float) -> bool:
        """Wait until the remote/native attached media channel closes."""
        owner = self._owner
        if owner is not None:
            try:
                await asyncio.wait_for(owner.finished.wait(), timeout)
            except TimeoutError:
                return False
            return owner.released
        return await self._runtime.async_wait_attached_media_closed(timeout)

    async def async_stop(self) -> None:
        async with self._lock:
            stop_error: Exception | None = None
            owner = self._owner
            if owner is not None or (
                not hasattr(self._runtime, "attached_media_owner")
                and (self._runtime.attached_media_open or getattr(self._runtime, "attached_media_busy", False))
            ):
                try:
                    if owner is None:
                        stopped = await self._runtime.async_stop_attached_media(
                            _ATTACHED_MEDIA_STOP_TIMEOUT_SECONDS
                        )
                    else:
                        stopped = await self._runtime.async_stop_attached_media(
                            _ATTACHED_MEDIA_STOP_TIMEOUT_SECONDS, owner=owner
                        )
                    if not stopped:
                        stop_error = ComelitAttachedMediaError(
                            "attached_media_stop_not_confirmed"
                        )
                except (Exception, asyncio.CancelledError) as exc:
                    stop_error = exc

            shim = self._video_recovery_shim
            if shim is not None:
                timing = shim.input_rtp_diagnostics()
                recovery = shim.diagnostics()
                self._last_video_observability = {
                    **timing,
                    "output_packets": recovery.output_packets,
                    "last_error": recovery.last_error,
                }
            self._video_recovery_shim = None
            self._active = False
            if shim is not None:
                await shim.async_stop()
            await asyncio.to_thread(_remove_local_sdps)
            self._owner = None

            if stop_error is not None:
                self._last_error = str(stop_error)
                raise stop_error


class ComelitAttachedRingMediaSession:
    """Lease the media already attached to the current inbound call.

    Unlike ComelitMediaSessionManager this class deliberately does not pause
    the persistent listener: the listener itself owns the inbound call-bound
    transaction and media channel.
    """

    def __init__(self, transport: ComelitAttachedRingMediaTransport) -> None:
        self._transport = transport
        self._lock = asyncio.Lock()
        self._panel: str | None = None
        self._leases: dict[str, int] = {}
        self._last_error: str | None = None
        self._stop_failure_recovery: Callable[[], Awaitable[None]] | None = None
        self._warm_until = 0.0
        self._camera_view_active: Callable[[], bool] | None = None
        self._call_auto_reconsider: Callable[[], None] | None = None

    @property
    def active(self) -> bool:
        return self._transport.active

    @property
    def owner(self) -> NativeMediaReservation | None:
        return self._transport.owner

    @property
    def claimed(self) -> bool:
        """Return whether this inbound call media lifecycle already has an owner.

        This is intentionally broader than active: while the first ring-media
        acquire is still waiting for the native attached channel to open, the
        lease already exists. A camera live-view request can therefore join the
        same call transaction instead of racing into a second self-activation
        bootstrap.
        """
        return self.active or bool(self._leases)

    def defers_call_auto_completion(self, owner: NativeMediaReservation) -> bool:
        # Only current attached viewers and the Entrance tab-switch park
        # lease apply. The Ring recorder/snapshot lease is independent.
        return owner is self.owner and self.active and bool(
            self._leases.get("miniapp_attached_view")
            or (
                self._leases.get("camera_view") and self._camera_view_active is not None
                and self._camera_view_active()
            )
            or (
                self._leases.get("miniapp_webcodecs_park")
                and asyncio.get_running_loop().time() < self._warm_until
            )
        )

    def set_camera_view_probe(self, probe: Callable[[], bool] | None) -> None:
        self._camera_view_active = probe
        self.reconsider_call_auto_completion()

    def set_call_auto_reconsider(self, callback: Callable[[], None]) -> None:
        self._call_auto_reconsider = callback

    def reconsider_call_auto_completion(self) -> None:
        if self._call_auto_reconsider is not None:
            self._call_auto_reconsider()

    def status(self) -> dict[str, object]:
        return {
            "panel": self._panel,
            "active": self.active,
            "claimed": self.claimed,
            "leases": dict(self._leases),
            "last_error": self._last_error,
            "listener_paused": False,
            "ownership": "attached_inbound_session",
            "miniapp_attached_viewers": self._leases.get("miniapp_attached_view", 0),
            "miniapp_attached_stream_active": self._leases.get(
                "miniapp_attached_view", 0
            )
            > 0,
        }

    def set_stop_failure_recovery(
        self,
        recovery: Callable[[], Awaitable[None]] | None,
    ) -> None:
        """Register the single owner of full-runtime recovery after stop failure."""
        self._stop_failure_recovery = recovery

    async def _async_recover_stop_not_confirmed(self) -> None:
        recovery = self._stop_failure_recovery
        if recovery is not None:
            await recovery()

    async def async_acquire(
        self, *, panel: str, reason: str, require_active: bool = False,
        owner: NativeMediaReservation | None = None,
        still_current: Callable[[], bool] | None = None,
        warm_until: float = 0.0,
    ) -> dict[str, object]:
        if panel != "entrance":
            raise ComelitAttachedMediaError("unsupported_attached_media_panel")
        if not reason or len(reason) > 64:
            raise ComelitAttachedMediaError("invalid_attached_media_reason")

        async with self._lock:
            # A Mini App attached viewer can JOIN a confirmed native call
            # channel, but must never bootstrap a channel by itself. Check
            # while holding the same lock that serializes Ring acquire/release:
            # checking session.active in the controller alone races with
            # the last owner's release and could start a second lifecycle.
            # The Mini App attached-view reason must be join-only even if a
            # future call site forgets to request the explicit safety flag.
            if (require_active or reason == "miniapp_attached_view") and (
                not self.active or not self._leases
                or (still_current is not None and not still_current())
            ):
                raise ComelitAttachedMediaError("attached_media_not_active")
            if self.active:
                if owner is not None and (
                    not require_active or owner is not self._transport.owner
                ):
                    raise ComelitAttachedMediaError("attached_media_state_mismatch")
                self._leases[reason] = self._leases.get(reason, 0) + 1
                if reason == "miniapp_webcodecs_park":
                    self._warm_until = warm_until
                if reason == "miniapp_attached_view":
                    _LOGGER.info("miniapp_attached_lease_acquired")
                return self.status()
            if self._leases:
                raise ComelitAttachedMediaError("attached_media_state_mismatch")

            self._panel = panel
            self._leases = {reason: 1}
            self._last_error = None
            try:
                if owner is None:
                    await self._transport.async_start(panel)
                else:
                    await self._transport.async_start(panel, owner=owner)
            except asyncio.CancelledError:
                self._panel = None
                self._leases.clear()
                raise
            except ComelitAttachedMediaError as exc:
                # Preserve the transport's bounded machine-readable reason.
                # Wrapping it as start_failed:<ExcType> destroys the exact
                # failure class needed by call-generation diagnostics.
                self._last_error = str(exc)
                self._panel = None
                self._leases.clear()
                raise
            except Exception as exc:
                # Unexpected exceptions remain type-only: do not surface raw
                # exception text into status/diagnostics.
                self._last_error = f"start_failed:{type(exc).__name__}"
                self._panel = None
                self._leases.clear()
                raise ComelitAttachedMediaError(self._last_error) from exc
            if reason == "miniapp_attached_view":
                _LOGGER.info("miniapp_attached_lease_acquired")
            return self.status()

    def miniapp_decoder_seed(self, *, owner: NativeMediaReservation) -> bytes | None:
        if not self.active or not self._leases.get("miniapp_attached_view"):
            return None
        return self._transport.miniapp_decoder_seed(owner=owner)

    async def async_activate_miniapp_output(
        self, *, owner: NativeMediaReservation, still_current: Callable[[], bool], slot: int = 0,
    ) -> None:
        args = {"slot": slot} if slot else {}
        await self._transport.async_activate_miniapp_output(
            owner=owner, still_current=still_current, **args
        )

    async def async_deactivate_miniapp_output(
        self, *, owner: NativeMediaReservation, slot: int = 0,
    ) -> None:
        args = {"slot": slot} if slot else {}
        await self._transport.async_deactivate_miniapp_output(owner=owner, **args)

    async def async_wait_inactive(self, timeout: float) -> bool:
        """Wait for the authoritative inbound call media lifetime to end."""
        return await self._transport.async_wait_inactive(timeout)

    async def async_force_stop(
        self, *, reason: str, owner: NativeMediaReservation | None = None
    ) -> dict[str, object]:
        """Force the bounded attached-media lifecycle closed, clearing all leases."""
        if not reason or len(reason) > 64:
            raise ComelitAttachedMediaError("invalid_attached_media_reason")
        async with self._lock:
            if owner is not None and owner is not self._transport.owner:
                return self.status()
            self._leases.clear()
            self.reconsider_call_auto_completion()
            try:
                await self._transport.async_stop()
            except ComelitAttachedMediaError as exc:
                self._last_error = str(exc)
                if str(exc) == "attached_media_stop_not_confirmed":
                    await self._async_recover_stop_not_confirmed()
                raise
            except Exception as exc:
                self._last_error = f"stop_failed:{type(exc).__name__}"
                raise ComelitAttachedMediaError(self._last_error) from exc
            self._panel = None
            return self.status()

    async def async_release(
        self, *, reason: str, owner: NativeMediaReservation | None = None
    ) -> dict[str, object]:
        async with self._lock:
            if owner is not None and owner is not self._transport.owner:
                return self.status()
            count = self._leases.get(reason, 0)
            if count <= 1:
                self._leases.pop(reason, None)
            else:
                self._leases[reason] = count - 1
            if reason == "miniapp_attached_view":
                _LOGGER.info("miniapp_attached_lease_released")
            self.reconsider_call_auto_completion()

            if not self._leases:
                # Always tear down the local bridge when the last lease ends.
                # The remote call may have already closed media on its own,
                # which makes self.active false before HA releases its lease.
                try:
                    await self._transport.async_stop()
                except ComelitAttachedMediaError as exc:
                    self._last_error = str(exc)
                    if str(exc) == "attached_media_stop_not_confirmed":
                        await self._async_recover_stop_not_confirmed()
                    raise
                except Exception as exc:
                    self._last_error = f"stop_failed:{type(exc).__name__}"
                    raise ComelitAttachedMediaError(self._last_error) from exc
                self._panel = None
            return self.status()

    async def async_shutdown(self) -> None:
        async with self._lock:
            self._leases.clear()
            if self._transport.active or self._transport.local_sdp_path.is_file():
                try:
                    await self._transport.async_stop()
                finally:
                    self._panel = None
            else:
                self._panel = None
