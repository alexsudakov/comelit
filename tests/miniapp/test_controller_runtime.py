from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import json
import logging
from pathlib import Path
import struct
import sys
import time
import types

import pytest


ROOT = Path(__file__).resolve().parents[2]
PKG_ROOT = ROOT / "custom_components" / "comelit"
MINIAPP_ROOT = PKG_ROOT / "miniapp"


def _install_module(name: str, **attrs):
    module = types.ModuleType(name)
    for key, value in attrs.items():
        setattr(module, key, value)
    sys.modules[name] = module
    return module


class _HomeAssistantError(Exception):
    pass


class _ConfigEntry:
    def __init__(self, options=None, entry_id="entry-1"):
        self.options = options or {}
        self.entry_id = entry_id


class _HomeAssistant:
    pass


_stream_requests: list[tuple[object, str, str]] = []


async def _async_request_stream(hass, entity_id, fmt):
    _stream_requests.append((hass, entity_id, fmt))
    return "/api/hls/deadbeef/master_playlist.m3u8"


_install_module("homeassistant").__path__ = []
_install_module("homeassistant.components").__path__ = []


class _HTTPException(Exception):
    status = 500


class _HTTPForbidden(_HTTPException):
    status = 403


class _HTTPNotFound(_HTTPException):
    status = 404


class _HTTPBadRequest(_HTTPException):
    status = 400


class _HTTPConflict(_HTTPException):
    status = 409

    def __init__(self, text: str = ""):
        super().__init__(text)
        self.text = text


class _HTTPServiceUnavailable(_HTTPException):
    status = 503


class _HTTPGatewayTimeout(_HTTPException):
    status = 504


class _HTTPBadGateway(_HTTPException):
    status = 502


class _HTTPRequestEntityTooLarge(_HTTPException):
    status = 413

    def __init__(self, *, max_size: int, actual_size: int):
        super().__init__(max_size, actual_size)


class _FakeResponse:
    def __init__(self, data=None, *, status=200, text=""):
        self.data = data
        self.status = status
        self.text = text or (json.dumps(data) if data is not None else "")
        self.headers = {}

    def set_cookie(self, *args, **kwargs):
        pass

    def del_cookie(self, *args, **kwargs):
        pass


class _FakeWebSocketResponse:
    closed = True

    def __init__(self, *args, **kwargs):
        pass


_aiohttp_web = types.SimpleNamespace(
    StreamResponse=_FakeResponse,
    Response=_FakeResponse,
    FileResponse=lambda *args, **kwargs: _FakeResponse(),
    WebSocketResponse=_FakeWebSocketResponse,
    json_response=lambda data, status=200: _FakeResponse(data, status=status),
    HTTPForbidden=_HTTPForbidden,
    HTTPNotFound=_HTTPNotFound,
    HTTPBadRequest=_HTTPBadRequest,
    HTTPConflict=_HTTPConflict,
    HTTPServiceUnavailable=_HTTPServiceUnavailable,
    HTTPGatewayTimeout=_HTTPGatewayTimeout,
    HTTPBadGateway=_HTTPBadGateway,
    HTTPRequestEntityTooLarge=_HTTPRequestEntityTooLarge,
)
_install_module(
    "aiohttp",
    ClientError=Exception,
    ClientSession=object,
    ClientTimeout=lambda **kwargs: kwargs,
    WSMsgType=types.SimpleNamespace(
        ERROR="error",
        TEXT="text",
        BINARY="binary",
        CLOSE="close",
        CLOSED="closed",
    ),
    web=_aiohttp_web,
)
_install_module("mashumaro", MissingField=ValueError)


def _get_camera_from_entity_id(hass, entity_id):
    return hass.cameras[entity_id]


_camera_module = _install_module(
    "homeassistant.components.camera",
    async_request_stream=_async_request_stream,
    Camera=object,
    CameraEntityFeature=types.SimpleNamespace(STREAM=1),
    get_camera_from_entity_id=_get_camera_from_entity_id,
    get_dynamic_camera_stream_settings=lambda *args, **kwargs: None,
)
_camera_module.__path__ = []


class _StreamType:
    WEB_RTC = "web_rtc"


_install_module(
    "homeassistant.components.camera.const",
    DATA_CAMERA_PREFS="camera_prefs",
    StreamType=_StreamType,
)
_install_module(
    "homeassistant.components.http",
    HomeAssistantView=object,
    StaticPathConfig=lambda *args, **kwargs: (args, kwargs),
)
_install_module(
    "homeassistant.components.stream",
    HLS_PROVIDER="hls",
    Stream=object,
)
_install_module(
    "homeassistant.config_entries",
    ConfigEntry=_ConfigEntry,
)
_install_module(
    "homeassistant.const",
    STATE_UNAVAILABLE="unavailable",
)
_install_module(
    "homeassistant.core",
    HomeAssistant=_HomeAssistant,
    ServiceCall=object,
    SupportsResponse=types.SimpleNamespace(OPTIONAL="optional"),
)
_install_module(
    "homeassistant.exceptions",
    HomeAssistantError=_HomeAssistantError,
)
_helpers = _install_module("homeassistant.helpers")
_helpers.__path__ = []
_install_module(
    "homeassistant.helpers.aiohttp_client",
    async_get_clientsession=lambda hass: None,
)
_install_module(
    "homeassistant.helpers.entity_platform",
    AddEntitiesCallback=object,
)
_entity_registry_module = _install_module("homeassistant.helpers.entity_registry")
_label_registry_module = _install_module("homeassistant.helpers.label_registry")
_install_module(
    "homeassistant.helpers.network",
    NoURLAvailableError=ValueError,
    get_url=lambda *args, **kwargs: "http://127.0.0.1:8123",
)
_install_module("homeassistant.helpers.typing", ConfigType=dict)
_install_module(
    "webrtc_models",
    RTCIceCandidateInit=types.SimpleNamespace(
        from_dict=lambda value: value,
    ),
)
_install_module(
    "voluptuous",
    In=lambda value: value,
    Optional=lambda value: value,
    Required=lambda value: value,
    Schema=lambda value: value,
)

_custom_components = _install_module("custom_components")
_custom_components.__path__ = [str(ROOT / "custom_components")]
_comelit = _install_module("custom_components.comelit")
_comelit.__path__ = [str(PKG_ROOT)]
_miniapp = _install_module("custom_components.comelit.miniapp")
_miniapp.__path__ = [str(MINIAPP_ROOT)]
_miniapp.ComelitMiniAppController = object
_miniapp.async_register_miniapp_views = lambda *args, **kwargs: None
_install_module("custom_components.comelit.client", ComelitBridgeClient=object)
_install_module("custom_components.comelit.oauth", ComelitOAuthManager=object)
_install_module(
    "custom_components.comelit.runtime",
    ComelitRingRuntime=type(
        "_ComelitRingRuntime",
        (),
        {
            "__init__": lambda self, *args, **kwargs: None,
            "set_ring_media_coordinator": lambda self, coordinator: None,
            "set_synthetic_ring_media_coordinator": lambda self, coordinator: None,
        },
    ),
)
_install_module(
    "custom_components.comelit.supervisor",
    ComelitRuntimeSupervisor=type(
        "_ComelitRuntimeSupervisor",
        (),
        {
            "__init__": lambda self, *args, **kwargs: None,
            "async_start": lambda self: None,
        },
    ),
)
_install_module(
    "custom_components.comelit.test_control",
    async_register_test_control=lambda *args, **kwargs: None,
    async_unregister_test_control=lambda *args, **kwargs: None,
)
_install_module(
    "custom_components.comelit.media_transport",
    ComelitEntranceMediaTransport=object,
    H264RecoveryRtpShim=object,
    MEDIA_VIDEO_RTP_PORT=17899,
    MEDIA_VIDEO_HA_RTP_PORT=17999,
    MEDIA_VIDEO_MINIAPP_RTP_PORT=18099,
    MEDIA_AUDIO_RTP_PORT=17808,
)


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _read_file(relative: str) -> str:
    return (ROOT / relative).read_text(encoding="utf-8")


_load(PKG_ROOT / "const.py", "custom_components.comelit.const")
session_mod = _load(
    MINIAPP_ROOT / "session.py",
    "custom_components.comelit.miniapp.session",
)
controller_mod = _load(
    MINIAPP_ROOT / "controller.py",
    "custom_components.comelit.miniapp.controller",
)
diagnostics_mod = _load(
    MINIAPP_ROOT / "diagnostics.py",
    "custom_components.comelit.miniapp.diagnostics",
)
webcodecs_mod = _load(
    MINIAPP_ROOT / "webcodecs.py",
    "custom_components.comelit.miniapp.webcodecs",
)
views_mod = _load(
    MINIAPP_ROOT / "views.py",
    "custom_components.comelit.miniapp.views",
)
go2rtc_mod = sys.modules["custom_components.comelit.miniapp.go2rtc"]


def _ring_media_mod():
    module = sys.modules.get("custom_components.comelit.ring_media")
    if module is not None:
        return module
    return _load(
        PKG_ROOT / "ring_media.py",
        "custom_components.comelit.ring_media",
    )


def _attached_media_mod():
    module = sys.modules.get("custom_components.comelit.attached_media")
    if module is not None:
        return module
    return _load(
        PKG_ROOT / "attached_media.py",
        "custom_components.comelit.attached_media",
    )


def _h264_recovery_mod():
    module = sys.modules.get("custom_components.comelit.h264_recovery")
    if module is not None:
        return module
    return _load(
        PKG_ROOT / "h264_recovery.py",
        "custom_components.comelit.h264_recovery",
    )


def _camera_mod():
    module = sys.modules.get("custom_components.comelit.camera")
    if module is not None:
        return module
    _ring_media_mod()
    _attached_media_mod()
    return _load(
        PKG_ROOT / "camera.py",
        "custom_components.comelit.camera",
    )


def _integration_mod():
    module = sys.modules.get("custom_components.comelit")
    if module is not None and hasattr(module, "_register_attached_media_providers"):
        return module
    return _load(
        PKG_ROOT / "__init__.py",
        "custom_components.comelit",
    )


class FakeState:
    def __init__(self, state: str, attributes: dict | None = None):
        self.state = state
        self.attributes = attributes or {}


class FakeStates:
    def __init__(self, values: dict[str, FakeState]):
        self._values = values

    def get(self, entity_id: str):
        return self._values.get(entity_id)


class FakeRegistryEntry:
    def __init__(
        self,
        entity_id: str,
        platform: str,
        unique_id: str,
        *,
        labels: set[str] | None = None,
        name: str | None = None,
        original_name: str | None = None,
    ):
        self.entity_id = entity_id
        self.platform = platform
        self.unique_id = unique_id
        self.labels = labels or set()
        self.name = name
        self.original_name = original_name


class FakeEntityRegistry:
    def __init__(self, entries: list[FakeRegistryEntry]):
        self.entities = {entry.entity_id: entry for entry in entries}

    def async_get(self, entity_id: str):
        return self.entities.get(entity_id)

    def async_get_entity_id(self, domain: str, platform: str, unique_id: str):
        prefix = domain + "."
        for entry in self.entities.values():
            if (
                entry.entity_id.startswith(prefix)
                and entry.platform == platform
                and entry.unique_id == unique_id
            ):
                return entry.entity_id
        return None


class FakeLabel:
    def __init__(self, label_id: str, name: str):
        self.label_id = label_id
        self.name = name


class FakeLabelRegistry:
    def __init__(self, labels: list[FakeLabel] | None = None):
        self._labels = labels or []

    def async_get_label(self, value: str):
        return next((label for label in self._labels if label.label_id == value), None)

    def async_get_label_by_name(self, value: str):
        return next((label for label in self._labels if label.name == value), None)




class FakeCameraCapabilities:
    def __init__(self, frontend_stream_types):
        self.frontend_stream_types = set(frontend_stream_types)


class FakeCamera:
    def __init__(self, frontend_stream_types, stream_source: str | None = None):
        self.camera_capabilities = FakeCameraCapabilities(frontend_stream_types)
        self.stream_source_value = stream_source
        self.stream_source_calls = 0

    async def stream_source(self):
        self.stream_source_calls += 1
        return self.stream_source_value


class FakeServices:
    def __init__(self):
        self.calls: list[tuple[str, str, dict, bool]] = []

    async def async_call(self, domain: str, service: str, data: dict, *, blocking: bool):
        self.calls.append((domain, service, data, blocking))


class FakeHass:
    def __init__(
        self,
        *,
        states: dict[str, FakeState],
        entries: list[FakeRegistryEntry],
        labels: list[FakeLabel] | None = None,
    ):
        self.states = FakeStates(states)
        self.entity_registry = FakeEntityRegistry(entries)
        self.label_registry = FakeLabelRegistry(labels)
        self.services = FakeServices()
        self.cameras = {}
        self.data = {}
        self.bus = types.SimpleNamespace(async_fire=lambda *args, **kwargs: None)

    def async_create_task(self, coro):
        return asyncio.create_task(coro)

    async def async_add_executor_job(self, func, /, *args, **kwargs):
        return func(*args, **kwargs)


_entity_registry_module.async_get = lambda hass: hass.entity_registry
_label_registry_module.async_get = lambda hass: hass.label_registry


def _controller(*, surveillance_label: str = ""):
    entries = [
        FakeRegistryEntry(
            "camera.comelit_entrance",
            "comelit",
            "comelit_entrance_camera",
            original_name="Entrance camera",
        ),
        FakeRegistryEntry(
            "button.comelit_main_entrance_open_door",
            "comelit",
            "comelit_main_entrance_open_door",
            original_name="Open entrance",
        ),
        FakeRegistryEntry(
            "button.comelit_main_gate_open_door",
            "comelit",
            "comelit_main_gate_open_door",
            original_name="Open gate",
        ),
        FakeRegistryEntry(
            "sensor.comelit_call_state",
            "comelit",
            "comelit_call_state",
            original_name="Call state",
        ),
        FakeRegistryEntry(
            "camera.driveway",
            "generic",
            "driveway",
            labels={"outside"},
            original_name="Driveway",
        ),
        FakeRegistryEntry(
            "person.private",
            "person",
            "private",
            labels={"outside"},
            original_name="Private person",
        ),
    ]
    states = {
        "camera.comelit_entrance": FakeState(
            "idle",
            {
                "friendly_name": "Entrance",
                "secret_transport_detail": "must-not-leak",
            },
        ),
        "button.comelit_main_entrance_open_door": FakeState(
            "unknown",
            {
                "friendly_name": "Entrance",
                "standard_press_allowed": True,
                "blocked_by_media_session": False,
                "physical_door_state": "UNKNOWN",
            },
        ),
        "button.comelit_main_gate_open_door": FakeState(
            "unknown",
            {
                "friendly_name": "Gate",
                "standard_press_allowed": True,
                "blocked_by_media_session": False,
            },
        ),
        "sensor.comelit_call_state": FakeState(
            "ringing",
            {
                "panel": "entrance",
                "event_id": "evt-1",
                "media_attached": True,
                "private_runtime_field": "must-not-leak",
            },
        ),
        "camera.driveway": FakeState(
            "idle",
            {"friendly_name": "Driveway", "entity_picture": "/secret/path"},
        ),
        "person.private": FakeState("home", {"friendly_name": "Private"}),
    }
    labels = [FakeLabel("outside", "Outside")]
    hass = FakeHass(states=states, entries=entries, labels=labels)
    controller = controller_mod.ComelitMiniAppController(hass, PKG_ROOT / "frontend")
    controller.set_entry(
        _ConfigEntry(
            {
                "miniapp_enabled": True,
                "miniapp_bot_id": "12345678",
                "miniapp_allowed_user_ids": "424242",
                "miniapp_surveillance_label": surveillance_label,
            }
        )
    )
    return controller, hass


def test_bootstrap_filters_registry_and_state_attributes():
    controller, _hass = _controller(surveillance_label="Outside")
    token, session = controller.sessions.create(424242, 12345678, now=1_800_000_000)

    payload = controller.bootstrap(session)

    assert token
    assert set(payload["states"]) == {
        "camera.comelit_entrance",
        "button.comelit_main_entrance_open_door",
        "button.comelit_main_gate_open_door",
        "sensor.comelit_call_state",
        "camera.driveway",
    }
    assert payload["surveillance_entities"] == ["camera.driveway"]
    assert payload["states"]["sensor.comelit_call_state"]["attributes"] == {
        "panel": "entrance",
        "event_id": "evt-1",
        "media_attached": True,
    }
    assert payload["states"]["button.comelit_main_entrance_open_door"]["attributes"] == {
        "friendly_name": "Entrance",
        "standard_press_allowed": True,
        "blocked_by_media_session": False,
    }
    serialized = repr(payload)
    assert "person.private" not in serialized
    assert "must-not-leak" not in serialized
    assert "/secret/path" not in serialized


@pytest.mark.parametrize(
    ("door", "entity_id"),
    [
        ("entrance", "button.comelit_main_entrance_open_door"),
        ("gate", "button.comelit_main_gate_open_door"),
    ],
)
def test_door_press_maps_semantic_target_to_exactly_one_service_call(door, entity_id):
    controller, hass = _controller()

    asyncio.run(controller.async_press_door(door))

    assert hass.services.calls == [
        (
            "button",
            "press",
            {"entity_id": entity_id},
            True,
        )
    ]


def test_door_press_fails_closed_before_service_call_when_unavailable():
    controller, hass = _controller()
    hass.states._values["button.comelit_main_gate_open_door"] = FakeState(
        "unavailable",
        {"standard_press_allowed": True},
    )

    with pytest.raises(controller_mod.MiniAppOperationError, match="unavailable"):
        asyncio.run(controller.async_press_door("gate"))

    assert hass.services.calls == []


def test_door_press_rejects_unknown_semantic_target_without_service_call():
    controller, hass = _controller()

    with pytest.raises(controller_mod.MiniAppOperationError, match="unsupported"):
        asyncio.run(controller.async_press_door("garage"))

    assert hass.services.calls == []


def test_entrance_camera_uses_miniapp_attached_stream_and_returns_only_proxy_capability():
    controller, hass = _controller()
    coordinator = _install_attached_ring_coordinator(hass, inbound_call=True)
    _stream_requests.clear()
    token, session = controller.sessions.create(424242, 12345678)

    async def run():
        await controller.async_attached_viewer_event(
            token,
            session,
            action="open",
            viewer_id="viewer_hls1",
        )
        return await controller.async_create_camera_media(
            token,
            session,
            "camera.comelit_entrance",
        )

    proxy_url = asyncio.run(run())

    assert _stream_requests == []
    assert proxy_url.startswith("/api/comelit/miniapp/media/")
    assert proxy_url.endswith("/master_playlist.m3u8")
    assert "/api/hls/" not in proxy_url
    assert coordinator.attached_session.status()["leases"] == {
        "camera_view": 1,
        "miniapp_attached_view": 1,
    }
    assert coordinator.attached_provider.consumers == {"miniapp_attached_view": 1}
    assert coordinator.attached_session._transport.activate_miniapp_output_calls == 1
    assert coordinator.attached_provider.events == [
        "add_provider",
        "start",
        "activate_miniapp_output",
    ]

    media_id = proxy_url.split("/")[5]
    assert (
        controller.resolve_media_upstream_path(
            media_id,
            token,
            "playlist.m3u8",
        )
        == "/api/hls/facefeed/playlist.m3u8"
    )
    assert (
        controller.resolve_media_upstream_path(
            media_id,
            token,
            "segment/12.3.m4s",
        )
        == "/api/hls/facefeed/segment/12.3.m4s"
    )

    asyncio.run(controller.async_close_attached_viewers_for_shutdown())
    assert (
        coordinator.attached_session._transport.deactivate_miniapp_output_calls
        == 1
    )


def test_miniapp_attached_readiness_timeout_cleans_resource_and_preserves_ha_viewer():
    controller, hass = _controller()
    coordinator = _install_attached_ring_coordinator(hass)
    token, session = controller.sessions.create(424242, 12345678)

    async def run():
        await coordinator.attached_session.async_acquire(
            panel="entrance",
            reason="camera_view",
        )
        coordinator.attached_transport.fail_next_activate = (
            "miniapp_attached_consumer_not_ready"
        )
        with pytest.raises(
            controller_mod.MiniAppOperationError,
            match="miniapp_attached_consumer_not_ready",
        ):
            await controller.async_attached_viewer_event(
                token,
                session,
                action="open",
                viewer_id="viewer_fail1",
            )

    asyncio.run(run())

    assert coordinator.attached_transport.activate_miniapp_output_calls == 0
    assert coordinator.attached_transport.miniapp_sink_active is False
    assert coordinator.attached_provider.release_calls == ["miniapp_attached_view"]
    assert coordinator.attached_provider.consumers == {}
    assert coordinator.attached_provider.close_calls == 1
    assert coordinator.attached_session.status()["leases"] == {"camera_view": 1}
    assert coordinator.attached_transport.stop_calls == 0
    assert controller._miniapp_attached_resource is None
    assert coordinator.requests == []


def test_miniapp_attached_request_recovers_after_readiness_timeout():
    controller, hass = _controller()
    coordinator = _install_attached_ring_coordinator(hass)
    token, session = controller.sessions.create(424242, 12345678)

    async def run():
        await coordinator.attached_session.async_acquire(
            panel="entrance",
            reason="camera_view",
        )
        coordinator.attached_transport.fail_next_activate = (
            "miniapp_attached_consumer_not_ready"
        )
        with pytest.raises(controller_mod.MiniAppOperationError):
            await controller.async_attached_viewer_event(
                token,
                session,
                action="open",
                viewer_id="viewer_recover1",
            )
        opened = await controller.async_attached_viewer_event(
            token,
            session,
            action="open",
            viewer_id="viewer_recover1",
        )
        assert coordinator.attached_transport.activate_miniapp_output_calls == 1
        assert coordinator.attached_transport.miniapp_sink_active is True
        await controller.async_attached_viewer_event(
            token,
            session,
            action="close",
            viewer_id="viewer_recover1",
        )
        await coordinator.attached_session.async_release(reason="camera_view")
        return opened

    opened = asyncio.run(run())

    assert opened["viewer_count"] == 1
    assert coordinator.attached_transport.activate_miniapp_output_calls == 1
    assert coordinator.attached_transport.miniapp_sink_active is False
    assert coordinator.attached_provider.release_calls == [
        "miniapp_attached_view",
        "miniapp_attached_view",
    ]
    assert coordinator.attached_session.status()["leases"] == {}
    assert controller._miniapp_attached_resource is None


def test_miniapp_attached_other_transport_failure_uses_bounded_unavailable_reason():
    controller, hass = _controller()
    coordinator = _install_attached_ring_coordinator(hass, inbound_call=True)
    token, session = controller.sessions.create(424242, 12345678)

    async def run():
        coordinator.attached_transport.fail_next_activate = "unexpected_transport_state"
        with pytest.raises(
            controller_mod.MiniAppOperationError,
            match="attached_media_unavailable",
        ):
            await controller.async_attached_viewer_event(
                token,
                session,
                action="open",
                viewer_id="viewer_fail2",
            )

    asyncio.run(run())

    assert coordinator.attached_transport.activate_miniapp_output_calls == 0
    assert coordinator.attached_provider.release_calls == ["miniapp_attached_view"]
    assert coordinator.attached_session.status()["leases"] == {
        "camera_view": 1
    }
    assert controller._miniapp_attached_resource is None


def test_miniapp_attached_hls_activation_order_starts_stream_before_transport():
    controller, hass = _controller()
    coordinator = _install_attached_ring_coordinator(hass, inbound_call=True)
    events = coordinator.attached_provider.events
    token, session = controller.sessions.create(424242, 12345678)

    async def run():
        await controller.async_attached_viewer_event(
            token,
            session,
            action="open",
            viewer_id="viewer_order1",
        )
        await controller.async_create_camera_media(
            token,
            session,
            "camera.comelit_entrance",
        )

    asyncio.run(run())

    assert events == [
        "add_provider",
        "start",
        "activate_miniapp_output",
    ]


def test_camera_rejects_unlisted_entity_without_starting_stream():
    controller, _hass = _controller()
    _stream_requests.clear()
    token, session = controller.sessions.create(424242, 12345678)

    with pytest.raises(controller_mod.MiniAppOperationError, match="not allowed"):
        asyncio.run(
            controller.async_create_camera_media(
                token,
                session,
                "camera.unlisted",
            )
        )

    assert _stream_requests == []


def test_media_proxy_tail_is_closed_set():
    controller, _hass = _controller()
    token, session = controller.sessions.create(424242, 12345678)
    media_id = controller.media_grants.create(
        token,
        "/api/hls/deadbeef/",
        session.expires_at,
    )

    for unsafe in (
        "../config/.storage",
        "../../api/states",
        "segment/1.ts",
        "segment/not-a-number.m4s",
        "anything",
    ):
        with pytest.raises(controller_mod.MiniAppOperationError, match="unsupported"):
            controller.resolve_media_upstream_path(media_id, token, unsafe)


def test_webrtc_surveillance_camera_allows_ordinary_labeled_camera():
    controller, hass = _controller(surveillance_label="Outside")
    camera = FakeCamera({_StreamType.WEB_RTC})
    hass.cameras["camera.driveway"] = camera

    assert controller.get_webrtc_surveillance_camera("camera.driveway") is camera


def test_webrtc_surveillance_camera_rejects_intercom_camera():
    controller, hass = _controller(surveillance_label="Outside")
    hass.cameras["camera.comelit_entrance"] = FakeCamera({_StreamType.WEB_RTC})

    with pytest.raises(
        controller_mod.MiniAppOperationError,
        match="intercom camera WebRTC is not enabled",
    ):
        controller.get_webrtc_surveillance_camera("camera.comelit_entrance")


def test_webrtc_surveillance_camera_falls_back_when_provider_missing():
    controller, hass = _controller(surveillance_label="Outside")
    hass.cameras["camera.driveway"] = FakeCamera(set())

    with pytest.raises(
        controller_mod.MiniAppOperationError,
        match="camera WebRTC is unavailable",
    ):
        controller.get_webrtc_surveillance_camera("camera.driveway")


class FakeGo2RTC:
    def __init__(self):
        self.registers: list[tuple[str, list[str]]] = []
        self.unregisters: list[str] = []

    async def register_stream(self, internal_name: str, sources: list[str]):
        self.registers.append((internal_name, list(sources)))

    async def unregister_stream(self, internal_name: str):
        self.unregisters.append(internal_name)


def test_mse_stream_progress_marks_source_and_registration():
    controller, hass = _controller(surveillance_label="Outside")
    fake_go2rtc = FakeGo2RTC()
    controller.go2rtc = fake_go2rtc
    hass.cameras["camera.driveway"] = FakeCamera(
        set(),
        "rtsp://192.0.2.10/example",
    )
    progress: list[str] = []

    async def run():
        lease = await controller.acquire_mse_stream(
            "camera.driveway",
            progress=progress.append,
        )
        await controller.release_mse_stream("camera.driveway")

    asyncio.run(run())

    assert progress == ["mse_source_resolved", "mse_stream_registered"]


def test_mse_stream_uses_public_stream_source_and_opaque_refcounted_name():
    controller, hass = _controller(surveillance_label="Outside")
    fake_go2rtc = FakeGo2RTC()
    controller.go2rtc = fake_go2rtc
    source = "rtsp://test-user:test-password@192.0.2.10/example"
    hass.cameras["camera.driveway"] = FakeCamera(set(), source)

    async def run():
        first = await controller.acquire_mse_stream("camera.driveway")
        second = await controller.acquire_mse_stream("camera.driveway")
        assert first.internal_name == second.internal_name
        assert first.internal_name.startswith("comelit_miniapp_")
        assert "driveway" not in first.internal_name
        assert "test-user" not in first.internal_name
        await controller.release_mse_stream("camera.driveway")
        assert fake_go2rtc.unregisters == []
        await controller.release_mse_stream("camera.driveway")
        assert fake_go2rtc.unregisters == [first.internal_name]

    asyncio.run(run())

    internal_name = controller.mse_internal_stream_name("camera.driveway")
    assert fake_go2rtc.registers == [(internal_name, [source + "#backchannel=0"])]


def test_mse_stream_disables_generic_rtsp_backchannel_only():
    controller, hass = _controller(surveillance_label="Outside")
    fake_go2rtc = FakeGo2RTC()
    controller.go2rtc = fake_go2rtc
    source = "rtsp://192.0.2.10/example"
    hass.cameras["camera.driveway"] = FakeCamera(set(), source)

    async def acquire_and_release():
        lease = await controller.acquire_mse_stream("camera.driveway")
        await controller.release_mse_stream("camera.driveway")
        return lease.internal_name

    internal_name = asyncio.run(acquire_and_release())
    assert fake_go2rtc.registers == [
        (internal_name, [source + "#backchannel=0"])
    ]

    fake_go2rtc.registers.clear()
    hass.entity_registry.entities["camera.driveway"].platform = "other"
    internal_name = asyncio.run(acquire_and_release())
    assert fake_go2rtc.registers == [(internal_name, [source])]


