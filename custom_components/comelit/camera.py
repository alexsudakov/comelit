from __future__ import annotations

import asyncio
from datetime import UTC, datetime
import inspect
import logging
import re
from typing import Any
from urllib.parse import urljoin

from homeassistant.components.camera import (
    Camera,
    CameraEntityFeature,
    get_dynamic_camera_stream_settings,
)
from homeassistant.components.camera.const import DATA_CAMERA_PREFS
from homeassistant.components.stream import Stream
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .attached_media import (
    ComelitAttachedMediaError,
    ComelitAttachedRingMediaSession,
    ComelitAttachedRingMediaTransport,
)
from .const import (
    DATA_ATTACHED_MEDIA_PROVIDERS,
    DATA_ATTACHED_MEDIA_SESSIONS,
    DATA_ATTACHED_MEDIA_TRANSPORTS,
    DATA_MEDIA_PROVIDERS,
    DATA_MEDIA_SESSIONS,
    DATA_MEDIA_TRANSPORTS,
    DOMAIN,
    ENTRANCE_CAMERA_ENTITY_ID,
    ENTRANCE_CAMERA_UNIQUE_ID,
)
from .latency_timeline import (
    CameraRequestLatencyTimeline,
    T00_CAMERA_REQUEST,
    T01_LEASE_ACQUIRE_BEGIN,
    T18_HA_STREAM_READY,
    T19_HLS_PROVIDER_PRESENT,
    T20_HLS_FIRST_PART,
    T21_HLS_FIRST_COMPLETE_SEGMENT,
)
from . import media_session
from .media_session import (
    MEDIA_PHASE_ERROR,
    MEDIA_PHASE_INACTIVE,
    ComelitMediaSessionManager,
)
from .media_transport import ComelitEntranceMediaTransport
from .ring_media import HAStreamMediaProvider

try:  # pragma: no cover - import-shape guard around HA internals
    from homeassistant.components.stream import HLS_PROVIDER
except Exception:  # pragma: no cover - keeps the integration importable
    HLS_PROVIDER = "hls_provider"

try:  # pragma: no cover - optional HA runtime helper
    from homeassistant.components.camera.const import StreamType
except Exception:  # pragma: no cover - import-shape guard around HA internals
    try:
        from homeassistant.components.camera import StreamType
    except Exception:  # pragma: no cover - keeps static tooling importable
        StreamType = None

try:  # pragma: no cover - optional HA runtime helper
    from homeassistant.helpers.aiohttp_client import async_get_clientsession
except Exception:  # pragma: no cover - self-HTTP unavailable
    async_get_clientsession = None

try:  # pragma: no cover - optional HA runtime helper
    from homeassistant.helpers.network import NoURLAvailableError, get_url
except Exception:  # pragma: no cover - self-HTTP unavailable
    NoURLAvailableError = Exception
    get_url = None

try:  # pragma: no cover - optional HA runtime helper
    from aiohttp import ClientTimeout
except Exception:  # pragma: no cover - self-HTTP unavailable
    ClientTimeout = None

try:  # pragma: no cover - HA private implementation guard
    from homeassistant.components.stream.hls import HlsMasterPlaylistView, HlsPlaylistView
except Exception:  # pragma: no cover - direct render unavailable
    HlsMasterPlaylistView = None
    HlsPlaylistView = None


_LOGGER = logging.getLogger(__name__)
_CAMERA_VIEW_LEASE_REASON = "camera_view"
_CAMERA_VIEW_MONITOR_INTERVAL_SECONDS = 1.0
_CAMERA_VIEW_PROVIDER_START_TIMEOUT_SECONDS = 65.0
_CAMERA_VIEW_ABSOLUTE_LIMIT_SECONDS = 600.0
_CAMERA_ATTACHED_JOIN_WAIT_SECONDS = 2.0
_CAMERA_ATTACHED_JOIN_POLL_SECONDS = 0.05
_DIAGNOSTIC_SAFE_STRING = re.compile(r"^[A-Za-z0-9_.-]{1,32}$")
_HLS_CODEC_STRING = re.compile(
    r"^(avc1|avc3|hvc1|hev1|mp4a|opus|mp4v)\.[0-9A-Fa-f.]+$"
)
_HLS_PART_URI = re.compile(r"^(?:\./)?segment/[0-9]+\.[0-9]+\.m4s$")
_HLS_DIAGNOSTIC_FIELDS = (
    "ha_stream_created",
    "ha_stream_available",
    "ha_stream_worker_error_count",
    "ha_stream_start_worker_count",
    "ha_stream_container_format",
    "ha_stream_video_codec",
    "hls_provider_present",
    "hls_segment_count",
    "hls_part_count",
    "hls_init_bytes",
    "hls_first_part_bytes",
    "hls_first_part_has_keyframe",
    "hls_first_segment_complete",
    "hls_second_segment_created",
)
_HLS_HTTP_DIAGNOSTIC_FIELDS = (
    "hls_endpoint_generated",
    "hls_probe_mode",
    "hls_probe_completed",
    "hls_http_routing_proven",
    "hls_master_probe_attempted",
    "hls_master_http_status",
    "hls_master_content_type_ok",
    "hls_master_bytes",
    "hls_master_has_extm3u",
    "hls_master_has_stream_inf",
    "hls_master_has_playlist_reference",
    "hls_master_codec_string",
    "hls_media_probe_attempted",
    "hls_media_http_status",
    "hls_media_content_type_ok",
    "hls_media_bytes",
    "hls_media_has_extm3u",
    "hls_media_has_map",
    "hls_media_has_part",
    "hls_media_has_extinf",
    "hls_media_part_reference_count",
    "hls_media_segment_reference_count",
    "hls_init_probe_attempted",
    "hls_init_http_status",
    "hls_init_content_type_ok",
    "hls_init_bytes_http",
    "hls_part_probe_attempted",
    "hls_part_http_status",
    "hls_part_content_type_ok",
    "hls_part_bytes_http",
    "camera_frontend_hls_supported",
    "camera_frontend_webrtc_supported",
    "camera_webrtc_provider_present",
)
_HLS_PLAYLIST_CONTENT_TYPES = (
    "application/vnd.apple.mpegurl",
    "application/x-mpegurl",
    "audio/mpegurl",
)
_HLS_MEDIA_CONTENT_TYPES = (
    "video/mp4",
    "application/mp4",
    "application/octet-stream",
)
_HLS_PART_CONTENT_TYPES = ("video/iso.segment",)


