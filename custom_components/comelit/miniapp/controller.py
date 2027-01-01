from __future__ import annotations

import asyncio
from dataclasses import dataclass
import hashlib
import logging
from pathlib import Path
import re
from typing import Any, Callable

from homeassistant.components.camera import async_request_stream, get_camera_from_entity_id
from homeassistant.components.camera.const import StreamType
from homeassistant.components.stream import HLS_PROVIDER
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import label_registry as lr

from ..attached_media import ComelitAttachedRingMediaSession
from ..const import (
    CONF_MINIAPP_ALLOWED_USER_IDS,
    CONF_MINIAPP_BOT_ID,
    CONF_MINIAPP_ENABLED,
    CONF_PANEL_ENABLED,
    CONF_PANEL_GENERATION,
    CONF_MINIAPP_SURVEILLANCE_LABEL,
    DATA_MEDIA_SESSIONS,
    DATA_MEDIA_TRANSPORTS,
    DATA_ATTACHED_MEDIA_SESSIONS,
    DATA_RING_MEDIA,
    DATA_RUNTIMES,
    DOMAIN,
    DOOR_ENTRANCE,
    DOOR_GATE,
    ENTRANCE_CAMERA_UNIQUE_ID,
    LISTENER_STATUS_UNIQUE_ID,
    MAIN_ENTRANCE_UNIQUE_ID,
    MAIN_GATE_UNIQUE_ID,
)
from ..media_session import _await_shielded
from .session import (
    MiniAppMediaGrantStore,
    MiniAppSession,
    MiniAppSessionError,
    MiniAppSessionStore,
)
from .panel import PanelCredentials
from .go2rtc import MiniAppGo2RTCAdapter


INTERCOM_UNIQUE_IDS = frozenset(
    {
        "comelit_entrance_camera",
        "comelit_entrance_media_session",
        "comelit_main_entrance_open_door",
        "comelit_main_gate_open_door",
        LISTENER_STATUS_UNIQUE_ID,
        "comelit_call_state",
    }
)
WEBCODECS_INTERCOM_UNIQUE_IDS = INTERCOM_UNIQUE_IDS | {"comelit_gate_camera"}
SAFE_STATE_ATTRIBUTES = frozenset(
    {
        "friendly_name",
        "panel",
        "event_id",
        "media_attached",
        "standard_press_allowed",
        "blocked_by_media_session",
    }
)
# The card's reopen gate is fail-closed on the media manager's own release: it
# offers "open" only when the entrance camera reports media_phase == "inactive"
# together with a literal media_active == false.  These two attributes are
# therefore part of the contract for that one entity; without them every Mini
# App card path reports «Состояние канала неизвестно» and the camera cannot be
# opened at all.  Scope is the entrance camera's registry identity
# (platform == comelit AND unique_id): no other camera gains them.
ENTRANCE_MEDIA_STATE_ATTRIBUTES = frozenset({
    "media_phase", "media_active", "media_recovery_admitted", "media_preview_joinable",
})
DOOR_UNIQUE_IDS = {
    DOOR_ENTRANCE: MAIN_ENTRANCE_UNIQUE_ID,
    DOOR_GATE: MAIN_GATE_UNIQUE_ID,
}
_HLS_MASTER_PATH = re.compile(
    r"^/api/hls/[a-f0-9]+/master_playlist\.m3u8$"
)
_HLS_PROXY_TAIL = re.compile(
    r"^(?:master_playlist\.m3u8|playlist\.m3u8|init\.mp4|"
    r"segment/[0-9]+(?:\.[0-9]+)?\.m4s)$"
)
_DIRECT_SOURCE = re.compile(r"^(?:rtsp|rtsps|http|https)://[^\r\n\t ]+$")
_MAX_MSE_STREAMS = 32
_WEBCODECS_MANAGER_CLEANUP_SECONDS = 5.0
_WEBCODECS_ENTRANCE_PARK_SECONDS = 60.0
_WEBCODECS_ENTRANCE_VIEWER_REASON = "miniapp_webcodecs"
_WEBCODECS_ENTRANCE_PARK_REASON = "miniapp_webcodecs_park"
_MINIAPP_ATTACHED_VIEW_REASON = "miniapp_attached_view"

_LOGGER = logging.getLogger(__name__)


class MiniAppOperationError(HomeAssistantError):
    """A Mini App operation is rejected by the embedded safety boundary."""


@dataclass(frozen=True, slots=True)
class MiniAppSettings:
    """Current Mini App settings read from the Comelit config entry."""

    enabled: bool
    bot_id: int | None
    allowed_user_ids: frozenset[int]
    surveillance_label: str

    @property
    def configured(self) -> bool:
        return (
            self.enabled
            and self.bot_id is not None
            and self.bot_id > 0
            and bool(self.allowed_user_ids)
        )