def test_mse_stream_preserves_existing_go2rtc_fragment_when_disabling_backchannel():
    controller, hass = _controller(surveillance_label="Outside")
    fake_go2rtc = FakeGo2RTC()
    controller.go2rtc = fake_go2rtc
    source = "rtsp://192.0.2.10/example#transport=tcp"
    hass.cameras["camera.driveway"] = FakeCamera(set(), source)

    async def run():
        lease = await controller.acquire_mse_stream("camera.driveway")
        await controller.release_mse_stream("camera.driveway")
        return lease.internal_name

    internal_name = asyncio.run(run())
    assert fake_go2rtc.registers == [
        (internal_name, [source + "&backchannel=0"])
    ]


def test_mse_stream_rejects_intercom_unlisted_none_and_unsupported_source():
    controller, hass = _controller(surveillance_label="Outside")
    controller.go2rtc = FakeGo2RTC()
    hass.cameras["camera.comelit_entrance"] = FakeCamera(set(), "rtsp://example/live")
    hass.cameras["camera.driveway"] = FakeCamera(set(), None)

    async def run():
        with pytest.raises(controller_mod.MiniAppOperationError, match="intercom"):
            await controller.acquire_mse_stream("camera.comelit_entrance")
        with pytest.raises(controller_mod.MiniAppOperationError, match="not allowed"):
            await controller.acquire_mse_stream("camera.unlisted")
        with pytest.raises(controller_mod.MiniAppOperationError, match="stream_source"):
            await controller.acquire_mse_stream("camera.driveway")
        hass.cameras["camera.driveway"] = FakeCamera(set(), "ffmpeg:camera.driveway")
        with pytest.raises(controller_mod.MiniAppOperationError, match="stream_source"):
            await controller.acquire_mse_stream("camera.driveway")

    asyncio.run(run())


def test_intercom_unique_ids_preserve_existing_mse_gate_camera_admission():
    assert "comelit_gate_camera" not in controller_mod.INTERCOM_UNIQUE_IDS
    assert "comelit_gate_camera" in controller_mod.WEBCODECS_INTERCOM_UNIQUE_IDS

    controller, hass = _controller(surveillance_label="Outside")
    controller.go2rtc = FakeGo2RTC()
    source = "rtsp://192.0.2.10/gate"
    hass.entity_registry.entities["camera.comelit_gate"] = FakeRegistryEntry(
        "camera.comelit_gate",
        "comelit",
        "comelit_gate_camera",
        labels={"outside"},
    )
    hass.states._values["camera.comelit_gate"] = FakeState("idle")
    hass.cameras["camera.comelit_gate"] = FakeCamera(set(), source)

    async def run():
        lease = await controller.acquire_mse_stream("camera.comelit_gate")
        await controller.release_mse_stream("camera.comelit_gate")
        return lease.internal_name

    internal_name = asyncio.run(run())
    assert controller.go2rtc.registers == [(internal_name, [source])]


def test_server_mse_diagnostics_are_closed_and_secret_free():
    line = diagnostics_mod.format_server_log_line(
        "camera.driveway",
        "mse_stream_registered",
        elapsed_ms=12,
        stage_ms=7,
    )
    assert line == (
        "COMELIT_MINIAPP_DIAG_SERVER entity=camera.driveway "
        "event=mse_stream_registered elapsed_ms=12 stage_ms=7 "
        "state=- reason=- counters=-"
    )
    with pytest.raises(diagnostics_mod.MiniAppDiagnosticsError):
        diagnostics_mod.format_server_log_line(
            "camera.driveway",
            "rtsp://secret",
            elapsed_ms=12,
            stage_ms=7,
        )


def test_go2rtc_stream_state_summary_is_closed_and_secret_free():
    raw = {
        "producers": [
            {
                "id": 7,
                "url": "rtsp://test-user:test-password@192.0.2.10/example",
                "remote_addr": "192.0.2.10:554",
                "medias": [
                    "video, recvonly, H264",
                    "audio, recvonly, PCMA/8000",
                ],
                "receivers": [{}, {}],
                "bytes_recv": 32768,
            },
            {
                "id": 8,
                "source": "ffmpeg:opaque-stream#audio=opus",
                "medias": [
                    "video, recvonly, H264",
                    "audio, recvonly, OPUS/48000/2",
                ],
                "receivers": [{}],
                "bytes_recv": 8192,
            },
        ],
        "consumers": [
            {
                "remote_addr": "secret",
                "senders": [{}, {}],
            }
        ],
    }

    summary = go2rtc_mod.summarize_stream_state(raw)

    assert summary == {
        "inspect_ok": 1,
        "producer_count": 2,
        "consumer_count": 1,
        "p0_active": 1,
        "p0_media": 2,
        "p0_receivers": 2,
        "p0_h264": 1,
        "p0_pcma": 1,
        "p0_recv_kb": 32,
        "p1_active": 1,
        "p1_media": 2,
        "p1_receivers": 1,
        "p1_h264": 1,
        "p1_opus": 1,
        "p1_recv_kb": 8,
        "consumer_senders": 2,
    }
    text = repr(summary)
    assert "test-user" not in text
    assert "test-password" not in text
    assert "192.0.2.10" not in text
    assert "rtsp://" not in text


def test_go2rtc_state_json_log_preserves_media_but_redacts_secrets():
    raw = {
        "producers": [
            {
                "id": 7,
                "format_name": "rtsp",
                "protocol": "tcp",
                "url": "rtsp://test-user:test-password@192.0.2.10/example",
                "remote_addr": "192.0.2.10:554",
                "sdp": "v=0\\r\\nm=video 0 RTP/AVP 96",
                "debug": "rtsp://test-user:test-password@192.0.2.10/example",
                "medias": [
                    "video, recvonly, H264",
                    "audio, recvonly, PCMA/8000",
                ],
                "receivers": [
                    {
                        "id": 11,
                        "codec": {
                            "codec_name": "h264",
                            "codec_type": "video",
                            "profile": "High",
                            "level": 41,
                        },
                        "bytes": 12345,
                        "packets": 123,
                    }
                ],
            }
        ],
        "consumers": [
            {
                "id": 22,
                "format_name": "mp4",
                "protocol": "ws",
                "remote_addr": "192.0.2.20:12345",
                "senders": [
                    {
                        "id": 23,
                        "codec": {"codec_name": "h264", "codec_type": "video"},
                        "bytes": 4096,
                        "packets": 40,
                        "drops": 1,
                    }
                ],
            }
        ],
    }

    line = diagnostics_mod.format_go2rtc_state_json_line(
        "camera.driveway",
        "stream_state_250ms",
        elapsed_ms=333,
        state=raw,
    )

    assert "format_name" in line
    assert "rtsp" in line
    assert "H264" in line
    assert "PCMA/8000" in line
    assert "receivers" in line
    assert "senders" in line
    assert "12345" in line
    assert "<redacted>" in line
    assert '"url"' not in line
    assert '"remote_addr"' not in line
    assert '"sdp"' not in line
    assert "test-user" not in line
    assert "test-password" not in line
    assert "192.0.2.10" not in line
    assert "192.0.2.20" not in line
    assert "rtsp://" not in line
    assert "v=0" not in line


def test_go2rtc_state_log_schema_rejects_unknown_counters():
    line = diagnostics_mod.format_go2rtc_state_line(
        "camera.driveway",
        "stream_state_250ms",
        elapsed_ms=310,
        counters={
            "inspect_ok": 1,
            "producer_count": 2,
            "consumer_count": 1,
            "p0_active": 1,
        },
    )
    assert line.startswith(
        "COMELIT_MINIAPP_DIAG_GO2RTC entity=camera.driveway "
        "event=stream_state_250ms elapsed_ms=310"
    )
    with pytest.raises(diagnostics_mod.MiniAppDiagnosticsError):
        diagnostics_mod.format_go2rtc_state_line(
            "camera.driveway",
            "stream_state_250ms",
            elapsed_ms=310,
            counters={"url": 1},
        )


def test_go2rtc_ws_log_preserves_error_and_redacts_network_material():
    line = diagnostics_mod.format_go2rtc_ws_line(
        "camera.driveway",
        elapsed_ms=777,
        frame_type="error",
        value=(
            "mse: streams: dial rtsp://user:pass@192.0.2.10/live failed; "
            "connect 192.0.2.10:554"
        ),
    )
    assert "type=error" in line
    assert "mse: streams: dial" in line
    assert "failed" in line
    assert "rtsp://" not in line
    assert "user:pass" not in line
    assert "192.0.2.10" not in line
    assert "<url_redacted>" in line


def test_go2rtc_ws_parser_keeps_error_type_and_value():
    assert views_mod._parse_go2rtc_upstream_text(
        '{"type":"error","value":"mse: streams: codecs not matched"}'
    ) == ("error", "mse: streams: codecs not matched")
    assert views_mod._parse_go2rtc_upstream_text("not-json") == (
        "non_json",
        "not-json",
    )


def test_mse_protocol_accepts_only_closed_codec_command():
    validate = views_mod._validate_mse_command

    assert validate('{"type":"mse","value":"avc1.640029,mp4a.40.2"}') == "avc1.640029,mp4a.40.2"

    for unsafe in (
        '{"type":"webrtc","value":"h264"}',
        '{"type":"mse","value":"h264,delete"}',
        '{"type":"mse","value":"h264,h265,hevc,av1,vp8,vp9,aac,mp4a,opus"}',
        '{"type":"mse","value":"rtsp://test-user:test-password@192.0.2.10/example"}',
        '{"type":"mse","value":"avc1.640029","extra":1}',
        "x" * 300,
    ):
        assert validate(unsafe) is None


def test_mse_upstream_text_sanitizer_never_relays_free_text_or_urls():
    sanitize = views_mod._sanitize_mse_upstream_text

    assert sanitize('{"type":"mse","value":"video/mp4; codecs=\\"avc1\\""}') == {
        "type": "mse",
        "value": 'video/mp4; codecs="avc1"',
    }

    for unsafe in (
        '{"type":"log","value":"rtsp://test-user:test-password@192.0.2.10/example"}',
        '{"type":"error","value":"go2rtc said http://127.0.0.1:11984"}',
        '{"type":"mse","value":"rtsp://test-user:test-password@192.0.2.10/example"}',
    ):
        assert sanitize(unsafe) is None


def test_mse_view_happy_path_relays_text_binary_and_releases(monkeypatch):
    controller, hass = _controller(surveillance_label="Outside")
    token, _session = controller.sessions.create(424242, 12345678)
    source = "rtsp://192.0.2.10/example"
    hass.cameras["camera.driveway"] = FakeCamera(set(), source)
    upstream = _FakeUpstreamWebSocket(
        [
            _FakeWSMessage(
                views_mod.WSMsgType.TEXT,
                '{"type":"mse","value":"video/mp4; codecs=\\"avc1.42E01E\\""}',
            ),
            _FakeWSMessage(views_mod.WSMsgType.TEXT, '{"type":"log","value":"no"}'),
            _FakeWSMessage(views_mod.WSMsgType.BINARY, b"\x00\x01fmp4"),
        ]
    )
    go2rtc = _FakeGo2RTCWithUpstream(upstream)
    controller.go2rtc = go2rtc
    view = views_mod.MiniAppCameraMSEView(controller)

    async def run():
        with _MSEWebSocketPatch(
            monkeypatch,
            _FakeWSMessage(views_mod.WSMsgType.TEXT, '{"type":"mse","value":"avc1.640029,mp4a.40.2"}'),
            [
                ("sleep", 0.01),
                _FakeWSMessage(views_mod.WSMsgType.TEXT, '{"type":"close"}'),
            ],
        ) as capture:
            websocket = await view.get(_mse_request(controller, token), "camera.driveway")
            assert websocket is capture.instances[0]

    asyncio.run(run())

    websocket = _CaptureWebSocket.instances[0]
    internal_name = controller.mse_internal_stream_name("camera.driveway")
    assert go2rtc.registers == [(internal_name, [source + "#backchannel=0"])]
    assert go2rtc.opened == [controller.mse_internal_stream_name("camera.driveway")]
    assert upstream.sent_json == [{"type": "mse", "value": "avc1.640029,mp4a.40.2"}]
    assert _json_texts(websocket) == [
        {"type": "mse", "value": 'video/mp4; codecs="avc1.42E01E"'}
    ]
    assert websocket.binaries == [b"\x00\x01fmp4"]
    assert upstream.close_count == 1
    assert go2rtc.unregisters == [controller.mse_internal_stream_name("camera.driveway")]


def test_mse_view_expired_session_rejects_without_acquiring(monkeypatch):
    controller, hass = _controller(surveillance_label="Outside")
    token, _session = controller.sessions.create(
        424242,
        12345678,
        now=int(time.time()) - session_mod.SESSION_TTL_SECONDS - 10,
    )
    hass.cameras["camera.driveway"] = FakeCamera(set(), "rtsp://192.0.2.10/example")
    go2rtc = _FakeGo2RTCWithUpstream()
    controller.go2rtc = go2rtc
    view = views_mod.MiniAppCameraMSEView(controller)

    with pytest.raises(Exception) as exc:
        with _MSEWebSocketPatch(
            monkeypatch,
            _FakeWSMessage(views_mod.WSMsgType.TEXT, '{"type":"mse","value":"avc1.640029"}'),
        ):
            asyncio.run(view.get(_mse_request(controller, token), "camera.driveway"))

    assert exc.value.status == 403
    assert go2rtc.registers == []
    assert _CaptureWebSocket.instances == []


def test_mse_view_session_expiry_midstream_releases_lease(monkeypatch):
    controller, hass = _controller(surveillance_label="Outside")
    token, session = controller.sessions.create(424242, 12345678)
    session.expires_at = int(time.time()) + 1
    hass.cameras["camera.driveway"] = FakeCamera(set(), "rtsp://192.0.2.10/example")
    upstream = _FakeUpstreamWebSocket([("sleep", 2)])
    go2rtc = _FakeGo2RTCWithUpstream(upstream)
    controller.go2rtc = go2rtc
    view = views_mod.MiniAppCameraMSEView(controller)

    async def run():
        with _MSEWebSocketPatch(
            monkeypatch,
            _FakeWSMessage(views_mod.WSMsgType.TEXT, '{"type":"mse","value":"avc1.640029"}'),
            ["wait_forever"],
        ):
            await view.get(_mse_request(controller, token), "camera.driveway")

    asyncio.run(run())

    websocket = _CaptureWebSocket.instances[0]
    assert _json_texts(websocket)[-1] == {"type": "error", "code": "mse_ws_closed"}
    assert websocket.closed
    assert upstream.close_count == 1
    assert go2rtc.unregisters == [controller.mse_internal_stream_name("camera.driveway")]


def test_mse_view_upstream_close_releases_and_reports_bounded_error(monkeypatch):
    controller, hass = _controller(surveillance_label="Outside")
    token, _session = controller.sessions.create(424242, 12345678)
    hass.cameras["camera.driveway"] = FakeCamera(set(), "rtsp://192.0.2.10/example")
    upstream = _FakeUpstreamWebSocket([
        _FakeWSMessage(views_mod.WSMsgType.CLOSED),
    ])
    go2rtc = _FakeGo2RTCWithUpstream(upstream)
    controller.go2rtc = go2rtc
    view = views_mod.MiniAppCameraMSEView(controller)

    async def run():
        with _MSEWebSocketPatch(
            monkeypatch,
            _FakeWSMessage(views_mod.WSMsgType.TEXT, '{"type":"mse","value":"avc1.640029"}'),
            ["wait_forever"],
        ):
            await view.get(_mse_request(controller, token), "camera.driveway")

    asyncio.run(run())

    websocket = _CaptureWebSocket.instances[0]
    assert _json_texts(websocket) == [{"type": "error", "code": "mse_ws_closed"}]
    assert websocket.closed is True
    assert go2rtc.unregisters == [controller.mse_internal_stream_name("camera.driveway")]


def test_mse_view_client_disconnect_without_close_frame_cleans_up(monkeypatch):
    controller, hass = _controller(surveillance_label="Outside")
    token, _session = controller.sessions.create(424242, 12345678)
    hass.cameras["camera.driveway"] = FakeCamera(set(), "rtsp://192.0.2.10/example")
    upstream = _FakeUpstreamWebSocket([("sleep", 1)])
    go2rtc = _FakeGo2RTCWithUpstream(upstream)
    controller.go2rtc = go2rtc
    view = views_mod.MiniAppCameraMSEView(controller)

    async def run():
        with _MSEWebSocketPatch(
            monkeypatch,
            _FakeWSMessage(views_mod.WSMsgType.TEXT, '{"type":"mse","value":"avc1.640029"}'),
            [],
        ):
            await view.get(_mse_request(controller, token), "camera.driveway")

    asyncio.run(run())

    assert upstream.close_count == 1
    assert go2rtc.unregisters == [controller.mse_internal_stream_name("camera.driveway")]


def test_mse_view_rejects_missing_and_unsupported_stream_source_without_leak(monkeypatch):
    controller, hass = _controller(surveillance_label="Outside")
    token, _session = controller.sessions.create(424242, 12345678)
    go2rtc = _FakeGo2RTCWithUpstream()
    controller.go2rtc = go2rtc
    view = views_mod.MiniAppCameraMSEView(controller)

    for source in (None, "ffmpeg:camera.driveway"):
        hass.cameras["camera.driveway"] = FakeCamera(set(), source)
        with _MSEWebSocketPatch(
            monkeypatch,
            _FakeWSMessage(views_mod.WSMsgType.TEXT, '{"type":"mse","value":"avc1.640029"}'),
        ):
            asyncio.run(view.get(_mse_request(controller, token), "camera.driveway"))
        assert _json_texts(_CaptureWebSocket.instances[-1]) == [
            {"type": "error", "code": "stream_source_unavailable"}
        ]

    assert go2rtc.registers == []
    assert go2rtc.opened == []
    assert go2rtc.unregisters == []


def test_go2rtc_adapter_uses_home_assistant_runtime_session(monkeypatch):
    controller, hass = _controller(surveillance_label="Outside")
    calls: list[tuple[str, str]] = []

    class _Response:
        status = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def json(self):
            return {"version": "1.9.14"}

    class _RuntimeSession:
        def get(self, url, **kwargs):
            calls.append(("get", url))
            return _Response()

        def put(self, url, **kwargs):
            calls.append(("put", url))
            return _Response()

        def delete(self, url, **kwargs):
            calls.append(("delete", url))
            return _Response()

        async def ws_connect(self, url, **kwargs):
            calls.append(("ws_connect", url))
            return object()

    runtime_session = _RuntimeSession()
    hass.data["go2rtc"] = types.SimpleNamespace(
        url="http://localhost:11984/",
        session=runtime_session,
    )

    def unexpected_default_session(_hass):
        raise AssertionError("HA-managed go2rtc must reuse Go2RtcConfig.session")

    monkeypatch.setattr(
        go2rtc_mod,
        "async_get_clientsession",
        unexpected_default_session,
    )
    adapter = go2rtc_mod.MiniAppGo2RTCAdapter(hass)

    async def run():
        await adapter.register_stream(
            "opaque-stream",
            ["rtsp://test-user:test-password@192.0.2.10/example"],
        )
        upstream = await adapter.open_mse_ws("opaque-stream")
        await adapter.unregister_stream("opaque-stream")
        return upstream

    upstream = asyncio.run(run())

    assert upstream is not None
    assert [method for method, _url in calls] == [
        "put",
        "ws_connect",
        "delete",
    ]
    assert all(url.startswith("http://localhost:11984/") for _method, url in calls)

    calls.clear()
    asyncio.run(
        adapter.register_stream(
            "opaque-stream",
            [
                "ffmpeg:rtsp://192.0.2.10/example",
                "ffmpeg:opaque-stream#audio=opus#query=log_level=debug",
            ],
        )
    )
    put_url = calls[0][1]
    assert put_url.count("src=") == 2
    assert "name=opaque-stream" in put_url


def test_go2rtc_unavailable_and_operation_errors_are_bounded(monkeypatch):
    controller, hass = _controller(surveillance_label="Outside")
    adapter = go2rtc_mod.MiniAppGo2RTCAdapter(hass)

    async def unavailable():
        with pytest.raises(go2rtc_mod.MiniAppGo2RTCError) as exc:
            await adapter.register_stream(
                "internal",
                ["rtsp://test-user:test-password@192.0.2.10/example"],
            )
        assert exc.value.code == "go2rtc_unavailable"
        assert str(exc.value) == "go2rtc_unavailable"

    asyncio.run(unavailable())

    class _FailingResponse:
        status = 503

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

    class _FakeClient:
        def get(self, *args, **kwargs):
            raise AssertionError("hot path must not perform a separate /api probe")

        def put(self, *args, **kwargs):
            return _FailingResponse()

    hass.data["go2rtc"] = "http://127.0.0.1:1984"
    monkeypatch.setattr(go2rtc_mod, "async_get_clientsession", lambda hass: _FakeClient())

    async def operation_error():
        with pytest.raises(go2rtc_mod.MiniAppGo2RTCError) as exc:
            await adapter.register_stream(
                "internal",
                ["rtsp://test-user:test-password@192.0.2.10/example"],
            )
        assert exc.value.code == "go2rtc_http_error"
        message = str(exc.value)
        assert message == "go2rtc_http_error"
        assert "test-user" not in message
        assert "test-password" not in message
        assert "192.0.2.10" not in message

    asyncio.run(operation_error())


def test_mse_view_protocol_rejects_bad_commands_and_filters_upstream_text(
    monkeypatch,
    caplog,
):
    controller, hass = _controller(surveillance_label="Outside")
    token, _session = controller.sessions.create(424242, 12345678)
    hass.cameras["camera.driveway"] = FakeCamera(set(), "rtsp://192.0.2.10/example")
    view = views_mod.MiniAppCameraMSEView(controller)

    bad_first_frames = [
        _FakeWSMessage(views_mod.WSMsgType.TEXT, '{"type":"webrtc","value":"h264"}'),
        _FakeWSMessage(views_mod.WSMsgType.TEXT, '{"type":"streams","value":"h264"}'),
        _FakeWSMessage(views_mod.WSMsgType.TEXT, '{"type":"add","value":"h264"}'),
        _FakeWSMessage(views_mod.WSMsgType.TEXT, "x" * (views_mod.MSE_MAX_COMMAND_BYTES + 1)),
        _FakeWSMessage(views_mod.WSMsgType.TEXT, "{not json"),
        _FakeWSMessage(views_mod.WSMsgType.BINARY, b"\x00"),
    ]
    for first in bad_first_frames:
        go2rtc = _FakeGo2RTCWithUpstream()
        controller.go2rtc = go2rtc
        with _MSEWebSocketPatch(monkeypatch, first):
            asyncio.run(view.get(_mse_request(controller, token), "camera.driveway"))
        assert _json_texts(_CaptureWebSocket.instances[-1]) == [
            {"type": "error", "code": "invalid_mse_command"}
        ]
        assert go2rtc.registers == []

    upstream = _FakeUpstreamWebSocket(
        [
            _FakeWSMessage(
                views_mod.WSMsgType.TEXT,
                '{"type":"error","value":"mse: streams: codecs not matched"}',
            ),
            _FakeWSMessage(views_mod.WSMsgType.TEXT, '{"type":"log","value":"secret"}'),
            _FakeWSMessage(views_mod.WSMsgType.TEXT, '{"type":"mse","value":"rtsp://secret"}'),
        ]
    )
    controller.go2rtc = _FakeGo2RTCWithUpstream(upstream)
    with caplog.at_level(
        logging.INFO,
        logger="custom_components.comelit.miniapp.views",
    ):
        with _MSEWebSocketPatch(
            monkeypatch,
            _FakeWSMessage(
                views_mod.WSMsgType.TEXT,
                '{"type":"mse","value":"avc1.640029"}',
            ),
            [
                ("sleep", 0.01),
                _FakeWSMessage(views_mod.WSMsgType.TEXT, '{"type":"close"}'),
            ],
        ):
            asyncio.run(view.get(_mse_request(controller, token), "camera.driveway"))
    assert _json_texts(_CaptureWebSocket.instances[-1]) == []
    logged = "\n".join(record.getMessage() for record in caplog.records)
    assert "COMELIT_MINIAPP_DIAG_GO2RTC_WS" in logged
    assert "type=error" in logged
    assert "codecs not matched" in logged


def test_mse_lease_name_has_no_secrets_or_entity_and_is_stable():
    controller, hass = _controller(surveillance_label="Outside")
    fake_go2rtc = FakeGo2RTC()
    controller.go2rtc = fake_go2rtc
    source = "rtsp://test-user:test-password@192.0.2.10/example"
    hass.cameras["camera.driveway"] = FakeCamera(set(), source)

    async def run():
        first = await controller.acquire_mse_stream("camera.driveway")
        await controller.release_mse_stream("camera.driveway")
        second = await controller.acquire_mse_stream("camera.driveway")
        await controller.release_mse_stream("camera.driveway")
        return first.internal_name, second.internal_name

    first_name, second_name = asyncio.run(run())

    assert first_name == second_name
    assert "camera.driveway" not in first_name
    assert "driveway" not in first_name
    assert "test-user" not in first_name
    assert "test-password" not in first_name
    expected_source = source + "#backchannel=0"
    assert fake_go2rtc.registers == [
        (first_name, [expected_source]),
        (second_name, [expected_source]),
    ]


def _assert_no_fixture_secret(values):
    text = "\n".join(str(value) for value in values)
    forbidden = [
        "test-user",
        "test-password",
        "rtsp://test-user:test-password@192.0.2.10/example",
    ]
    leaked = [secret for secret in forbidden if secret in text]
    assert not leaked, leaked


def test_fixture_camera_secret_never_reaches_payloads_logs_or_serializer(monkeypatch, caplog):
    fixture_url = "rtsp://test-user:test-password@192.0.2.10/example"
    controller, hass = _controller(surveillance_label="Outside")
    token, _session = controller.sessions.create(424242, 12345678)
    hass.cameras["camera.driveway"] = FakeCamera(set(), fixture_url)
    upstream = _FakeUpstreamWebSocket(
        [
            _FakeWSMessage(
                views_mod.WSMsgType.TEXT,
                '{"type":"mse","value":"video/mp4; codecs=\\"avc1.42E01E\\""}',
            ),
            _FakeWSMessage(views_mod.WSMsgType.TEXT, '{"type":"log","value":"' + fixture_url + '"}'),
        ]
    )
    go2rtc = _FakeGo2RTCWithUpstream(upstream)
    controller.go2rtc = go2rtc
    mse_view = views_mod.MiniAppCameraMSEView(controller)
    diagnostics_view = views_mod.MiniAppCameraDiagnosticsView(controller)
    serializer_values: list[object] = []
    websocket_texts: list[str] = []
    original_loads_limited = views_mod.loads_limited

    def capture_serializer(body):
        serializer_values.append(body)
        payload = original_loads_limited(body)
        serializer_values.append(payload)
        return payload

    monkeypatch.setattr(views_mod, "loads_limited", capture_serializer)

    async def run():
        with _MSEWebSocketPatch(
            monkeypatch,
            _FakeWSMessage(views_mod.WSMsgType.TEXT, '{"type":"mse","value":"avc1.640029"}'),
            [("sleep", 0.01), _FakeWSMessage(views_mod.WSMsgType.TEXT, '{"type":"close"}')],
        ):
            await mse_view.get(_mse_request(controller, token), "camera.driveway")
            websocket_texts.extend(_CaptureWebSocket.instances[0].texts)
        class _FailOpenGo2RTC(_FakeGo2RTCWithUpstream):
            async def open_mse_ws(self, internal_name: str):
                self.opened.append(internal_name)
                raise go2rtc_mod.MiniAppGo2RTCError("go2rtc_ws_error")

        failing_go2rtc = _FailOpenGo2RTC()
        controller.go2rtc = failing_go2rtc
        with _MSEWebSocketPatch(
            monkeypatch,
            _FakeWSMessage(views_mod.WSMsgType.TEXT, '{"type":"mse","value":"avc1.640029"}'),
        ):
            await mse_view.get(_mse_request(controller, token), "camera.driveway")
            websocket_texts.extend(_CaptureWebSocket.instances[0].texts)
        invalid_response = await diagnostics_view.post(
            _FakeRequest({"event": "rtp", "state": "invalid_state"}, token=token),
            "camera.driveway",
        )
        with caplog.at_level(logging.INFO, logger="custom_components.comelit.miniapp.views"):
            ok_response = await diagnostics_view.post(
                _FakeRequest(
                    {
                        "event": "mse_fallback",
                        "reason": "mse_ws_error",
                        "counters": {"bytes": 7},
                    },
                    token=token,
                ),
                "camera.driveway",
            )
        return invalid_response, ok_response

    invalid_response, ok_response = asyncio.run(run())

    internal_name = controller.mse_internal_stream_name("camera.driveway")
    expected_source = fixture_url + "#backchannel=0"
    assert go2rtc.registers == [(internal_name, [expected_source])]
    assert expected_source == go2rtc.registers[0][1][0]
    compared = [
        invalid_response.text,
        ok_response.text,
        *websocket_texts,
        diagnostics_mod.format_log_line(
            "camera.driveway",
            {"event": "mse_fallback", "reason": "mse_ws_error", "counters": {"bytes": 7}},
        ),
        *[record.getMessage() for record in caplog.records],
        *serializer_values,
    ]
    assert json.loads(invalid_response.text) == {"error": "invalid_diagnostics_event"}
    assert json.loads(ok_response.text) == {"ok": True}
    _assert_no_fixture_secret(compared)
    with pytest.raises(AssertionError):
        _assert_no_fixture_secret([*compared, "deliberate leak " + fixture_url])