def _safe_diagnostic_string(value: Any) -> str | None:
    if isinstance(value, str) and _DIAGNOSTIC_SAFE_STRING.fullmatch(value):
        return value
    return None


def _format_diagnostic_value(value: Any) -> str:
    if value is None:
        return "unknown"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int) and value >= 0:
        return str(value)
    safe = _safe_diagnostic_string(value)
    if safe is not None:
        return safe
    return "unknown"


def _bounded_non_bool_int(value: Any, *, maximum: int | None = None) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        if maximum is not None:
            return min(value, maximum)
        return value
    return None


def _content_type_matches(value: str | None, prefixes: tuple[str, ...]) -> bool:
    if value is None:
        return False
    normalized = value.split(";", 1)[0].strip().lower()
    return any(normalized.startswith(prefix) for prefix in prefixes)


def _extract_hls_codec_string(playlist: str) -> str:
    match = re.search(r'CODECS="([^"]{1,128})"', playlist)
    if match is None:
        return "unknown"
    tokens = [token.strip() for token in match.group(1).split(",")]
    joined = ",".join(tokens)
    if not tokens or len(joined) > 64:
        return "unknown"
    if all(_HLS_CODEC_STRING.fullmatch(token) for token in tokens):
        return joined
    return "unknown"


def _count_bounded(pattern: str, text: str) -> int:
    return min(len(re.findall(pattern, text)), 64)


def _first_relative_part_name(playlist: str) -> str | None:
    match = re.search(r'#EXT-X-PART:[^\n]*URI="([^"]+)"', playlist)
    if match is None:
        return None
    name = match.group(1)
    if _HLS_PART_URI.fullmatch(name) is None:
        return None
    return name


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    domain_data = hass.data.get(DOMAIN, {})
    manager: ComelitMediaSessionManager | None = domain_data.get(
        DATA_MEDIA_SESSIONS, {}
    ).get(entry.entry_id)
    transport: ComelitEntranceMediaTransport | None = domain_data.get(
        DATA_MEDIA_TRANSPORTS, {}
    ).get(entry.entry_id)
    attached_session: ComelitAttachedRingMediaSession | None = domain_data.get(
        DATA_ATTACHED_MEDIA_SESSIONS, {}
    ).get(entry.entry_id)
    attached_transport: ComelitAttachedRingMediaTransport | None = domain_data.get(
        DATA_ATTACHED_MEDIA_TRANSPORTS, {}
    ).get(entry.entry_id)
    media_provider: HAStreamMediaProvider | None = domain_data.get(
        DATA_MEDIA_PROVIDERS, {}
    ).get(entry.entry_id)
    attached_provider: HAStreamMediaProvider | None = domain_data.get(
        DATA_ATTACHED_MEDIA_PROVIDERS, {}
    ).get(entry.entry_id)
    if manager is not None and transport is not None and media_provider is not None:
        camera = ComelitEntranceCamera(
            manager,
            transport,
            media_provider=media_provider,
            attached_session=attached_session,
            attached_transport=attached_transport,
            attached_provider=attached_provider,
        )
        async_add_entities([camera])