@dataclass(slots=True)
class _MiniAppMSEStream:
    internal_name: str
    register_task: asyncio.Task[None]
    refcount: int = 0


@dataclass(frozen=True, slots=True)
class MiniAppMSEStreamLease:
    entity_id: str
    internal_name: str


@dataclass(frozen=True, slots=True)
class MiniAppWebCodecsTarget:
    entity_id: str
    kind: str
    camera: Any | None = None


async def _release_preview_lease(manager: Any, reason: str, owner: Any) -> None:
    scoped = getattr(manager, "async_release_preview_owner", None)
    if owner is not None and callable(scoped):
        await scoped(reason=reason, owner=owner)
    else:
        await manager.async_release(reason=reason)


@dataclass(slots=True)
class MiniAppWebCodecsEntranceLease:
    manager: Any
    transport: Any
    reason: str
    released: bool = False
    native_owner: Any = None

    def __post_init__(self) -> None:
        if self.native_owner is None:
            self.native_owner = getattr(self.transport, "preview_owner", None)

    @property
    def call_handoff(self) -> bool:
        if self.native_owner is not None:
            return bool(self.native_owner.call_handoff)
        return bool(getattr(self.transport, "ring_observed", False))

    @property
    def local_sdp_path(self) -> Path:
        return Path(self.transport.local_sdp_path)

    async def release(self) -> None:
        if self.released:
            return
        self.released = True
        await _release_preview_lease(self.manager, self.reason, self.native_owner)


def _parse_allowed_user_ids(value: object) -> frozenset[int]:
    if isinstance(value, (list, tuple, set, frozenset)):
        raw_items = value
    else:
        raw_items = str(value or "").split(",")

    result: set[int] = set()
    for raw in raw_items:
        item = str(raw).strip()
        if not item:
            continue
        try:
            user_id = int(item)
        except ValueError:
            continue
        if user_id > 0:
            result.add(user_id)
    return frozenset(result)


def _parse_bot_id(value: object) -> int | None:
    try:
        bot_id = int(str(value or "").strip())
    except ValueError:
        return None
    return bot_id if bot_id > 0 else None