def test_webcodecs_framing_round_trip_and_malformed_rejection():
    frame = webcodecs_mod.WebCodecsFrame(
        sequence=1,
        media_pts_us=123456,
        pts_valid=True,
        keyframe=True,
        payload=b"\x00\x00\x00\x01\x65idr",
        source_elapsed_us=12000,
        send_elapsed_us=12500,
    )
    encoded = webcodecs_mod.encode_webcodecs_frame(frame)
    assert len(encoded) == webcodecs_mod.WEBCODECS_HEADER_BYTES + len(frame.payload)
    assert encoded[:4] == b"\x02\x05\x00\x00"
    decoded = webcodecs_mod.decode_webcodecs_frame(encoded)
    assert decoded == frame

    second = webcodecs_mod.decode_webcodecs_frame(
        webcodecs_mod.encode_webcodecs_frame(
            webcodecs_mod.WebCodecsFrame(
                sequence=2,
                media_pts_us=0,
                pts_valid=False,
                keyframe=False,
                payload=b"\x00\x00\x00\x01\x41p",
            )
        )
    )
    assert second.sequence == decoded.sequence + 1

    malformed = [
        b"\x01" + encoded[1:],
        encoded[:2] + b"\x00\x01" + encoded[4:],
        b"\x02\x03" + encoded[2:],
        encoded[:-1],
        encoded[:32] + (webcodecs_mod.WEBCODECS_MAX_UNIT_BYTES + 1).to_bytes(4, "big"),
    ]
    for payload in malformed:
        with pytest.raises(webcodecs_mod.WebCodecsProtocolError):
            webcodecs_mod.decode_webcodecs_frame(payload)


def test_webcodecs_annexb_avcc_extradata_sps_pps_and_codec_derivation():
    sps = b"\x67\x64\x00\x29\xac"
    pps = b"\x68\xee\x3c"
    idr = b"\x65\x88\x84"
    annexb = b"\x00\x00\x00\x01" + idr
    avcc = len(idr).to_bytes(4, "big") + idr
    extradata = (
        b"\x01\x64\x00\x29\xff\xe1"
        + len(sps).to_bytes(2, "big")
        + sps
        + b"\x01"
        + len(pps).to_bytes(2, "big")
        + pps
    )

    assert webcodecs_mod.annexb_normalize(annexb) == annexb
    assert webcodecs_mod.annexb_normalize(avcc) == annexb
    parsed_sps, parsed_pps = webcodecs_mod.avcc_extradata_to_annexb_nals(extradata)
    assert parsed_sps == [sps]
    assert parsed_pps == [pps]
    injected = webcodecs_mod.prepend_parameter_sets(annexb, parsed_sps, parsed_pps)
    assert injected == (
        b"\x00\x00\x00\x01" + sps
        + b"\x00\x00\x00\x01" + pps
        + annexb
    )
    assert webcodecs_mod.derive_avc1_codec_from_sps(sps) == "avc1.640029"


def test_webcodecs_endpoint_requires_session_before_upgrade(monkeypatch):
    controller, _hass = _controller(surveillance_label="Outside")
    view = views_mod.MiniAppCameraWebCodecsView(controller)

    with pytest.raises(Exception) as exc:
        with _MSEWebSocketPatch(
            monkeypatch,
            _FakeWSMessage(views_mod.WSMsgType.TEXT, '{"type":"webcodecs","value":"h264"}'),
        ):
            asyncio.run(view.get(_mse_request(controller, ""), "camera.driveway"))

    assert exc.value.status == 403
    assert _CaptureWebSocket.instances == []


def test_webcodecs_endpoint_rejects_camera_guard_errors_as_closed_json():
    controller, hass = _controller(surveillance_label="Outside")
    token, _session = controller.sessions.create(424242, 12345678)
    view = views_mod.MiniAppCameraWebCodecsView(controller)

    response = asyncio.run(view.get(_mse_request(controller, token), "camera.unlisted"))
    assert response.status == 409
    assert json.loads(response.text) == {"error": "camera_not_allowed"}

    entrance = controller.get_webcodecs_camera_target("camera.comelit_entrance")
    assert entrance.kind == "entrance"
    assert entrance.camera is None

    hass.entity_registry.entities["camera.comelit_gate"] = FakeRegistryEntry(
        "camera.comelit_gate",
        "comelit",
        "comelit_gate_camera",
        labels={"outside"},
    )
    hass.states._values["camera.comelit_gate"] = FakeState("idle")
    hass.cameras["camera.comelit_gate"] = FakeCamera(set(), "rtsp://example/live")
    response = asyncio.run(
        view.get(_mse_request(controller, token), "camera.comelit_gate")
    )
    assert json.loads(response.text) == {"error": "intercom_camera_not_allowed"}

    hass.states._values["camera.driveway"] = FakeState("unavailable")
    response = asyncio.run(view.get(_mse_request(controller, token), "camera.driveway"))
    assert json.loads(response.text) == {"error": "camera_unavailable"}


def test_webcodecs_invalid_or_missing_start_command_does_not_open_camera(monkeypatch):
    controller, hass = _controller(surveillance_label="Outside")
    token, _session = controller.sessions.create(424242, 12345678)
    source = "rtsp://" + "alpha" + ":" + "bravo" + "@example.invalid/live"
    camera = FakeCamera(set(), source)
    hass.cameras["camera.driveway"] = camera
    view = views_mod.MiniAppCameraWebCodecsView(controller)

    for first in (
        _FakeWSMessage(views_mod.WSMsgType.TEXT, '{"type":"mse","value":"h264"}'),
        _FakeWSMessage(views_mod.WSMsgType.TEXT, '{"type":"webcodecs","value":"vp8"}'),
        _FakeWSMessage(views_mod.WSMsgType.BINARY, b"\x00"),
    ):
        with _MSEWebSocketPatch(monkeypatch, first):
            asyncio.run(view.get(_mse_request(controller, token), "camera.driveway"))
        assert _json_texts(_CaptureWebSocket.instances[-1]) == [
            {"type": "error", "code": "invalid_webcodecs_command"}
        ]
    assert camera.stream_source_calls == 0


async def _single_webcodecs_unit(_source):
    yield webcodecs_mod.H264AccessUnit(
        payload=(
            b"\x00\x00\x00\x01\x67\x64\x00\x29"
            b"\x00\x00\x00\x01\x68\xee\x3c"
            b"\x00\x00\x00\x01\x65\x88"
        ),
        keyframe=True,
        media_pts_us=33333,
        codec="avc1.640029",
    )


class _AsyncUnitSource:
    def __init__(self, units):
        self.units = list(units)
        self.closed = False

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self.units:
            raise StopAsyncIteration
        return self.units.pop(0)

    async def aclose(self):
        self.closed = True


async def _single_webcodecs_source(_source):
    return _AsyncUnitSource([unit async for unit in _single_webcodecs_unit(_source)])


class _FakeWebCodecsMediaTransport:
    def __init__(self):
        self.active = False
        self.local_sdp_ready = False
        self.local_sdp_path = Path("/run/comelit-media/local-rtp.sdp")


class _FakeWebCodecsMediaManager:
    def __init__(self, transport):
        self.transport = transport
        self.phase = "inactive"
        self.active = False
        self.acquire_calls = []
        self.release_calls = []
        self.leases = {}
        self.start_count = 0

    def status(self):
        return {
            "phase": self.phase,
            "active": self.active,
            "leases": dict(self.leases),
        }

    async def async_acquire(self, *, panel, reason):
        self.acquire_calls.append((panel, reason))
        if self.phase != "active":
            self.start_count += 1
        self.leases[reason] = self.leases.get(reason, 0) + 1
        self.phase = "active"
        self.active = True
        self.transport.active = True
        self.transport.local_sdp_ready = True
        return self.status()

    async def async_release(self, *, reason):
        self.release_calls.append(reason)
        count = self.leases.get(reason, 0)
        if count <= 1:
            self.leases.pop(reason, None)
        else:
            self.leases[reason] = count - 1
        if not self.leases:
            self.phase = "inactive"
            self.active = False
            self.transport.active = False
            self.transport.local_sdp_ready = False
        return self.status()


def _install_webcodecs_entrance_runtime(hass):
    transport = _FakeWebCodecsMediaTransport()
    manager = _FakeWebCodecsMediaManager(transport)
    domain_data = hass.data.setdefault(controller_mod.DOMAIN, {})
    domain_data.setdefault(controller_mod.DATA_MEDIA_SESSIONS, {})["entry-1"] = manager
    domain_data.setdefault(controller_mod.DATA_MEDIA_TRANSPORTS, {})["entry-1"] = transport
    return manager, transport


def test_webcodecs_entrance_invalid_command_never_acquires_media(monkeypatch):
    controller, hass = _controller(surveillance_label="Outside")
    manager, _transport = _install_webcodecs_entrance_runtime(hass)
    token, _session = controller.sessions.create(424242, 12345678)
    view = views_mod.MiniAppCameraWebCodecsView(controller)

    with _MSEWebSocketPatch(
        monkeypatch,
        _FakeWSMessage(views_mod.WSMsgType.TEXT, '{"type":"webcodecs","value":"vp8"}'),
    ):
        asyncio.run(
            view.get(_mse_request(controller, token), "camera.comelit_entrance")
        )

    assert manager.acquire_calls == []
    assert _json_texts(_CaptureWebSocket.instances[-1]) == [
        {"type": "error", "code": "invalid_webcodecs_command"}
    ]


def test_webcodecs_entrance_live_path_uses_manager_local_sdp_and_releases(monkeypatch):
    controller, hass = _controller(surveillance_label="Outside")
    manager, transport = _install_webcodecs_entrance_runtime(hass)
    token, _session = controller.sessions.create(424242, 12345678)
    opened_sources = []

    async def open_sdp(source):
        opened_sources.append(source)
        return _AsyncUnitSource(
            [unit async for unit in _single_webcodecs_unit(source)]
        )

    monkeypatch.setattr(
        views_mod.webcodecs_mod,
        "open_h264_sdp_access_unit_source",
        open_sdp,
    )
    view = views_mod.MiniAppCameraWebCodecsView(controller)

    with _MSEWebSocketPatch(
        monkeypatch,
        _FakeWSMessage(views_mod.WSMsgType.TEXT, '{"type":"webcodecs","value":"h264"}'),
        messages=("wait_forever",),
    ):
        asyncio.run(
            view.get(_mse_request(controller, token), "camera.comelit_entrance")
        )

    websocket = _CaptureWebSocket.instances[-1]
    texts = _json_texts(websocket)
    assert texts[0]["type"] == "intercom_media_ready"
    assert isinstance(texts[0]["server_elapsed_ms"], int)
    assert texts[1]["type"] == "source_open"
    assert texts[2]["type"] == "source_packet"
    hello = texts[3]
    assert hello["type"] == "hello"
    assert hello["protocol"] == 2
    assert hello["entity_id"] == "camera.comelit_entrance"
    assert hello["source_kind"] == "comelit_entrance_rtp"
    assert hello["zero_transcode"] is True
    assert hello["comelit_entrance_open"] is True
    assert hello["comelit_media_started"] is True
    assert texts[-1] == {"type": "eos", "reason": "source_eof"}
    assert opened_sources == [str(transport.local_sdp_path)]
    assert manager.acquire_calls == [("entrance", "miniapp_webcodecs")]
    assert manager.release_calls == ["miniapp_webcodecs"]
    assert manager.phase == "inactive"
    assert manager.active is False
    assert transport.active is False


def test_webcodecs_entrance_eos_reports_call_handoff_after_a_ring(monkeypatch):
    controller, hass = _controller(surveillance_label="Outside")
    manager, transport = _install_webcodecs_entrance_runtime(hass)
    transport.ring_observed = True
    token, _session = controller.sessions.create(424242, 12345678)

    async def open_sdp(source):
        return _AsyncUnitSource(
            [unit async for unit in _single_webcodecs_unit(source)]
        )

    monkeypatch.setattr(
        views_mod.webcodecs_mod,
        "open_h264_sdp_access_unit_source",
        open_sdp,
    )
    view = views_mod.MiniAppCameraWebCodecsView(controller)

    with _MSEWebSocketPatch(
        monkeypatch,
        _FakeWSMessage(views_mod.WSMsgType.TEXT, '{"type":"webcodecs","value":"h264"}'),
        messages=("wait_forever",),
    ):
        asyncio.run(
            view.get(_mse_request(controller, token), "camera.comelit_entrance")
        )

    texts = _json_texts(_CaptureWebSocket.instances[-1])
    # The session saw a confirmed Ring, so its end is explained as a hand-off.
    assert texts[-1] == {"type": "eos", "reason": "call_handoff"}
    assert manager.release_calls == ["miniapp_webcodecs"]


def test_attached_webcodecs_active_ring_selects_miniapp_sdp_without_second_media_open(monkeypatch):
    controller, hass = _controller(surveillance_label="Outside")
    manager, _cold_transport = _install_webcodecs_entrance_runtime(hass)
    coordinator = _install_attached_ring_coordinator(hass)
    token, _session = controller.sessions.create(424242, 12345678)
    opened_sources = []
    events = coordinator.attached_provider.events

    async def open_sdp(source):
        events.append(f"pyav_open:{Path(source).name}")
        opened_sources.append(source)
        return _AsyncUnitSource(
            [unit async for unit in _single_webcodecs_unit(source)]
        )

    async def activate_ring():
        await coordinator.attached_session.async_acquire(
            panel="entrance",
            reason="camera_view",
        )

    asyncio.run(activate_ring())
    start_calls_before_viewer = coordinator.attached_transport.start_calls
    monkeypatch.setattr(
        views_mod.webcodecs_mod,
        "open_h264_sdp_access_unit_source",
        open_sdp,
    )
    view = views_mod.MiniAppCameraWebCodecsView(controller)

    with _MSEWebSocketPatch(
        monkeypatch,
        _FakeWSMessage(views_mod.WSMsgType.TEXT, '{"type":"webcodecs","value":"h264"}'),
        messages=("wait_forever",),
    ):
        asyncio.run(
            view.get(_mse_request(controller, token), "camera.comelit_entrance")
        )

    texts = _json_texts(_CaptureWebSocket.instances[-1])
    hello = next(item for item in texts if item["type"] == "hello")
    assert hello["source_kind"] == "comelit_attached_miniapp_rtp"
    assert hello["attached_webcodecs"] is True
    assert opened_sources == ["/run/comelit-p2p/attached-miniapp-rtp.sdp"]
    assert manager.acquire_calls == []
    assert manager.start_count == 0
    assert coordinator.attached_transport.start_calls == start_calls_before_viewer
    assert coordinator.attached_session.status()["leases"] == {"camera_view": 1}
    assert coordinator.attached_provider.release_calls == ["miniapp_attached_view"]
    # Ordering edit that turns this RED: move PyAV source selection back to local_sdp_path.
    assert events == [
        "add_provider",
        "start",
        "activate_miniapp_output",
        "pyav_open:attached-miniapp-rtp.sdp",
    ]


def test_attached_webcodecs_close_preserves_camera_view_until_final_owner(monkeypatch):
    controller, hass = _controller(surveillance_label="Outside")
    _install_webcodecs_entrance_runtime(hass)
    coordinator = _install_attached_ring_coordinator(hass)
    token, _session = controller.sessions.create(424242, 12345678)

    async def slow_sdp(_source):
        class _SlowSource(_AsyncUnitSource):
            async def __anext__(self):
                await asyncio.sleep(10)
                raise StopAsyncIteration

        return _SlowSource([])

    async def run_viewer():
        await coordinator.attached_session.async_acquire(
            panel="entrance",
            reason="camera_view",
        )
        with _MSEWebSocketPatch(
            monkeypatch,
            _FakeWSMessage(views_mod.WSMsgType.TEXT, '{"type":"webcodecs","value":"h264"}'),
            messages=(_FakeWSMessage(views_mod.WSMsgType.CLOSE),),
        ):
            monkeypatch.setattr(
                views_mod.webcodecs_mod,
                "open_h264_sdp_access_unit_source",
                slow_sdp,
            )
            view = views_mod.MiniAppCameraWebCodecsView(controller)
            await view.get(_mse_request(controller, token), "camera.comelit_entrance")

    asyncio.run(run_viewer())

    assert coordinator.attached_session.status()["leases"] == {"camera_view": 1}
    assert coordinator.attached_transport.stop_calls == 0

    async def final_close():
        await coordinator.attached_session.async_release(reason="camera_view")

    asyncio.run(final_close())
    assert coordinator.attached_session.status()["leases"] == {}
    assert coordinator.attached_transport.stop_calls == 1


def test_attached_webcodecs_source_failure_and_second_viewer_use_bounded_hls_fallback_errors(monkeypatch):
    controller, hass = _controller(surveillance_label="Outside")
    _install_webcodecs_entrance_runtime(hass)
    coordinator = _install_attached_ring_coordinator(hass)
    token, _session = controller.sessions.create(424242, 12345678)

    async def activate_ring():
        await coordinator.attached_session.async_acquire(
            panel="entrance",
            reason="camera_view",
        )

    asyncio.run(activate_ring())

    async def failing_sdp(_source):
        raise webcodecs_mod.WebCodecsSourceError("source_open_failed")

    monkeypatch.setattr(
        views_mod.webcodecs_mod,
        "open_h264_sdp_access_unit_source",
        failing_sdp,
    )
    view = views_mod.MiniAppCameraWebCodecsView(controller)
    with _MSEWebSocketPatch(
        monkeypatch,
        _FakeWSMessage(views_mod.WSMsgType.TEXT, '{"type":"webcodecs","value":"h264"}'),
        messages=("wait_forever",),
    ):
        asyncio.run(
            view.get(_mse_request(controller, token), "camera.comelit_entrance")
        )
    assert {"type": "error", "code": "attached_webcodecs_source_failed"} in _json_texts(
        _CaptureWebSocket.instances[-1]
    )

    registry = webcodecs_mod.WebCodecsSessionRegistry(max_sessions=1)
    monkeypatch.setattr(views_mod.webcodecs_mod, "SESSION_REGISTRY", registry)

    async def session_limited():
        lease = await registry.acquire("camera.comelit_entrance")
        try:
            with _MSEWebSocketPatch(
                monkeypatch,
                _FakeWSMessage(
                    views_mod.WSMsgType.TEXT,
                    '{"type":"webcodecs","value":"h264"}',
                ),
                messages=("wait_forever",),
            ):
                await view.get(
                    _mse_request(controller, token),
                    "camera.comelit_entrance",
                )
        finally:
            await lease.release()

    asyncio.run(session_limited())
    assert _json_texts(_CaptureWebSocket.instances[-1]) == [
        {"type": "error", "code": "attached_webcodecs_session_limit"}
    ]
    assert coordinator.attached_session.status()["leases"] == {"camera_view": 1}


def test_attached_webcodecs_transport_close_after_source_open_is_terminal_reason(monkeypatch):
    controller, hass = _controller(surveillance_label="Outside")
    _install_webcodecs_entrance_runtime(hass)
    coordinator = _install_attached_ring_coordinator(hass)
    token, _session = controller.sessions.create(424242, 12345678)

    async def closing_after_open(_source):
        class _ClosingSource(_AsyncUnitSource):
            async def __anext__(self):
                raise webcodecs_mod.WebCodecsSourceError("source_open_failed")

        return _ClosingSource([])

    async def activate_ring():
        await coordinator.attached_session.async_acquire(
            panel="entrance",
            reason="camera_view",
        )

    asyncio.run(activate_ring())
    monkeypatch.setattr(
        views_mod.webcodecs_mod,
        "open_h264_sdp_access_unit_source",
        closing_after_open,
    )
    view = views_mod.MiniAppCameraWebCodecsView(controller)

    with _MSEWebSocketPatch(
        monkeypatch,
        _FakeWSMessage(views_mod.WSMsgType.TEXT, '{"type":"webcodecs","value":"h264"}'),
        messages=("wait_forever",),
    ):
        asyncio.run(
            view.get(_mse_request(controller, token), "camera.comelit_entrance")
        )

    texts = _json_texts(_CaptureWebSocket.instances[-1])
    assert texts[0]["type"] == "intercom_media_ready"
    assert isinstance(texts[0]["server_elapsed_ms"], int)
    assert texts[1]["type"] == "source_open"
    assert isinstance(texts[1]["server_elapsed_ms"], int)
    assert texts[2] == {
        "type": "error",
        "code": "attached_webcodecs_transport_closed",
    }
    assert coordinator.attached_session.status()["leases"] == {"camera_view": 1}


def test_webcodecs_entrance_park_holds_transport_and_reuses_without_restart():
    controller, hass = _controller(surveillance_label="Outside")
    manager, transport = _install_webcodecs_entrance_runtime(hass)

    async def run():
        first = await controller.acquire_webcodecs_entrance(
            controller.get_webcodecs_camera_target("camera.comelit_entrance")
        )
        assert manager.start_count == 1
        assert manager.leases == {"miniapp_webcodecs": 1}

        parked = await controller.async_park_webcodecs_entrance()
        assert parked == {"parked": True, "timeout_seconds": 60}
        assert manager.leases == {
            "miniapp_webcodecs": 1,
            "miniapp_webcodecs_park": 1,
        }

        await first.release()
        assert manager.phase == "active"
        assert manager.active is True
        assert transport.active is True
        assert manager.leases == {"miniapp_webcodecs_park": 1}

        second = await controller.acquire_webcodecs_entrance(
            controller.get_webcodecs_camera_target("camera.comelit_entrance")
        )
        assert manager.start_count == 1
        assert manager.phase == "active"
        assert manager.leases == {"miniapp_webcodecs": 1}
        assert "miniapp_webcodecs_park" in manager.release_calls

        await second.release()
        assert manager.phase == "inactive"
        assert manager.active is False
        assert transport.active is False

    asyncio.run(run())


def test_webcodecs_entrance_park_expires_after_60_seconds(monkeypatch):
    controller, hass = _controller(surveillance_label="Outside")
    manager, transport = _install_webcodecs_entrance_runtime(hass)
    monkeypatch.setattr(controller_mod, "_WEBCODECS_ENTRANCE_PARK_SECONDS", 0.0)

    async def run():
        lease = await controller.acquire_webcodecs_entrance(
            controller.get_webcodecs_camera_target("camera.comelit_entrance")
        )
        parked = await controller.async_park_webcodecs_entrance()
        assert parked == {"parked": True, "timeout_seconds": 0}
        await lease.release()
        assert manager.phase == "active"
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert manager.phase == "inactive"
        assert manager.active is False
        assert transport.active is False
        assert "miniapp_webcodecs_park" in manager.release_calls

    asyncio.run(run())


def test_webcodecs_entrance_client_close_releases_manager_immediately(monkeypatch):
    controller, hass = _controller(surveillance_label="Outside")
    manager, _transport = _install_webcodecs_entrance_runtime(hass)
    token, _session = controller.sessions.create(424242, 12345678)

    async def slow_sdp(_source):
        class _SlowSource(_AsyncUnitSource):
            async def __anext__(self):
                await asyncio.sleep(10)
                raise StopAsyncIteration

        return _SlowSource([])

    monkeypatch.setattr(
        views_mod.webcodecs_mod,
        "open_h264_sdp_access_unit_source",
        slow_sdp,
    )
    view = views_mod.MiniAppCameraWebCodecsView(controller)

    with _MSEWebSocketPatch(
        monkeypatch,
        _FakeWSMessage(views_mod.WSMsgType.TEXT, '{"type":"webcodecs","value":"h264"}'),
        messages=(_FakeWSMessage(views_mod.WSMsgType.CLOSE),),
    ):
        asyncio.run(
            view.get(_mse_request(controller, token), "camera.comelit_entrance")
        )

    assert manager.acquire_calls == [("entrance", "miniapp_webcodecs")]
    assert manager.release_calls == ["miniapp_webcodecs"]
    assert manager.phase == "inactive"
    assert manager.active is False


def test_webcodecs_view_happy_path_secret_free_logs_and_messages(monkeypatch, caplog):
    fixture_url = "rtsp://" + "alpha" + ":" + "bravo" + "@example.invalid/live"
    controller, hass = _controller(surveillance_label="Outside")
    token, _session = controller.sessions.create(424242, 12345678)
    hass.cameras["camera.driveway"] = FakeCamera(set(), fixture_url)
    monkeypatch.setattr(
        views_mod.webcodecs_mod,
        "open_h264_access_unit_source",
        _single_webcodecs_source,
    )
    view = views_mod.MiniAppCameraWebCodecsView(controller)

    with caplog.at_level(logging.INFO, logger="custom_components.comelit.miniapp.views"):
        with _MSEWebSocketPatch(
            monkeypatch,
            _FakeWSMessage(views_mod.WSMsgType.TEXT, '{"type":"webcodecs","value":"h264"}'),
            messages=("wait_forever",),
        ):
            asyncio.run(view.get(_mse_request(controller, token), "camera.driveway"))

    websocket = _CaptureWebSocket.instances[0]
    texts = _json_texts(websocket)
    assert texts[0]["type"] == "source_open"
    assert isinstance(texts[0]["server_elapsed_ms"], int)
    assert texts[1]["type"] == "source_packet"
    assert isinstance(texts[1]["server_elapsed_ms"], int)
    assert texts[2] == {
        "type": "hello",
        "protocol": 2,
        "entity_id": "camera.driveway",
        "codec": "avc1.640029",
        "max_unit_bytes": webcodecs_mod.WEBCODECS_MAX_UNIT_BYTES,
        "session_max_seconds": webcodecs_mod.WEBCODECS_MAX_SESSION_SECONDS,
        "zero_transcode": True,
        "source_kind": "ordinary_rtsp",
        "comelit_entrance_open": False,
        "comelit_media_started": False,
    }
    assert texts[-1] == {"type": "eos", "reason": "source_eof"}
    frame = webcodecs_mod.decode_webcodecs_frame(websocket.binaries[0])
    assert frame.sequence == 1
    assert frame.keyframe is True
    assert frame.pts_valid is True
    assert frame.source_elapsed_us == 0
    assert frame.send_elapsed_us == 0
    compared = [
        *websocket.texts,
        *[record.getMessage() for record in caplog.records],
    ]
    _assert_no_fixture_secret(compared)


def test_webcodecs_non_rtsp_unit_too_large_duration_and_source_failure(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="custom_components.comelit.miniapp.views")
    controller, hass = _controller(surveillance_label="Outside")
    token, session = controller.sessions.create(424242, 12345678)
    view = views_mod.MiniAppCameraWebCodecsView(controller)

    hass.cameras["camera.driveway"] = FakeCamera(set(), "http://example.invalid/live")
    with _MSEWebSocketPatch(
        monkeypatch,
        _FakeWSMessage(views_mod.WSMsgType.TEXT, '{"type":"webcodecs","value":"h264"}'),
        messages=("wait_forever",),
    ):
        asyncio.run(view.get(_mse_request(controller, token), "camera.driveway"))
    assert _json_texts(_CaptureWebSocket.instances[-1]) == [
        {"type": "error", "code": "source_not_h264_rtsp"}
    ]
    assert any(
        "COMELIT_MINIAPP_WEBCODECS_SUMMARY" in record.getMessage()
        and "reason=source_not_h264_rtsp" in record.getMessage()
        for record in caplog.records
    )
    caplog.clear()

    async def too_large(_source):
        return _AsyncUnitSource(
            [
                webcodecs_mod.H264AccessUnit(
                    payload=b"x" * (webcodecs_mod.WEBCODECS_MAX_UNIT_BYTES + 1),
                    keyframe=True,
                    media_pts_us=1,
                    codec="avc1.640029",
                )
            ]
        )

    hass.cameras["camera.driveway"] = FakeCamera(set(), "rtsp://192.0.2.10/live")
    monkeypatch.setattr(
        views_mod.webcodecs_mod,
        "open_h264_access_unit_source",
        too_large,
    )
    with _MSEWebSocketPatch(
        monkeypatch,
        _FakeWSMessage(views_mod.WSMsgType.TEXT, '{"type":"webcodecs","value":"h264"}'),
        messages=("wait_forever",),
    ):
        asyncio.run(view.get(_mse_request(controller, token), "camera.driveway"))
    too_large_texts = _json_texts(_CaptureWebSocket.instances[-1])
    assert too_large_texts[0]["type"] == "source_open"
    assert too_large_texts[1]["type"] == "source_packet"
    assert too_large_texts[-1] == {"type": "error", "code": "unit_too_large"}
    assert any(
        "COMELIT_MINIAPP_WEBCODECS_SUMMARY" in record.getMessage()
        and "reason=unit_too_large" in record.getMessage()
        for record in caplog.records
    )
    caplog.clear()

    async def failing(_source):
        raise webcodecs_mod.WebCodecsSourceError("source_open_failed")

    monkeypatch.setattr(
        views_mod.webcodecs_mod,
        "open_h264_access_unit_source",
        failing,
    )
    with _MSEWebSocketPatch(
        monkeypatch,
        _FakeWSMessage(views_mod.WSMsgType.TEXT, '{"type":"webcodecs","value":"h264"}'),
        messages=("wait_forever",),
    ):
        asyncio.run(view.get(_mse_request(controller, token), "camera.driveway"))
    assert _json_texts(_CaptureWebSocket.instances[-1]) == [
        {"type": "error", "code": "source_open_failed"}
    ]
    assert any(
        "COMELIT_MINIAPP_WEBCODECS_SUMMARY" in record.getMessage()
        and "reason=source_open_failed" in record.getMessage()
        for record in caplog.records
    )
    caplog.clear()

    async def slow_after_one(_source):
        class _SlowSource(_AsyncUnitSource):
            async def __anext__(self):
                if self.units:
                    return self.units.pop(0)
                await asyncio.sleep(1)
                raise StopAsyncIteration

        return _SlowSource([unit async for unit in _single_webcodecs_unit(_source)])

    session.expires_at = int(time.time()) + 60
    monkeypatch.setattr(views_mod.webcodecs_mod, "WEBCODECS_MAX_SESSION_SECONDS", 0.01)
    monkeypatch.setattr(
        views_mod.webcodecs_mod,
        "open_h264_access_unit_source",
        slow_after_one,
    )
    with _MSEWebSocketPatch(
        monkeypatch,
        _FakeWSMessage(views_mod.WSMsgType.TEXT, '{"type":"webcodecs","value":"h264"}'),
        messages=("wait_forever",),
    ):
        asyncio.run(view.get(_mse_request(controller, token), "camera.driveway"))
    assert _json_texts(_CaptureWebSocket.instances[-1])[-1] == {
        "type": "eos",
        "reason": "duration_limit",
    }