class ComelitEntranceCamera(Camera):
    """HA camera that owns the user-facing live-view media lease.

    A real inbound Ring reuses the already-live attached call transaction.
    Otherwise an explicit HA stream request starts one bounded on-demand
    self-activation session. Thumbnail/still requests never start media and
    Home Assistant stream preloading is forced off for this entity.
    """

    _attr_name = "Comelit — Камера подъезда"
    _attr_unique_id = ENTRANCE_CAMERA_UNIQUE_ID
    _attr_icon = "mdi:video"
    _attr_supported_features = CameraEntityFeature.STREAM
    _attr_should_poll = False

    def __init__(
        self,
        manager: ComelitMediaSessionManager,
        transport: ComelitEntranceMediaTransport,
        *,
        media_provider: HAStreamMediaProvider,
        attached_session: ComelitAttachedRingMediaSession | None = None,
        attached_transport: ComelitAttachedRingMediaTransport | None = None,
        attached_provider: HAStreamMediaProvider | None = None,
    ) -> None:
        super().__init__()
        self._manager = manager
        self._transport = transport
        self._media_provider = media_provider
        self._attached_session = attached_session
        self._attached_transport = attached_transport
        self._attached_provider = attached_provider
        self._camera_view_owner: (
            ComelitMediaSessionManager | ComelitAttachedRingMediaSession | None
        ) = None
        self._camera_view_transport: (
            ComelitEntranceMediaTransport | ComelitAttachedRingMediaTransport | None
        ) = None
        self._camera_view_provider: HAStreamMediaProvider | None = None
        self._camera_view_owner_kind: str | None = None
        self._camera_view_native_owner: Any | None = None
        self._camera_view_lock = asyncio.Lock()
        self._camera_view_monitor_task: asyncio.Task[None] | None = None
        self._automatic_start_ready = False
        self._preload_forced_off_once = False
        self._stream_reset_task: asyncio.Task[None] | None = None
        self._last_hls_diagnostics_signature: tuple[Any, ...] | None = None
        self._hls_http_probe_task: asyncio.Task[None] | None = None
        self._hls_http_probe_done = False
        self._hls_http_probe_result: dict[str, Any] | None = None
        self._latency_timeline: CameraRequestLatencyTimeline | None = None
        self._camera_view_last_end_reason: str | None = None
        self._camera_view_last_end_at: str | None = None
        self.entity_id = ENTRANCE_CAMERA_ENTITY_ID

    @property
    def use_stream_for_stills(self) -> bool:
        """Never let thumbnail/still polling bootstrap a Comelit media session."""
        return False

    @property
    def available(self) -> bool:
        return super().available and (
            self._manager.phase != MEDIA_PHASE_ERROR
            or self._manager.preview_recovery_confirmed
        )

    def _camera_view_is_active(self) -> bool:
        owner = self._camera_view_owner
        native_owner = self._camera_view_native_owner
        return bool(owner is not None and owner.active and (
            native_owner is None or self._transport.preview_owner is native_owner))

    def _attached_hls_viewer_active(self) -> bool:
        # Camera.create_stream also serves HA's recorder. A camera lease
        # only defers call completion while its live HLS output is in use.
        stream = self.stream
        if self._camera_view_owner is not self._attached_session or stream is None:
            return False
        try:
            provider = stream.outputs().get(HLS_PROVIDER)
        except Exception:
            # The existing camera monitor retires an unobservable output.
            return True
        return provider is not None and not bool(getattr(provider, "idle", False))

    def _camera_view_binding(self) -> tuple[object | None, object | None]:
        return self._camera_view_owner, self._camera_view_native_owner

    def _camera_view_matches(self, binding: tuple[object | None, object | None]) -> bool:
        return binding[0] is self._camera_view_owner and binding[1] is self._camera_view_native_owner

    @property
    def is_streaming(self) -> bool:
        if self._camera_view_owner is not None:
            return self._camera_view_is_active()
        attached = self._attached_session
        return (
            self._manager.active and self._transport.video_forwarding
        ) or bool(attached is not None and attached.active)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        status = self._manager.status()
        video_age = self._transport.video_last_packet_age_seconds
        audio_age = self._transport.audio_last_packet_age_seconds
        attrs = {
            "media_active": status["active"],
            "media_phase": status["phase"],
            "media_preview_joinable": bool(
                status["phase"] == "active" and status["active"]
                and getattr(self._transport, "preview_joinable", False)
            ),
            "media_recovery_admitted": getattr(
                self._manager, "call_recovery_admission_confirmed", False
            ) is True,
            "expires_at": status["expires_at"],
            "remaining_seconds": status["remaining_seconds"],
            "listener_paused": status["listener_paused"],
            "video_forwarding": self._transport.video_forwarding,
            "audio_forwarding": self._transport.audio_forwarding,
            "video_packet_count": self._transport.video_packet_count,
            "audio_packet_count": self._transport.audio_packet_count,
            "video_last_packet_age_seconds": (
                round(video_age, 1) if video_age is not None else None
            ),
            "audio_last_packet_age_seconds": (
                round(audio_age, 1) if audio_age is not None else None
            ),
            "automatic_session_start": True,
            "automatic_session_start_trigger": "ha_stream_request",
            "thumbnail_starts_session": False,
            "preload_stream_allowed": False,
            "camera_view_owner": self._camera_view_owner_kind,
            "camera_view_last_end_reason": self._camera_view_last_end_reason,
            "camera_view_last_end_at": self._camera_view_last_end_at,
            "attached_media_active": bool(
                self._attached_session is not None and self._attached_session.active
            ),
            "hard_limit_seconds": self._manager.hard_limit_seconds,
        }
        attrs.update(self._transport.video_recovery_diagnostics())
        if self._attached_transport is not None:
            attrs.update(self._attached_transport.video_observability_diagnostics())
        attrs.update(self._transport.native_runtime_identity_diagnostics())
        attrs.update(self._transport.native_marker_diagnostics())
        attrs.update(self._hls_runtime_diagnostics())
        attrs.update(self._hls_http_boundary_diagnostics())
        return attrs

    def _new_hls_http_probe_result(self) -> dict[str, Any]:
        result: dict[str, Any] = dict.fromkeys(_HLS_HTTP_DIAGNOSTIC_FIELDS)
        result.update(
            {
                "hls_endpoint_generated": False,
                "hls_probe_mode": "none",
                "hls_probe_completed": False,
                "hls_http_routing_proven": False,
                "hls_master_probe_attempted": False,
                "hls_master_codec_string": "unknown",
                "hls_media_probe_attempted": False,
                "hls_init_probe_attempted": False,
                "hls_part_probe_attempted": False,
            }
        )
        result.update(self._camera_frontend_capability_diagnostics())
        return result

    def _hls_http_boundary_diagnostics(self) -> dict[str, Any]:
        result = self._new_hls_http_probe_result()
        if self._hls_http_probe_result is not None:
            result.update(self._hls_http_probe_result)
        return result

    def _reset_hls_http_probe_state(self) -> None:
        if self._hls_http_probe_task is not None and not self._hls_http_probe_task.done():
            self._hls_http_probe_task.cancel()
        self._hls_http_probe_task = None
        self._hls_http_probe_done = False
        self._hls_http_probe_result = None

    def _camera_frontend_capability_diagnostics(self) -> dict[str, bool | None]:
        hls_supported: bool | None = None
        webrtc_supported: bool | None = None
        provider_present: bool | None = None
        try:
            capabilities = self.camera_capabilities
        except Exception:
            capabilities = None
        try:
            stream_types = capabilities.frontend_stream_types
        except Exception:
            stream_types = None
        if (
            StreamType is not None
            and isinstance(stream_types, (set, frozenset, list, tuple))
        ):
            try:
                hls_supported = StreamType.HLS in stream_types
                webrtc_supported = StreamType.WEB_RTC in stream_types
            except Exception:
                hls_supported = None
                webrtc_supported = None
        try:
            provider_present = getattr(self, "webrtc_provider", None) is not None
        except Exception:
            provider_present = None
        return {
            "camera_frontend_hls_supported": hls_supported,
            "camera_frontend_webrtc_supported": webrtc_supported,
            "camera_webrtc_provider_present": provider_present,
        }

    def _hls_runtime_diagnostics(self) -> dict[str, Any]:
        diagnostics: dict[str, Any] = dict.fromkeys(_HLS_DIAGNOSTIC_FIELDS)
        stream = None
        try:
            stream = self.stream
        except Exception:
            stream = None

        diagnostics["ha_stream_created"] = stream is not None
        diagnostics["hls_provider_present"] = False
        if stream is None:
            return diagnostics

        try:
            available = getattr(stream, "available", None)
            if isinstance(available, bool):
                diagnostics["ha_stream_available"] = available
        except Exception:
            pass

        try:
            stream_diagnostics = stream.get_diagnostics()
        except Exception:
            stream_diagnostics = None
        if isinstance(stream_diagnostics, dict):
            diagnostics["ha_stream_container_format"] = _safe_diagnostic_string(
                stream_diagnostics.get("container_format")
            )
            diagnostics["ha_stream_video_codec"] = _safe_diagnostic_string(
                stream_diagnostics.get("video_codec")
            )
            worker_error = stream_diagnostics.get("worker_error")
            if (
                isinstance(worker_error, int)
                and not isinstance(worker_error, bool)
                and worker_error >= 0
            ):
                diagnostics["ha_stream_worker_error_count"] = worker_error
            start_worker = stream_diagnostics.get("start_worker")
            if (
                isinstance(start_worker, int)
                and not isinstance(start_worker, bool)
                and start_worker >= 0
            ):
                diagnostics["ha_stream_start_worker_count"] = start_worker

        try:
            outputs = stream.outputs()
        except Exception:
            outputs = None
        provider = None
        if outputs is not None:
            try:
                provider = outputs.get(HLS_PROVIDER)
            except Exception:
                provider = None
        diagnostics["hls_provider_present"] = provider is not None

        segments = None
        if provider is not None:
            try:
                segments = provider.get_segments()
            except Exception:
                segments = None
        if segments is None:
            return diagnostics

        try:
            segment_count = len(segments)
        except Exception:
            segment_count = None

        segments_list = []
        try:
            for index, segment in enumerate(segments):
                if index >= 64:
                    break
                segments_list.append(segment)
        except Exception:
            return diagnostics
        if segment_count is None:
            segment_count = len(segments_list)

        diagnostics["hls_segment_count"] = segment_count
        diagnostics["hls_second_segment_created"] = segment_count >= 2
        part_count = 0
        first_parts = []
        for index, segment in enumerate(segments_list):
            try:
                parts = segment.parts
            except Exception:
                parts = ()
            try:
                part_count += len(parts)
            except Exception:
                bounded_parts = []
                try:
                    for part_index, part in enumerate(parts):
                        if part_index >= 256:
                            break
                        bounded_parts.append(part)
                except Exception:
                    bounded_parts = []
                parts = bounded_parts
                part_count += len(bounded_parts)
            if index == 0:
                try:
                    first_parts = list(parts[:256])
                except Exception:
                    first_parts = []
                    try:
                        for part_index, part in enumerate(parts):
                            if part_index >= 256:
                                break
                            first_parts.append(part)
                    except Exception:
                        first_parts = []
        diagnostics["hls_part_count"] = part_count
        if not segments_list:
            return diagnostics

        first_segment = segments_list[0]
        try:
            diagnostics["hls_init_bytes"] = len(first_segment.init)
        except Exception:
            diagnostics["hls_init_bytes"] = None
        try:
            diagnostics["hls_first_segment_complete"] = bool(first_segment.complete)
        except Exception:
            diagnostics["hls_first_segment_complete"] = None
        if not first_parts:
            return diagnostics

        first_part = first_parts[0]
        try:
            diagnostics["hls_first_part_bytes"] = len(first_part.data)
        except Exception:
            diagnostics["hls_first_part_bytes"] = None
        try:
            diagnostics["hls_first_part_has_keyframe"] = bool(first_part.has_keyframe)
        except Exception:
            diagnostics["hls_first_part_has_keyframe"] = None
        return diagnostics

    def _async_handle_stream_update(self) -> None:
        """HA Stream's own update callback: the bounded HLS latency observer."""
        self._record_hls_latency_boundaries()
        self.async_write_ha_state()

    def _record_hls_latency_boundaries(self) -> None:
        timeline = self._latency_timeline
        if timeline is None or timeline.emitted:
            return
        diagnostics = self._hls_runtime_diagnostics()
        loop = asyncio.get_running_loop()
        if diagnostics.get("hls_provider_present"):
            timeline.mark(T19_HLS_PROVIDER_PRESENT, loop.time())
        if diagnostics.get("hls_first_part_bytes") is not None:
            timeline.mark(T20_HLS_FIRST_PART, loop.time())
        if diagnostics.get("hls_first_segment_complete"):
            timeline.mark(T21_HLS_FIRST_COMPLETE_SEGMENT, loop.time())
        if timeline.is_complete():
            self._emit_latency_log(timeline)

    def _emit_latency_log(self, timeline: CameraRequestLatencyTimeline) -> None:
        if timeline.emitted:
            return
        timeline.mark_emitted()
        _LOGGER.info("%s", timeline.log_line())

    def _log_hls_runtime_diagnostics_if_changed(self) -> None:
        payload = self._hls_runtime_diagnostics()
        active_transport = self._camera_view_transport or self._transport
        payload["video_packet_count"] = getattr(
            active_transport, "video_packet_count", 0
        )
        signature = tuple((field, payload[field]) for field in sorted(payload))
        if signature == self._last_hls_diagnostics_signature:
            return
        self._last_hls_diagnostics_signature = signature
        _LOGGER.info(
            "Comelit HLS diagnostics: %s",
            " ".join(
                f"{key}={_format_diagnostic_value(value)}"
                for key, value in sorted(payload.items())
            ),
        )

    async def _async_disable_preload_stream(self) -> bool:
        """Persistently disable HA stream preloading for this intercom camera."""
        try:
            settings = await get_dynamic_camera_stream_settings(
                self.hass, self.entity_id
            )
            if not settings.preload_stream:
                self._automatic_start_ready = True
                return True

            prefs = self.hass.data.get(DATA_CAMERA_PREFS)
            if prefs is None:
                _LOGGER.error(
                    "Comelit automatic camera start blocked: camera preferences unavailable"
                )
                self._automatic_start_ready = False
                return False

            await prefs.async_update(self.entity_id, preload_stream=False)
            self._preload_forced_off_once = True
            settings = await get_dynamic_camera_stream_settings(
                self.hass, self.entity_id
            )
            self._automatic_start_ready = not settings.preload_stream
            if not self._automatic_start_ready:
                _LOGGER.error(
                    "Comelit automatic camera start blocked: preload_stream remained enabled"
                )
            return self._automatic_start_ready
        except Exception:
            _LOGGER.exception(
                "Comelit automatic camera start blocked: cannot disable preload_stream"
            )
            self._automatic_start_ready = False
            return False

    async def _async_wait_for_attached_claim(self) -> bool:
        """Wait briefly for a just-observed inbound Ring to claim its session."""
        session = self._attached_session
        if session is None:
            return False
        loop = asyncio.get_running_loop()
        deadline = loop.time() + _CAMERA_ATTACHED_JOIN_WAIT_SECONDS
        while loop.time() < deadline:
            if session.claimed:
                return True
            await asyncio.sleep(_CAMERA_ATTACHED_JOIN_POLL_SECONDS)
        return session.claimed

    async def _async_bind_camera_view(
        self,
        owner: ComelitMediaSessionManager | ComelitAttachedRingMediaSession,
        transport: ComelitEntranceMediaTransport | ComelitAttachedRingMediaTransport,
        provider: HAStreamMediaProvider,
        *,
        owner_kind: str,
    ) -> None:
        native_owner = getattr(transport, "preview_owner", None) if owner_kind == "on_demand" else None
        try:
            await provider.async_acquire_consumer(_CAMERA_VIEW_LEASE_REASON)
        except BaseException:
            try:
                await self._async_release_view_lease(owner, native_owner)
            finally:
                raise
        if native_owner is not None and (transport.preview_owner is not native_owner or not owner.active):
            try:
                await provider.async_release_consumer(_CAMERA_VIEW_LEASE_REASON)
            finally:
                await self._async_release_view_lease(owner, native_owner)
            raise HomeAssistantError("Comelit camera-view owner changed")
        self._camera_view_native_owner = native_owner
        self._camera_view_owner = owner
        self._camera_view_transport = transport
        self._camera_view_provider = provider
        self._camera_view_owner_kind = owner_kind

    async def _async_acquire_camera_view_media(self) -> None:
        """Acquire one camera-view lease, preferring an inbound Ring transaction."""
        timeline = self._latency_timeline
        if timeline is not None:
            timeline.mark(T01_LEASE_ACQUIRE_BEGIN, asyncio.get_running_loop().time())
        async with self._camera_view_lock:
            if self._camera_view_owner is not None:
                if self._camera_view_is_active():
                    return
                if self._camera_view_native_owner is not None:
                    await self._async_release_camera_view_media_locked()
                else:
                    self._camera_view_owner = None
                    self._camera_view_transport = None
                    self._camera_view_provider = None
                    self._camera_view_owner_kind = None

            attached_session = self._attached_session
            attached_transport = self._attached_transport
            attached_provider = self._attached_provider

            if attached_session is not None and attached_session.claimed:
                if attached_transport is None or attached_provider is None:
                    raise HomeAssistantError(
                        "Comelit attached Ring media provider is unavailable"
                    )
                await attached_session.async_acquire(
                    panel="entrance",
                    reason=_CAMERA_VIEW_LEASE_REASON,
                )
                await self._async_bind_camera_view(
                    attached_session,
                    attached_transport,
                    attached_provider,
                    owner_kind="attached_inbound",
                )
                return

            # Diagnostic-only: only attach the timeline when this call is
            # actually about to cold-bootstrap the on-demand transport (phase
            # is INACTIVE), so an unrelated reused-session or synthetic-ring
            # acquire sharing this same manager/transport never has its
            # native markers mis-attributed to this request's timeline.
            bootstrap_timeline = (
                timeline
                if timeline is not None
                and self._manager.phase == MEDIA_PHASE_INACTIVE
                else None
            )
            if bootstrap_timeline is not None:
                self._manager.set_latency_timeline(bootstrap_timeline)
                self._transport.set_latency_timeline(bootstrap_timeline)
            acquire_failed = False
            try:
                await self._manager.async_acquire(
                    panel="entrance",
                    reason=_CAMERA_VIEW_LEASE_REASON,
                )
            except media_session.ComelitMediaSessionError as exc:
                acquire_failed = True
                # A Ring can win the race after the claimed check above. The
                # on-demand manager rejects attached media before pausing the
                # listener or sending any network request, so joining the now
                # claimed inbound transaction is not a retry of an ambiguous
                # media bootstrap.
                if (
                    str(exc) == "attached_inbound_media_busy"
                    and attached_session is not None
                    and attached_transport is not None
                    and attached_provider is not None
                    and await self._async_wait_for_attached_claim()
                ):
                    try:
                        await attached_session.async_acquire(
                            panel="entrance",
                            reason=_CAMERA_VIEW_LEASE_REASON,
                        )
                    except ComelitAttachedMediaError:
                        raise
                    await self._async_bind_camera_view(
                        attached_session,
                        attached_transport,
                        attached_provider,
                        owner_kind="attached_inbound",
                    )
                    return
                raise
            finally:
                if bootstrap_timeline is not None:
                    self._manager.set_latency_timeline(None)
                    if acquire_failed:
                        # On success the transport's background reader task
                        # keeps consuming markers past this point (T15/T16
                        # arrive later), so only clear it here on failure.
                        self._transport.set_latency_timeline(None)

            await self._async_bind_camera_view(
                self._manager,
                self._transport,
                self._media_provider,
                owner_kind="on_demand",
            )

    @staticmethod
    async def _async_release_view_lease(owner: Any, native_owner: Any) -> None:
        scoped = getattr(owner, "async_release_preview_owner", None)
        if native_owner is not None and callable(scoped):
            await scoped(reason=_CAMERA_VIEW_LEASE_REASON, owner=native_owner)
        else:
            await owner.async_release(reason=_CAMERA_VIEW_LEASE_REASON)

    async def _async_release_camera_view_media(self) -> bool:
        async with self._camera_view_lock:
            return await self._async_release_camera_view_media_locked()

    async def _async_release_camera_view_media_locked(self) -> bool:
        timeline = self._latency_timeline
        if timeline is not None and not timeline.emitted:
            self._emit_latency_log(timeline)
        owner = self._camera_view_owner
        provider = self._camera_view_provider
        native_owner = self._camera_view_native_owner
        self._camera_view_owner = None
        self._camera_view_transport = None
        self._camera_view_provider = None
        self._camera_view_owner_kind = None
        self._camera_view_native_owner = None
        if owner is None:
            return False
        if provider is not None:
            try:
                await provider.async_release_consumer(_CAMERA_VIEW_LEASE_REASON)
            except Exception:
                _LOGGER.exception("Failed to release Comelit camera-view stream consumer")
        try:
            await self._async_release_view_lease(owner, native_owner)
        except Exception:
            _LOGGER.exception("Failed to release Comelit camera-view media lease")
        return True

    async def stream_source(self) -> str | None:
        """Return the local SDP for the camera-owned live-view lease."""
        owner = self._camera_view_owner
        transport = self._camera_view_transport
        if owner is None or transport is None or not self._camera_view_is_active():
            return None
        binding = self._camera_view_binding()
        path = transport.local_sdp_path
        ready = await self.hass.async_add_executor_job(
            lambda: transport.local_sdp_ready
        )
        if not ready:
            return None
        if not self._camera_view_matches(binding) or not self._camera_view_is_active():
            return None
        return str(path)

    async def async_create_stream(self) -> Stream | None:
        """Start media only for an explicit HA stream/record request."""
        if not self._automatic_start_ready:
            preload_was_forced_off = self._preload_forced_off_once
            if not await self._async_disable_preload_stream():
                return None
            if (
                self._preload_forced_off_once
                and not preload_was_forced_off
            ):
                # If this call itself had to turn off HA preload, it may be the
                # startup preloader that already passed its preference check.
                # Fail this one request closed; the next explicit stream
                # request is allowed with preload persistently disabled.
                return None

        if not self._create_stream_lock:
            self._create_stream_lock = asyncio.Lock()

        async with self._create_stream_lock:
            if self.stream is not None and self._camera_view_is_active():
                return self.stream
            if self._camera_view_native_owner is not None and not self._camera_view_is_active():
                await self._async_end_camera_view("media_owner_inactive", expected=self._camera_view_binding())
            elif self.stream is not None:
                await self._async_reset_stream()
            if self._camera_view_owner is None:
                monitor = self._camera_view_monitor_task
                if monitor is not None and not monitor.done():
                    monitor.cancel()
                    try:
                        await monitor
                    except asyncio.CancelledError:
                        pass

            timeline = CameraRequestLatencyTimeline()
            timeline.mark(T00_CAMERA_REQUEST, asyncio.get_running_loop().time())
            self._latency_timeline = timeline

            await self._async_acquire_camera_view_media()
            try:
                provider = self._camera_view_provider
                if provider is None:
                    raise HomeAssistantError(
                        "Comelit live-view stream provider is unavailable"
                    )
                stream = await provider.async_get_stream()
                if stream is None or (self._camera_view_native_owner is not None and not self._camera_view_is_active()):
                    raise HomeAssistantError(
                        "Comelit live-view media source did not become ready"
                    )
                timeline.mark(T18_HA_STREAM_READY, asyncio.get_running_loop().time())
                stream.set_update_callback(self._async_handle_stream_update)
                self.stream = stream
                self._reset_hls_http_probe_state()
                self._last_hls_diagnostics_signature = None
                self._start_camera_view_monitor()
                return stream
            except BaseException:
                await self._async_release_camera_view_media()
                raise

    async def async_camera_image(
        self,
        width: int | None = None,
        height: int | None = None,
    ) -> bytes | None:
        """Return a still only if a live stream already owns media.

        This method deliberately never enters stream creation, preventing
        entity-picture/thumbnail polling from opening the intercom camera.
        """
        owner = self._camera_view_owner
        stream = self.stream
        if owner is None or not owner.active or stream is None:
            return None
        if not self._camera_view_is_active():
            return None
        return await stream.async_get_image(width=width, height=height)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        await self._async_disable_preload_stream()
        attached = self._attached_session
        if attached is not None:
            attached.set_camera_view_probe(self._attached_hls_viewer_active)
            self.async_on_remove(lambda: attached.set_camera_view_probe(None))
        self.async_on_remove(
            self._manager.async_add_status_listener(self._handle_status_update)
        )
        self.async_on_remove(
            self._transport.async_add_status_listener(self._handle_status_update)
        )

    async def async_will_remove_from_hass(self) -> None:
        monitor = self._camera_view_monitor_task
        self._camera_view_monitor_task = None
        if monitor is not None and not monitor.done():
            monitor.cancel()
            try:
                await monitor
            except asyncio.CancelledError:
                pass

        reset_task = self._stream_reset_task
        self._stream_reset_task = None
        if reset_task is not None and not reset_task.done():
            reset_task.cancel()
            try:
                await reset_task
            except asyncio.CancelledError:
                pass

        await self._async_reset_stream()
        await self._async_release_camera_view_media()
        await super().async_will_remove_from_hass()

    def _handle_status_update(self) -> None:
        owner = self._camera_view_owner
        if owner is not None and not self._camera_view_is_active() and self.stream is not None:
            if self._stream_reset_task is None or self._stream_reset_task.done():
                self._stream_reset_task = self.hass.async_create_task(
                    self._async_end_camera_view("media_owner_inactive", expected=self._camera_view_binding()),
                    "end Comelit camera view after media owner stopped",
                )
        hls_diagnostics = self._hls_runtime_diagnostics()
        if (
            hls_diagnostics["ha_stream_created"]
            and hls_diagnostics["hls_provider_present"]
            and isinstance(hls_diagnostics["hls_segment_count"], int)
            and hls_diagnostics["hls_segment_count"] >= 2
            and not self._hls_http_probe_done
            and (
                self._hls_http_probe_task is None
                or self._hls_http_probe_task.done()
            )
        ):
            self._hls_http_probe_task = self.hass.async_create_task(
                self._async_probe_hls_http_boundary(),
                "probe Comelit HLS HTTP boundary",
            )
        self._log_hls_runtime_diagnostics_if_changed()
        self.async_write_ha_state()

    def _start_camera_view_monitor(self) -> None:
        task = self._camera_view_monitor_task
        if task is not None and not task.done():
            return
        self._camera_view_monitor_task = self.hass.async_create_task(
            self._async_monitor_camera_view(),
            "monitor Comelit camera live-view lease",
        )

    async def _async_monitor_camera_view(self) -> None:
        """Release media after HA removes the last stream consumer.

        HLS itself owns the viewer-idle timer. This monitor only observes the
        provider lifecycle; it does not invent a second idle timeout. A short
        startup bound prevents an abandoned async_create_stream() call from
        holding Comelit media when no provider is ever attached.
        """
        loop = asyncio.get_running_loop()
        provider_start_deadline = (
            loop.time() + _CAMERA_VIEW_PROVIDER_START_TIMEOUT_SECONDS
        )
        absolute_deadline = loop.time() + _CAMERA_VIEW_ABSOLUTE_LIMIT_SECONDS
        provider_seen = False
        reason = "provider_never_started"
        binding = self._camera_view_binding()

        try:
            while True:
                if not self._camera_view_matches(binding):
                    return
                owner = self._camera_view_owner
                stream = self.stream
                if owner is None or stream is None:
                    reason = "camera_view_missing"
                    break
                if not self._camera_view_is_active():
                    reason = "media_owner_inactive"
                    break
                if loop.time() >= absolute_deadline:
                    reason = "camera_view_absolute_timeout"
                    break

                try:
                    outputs = stream.outputs()
                except Exception:
                    reason = "stream_outputs_unavailable"
                    break

                if owner is self._attached_session:
                    # An idle HLS viewer can leave while recording continues
                    # on the same stream. Reuse the existing output monitor.
                    owner.reconsider_call_auto_completion()

                if outputs:
                    provider_seen = True
                    hls_provider = outputs.get(HLS_PROVIDER)
                    non_hls_present = any(
                        name != HLS_PROVIDER for name in outputs
                    )
                    if (
                        hls_provider is not None
                        and not non_hls_present
                        and bool(getattr(hls_provider, "idle", False))
                    ):
                        reason = "hls_idle"
                        break
                elif provider_seen:
                    reason = "last_stream_provider_removed"
                    break
                elif loop.time() >= provider_start_deadline:
                    reason = "provider_never_started"
                    break

                await asyncio.sleep(_CAMERA_VIEW_MONITOR_INTERVAL_SECONDS)
        except asyncio.CancelledError:
            raise
        else:
            await self._async_end_camera_view(reason, expected=binding)
        finally:
            if self._camera_view_monitor_task is asyncio.current_task():
                self._camera_view_monitor_task = None

    async def _async_end_camera_view(self, reason: str, *, expected: tuple[object | None, object | None] | None = None) -> bool:
        async with self._camera_view_lock:
            if expected is not None and not self._camera_view_matches(expected):
                return False
            _LOGGER.debug("Ending Comelit camera live view: %s", reason)
            self._camera_view_last_end_reason = reason
            self._camera_view_last_end_at = datetime.now(UTC).isoformat()
            await self._async_reset_stream()
            return await self._async_release_camera_view_media_locked()

    async def _async_reset_stream(self) -> None:
        """Detach the camera entity without stopping a Ring-shared HA Stream.

        The selected HAStreamMediaProvider owns the Stream object. Releasing
        the camera consumer closes it only when no Ring/recording consumer
        remains.
        """
        self._reset_hls_http_probe_state()
        self._last_hls_diagnostics_signature = None
        self.stream = None

    async def _async_probe_hls_http_boundary(self) -> None:
        result = self._new_hls_http_probe_result()
        try:
            result.update(await self._async_build_hls_http_boundary_result())
        except asyncio.CancelledError:
            # Unload/stream replacement cancels this probe; do not publish a
            # misleading completed snapshot or suppress task cancellation.
            raise
        except Exception:
            result["hls_probe_mode"] = "unavailable"

        result["hls_probe_completed"] = True
        result.update(self._camera_frontend_capability_diagnostics())
        self._hls_http_probe_result = result
        self._hls_http_probe_done = True
        _LOGGER.info(
            "Comelit HLS HTTP diagnostics: %s",
            " ".join(
                f"{key}={_format_diagnostic_value(result.get(key))}"
                for key in _HLS_HTTP_DIAGNOSTIC_FIELDS
            ),
        )
        self.async_write_ha_state()

    async def _async_build_hls_http_boundary_result(self) -> dict[str, Any]:
        stream = self.stream
        if stream is None:
            result = self._new_hls_http_probe_result()
            result["hls_probe_mode"] = "unavailable"
            return result

        endpoint = self._hls_endpoint_fragment(stream)
        if endpoint is None:
            return await self._async_direct_render_hls_probe(
                stream,
                hls_endpoint_generated=False,
            )

        if get_url is None or async_get_clientsession is None or ClientTimeout is None:
            return await self._async_direct_render_hls_probe(
                stream,
                hls_endpoint_generated=True,
            )

        try:
            base = get_url(
                self.hass,
                allow_internal=True,
                allow_external=False,
                prefer_external=False,
                allow_cloud=False,
            )
        except NoURLAvailableError:
            return await self._async_direct_render_hls_probe(
                stream,
                hls_endpoint_generated=True,
            )
        except Exception:
            return await self._async_direct_render_hls_probe(
                stream,
                hls_endpoint_generated=True,
            )

        return await self._async_self_http_hls_probe(base, endpoint)

    def _hls_endpoint_fragment(self, stream: Stream) -> str | None:
        try:
            endpoint = stream.endpoint_url(HLS_PROVIDER)
        except Exception:
            return None
        if not isinstance(endpoint, str) or not endpoint:
            return None
        return endpoint

    async def _async_self_http_hls_probe(
        self,
        base: str,
        endpoint: str,
    ) -> dict[str, Any]:
        result = self._new_hls_http_probe_result()
        result["hls_endpoint_generated"] = True
        result["hls_probe_mode"] = "self_http"
        session = async_get_clientsession(self.hass)
        timeout = ClientTimeout(total=10)
        master_address = urljoin(base.rstrip("/") + "/", endpoint.lstrip("/"))
        master = await self._async_fetch_hls_scalar(
            session,
            master_address,
            timeout,
            _HLS_PLAYLIST_CONTENT_TYPES,
            read_text=True,
        )
        result.update(
            {
                "hls_master_probe_attempted": True,
                "hls_master_http_status": master["status"],
                "hls_master_content_type_ok": master["content_type_ok"],
                "hls_master_bytes": master["bytes"],
            }
        )
        master_text = master["text"]
        if isinstance(master_text, str):
            result.update(
                {
                    "hls_master_has_extm3u": "#EXTM3U" in master_text,
                    "hls_master_has_stream_inf": "#EXT-X-STREAM-INF" in master_text,
                    "hls_master_has_playlist_reference": (
                        _count_bounded(r"\.m3u8(?:\?|$)", master_text) == 1
                    ),
                    "hls_master_codec_string": _extract_hls_codec_string(master_text),
                }
            )

        media_address = master_address.replace("master_playlist.m3u8", "playlist.m3u8")
        media = await self._async_fetch_hls_scalar(
            session,
            media_address,
            timeout,
            _HLS_PLAYLIST_CONTENT_TYPES,
            read_text=True,
        )
        result.update(
            {
                "hls_media_probe_attempted": True,
                "hls_media_http_status": media["status"],
                "hls_media_content_type_ok": media["content_type_ok"],
                "hls_media_bytes": media["bytes"],
            }
        )
        media_text = media["text"]
        part_name = None
        if isinstance(media_text, str):
            part_name = _first_relative_part_name(media_text)
            result.update(
                {
                    "hls_media_has_extm3u": "#EXTM3U" in media_text,
                    "hls_media_has_map": "#EXT-X-MAP" in media_text,
                    "hls_media_has_part": "#EXT-X-PART" in media_text,
                    "hls_media_has_extinf": "#EXTINF" in media_text,
                    "hls_media_part_reference_count": _count_bounded(
                        r'#EXT-X-PART:[^\n]*URI="[^"]+\.m4s"', media_text
                    ),
                    "hls_media_segment_reference_count": min(
                        _count_bounded(r"#EXTINF", media_text),
                        _count_bounded(r"(?m)^[^#\n][^\n]*\.m4s(?:\?|$)", media_text),
                    ),
                }
            )

        init_address = media_address.replace("playlist.m3u8", "init.mp4")
        init = await self._async_fetch_hls_scalar(
            session,
            init_address,
            timeout,
            _HLS_MEDIA_CONTENT_TYPES,
            read_text=False,
        )
        result.update(
            {
                "hls_init_probe_attempted": True,
                "hls_init_http_status": init["status"],
                "hls_init_content_type_ok": init["content_type_ok"],
                "hls_init_bytes_http": init["bytes"],
            }
        )

        if part_name is not None:
            part_address = urljoin(media_address, part_name)
            part = await self._async_fetch_hls_scalar(
                session,
                part_address,
                timeout,
                _HLS_PART_CONTENT_TYPES,
                read_text=False,
            )
            result.update(
                {
                    "hls_part_probe_attempted": True,
                    "hls_part_http_status": part["status"],
                    "hls_part_content_type_ok": part["content_type_ok"],
                    "hls_part_bytes_http": part["bytes"],
                }
            )

        attempt_fields = (
            "hls_master_probe_attempted",
            "hls_media_probe_attempted",
            "hls_init_probe_attempted",
            "hls_part_probe_attempted",
        )
        status_fields = (
            "hls_master_http_status",
            "hls_media_http_status",
            "hls_init_http_status",
            "hls_part_http_status",
        )
        result["hls_http_routing_proven"] = all(
            result.get(field) is True for field in attempt_fields
        ) and all(
            _bounded_non_bool_int(result.get(field)) is not None
            and 200 <= result[field] < 300
            for field in status_fields
        )
        return result

    async def _async_fetch_hls_scalar(
        self,
        session: Any,
        address: str,
        timeout: Any,
        content_types: tuple[str, ...],
        *,
        read_text: bool,
    ) -> dict[str, Any]:
        scalar = {
            "status": None,
            "content_type_ok": None,
            "bytes": None,
            "text": None,
        }
        try:
            async with session.get(
                address,
                allow_redirects=False,
                timeout=timeout,
            ) as response:
                scalar["status"] = _bounded_non_bool_int(response.status)
                content_type_ok = _content_type_matches(
                    response.headers.get("Content-Type"),
                    content_types,
                )
                if 300 <= response.status < 400:
                    content_type_ok = False
                scalar["content_type_ok"] = content_type_ok
                body = await response.read()
                scalar["bytes"] = len(body)
                if read_text:
                    scalar["text"] = body[:65536].decode("utf-8", "replace")
        except Exception:
            pass
        return scalar

    async def _async_direct_render_hls_probe(
        self,
        stream: Stream,
        *,
        hls_endpoint_generated: bool,
    ) -> dict[str, Any]:
        result = self._new_hls_http_probe_result()
        result["hls_http_routing_proven"] = False
        if HlsMasterPlaylistView is None or HlsPlaylistView is None:
            result["hls_probe_mode"] = "unavailable"
            return result
        try:
            outputs = stream.outputs()
            track = outputs.get(HLS_PROVIDER)
        except Exception:
            track = None
        if track is None:
            result["hls_probe_mode"] = "unavailable"
            return result
        result["hls_probe_mode"] = "direct_render"
        result["hls_master_probe_attempted"] = True
        result["hls_media_probe_attempted"] = True
        result["hls_master_http_status"] = None
        result["hls_media_http_status"] = None
        result["hls_init_http_status"] = None
        result["hls_part_http_status"] = None
        try:
            master_text = HlsMasterPlaylistView.render(track)
            if inspect.isawaitable(master_text):
                master_text = await master_text
            media_text = HlsPlaylistView.render(track)
            if inspect.isawaitable(media_text):
                media_text = await media_text
            if not isinstance(master_text, str) or not isinstance(media_text, str):
                result["hls_probe_mode"] = "unavailable"
                return result
            result["hls_endpoint_generated"] = hls_endpoint_generated
            result["hls_master_bytes"] = len(master_text.encode("utf-8"))
            result["hls_media_bytes"] = len(media_text.encode("utf-8"))
            if master_text:
                result.update(
                    {
                        "hls_master_has_extm3u": "#EXTM3U" in master_text,
                        "hls_master_has_stream_inf": "#EXT-X-STREAM-INF" in master_text,
                        "hls_master_has_playlist_reference": (
                            _count_bounded(r"\.m3u8(?:\?|$)", master_text) == 1
                        ),
                        "hls_master_codec_string": _extract_hls_codec_string(
                            master_text
                        ),
                    }
                )
            if media_text:
                result.update(
                    {
                        "hls_media_has_extm3u": "#EXTM3U" in media_text,
                        "hls_media_has_map": "#EXT-X-MAP" in media_text,
                        "hls_media_has_part": "#EXT-X-PART" in media_text,
                        "hls_media_has_extinf": "#EXTINF" in media_text,
                        "hls_media_part_reference_count": _count_bounded(
                            r'#EXT-X-PART:[^\n]*URI="[^"]+\.m4s"', media_text
                        ),
                        "hls_media_segment_reference_count": min(
                            _count_bounded(r"#EXTINF", media_text),
                            _count_bounded(
                                r"(?m)^[^#\n][^\n]*\.m4s(?:\?|$)",
                                media_text,
                            ),
                        ),
                    }
                )
        except Exception:
            result["hls_probe_mode"] = "unavailable"
        result["hls_http_routing_proven"] = False
        result["hls_master_http_status"] = None
        result["hls_media_http_status"] = None
        result["hls_init_http_status"] = None
        result["hls_part_http_status"] = None
        return result