class ComelitMiniAppController:
    """Bridge Telegram Mini App HTTP views directly to Home Assistant internals."""

    def __init__(self, hass: HomeAssistant, frontend_dir: Path) -> None:
        self.hass = hass
        self.frontend_dir = frontend_dir
        self.sessions = MiniAppSessionStore()
        self.panel = PanelCredentials()
        self._panel_store = None
        self.media_grants = MiniAppMediaGrantStore()
        self.go2rtc = MiniAppGo2RTCAdapter(hass)
        self._mse_lock = asyncio.Lock()
        self._mse_streams: dict[str, _MiniAppMSEStream] = {}
        self._entry: ConfigEntry | None = None
        self._webcodecs_entrance_lock = asyncio.Lock()
        self._webcodecs_entrance_park_task: asyncio.Task[None] | None = None
        self._webcodecs_entrance_park_manager: Any | None = None
        self._webcodecs_entrance_park_owner: Any = None
        self._webcodecs_entrance_park_held = False
        self._attached_webcodecs_lock = asyncio.Lock()

    def set_entry(self, entry: ConfigEntry) -> None:
        self._entry = entry

    def clear_entry(self, entry: ConfigEntry) -> None:
        if self._entry is entry:
            self._entry = None

    @property
    def settings(self) -> MiniAppSettings:
        options = self._entry.options if self._entry is not None else {}
        return MiniAppSettings(
            enabled=bool(options.get(CONF_MINIAPP_ENABLED, False)),
            bot_id=_parse_bot_id(options.get(CONF_MINIAPP_BOT_ID)),
            allowed_user_ids=_parse_allowed_user_ids(
                options.get(CONF_MINIAPP_ALLOWED_USER_IDS, "")
            ),
            surveillance_label=str(
                options.get(CONF_MINIAPP_SURVEILLANCE_LABEL, "") or ""
            ).strip(),
        )

    @property
    def panel_scope(self) -> str | None:
        entry = self._entry
        if entry is None or not entry.options.get(CONF_PANEL_ENABLED):
            return None
        return f"{entry.entry_id}:{entry.options.get(CONF_PANEL_GENERATION, 0)}"

    @property
    def panel_store(self):
        if self._panel_store is None:
            from homeassistant.helpers.storage import Store

            self._panel_store = Store(self.hass, 1, "comelit.panel")
        return self._panel_store

    @property
    def index_path(self) -> Path:
        return Path(__file__).resolve().parent / "index.html"

    def session_is_allowed(self, session: MiniAppSession) -> bool:
        if session.panel_verifier is not None:
            return (
                session.user_id is None and session.bot_id is None
                and self.panel_scope is not None
                and self.panel.scope == self.panel_scope
                and self.panel.verifier == session.panel_verifier
            )
        settings = self.settings
        return (
            settings.configured
            and settings.bot_id == session.bot_id
            and session.user_id in settings.allowed_user_ids
        )

    def _resolve_surveillance_label_id(self) -> str | None:
        requested = self.settings.surveillance_label
        if not requested:
            return None
        registry = lr.async_get(self.hass)
        entry = registry.async_get_label(requested)
        if entry is None:
            entry = registry.async_get_label_by_name(requested)
        return entry.label_id if entry is not None else None

    def _allowed_registry_entries(self) -> list[dict[str, Any]]:
        registry = er.async_get(self.hass)
        label_id = self._resolve_surveillance_label_id()
        result: list[dict[str, Any]] = []

        for entry in registry.entities.values():
            entity_id = entry.entity_id
            unique_id = entry.unique_id
            is_comelit = (
                entry.platform == DOMAIN and unique_id in INTERCOM_UNIQUE_IDS
            )
            is_surveillance = (
                label_id is not None
                and entity_id.startswith("camera.")
                and label_id in entry.labels
            )
            if not is_comelit and not is_surveillance:
                continue

            result.append(
                {
                    "entity_id": entity_id,
                    "platform": entry.platform,
                    "unique_id": unique_id,
                    "labels": sorted(entry.labels),
                    "name": entry.name,
                    "original_name": entry.original_name,
                }
            )

        return result

    @staticmethod
    def _safe_state(
        entity_id: str,
        state: Any,
        *,
        allowed_attributes: frozenset[str] = SAFE_STATE_ATTRIBUTES,
    ) -> dict[str, Any]:
        attributes = state.attributes if state is not None else {}
        safe_attributes = {
            key: attributes[key]
            for key in allowed_attributes
            if key in attributes
        }
        return {
            "entity_id": entity_id,
            "state": state.state if state is not None else STATE_UNAVAILABLE,
            "attributes": safe_attributes,
        }

    def _state_payload_for_entries(
        self, entries: list[dict[str, Any]]
    ) -> dict[str, dict[str, Any]]:
        payload: dict[str, dict[str, Any]] = {}
        for entry in entries:
            entity_id = str(entry["entity_id"])
            allowed = SAFE_STATE_ATTRIBUTES
            if (
                entry.get("platform") == DOMAIN
                and entry.get("unique_id") == ENTRANCE_CAMERA_UNIQUE_ID
            ):
                allowed = SAFE_STATE_ATTRIBUTES | ENTRANCE_MEDIA_STATE_ATTRIBUTES
            elif (entry.get("platform") == DOMAIN
                  and entry.get("unique_id") == LISTENER_STATUS_UNIQUE_ID):
                allowed = SAFE_STATE_ATTRIBUTES | {"preview_transport_ready"}
            elif entry.get("platform") == DOMAIN and entry.get("unique_id") == "comelit_call_state":
                allowed = SAFE_STATE_ATTRIBUTES | {"last_error"}
            payload[entity_id] = self._safe_state(
                entity_id,
                self.hass.states.get(entity_id),
                allowed_attributes=allowed,
            )
        return payload

    def bootstrap(self, session: MiniAppSession) -> dict[str, Any]:
        entries = self._allowed_registry_entries()
        surveillance_entities = [
            str(entry["entity_id"])
            for entry in entries
            if str(entry["entity_id"]).startswith("camera.")
            and not (
                entry.get("platform") == DOMAIN
                and entry.get("unique_id") == ENTRANCE_CAMERA_UNIQUE_ID
            )
        ]
        return {
            "states": self._state_payload_for_entries(entries),
            "entity_registry": entries,
            "label_registry": [],
            "surveillance_entities": surveillance_entities,
            "action_nonce": session.action_nonce,
        }

    def state_payload(self) -> dict[str, Any]:
        entries = self._allowed_registry_entries()
        return {"states": self._state_payload_for_entries(entries)}

    def _miniapp_attached_runtime(self) -> tuple[Any, Any, Any]:
        entry_id = getattr(self._entry, "entry_id", None)
        domain_data = self.hass.data.get(DOMAIN, {})
        return (
            domain_data.get(DATA_ATTACHED_MEDIA_SESSIONS, {}).get(entry_id),
            domain_data.get(DATA_RUNTIMES, {}).get(entry_id),
            domain_data.get(DATA_RING_MEDIA, {}).get(entry_id),
        )

    def get_ha_entrance_target(self, entity_id: str) -> MiniAppWebCodecsTarget:
        entry = er.async_get(self.hass).async_get(entity_id)
        if (
            self._entry is None
            or not entity_id.startswith("camera.")
            or entry is None
            or entry.platform != DOMAIN
            or entry.unique_id != ENTRANCE_CAMERA_UNIQUE_ID
            or entry.config_entry_id != self._entry.entry_id
        ):
            raise MiniAppOperationError("camera_not_allowed")
        state = self.hass.states.get(entity_id)
        if state is None or state.state == STATE_UNAVAILABLE:
            raise MiniAppOperationError("camera_unavailable")
        return MiniAppWebCodecsTarget(entity_id=entity_id, kind="entrance")

    def _resolve_door_entity_id(self, door: str) -> str:
        unique_id = DOOR_UNIQUE_IDS.get(door)
        if unique_id is None:
            raise MiniAppOperationError("unsupported Door target")

        registry = er.async_get(self.hass)
        entity_id = registry.async_get_entity_id("button", DOMAIN, unique_id)
        if entity_id is None:
            raise MiniAppOperationError("Comelit Door entity is unavailable")
        return entity_id

    async def async_press_door(self, door: str) -> None:
        """Invoke exactly one existing Comelit ButtonEntity press."""
        entity_id = self._resolve_door_entity_id(door)
        state = self.hass.states.get(entity_id)
        if (
            state is None
            or state.state == STATE_UNAVAILABLE
            or state.attributes.get("standard_press_allowed") is not True
        ):
            raise MiniAppOperationError("Comelit Door action is currently unavailable")

        # The embedded boundary intentionally converges on the already accepted
        # production ButtonEntity path. One request means one service call and
        # this method never retries.
        await self.hass.services.async_call(
            "button",
            "press",
            {"entity_id": entity_id},
            blocking=True,
        )

    def _allowed_camera_entity_ids(self) -> frozenset[str]:
        entries = self._allowed_registry_entries()
        return frozenset(
            str(entry["entity_id"])
            for entry in entries
            if str(entry["entity_id"]).startswith("camera.")
        )

    def get_webrtc_surveillance_camera(self, entity_id: str):
        """Return an allowed ordinary camera with Home Assistant WebRTC support.

        Ordinary surveillance cameras may use Home Assistant's registered WebRTC
        provider (normally the HA-managed go2rtc instance) on demand.
        """
        if entity_id not in self._allowed_camera_entity_ids():
            raise MiniAppOperationError("camera is not allowed for the Mini App")

        registry = er.async_get(self.hass)
        entry = registry.async_get(entity_id)
        if (
            entry is not None
            and entry.platform == DOMAIN
            and entry.unique_id in INTERCOM_UNIQUE_IDS
        ):
            raise MiniAppOperationError("intercom camera WebRTC is not enabled")

        state = self.hass.states.get(entity_id)
        if state is None or state.state == STATE_UNAVAILABLE:
            raise MiniAppOperationError("camera is unavailable")

        camera = get_camera_from_entity_id(self.hass, entity_id)
        if StreamType.WEB_RTC not in camera.camera_capabilities.frontend_stream_types:
            raise MiniAppOperationError("camera WebRTC is unavailable")
        return camera

    def _get_allowed_ordinary_camera(self, entity_id: str):
        if entity_id not in self._allowed_camera_entity_ids():
            raise MiniAppOperationError("camera is not allowed for the Mini App")

        registry = er.async_get(self.hass)
        entry = registry.async_get(entity_id)
        if (
            entry is not None
            and entry.platform == DOMAIN
            and entry.unique_id in INTERCOM_UNIQUE_IDS
        ):
            raise MiniAppOperationError("intercom camera direct stream is not enabled")

        state = self.hass.states.get(entity_id)
        if state is None or state.state == STATE_UNAVAILABLE:
            raise MiniAppOperationError("camera is unavailable")

        return get_camera_from_entity_id(self.hass, entity_id)

    def get_webcodecs_camera_target(self, entity_id: str) -> MiniAppWebCodecsTarget:
        if entity_id not in self._allowed_camera_entity_ids():
            raise MiniAppOperationError("camera_not_allowed")

        registry = er.async_get(self.hass)
        entry = registry.async_get(entity_id)
        state = self.hass.states.get(entity_id)
        if state is None or state.state == STATE_UNAVAILABLE:
            raise MiniAppOperationError("camera_unavailable")

        if (
            entry is not None
            and entry.platform == DOMAIN
            and entry.unique_id == ENTRANCE_CAMERA_UNIQUE_ID
        ):
            return MiniAppWebCodecsTarget(entity_id=entity_id, kind="entrance")

        if (
            entry is not None
            and entry.platform == DOMAIN
            and entry.unique_id in WEBCODECS_INTERCOM_UNIQUE_IDS
        ):
            raise MiniAppOperationError("intercom_camera_not_allowed")

        return MiniAppWebCodecsTarget(
            entity_id=entity_id,
            kind="ordinary",
            camera=get_camera_from_entity_id(self.hass, entity_id),
        )

    def entrance_ring_handoff_for_current_session(self) -> bool:
        """Whether the entrance media session currently held saw a Ring.

        Used only to explain the end of that session; it never starts a media
        session, never changes source selection and never classifies a later
        open attempt.
        """
        try:
            _manager, transport = self._webcodecs_entrance_runtime()
        except MiniAppOperationError:
            return False
        return bool(getattr(transport, "ring_observed", False))

    def _webcodecs_entrance_runtime(self) -> tuple[Any, Any]:
        entry = self._entry
        entry_id = getattr(entry, "entry_id", None) if entry is not None else None
        if not isinstance(entry_id, str) or not entry_id:
            raise MiniAppOperationError("intercom_media_unavailable")

        domain_data = self.hass.data.get(DOMAIN, {})
        manager = domain_data.get(DATA_MEDIA_SESSIONS, {}).get(entry_id)
        transport = domain_data.get(DATA_MEDIA_TRANSPORTS, {}).get(entry_id)
        if manager is None or transport is None:
            raise MiniAppOperationError("intercom_media_unavailable")
        return manager, transport

    async def _cancel_webcodecs_entrance_park_timer_locked(self) -> None:
        task = self._webcodecs_entrance_park_task
        self._webcodecs_entrance_park_task = None
        if task is None or task is asyncio.current_task():
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    @staticmethod
    async def _release_entrance_park(manager: Any, owner: Any) -> None:
        if isinstance(manager, ComelitAttachedRingMediaSession):
            await manager.async_release(reason=_WEBCODECS_ENTRANCE_PARK_REASON, owner=owner)
        else:
            await _release_preview_lease(manager, _WEBCODECS_ENTRANCE_PARK_REASON, owner)

    async def _expire_webcodecs_entrance_park(
        self, manager: Any, owner: Any, *, warm_until: float | None = None,
    ) -> None:
        seconds = _WEBCODECS_ENTRANCE_PARK_SECONDS
        if warm_until is not None:
            seconds = max(0.0, warm_until - asyncio.get_running_loop().time())
        await asyncio.sleep(seconds)
        if warm_until is not None:
            manager.reconsider_call_auto_completion()

        async with self._webcodecs_entrance_lock:
            if (
                not self._webcodecs_entrance_park_held
                or self._webcodecs_entrance_park_manager is not manager
                or self._webcodecs_entrance_park_owner is not owner
            ):
                return
            self._webcodecs_entrance_park_task = None
            self._webcodecs_entrance_park_manager = None
            self._webcodecs_entrance_park_owner = None
            self._webcodecs_entrance_park_held = False
            try:
                await self._release_entrance_park(manager, owner)
            except Exception:
                _LOGGER.exception(
                    "Comelit Mini App Entrance warm park release failed"
                )

    async def async_park_webcodecs_entrance(
        self, *, event_id: str | None = None,
        authorize: Callable[[], None] | None = None,
    ) -> dict[str, object]:
        """Keep the active Entrance media session warm for a bounded tab switch.

        The browser WSS/PyAV/VideoDecoder consumer is still disconnected.  Only
        an additional manager lease is retained for 60 seconds so a return to
        the Entrance tab can reuse the already-established Comelit media
        transport without another cold P2P/CTPP bootstrap.
        """
        async with self._webcodecs_entrance_lock:
            if authorize is not None:
                authorize()
            warm_until = None
            if event_id is not None:
                manager, _, _ = self._miniapp_attached_runtime()
                owner = self.attached_webcodecs_owner(event_id, check_sdp=False)

                def still_current() -> bool:
                    if authorize is not None:
                        # Revalidate the exact requesting viewer at the native
                        # session admission point, not just before awaiting it.
                        try:
                            authorize()
                        except Exception:
                            return False
                    return (
                        self.attached_webcodecs_owner(event_id, check_sdp=False) is owner
                        and bool(manager.status()["miniapp_attached_viewers"])
                    )

                if owner is None or manager is None or not still_current():
                    raise MiniAppOperationError("intercom_media_unavailable")
                admission = {
                    "owner": owner, "require_active": True, "still_current": still_current,
                }
            else:
                manager, transport = self._webcodecs_entrance_runtime()
                if (
                    not manager.status().get("leases", {}).get(_WEBCODECS_ENTRANCE_VIEWER_REASON)
                    or getattr(manager, "phase", None) != "active"
                    or not getattr(manager, "active", False)
                    or not getattr(transport, "active", False)
                    or not getattr(transport, "preview_joinable", False)
                ):
                    raise MiniAppOperationError("intercom_media_unavailable")
                owner = getattr(transport, "preview_owner", None)
                admission = {"expected_owner": owner} if owner is not None else {}

            if (
                self._webcodecs_entrance_park_held
                and self._webcodecs_entrance_park_manager is manager
                and self._webcodecs_entrance_park_owner is owner
            ):
                # A second observer cannot extend a shared upstream's park.
                return {"parked": True, "timeout_seconds": int(_WEBCODECS_ENTRANCE_PARK_SECONDS)}
            else:
                if self._webcodecs_entrance_park_held:
                    stale_manager = self._webcodecs_entrance_park_manager
                    stale_owner = self._webcodecs_entrance_park_owner
                    await self._cancel_webcodecs_entrance_park_timer_locked()
                    self._webcodecs_entrance_park_manager = None
                    self._webcodecs_entrance_park_owner = None
                    self._webcodecs_entrance_park_held = False
                    if stale_manager is not None:
                        try:
                            await self._release_entrance_park(stale_manager, stale_owner)
                        except Exception:
                            _LOGGER.exception(
                                "Comelit Mini App stale Entrance park release failed"
                            )
                if event_id is not None:
                    warm_until = asyncio.get_running_loop().time() + _WEBCODECS_ENTRANCE_PARK_SECONDS
                    admission["warm_until"] = warm_until
                try:
                    await manager.async_acquire(
                        panel="entrance",
                        reason=_WEBCODECS_ENTRANCE_PARK_REASON,
                        **admission,
                    )
                except Exception as exc:
                    raise MiniAppOperationError("intercom_media_busy") from exc
                self._webcodecs_entrance_park_manager = manager
                self._webcodecs_entrance_park_owner = owner
                self._webcodecs_entrance_park_held = True

            self._webcodecs_entrance_park_task = self.hass.async_create_task(
                self._expire_webcodecs_entrance_park(manager, owner, warm_until=warm_until)
            )
            return {
                "parked": True,
                "timeout_seconds": int(_WEBCODECS_ENTRANCE_PARK_SECONDS),
            }

    async def acquire_webcodecs_entrance(
        self,
        target: MiniAppWebCodecsTarget,
        *, client_current: Callable[[], bool] = lambda: True,
    ) -> MiniAppWebCodecsEntranceLease:
        if target.kind != "entrance":
            raise MiniAppOperationError("invalid_webcodecs_target")

        async with self._webcodecs_entrance_lock:
            if not client_current():
                raise MiniAppOperationError("intercom_media_unavailable")
            manager, transport = self._webcodecs_entrance_runtime()
            owner = getattr(transport, "preview_owner", None)

            # Fast return from Surveillance: acquire the new viewer lease before
            # dropping the warm park lease, so the manager never reaches zero
            # leases and therefore never tears down the established transport.
            if (
                self._webcodecs_entrance_park_held
                and self._webcodecs_entrance_park_manager is manager
                and self._webcodecs_entrance_park_owner is owner
                and getattr(manager, "phase", None) == "active"
                and getattr(manager, "active", False)
                and getattr(transport, "active", False)
                and getattr(transport, "preview_joinable", False)
            ):
                try:
                    await manager.async_acquire(
                        panel="entrance",
                        reason=_WEBCODECS_ENTRANCE_VIEWER_REASON,
                        **({"expected_owner": owner} if owner is not None else {}),
                    )
                except Exception as exc:
                    raise MiniAppOperationError("intercom_media_busy") from exc

                viewer_owner = owner

                async def hand_back_park() -> None:
                    await self._cancel_webcodecs_entrance_park_timer_locked()
                    self._webcodecs_entrance_park_manager = None
                    self._webcodecs_entrance_park_owner = None
                    self._webcodecs_entrance_park_held = False
                    await _release_preview_lease(manager, _WEBCODECS_ENTRANCE_PARK_REASON, owner)

                try:
                    cancelled = await _await_shielded(asyncio.create_task(hand_back_park()))
                    if cancelled is not None:
                        raise cancelled
                except (Exception, asyncio.CancelledError) as exc:
                    # No lease has been returned to the handler yet. Finish
                    # the scoped hand-back before its registry can retire.
                    cancelled = await _await_shielded(asyncio.create_task(
                        _release_preview_lease(manager, _WEBCODECS_ENTRANCE_VIEWER_REASON, viewer_owner)
                    ))
                    if cancelled is not None:
                        raise cancelled
                    if isinstance(exc, asyncio.CancelledError):
                        raise
                    raise MiniAppOperationError("intercom_media_busy") from exc

                if not client_current() or not getattr(transport, "preview_joinable", False) or (
                    viewer_owner is not None and getattr(transport, "preview_owner", None) is not viewer_owner
                ):
                    await _release_preview_lease(manager, _WEBCODECS_ENTRANCE_VIEWER_REASON, viewer_owner)
                    raise MiniAppOperationError("intercom_media_busy")
                return MiniAppWebCodecsEntranceLease(
                    manager=manager,
                    transport=transport,
                    reason=_WEBCODECS_ENTRANCE_VIEWER_REASON,
                    native_owner=viewer_owner,
                )

            if (
                self._webcodecs_entrance_park_held
                and self._webcodecs_entrance_park_manager is manager
            ):
                # The manager watchdog/hard timeout may have invalidated a warm
                # lease while the browser was away. Clear only local park state;
                # the manager is the source of truth for its own lease table.
                await self._cancel_webcodecs_entrance_park_timer_locked()
                self._webcodecs_entrance_park_manager = None
                self._webcodecs_entrance_park_owner = None
                self._webcodecs_entrance_park_held = False

            try:
                if getattr(manager, "phase", None) == "active":
                    # The manager ref-counts the exact active preview. Never start
                    # a second native OPEN or join an uncertain release.
                    if not getattr(transport, "preview_joinable", False):
                        raise MiniAppOperationError("intercom_media_busy")
                    await manager.async_acquire(
                        panel="entrance", reason=_WEBCODECS_ENTRANCE_VIEWER_REASON,
                        **({"expected_owner": owner} if owner is not None else {}),
                    )
                else:
                    await self._await_webcodecs_manager_cleanup(manager)
                    if getattr(manager, "phase", None) != "inactive" or not client_current():
                        raise MiniAppOperationError("intercom_media_busy")
                    await manager.async_acquire(
                        panel="entrance", reason=_WEBCODECS_ENTRANCE_VIEWER_REASON,
                    )
            except Exception as exc:
                code = {
                    "listener_preview_not_ready": "intercom_transport_not_ready",
                    "call_preview_admission_blocked": "intercom_media_uncertain",
                    "media_teardown_not_confirmed": "intercom_media_uncertain",
                    "media_teardown_unconfirmed": "intercom_media_uncertain",
                    "webcodecs_cleanup_failed": "intercom_media_uncertain",
                    "webcodecs_cleanup_conflict": "intercom_media_busy",
                    "webcodecs_cleanup_timeout": "intercom_media_busy",
                    "intercom_media_busy": "intercom_media_busy",
                    "attached_inbound_media_busy": "intercom_media_busy",
                    "media_preview_owner_busy": "intercom_media_busy",
                    "media_preview_ended": "intercom_media_ended",
                    "media_session_transition_busy": "intercom_media_busy",
                }.get(str(exc), "intercom_media_start_failed")
                raise MiniAppOperationError(code) from exc

            lease = MiniAppWebCodecsEntranceLease(
                manager=manager,
                transport=transport,
                reason=_WEBCODECS_ENTRANCE_VIEWER_REASON,
            )
            if not getattr(manager, "active", False):
                await lease.release()
                raise MiniAppOperationError("intercom_media_start_failed")
            if not client_current() or not getattr(transport, "preview_joinable", False):
                await lease.release()
                raise MiniAppOperationError("intercom_media_unavailable")
            return lease

    @staticmethod
    def mse_internal_stream_name(entity_id: str) -> str:
        digest = hashlib.sha256(entity_id.encode("utf-8")).hexdigest()[:16]
        return f"comelit_miniapp_{digest}"

    async def acquire_mse_stream(
        self,
        entity_id: str,
        *,
        progress: Callable[[str], None] | None = None,
    ) -> MiniAppMSEStreamLease:
        camera = self._get_allowed_ordinary_camera(entity_id)
        stream_source = await camera.stream_source()
        if not isinstance(stream_source, str) or not _DIRECT_SOURCE.fullmatch(stream_source):
            raise MiniAppOperationError("stream_source_unavailable")

        internal_name = self.mse_internal_stream_name(entity_id)

        # Mini App MSE uses the resolved camera source directly inside the
        # HA-managed go2rtc instance. For Generic Camera RTSP sources, explicitly
        # disable go2rtc's ONVIF backchannel probe: the default probe sends an
        # ONVIF-backchannel DESCRIBE first and may consume a full RTSP response
        # timeout before reconnecting without backchannel. Ordinary surveillance
        # viewing does not need a camera backchannel.
        registry = er.async_get(self.hass)
        entry = registry.async_get(entity_id)
        if (
            entry is not None
            and entry.platform == "generic"
            and stream_source.startswith(("rtsp://", "rtsps://"))
        ):
            separator = "&" if "#" in stream_source else "#"
            stream_source = f"{stream_source}{separator}backchannel=0"

        # The source remains server-side and is never serialized to the browser.
        stream_sources = [stream_source]
        if progress is not None:
            progress("mse_source_resolved")

        async with self._mse_lock:
            stream = self._mse_streams.get(entity_id)
            if stream is None:
                if len(self._mse_streams) >= _MAX_MSE_STREAMS:
                    raise MiniAppOperationError("mse_registry_full")
                stream = _MiniAppMSEStream(
                    internal_name=internal_name,
                    register_task=self.hass.async_create_task(
                        self.go2rtc.register_stream(internal_name, stream_sources)
                    ),
                    refcount=0,
                )
                self._mse_streams[entity_id] = stream
            stream.refcount += 1

        try:
            await asyncio.shield(stream.register_task)
        except asyncio.CancelledError:
            try:
                await stream.register_task
            finally:
                await self.release_mse_stream(entity_id)
            raise
        except Exception:
            await self.release_mse_stream(entity_id)
            raise
        if progress is not None:
            progress("mse_stream_registered")
        return MiniAppMSEStreamLease(entity_id=entity_id, internal_name=internal_name)

    async def release_mse_stream(self, entity_id: str) -> None:
        unregister_name: str | None = None
        async with self._mse_lock:
            stream = self._mse_streams.get(entity_id)
            if stream is None:
                return
            stream.refcount = max(0, stream.refcount - 1)
            if stream.refcount == 0:
                self._mse_streams.pop(entity_id, None)
                unregister_name = stream.internal_name

        if unregister_name is not None:
            await self.go2rtc.unregister_stream(unregister_name)

    async def _await_webcodecs_manager_cleanup(self, manager: Any) -> None:
        """Synchronize with one in-flight miniapp_webcodecs teardown.

        Waiting is a local ownership barrier only. It never re-sends or retries
        a Comelit operation.
        """
        status_getter = getattr(manager, "status", None)
        if manager is None or not callable(status_getter):
            return

        def snapshot() -> tuple[str, bool]:
            status = status_getter()
            if not isinstance(status, dict):
                return str(getattr(manager, "phase", "unknown")), False
            phase = str(status.get("phase") or getattr(manager, "phase", "unknown"))
            leases = status.get("leases")
            webcodecs_owned = (
                isinstance(leases, dict)
                and bool(leases.get("miniapp_webcodecs"))
            )
            return phase, webcodecs_owned

        phase, webcodecs_owned = snapshot()
        if phase == "error":
            raise MiniAppOperationError("webcodecs_cleanup_failed")
        if phase == "inactive":
            return
        if not webcodecs_owned and phase != "stopping":
            return

        loop = asyncio.get_running_loop()
        deadline = loop.time() + _WEBCODECS_MANAGER_CLEANUP_SECONDS
        while True:
            phase, webcodecs_owned = snapshot()
            if phase == "inactive":
                return
            if phase == "error":
                raise MiniAppOperationError("webcodecs_cleanup_failed")
            if phase == "active" and not webcodecs_owned:
                raise MiniAppOperationError("webcodecs_cleanup_conflict")

            remaining = deadline - loop.time()
            if remaining <= 0:
                raise MiniAppOperationError("webcodecs_cleanup_timeout")
            await asyncio.sleep(min(0.05, remaining))

    def _is_entrance_camera_entity(self, entity_id: str) -> bool:
        registry = er.async_get(self.hass)
        registry_entry = registry.async_get(entity_id)
        return (
            registry_entry is not None
            and registry_entry.platform == DOMAIN
            and registry_entry.unique_id == ENTRANCE_CAMERA_UNIQUE_ID
        )

    async def async_create_camera_media(
        self,
        session_token: str,
        session: MiniAppSession,
        entity_id: str,
    ) -> str:
        if entity_id not in self._allowed_camera_entity_ids():
            raise MiniAppOperationError("camera is not allowed for the Mini App")

        state = self.hass.states.get(entity_id)
        if state is None or state.state == STATE_UNAVAILABLE:
            raise MiniAppOperationError("camera is unavailable")

        if self._is_entrance_camera_entity(entity_id):
            raise MiniAppOperationError("intercom_camera_not_allowed")

        upstream_master = await async_request_stream(self.hass, entity_id, HLS_PROVIDER)
        if _HLS_MASTER_PATH.fullmatch(upstream_master) is None:
            raise MiniAppOperationError("unexpected Home Assistant HLS path")

        upstream_base = upstream_master.rsplit("/", 1)[0] + "/"
        media_id = self.media_grants.create(
            session_token,
            upstream_base,
            session.expires_at,
            entity_id=entity_id if session.panel_verifier is not None else None,
        )
        return (
            f"/api/comelit/miniapp/media/{media_id}/master_playlist.m3u8"
        )

    def resolve_media_upstream_path(
        self,
        media_id: str,
        session_token: str,
        tail: str,
    ) -> str:
        if _HLS_PROXY_TAIL.fullmatch(tail) is None:
            raise MiniAppOperationError("unsupported HLS resource")
        try:
            grant = self.media_grants.get(media_id, session_token)
        except MiniAppSessionError as exc:
            raise MiniAppOperationError("Mini App media grant is unavailable") from exc
        if grant.entity_id is not None and grant.entity_id not in self._allowed_camera_entity_ids():
            raise MiniAppOperationError("camera is not allowed for the Mini App")
        return grant.upstream_base_path + tail