def test_webcodecs_session_limit_and_backlog_cleanup(monkeypatch):
    controller, hass = _controller(surveillance_label="Outside")
    token, _session = controller.sessions.create(424242, 12345678)
    hass.cameras["camera.driveway"] = FakeCamera(set(), "rtsp://192.0.2.10/live")
    registry = webcodecs_mod.WebCodecsSessionRegistry(max_sessions=1)
    monkeypatch.setattr(views_mod.webcodecs_mod, "SESSION_REGISTRY", registry)
    view = views_mod.MiniAppCameraWebCodecsView(controller)

    async def session_limited():
        lease = await registry.acquire("camera.driveway")
        try:
            with _MSEWebSocketPatch(
                monkeypatch,
                _FakeWSMessage(views_mod.WSMsgType.TEXT, '{"type":"webcodecs","value":"h264"}'),
                messages=("wait_forever",),
            ):
                await view.get(_mse_request(controller, token), "camera.driveway")
        finally:
            await lease.release()

    asyncio.run(session_limited())
    assert _json_texts(_CaptureWebSocket.instances[-1]) == [
        {"type": "error", "code": "session_limit"}
    ]

    async def many_units(_source):
        return _AsyncUnitSource(
            [
                webcodecs_mod.H264AccessUnit(
                    payload=b"\x00\x00\x00\x01\x67\x64\x00\x29"
                    if index == 0
                    else b"\x00\x00\x00\x01\x41\x9a",
                    keyframe=index == 0,
                    media_pts_us=index * 33333,
                    codec="avc1.640029",
                )
                for index in range(webcodecs_mod.WEBCODECS_MAX_QUEUE_UNITS + 4)
            ]
        )

    monkeypatch.setattr(
        views_mod.webcodecs_mod,
        "open_h264_access_unit_source",
        many_units,
    )
    with _MSEWebSocketPatch(
        monkeypatch,
        _FakeWSMessage(views_mod.WSMsgType.TEXT, '{"type":"webcodecs","value":"h264"}'),
        messages=("wait_forever",),
    ):
        _CaptureWebSocket.send_delay = 0.02
        asyncio.run(view.get(_mse_request(controller, token), "camera.driveway"))
    assert {"type": "error", "code": "backlog_exceeded"} in _json_texts(
        _CaptureWebSocket.instances[-1]
    )
    assert registry.active_count() == 0


def test_webcodecs_send_connection_error_keeps_unproven_peer_reason(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="custom_components.comelit.miniapp.views")
    controller, hass = _controller(surveillance_label="Outside")
    token, _session = controller.sessions.create(424242, 12345678)
    hass.cameras["camera.driveway"] = FakeCamera(set(), "rtsp://192.0.2.10/live")
    monkeypatch.setattr(
        views_mod.webcodecs_mod,
        "open_h264_access_unit_source",
        _single_webcodecs_source,
    )
    view = views_mod.MiniAppCameraWebCodecsView(controller)

    class _ClosingWebSocket(_CaptureWebSocket):
        async def send_bytes(self, payload):
            raise ConnectionResetError("closed")

    with _MSEWebSocketPatch(
        monkeypatch,
        _FakeWSMessage(views_mod.WSMsgType.TEXT, '{"type":"webcodecs","value":"h264"}'),
        messages=("wait_forever",),
    ):
        monkeypatch.setattr(views_mod.web, "WebSocketResponse", _ClosingWebSocket)
        asyncio.run(view.get(_mse_request(controller, token), "camera.driveway"))

    websocket = _ClosingWebSocket.instances[-1]
    texts = _json_texts(websocket)
    assert texts[0]["type"] == "source_open"
    assert texts[1]["type"] == "source_packet"
    assert texts[2] == {
        "type": "hello",
        "protocol": 2,
        "entity_id": "camera.driveway",
        "codec": "avc1.640029",
        "max_unit_bytes": webcodecs_mod.WEBCODECS_MAX_UNIT_BYTES,
        "session_max_seconds": webcodecs_mod.WEBCODECS_MAX_SESSION_SECONDS,
        "zero_transcode": True,
        "source_kind": "ordinary_rtsp",
        "comelit_entrance_open": False,
        "comelit_media_started": False,
    }
    assert websocket.binaries == []
    summaries = [
        record.getMessage() for record in caplog.records
        if "COMELIT_MINIAPP_WEBCODECS_SUMMARY" in record.getMessage()
    ]
    assert len(summaries) == 1
    assert "reason=cancelled" in summaries[0]
    assert "reason=client_close" not in summaries[0]


def test_h264_sdp_access_unit_source_uses_local_rtp_whitelist(monkeypatch):
    calls = []

    class _CodecContext:
        name = "h264"
        extradata = None

    class _Stream:
        type = "video"
        codec_context = _CodecContext()

    class _Container:
        streams = [_Stream()]

        def demux(self, _stream):
            return iter(())

        def close(self):
            pass

    def fake_open(source, **kwargs):
        calls.append((source, kwargs))
        return _Container()

    monkeypatch.setitem(
        sys.modules,
        "av",
        types.SimpleNamespace(open=fake_open),
    )

    async def immediate_to_thread(func, /, *args, **kwargs):
        return func(*args, **kwargs)

    monkeypatch.setattr(webcodecs_mod.asyncio, "to_thread", immediate_to_thread)

    async def run():
        source = await webcodecs_mod.open_h264_sdp_access_unit_source(
            "/run/comelit-media/local-rtp.sdp"
        )
        await source.aclose()

    asyncio.run(run())
    assert len(calls) == 1
    source_path, kwargs = calls[0]
    assert source_path == "/run/comelit-media/local-rtp.sdp"
    assert kwargs["mode"] == "r"
    assert kwargs["format"] == "sdp"
    assert kwargs["timeout"] == 5.0
    options = kwargs["options"]
    # Local-only protocol whitelist stays a hard requirement: no http/rtsp/remote file access.
    assert options["protocol_whitelist"] == "file,udp,rtp"
    # PR281: the attached SDP source is a paced live RTP stream, so stream detection is
    # bounded explicitly instead of using ffmpeg's ~5 s defaults.
    assert options["analyzeduration"] == "100000"
    assert options["probesize"] == "32768"
    assert set(options) == {"protocol_whitelist", "analyzeduration", "probesize"}


def _rtp_packet(sequence: int, timestamp: int, payload: bytes, *, payload_type=99):
    header = bytearray(12)
    header[0] = 0x80
    header[1] = payload_type & 0x7F
    struct.pack_into("!H", header, 2, sequence)
    struct.pack_into("!I", header, 4, timestamp)
    struct.pack_into("!I", header, 8, 0x12345678)
    return bytes(header) + payload


def _rtp_sequence(packet: bytes) -> int:
    return struct.unpack_from("!H", packet, 2)[0]


class _FakeDatagramTransport:
    def __init__(self, *, fail: bool = False):
        self.fail = fail
        self.packets: list[bytes] = []

    def sendto(self, packet):
        if self.fail:
            raise OSError("closed")
        self.packets.append(packet)


def test_h264_recovery_rtp_fanout_rewrites_once_and_sends_identical_packets():
    h264_mod = _h264_recovery_mod()
    ha_sink = _FakeDatagramTransport()
    miniapp_sink = _FakeDatagramTransport()
    rewriter = h264_mod.H264RecoveryRewriter()
    protocol = h264_mod.RecoveryRtpShimProtocol(
        rewriter,
        (ha_sink, miniapp_sink),
    )

    protocol.datagram_received(_rtp_packet(10, 90000, b"\x67\x64"), ("127.0.0.1", 1))
    protocol.datagram_received(_rtp_packet(11, 90000, b"\x68\xee"), ("127.0.0.1", 1))
    protocol.datagram_received(_rtp_packet(12, 90000, b"\x41\xb8"), ("127.0.0.1", 1))

    assert rewriter.input_packets == 3
    assert rewriter.injected_count == 1
    assert rewriter.output_packets == 4
    assert ha_sink.packets == miniapp_sink.packets
    assert [_rtp_sequence(packet) for packet in ha_sink.packets] == [10, 11, 12, 13]
    assert len(ha_sink.packets) == 4


def test_h264_recovery_rtp_fanout_miniapp_sink_failure_keeps_ha_sink_alive():
    h264_mod = _h264_recovery_mod()
    ha_sink = _FakeDatagramTransport()
    failed_miniapp_sink = _FakeDatagramTransport(fail=True)
    protocol = h264_mod.RecoveryRtpShimProtocol(
        h264_mod.H264RecoveryRewriter(),
        (failed_miniapp_sink, ha_sink),
    )
    packet = _rtp_packet(20, 180000, b"not-h264", payload_type=98)

    protocol.datagram_received(packet, ("127.0.0.1", 1))

    assert ha_sink.packets == [packet]
    assert failed_miniapp_sink.packets == []
    assert protocol.last_error == "fanout_send_exception"


def test_webcodecs_entrance_busy_fails_before_second_media_acquire():
    controller, hass = _controller(surveillance_label="Outside")
    manager, _transport = _install_webcodecs_entrance_runtime(hass)
    manager.phase = "active"
    manager.active = True
    target = controller.get_webcodecs_camera_target("camera.comelit_entrance")

    with pytest.raises(controller_mod.MiniAppOperationError, match="intercom_media_busy"):
        asyncio.run(controller.acquire_webcodecs_entrance(target))

    assert manager.acquire_calls == []


def test_h264_access_unit_source_closes_container_once_on_cancel(monkeypatch):
    close_count = 0

    class _Packet:
        pts = 1
        time_base = 1 / 90000
        is_keyframe = True

        def __bytes__(self):
            return b"\x00\x00\x00\x01\x67\x64\x00\x29\x00\x00\x00\x01\x65\x88"

    class _CodecContext:
        name = "h264"
        extradata = None

    class _Stream:
        type = "video"
        codec_context = _CodecContext()

    class _Container:
        streams = [_Stream()]

        def demux(self, _stream):
            return iter([_Packet(), _Packet()])

        def close(self):
            nonlocal close_count
            close_count += 1

    monkeypatch.setitem(
        sys.modules,
        "av",
        types.SimpleNamespace(open=lambda *args, **kwargs: _Container()),
    )

    async def immediate_to_thread(func, /, *args, **kwargs):
        return func(*args, **kwargs)

    monkeypatch.setattr(webcodecs_mod.asyncio, "to_thread", immediate_to_thread)

    async def run():
        started = asyncio.Event()

        async def consume():
            source = await webcodecs_mod.open_h264_access_unit_source(
                "rtsp://192.0.2.10/live"
            )
            try:
                await source.__anext__()
                started.set()
                await asyncio.sleep(10)
            finally:
                await source.aclose()

        task = asyncio.create_task(consume())
        deadline = asyncio.get_running_loop().time() + 10
        while not started.is_set():
            if task.done():
                task.result()
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                raise TimeoutError("source did not yield first unit")
            await asyncio.sleep(min(0.05, remaining))
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())
    assert close_count == 1


def test_webcodecs_zero_transcode_and_no_forbidden_media_paths_static():
    backend = _read_file("custom_components/comelit/miniapp/webcodecs.py")
    frontend = _read_file("custom_components/comelit/frontend/miniapp/webcodecs.js")
    view_slice = _read_file("custom_components/comelit/miniapp/views.py").split(
        "class MiniAppCameraWebCodecsView", 1
    )[1].split("class MiniAppCameraDiagnosticsView", 1)[0]

    forbidden_backend = ("decode(", "libx264", "scale=", "async_request_stream", "HLS_PROVIDER")
    for token in forbidden_backend:
        assert token not in backend
        assert token not in view_slice
    assert "container.demux(video_stream)" in backend
    assert "import av" in backend

    forbidden_frontend = (
        "MediaSource",
        "Hls",
        "RTCPeerConnection",
        "/mse",
        "/webrtc",
        "button.press",
        "async_press_door",
    )
    for token in forbidden_frontend:
        assert token not in frontend


class _FakeContent:
    def __init__(self, body: bytes):
        self._body = body

    async def read(self, _size: int = -1):
        body = self._body
        self._body = b""
        return body


class _FakeRequest:
    def __init__(
        self,
        body: dict | bytes,
        *,
        token: str = "",
        marker: bool = True,
    ):
        self.cookies = {views_mod.COOKIE_NAME: token} if token else {}
        self.headers = {views_mod.MINIAPP_MARKER_HEADER: "1"} if marker else {}
        raw = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
        self.content = _FakeContent(raw)


class _FakeWSMessage:
    def __init__(self, message_type, data=None):
        self.type = message_type
        self.data = data


class _CaptureWebSocket:
    instances: list["_CaptureWebSocket"] = []
    next_first = _FakeWSMessage("close")
    next_messages: list[object] = []
    send_delay = 0.0

    def __init__(self, *args, **kwargs):
        self.closed = False
        self.prepared = False
        self.texts: list[str] = []
        self.binaries: list[bytes] = []
        self.close_count = 0
        self.first = self.__class__.next_first
        self.messages = list(self.__class__.next_messages)
        self.__class__.instances.append(self)

    async def prepare(self, request):
        self.prepared = True

    async def receive(self, timeout=None):
        return self.first

    async def send_json(self, payload):
        self.texts.append(json.dumps(payload, separators=(",", ":")))

    async def send_bytes(self, payload):
        if self.__class__.send_delay:
            await asyncio.sleep(self.__class__.send_delay)
        self.binaries.append(bytes(payload))

    async def close(self):
        self.closed = True
        self.close_count += 1

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self.messages:
            raise StopAsyncIteration
        message = self.messages.pop(0)
        if isinstance(message, tuple) and message[0] == "sleep":
            await asyncio.sleep(message[1])
            return await self.__anext__()
        if message == "wait_forever":
            while not self.closed:
                await asyncio.sleep(0.01)
            raise StopAsyncIteration
        return message


class _FakeUpstreamWebSocket:
    def __init__(self, messages=None):
        self.closed = False
        self.messages = list(messages or [])
        self.sent_json: list[dict] = []
        self.close_count = 0

    async def send_json(self, payload):
        self.sent_json.append(payload)

    async def close(self):
        self.closed = True
        self.close_count += 1

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self.messages:
            raise StopAsyncIteration
        message = self.messages.pop(0)
        if isinstance(message, tuple) and message[0] == "sleep":
            await asyncio.sleep(message[1])
            return await self.__anext__()
        return message


class _MSEWebSocketPatch:
    def __init__(self, monkeypatch, first, messages=()):
        self.monkeypatch = monkeypatch
        self.first = first
        self.messages = list(messages)

    def __enter__(self):
        _CaptureWebSocket.instances = []
        _CaptureWebSocket.next_first = self.first
        _CaptureWebSocket.next_messages = self.messages
        _CaptureWebSocket.send_delay = 0.0
        self.monkeypatch.setattr(views_mod.web, "WebSocketResponse", _CaptureWebSocket)
        return _CaptureWebSocket

    def __exit__(self, exc_type, exc, tb):
        return False


class _FakeGo2RTCWithUpstream:
    def __init__(self, upstream: _FakeUpstreamWebSocket | None = None):
        self.registers: list[tuple[str, str]] = []
        self.unregisters: list[str] = []
        self.upstream = upstream or _FakeUpstreamWebSocket()
        self.opened: list[str] = []

    async def register_stream(self, internal_name: str, sources: list[str]):
        self.registers.append((internal_name, list(sources)))

    async def unregister_stream(self, internal_name: str):
        self.unregisters.append(internal_name)

    async def open_mse_ws(self, internal_name: str):
        self.opened.append(internal_name)
        return self.upstream


def _mse_request(controller, token: str):
    return _FakeRequest({}, token=token, marker=True)


def _json_texts(websocket: _CaptureWebSocket):
    return [json.loads(text) for text in websocket.texts]


async def _wait_for(predicate, *, ticks: int = 20):
    for _ in range(ticks):
        value = predicate()
        if value:
            return value
        await asyncio.sleep(0)
    raise AssertionError("condition was not reached")


def test_diagnostics_endpoint_requires_session():
    controller, _hass = _controller(surveillance_label="Outside")
    view = views_mod.MiniAppCameraDiagnosticsView(controller)

    with pytest.raises(Exception) as exc:
        asyncio.run(
            view.post(
                _FakeRequest({"event": "config"}, token="", marker=True),
                "camera.driveway",
            )
        )

    assert exc.value.status == 403


def test_diagnostics_endpoint_rejects_unknown_entity():
    controller, _hass = _controller(surveillance_label="Outside")
    token, _session = controller.sessions.create(424242, 12345678)
    view = views_mod.MiniAppCameraDiagnosticsView(controller)

    with pytest.raises(Exception) as exc:
        asyncio.run(
            view.post(
                _FakeRequest({"event": "config"}, token=token),
                "camera.unlisted",
            )
        )

    assert exc.value.status == 404


def test_diagnostics_endpoint_invalid_payload_returns_fixed_error_without_echo():
    controller, _hass = _controller(surveillance_label="Outside")
    token, _session = controller.sessions.create(424242, 12345678)
    view = views_mod.MiniAppCameraDiagnosticsView(controller)

    response = asyncio.run(
        view.post(
            _FakeRequest(
                {"event": "rtp", "extra": "https://secret.invalid"},
                token=token,
            ),
            "camera.driveway",
        )
    )

    assert response.status == 400
    assert json.loads(response.text) == {"error": "invalid_diagnostics_event"}
    assert "secret" not in response.text


def test_diagnostics_endpoint_logs_one_closed_line(caplog):
    controller, _hass = _controller(surveillance_label="Outside")
    token, _session = controller.sessions.create(424242, 12345678)
    view = views_mod.MiniAppCameraDiagnosticsView(controller)

    with caplog.at_level(logging.INFO, logger="custom_components.comelit.miniapp.views"):
        response = asyncio.run(
            view.post(
                _FakeRequest(
                    {
                        "event": "fallback",
                        "elapsed_ms": 5000,
                        "stage_ms": 1000,
                        "reason": "stats_deadline_checking",
                        "counters": {"bytes_received": 0},
                    },
                    token=token,
                ),
                "camera.driveway",
            )
        )

    assert response.status == 200
    assert json.loads(response.text) == {"ok": True}
    records = [
        record.message
        for record in caplog.records
        if record.message.startswith("COMELIT_MINIAPP_DIAG ")
    ]
    assert records == [
        "COMELIT_MINIAPP_DIAG entity=camera.driveway event=fallback "
        "elapsed_ms=5000 stage_ms=1000 state=- reason=stats_deadline_checking "
        "counters=bytes_received=0"
    ]


def test_diagnostics_endpoint_rate_limits_per_session_entity_without_echo():
    controller, _hass = _controller(surveillance_label="Outside")
    token, _session = controller.sessions.create(424242, 12345678)
    view = views_mod.MiniAppCameraDiagnosticsView(controller)

    for index in range(diagnostics_mod.MAX_EVENTS_PER_SESSION_ENTITY):
        response = asyncio.run(
            view.post(
                _FakeRequest(
                    {"event": "config", "elapsed_ms": index},
                    token=token,
                ),
                "camera.driveway",
            )
        )
        assert response.status == 200

    response = asyncio.run(
        view.post(
            _FakeRequest(
                {"event": "config", "elapsed_ms": 1, "extra": "secret"},
                token=token,
            ),
            "camera.driveway",
        )
    )

    assert response.status == 400
    assert json.loads(response.text) == {"error": "invalid_diagnostics_event"}
    assert "secret" not in response.text

    response = asyncio.run(
        view.post(
            _FakeRequest({"event": "config", "elapsed_ms": 1}, token=token),
            "camera.driveway",
        )
    )

    assert response.status == 429
    assert json.loads(response.text) == {"error": "diagnostics_rate_limited"}


def test_diagnostics_endpoint_rate_limit_does_not_cross_sessions():
    controller, _hass = _controller(surveillance_label="Outside")
    token, _session = controller.sessions.create(424242, 12345678)
    fresh_token, _fresh_session = controller.sessions.create(424242, 12345678)
    view = views_mod.MiniAppCameraDiagnosticsView(controller)

    for _index in range(diagnostics_mod.MAX_EVENTS_PER_SESSION_ENTITY):
        response = asyncio.run(
            view.post(
                _FakeRequest({"event": "config"}, token=token),
                "camera.driveway",
            )
        )
        assert response.status == 200

    response = asyncio.run(
        view.post(
            _FakeRequest({"event": "config"}, token=fresh_token),
            "camera.driveway",
        )
    )

    assert response.status == 200


def test_diagnostics_rate_limiter_store_stays_bounded_under_overflow():
    controller, _hass = _controller(surveillance_label="Outside")
    view = views_mod.MiniAppCameraDiagnosticsView(controller)

    for _index in range(diagnostics_mod.MAX_RATE_LIMIT_SESSIONS + 12):
        token, _session = controller.sessions.create(424242, 12345678)
        response = asyncio.run(
            view.post(
                _FakeRequest({"event": "config"}, token=token),
                "camera.driveway",
            )
        )
        assert response.status == 200

    assert view._rate_limiter.bucket_count <= diagnostics_mod.MAX_RATE_LIMIT_SESSIONS


def test_entrance_hls_uses_attached_resource_without_ha_camera_request(monkeypatch):
    controller, hass = _controller(surveillance_label="Outside")
    coordinator = _install_attached_ring_coordinator(hass, inbound_call=True)
    manager, _transport = _install_webcodecs_entrance_runtime(hass)
    token, session = controller.sessions.create(424242, 12345678)
    manager.phase = "stopping"
    manager.active = False
    manager.status = lambda: {
        "phase": manager.phase,
        "leases": {},
    }
    stream_phases = []

    async def fake_request_stream(_hass, entity_id, provider):
        stream_phases.append((manager.phase, entity_id, provider))
        return "/api/hls/abc123/master_playlist.m3u8"

    monkeypatch.setattr(controller_mod, "async_request_stream", fake_request_stream)

    async def run():
        await controller.async_attached_viewer_event(
            token,
            session,
            action="open",
            viewer_id="viewer_hls2",
        )
        result = await controller.async_create_camera_media(
            token,
            session,
            "camera.comelit_entrance",
        )
        return result

    result = asyncio.run(run())
    assert stream_phases == []
    assert result.startswith("/api/comelit/miniapp/media/")
    assert coordinator.attached_session.status()["leases"] == {
        "camera_view": 1,
        "miniapp_attached_view": 1,
    }
    asyncio.run(controller.async_close_attached_viewers_for_shutdown())


def test_entrance_hls_fails_closed_without_attached_resource(monkeypatch):
    controller, hass = _controller(surveillance_label="Outside")
    manager, _transport = _install_webcodecs_entrance_runtime(hass)
    token, session = controller.sessions.create(424242, 12345678)
    manager.phase = "error"
    manager.active = False
    manager.status = lambda: {
        "phase": manager.phase,
        "leases": {},
    }
    stream_calls = []

    async def fake_request_stream(*args, **kwargs):
        stream_calls.append((args, kwargs))
        return "/api/hls/abc123/master_playlist.m3u8"

    monkeypatch.setattr(controller_mod, "async_request_stream", fake_request_stream)

    with pytest.raises(
        controller_mod.MiniAppOperationError,
        match="attached_media_not_active",
    ):
        asyncio.run(
            controller.async_create_camera_media(
                token,
                session,
                "camera.comelit_entrance",
            )
        )

    assert stream_calls == []


def test_webcodecs_entrance_reopen_waits_for_previous_cleanup(monkeypatch):
    controller, hass = _controller(surveillance_label="Outside")
    manager, _transport = _install_webcodecs_entrance_runtime(hass)
    manager.phase = "stopping"
    manager.active = False
    manager.status = lambda: {
        "phase": manager.phase,
        "leases": {},
    }
    acquire_phases = []
    original_acquire = manager.async_acquire

    async def guarded_acquire(*, panel, reason):
        acquire_phases.append(manager.phase)
        return await original_acquire(panel=panel, reason=reason)

    manager.async_acquire = guarded_acquire

    async def run():
        async def finish_cleanup():
            await asyncio.sleep(0)
            manager.phase = "inactive"

        cleanup = asyncio.create_task(finish_cleanup())
        lease = await controller.acquire_webcodecs_entrance(
            controller.get_webcodecs_camera_target("camera.comelit_entrance")
        )
        await cleanup
        await lease.release()

    asyncio.run(run())
    assert acquire_phases == ["inactive"]
    assert manager.acquire_calls == [("entrance", "miniapp_webcodecs")]
    assert manager.release_calls == ["miniapp_webcodecs"]


class _FakeAttachedRingCoordinator:
    def __init__(self, *, requested: bool = True):
        self.requests: list[str] = []
        self.requested = requested
        self.active_event_id = "ring-1"

    async def async_request_stop(self, reason: str, *, event_id=None):
        if event_id is not None and event_id != self.active_event_id:
            return False
        self.requests.append(reason)
        return self.requested


def _install_attached_ring_coordinator(
    hass, *, requested: bool = True, inbound_call: bool = False
):
    coordinator = _FakeAttachedRingCoordinator(requested=requested)
    domain_data = hass.data.setdefault(controller_mod.DOMAIN, {})
    domain_data.setdefault(controller_mod.DATA_RING_MEDIA, {})["entry-1"] = coordinator
    attached_transport = _FakeAttachedTransport()
    attached_provider = _FakeAttachedStreamProvider()
    events: list[str] = []
    attached_transport.events = events
    attached_provider.events = events
    attached_session = _attached_media_mod().ComelitAttachedRingMediaSession(
        attached_transport
    )
    domain_data.setdefault(controller_mod.DATA_ATTACHED_MEDIA_SESSIONS, {})[
        "entry-1"
    ] = attached_session
    domain_data.setdefault(controller_mod.DATA_MINIAPP_ATTACHED_MEDIA_PROVIDERS, {})[
        "entry-1"
    ] = attached_provider
    coordinator.attached_session = attached_session
    coordinator.attached_provider = attached_provider
    coordinator.attached_transport = attached_transport
    if inbound_call:
        # Synthetic incoming call: the fixture must explicitly opt in.
        # This is an already-owned native attached channel, not a media
        # bootstrap performed by the Mini App viewer being tested.
        attached_transport.active = True
        attached_transport.local_sdp_ready = True
        attached_transport.miniapp_local_sdp_ready = True
        attached_session._panel = "entrance"
        attached_session._leases["camera_view"] = 1
    return coordinator


def test_attached_viewer_close_and_explicit_reopen_preserve_ring_owner():
    controller, hass = _controller(surveillance_label="Outside")
    coordinator = _install_attached_ring_coordinator(hass, inbound_call=True)
    token, session = controller.sessions.create(424242, 12345678)

    async def run():
        opened = await controller.async_attached_viewer_event(
            token,
            session,
            action="open",
            viewer_id="viewer_001",
        )
        assert opened["viewer_count"] == 1
        closed = await controller.async_attached_viewer_event(
            token,
            session,
            action="close",
            viewer_id="viewer_001",
        )
        assert closed["viewer_count"] == 0
        duplicate = await controller.async_attached_viewer_event(
            token,
            session,
            action="close",
            viewer_id="viewer_001",
        )
        assert duplicate["viewer_count"] == 0
        assert coordinator.attached_session.active
        assert coordinator.attached_transport.stop_calls == 0
        with pytest.raises(controller_mod.MiniAppOperationError, match="attached_viewer_not_open"):
            await controller.async_attached_viewer_event(
                token, session, action="heartbeat", viewer_id="viewer_001"
            )
        reopened = await controller.async_attached_viewer_event(
            token, session, action="open", viewer_id="viewer_002"
        )
        assert reopened["viewer_count"] == 1
        assert coordinator.attached_transport.stop_calls == 0
        await controller.async_attached_viewer_event(
            token, session, action="close", viewer_id="viewer_002"
        )
        assert controller._miniapp_attached_resource is None
        await controller.async_close_attached_viewers_for_shutdown()

    asyncio.run(run())
    assert coordinator.requests == []


def test_attached_viewer_expiry_releases_viewer_not_ring(monkeypatch):
    controller, hass = _controller(surveillance_label="Outside")
    coordinator = _install_attached_ring_coordinator(hass, inbound_call=True)
    token, session = controller.sessions.create(424242, 12345678)
    monkeypatch.setattr(controller_mod, "ATTACHED_VIEWER_LEASE_EXPIRY_SECONDS", 0)

    async def run():
        await controller.async_attached_viewer_event(
            token,
            session,
            action="open",
            viewer_id="viewer_002",
        )
        await asyncio.wait_for(_wait_for(lambda: not controller._attached_viewers and controller._miniapp_attached_resource is None), timeout=1)

    asyncio.run(run())
    assert coordinator.requests == []


@pytest.mark.parametrize("next_ring_during_cleanup", [False, True])
def test_attached_viewer_heartbeats_keep_lease_alive_until_close(
    monkeypatch, next_ring_during_cleanup
):
    controller, hass = _controller(surveillance_label="Outside")
    coordinator = _install_attached_ring_coordinator(hass, inbound_call=True)
    token, session = controller.sessions.create(424242, 12345678)
    monkeypatch.setattr(controller_mod, "ATTACHED_VIEWER_LEASE_EXPIRY_SECONDS", 100)

    async def run():
        await controller.async_attached_viewer_event(
            token,
            session,
            action="open",
            viewer_id="viewer_003",
        )
        await controller.async_attached_viewer_event(
            token,
            session,
            action="heartbeat",
            viewer_id="viewer_003",
        )
        await asyncio.sleep(0)
        assert coordinator.requests == []
        if next_ring_during_cleanup:
            provider = coordinator.attached_provider
            original_release = provider.async_release_consumer

            async def release_consumer(reason):
                await original_release(reason)
                coordinator.active_event_id = "ring-2"

            monkeypatch.setattr(provider, "async_release_consumer", release_consumer)
        await controller.async_attached_viewer_event(
            token,
            session,
            action="close",
            viewer_id="viewer_003",
        )

    asyncio.run(run())
    assert coordinator.requests == []


def test_attached_viewer_last_close_stopped_transport_deactivate_is_best_effort(
    caplog,
):
    controller, hass = _controller(surveillance_label="Outside")
    coordinator = _install_attached_ring_coordinator(hass, inbound_call=True)
    token, session = controller.sessions.create(424242, 12345678)
    original_release = coordinator.attached_session.async_release

    async def stopped_release(*, reason):
        result = await original_release(reason=reason)
        coordinator.attached_session._transport.active = False
        return result

    coordinator.attached_session.async_release = stopped_release

    async def run():
        await controller.async_attached_viewer_event(
            token, session, action="open", viewer_id="viewer_stopped1"
        )
        with caplog.at_level(
            logging.WARNING,
            logger="custom_components.comelit.miniapp.controller",
        ):
            await controller.async_attached_viewer_event(
                token, session, action="close", viewer_id="viewer_stopped1"
            )

    asyncio.run(run())

    assert coordinator.requests == []
    assert (
        coordinator.attached_session._transport.deactivate_miniapp_output_calls
        == 1
    )
    assert not [
        record
        for record in caplog.records
        if record.levelno >= logging.ERROR
        and "Mini App attached" in record.getMessage()
        and "deactivate" in record.getMessage()
    ]


def test_attached_viewer_two_viewers_release_last_only():
    controller, hass = _controller(surveillance_label="Outside")
    coordinator = _install_attached_ring_coordinator(hass, inbound_call=True)
    token, session = controller.sessions.create(424242, 12345678)

    async def run():
        await controller.async_attached_viewer_event(
            token, session, action="open", viewer_id="viewer_a1"
        )
        await controller.async_attached_viewer_event(
            token, session, action="open", viewer_id="viewer_b2"
        )
        await controller.async_attached_viewer_event(
            token, session, action="close", viewer_id="viewer_a1"
        )
        assert coordinator.requests == []
        await controller.async_attached_viewer_event(
            token, session, action="close", viewer_id="viewer_b2"
        )

    asyncio.run(run())
    assert coordinator.requests == []


def test_attached_viewer_http_view_does_not_bypass_coordinator():
    views_source = _read_file("custom_components/comelit/miniapp/views.py")
    view_slice = views_source.split("class MiniAppAttachedViewerView", 1)[1].split(
        "class MiniAppCameraStreamView", 1
    )[0]
    assert "async_force_stop" not in view_slice
    assert "async_stop_attached_media" not in view_slice
    assert "async_request_stop" not in view_slice


def test_attached_viewer_endpoint_uses_session_and_is_idempotent():
    controller, hass = _controller(surveillance_label="Outside")
    coordinator = _install_attached_ring_coordinator(hass, inbound_call=True)
    token, _session = controller.sessions.create(424242, 12345678)
    view = views_mod.MiniAppAttachedViewerView(controller)

    async def run():
        response = await view.post(
            _FakeRequest(
                {"action": "open", "viewer_id": "viewer_http1"},
                token=token,
            )
        )
        assert response.status == 200
        response = await view.post(
            _FakeRequest(
                {"action": "close", "viewer_id": "viewer_http1"},
                token=token,
            )
        )
        assert response.status == 200
        response = await view.post(
            _FakeRequest(
                {"action": "close", "viewer_id": "viewer_http1"},
                token=token,
            )
        )
        assert response.status == 200

    asyncio.run(run())
    assert coordinator.requests == []


def test_attached_viewer_cleanup_never_invokes_door_gate_or_retry(monkeypatch):
    controller, hass = _controller(surveillance_label="Outside")
    coordinator = _install_attached_ring_coordinator(hass, inbound_call=True)
    token, session = controller.sessions.create(424242, 12345678)
    door_invocations = 0
    gate_invocations = 0
    automatic_door_retry = False
    door_last_operation_id = None

    async def forbidden_door_press(door):
        nonlocal door_invocations, gate_invocations, automatic_door_retry
        if door == "gate":
            gate_invocations += 1
        else:
            door_invocations += 1
        automatic_door_retry = True
        raise AssertionError("viewer cleanup must not invoke Door/Gate")

    monkeypatch.setattr(controller, "async_press_door", forbidden_door_press)

    async def run():
        await controller.async_attached_viewer_event(
            token, session, action="open", viewer_id="viewer_door1"
        )
        await controller.async_attached_viewer_event(
            token, session, action="close", viewer_id="viewer_door1"
        )
        assert controller._miniapp_attached_resource is None
        assert coordinator.requests == []

        await controller.async_attached_viewer_event(
            token, session, action="open", viewer_id="viewer_door2"
        )
        lease = controller._attached_viewers[(token, "viewer_door2")]
        lease.task.cancel()

        async def instant_sleep(_delay):
            return None

        monkeypatch.setattr(controller_mod.asyncio, "sleep", instant_sleep)
        await controller._expire_attached_viewer(
            token,
            "viewer_door2",
            lease.expires_at,
        )

    asyncio.run(run())

    assert coordinator.requests == []
    assert door_invocations == 0
    assert gate_invocations == 0
    assert automatic_door_retry is False
    assert door_last_operation_id is None
    assert hass.services.calls == []


def test_attached_viewer_shutdown_clears_leases_tasks_and_is_idempotent(monkeypatch):
    controller, hass = _controller(surveillance_label="Outside")
    coordinator = _install_attached_ring_coordinator(hass, inbound_call=True)
    token, session = controller.sessions.create(424242, 12345678)

    async def run_shutdown_path():
        await controller.async_attached_viewer_event(
            token, session, action="open", viewer_id="viewer_sda1"
        )
        await controller.async_attached_viewer_event(
            token, session, action="open", viewer_id="viewer_sdb2"
        )
        saved_tasks = [lease.task for lease in controller._attached_viewers.values()]
        await controller.async_close_attached_viewers_for_shutdown()
        assert controller._attached_viewers == {}
        assert all(task.done() for task in saved_tasks)
        pending = [
            task
            for task in asyncio.all_tasks()
            if task is not asyncio.current_task()
            and (
                task.get_name() == "Comelit attached viewer lease expiry"
                or "_expire_attached_viewer" in repr(task.get_coro())
            )
        ]
        assert pending == []
        await controller.async_close_attached_viewers_for_shutdown()

    asyncio.run(run_shutdown_path())
    assert coordinator.requests == ["shutdown"]

    controller, hass = _controller(surveillance_label="Outside")
    coordinator = _install_attached_ring_coordinator(hass, inbound_call=True)
    token, session = controller.sessions.create(424242, 12345678)

    async def run_close_path():
        await controller.async_attached_viewer_event(
            token, session, action="open", viewer_id="viewer_close1"
        )
        task = controller._attached_viewers[(token, "viewer_close1")].task
        await controller.async_attached_viewer_event(
            token, session, action="close", viewer_id="viewer_close1"
        )
        await _wait_for(task.done)
        await controller.async_close_attached_viewers_for_shutdown()

    asyncio.run(run_close_path())
    assert coordinator.requests == []

    controller, hass = _controller(surveillance_label="Outside")
    coordinator = _install_attached_ring_coordinator(hass, inbound_call=True)
    token, session = controller.sessions.create(424242, 12345678)

    async def run_expiry_path():
        await controller.async_attached_viewer_event(
            token, session, action="open", viewer_id="viewer_exp1"
        )
        lease = controller._attached_viewers[(token, "viewer_exp1")]
        lease.task.cancel()

        async def instant_sleep(_delay):
            return None

        monkeypatch.setattr(controller_mod.asyncio, "sleep", instant_sleep)
        await controller._expire_attached_viewer(
            token,
            "viewer_exp1",
            lease.expires_at,
        )
        await controller.async_close_attached_viewers_for_shutdown()

    asyncio.run(run_expiry_path())
    assert coordinator.requests == []


def test_attached_viewer_endpoint_reports_lease_constants():
    controller, hass = _controller(surveillance_label="Outside")
    _install_attached_ring_coordinator(hass, inbound_call=True)
    token, _session = controller.sessions.create(424242, 12345678)
    view = views_mod.MiniAppAttachedViewerView(controller)

    async def run():
        response = await view.post(
            _FakeRequest(
                {"action": "open", "viewer_id": "viewer_const1"},
                token=token,
            )
        )
        await controller.async_close_attached_viewers_for_shutdown()
        return response

    response = asyncio.run(run())
    assert controller_mod.ATTACHED_VIEWER_HEARTBEAT_INTERVAL_SECONDS == 5
    assert controller_mod.ATTACHED_VIEWER_LEASE_EXPIRY_SECONDS == 15
    assert response.data["heartbeat_interval_seconds"] == 5
    assert response.data["lease_expiry_seconds"] == 15


def test_attached_viewer_heartbeat_and_silent_expiry_use_server_clock(monkeypatch):
    controller, hass = _controller(surveillance_label="Outside")
    coordinator = _install_attached_ring_coordinator(hass, inbound_call=True)
    clock = types.SimpleNamespace(now=1_800_000_000.0)
    token, session = controller.sessions.create(
        424242,
        12345678,
        now=int(clock.now),
    )
    created: list[tuple[str, float, asyncio.Task]] = []
    sleep_delays: list[float] = []
    monkeypatch.setattr(controller_mod.time, "time", lambda: clock.now)

    async def dormant_expiry_task():
        await asyncio.Event().wait()

    def create_dormant_task(session_token, viewer_id, expires_at):
        task = asyncio.create_task(
            dormant_expiry_task(),
            name="Comelit attached viewer lease expiry",
        )
        created.append((viewer_id, expires_at, task))
        return task

    monkeypatch.setattr(
        controller,
        "_create_attached_viewer_expiry_task",
        create_dormant_task,
    )

    async def run():
        loop = asyncio.get_running_loop()
        opened_at = loop.time()
        await controller.async_attached_viewer_event(
            token, session, action="open", viewer_id="viewer_clock"
        )
        first_task = created[-1][2]
        assert created[-1][1] == pytest.approx(opened_at + 15, abs=0.1)

        clock.now += 5
        heartbeat_at = loop.time()
        await controller.async_attached_viewer_event(
            token, session, action="heartbeat", viewer_id="viewer_clock"
        )
        await _wait_for(first_task.cancelled)
        assert created[-1][1] == pytest.approx(heartbeat_at + 15, abs=0.1)
        assert coordinator.requests == []

        clock.now += 16
        created[-1][2].cancel()

        async def instant_sleep(delay):
            sleep_delays.append(delay)
            return None

        monkeypatch.setattr(controller_mod.asyncio, "sleep", instant_sleep)
        await controller._expire_attached_viewer(
            token,
            "viewer_clock",
            created[-1][1],
        )

    asyncio.run(run())
    assert sleep_delays == pytest.approx([15], abs=0.1)
    assert coordinator.requests == []


def test_attached_viewer_session_expiry_bounds_lease_and_rejects_heartbeat(monkeypatch):
    controller, hass = _controller(surveillance_label="Outside")
    coordinator = _install_attached_ring_coordinator(hass, inbound_call=True)
    clock = types.SimpleNamespace(now=1_800_000_000.0)
    token, session = controller.sessions.create(
        424242,
        12345678,
        now=int(clock.now),
    )
    session.expires_at = int(clock.now) + 3
    created: list[tuple[str, float, asyncio.Task]] = []
    sleep_delays: list[float] = []
    monkeypatch.setattr(controller_mod.time, "time", lambda: clock.now)

    async def dormant_expiry_task():
        await asyncio.Event().wait()

    def create_dormant_task(session_token, viewer_id, expires_at):
        task = asyncio.create_task(
            dormant_expiry_task(),
            name="Comelit attached viewer lease expiry",
        )
        created.append((viewer_id, expires_at, task))
        return task

    monkeypatch.setattr(
        controller,
        "_create_attached_viewer_expiry_task",
        create_dormant_task,
    )

    async def run():
        loop = asyncio.get_running_loop()
        opened_at = loop.time()
        await controller.async_attached_viewer_event(
            token, session, action="open", viewer_id="viewer_sess1"
        )
        assert created[-1][1] == pytest.approx(opened_at + 3, abs=0.1)
        created[-1][2].cancel()

        async def instant_sleep(delay):
            sleep_delays.append(delay)
            return None

        monkeypatch.setattr(controller_mod.asyncio, "sleep", instant_sleep)
        await controller._expire_attached_viewer(
            token,
            "viewer_sess1",
            created[-1][1],
        )

        clock.now = float(session.expires_at)
        with pytest.raises(controller_mod.MiniAppOperationError, match="expired"):
            await controller.async_attached_viewer_event(
                token,
                session,
                action="heartbeat",
                viewer_id="viewer_sess1",
            )

    asyncio.run(run())
    assert sleep_delays == pytest.approx([3], abs=0.1)
    assert coordinator.requests == []


def test_attached_viewer_close_does_not_log_ring_stop(caplog):
    controller, hass = _controller(surveillance_label="Outside")
    _install_attached_ring_coordinator(hass, requested=False, inbound_call=True)
    token, session = controller.sessions.create(424242, 12345678)

    async def run():
        await controller.async_attached_viewer_event(
            token, session, action="open", viewer_id="viewer_log1"
        )
        with caplog.at_level(
            logging.INFO,
            logger="custom_components.comelit.miniapp.controller",
        ):
            await controller.async_attached_viewer_event(
                token, session, action="close", viewer_id="viewer_log1"
            )

    asyncio.run(run())
    messages = [record.getMessage() for record in caplog.records]
    assert any("Comelit attached_viewer_close viewer_count=0" in message
               for message in messages)
    assert not any("ring_media_stop_requested" in message for message in messages)
    assert not any("ring_media_stop_completed" in message for message in messages)


class _FakeRingManager:
    def __init__(self):
        self.active = False
        self.acquire_calls = []
        self.release_calls = []
        self.force_stop_calls = []

    async def async_acquire(self, *, panel, reason):
        self.acquire_calls.append((panel, reason))
        self.active = True
        return {"active": True}

    async def async_release(self, *, reason):
        self.release_calls.append(reason)
        self.active = False
        return {"active": False}

    async def async_force_stop(self, *, reason):
        self.force_stop_calls.append(reason)
        self.active = False
        return {"active": False}


class _FakeSnapshotProvider:
    async def async_capture_jpeg(self):
        return None


class _FakeAttachedRuntime:
    running = True
    listener_ready = True
    attached_media_open = True

    async def async_wait_attached_media_open(self, timeout):
        return True

    async def async_wait_attached_media_closed(self, timeout):
        return False

    async def async_stop_attached_media(self, timeout):
        return True


class _FakeAttachedShim:
    def __init__(self):
        self.activations: list[int] = []
        self.deactivations: list[int] = []
        self.deactivate_error: Exception | None = None
        self.events: list[str] | None = None

    async def async_activate_output_port(self, port):
        if self.events is not None:
            self.events.append("shim_activate_output_port")
        self.activations.append(port)

    async def async_deactivate_output_port(self, port):
        if self.deactivate_error is not None:
            raise self.deactivate_error
        self.deactivations.append(port)


def test_async_wait_for_udp_listener_returns_true_after_ordered_probe():
    attached_media_mod = _attached_media_mod()
    calls: list[int] = []
    values = iter([False, False, True])
    now = 0.0

    def clock():
        return now

    async def sleep(delay):
        nonlocal now
        now += delay

    def probe(port):
        calls.append(port)
        return next(values)

    result = asyncio.run(
        attached_media_mod.async_wait_for_udp_listener(
            18099,
            probe=probe,
            timeout_seconds=1.0,
            interval_seconds=0.02,
            monotonic_clock=clock,
            sleep=sleep,
        )
    )

    assert result is True
    assert calls == [18099, 18099, 18099]


def test_async_wait_for_udp_listener_returns_true_when_ready_immediately():
    attached_media_mod = _attached_media_mod()
    calls: list[int] = []

    def probe(port):
        calls.append(port)
        return True

    result = asyncio.run(
        attached_media_mod.async_wait_for_udp_listener(
            18099,
            probe=probe,
            timeout_seconds=1.0,
            interval_seconds=0.02,
        )
    )

    assert result is True
    assert calls == [18099]


def test_async_wait_for_udp_listener_returns_false_when_bounded():
    attached_media_mod = _attached_media_mod()
    calls: list[int] = []
    now = 0.0

    def clock():
        return now

    async def sleep(delay):
        nonlocal now
        now += delay

    def probe(port):
        calls.append(port)
        return False

    result = asyncio.run(
        attached_media_mod.async_wait_for_udp_listener(
            18099,
            probe=probe,
            timeout_seconds=0.04,
            interval_seconds=0.02,
            monotonic_clock=clock,
            sleep=sleep,
        )
    )

    assert result is False
    assert calls == [18099, 18099, 18099]


def test_async_wait_for_udp_listener_oserror_fails_closed():
    attached_media_mod = _attached_media_mod()

    def probe(_port):
        raise OSError("procfs unavailable")

    result = asyncio.run(
        attached_media_mod.async_wait_for_udp_listener(
            18099,
            probe=probe,
            timeout_seconds=1.0,
            interval_seconds=0.02,
        )
    )

    assert result is False


def test_transport_activates_immediately_when_udp_listener_ready():
    attached_media_mod = _attached_media_mod()
    seen: list[int] = []
    shim = _FakeAttachedShim()
    transport = attached_media_mod.ComelitAttachedRingMediaTransport(
        _FakeAttachedRuntime(),
        udp_listener_probe=lambda port: seen.append(port) or True,
    )
    transport._active = True
    transport._video_recovery_shim = shim

    asyncio.run(transport.async_activate_miniapp_output())

    assert seen == [attached_media_mod.MEDIA_VIDEO_MINIAPP_RTP_PORT]
    assert shim.activations == [attached_media_mod.MEDIA_VIDEO_MINIAPP_RTP_PORT]


def test_transport_activates_after_50ms_udp_listener_delay(monkeypatch):
    attached_media_mod = _attached_media_mod()
    values = iter([False, False, True])
    seen: list[bool] = []
    shim = _FakeAttachedShim()
    transport = attached_media_mod.ComelitAttachedRingMediaTransport(
        _FakeAttachedRuntime(),
        udp_listener_probe=lambda _port: seen.append(True) or next(values),
    )
    transport._active = True
    transport._video_recovery_shim = shim
    now = 0.0

    def clock():
        return now

    async def sleep(delay):
        nonlocal now
        now += delay

    original_wait = attached_media_mod.async_wait_for_udp_listener

    async def wait_with_fake_clock(port, **kwargs):
        kwargs["monotonic_clock"] = clock
        kwargs["sleep"] = sleep
        kwargs["interval_seconds"] = 0.025
        return await original_wait(port, **kwargs)

    monkeypatch.setattr(
        attached_media_mod, "async_wait_for_udp_listener", wait_with_fake_clock
    )

    asyncio.run(transport.async_activate_miniapp_output())

    assert now == pytest.approx(0.05)
    assert len(seen) == 3
    assert shim.activations == [attached_media_mod.MEDIA_VIDEO_MINIAPP_RTP_PORT]


def test_transport_activates_after_500ms_udp_listener_delay(monkeypatch):
    attached_media_mod = _attached_media_mod()
    calls = 0
    shim = _FakeAttachedShim()
    transport = attached_media_mod.ComelitAttachedRingMediaTransport(
        _FakeAttachedRuntime(),
        udp_listener_probe=lambda _port: False,
    )
    transport._active = True
    transport._video_recovery_shim = shim
    now = 0.0

    def clock():
        return now

    async def sleep(delay):
        nonlocal now
        now += delay

    def probe(_port):
        nonlocal calls
        calls += 1
        return now + 1e-9 >= 0.5

    transport._udp_listener_probe = probe
    original_wait = attached_media_mod.async_wait_for_udp_listener

    async def wait_with_fake_clock(port, **kwargs):
        kwargs["monotonic_clock"] = clock
        kwargs["sleep"] = sleep
        kwargs["interval_seconds"] = 0.05
        return await original_wait(port, **kwargs)

    monkeypatch.setattr(
        attached_media_mod, "async_wait_for_udp_listener", wait_with_fake_clock
    )

    asyncio.run(transport.async_activate_miniapp_output())

    assert now == pytest.approx(0.5)
    assert calls == 11
    assert shim.activations == [attached_media_mod.MEDIA_VIDEO_MINIAPP_RTP_PORT]


def test_udp_listener_probe_oserror_is_not_ready_fail_closed(monkeypatch):
    attached_media_mod = _attached_media_mod()

    def read_text(_self, *, encoding):
        assert encoding == "ascii"
        raise OSError("procfs unavailable")

    monkeypatch.setattr(attached_media_mod.Path, "read_text", read_text)
    assert attached_media_mod._udp_listener_bound(18099) is False


def test_transport_probe_oserror_fails_closed_without_activation():
    attached_media_mod = _attached_media_mod()
    shim = _FakeAttachedShim()
    transport = attached_media_mod.ComelitAttachedRingMediaTransport(
        _FakeAttachedRuntime(),
        udp_listener_probe=lambda _port: (_ for _ in ()).throw(
            OSError("procfs unavailable")
        ),
    )
    transport._active = True
    transport._video_recovery_shim = shim

    with pytest.raises(
        attached_media_mod.ComelitAttachedMediaError,
        match="miniapp_attached_consumer_not_ready",
    ):
        asyncio.run(transport.async_activate_miniapp_output())
    assert shim.activations == []


def test_transport_activation_times_out_fail_closed(monkeypatch):
    attached_media_mod = _attached_media_mod()
    events: list[str] = []
    shim = _FakeAttachedShim()
    shim.events = events
    transport = attached_media_mod.ComelitAttachedRingMediaTransport(
        _FakeAttachedRuntime(),
        udp_listener_probe=lambda _port: events.append("readiness_probe") and False,
    )
    transport._active = True
    transport._video_recovery_shim = shim
    monkeypatch.setattr(
        attached_media_mod, "_MINIAPP_UDP_LISTENER_WAIT_TIMEOUT_SECONDS", 0.001
    )
    monkeypatch.setattr(
        attached_media_mod, "_MINIAPP_UDP_LISTENER_WAIT_INTERVAL_SECONDS", 0.0
    )

    with pytest.raises(
        attached_media_mod.ComelitAttachedMediaError,
        match="miniapp_attached_consumer_not_ready",
    ):
        asyncio.run(transport.async_activate_miniapp_output())

    assert events.count("readiness_probe") >= 1
    assert "shim_activate_output_port" not in events
    assert shim.activations == []


def test_transport_deactivate_without_recovery_shim_is_noop():
    attached_media_mod = _attached_media_mod()
    transport = attached_media_mod.ComelitAttachedRingMediaTransport(
        _FakeAttachedRuntime()
    )
    transport._active = False
    transport._video_recovery_shim = None

    asyncio.run(transport.async_deactivate_miniapp_output())


def test_transport_deactivate_swallow_stopped_recovery_shim_runtime_error():
    attached_media_mod = _attached_media_mod()
    shim = _FakeAttachedShim()
    shim.deactivate_error = RuntimeError("h264_recovery_rtp_shim_not_running")
    transport = attached_media_mod.ComelitAttachedRingMediaTransport(
        _FakeAttachedRuntime()
    )
    transport._active = False
    transport._video_recovery_shim = shim

    asyncio.run(transport.async_deactivate_miniapp_output())


class _FakeAttachedTransport:
    def __init__(self):
        self.active = False
        self.local_sdp_ready = False
        self.local_sdp_path = Path("/run/comelit-attached/local.sdp")
        self.miniapp_local_sdp_ready = False
        self.miniapp_local_sdp_path = Path("/run/comelit-attached/miniapp.sdp")
        self.start_calls = 0
        self.stop_calls = 0
        self.activate_miniapp_output_calls = 0
        self.deactivate_miniapp_output_calls = 0
        self.fail_next_start: str | None = None
        self.fail_next_activate: str | None = None
        self.miniapp_sink_active = False
        self.events: list[str] = []

    async def async_start(self, panel):
        self.start_calls += 1
        if self.fail_next_start is not None:
            reason = self.fail_next_start
            self.fail_next_start = None
            raise _attached_media_mod().ComelitAttachedMediaError(reason)
        assert panel == "entrance"
        self.active = True
        self.local_sdp_ready = True
        self.miniapp_local_sdp_ready = True

    async def async_stop(self):
        self.stop_calls += 1
        self.active = False
        self.local_sdp_ready = False
        self.miniapp_local_sdp_ready = False
        self.miniapp_sink_active = False

    async def async_activate_miniapp_output(self):
        if self.fail_next_activate is not None:
            reason = self.fail_next_activate
            self.fail_next_activate = None
            raise _attached_media_mod().ComelitAttachedMediaError(reason)
        self.events.append("activate_miniapp_output")
        self.activate_miniapp_output_calls += 1
        self.miniapp_sink_active = True

    async def async_deactivate_miniapp_output(self):
        self.deactivate_miniapp_output_calls += 1
        self.miniapp_sink_active = False

    async def async_wait_inactive(self, _timeout):
        return not self.active


class _FakeAttachedStreamProvider:
    def __init__(self):
        self.consumers = {}
        self.release_calls = []
        self.close_calls = 0
        self.events: list[str] = []
        self.stream = types.SimpleNamespace(
            source="/run/comelit-p2p/attached-miniapp-rtp.sdp",
            set_update_callback=lambda _callback: None,
            outputs=lambda: {},
            stop=lambda: None,
            add_provider=self._add_provider,
            start=self._start,
            endpoint_url=lambda _provider: "/api/hls/facefeed/master_playlist.m3u8",
        )

    def _add_provider(self, _provider):
        self.events.append("add_provider")

    def _start(self):
        self.events.append("start")

    async def async_acquire_consumer(self, reason):
        self.consumers[reason] = self.consumers.get(reason, 0) + 1

    async def async_release_consumer(self, reason):
        self.release_calls.append(reason)
        count = self.consumers.get(reason, 0)
        if count <= 1:
            self.consumers.pop(reason, None)
        else:
            self.consumers[reason] = count - 1
        if not self.consumers:
            await self.async_close()

    async def async_get_stream(self):
        return self.stream

    async def async_capture_jpeg(self):
        return None

    async def async_record_mp4(self, path, *, target_seconds, stop_event):
        await stop_event.wait()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"truncated")
        raise asyncio.CancelledError

    async def async_close(self):
        self.close_calls += 1


class _BlockingRecordingProvider:
    def __init__(self):
        self.started = asyncio.Event()
        self.last_failure_reason = None
        self.target_seconds = None

    async def async_record_mp4(self, path, *, target_seconds, stop_event):
        self.target_seconds = target_seconds
        self.started.set()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"partial")
        await stop_event.wait()
        raise asyncio.CancelledError


class _ImmediateRecordingProvider:
    last_failure_reason = None

    async def async_record_mp4(self, path, *, target_seconds, stop_event):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"complete")
        return "completed"


def test_ring_media_viewer_close_during_recording_truncates_and_releases(tmp_path):
    controller, hass = _controller()
    manager = _FakeRingManager()
    recorder = _BlockingRecordingProvider()
    ring_media_mod = _ring_media_mod()
    coordinator = ring_media_mod.RingMediaCoordinator(
        hass,
        manager,
        snapshot_provider=_FakeSnapshotProvider(),
        recording_provider=recorder,
        media_root=tmp_path,
        hard_limit_seconds=600,
        task_factory=lambda coro, name: asyncio.create_task(coro, name=name),
    )

    async def run():
        assert await coordinator.async_start_for_ring(
            {"door": "entrance", "event_id": "evt_recording_cancel"}
        )
        await asyncio.wait_for(recorder.started.wait(), timeout=1)
        assert await coordinator.async_request_stop("viewer_closed")
        await asyncio.wait_for(_wait_for(lambda: not coordinator.running), timeout=1)

    asyncio.run(run())
    status = coordinator.status()
    assert status["ring_end_reason"] == "viewer_closed"
    assert status["recording_result"]["state"] == "truncated"
    assert recorder.target_seconds == 20
    assert manager.release_calls == ["ring_media"]
    assert manager.force_stop_calls == []


def test_ring_media_remote_close_race_with_viewer_close_has_one_release(tmp_path):
    controller, hass = _controller()
    manager = _FakeRingManager()
    remote_closed = asyncio.Event()
    ring_media_mod = _ring_media_mod()

    async def remote_waiter(_timeout):
        await remote_closed.wait()
        return True

    coordinator = ring_media_mod.RingMediaCoordinator(
        hass,
        manager,
        snapshot_provider=_FakeSnapshotProvider(),
        recording_provider=_ImmediateRecordingProvider(),
        media_root=tmp_path,
        remote_close_waiter=remote_waiter,
        hard_limit_seconds=600,
        task_factory=lambda coro, name: asyncio.create_task(coro, name=name),
    )

    async def run():
        assert await coordinator.async_start_for_ring(
            {"door": "entrance", "event_id": "evt_remote_race"}
        )
        await asyncio.sleep(0)
        remote_closed.set()
        await coordinator.async_request_stop("viewer_closed")
        await asyncio.wait_for(_wait_for(lambda: not coordinator.running), timeout=1)

    asyncio.run(run())
    assert coordinator.status()["ring_end_reason"] in {"remote_closed", "viewer_closed"}
    assert manager.release_calls == ["ring_media"]
    assert manager.force_stop_calls == []


def test_ring_media_hard_limit_reason_still_uses_existing_force_stop(
    tmp_path, caplog
):
    controller, hass = _controller()
    manager = _FakeRingManager()
    ticks = iter([0.0, 0.0, 2.0, 2.0, 2.0])
    ring_media_mod = _ring_media_mod()

    async def remote_waiter(_timeout):
        return False

    coordinator = ring_media_mod.RingMediaCoordinator(
        hass,
        manager,
        snapshot_provider=_FakeSnapshotProvider(),
        recording_provider=_ImmediateRecordingProvider(),
        media_root=tmp_path,
        remote_close_waiter=remote_waiter,
        hard_limit_seconds=1,
        task_factory=lambda coro, name: asyncio.create_task(coro, name=name),
        monotonic_clock=lambda: next(ticks, 2.0),
    )

    async def run():
        assert await coordinator.async_start_for_ring(
            {"door": "entrance", "event_id": "evt_hard_limit"}
        )
        await asyncio.wait_for(_wait_for(lambda: not coordinator.running), timeout=1)

    with caplog.at_level(logging.INFO):
        asyncio.run(run())
    assert coordinator.status()["ring_end_reason"] == "hard_limit"
    assert manager.release_calls == ["ring_media"]
    assert manager.force_stop_calls == ["ring_media_hard_limit"]
    assert any(
        "ring_media_stop_completed reason=hard_limit "
        "viewer_count=UNPROVABLE elapsed_ms=0" in record.message
        for record in caplog.records
    )


def _attached_camera_lifecycle(tmp_path, hass):
    attached_media_mod = _attached_media_mod()
    camera_mod = _camera_mod()
    ring_media_mod = _ring_media_mod()
    attached_transport = _FakeAttachedTransport()
    attached_session = attached_media_mod.ComelitAttachedRingMediaSession(
        attached_transport
    )
    attached_provider = _FakeAttachedStreamProvider()
    on_demand_transport = _FakeWebCodecsMediaTransport()
    on_demand_manager = _FakeWebCodecsMediaManager(on_demand_transport)
    camera = camera_mod.ComelitEntranceCamera(
        on_demand_manager,
        on_demand_transport,
        media_provider=_FakeAttachedStreamProvider(),
        attached_session=attached_session,
        attached_transport=attached_transport,
        attached_provider=attached_provider,
    )
    recorder = _BlockingRecordingProvider()
    coordinator = ring_media_mod.RingMediaCoordinator(
        hass,
        attached_session,
        snapshot_provider=attached_provider,
        recording_provider=recorder,
        media_root=tmp_path,
        recording_target_seconds=20,
        hard_limit_seconds=600,
        task_factory=lambda coro, name: asyncio.create_task(coro, name=name),
    )
    domain_data = hass.data.setdefault(controller_mod.DOMAIN, {})
    domain_data.setdefault(controller_mod.DATA_RING_MEDIA, {})["entry-1"] = coordinator
    domain_data.setdefault(controller_mod.DATA_ATTACHED_MEDIA_SESSIONS, {})[
        "entry-1"
    ] = attached_session
    domain_data.setdefault(controller_mod.DATA_MINIAPP_ATTACHED_MEDIA_PROVIDERS, {})[
        "entry-1"
    ] = _FakeAttachedStreamProvider()
    return coordinator, recorder, camera, attached_session, attached_transport, attached_provider


def test_camera_setup_entry_does_not_wire_ring_media_release_callback(
    tmp_path,
):
    controller, hass = _controller(surveillance_label="Outside")
    camera_mod = _camera_mod()
    attached_media_mod = _attached_media_mod()
    ring_media_mod = _ring_media_mod()
    attached_transport = _FakeAttachedTransport()
    attached_session = attached_media_mod.ComelitAttachedRingMediaSession(
        attached_transport
    )
    attached_provider = _FakeAttachedStreamProvider()
    on_demand_transport = _FakeWebCodecsMediaTransport()
    on_demand_manager = _FakeWebCodecsMediaManager(on_demand_transport)
    recorder = _BlockingRecordingProvider()
    coordinator = ring_media_mod.RingMediaCoordinator(
        hass,
        attached_session,
        snapshot_provider=attached_provider,
        recording_provider=recorder,
        media_root=tmp_path,
        recording_target_seconds=20,
        hard_limit_seconds=600,
        task_factory=lambda coro, name: asyncio.create_task(coro, name=name),
    )
    domain_data = hass.data.setdefault(camera_mod.DOMAIN, {})
    entry = _ConfigEntry(entry_id="entry-setup")
    domain_data.setdefault(camera_mod.DATA_MEDIA_SESSIONS, {})[entry.entry_id] = (
        on_demand_manager
    )
    domain_data.setdefault(camera_mod.DATA_MEDIA_TRANSPORTS, {})[entry.entry_id] = (
        on_demand_transport
    )
    domain_data.setdefault(camera_mod.DATA_MEDIA_PROVIDERS, {})[entry.entry_id] = (
        _FakeAttachedStreamProvider()
    )
    domain_data.setdefault(camera_mod.DATA_ATTACHED_MEDIA_SESSIONS, {})[
        entry.entry_id
    ] = attached_session
    domain_data.setdefault(camera_mod.DATA_ATTACHED_MEDIA_TRANSPORTS, {})[
        entry.entry_id
    ] = attached_transport
    domain_data.setdefault(camera_mod.DATA_ATTACHED_MEDIA_PROVIDERS, {})[
        entry.entry_id
    ] = attached_provider
    added = []

    async def run():
        await camera_mod.async_setup_entry(hass, entry, added.extend)
        assert len(added) == 1
        camera = added[0]
        assert isinstance(camera, camera_mod.ComelitEntranceCamera)

        assert await coordinator.async_start_for_ring(
            {"door": "entrance", "event_id": "evt_setup_wiring"}
        )
        await asyncio.wait_for(recorder.started.wait(), timeout=1)
        await camera._async_acquire_camera_view_media()
        assert attached_session.status()["leases"] == {
            "ring_media": 1,
            "camera_view": 1,
        }
        assert await coordinator.async_request_stop("viewer_closed")
        await asyncio.wait_for(_wait_for(lambda: not coordinator.running), timeout=1)
        assert attached_session.status()["leases"] == {"camera_view": 1}
        assert attached_session.status()["active"] is True
        await camera._async_release_camera_view_media()

    asyncio.run(run())
    assert attached_session.status()["leases"] == {}
    assert attached_session.status()["active"] is False
    assert attached_transport.stop_calls == 1
    assert attached_provider.release_calls == ["ring_media", "camera_view"]


def test_setup_entry_keeps_miniapp_attached_hls_on_distinct_sdp(monkeypatch):
    _controller_obj, hass = _controller(surveillance_label="Outside")
    integration_mod = _integration_mod()
    camera_mod = _camera_mod()
    attached_media_mod = _attached_media_mod()
    ring_media_mod = _ring_media_mod()
    created_sources: list[str] = []

    class _RecordingStream:
        def __init__(self, _hass, source, **_kwargs):
            self.source = source
            created_sources.append(source)

        def stop(self):
            return None

    monkeypatch.setattr(ring_media_mod, "Stream", _RecordingStream)

    async def dynamic_stream_settings(*_args, **_kwargs):
        return None

    monkeypatch.setattr(
        ring_media_mod,
        "get_dynamic_camera_stream_settings",
        dynamic_stream_settings,
    )
    hass.data[ring_media_mod.STREAM_DOMAIN] = {
        ring_media_mod.ATTR_SETTINGS: {},
        ring_media_mod.ATTR_STREAMS: [],
    }
    domain_data = hass.data.setdefault(camera_mod.DOMAIN, {})
    entry = _ConfigEntry(entry_id="entry-identity")
    attached_transport = _FakeAttachedTransport()
    attached_transport.active = True
    attached_transport.local_sdp_ready = True
    attached_transport.local_sdp_path = Path("/run/comelit-p2p/attached-local-rtp.sdp")
    attached_transport.miniapp_local_sdp_ready = True
    attached_transport.miniapp_local_sdp_path = Path(
        "/run/comelit-p2p/attached-miniapp-rtp.sdp"
    )
    attached_session = attached_media_mod.ComelitAttachedRingMediaSession(
        attached_transport
    )
    domain_data.setdefault(camera_mod.DATA_MEDIA_SESSIONS, {})[entry.entry_id] = (
        _FakeWebCodecsMediaManager(_FakeWebCodecsMediaTransport())
    )
    domain_data.setdefault(camera_mod.DATA_MEDIA_TRANSPORTS, {})[entry.entry_id] = (
        _FakeWebCodecsMediaTransport()
    )
    domain_data.setdefault(camera_mod.DATA_MEDIA_PROVIDERS, {})[entry.entry_id] = (
        _FakeAttachedStreamProvider()
    )
    domain_data.setdefault(camera_mod.DATA_ATTACHED_MEDIA_SESSIONS, {})[
        entry.entry_id
    ] = attached_session
    domain_data.setdefault(camera_mod.DATA_ATTACHED_MEDIA_TRANSPORTS, {})[
        entry.entry_id
    ] = attached_transport
    ring_provider, miniapp_provider = integration_mod._register_attached_media_providers(
        hass,
        domain_data,
        entry,
        attached_session,
        attached_transport,
    )
    added = []

    async def run():
        await camera_mod.async_setup_entry(hass, entry, added.extend)
        camera = added[0]
        assert camera._attached_provider is ring_provider
        ring_stream = await ring_provider.async_get_stream()
        miniapp_stream = await miniapp_provider.async_get_stream()
        return ring_stream, miniapp_stream

    ring_stream, miniapp_stream = asyncio.run(run())

    assert (
        domain_data[camera_mod.DATA_ATTACHED_MEDIA_PROVIDERS][entry.entry_id]
        is ring_provider
    )
    assert (
        domain_data[controller_mod.DATA_MINIAPP_ATTACHED_MEDIA_PROVIDERS][
            entry.entry_id
        ]
        is miniapp_provider
    )
    assert miniapp_provider._local_sdp_path_attr == "miniapp_local_sdp_path"
    assert miniapp_provider._local_sdp_ready_attr == "miniapp_local_sdp_ready"
    assert ring_stream.source == "/run/comelit-p2p/attached-local-rtp.sdp"
    assert miniapp_stream.source == "/run/comelit-p2p/attached-miniapp-rtp.sdp"
    assert ring_stream is not miniapp_stream
    assert created_sources == [
        "/run/comelit-p2p/attached-local-rtp.sdp",
        "/run/comelit-p2p/attached-miniapp-rtp.sdp",
    ]

    broken_miniapp_provider = ring_media_mod.HAStreamMediaProvider(
        hass,
        attached_session,
        attached_transport,
        local_sdp_path_attr="local_sdp_path",
        local_sdp_ready_attr="local_sdp_ready",
        stream_label="comelit_miniapp_attached",
    )
    broken_stream = asyncio.run(broken_miniapp_provider.async_get_stream())
    assert broken_stream.source == "/run/comelit-p2p/attached-local-rtp.sdp"
    assert broken_stream.source != miniapp_stream.source


def test_camera_setup_entry_without_ring_media_still_adds_camera():
    _controller_obj, hass = _controller(surveillance_label="Outside")
    camera_mod = _camera_mod()
    entry = _ConfigEntry(entry_id="entry-no-ring-media")
    domain_data = hass.data.setdefault(camera_mod.DOMAIN, {})
    on_demand_transport = _FakeWebCodecsMediaTransport()
    domain_data.setdefault(camera_mod.DATA_MEDIA_SESSIONS, {})[entry.entry_id] = (
        _FakeWebCodecsMediaManager(on_demand_transport)
    )
    domain_data.setdefault(camera_mod.DATA_MEDIA_TRANSPORTS, {})[entry.entry_id] = (
        on_demand_transport
    )
    domain_data.setdefault(camera_mod.DATA_MEDIA_PROVIDERS, {})[entry.entry_id] = (
        _FakeAttachedStreamProvider()
    )
    added = []

    asyncio.run(camera_mod.async_setup_entry(hass, entry, added.extend))

    assert len(added) == 1
    assert isinstance(added[0], camera_mod.ComelitEntranceCamera)


async def _start_attached_ring_with_camera_view(
    coordinator,
    recorder,
    camera,
    attached_session,
):
    assert await coordinator.async_start_for_ring(
        {"door": "entrance", "event_id": "evt_attached_lifecycle"}
    )
    await asyncio.wait_for(recorder.started.wait(), timeout=1)
    await camera._async_acquire_camera_view_media()
    status = attached_session.status()
    assert status["leases"] == {"ring_media": 1, "camera_view": 1}
    assert status["active"] is True


def test_attached_ring_close_preserves_camera_view_then_stops_once(tmp_path):
    controller, hass = _controller(surveillance_label="Outside")
    coordinator, recorder, camera, session, transport, provider = (
        _attached_camera_lifecycle(tmp_path, hass)
    )
    token, miniapp_session = controller.sessions.create(424242, 12345678)

    async def run():
        await _start_attached_ring_with_camera_view(
            coordinator, recorder, camera, session
        )
        await controller.async_attached_viewer_event(
            token, miniapp_session, action="open", viewer_id="viewer_full1"
        )
        await controller.async_attached_viewer_event(
            token, miniapp_session, action="close", viewer_id="viewer_full1"
        )
        assert coordinator.running
        assert session.status()["leases"] == {"ring_media": 1, "camera_view": 1}
        assert transport.stop_calls == 0
        await controller.async_attached_viewer_event(
            token, miniapp_session, action="open", viewer_id="viewer_full2"
        )
        assert session.status()["leases"] == {
            "ring_media": 1, "camera_view": 1, "miniapp_attached_view": 1
        }
        await controller.async_attached_viewer_event(
            token, miniapp_session, action="close", viewer_id="viewer_full2"
        )
        assert coordinator.running and transport.stop_calls == 0
        # Stop the coordinator explicitly, independently of the viewer.
        assert await coordinator.async_request_stop("shutdown")
        await asyncio.wait_for(_wait_for(lambda: not coordinator.running), timeout=1)

    asyncio.run(run())
    assert session.status()["leases"] == {"camera_view": 1}
    assert session.status()["active"] is True
    assert transport.stop_calls == 0
    assert provider.release_calls == ["ring_media"]

    asyncio.run(camera._async_release_camera_view_media())
    assert session.status()["leases"] == {}
    assert session.status()["active"] is False
    assert transport.stop_calls == 1
    assert provider.release_calls == ["ring_media", "camera_view"]


def test_attached_miniapp_close_preserves_concurrent_camera_view_acquire(tmp_path):
    controller, hass = _controller(surveillance_label="Outside")
    coordinator, recorder, camera, session, transport, provider = (
        _attached_camera_lifecycle(tmp_path, hass)
    )
    token, miniapp_session = controller.sessions.create(424242, 12345678)

    async def run():
        assert await coordinator.async_start_for_ring(
            {"door": "entrance", "event_id": "evt_attached_race"}
        )
        await asyncio.wait_for(recorder.started.wait(), timeout=1)
        await controller.async_attached_viewer_event(
            token,
            miniapp_session,
            action="open",
            viewer_id="viewer_race1",
        )
        close_task = asyncio.create_task(
            controller.async_attached_viewer_event(
                token,
                miniapp_session,
                action="close",
                viewer_id="viewer_race1",
            )
        )
        await camera._async_acquire_camera_view_media()
        await close_task
        assert coordinator.running
        assert session.status()["leases"] == {"ring_media": 1, "camera_view": 1}
        assert transport.stop_calls == 0
        # Stop the coordinator explicitly, independently of the viewer.
        assert await coordinator.async_request_stop("shutdown")
        await asyncio.wait_for(_wait_for(lambda: not coordinator.running), timeout=1)
        assert session.status()["leases"] == {"camera_view": 1}
        assert transport.stop_calls == 0
        await camera._async_release_camera_view_media()

    asyncio.run(run())
    assert session.status()["leases"] == {}
    assert transport.stop_calls == 1
    assert provider.release_calls == ["ring_media", "camera_view"]


def test_ring_media_viewer_stop_preserves_original_camera_view_lease(
    tmp_path,
):
    controller, hass = _controller(surveillance_label="Outside")
    coordinator, recorder, camera, session, transport, provider = (
        _attached_camera_lifecycle(tmp_path, hass)
    )

    async def run():
        await _start_attached_ring_with_camera_view(
            coordinator, recorder, camera, session
        )
        assert await coordinator.async_request_stop("viewer_closed")
        await asyncio.wait_for(_wait_for(lambda: not coordinator.running), timeout=1)

    asyncio.run(run())
    assert session.status()["leases"] == {"camera_view": 1}
    assert session.status()["active"] is True
    assert transport.stop_calls == 0
    assert provider.release_calls == ["ring_media"]
    asyncio.run(camera._async_release_camera_view_media())
    assert transport.stop_calls == 1
    assert provider.release_calls == ["ring_media", "camera_view"]


def test_attached_ring_lease_expiry_preserves_camera_view_and_stops_once(
    tmp_path,
    monkeypatch,
):
    controller, hass = _controller(surveillance_label="Outside")
    coordinator, recorder, camera, session, transport, provider = (
        _attached_camera_lifecycle(tmp_path, hass)
    )
    token, miniapp_session = controller.sessions.create(424242, 12345678)

    async def run():
        await _start_attached_ring_with_camera_view(
            coordinator, recorder, camera, session
        )
        await controller.async_attached_viewer_event(
            token, miniapp_session, action="open", viewer_id="viewer_expfull"
        )
        lease = controller._attached_viewers[(token, "viewer_expfull")]
        lease.task.cancel()
        original_sleep = controller_mod.asyncio.sleep

        async def instant_sleep(_delay):
            return None

        monkeypatch.setattr(controller_mod.asyncio, "sleep", instant_sleep)
        await controller._expire_attached_viewer(
            token,
            "viewer_expfull",
            lease.expires_at,
        )
        monkeypatch.setattr(controller_mod.asyncio, "sleep", original_sleep)
        assert coordinator.running
        assert session.status()["leases"] == {"ring_media": 1, "camera_view": 1}
        assert transport.stop_calls == 0
        # Stop the coordinator explicitly, independently of the viewer.
        assert await coordinator.async_request_stop("shutdown")
        await asyncio.wait_for(_wait_for(lambda: not coordinator.running), timeout=1)

    asyncio.run(run())
    assert session.status()["leases"] == {"camera_view": 1}
    assert session.status()["active"] is True
    assert transport.stop_calls == 0
    assert provider.release_calls == ["ring_media"]
    asyncio.run(camera._async_release_camera_view_media())
    assert session.status()["leases"] == {}
    assert session.status()["active"] is False
    assert transport.stop_calls == 1
    assert provider.release_calls == ["ring_media", "camera_view"]


def test_attached_ring_close_defers_camera_view_release_for_other_provider_consumer(
    tmp_path,
):
    controller, hass = _controller(surveillance_label="Outside")
    coordinator, recorder, camera, session, transport, provider = (
        _attached_camera_lifecycle(tmp_path, hass)
    )
    token, miniapp_session = controller.sessions.create(424242, 12345678)

    async def run():
        await _start_attached_ring_with_camera_view(
            coordinator, recorder, camera, session
        )
        provider.consumers["ha_camera_consumer"] = 1
        await controller.async_attached_viewer_event(
            token, miniapp_session, action="open", viewer_id="viewer_multi"
        )
        await controller.async_attached_viewer_event(
            token, miniapp_session, action="close", viewer_id="viewer_multi"
        )
        assert coordinator.running
        assert session.status()["leases"] == {"ring_media": 1, "camera_view": 1}
        assert transport.stop_calls == 0
        # Stop the coordinator explicitly, independently of the viewer.
        assert await coordinator.async_request_stop("shutdown")
        await asyncio.wait_for(_wait_for(lambda: not coordinator.running), timeout=1)
        assert session.status()["leases"] == {"camera_view": 1}
        assert session.status()["active"] is True
        assert transport.stop_calls == 0
        provider.consumers.pop("ha_camera_consumer", None)
        await camera._async_release_camera_view_media()

    asyncio.run(run())
    assert transport.stop_calls == 1
    assert provider.release_calls == ["ring_media", "camera_view"]


def test_attached_ring_reopen_after_teardown_fails_closed_with_exact_reason(tmp_path):
    controller, hass = _controller(surveillance_label="Outside")
    coordinator, recorder, camera, session, transport, _provider = (
        _attached_camera_lifecycle(tmp_path, hass)
    )
    token, miniapp_session = controller.sessions.create(424242, 12345678)

    async def run():
        await _start_attached_ring_with_camera_view(
            coordinator, recorder, camera, session
        )
        await controller.async_attached_viewer_event(
            token, miniapp_session, action="open", viewer_id="viewer_reopen"
        )
        await controller.async_attached_viewer_event(
            token, miniapp_session, action="close", viewer_id="viewer_reopen"
        )
        assert coordinator.running
        assert session.status()["leases"] == {"ring_media": 1, "camera_view": 1}
        assert transport.stop_calls == 0
        # Stop the coordinator explicitly, independently of the viewer.
        assert await coordinator.async_request_stop("shutdown")
        await asyncio.wait_for(_wait_for(lambda: not coordinator.running), timeout=1)
        assert session.status()["leases"] == {"camera_view": 1}
        await camera._async_release_camera_view_media()
        assert session.status()["leases"] == {}
        assert session.status()["active"] is False

        transport.fail_next_start = "attached_media_open_not_confirmed"
        with pytest.raises(
            _attached_media_mod().ComelitAttachedMediaError,
            match="attached_media_open_not_confirmed",
        ):
            await session.async_acquire(panel="entrance", reason="camera_view")

    asyncio.run(run())
    assert session.status()["last_error"] == "attached_media_open_not_confirmed"
    assert "intercom_media_busy" != session.status()["last_error"]


def test_ring_end_reason_is_not_constant_after_viewer_stop(tmp_path):
    source = _read_file("custom_components/comelit/ring_media.py")
    assert 'self._ring_end_reason = "hard_limit"' not in source
    assert "async_request_stop" in source


def test_attached_call_handoff_requires_a_live_call():
    controller, hass = _controller(surveillance_label="Outside")

    class _Runtime:
        def __init__(self, handoff):
            self.attached_call_handoff = handoff

    domain_data = hass.data.setdefault(controller_mod.DOMAIN, {})
    runtimes = domain_data.setdefault(controller_mod.DATA_RUNTIMES, {})
    runtimes["entry-1"] = _Runtime(True)
    assert controller.attached_call_handoff_for_current_session() is True

    runtimes["entry-1"] = _Runtime(False)
    assert controller.attached_call_handoff_for_current_session() is False


@pytest.mark.parametrize("scoped", [False, True])
def test_streaming_session_interrupted_by_a_call_is_explained_as_handoff(monkeypatch, scoped):
    """Live evidence 2026-11-19: a streaming session died with source_open_failed."""
    controller, hass = _controller(surveillance_label="Outside")
    manager, transport = _install_webcodecs_entrance_runtime(hass)
    transport.ring_observed = not scoped
    if scoped:
        transport.preview_owner = types.SimpleNamespace(call_handoff=True)
    token, _session = controller.sessions.create(424242, 12345678)

    async def streaming_then_failing(source):
        class _Source(_AsyncUnitSource):
            async def __anext__(self):
                if self.units:
                    return self.units.pop(0)
                raise webcodecs_mod.WebCodecsSourceError("source_open_failed")

        return _Source(
            [unit async for unit in _single_webcodecs_unit(source)]
        )

    monkeypatch.setattr(
        views_mod.webcodecs_mod,
        "open_h264_sdp_access_unit_source",
        streaming_then_failing,
    )
    view = views_mod.MiniAppCameraWebCodecsView(controller)
    with _MSEWebSocketPatch(
        monkeypatch,
        _FakeWSMessage(views_mod.WSMsgType.TEXT, '{"type":"webcodecs","value":"h264"}'),
        messages=("wait_forever",),
    ):
        asyncio.run(
            view.get(_mse_request(controller, token), "camera.comelit_entrance")
        )

    texts = _json_texts(_CaptureWebSocket.instances[-1])
    assert texts[-1] == {"type": "eos", "reason": "call_handoff"}
    assert manager.release_calls == ["miniapp_webcodecs"]


@pytest.mark.parametrize("scoped", [False, True])
def test_streaming_failure_without_a_ring_keeps_its_diagnostic(monkeypatch, scoped):
    controller, hass = _controller(surveillance_label="Outside")
    _manager, transport = _install_webcodecs_entrance_runtime(hass)
    transport.ring_observed = scoped
    if scoped:
        transport.preview_owner = types.SimpleNamespace(call_handoff=False)
    token, _session = controller.sessions.create(424242, 12345678)

    async def streaming_then_failing(source):
        class _Source(_AsyncUnitSource):
            async def __anext__(self):
                if self.units:
                    return self.units.pop(0)
                raise webcodecs_mod.WebCodecsSourceError("source_open_failed")

        return _Source(
            [unit async for unit in _single_webcodecs_unit(source)]
        )

    monkeypatch.setattr(
        views_mod.webcodecs_mod,
        "open_h264_sdp_access_unit_source",
        streaming_then_failing,
    )
    view = views_mod.MiniAppCameraWebCodecsView(controller)
    with _MSEWebSocketPatch(
        monkeypatch,
        _FakeWSMessage(views_mod.WSMsgType.TEXT, '{"type":"webcodecs","value":"h264"}'),
        messages=("wait_forever",),
    ):
        asyncio.run(
            view.get(_mse_request(controller, token), "camera.comelit_entrance")
        )

    texts = _json_texts(_CaptureWebSocket.instances[-1])
    assert texts[-1] == {"type": "error", "code": "source_open_failed"}


@pytest.mark.parametrize("scoped", [False, True])
def test_attached_transport_close_after_release_is_explained_as_handoff(monkeypatch, scoped):
    controller, hass = _controller(surveillance_label="Outside")
    _install_webcodecs_entrance_runtime(hass)
    coordinator = _install_attached_ring_coordinator(hass)
    domain_data = hass.data.setdefault(controller_mod.DOMAIN, {})
    domain_data[controller_mod.DATA_RUNTIMES] = {
        "entry-1": types.SimpleNamespace(attached_call_handoff=not scoped)
    }
    if scoped:
        coordinator.attached_transport.owner = types.SimpleNamespace(call_handoff=True)
    token, _session = controller.sessions.create(424242, 12345678)

    async def closing_after_open(_source):
        class _ClosingSource(_AsyncUnitSource):
            async def __anext__(self):
                raise webcodecs_mod.WebCodecsSourceError("source_open_failed")

        return _ClosingSource([])

    async def activate_ring():
        await coordinator.attached_session.async_acquire(
            panel="entrance",
            reason="camera_view",
        )

    asyncio.run(activate_ring())
    monkeypatch.setattr(
        views_mod.webcodecs_mod,
        "open_h264_sdp_access_unit_source",
        closing_after_open,
    )
    view = views_mod.MiniAppCameraWebCodecsView(controller)
    with _MSEWebSocketPatch(
        monkeypatch,
        _FakeWSMessage(views_mod.WSMsgType.TEXT, '{"type":"webcodecs","value":"h264"}'),
        messages=("wait_forever",),
    ):
        asyncio.run(
            view.get(_mse_request(controller, token), "camera.comelit_entrance")
        )

    texts = _json_texts(_CaptureWebSocket.instances[-1])
    assert texts[-1] == {"type": "eos", "reason": "call_handoff"}


# --- PR #357: client_close must always reach the lease release -----------------


class _EndlessUnitSource:
    """A live entrance source that never runs out of H.264 units."""

    def __init__(self):
        self.closed = False
        self.units = 0

    def __aiter__(self):
        return self

    async def __anext__(self):
        await asyncio.sleep(0)
        self.units += 1
        return webcodecs_mod.H264AccessUnit(
            payload=b"\x00\x00\x00\x01\x65\x88" + bytes([self.units % 251]),
            keyframe=False,
            media_pts_us=self.units * 33333,
            codec="avc1.640029",
        )

    async def aclose(self):
        self.closed = True


class _StalledViewerSocket:
    """A viewer that left: the socket stops draining but never reports closed.

    This is one of the two stalls consistent with the frozen 2026-11-21
    evidence (the other is an unbounded producer join): the receive watcher
    sees the terminal frame and logs ``client_close``, while aiohttp still
    reports the response as open, so the next ``send_bytes`` waits on a peer
    that will never read again.  The evidence does not discriminate between
    the two, so neither is claimed as the observed cause.
    """

    instances: list["_StalledViewerSocket"] = []
    stall_after = 1

    def __init__(self, *args, **kwargs):
        self.closed = False
        self.texts: list[str] = []
        self.binaries: list[bytes] = []
        self.close_count = 0
        self.stalled = asyncio.Event()
        self.resume = asyncio.Event()
        self._messages: list[object] = [
            ("sleep", 0.02),
            _FakeWSMessage(views_mod.WSMsgType.CLOSE),
        ]
        self.__class__.instances.append(self)

    async def prepare(self, request):
        return None

    async def receive(self, timeout=None):
        return _FakeWSMessage(
            views_mod.WSMsgType.TEXT, '{"type":"webcodecs","value":"h264"}'
        )

    async def send_json(self, payload):
        self.texts.append(json.dumps(payload, separators=(",", ":")))

    async def send_bytes(self, payload):
        if len(self.binaries) >= self.stall_after:
            self.stalled.set()
            await self.resume.wait()
        self.binaries.append(bytes(payload))

    async def close(self):
        self.closed = True
        self.close_count += 1

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self._messages:
            raise StopAsyncIteration
        message = self._messages.pop(0)
        if isinstance(message, tuple) and message[0] == "sleep":
            await asyncio.sleep(message[1])
            return await self.__anext__()
        return message


def test_webcodecs_client_close_releases_lease_when_send_stalls(monkeypatch, caplog):
    controller, hass = _controller(surveillance_label="Outside")
    manager, transport = _install_webcodecs_entrance_runtime(hass)
    token, _session = controller.sessions.create(424242, 12345678)
    source = _EndlessUnitSource()

    async def endless(_source):
        return source

    monkeypatch.setattr(
        views_mod.webcodecs_mod,
        "open_h264_sdp_access_unit_source",
        endless,
    )
    monkeypatch.setattr(
        views_mod.webcodecs_mod,
        "WEBCODECS_SEND_TIMEOUT_SECONDS",
        0.05,
        raising=False,
    )
    _StalledViewerSocket.instances = []
    view = views_mod.MiniAppCameraWebCodecsView(controller)

    async def run():
        with monkeypatch.context() as patch:
            patch.setattr(
                views_mod.web, "WebSocketResponse", _StalledViewerSocket
            )
            with caplog.at_level(
                logging.INFO, logger="custom_components.comelit.miniapp.views"
            ):
                await asyncio.wait_for(
                    view.get(
                        _mse_request(controller, token),
                        "camera.comelit_entrance",
                    ),
                    timeout=2.0,
                )

    asyncio.run(run())

    websocket = _StalledViewerSocket.instances[-1]
    assert websocket.stalled.is_set()
    # The client already left: no frame may be reported as delivered after the
    # stall, and the media lease must be handed back without waiting for the
    # hard limit or for a native refresh failure.
    assert manager.acquire_calls == [("entrance", "miniapp_webcodecs")]
    assert manager.release_calls == ["miniapp_webcodecs"]
    assert manager.phase == "inactive"
    assert manager.active is False
    assert transport.active is False
    assert source.closed is True

    messages = [record.getMessage() for record in caplog.records]
    assert any(
        "COMELIT_MINIAPP_WEBCODECS_CLOSE_TEARDOWN" in message
        and "phase=send_stalled" in message
        for message in messages
    )
    assert any(
        "COMELIT_MINIAPP_WEBCODECS_SUMMARY" in message
        and "reason=client_close" in message
        for message in messages
    )


class _StubbornUnitSource:
    """A source whose close ignores cancellation, like a stuck PyAV owner."""

    def __init__(self, events: list[str]):
        self.events = events

    def __aiter__(self):
        return self

    async def __anext__(self):
        await asyncio.sleep(3600)

    async def aclose(self):
        deadline = time.monotonic() + 0.3
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                await asyncio.sleep(remaining)
            except asyncio.CancelledError:
                continue
        self.events.append("source_closed")


def test_webcodecs_client_close_releases_before_source_join(monkeypatch, caplog):
    controller, hass = _controller(surveillance_label="Outside")
    manager, transport = _install_webcodecs_entrance_runtime(hass)
    token, _session = controller.sessions.create(424242, 12345678)
    events: list[str] = []
    source = _StubbornUnitSource(events)

    async def stubborn(_source):
        return source

    original_release = manager.async_release

    async def release(*, reason):
        events.append("release")
        return await original_release(reason=reason)

    monkeypatch.setattr(manager, "async_release", release)
    monkeypatch.setattr(
        views_mod.webcodecs_mod,
        "open_h264_sdp_access_unit_source",
        stubborn,
    )
    monkeypatch.setattr(views_mod.webcodecs_mod, "WEBCODECS_SOURCE_CLOSE_JOIN_TIMEOUT", 0.05)
    view = views_mod.MiniAppCameraWebCodecsView(controller)

    async def run():
        registry = views_mod.webcodecs_mod.SESSION_REGISTRY
        assert registry.active_count() == 0
        with caplog.at_level(
            logging.INFO, logger="custom_components.comelit.miniapp.views"
        ):
            with _MSEWebSocketPatch(
                monkeypatch,
                _FakeWSMessage(
                    views_mod.WSMsgType.TEXT,
                    '{"type":"webcodecs","value":"h264"}',
                ),
                messages=(_FakeWSMessage(views_mod.WSMsgType.CLOSE),),
            ):
                await view.get(
                    _mse_request(controller, token), "camera.comelit_entrance"
                )
        assert events == ["release"]
        assert registry.active_count() == 1
        current = asyncio.current_task()
        pending = [task for task in asyncio.all_tasks() if task is not current]
        await asyncio.wait_for(
            asyncio.gather(*pending, return_exceptions=True), timeout=1.0
        )
        await asyncio.sleep(0)
        assert events == ["release", "source_closed"]
        assert manager.release_calls == ["miniapp_webcodecs"]
        assert manager.phase == "inactive"
        assert transport.active is False
        assert registry.active_count() == 0
        assert not [
            task for task in asyncio.all_tasks()
            if task is not current and not task.done()
        ]
        messages = [record.getMessage() for record in caplog.records]
        assert any(
            "COMELIT_MINIAPP_WEBCODECS_CLOSE_TEARDOWN" in message
            and "phase=source_join_timeout" in message
            for message in messages
        )
        assert any(
            "COMELIT_MINIAPP_WEBCODECS_SUMMARY" in message
            and "reason=client_close" in message
            for message in messages
        )

    asyncio.run(run())

def test_webcodecs_registry_waits_for_pyav_owner_after_source_cancel(monkeypatch):
    controller, hass = _controller(surveillance_label="Outside")
    token, _session = controller.sessions.create(424242, 12345678)
    hass.cameras["camera.driveway"] = FakeCamera(set(), "rtsp://192.0.2.10/live")
    registry = webcodecs_mod.WebCodecsSessionRegistry(max_sessions=1)
    monkeypatch.setattr(views_mod.webcodecs_mod, "SESSION_REGISTRY", registry)
    monkeypatch.setattr(
        views_mod.webcodecs_mod,
        "WEBCODECS_SOURCE_CLOSE_JOIN_TIMEOUT",
        0.01,
    )
    source_box = {}

    class _SourceWithIndependentOwner:
        def __init__(self):
            self.owner_finished = asyncio.get_running_loop().create_future()

        def __aiter__(self):
            return self

        async def __anext__(self):
            raise webcodecs_mod.WebCodecsSourceError("source_open_failed")

        async def aclose(self):
            await asyncio.shield(self.owner_finished)

    async def open_source(_source):
        source_box["source"] = _SourceWithIndependentOwner()
        return source_box["source"]

    monkeypatch.setattr(
        views_mod.webcodecs_mod,
        "open_h264_access_unit_source",
        open_source,
    )
    view = views_mod.MiniAppCameraWebCodecsView(controller)

    async def run():
        with _MSEWebSocketPatch(
            monkeypatch,
            _FakeWSMessage(
                views_mod.WSMsgType.TEXT,
                '{"type":"webcodecs","value":"h264"}',
            ),
            messages=("wait_forever",),
        ):
            await asyncio.wait_for(
                view.get(_mse_request(controller, token), "camera.driveway"),
                timeout=1.0,
            )

        source = source_box["source"]
        assert source.owner_finished.cancelled() is False
        assert source.owner_finished.done() is False
        assert registry.active_count() == 1
        with pytest.raises(webcodecs_mod.WebCodecsSourceError) as exc:
            await registry.wait_until_released("camera.driveway", timeout=0.01)
        assert exc.value.code == "session_cleanup_timeout"
        assert registry.active_count() == 1

        source.owner_finished.set_result(None)
        await registry.wait_until_released("camera.driveway", timeout=1.0)
        assert registry.active_count() == 0
        current = asyncio.current_task()
        assert not [
            task
            for task in asyncio.all_tasks()
            if task is not current and not task.done()
        ]

    asyncio.run(run())


def test_webcodecs_reopen_during_teardown_is_refused_without_second_owner(
    monkeypatch,
):
    controller, hass = _controller(surveillance_label="Outside")
    manager, transport = _install_webcodecs_entrance_runtime(hass)
    token, _session = controller.sessions.create(424242, 12345678)
    manager.phase = "stopping"
    manager.active = True
    manager.leases = {"miniapp_webcodecs": 1}
    transport.active = True
    transport.local_sdp_ready = True
    monkeypatch.setattr(
        controller_mod, "_WEBCODECS_HLS_FALLBACK_CLEANUP_SECONDS", 0.1
    )
    view = views_mod.MiniAppCameraWebCodecsView(controller)

    with _MSEWebSocketPatch(
        monkeypatch,
        _FakeWSMessage(
            views_mod.WSMsgType.TEXT, '{"type":"webcodecs","value":"h264"}'
        ),
        messages=("wait_forever",),
    ):
        asyncio.run(
            view.get(_mse_request(controller, token), "camera.comelit_entrance")
        )

    assert _json_texts(_CaptureWebSocket.instances[-1]) == [
        {"type": "error", "code": "intercom_media_busy"}
    ]
    # Safe refusal: the in-flight teardown keeps its single upstream owner and
    # no replacement media session is started on the user's behalf.
    assert manager.acquire_calls == []
    assert manager.start_count == 0
    assert manager.release_calls == []
    assert transport.active is True


def test_webcodecs_reopen_after_confirmed_release_starts_exactly_one_session():
    controller, hass = _controller(surveillance_label="Outside")
    manager, transport = _install_webcodecs_entrance_runtime(hass)
    target = controller.get_webcodecs_camera_target("camera.comelit_entrance")

    async def run():
        first = await controller.acquire_webcodecs_entrance(target)
        assert manager.start_count == 1
        assert manager.phase == "active"

        await first.release()
        assert manager.phase == "inactive"
        assert manager.active is False
        assert transport.active is False

        second = await controller.acquire_webcodecs_entrance(target)
        assert manager.start_count == 2
        assert manager.phase == "active"
        assert manager.leases == {"miniapp_webcodecs": 1}
        assert second.local_sdp_path == first.local_sdp_path

        await second.release()
        assert manager.phase == "inactive"

    asyncio.run(run())


class _RealManagerListener:
    media_paused = False
    attached_media_busy = False

    def __init__(self, events: list[str]):
        self.events = events
        self.proofs: list[dict[str, object]] = []

    async def async_pause_for_media(self) -> None:
        self.events.append("pause")
        self.media_paused = True

    async def async_confirm_media_owner_released(self, **proof) -> None:
        self.events.append("release_proof")
        self.proofs.append(proof)

    async def async_resume_after_media(self) -> None:
        self.events.append("resume")
        self.media_paused = False


class _RealManagerTransport:
    def __init__(self, events: list[str]):
        self.events = events
        self.active = False
        self.local_sdp_ready = False
        self.local_sdp_path = Path("/run/comelit-media/local-rtp.sdp")

    async def async_start(self, panel):
        self.events.append("transport_start")
        self.active = True
        self.local_sdp_ready = True

    async def async_stop(self):
        self.events.append("transport_stop")
        self.active = False
        self.local_sdp_ready = False


def test_webcodecs_client_close_drives_real_manager_teardown_and_listener_resume(
    monkeypatch,
):
    """The view's close path must reach the production lease release.

    Uses the real ``ComelitMediaSessionManager`` so the ordering that matters --
    transport stopped, release proof, listener resumed -- is the production one.
    """

    controller, hass = _controller(surveillance_label="Outside")
    media_session_mod = _load(
        PKG_ROOT / "media_session.py",
        "custom_components.comelit.media_session",
    )
    events: list[str] = []
    listener = _RealManagerListener(events)
    transport = _RealManagerTransport(events)
    manager = media_session_mod.ComelitMediaSessionManager(listener, transport)
    domain_data = hass.data.setdefault(controller_mod.DOMAIN, {})
    domain_data.setdefault(controller_mod.DATA_MEDIA_SESSIONS, {})[
        "entry-1"
    ] = manager
    domain_data.setdefault(controller_mod.DATA_MEDIA_TRANSPORTS, {})[
        "entry-1"
    ] = transport
    token, _session = controller.sessions.create(424242, 12345678)

    async def open_sdp(_source):
        return _AsyncUnitSource(
            [unit async for unit in _single_webcodecs_unit(_source)]
        )

    monkeypatch.setattr(
        views_mod.webcodecs_mod,
        "open_h264_sdp_access_unit_source",
        open_sdp,
    )
    view = views_mod.MiniAppCameraWebCodecsView(controller)

    with _MSEWebSocketPatch(
        monkeypatch,
        _FakeWSMessage(
            views_mod.WSMsgType.TEXT, '{"type":"webcodecs","value":"h264"}'
        ),
        messages=(_FakeWSMessage(views_mod.WSMsgType.CLOSE),),
    ):
        asyncio.run(
            view.get(_mse_request(controller, token), "camera.comelit_entrance")
        )

    assert events == [
        "pause",
        "transport_start",
        "transport_stop",
        "release_proof",
        "resume",
    ]
    assert listener.proofs == [
        {
            "phase": "stopping",
            "transport_active": False,
            "leases_empty": True,
            "teardown_confirmed": True,
        }
    ]
    assert transport.active is False
    assert manager.phase == "inactive"
    assert manager.active is False


def test_webcodecs_handler_cancellation_still_releases_the_lease(
    monkeypatch, caplog
):
    """Cancelling the request must not skip the lease hand-back."""

    controller, hass = _controller(surveillance_label="Outside")
    manager, transport = _install_webcodecs_entrance_runtime(hass)
    token, _session = controller.sessions.create(424242, 12345678)
    source = _EndlessUnitSource()
    started = asyncio.Event()
    finished = asyncio.Event()
    original_release = manager.async_release

    async def slow_release(*, reason):
        started.set()
        await asyncio.sleep(0.2)
        result = await original_release(reason=reason)
        finished.set()
        return result

    monkeypatch.setattr(manager, "async_release", slow_release)

    async def open_sdp(_source):
        return source

    monkeypatch.setattr(
        views_mod.webcodecs_mod,
        "open_h264_sdp_access_unit_source",
        open_sdp,
    )
    view = views_mod.MiniAppCameraWebCodecsView(controller)

    async def run():
        task = asyncio.ensure_future(
            view.get(_mse_request(controller, token), "camera.comelit_entrance")
        )
        await asyncio.wait_for(started.wait(), timeout=2.0)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        # Observed immediately after the handler unwound: the children must
        # already be signalled, otherwise they outlive their owner.
        leftover = [
            pending
            for pending in asyncio.all_tasks()
            if "produce_units" in repr(pending.get_coro())
        ]
        closed_at_cancel = source.closed
        await asyncio.wait_for(finished.wait(), timeout=2.0)
        return leftover, closed_at_cancel

    with caplog.at_level(
        logging.INFO, logger="custom_components.comelit.miniapp.views"
    ):
        with _MSEWebSocketPatch(
            monkeypatch,
            _FakeWSMessage(
                views_mod.WSMsgType.TEXT, '{"type":"webcodecs","value":"h264"}'
            ),
            messages=(_FakeWSMessage(views_mod.WSMsgType.CLOSE),),
        ):
            leftover, closed_at_cancel = asyncio.run(run())

    assert leftover == []
    assert closed_at_cancel is True
    assert manager.release_calls == ["miniapp_webcodecs"]
    assert manager.phase == "inactive"
    assert transport.active is False
    # Cancellation must not orphan the producer: its close ran, so the PyAV
    # owner got its queued close instead of holding the source forever.
    assert source.closed is True
    messages = [record.getMessage() for record in caplog.records]
    assert any(
        "COMELIT_MINIAPP_WEBCODECS_CLOSE_TEARDOWN" in message
        and "phase=handler_cancelled" in message
        for message in messages
    )


def test_webcodecs_release_that_outlives_the_budget_keeps_the_channel_busy(
    monkeypatch, caplog
):
    controller, hass = _controller(surveillance_label="Outside")
    manager, transport = _install_webcodecs_entrance_runtime(hass)
    token, _session = controller.sessions.create(424242, 12345678)
    original_release = manager.async_release
    release_calls: list[str] = []
    release_started = asyncio.Event()
    allow_release_finish = asyncio.Event()

    async def stuck_release(*, reason):
        release_calls.append(reason)
        manager.phase = "stopping"
        manager.active = False
        release_started.set()
        await allow_release_finish.wait()
        return await original_release(reason=reason)

    monkeypatch.setattr(manager, "async_release", stuck_release)
    monkeypatch.setattr(
        views_mod.webcodecs_mod,
        "WEBCODECS_RELEASE_JOIN_SECONDS",
        0.05,
        raising=False,
    )
    monkeypatch.setattr(
        controller_mod, "_WEBCODECS_HLS_FALLBACK_CLEANUP_SECONDS", 0.05
    )

    async def open_sdp(_source):
        return _AsyncUnitSource(
            [unit async for unit in _single_webcodecs_unit(_source)]
        )

    monkeypatch.setattr(
        views_mod.webcodecs_mod,
        "open_h264_sdp_access_unit_source",
        open_sdp,
    )
    _CaptureWebSocket.instances = []
    view = views_mod.MiniAppCameraWebCodecsView(controller)

    async def run():
        registry = views_mod.webcodecs_mod.SESSION_REGISTRY
        assert registry.active_count() == 0
        try:
            with caplog.at_level(
                logging.INFO, logger="custom_components.comelit.miniapp.views"
            ):
                with _MSEWebSocketPatch(
                    monkeypatch,
                    _FakeWSMessage(
                        views_mod.WSMsgType.TEXT,
                        '{"type":"webcodecs","value":"h264"}',
                    ),
                    messages=(_FakeWSMessage(views_mod.WSMsgType.CLOSE),),
                ):
                    await asyncio.wait_for(
                        view.get(
                            _mse_request(controller, token),
                            "camera.comelit_entrance",
                        ),
                        timeout=2.0,
                    )
            await asyncio.wait_for(release_started.wait(), timeout=1.0)
            assert release_calls == ["miniapp_webcodecs"]
            assert manager.phase == "stopping"
            assert transport.active is True
            assert registry.active_count() == 1
            messages = [record.getMessage() for record in caplog.records]
            assert any(
                "COMELIT_MINIAPP_WEBCODECS_CLOSE_TEARDOWN" in message
                and "phase=release_join_timeout" in message
                for message in messages
            )

            # Preserve the second-owner refusal while release remains blocked.
            with pytest.raises(controller_mod.MiniAppOperationError) as exc:
                await controller.acquire_webcodecs_entrance(
                    controller.get_webcodecs_camera_target("camera.comelit_entrance")
                )
            assert str(exc.value) == "intercom_media_busy"
            assert manager.acquire_calls == [("entrance", "miniapp_webcodecs")]
            assert registry.active_count() == 1
        finally:
            # Always finish the fake release and drain the registry in this
            # event loop, even when an assertion above fails.
            allow_release_finish.set()
            current = asyncio.current_task()
            pending = [task for task in asyncio.all_tasks() if task is not current]
            await asyncio.wait_for(
                asyncio.gather(*pending, return_exceptions=True), timeout=1.0
            )
            await asyncio.sleep(0)
        assert registry.active_count() == 0
        assert manager.release_calls == ["miniapp_webcodecs"]
        assert manager.phase == "inactive"
        assert manager.active is False
        assert transport.active is False
        assert not [
            task for task in asyncio.all_tasks()
            if task is not current and not task.done()
        ]

    asyncio.run(run())

class _CancelTolerantWatcherSocket(_CaptureWebSocket):
    """Receive side that ignores the first cancellation for a short window."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.watch_started = asyncio.Event()

    async def __anext__(self):
        self.watch_started.set()
        try:
            await asyncio.sleep(0.35)
        except asyncio.CancelledError:
            # Mirrors an aiohttp receive that needs a moment to unwind.
            await asyncio.sleep(0.35)
            raise StopAsyncIteration
        return _FakeWSMessage(views_mod.WSMsgType.CLOSE)


class _SlowCloseUnitSource(_AsyncUnitSource):
    """Delivers one unit, fails, then needs time to close."""

    def __init__(self, units):
        super().__init__(units)
        self.events: list[str] = []

    async def __anext__(self):
        if self.units:
            return self.units.pop(0)
        raise webcodecs_mod.WebCodecsSourceError("source_open_failed")

    async def aclose(self):
        deadline = time.monotonic() + 0.3
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                await asyncio.sleep(remaining)
            except asyncio.CancelledError:
                continue
        self.closed = True
        self.events.append("source_closed")


def test_webcodecs_cancellation_during_watcher_join_still_stops_the_producer(
    monkeypatch, caplog
):
    """The last teardown await must not orphan the producer either."""

    controller, hass = _controller(surveillance_label="Outside")
    manager, transport = _install_webcodecs_entrance_runtime(hass)
    token, _session = controller.sessions.create(424242, 12345678)
    source = _SlowCloseUnitSource(
        [
            webcodecs_mod.H264AccessUnit(
                payload=b"\x00\x00\x00\x01\x65\x88",
                keyframe=True,
                media_pts_us=33333,
                codec="avc1.640029",
            )
        ]
    )
    release_started = asyncio.Event()
    original_release = manager.async_release

    async def release(*, reason):
        release_started.set()
        return await original_release(reason=reason)

    monkeypatch.setattr(manager, "async_release", release)

    async def open_sdp(_source):
        return source

    monkeypatch.setattr(
        views_mod.webcodecs_mod,
        "open_h264_sdp_access_unit_source",
        open_sdp,
    )
    _CaptureWebSocket.instances = []
    _CancelTolerantWatcherSocket.next_first = _FakeWSMessage(
        views_mod.WSMsgType.TEXT, '{"type":"webcodecs","value":"h264"}'
    )
    monkeypatch.setattr(
        views_mod.web, "WebSocketResponse", _CancelTolerantWatcherSocket
    )
    view = views_mod.MiniAppCameraWebCodecsView(controller)

    async def run():
        task = asyncio.ensure_future(
            view.get(_mse_request(controller, token), "camera.comelit_entrance")
        )
        await asyncio.wait_for(release_started.wait(), timeout=2.0)
        # The release is done; the handler is inside the watcher join.
        await asyncio.sleep(0.05)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        leftover = [
            pending
            for pending in asyncio.all_tasks()
            if "produce_units" in repr(pending.get_coro())
        ]
        closed_at_cancel = source.closed
        await asyncio.sleep(0.4)
        return leftover, closed_at_cancel

    with caplog.at_level(
        logging.INFO, logger="custom_components.comelit.miniapp.views"
    ):
        leftover, closed_at_cancel = asyncio.run(run())

    assert leftover == []
    assert closed_at_cancel is True
    assert manager.release_calls == ["miniapp_webcodecs"]
    messages = [record.getMessage() for record in caplog.records]
    assert any(
        "COMELIT_MINIAPP_WEBCODECS_CLOSE_TEARDOWN" in message
        and "phase=handler_cancelled" in message
        for message in messages
    )


def test_attached_hls_idle_listener_refuses_without_starting_native_bridge():
    """#356: listener READY alone must never bootstrap an attached call."""
    controller, hass = _controller(surveillance_label="Outside")
    coordinator = _install_attached_ring_coordinator(hass)
    token, session = controller.sessions.create(424242, 12345678)

    async def run():
        with pytest.raises(
            controller_mod.MiniAppOperationError,
            match="attached_media_not_active",
        ):
            await controller.async_attached_viewer_event(
                token, session, action="open", viewer_id="viewer_no_call"
            )
        with pytest.raises(
            controller_mod.MiniAppOperationError,
            match="attached_media_not_active",
        ):
            await controller.async_create_camera_media(
                token, session, "camera.comelit_entrance"
            )

    asyncio.run(run())
    assert coordinator.attached_transport.start_calls == 0
    assert coordinator.attached_transport.stop_calls == 0
    assert coordinator.attached_session.status()["leases"] == {}
    assert coordinator.attached_provider.consumers == {}
    assert coordinator.attached_provider.events == []
    assert controller._attached_viewers == {}
    assert controller._miniapp_attached_resource is None
    assert coordinator.requests == []


def test_attached_hls_native_release_wins_acquire_race_no_rebootstrap():
    """The join-only check must occur after the native owner's release lock."""
    controller, hass = _controller(surveillance_label="Outside")
    coordinator = _install_attached_ring_coordinator(hass)
    token, session = controller.sessions.create(424242, 12345678)
    native = coordinator.attached_session

    async def run():
        await native.async_acquire(panel="entrance", reason="camera_view")
        async with native._lock:
            native_release = asyncio.create_task(
                native.async_release(reason="camera_view")
            )
            await asyncio.sleep(0)
            viewer_join = asyncio.create_task(
                controller.async_attached_viewer_event(
                    token, session, action="open", viewer_id="viewer_race1"
                )
            )
            await asyncio.sleep(0)
        await native_release
        with pytest.raises(
            controller_mod.MiniAppOperationError,
            match="attached_media_not_active",
        ):
            await viewer_join

    asyncio.run(run())
    assert coordinator.attached_transport.start_calls == 1
    assert coordinator.attached_transport.stop_calls == 1
    assert coordinator.attached_session.status()["leases"] == {}
    assert coordinator.attached_provider.consumers == {}
    assert controller._miniapp_attached_resource is None
    assert controller._attached_viewers == {}


def test_attached_hls_stale_remote_channel_rejects_new_viewer_and_heartbeat():
    """A retained HLS refcount/SDP does not prove the native call stays open."""
    controller, hass = _controller(surveillance_label="Outside")
    coordinator = _install_attached_ring_coordinator(hass, inbound_call=True)
    token, session = controller.sessions.create(424242, 12345678)

    async def run():
        await controller.async_attached_viewer_event(
            token, session, action="open", viewer_id="viewer_owner1"
        )
        assert coordinator.attached_provider.consumers == {
            "miniapp_attached_view": 1
        }
        coordinator.attached_transport.active = False
        with pytest.raises(
            controller_mod.MiniAppOperationError,
            match="attached_media_not_active",
        ):
            await controller.async_attached_viewer_event(
                token, session, action="open", viewer_id="viewer_late1"
            )
        with pytest.raises(
            controller_mod.MiniAppOperationError,
            match="attached_media_not_active",
        ):
            await controller.async_attached_viewer_event(
                token, session, action="heartbeat", viewer_id="viewer_owner1"
            )
        with pytest.raises(
            controller_mod.MiniAppOperationError,
            match="attached_media_not_active",
        ):
            await controller.async_create_camera_media(
                token, session, "camera.comelit_entrance"
            )
        # Explicit viewer close still cleans up only its own lease.
        await controller.async_attached_viewer_event(
            token, session, action="close", viewer_id="viewer_owner1"
        )

    asyncio.run(run())
    assert coordinator.attached_transport.start_calls == 0
    assert coordinator.attached_provider.consumers == {}
    assert coordinator.attached_provider.release_calls == ["miniapp_attached_view"]
    assert controller._miniapp_attached_resource is None
    assert controller._attached_viewers == {}


def test_attached_hls_remote_close_during_activation_releases_miniapp_only(monkeypatch):
    """An active call can end while stream/activation awaits finish."""
    controller, hass = _controller(surveillance_label="Outside")
    coordinator = _install_attached_ring_coordinator(hass, inbound_call=True)
    token, session = controller.sessions.create(424242, 12345678)
    transport = coordinator.attached_transport
    original_activate = transport.async_activate_miniapp_output

    async def close_remote_during_activation():
        await original_activate()
        transport.active = False

    monkeypatch.setattr(
        transport, "async_activate_miniapp_output", close_remote_during_activation
    )

    async def run():
        with pytest.raises(
            controller_mod.MiniAppOperationError,
            match="attached_media_not_active",
        ):
            await controller.async_attached_viewer_event(
                token, session, action="open", viewer_id="viewer_remote_close"
            )

    asyncio.run(run())
    assert transport.start_calls == 0
    assert transport.activate_miniapp_output_calls == 1
    assert transport.deactivate_miniapp_output_calls == 1
    assert not transport.miniapp_sink_active
    assert coordinator.attached_provider.release_calls == [
        "miniapp_attached_view"
    ]
    assert coordinator.attached_provider.consumers == {}
    assert coordinator.attached_session.status()["leases"] == {
        "camera_view": 1
    }
    assert controller._attached_viewers == {}
    assert controller._miniapp_attached_resource is None


def test_p134_entrance_lease_keeps_handoff_on_its_original_owner():
    from types import SimpleNamespace
    owner = SimpleNamespace(call_handoff=False)
    other = SimpleNamespace(call_handoff=True)
    transport = SimpleNamespace(preview_owner=owner, ring_observed=True)
    lease = controller_mod.MiniAppWebCodecsEntranceLease(
        manager=None, transport=transport, reason="miniapp_webcodecs"
    )
    transport.preview_owner = other
    assert not lease.call_handoff
    owner.call_handoff = True
    assert lease.call_handoff
    assert not lease.released



def test_p136_b01_real_preview_recovery_and_explicit_reopen(monkeypatch, tmp_path):
    _load_component_module = _load(ROOT / "tests/miniapp/tools/optionf_pr1a_replay.py", "_p136_optionf_replay")._load_component_module
    import test_miniapp_projection_gate as projection_gate
    runtime_mod = _load_component_module(str(ROOT), "runtime")
    transport_mod = _load_component_module(str(ROOT), "media_transport")
    manager_mod = _load_component_module(str(ROOT), "media_session")

    class Shim:
        running = True
        async def async_stop(self):
            self.running = False

    async def scenario(mode):
        controller, hass = _controller(surveillance_label="Outside")
        runtime = runtime_mod.ComelitRingRuntime(hass, None, entry=types.SimpleNamespace(),
                                              device_uuid="", vip_token="", oauth=None)
        commands = []
        readers = []
        def process():
            p = types.SimpleNamespace(stdout=asyncio.StreamReader(), returncode=None)
            def write(data):
                commands.append((p, data))
                action, generation = data.decode().split()
                if action == "open" and (mode != "detached" or len([d for _, d in commands if d.startswith(b"open ")]) > 1):
                    p.stdout.feed_data(f"P128_PREVIEW={generation} active\n".encode())
                elif action == "stop" and len([d for _, d in commands if d.startswith(b"open ")]) > 1:
                    p.stdout.feed_data(f"P128_PREVIEW={generation} released\n".encode())
            p.stdin = types.SimpleNamespace(is_closing=lambda: False, write=write)
            return p

        async def lines(p, *markers):
            p.stdout.feed_data(("\n".join(markers) + "\n").encode())
            await asyncio.sleep(0)

        async def start_child(p):
            runtime._process = p
            runtime._listener_ready.clear()
            runtime._preview_control_process = None
            reader = asyncio.create_task(runtime._async_read_output(p))
            readers.append(reader)
            await lines(p, "P135_TRANSPORT_GUARD=PASS", "P128_CONTROL_READY=true",
                        "P135_RESERVATION_RECOVERY=LOCAL_STALE_CLEARED", "V4_RING_LISTENER_READY=true")
            assert runtime.listener_ready
            return reader

        p1 = process()
        await start_child(p1)
        async def io_noop():
            return None
        def executor_job(*args):
            return asyncio.create_task(io_noop())
        transport = transport_mod.ComelitEntranceMediaTransport(
            types.SimpleNamespace(async_add_executor_job=executor_job), None,
            entry=None, device_uuid="", vip_token="", oauth=None, runtime=runtime,
        )
        async def shim_start():
            transport._video_recovery_shim = Shim()
        monkeypatch.setattr(transport, "_async_start_video_recovery_shim", shim_start)
        monkeypatch.setattr(type(transport), "local_sdp_ready", property(lambda self: self.active))
        class ListenerAdapter:
            media_paused = False
            @property
            def attached_media_busy(self):
                return runtime.attached_media_busy
        manager = manager_mod.ComelitMediaSessionManager(ListenerAdapter(), transport, requires_listener_pause=False,
                                                         recovery_timeout_seconds=0.02 if mode == "detached" else 20.0)
        domain = hass.data.setdefault(controller_mod.DOMAIN, {})
        domain.setdefault(controller_mod.DATA_MEDIA_SESSIONS, {})["entry-1"] = manager
        domain.setdefault(controller_mod.DATA_MEDIA_TRANSPORTS, {})["entry-1"] = transport
        camera = _camera_mod().ComelitEntranceCamera(manager, transport, media_provider=_FakeAttachedStreamProvider())
        camera.hass = hass
        monkeypatch.setattr(transport_mod, "_MEDIA_STATUS_NOTIFY_MIN_INTERVAL_SECONDS", 0.01)
        target = controller.get_webcodecs_camera_target("camera.comelit_entrance")
        seen = []
        remove = transport.async_add_status_listener(lambda: seen.append(manager.phase))
        remove_manager = manager.async_add_status_listener(lambda: seen.append(manager.phase))
        park_task = None
        old_binding = None
        try:
            # Bound only synthetic waits; production marker handling remains real.
            real_wait = runtime._async_wait_media_terminal
            async def short_wait(owner, timeout):
                return await real_wait(owner, timeout=0.5 if mode == "detached" else 0.01)
            monkeypatch.setattr(runtime, "_async_wait_media_terminal", short_wait)
            if mode == "detached":
                monkeypatch.setattr(transport_mod, "_MEDIA_STARTUP_WINDOW_SECONDS", 0.02)
                with pytest.raises(controller_mod.MiniAppOperationError):
                    await controller.acquire_webcodecs_entrance(target)
                lease = None
                old = runtime.preview_media_owner
                assert old is not None and manager._stop_task is not None
            else:
                lease = await controller.acquire_webcodecs_entrance(target)
                old = lease.native_owner
                assert old is not None and old.ready
                if mode == "local":
                    await camera._async_acquire_camera_view_media()
                    old_binding = camera._camera_view_binding()
                    await controller.async_park_webcodecs_entrance()
                    park_task = controller._webcodecs_entrance_park_task
                    assert park_task is not None
                await manager.async_force_stop(reason="test_timeout")
            assert manager.phase == "error" and not old.released
            assert not transport.preview_teardown_confirmed
            assert len([d for _, d in commands if d.startswith(b"open ")]) == 1
            with pytest.raises(controller_mod.MiniAppOperationError):
                await controller._await_webcodecs_manager_cleanup(manager)

            if mode == "local":
                await lines(p1, f"P128_PREVIEW={old.generation} uncertain")
                await lines(p1, f"P128_PREVIEW={old.generation} released")
                assert old.finished.is_set() and not old.released
                p2 = process()
                # READY while the old process is alive cannot authorize recovery.
                await start_child(p2)
                assert manager.phase == "error"
                p1.returncode = 1
                p1.stdout.feed_eof()
                await readers[0]
                # The actual recovery notification is driven by new READY after
                # old exit. Replace the impossible synthetic overlapping child.
                p2.returncode = 1
                p2.stdout.feed_eof()
                await readers[1]
                p2 = process()
                await start_child(p2)
                # A foreign marker cannot change the current proof.
                runtime._observe_media_control(p1, "P135_RESERVATION_RECOVERY=BLOCKED")
                assert transport.preview_local_recovery_confirmed
                assert not transport.preview_teardown_confirmed
                # Explicitly test incomplete local cleanup and lost control.
                transport._preview_cleanup_complete = False
                assert manager.phase == "error"
                transport._preview_cleanup_complete = True
                p2.stdin.is_closing = lambda: True
                assert manager.phase == "error"
                p2.stdin.is_closing = lambda: False
                # A competing attached owner permits a join-only projection,
                # but never an ordinary OPEN.
                await lines(p2, "P128_ATTACHED_OWNER=9", "P128_ATTACHED_ACTIVE=9")
                assert manager.phase == "inactive"
                with pytest.raises(manager_mod.ComelitMediaSessionError, match="attached_inbound_media_busy"):
                    await manager.async_acquire(panel="entrance", reason="test_competing_open")
                await lines(p2, "P128_ATTACHED_TERMINAL=9")
                # Recovery must not falsely certify unload/remote teardown.
                with pytest.raises(transport_mod.ComelitMediaTransportError):
                    await manager.async_shutdown()
                assert not old.released
            else:
                # Late real terminal on the same live transport.
                await lines(p1, f"P128_PREVIEW={old.generation} released")
                if mode == "detached":
                    pending = manager._stop_task
                    if pending is not None:
                        await asyncio.wait_for(asyncio.shield(pending), timeout=1)
                    await asyncio.sleep(0)
                    assert manager._stop_task is None and transport.preview_owner is None
                assert old.released and transport.preview_teardown_confirmed
                assert not transport.preview_local_recovery_confirmed
            assert manager.phase == "inactive"
            await asyncio.sleep(0.03)
            assert seen and seen[-1] == "inactive"
            assert manager.status()["leases"] == {}
            assert manager.last_error is not None
            assert not manager.active
            attrs = camera.extra_state_attributes
            assert attrs["media_phase"] == "inactive" and attrs["media_active"] is False
            hass.states._values["camera.comelit_entrance"] = FakeState("idle", attrs)
            hass.states._values["sensor.comelit_call_state"] = FakeState("idle", {"media_attached": False})
            _, session = controller.sessions.create(424242, 12345678, now=1_800_000_000)
            case = {"name": mode, "bootstrap": controller.bootstrap(session), "state": controller.state_payload()}
            rows = projection_gate._run_card([case], tmp_path)
            assert rows[0]["before"]["disabled"] is False and rows[0]["viewerOpen"] is False
            assert len([d for _, d in commands if d.startswith(b"open ")]) == 1
            second = await controller.acquire_webcodecs_entrance(target)
            assert second.native_owner is not old and manager.active
            assert len([d for _, d in commands if d.startswith(b"open ")]) == 2
            if lease is not None:
                await lease.release()  # stale old handle must not stop new owner
            if old_binding is not None:
                assert park_task.done() and not controller._webcodecs_entrance_park_held
                assert not camera._camera_view_is_active()
                await camera._async_acquire_camera_view_media()
                assert camera._camera_view_is_active()
                assert not await camera._async_end_camera_view("stale_reset", expected=old_binding)
                assert camera._camera_view_is_active()
                await camera._async_release_camera_view_media()
            assert manager.active and manager.status()["leases"] == {"miniapp_webcodecs": 1}
            await second.release()
            assert manager.phase == "inactive"
            assert second.native_owner.released
            if mode == "local":
                assert not old.released
            assert len([d for _, d in commands if d.startswith(b"stop ")]) == 2
        finally:
            remove()
            remove_manager()
            if park_task is not None and not park_task.done():
                park_task.cancel()
                await asyncio.gather(park_task, return_exceptions=True)
            assert not runtime._status_listeners
            for reader in readers:
                if not reader.done():
                    reader.cancel()
                await asyncio.gather(reader, return_exceptions=True)
            for task in (manager._expiry_task, manager._watchdog_task, manager._stop_task):
                if task is not None and not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)

    for mode in ("local", "terminal", "detached"):
        asyncio.run(scenario(mode))


def test_p136_b01_admission_requires_ordered_exact_child_evidence():
    _load_component_module = _load(ROOT / "tests/miniapp/tools/optionf_pr1a_replay.py", "_p136_optionf_replay")._load_component_module
    runtime_mod = _load_component_module(str(ROOT), "runtime")
    async def run():
        runtime = runtime_mod.ComelitRingRuntime(None, None, entry=None, device_uuid="", vip_token="", oauth=None)
        old_process = types.SimpleNamespace(returncode=1)
        old = runtime_mod.NativeMediaReservation(old_process, 1)
        old.finish(released=False)
        runtime._preview_owner = old
        p = types.SimpleNamespace(returncode=None, stdin=types.SimpleNamespace(is_closing=lambda: False, write=lambda data: None))
        runtime._process = p
        runtime._listener_ready.set()
        def observe(*markers):
            for marker in markers:
                runtime._observe_media_control(p, marker)
        observe("P128_CONTROL_READY=true", "V4_RING_LISTENER_READY=true")
        assert not runtime.preview_local_recovery_confirmed(old)
        with pytest.raises(runtime_mod.ComelitRingRuntimeError):
            runtime.request_preview(lambda line: None)
        # A foreign child, incomplete proof, and a blocked result cannot grant recovery.
        runtime._observe_media_control(old_process, "P135_TRANSPORT_GUARD=PASS")
        observe("P135_RESERVATION_RECOVERY=BLOCKED", "V4_RING_LISTENER_READY=true")
        assert not runtime.preview_local_recovery_confirmed(old)
        p = types.SimpleNamespace(returncode=None, stdin=types.SimpleNamespace(is_closing=lambda: False, write=lambda data: None))
        runtime._process = p
        observe("P135_TRANSPORT_GUARD=PASS", "P128_CONTROL_READY=true", "P135_RESERVATION_RECOVERY=NO_STALE")
        assert not runtime.preview_local_recovery_confirmed(old)
        observe("V4_RING_LISTENER_READY=true")
        assert runtime.preview_local_recovery_confirmed(old)
        runtime._stop_unconfirmed = True
        assert not runtime.preview_local_recovery_confirmed(old)
        runtime._stop_unconfirmed = False
        runtime._stopping = True
        assert not runtime.preview_local_recovery_confirmed(old)
        runtime._stopping = False
        new = runtime.request_preview(lambda line: None)
        assert new is not old and not old.released
        observe("V4_RING_LISTENER_READY=true")
        assert not runtime.preview_local_recovery_confirmed(new)
        assert not runtime.preview_local_recovery_confirmed(old)
        with pytest.raises(runtime_mod.ComelitRingRuntimeError):
            runtime.request_preview(lambda line: None)
    asyncio.run(run())

def test_p136_b02_actual_supervisor_reconnect_call_sensor_and_explicit_reopen(monkeypatch, tmp_path):
    # Real runtime lifecycle, supervisor, sensor, manager, controller and card.
    # Only child I/O, HA state store, P2P/bootstrap I/O and local RTP are fakes.
    loader = _load(ROOT / "tests/miniapp/tools/optionf_pr1a_replay.py",
                   "_p136_b02_replay")._load_component_module
    import test_miniapp_projection_gate as projection_gate
    runtime_mod = loader(str(ROOT), "runtime")
    supervisor_mod = loader(str(ROOT), "supervisor")
    transport_mod = loader(str(ROOT), "media_transport")
    manager_mod = loader(str(ROOT), "media_session")
    sensor_stub = types.ModuleType("homeassistant.components.sensor")
    sensor_stub.SensorDeviceClass = types.SimpleNamespace(ENUM="enum")
    sensor_stub.SensorEntity = object
    entity_stub = types.ModuleType("homeassistant.helpers.entity")
    entity_stub.EntityCategory = types.SimpleNamespace(DIAGNOSTIC="diagnostic")
    monkeypatch.setitem(sys.modules, sensor_stub.__name__, sensor_stub)
    monkeypatch.setitem(sys.modules, entity_stub.__name__, entity_stub)
    sensor_mod = loader(str(ROOT), "sensor")
    monkeypatch.setattr(supervisor_mod, "POLL_INTERVAL_SECONDS", 0.005)
    monkeypatch.setattr(supervisor_mod, "RECONNECT_INITIAL_DELAY_SECONDS", 0.02)
    monkeypatch.setattr(supervisor_mod, "RECONNECT_MAX_DELAY_SECONDS", 0.04)
    monkeypatch.setattr(supervisor_mod, "RECONNECT_NORMAL_DELAY_SECONDS", 0.02)
    monkeypatch.setattr(transport_mod, "_MEDIA_STATUS_NOTIFY_MIN_INTERVAL_SECONDS", 0.005)
    monkeypatch.setattr(runtime_mod, "transform_offer", lambda _: b"synthetic")

    async def fake_cloud(*args, **kwargs):
        return object()
    monkeypatch.setattr(runtime_mod, "async_negotiate_p2p", fake_cloud)

    class Shim:
        running = True
        async def async_stop(self):
            self.running = False

        def diagnostics(self):
            # Real camera state projection also runs during active media;
            # model the local RTP shim diagnostics, not the projection itself.
            return types.SimpleNamespace(
                running=self.running, input_packets=0, output_packets=0,
                eligible_nonidr_i_count=0, injected_count=0,
                existing_recovery_count=0, idr_count=0,
                unsupported_packet_count=0, malformed_count=0, last_error=None,
            )

    async def scenario(with_preview):
        controller, hass = _controller(surveillance_label="Outside")
        children, commands, tasks, events, states_seen = [], [], [], [], []
        def task_factory(_hass, coro, name):
            task = asyncio.create_task(coro, name=name)
            tasks.append(task)
            return task
        entry = types.SimpleNamespace(entry_id="entry-1",
                                      async_create_background_task=task_factory)
        hass.config = types.SimpleNamespace(path=lambda *parts: str(tmp_path.joinpath(*parts)))
        hass.bus = types.SimpleNamespace(async_fire=lambda kind, data: events.append((kind, data)))
        hass.async_create_task = lambda coro, *args: asyncio.create_task(coro)

        class Child:
            def __init__(self):
                self.stdout = asyncio.StreamReader()
                self.returncode = None
                self.exited = asyncio.Event()
                self.negotiated = asyncio.Event()
                self.stdin = types.SimpleNamespace(is_closing=lambda: False, write=self.write)
            def lines(self, *markers):
                self.stdout.feed_data(("\n".join(markers) + "\n").encode())
            async def wait(self):
                await self.exited.wait()
                return self.returncode
            def exit(self, rc):
                if self.returncode is None:
                    self.returncode = rc
                    self.stdout.feed_eof()
                    self.exited.set()
            def terminate(self):
                self.exit(1)
            def kill(self):
                self.exit(1)
            def write(self, data):
                commands.append((self, data))
                action, generation = data.decode().split()
                if action == "open":
                    self.lines(f"P128_PREVIEW={generation} active")
                elif action == "stop":
                    self.lines(f"P128_PREVIEW={generation} released")
                else:
                    raise AssertionError("unexpected command")

        async def spawn(*args, **kwargs):
            child = Child()
            children.append(child)
            if len(children) == 2:
                # An intermediate reconnect dies before offer/READY. It must
                # not overwrite the original failed call's child or identity.
                child.exit(1)
            else:
                child.lines("P135_TRANSPORT_GUARD=PASS",
                            "P128_CONTROL_READY=true", "ICE_GATHER=PASS")
            return child

        async def job(fn, *args):
            if fn is runtime_mod._read_offer:
                return b"synthetic"
            if fn is runtime_mod._write_remote:
                children[-1].negotiated.set()
            if fn is runtime_mod._touch_stop:
                children[-1].exit(0)
            return None

        def executor(fn, *args):
            return asyncio.create_task(job(fn, *args))
        hass.async_add_executor_job = executor
        monkeypatch.setattr(runtime_mod.asyncio, "create_subprocess_exec", spawn)
        runtime = runtime_mod.ComelitRingRuntime(
            hass, None, entry=entry, device_uuid="", vip_token="",
            oauth=types.SimpleNamespace(async_get_access_token=lambda: fake_cloud()),
        )
        supervisor = supervisor_mod.ComelitRuntimeSupervisor(hass, runtime, entry=entry)
        sensor = sensor_mod.ComelitCallStateSensor(runtime)
        transport = transport_mod.ComelitEntranceMediaTransport(
            hass, None, entry=entry, device_uuid="", vip_token="", oauth=None, runtime=runtime
        )
        async def shim_start():
            transport._video_recovery_shim = Shim()
        monkeypatch.setattr(transport, "_async_start_video_recovery_shim", shim_start)
        monkeypatch.setattr(type(transport), "local_sdp_ready", property(lambda self: self.active))
        manager = manager_mod.ComelitMediaSessionManager(
            supervisor, transport, requires_listener_pause=False,
        )
        domain = hass.data.setdefault(controller_mod.DOMAIN, {})
        domain.setdefault(controller_mod.DATA_MEDIA_SESSIONS, {})["entry-1"] = manager
        domain.setdefault(controller_mod.DATA_MEDIA_TRANSPORTS, {})["entry-1"] = transport
        camera = _camera_mod().ComelitEntranceCamera(
            manager, transport, media_provider=_FakeAttachedStreamProvider()
        )
        camera.hass = hass
        camera.stream = None
        camera._create_stream_lock = None
        camera._automatic_start_ready = True
        target = controller.get_webcodecs_camera_target("camera.comelit_entrance")

        def project():
            hass.states._values["sensor.comelit_call_state"] = FakeState(
                sensor.native_value, sensor.extra_state_attributes
            )
            hass.states._values["camera.comelit_entrance"] = FakeState(
                "idle", camera.extra_state_attributes
            )
            states_seen.append(sensor.native_value)

        remove_sensor = runtime.async_add_status_listener(project)
        remove_transport = transport.async_add_status_listener(project)
        remove_manager = manager.async_add_status_listener(project)

        async def until(predicate):
            async def poll():
                while not predicate():
                    await asyncio.sleep(0.002)
            await asyncio.wait_for(poll(), 3)

        def ring(child, generation):
            child.lines(f"P128_RING_ADOPTED={generation}",
                        "V4_RING_OBSERVED=true", "V4_RING_DIRECTION=DEVICE_TO_CLIENT",
                        "V4_RING_KIND=CALL_INIT", "V4_RING_DOOR=entrance",
                        "V4_RING_SOURCE=00000643", "V4_RING_RAW_PAYLOAD_EMITTED=false")

        def opens():
            return sum(data.startswith(b"open ") for _, data in commands)

        old_lease = None
        try:
            await supervisor.async_start()
            await until(lambda: len(children) >= 1 and children[0].negotiated.is_set())
            old = children[0]
            old.lines("P135_RESERVATION_RECOVERY=NO_STALE", "V4_RING_LISTENER_READY=true")
            await until(lambda: runtime.listener_ready)
            if with_preview:
                old_lease = await controller.acquire_webcodecs_entrance(target)
            ring(old, 1)
            await until(lambda: sensor.native_value == "ringing")
            old_status = sensor.extra_state_attributes
            first_ring_index = states_seen.index("ringing")
            old.lines("P136_LISTENER_ROTATION=BOUND_EXPIRED")
            old.exit(1)
            await until(lambda: sensor.native_value == "error")
            assert sensor.extra_state_attributes["last_error"] == "listener_failure"
            if with_preview:
                await manager.async_force_stop(reason="synthetic_loss")
                assert not old_lease.native_owner.released
            await until(lambda: len(children) >= 3 and children[2].negotiated.is_set())
            new = children[2]
            assert supervisor.reconnect_count >= 2
            assert sensor.native_value == "error"
            assert runtime._call_transport_process is old
            assert not manager.call_recovery_admission_confirmed
            with pytest.raises(controller_mod.MiniAppOperationError):
                await controller.acquire_webcodecs_entrance(target)
            expected = int(with_preview)
            assert opens() == expected
            new.lines("P135_RESERVATION_RECOVERY=LOCAL_STALE_CLEARED",
                      "V4_RING_LISTENER_READY=true")
            await until(lambda: manager.call_recovery_admission_confirmed)
            await until(lambda: hass.states.get("camera.comelit_entrance").attributes[
                "media_recovery_admitted"] is True)
            assert sensor.native_value == "error"
            assert all(sensor.extra_state_attributes[k] == old_status[k]
                       for k in ("panel", "event_id", "started_at"))
            assert "idle" not in states_seen[first_ring_index:]
            assert opens() == expected
            _, session = controller.sessions.create(424242, 12345678, now=1_800_000_000)
            case = {"name": "recovered-call", "bootstrap": controller.bootstrap(session),
                    "state": controller.state_payload()}
            assert case["state"]["states"]["sensor.comelit_call_state"]["state"] == "error"
            rows = projection_gate._run_card([case], tmp_path)
            assert rows[0]["before"]["disabled"] is False and rows[0]["viewerOpen"] is False

            # Stale projection is not authority: lose the proof/identity or
            # cleanup after the card received the valid snapshot.
            proof = runtime._preview_admission_proof
            for field, value in (("_preview_admission_proof", (new, "blocked")),
                                 ("_call_transport_process", None),
                                 ("_call_transport_process", new),
                                 ("_stop_unconfirmed", True),
                                 ("_stopping", True)):
                previous = getattr(runtime, field)
                setattr(runtime, field, value)
                try:
                    assert not manager.call_recovery_admission_confirmed
                    with pytest.raises(manager_mod.ComelitMediaSessionError):
                        await manager.async_acquire(panel="entrance", reason="negative")
                finally:
                    setattr(runtime, field, previous)
            assert runtime._preview_admission_proof == proof
            old.returncode = None
            try:
                assert not manager.call_recovery_admission_confirmed
                with pytest.raises(manager_mod.ComelitMediaSessionError):
                    await manager.async_acquire(panel="entrance", reason="negative")
            finally:
                old.returncode = 1
            transport._preview_cleanup_complete = False
            try:
                assert not manager.call_recovery_admission_confirmed
                with pytest.raises(manager_mod.ComelitMediaSessionError):
                    await manager.async_acquire(panel="entrance", reason="negative")
            finally:
                transport._preview_cleanup_complete = True
            manager._shutdown_requested = True
            try:
                assert not manager.call_recovery_admission_confirmed
                with pytest.raises(manager_mod.ComelitMediaSessionError):
                    await manager.async_acquire(panel="entrance", reason="negative")
            finally:
                manager._shutdown_requested = False
            new.lines("P128_ATTACHED_OWNER=9", "P128_ATTACHED_ACTIVE=9")
            await until(lambda: runtime.attached_media_busy)
            assert not manager.call_recovery_admission_confirmed
            with pytest.raises(manager_mod.ComelitMediaSessionError):
                await manager.async_acquire(panel="entrance", reason="negative")
            new.lines("P128_ATTACHED_TERMINAL=9")
            await until(lambda: manager.call_recovery_admission_confirmed)
            assert opens() == expected

            lease = await controller.acquire_webcodecs_entrance(target)
            assert opens() == expected + 1 and manager.active
            if old_lease is not None:
                await old_lease.release()
                assert manager.active and not old_lease.native_owner.released
            await lease.release()
            assert lease.native_owner.released
            assert sensor.native_value == "error"
            assert manager.call_recovery_admission_confirmed
            # Second explicit HA stream request on the same recovered child.
            stream = await camera.async_create_stream()
            assert stream is not None and manager.active
            assert opens() == expected + 2 and runtime._process is new
            await camera._async_end_camera_view("test")
            assert manager.call_recovery_admission_confirmed
            assert sensor.native_value == "error"

            # A release for an old generation on the new child before a Ring
            # is not attributable; a new Ring replaces the unresolved call.
            new.lines("P128_CALL_RELEASED=1")
            await asyncio.sleep(0)
            assert sensor.native_value == "error"
            ring(new, 2)
            await until(lambda: sensor.native_value == "ringing")
            assert sensor.extra_state_attributes["event_id"] != old_status["event_id"]
            assert not manager.call_recovery_admission_confirmed
            with pytest.raises(runtime_mod.ComelitRingRuntimeError):
                runtime.request_preview(lambda _: None)
            new.lines("P128_CALL_RELEASED=1")
            await asyncio.sleep(0)
            assert sensor.native_value == "ringing"
            foreign = Child()
            foreign.lines("P128_CALL_RELEASED=2")
            foreign.exit(0)
            await runtime._async_read_output(foreign)
            assert sensor.native_value == "ringing"
            new.lines("P128_CALL_RELEASED=2")
            await until(lambda: sensor.native_value == "idle")
            ring(new, 3)
            await until(lambda: sensor.native_value == "ringing")
            last_call = sensor.extra_state_attributes["event_id"]
            await supervisor.async_stop()
            assert sensor.native_value == "error"
            assert sensor.extra_state_attributes["event_id"] == last_call
            assert not manager.call_recovery_admission_confirmed
            assert opens() == expected + 2
            assert sum(kind == runtime_mod.EVENT_RING for kind, _ in events) == 3
        finally:
            remove_sensor()
            remove_transport()
            remove_manager()
            monitor = camera._camera_view_monitor_task
            pending = [task for task in (supervisor._task, runtime._task,
                manager._expiry_task, manager._watchdog_task, manager._stop_task,
                monitor, *tasks) if task is not None and not task.done()]
            for child in children:
                child.exit(0)
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)

    for with_preview in (False, True):
        asyncio.run(scenario(with_preview))
