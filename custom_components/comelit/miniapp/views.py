from __future__ import annotations

import asyncio
import base64
from collections.abc import Callable
import contextlib
from functools import wraps
from http import HTTPStatus
import json
import logging
import time
from urllib.parse import urljoin
from uuid import uuid4

from aiohttp import ClientError, WSMsgType, web
from mashumaro import MissingField

from homeassistant.components.http import HomeAssistantView
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.network import NoURLAvailableError, get_url
from homeassistant.exceptions import HomeAssistantError
from webrtc_models import RTCIceCandidateInit

from ..const import CALL_STATE_ENTITY_ID, DOOR_ENTRANCE, DOOR_GATE
from .auth import TelegramAuthenticationError, validate_telegram_init_data
from .controller import (
    ComelitMiniAppController, MiniAppOperationError, MiniAppWebCodecsTarget,
)
from .diagnostics import (
    MiniAppDiagnosticsRateLimiter,
    MiniAppDiagnosticsError,
    format_go2rtc_state_json_line,
    format_go2rtc_state_line,
    format_go2rtc_ws_line,
    format_log_line,
    format_server_log_line,
    loads_limited,
)
from .go2rtc import MiniAppGo2RTCError
from .session import MiniAppSession, MiniAppSessionError
from .panel_audio import PANEL_AUDIO_MSG_LIMIT, PanelAudioPacer, parse_panel_audio
from . import webcodecs as webcodecs_mod


_LOGGER = logging.getLogger(__name__)
_WEBSOCKET_SEND_ERRORS = (ConnectionError, BrokenPipeError, RuntimeError) + (
    () if ClientError is Exception else (ClientError,)
)
COOKIE_NAME = "comelit_miniapp_session"
PANEL_COOKIE = "comelit_panel_device"
PANEL_SESSION_PATH = "/api/comelit/miniapp/panel/session"
AUTH_MAX_AGE_SECONDS = 300
AUTH_FUTURE_SKEW_SECONDS = 30
MAX_AUTH_BODY_BYTES = 20_000
MINIAPP_MARKER_HEADER = "X-Comelit-MiniApp-Request"
ACTION_NONCE_HEADER = "X-Comelit-Action-Nonce"
MSE_MAX_COMMAND_BYTES = 256
_MSE_CODECS = frozenset(
    {
        "avc1.640029",
        "avc1.64002a",
        "avc1.640033",
        "hvc1.1.6.l153.b0",
        "mp4a.40.2",
        "mp4a.40.5",
        "flac",
        "opus",
    }
)


def _security_headers(response: web.StreamResponse) -> web.StreamResponse:
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def _json_response(
    data: dict[str, object],
    *,
    status: int = HTTPStatus.OK,
) -> web.Response:
    return _security_headers(web.json_response(data, status=status))


class _MiniAppView(HomeAssistantView):
    requires_auth = False

    def __init__(self, controller: ComelitMiniAppController) -> None:
        self.controller = controller

    def _require_configured(self) -> None:
        if not self.controller.settings.configured:
            raise web.HTTPNotFound

    def _session_token(self, request: web.Request) -> str:
        return request.cookies.get(COOKIE_NAME, "")

    def _require_session(
        self, request: web.Request
    ) -> tuple[str, MiniAppSession]:
        self._require_same_origin(request)
        token = self._session_token(request)
        try:
            session = self.controller.sessions.get(token)
        except MiniAppSessionError as exc:
            # Do not raise HTTPUnauthorized here. Home Assistant's global
            # HTTP ban middleware treats raised 401 responses as failed HA
            # login attempts. Mini App sessions are integration-owned and an
            # expired/restarted WebView must not poison HA's IP-ban counter.
            raise web.HTTPForbidden from exc
        if not self.controller.session_is_allowed(session):
            self.controller.sessions.delete(token)
            raise web.HTTPForbidden
        return token, session

    @staticmethod
    def _require_same_origin(request: web.Request) -> None:
        site = request.headers.get("Sec-Fetch-Site")
        origin = request.headers.get("Origin")
        if site not in (None, "same-origin", "none") or (
            origin is not None and origin != f"{request.scheme}://{request.host}"
        ):
            raise web.HTTPForbidden

    @classmethod
    def _require_miniapp_marker(cls, request: web.Request) -> None:
        cls._require_same_origin(request)
        if request.headers.get(MINIAPP_MARKER_HEADER) != "1":
            raise web.HTTPForbidden


def _while_panel_authorized(handler, *, include_telegram: bool = False):
    """Bound existing viewers to current authorization without renewing leases."""
    @wraps(handler)
    async def guarded(self, request, *args, **kwargs):
        token, session = self._require_session(request)
        if session.panel_verifier is None and not include_telegram:
            return await handler(self, request, *args, **kwargs)

        loop = asyncio.get_running_loop()
        timer = None
        revoked = False
        task = asyncio.current_task()

        def check():
            nonlocal timer, revoked
            try:
                current = self.controller.sessions.get(token)
            except MiniAppSessionError:
                current = None
            if current is not session or not self.controller.session_is_allowed(session):
                revoked = True
                task.cancel()
            else:
                timer = loop.call_later(1, check)

        timer = loop.call_later(1, check)
        try:
            return await handler(self, request, *args, **kwargs)
        except asyncio.CancelledError:
            if not revoked:
                raise
            if (getattr(request, "get", lambda _key: False)("comelit_panel_response_started")
                and getattr(request, "transport", None)):
                request.transport.close()
            raise web.HTTPForbidden from None
        finally:
            timer.cancel()
    return guarded


def _while_miniapp_authorized(handler):
    return _while_panel_authorized(handler, include_telegram=True)


async def _read_auth_body(request: web.Request) -> dict:
    body = bytearray()
    while chunk := await request.content.read(4096):
        body.extend(chunk)
        if len(body) > MAX_AUTH_BODY_BYTES:
            raise web.HTTPRequestEntityTooLarge(
                max_size=MAX_AUTH_BODY_BYTES, actual_size=len(body)
            )
    try:
        payload = json.loads(body)
    except ValueError:
        raise web.HTTPBadRequest from None
    if not isinstance(payload, dict):
        raise web.HTTPBadRequest
    return payload


def _session_response(token: str, session: MiniAppSession) -> web.Response:
    response = _json_response({"authenticated": True, "expires_at": session.expires_at})
    response.set_cookie(
        COOKIE_NAME,
        token,
        max_age=max(0, session.expires_at - int(time.time())),
        httponly=True,
        secure=True,
        samesite="Strict",
        path="/api/comelit/miniapp",
    )
    return response


class MiniAppIndexView(_MiniAppView):
    url = "/api/comelit/miniapp"
    name = "api:comelit:miniapp:index"

    def __init__(
        self, controller: ComelitMiniAppController, frontend_url: str
    ) -> None:
        super().__init__(controller)
        self._frontend_url = frontend_url

    async def get(self, request: web.Request) -> web.StreamResponse:
        panel = request.query.get("host") == "panel"
        if panel:
            if self.controller.panel_scope is None:
                raise web.HTTPForbidden
        else:
            self._require_configured()
        try:
            html = await self.controller.hass.async_add_executor_job(
                self.controller.index_path.read_text, "utf-8"
            )
        except FileNotFoundError:
            raise web.HTTPNotFound from None

        response = _security_headers(
            web.Response(
                text=html.replace("__COMELIT_FRONTEND_URL__", self._frontend_url).replace(
                    "__COMELIT_TELEGRAM_SDK__",
                    "" if panel else
                    '<script src="https://telegram.org/js/telegram-web-app.js?63"></script>',
                ).replace("__COMELIT_HOST__", "panel" if panel else "telegram"),
                content_type="text/html",
            )
        )
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; "
            + ("script-src 'self'; " if panel else "script-src 'self' https://telegram.org; ")
            + ("frame-ancestors 'none'; " if panel else "")
            + "style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: blob:; "
            "media-src 'self' blob:; "
            "connect-src 'self'; "
            "object-src 'none'; base-uri 'none'; form-action 'none'"
        )
        return response


class MiniAppSessionView(_MiniAppView):
    url = "/api/comelit/miniapp/session"
    name = "api:comelit:miniapp:session"

    async def post(self, request: web.Request) -> web.Response:
        self._require_miniapp_marker(request)
        if not self.controller.settings.configured:
            raise web.HTTPForbidden
        payload = await _read_auth_body(request)
        init_data = payload.get("init_data")
        if not isinstance(init_data, str) or not init_data:
            raise web.HTTPBadRequest

        settings = self.controller.settings
        if not settings.configured:
            raise web.HTTPForbidden
        try:
            identity = validate_telegram_init_data(
                init_data,
                bot_id=settings.bot_id,
                allowed_user_ids=settings.allowed_user_ids,
                max_age_seconds=AUTH_MAX_AGE_SECONDS,
                future_skew_seconds=AUTH_FUTURE_SKEW_SECONDS,
            )
        except TelegramAuthenticationError as exc:
            # This is Telegram Mini App authentication, not Home Assistant
            # user authentication. Avoid HA's global raised-401 ban path.
            raise web.HTTPForbidden from exc

        token, session = self.controller.sessions.create(
            identity.user_id,
            settings.bot_id,
        )
        return _session_response(token, session)

    async def delete(self, request: web.Request) -> web.Response:
        self._require_miniapp_marker(request)
        token = self._session_token(request)
        if token:
            self.controller.sessions.delete(token)
        response = _json_response({"authenticated": False})
        response.del_cookie(COOKIE_NAME, path="/api/comelit/miniapp")
        return response


class MiniAppPanelSessionView(_MiniAppView):
    url = PANEL_SESSION_PATH
    name = "api:comelit:miniapp:panel_session"

    async def post(self, request: web.Request) -> web.Response:
        self._require_miniapp_marker(request)
        scope = self.controller.panel_scope
        if scope is None:
            raise web.HTTPForbidden
        payload = await _read_auth_body(request)
        if scope != self.controller.panel_scope:
            raise web.HTTPForbidden
        code = payload.get("code")
        try:
            if "code" in payload:
                credential = await self.controller.panel.pair(
                    self.controller.panel_store, scope, code if isinstance(code, str) else ""
                )
            else:
                credential = request.cookies.get(PANEL_COOKIE, "")
            verifier = await self.controller.panel.authenticate(
                self.controller.panel_store, scope, credential
            )
        except MiniAppSessionError:
            response = _json_response({"error": "panel_pairing_required"}, status=403)
            if "code" not in payload:
                response.del_cookie(PANEL_COOKIE, path=PANEL_SESSION_PATH)
            return response
        if scope != self.controller.panel_scope:
            raise web.HTTPForbidden

        token, session = self.controller.sessions.panel_session(verifier)
        response = _session_response(token, session)
        if "code" in payload:
            response.set_cookie(
                PANEL_COOKIE, credential, max_age=31536000, secure=True,
                httponly=True, samesite="Strict", path=PANEL_SESSION_PATH,
            )
        return response


class MiniAppPanelMuteView(_MiniAppView):
    url = "/api/comelit/miniapp/panel/mute"
    name = "api:comelit:miniapp:panel_mute"

    async def post(self, request: web.Request) -> web.Response:
        self._require_miniapp_marker(request)
        payload = await _read_auth_body(request)
        _, session = self._require_session(request)
        if session.panel_verifier is None:
            raise web.HTTPForbidden
        state = self.controller.hass.states.get(CALL_STATE_ENTITY_ID)
        event_id = payload.get("event_id")
        if (
            not isinstance(event_id, str) or not event_id
            or state is None or state.state != "ringing"
            or state.attributes.get("event_id") != event_id
        ):
            raise web.HTTPConflict
        self.controller.hass.bus.async_fire("comelit_panel_mute", {"event_id": event_id})
        return _json_response({"accepted": True})


class MiniAppPanelHomeView(_MiniAppView):
    url = "/api/comelit/miniapp/panel/home"
    name = "api:comelit:miniapp:panel_home"

    async def post(self, request: web.Request) -> web.Response:
        self._require_miniapp_marker(request)
        payload = await _read_auth_body(request)
        _, session = self._require_session(request)
        if session.panel_verifier is None:
            raise web.HTTPForbidden
        if payload != {}:
            raise web.HTTPBadRequest
        state = self.controller.hass.states.get(CALL_STATE_ENTITY_ID)
        if state is None or state.state != "idle" or state.attributes.get("event_id") is not None:
            raise web.HTTPConflict
        self.controller.hass.bus.async_fire("comelit_panel_home", {
            "idle_since": state.last_changed.isoformat(),
        })
        return _json_response({"accepted": True})


class MiniAppBootstrapView(_MiniAppView):
    url = "/api/comelit/miniapp/bootstrap"
    name = "api:comelit:miniapp:bootstrap"

    async def get(self, request: web.Request) -> web.Response:
        _token, session = self._require_session(request)
        return _json_response(self.controller.bootstrap(session))


class MiniAppStateView(_MiniAppView):
    url = "/api/comelit/miniapp/state"
    name = "api:comelit:miniapp:state"

    async def get(self, request: web.Request) -> web.Response:
        self._require_session(request)
        return _json_response(self.controller.state_payload())


class MiniAppDoorView(_MiniAppView):
    url = "/api/comelit/miniapp/door/{door}"
    name = "api:comelit:miniapp:door"

    async def post(self, request: web.Request, door: str) -> web.Response:
        self._require_miniapp_marker(request)
        token, _session = self._require_session(request)
        nonce = request.headers.get(ACTION_NONCE_HEADER, "")
        try:
            session = self.controller.sessions.consume_action_nonce(token, nonce)
        except MiniAppSessionError as exc:
            return _json_response(
                {"error": "invalid_action_nonce"},
                status=HTTPStatus.CONFLICT,
            )

        if door not in (DOOR_ENTRANCE, DOOR_GATE):
            raise web.HTTPNotFound

        try:
            await self.controller.async_press_door(door)
        except MiniAppOperationError as exc:
            return _json_response(
                {
                    "accepted": False,
                    "error": str(exc),
                    "action_nonce": session.action_nonce,
                },
                status=HTTPStatus.CONFLICT,
            )
        except HomeAssistantError:
            return _json_response(
                {
                    "accepted": False,
                    "error": "Home Assistant rejected the Door action",
                    "action_nonce": session.action_nonce,
                },
                status=HTTPStatus.BAD_GATEWAY,
            )

        return _json_response(
            {
                "accepted": True,
                "physical_effect_asserted": False,
                "action_nonce": session.action_nonce,
            }
        )


class MiniAppEntranceParkView(_MiniAppView):
    url = "/api/comelit/miniapp/entrance/park"
    name = "api:comelit:miniapp:entrance_park"

    async def post(self, request: web.Request) -> web.Response:
        self._require_miniapp_marker(request)
        _, session = self._require_session(request)
        event_id = request.query.get("event_id")

        def authorize_viewer_park() -> None:
            self._require_session(request)
            viewer = session.panel_entrance
            if viewer is None or viewer[1] != event_id or viewer[0].released:
                raise web.HTTPForbidden
            if event_id is not None and not self.controller.attached_may_end_call(
                viewer[0], for_park=True
            ):
                # A non-answering observer cannot extend a shared call lease.
                raise web.HTTPConflict

        try:
            kwargs = {"event_id": event_id} if event_id is not None else {}
            if session.panel_verifier is not None or event_id is not None:
                kwargs["authorize"] = authorize_viewer_park
            result = await self.controller.async_park_webcodecs_entrance(**kwargs)
        except MiniAppOperationError as exc:
            return _json_response(
                {"error": str(exc)},
                status=HTTPStatus.CONFLICT,
            )
        return _json_response(result)


class MiniAppCameraStreamView(_MiniAppView):
    url = r"/api/comelit/miniapp/camera/{entity_id}/stream"
    name = "api:comelit:miniapp:camera_stream"

    @_while_panel_authorized
    async def post(self, request: web.Request, entity_id: str) -> web.Response:
        self._require_miniapp_marker(request)
        token, session = self._require_session(request)
        if not entity_id.startswith("camera."):
            raise web.HTTPNotFound

        try:
            url = await self.controller.async_create_camera_media(
                token,
                session,
                entity_id,
            )
        except (MiniAppOperationError, HomeAssistantError, TimeoutError):
            return _json_response(
                {"error": "camera_stream_unavailable"},
                status=HTTPStatus.CONFLICT,
            )
        return _json_response({"url": url})


class MiniAppCameraWebRTCView(_MiniAppView):
    url = r"/api/comelit/miniapp/camera/{entity_id}/webrtc"
    name = "api:comelit:miniapp:camera_webrtc"

    @_while_panel_authorized
    async def get(
        self,
        request: web.Request,
        entity_id: str,
    ) -> web.StreamResponse:
        _token, session = self._require_session(request)
        if not entity_id.startswith("camera."):
            raise web.HTTPNotFound

        try:
            camera = self.controller.get_webrtc_surveillance_camera(entity_id)
        except MiniAppOperationError as exc:
            raise web.HTTPConflict(text=str(exc)) from exc

        websocket = web.WebSocketResponse(
            heartbeat=20,
            max_msg_size=64 * 1024,
        )
        await websocket.prepare(request)
        if session.panel_verifier is not None:
            request["comelit_panel_response_started"] = True

        session_id = uuid4().hex
        offer_seen = False
        pending_sends: set[asyncio.Task[None]] = set()

        def send_message(message) -> None:
            async def _send() -> None:
                if not websocket.closed:
                    await websocket.send_json(message.as_dict())

            task = self.controller.hass.async_create_task(_send())
            pending_sends.add(task)
            task.add_done_callback(pending_sends.discard)

        try:
            config = camera.async_get_webrtc_client_configuration().to_frontend_dict()
            await websocket.send_json(
                {
                    "type": "config",
                    **config,
                }
            )

            remaining = max(0.0, float(session.expires_at) - time.time())
            async with asyncio.timeout(remaining):
                async for message in websocket:
                    if message.type == WSMsgType.ERROR:
                        break
                    if message.type != WSMsgType.TEXT:
                        continue

                    try:
                        payload = json.loads(message.data)
                    except (json.JSONDecodeError, TypeError):
                        await websocket.send_json(
                            {"type": "error", "code": "invalid_message"}
                        )
                        continue

                    if not isinstance(payload, dict):
                        continue

                    message_type = payload.get("type")
                    if message_type == "close":
                        break

                    if message_type == "offer":
                        sdp = payload.get("sdp")
                        if offer_seen or not isinstance(sdp, str) or not sdp:
                            await websocket.send_json(
                                {"type": "error", "code": "invalid_offer"}
                            )
                            continue
                        offer_seen = True

                        # Mirror Home Assistant core exactly: expose the
                        # session id before provider offer handling begins so
                        # trickled local ICE candidates can arrive while the
                        # provider/go2rtc offer path is still being established.
                        await websocket.send_json(
                            {
                                "type": "session",
                                "session_id": session_id,
                            }
                        )
                        try:
                            await camera.async_handle_async_webrtc_offer(
                                sdp,
                                session_id,
                                send_message,
                            )
                        except HomeAssistantError as exc:
                            await websocket.send_json(
                                {
                                    "type": "error",
                                    "code": "webrtc_offer_failed",
                                    "message": str(exc),
                                }
                            )
                        continue

                    if message_type == "candidate":
                        candidate = payload.get("candidate")
                        if not offer_seen or not isinstance(candidate, dict):
                            continue
                        try:
                            candidate_init = RTCIceCandidateInit.from_dict(candidate)
                            await camera.async_on_webrtc_candidate(
                                session_id,
                                candidate_init,
                            )
                        except (
                            HomeAssistantError,
                            MissingField,
                            ValueError,
                            TypeError,
                        ):
                            await websocket.send_json(
                                {
                                    "type": "error",
                                    "code": "webrtc_candidate_failed",
                                }
                            )
                        continue
        except TimeoutError:
            if not websocket.closed:
                await websocket.send_json(
                    {"type": "error", "code": "miniapp_session_expired"}
                )
        finally:
            camera.close_webrtc_session(session_id)
            if pending_sends:
                sends = tuple(pending_sends)
                if session.panel_verifier is not None:
                    for task in sends:
                        task.cancel()
                await asyncio.gather(*sends, return_exceptions=True)

        return websocket


def _validate_mse_command(data: str) -> str | None:
    if len(data.encode("utf-8", "ignore")) > MSE_MAX_COMMAND_BYTES:
        return None
    try:
        payload = json.loads(data)
    except (json.JSONDecodeError, TypeError, ValueError):
        return None
    if not isinstance(payload, dict) or set(payload) != {"type", "value"}:
        return None
    if payload.get("type") != "mse":
        return None
    value = payload.get("value")
    if not isinstance(value, str) or len(value) > 128:
        return None
    tokens = [token.strip() for token in value.split(",") if token.strip()]
    if not tokens or len(tokens) > 8:
        return None
    if any(token.lower() not in _MSE_CODECS for token in tokens):
        return None
    return ",".join(tokens)


def _sanitize_mse_upstream_text(data: str) -> dict[str, object] | None:
    try:
        payload = json.loads(data)
    except (json.JSONDecodeError, TypeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    if payload.get("type") != "mse":
        return None
    value = payload.get("value")
    if not isinstance(value, str) or len(value) > 128:
        return None
    if not value.startswith("video/mp4; codecs="):
        return None
    return {"type": "mse", "value": value}


def _parse_go2rtc_upstream_text(data: str) -> tuple[str, object]:
    try:
        payload = json.loads(data)
    except (json.JSONDecodeError, TypeError, ValueError):
        return "non_json", data
    if not isinstance(payload, dict):
        return "non_object", payload
    message_type = payload.get("type")
    if not isinstance(message_type, str):
        message_type = "unknown"
    return message_type, payload.get("value")


class MiniAppCameraMSEView(_MiniAppView):
    url = r"/api/comelit/miniapp/camera/{entity_id}/mse"
    name = "api:comelit:miniapp:camera_mse"

    @_while_panel_authorized
    async def get(
        self,
        request: web.Request,
        entity_id: str,
    ) -> web.StreamResponse:
        _token, session = self._require_session(request)
        if not entity_id.startswith("camera."):
            raise web.HTTPNotFound

        websocket = web.WebSocketResponse(
            heartbeat=20,
            max_msg_size=MSE_MAX_COMMAND_BYTES,
        )
        await websocket.prepare(request)
        if session.panel_verifier is not None:
            request["comelit_panel_response_started"] = True

        server_started = time.monotonic()
        server_last = server_started

        def log_server_milestone(event: str) -> None:
            nonlocal server_last
            now = time.monotonic()
            elapsed_ms = max(0, round((now - server_started) * 1000))
            stage_ms = max(0, round((now - server_last) * 1000))
            server_last = now
            _LOGGER.info(
                format_server_log_line(
                    entity_id,
                    event,
                    elapsed_ms=elapsed_ms,
                    stage_ms=stage_ms,
                )
            )

        upstream = None
        pump_task: asyncio.Task[None] | None = None
        state_tasks: list[asyncio.Task[None]] = []

        async def log_go2rtc_state(delay: float, event: str) -> None:
            await asyncio.sleep(delay)
            if lease is None:
                return
            try:
                counters, raw_state = await self.controller.go2rtc.inspect_stream(
                    lease.internal_name
                )
            except MiniAppGo2RTCError:
                counters = {"inspect_ok": 0}
                raw_state = {"inspect_error": "go2rtc_http_error"}
            elapsed_ms = max(0, round((time.monotonic() - server_started) * 1000))
            _LOGGER.info(
                format_go2rtc_state_line(
                    entity_id,
                    event,
                    elapsed_ms=elapsed_ms,
                    counters=counters,
                )
            )
            _LOGGER.info(
                format_go2rtc_state_json_line(
                    entity_id,
                    event,
                    elapsed_ms=elapsed_ms,
                    state=raw_state,
                )
            )

        async def close_with_error(code: str) -> None:
            if not websocket.closed:
                await websocket.send_json({"type": "error", "code": code})
                await websocket.close()

        async def pump_upstream() -> None:
            assert upstream is not None
            reply_logged = False
            chunk_logged = False
            async for message in upstream:
                if websocket.closed:
                    break
                if message.type == WSMsgType.BINARY:
                    if not chunk_logged:
                        chunk_logged = True
                        log_server_milestone("mse_upstream_chunk")
                    await websocket.send_bytes(message.data)
                    continue
                if message.type == WSMsgType.TEXT:
                    message_type, value = _parse_go2rtc_upstream_text(message.data)
                    elapsed_ms = max(
                        0,
                        round((time.monotonic() - server_started) * 1000),
                    )
                    _LOGGER.info(
                        format_go2rtc_ws_line(
                            entity_id,
                            elapsed_ms=elapsed_ms,
                            frame_type=message_type,
                            value=value,
                        )
                    )
                    payload = _sanitize_mse_upstream_text(message.data)
                    if payload is not None:
                        if not reply_logged:
                            reply_logged = True
                            log_server_milestone("mse_upstream_reply")
                        await websocket.send_json(payload)
                    continue
                if message.type in (WSMsgType.CLOSE, WSMsgType.CLOSED, WSMsgType.ERROR):
                    await close_with_error("mse_ws_closed")
                    break
        lease = None

        try:
            try:
                first = await websocket.receive(timeout=5)
            except TimeoutError:
                await close_with_error("mse_negotiation_failed")
                return websocket
            if first.type != WSMsgType.TEXT:
                await close_with_error("invalid_mse_command")
                return websocket
            codecs = _validate_mse_command(first.data)
            if codecs is None:
                await close_with_error("invalid_mse_command")
                return websocket
            log_server_milestone("mse_command_received")

            try:
                lease = await self.controller.acquire_mse_stream(
                    entity_id,
                    progress=log_server_milestone,
                )
                upstream = await self.controller.go2rtc.open_mse_ws(
                    lease.internal_name
                )
                log_server_milestone("mse_upstream_ws_open")
            except MiniAppOperationError as exc:
                await close_with_error(str(exc))
                return websocket
            except MiniAppGo2RTCError as exc:
                await close_with_error(exc.code)
                return websocket
            except (HomeAssistantError, TimeoutError):
                await close_with_error("stream_source_unavailable")
                return websocket

            await upstream.send_json({"type": "mse", "value": codecs})
            log_server_milestone("mse_negotiation_forwarded")
            pump_task = self.controller.hass.async_create_task(pump_upstream())
            state_tasks = [
                self.controller.hass.async_create_task(
                    log_go2rtc_state(0.25, "stream_state_250ms")
                ),
                self.controller.hass.async_create_task(
                    log_go2rtc_state(4.0, "stream_state_4000ms")
                ),
                self.controller.hass.async_create_task(
                    log_go2rtc_state(7.0, "stream_state_7000ms")
                ),
            ]

            remaining = max(0.0, float(session.expires_at) - time.time())
            async with asyncio.timeout(remaining):
                async for message in websocket:
                    if message.type in (WSMsgType.ERROR, WSMsgType.CLOSE, WSMsgType.CLOSED):
                        break
                    if message.type != WSMsgType.TEXT:
                        await close_with_error("invalid_mse_command")
                        break
                    payload = json.loads(message.data) if message.data else {}
                    if isinstance(payload, dict) and payload.get("type") == "close":
                        break
                    await close_with_error("invalid_mse_command")
                    break
        except (json.JSONDecodeError, ValueError, TimeoutError):
            await close_with_error("mse_ws_closed")
        finally:
            for task in state_tasks:
                task.cancel()
            if state_tasks:
                await asyncio.gather(*state_tasks, return_exceptions=True)
            if pump_task is not None:
                pump_task.cancel()
                await asyncio.gather(pump_task, return_exceptions=True)
            if upstream is not None and not upstream.closed:
                await upstream.close()
            if lease is not None:
                await self.controller.release_mse_stream(lease.entity_id)

        return websocket


def error_is_call_handoff(
    reason: str,
    *,
    kind: str,
    delivered_units: int,
    ring_handoff: bool,
    attached_handoff: bool,
) -> bool:
    """Whether a terminal source error is the end caused by the incoming call.

    An entrance session needs delivered media and its own Ring, so a source
    that never streamed keeps its diagnostic code.  The attached branch leans
    on the listener's live-call latch instead of media evidence: that channel
    exists only for the inbound call.
    """
    if kind == "attached":
        return (
            reason == "attached_webcodecs_transport_closed" and attached_handoff
        )
    if kind != "entrance":
        return False
    return reason == "source_open_failed" and delivered_units > 0 and ring_handoff


def _consume_task_result(task: asyncio.Task[object]) -> None:
    """Retrieve a late result so an abandoned teardown task stays silent."""
    if task.cancelled():
        return
    with contextlib.suppress(BaseException):
        task.exception()


# Audio frames have their own version/tag, separate from WebCodecs video v2.
_AUDIO_V1 = b"\xa1"
_AUDIO_PCM_BYTES = 320


class MiniAppCameraWebCodecsView(_MiniAppView):
    url = r"/api/comelit/miniapp/camera/{entity_id}/webcodecs"
    name = "api:comelit:miniapp:camera_webcodecs"

    @_while_miniapp_authorized
    async def get(
        self,
        request: web.Request,
        entity_id: str,
    ) -> web.StreamResponse:
        _token, session = self._require_session(request)
        if not entity_id.startswith("camera."):
            raise web.HTTPNotFound
        try:
            target = self.controller.get_webcodecs_camera_target(entity_id)
        except MiniAppOperationError as exc:
            return _json_response({"error": str(exc)}, status=HTTPStatus.CONFLICT)
        return await self._serve_webcodecs(
            request, target, expires_at=session.expires_at,
            panel_session=session if session.panel_verifier is not None else None,
            miniapp_session=session,
        )

    async def _serve_webcodecs(
        self, request: web.Request, target: MiniAppWebCodecsTarget, *,
        expires_at: float | None = None,
        authorize_hangup: Callable[[], MiniAppWebCodecsTarget] | None = None,
        panel_session: MiniAppSession | None = None,
        miniapp_session: MiniAppSession | None = None,
        ha_principal: str | None = None,
    ) -> web.StreamResponse:
        lease = None
        entity_id = target.entity_id
        max_seconds = (
            webcodecs_mod.WEBCODECS_ENTRANCE_MAX_SESSION_SECONDS
            if target.kind == "entrance"
            else webcodecs_mod.WEBCODECS_MAX_SESSION_SECONDS
        )
        duration = max_seconds
        if expires_at is not None:
            duration = min(duration, max(0.0, expires_at - time.time()))
        deadline = time.monotonic() + duration

        websocket = web.WebSocketResponse(
            heartbeat=20,
            # The incoming limit leaves room for a tagged 321-byte PCM frame.
            max_msg_size=PANEL_AUDIO_MSG_LIMIT + 1 if panel_session is not None else 512,
        )
        await websocket.prepare(request)
        if (miniapp_session is not None or authorize_hangup is not None) and hasattr(request, "__setitem__"):
            request["comelit_panel_response_started"] = True

        started = time.monotonic()
        units = 0
        keyframes = 0
        bytes_sent = 0
        errors = 0
        # No peer-close evidence exists until the receive watcher observes it.
        reason = "cancelled"
        send_stalled = False
        first_source_logged = False
        first_binary_logged = False
        source_task: asyncio.Task[None] | None = None
        source_owner_finished: asyncio.Future[None] | None = None
        client_watch_task: asyncio.Task[None] | None = None
        entrance_lease = None
        release_task: asyncio.Task[object] | None = None
        owner_watch_task: asyncio.Task[None] | None = None
        preview_owner = None
        attached_webcodecs = False
        queued_bytes = 0
        queued_units = 0
        # The receive side is the authority for a viewer that left.  aiohttp can
        # keep reporting the response as open after the terminal frame, so a
        # local signal is what guarantees every later send is refused.
        client_closed = asyncio.Event()
        app_exit_confirmed = False
        # The activity lease belongs to this authenticated Mini App WSS only.
        # It is independent of the call deadline, native media lifetime and
        # the absolute WebCodecs/session-auth deadline above.
        activity_required = expires_at is not None and target.kind == "entrance"
        activity_deadline: float | None = None
        stream_timeout: asyncio.Timeout | None = None

        def effective_deadline() -> float:
            return min(deadline, activity_deadline) if activity_deadline is not None else deadline

        def activity_current() -> bool:
            return activity_deadline is None or time.monotonic() < activity_deadline

        def activity_deadline_first() -> bool:
            return activity_deadline is not None and activity_deadline < deadline
        # websocket.closed is NOT a peer-close proof: aiohttp also sets it
        # when this handler initiates close(). Keep the direction locally.
        server_closing = False
        queue: asyncio.Queue[object] = asyncio.Queue(
            maxsize=webcodecs_mod.WEBCODECS_MAX_QUEUE_UNITS + 4
        )

        # Only the authenticated Mini App entrance route may opt in. Admission
        # still requires the original exact native owner and viewer lease.
        av_requested = (
            expires_at is not None and target.kind == "entrance"
            and getattr(request, "query", {}).get("av_independent") == "1"
        )
        av_independent = False
        video_state = "streaming"
        video_retry_count = 0
        video_generation = 0
        video_needs_key = False
        audio_owner = None
        audio_listening = False
        audio_listen_failed = False
        audio_muted = True
        audio_status = "off"
        audio_latest: tuple[float, bytes] | None = None
        audio_queued = False
        audio_status_pending = False
        audio_ws_rx_frames = 0
        panel_pacer = None

        def authorize_action() -> None:
            if expires_at is not None:
                self._require_session(request)
            elif authorize_hangup is not None:
                authorize_hangup()
            else:
                raise web.HTTPForbidden

        def ha_access_current() -> bool:
            if authorize_hangup is None:
                return True
            try:
                authorize_hangup()
            except web.HTTPException:
                return False
            return getattr(request.get("hass_user"), "id", None) == ha_principal

        def audio_current() -> bool:
            if (
                audio_owner is None or not audio_owner.ready or not client_current()
                or audio_owner.app_exit_requested
                or server_closing or lease is None or lease.closing or lease.released
                or entrance_lease is None or getattr(entrance_lease, "released", False)
                or (attached_webcodecs and self.controller.attached_webcodecs_owner(
                    event_id, check_sdp=False
                ) is not audio_owner)
            ):
                return False
            try:
                authorize_action()
            except web.HTTPException:
                return False
            return True

        def tx_authorized() -> bool:
            return not attached_webcodecs or (
                entrance_lease is not None
                and self.controller.attached_control_current(entrance_lease)
            )

        def tx_binding() -> int | None:
            return audio_owner.audio_tx_revision if audio_owner is not None and tx_authorized() else None

        def independent_current() -> bool:
            if (
                not audio_current() or entrance_lease.native_owner is not audio_owner
                or audio_owner.inactive.is_set() or audio_owner.finished.is_set()
                or audio_owner.stopping or audio_owner.released
                or audio_owner.audio_command is None or entrance_lease.call_handoff
            ):
                return False
            if attached_webcodecs:
                return owner is audio_owner
            try:
                manager, transport = self.controller._webcodecs_entrance_runtime()
            except MiniAppOperationError:
                return False
            return (
                manager is entrance_lease.manager and transport is entrance_lease.transport
                and getattr(transport, "preview_owner", None) is audio_owner
                and manager.active and transport.active
            )

        def panel_audio_current(binding: int) -> bool:
            return (not audio_muted
                    and (independent_current() if av_independent else audio_current())
                    and tx_authorized()
                    and audio_owner.audio_mic is websocket
                    and audio_owner.audio_mic_enabled
                    and audio_owner.audio_tx_revision == binding)

        def panel_audio_send(pcm: bytes) -> bool:
            if audio_owner.audio_frame(websocket, pcm):
                return True
            audio_owner.audio_release_mic(websocket)
            audio_status_failed()
            return False

        if panel_session is not None:
            panel_pacer = PanelAudioPacer(asyncio.get_running_loop(), panel_audio_current, panel_audio_send)

        def audio_notify(frame: bytes | None = None) -> None:
            nonlocal audio_latest, audio_queued, audio_status_pending
            if frame is not None:
                if not audio_listening:
                    return
                audio_latest = (time.monotonic(), frame)
            else:
                audio_status_pending = True
            if not audio_queued and not queue.full():
                queue.put_nowait(("audio", "audio"))
                audio_queued = True

        def audio_revoke(*, detach: bool = False, cause: str = "off") -> None:
            nonlocal audio_listening, audio_listen_failed, audio_muted, audio_latest, audio_status
            if audio_owner is not None and (audio_listening or audio_status in {"ready", "muted"}):
                _LOGGER.info("Comelit audio scope=%s viewer=revoked reason=%s ws_rx_frames=%d",
                             audio_owner.audio_scope, cause, audio_ws_rx_frames)
            if panel_pacer is not None:
                panel_pacer.clear()
            audio_listening = False
            audio_listen_failed = False
            audio_muted = True
            audio_latest = None
            audio_status = "off"
            if audio_owner is not None:
                audio_owner.audio_release_mic(websocket)
                if detach:
                    audio_owner.audio_listeners.discard(audio_notify)

        def audio_control(action: str, binding: object = None) -> None:
            nonlocal audio_listening, audio_listen_failed, audio_latest, audio_muted, audio_status
            if panel_pacer is not None and action in {"claim", "mute", "unmute", "release", "off"}:
                panel_pacer.clear()
            if action == "off":
                audio_revoke()
                audio_notify()
                return
            if not audio_current():
                audio_revoke(cause="scope_or_authorization_lost")
                audio_status = "unavailable"
            elif action == "listen":
                if not audio_listening:
                    audio_listening = audio_owner.audio_listen()
                    audio_listen_failed = not audio_listening
            elif action == "unlisten":
                audio_listening = False
                audio_listen_failed = False
                audio_latest = None
            elif action == "claim":
                audio_status = (
                    audio_owner.audio_claim_mic(websocket)
                    if tx_authorized() and type(binding) is int and binding == tx_binding()
                    else "unavailable"
                )
                audio_muted = audio_status != "ready"
                if audio_muted:
                    audio_owner.audio_release_mic(websocket)
            elif tx_authorized() and audio_owner.audio_mic is websocket:
                if action == "mute":
                    audio_muted = True
                    audio_owner.audio_release_mic(websocket, mute=True)
                    audio_status = "muted"
                elif action == "unmute":
                    audio_muted = not audio_owner.audio_unmute_mic(websocket)
                    audio_status = "unavailable" if audio_muted else "ready"
                elif action == "release":
                    audio_owner.audio_release_mic(websocket)
                    audio_muted = True
                    audio_status = "off"
            _LOGGER.info("Comelit audio scope=%s viewer_action=%s subscribed=%s backend_mic=%s",
                         audio_owner.audio_scope, action, audio_listening, audio_status)
            audio_notify()

        def attached_source_diagnostic(cause: str) -> None:
            _LOGGER.info(
                "Comelit attached WebCodecs owner=%d cause=%s elapsed_ms=%d "
                "ready=%s inactive=%s finished=%s activation_done=%s units=%d",
                owner.generation, cause, webcodecs_mod.monotonic_ms(started),
                owner.ready, owner.inactive.is_set(), owner.finished.is_set(),
                entrance_lease.activation_task.done(), units,
            )

        def log_event(event: str) -> None:
            _LOGGER.info(
                webcodecs_mod.webcodecs_log_line(
                    entity_id,
                    event,
                    elapsed_ms=webcodecs_mod.monotonic_ms(started),
                    units=units,
                    bytes_sent=bytes_sent,
                )
            )

        async def send_json(payload: dict[str, object]) -> bool:
            nonlocal reason, send_stalled
            if not ha_access_current() and payload.get("type") not in {"error", "eos", "hangup_result"}:
                return False
            if websocket.closed or client_closed.is_set():
                # Socket state and failed sends do not prove peer intent.
                # Preserve an already established server terminal reason.
                if client_closed.is_set() and reason == "cancelled":
                    reason = "client_close"
                return False
            try:
                async with asyncio.timeout(
                    webcodecs_mod.WEBCODECS_SEND_TIMEOUT_SECONDS
                ):
                    await websocket.send_json(payload)
            except TimeoutError:
                # The send made no progress; the session outcome keeps its own
                # reason and the marker names the stalled branch.
                send_stalled = True
                return False
            except _WEBSOCKET_SEND_ERRORS:
                if client_closed.is_set() and reason == "cancelled":
                    reason = "client_close"
                return False
            return True

        async def send_bytes(payload: bytes) -> bool:
            nonlocal reason, send_stalled
            if not ha_access_current():
                return False
            if websocket.closed or client_closed.is_set():
                # Socket state and failed sends do not prove peer intent.
                # Preserve an already established server terminal reason.
                if client_closed.is_set() and reason == "cancelled":
                    reason = "client_close"
                return False
            try:
                async with asyncio.timeout(
                    webcodecs_mod.WEBCODECS_SEND_TIMEOUT_SECONDS
                ):
                    await websocket.send_bytes(payload)
            except TimeoutError:
                # The send made no progress; the session outcome keeps its own
                # reason and the marker names the stalled branch.
                send_stalled = True
                return False
            except _WEBSOCKET_SEND_ERRORS:
                if client_closed.is_set() and reason == "cancelled":
                    reason = "client_close"
                return False
            return True

        async def close_with_error(code: str) -> None:
            nonlocal errors, reason, server_closing
            server_closing = True
            errors += 1
            if code in {
                "session_limit",
                "session_cleanup_timeout",
                "attached_webcodecs_session_limit",
                "attached_webcodecs_bootstrap_not_ready",
                "attached_webcodecs_source_failed",
                "attached_webcodecs_decoder_init_failed",
                "attached_webcodecs_transport_closed",
                "attached_webcodecs_backlog_exceeded",
                "attached_webcodecs_browser_unsupported",
                "backlog_exceeded",
                "source_open_failed",
                "intercom_media_busy",
                "intercom_transport_not_ready",
                "intercom_media_uncertain",
                "intercom_media_ended",
                "intercom_media_start_failed",
                "intercom_media_unavailable",
                "invalid_webcodecs_command",
                "source_not_h264_rtsp",
                "unit_too_large",
            }:
                reason = code
            else:
                # Never expose arbitrary exception text in a summary reason.
                # The exact bounded error frame retains the source code.
                reason = "source_open_failed"
            if not websocket.closed:
                await send_json({"type": "error", "code": code})
                with contextlib.suppress(*_WEBSOCKET_SEND_ERRORS, TimeoutError):
                    async with asyncio.timeout(
                        webcodecs_mod.WEBCODECS_SEND_TIMEOUT_SECONDS
                    ):
                        await websocket.close()

        async def send_eos(eos_reason: str) -> None:
            nonlocal reason, server_closing
            server_closing = True
            reason = eos_reason
            if not websocket.closed:
                await send_json({"type": "eos", "reason": eos_reason})
                with contextlib.suppress(*_WEBSOCKET_SEND_ERRORS, TimeoutError):
                    async with asyncio.timeout(
                        webcodecs_mod.WEBCODECS_SEND_TIMEOUT_SECONDS
                    ):
                        await websocket.close()

        def preview_end_reason() -> str | None:
            if preview_owner is not None and preview_owner.inactive.is_set():
                return "call_handoff" if preview_owner.call_handoff else "intercom_media_ended"
            return None

        def audio_status_failed() -> None:
            nonlocal audio_muted, audio_status
            audio_muted = True
            audio_status = "unavailable"
            audio_notify()

        exit_queued = False
        exit_pending: str | None = None

        async def watch_webcodecs_client_close() -> None:
            nonlocal activity_deadline, exit_queued, exit_pending
            try:
                async for message in websocket:
                    if server_closing:
                        # The receive iterator may end because OUR
                        # close() woke it. Do not forge a client event.
                        return
                    if message.type in {
                        WSMsgType.CLOSE,
                        WSMsgType.CLOSED,
                        WSMsgType.ERROR,
                    }:
                        break
                    if av_independent and not exit_queued and not independent_current():
                        audio_revoke(detach=True, cause="scope_or_authorization_lost")
                        await queue.put(("error", "intercom_media_ended"))
                        return
                    if audio_owner is not None and message.type == WSMsgType.BINARY:
                        data = message.data
                        if panel_pacer is not None and data[:1] == b"\xa2":
                            batch = parse_panel_audio(data)
                            if batch is not None:
                                panel_pacer.add(*batch)
                            continue
                        if len(data) != 1 + _AUDIO_PCM_BYTES or data[:1] != _AUDIO_V1:
                            continue
                        if not audio_muted and audio_current() and tx_authorized():
                            if not audio_owner.audio_frame(websocket, data[1:]):
                                _LOGGER.info("Comelit audio scope=%s backend_mic=revoked reason=frame_rejected",
                                             audio_owner.audio_scope)
                                audio_owner.audio_release_mic(websocket)
                                audio_status_failed()
                        elif not audio_muted:
                            audio_revoke(cause="scope_or_authorization_lost")
                            audio_status_failed()
                        continue
                    if (
                        target.kind == "entrance"
                        and lease is not None and not lease.closing and not lease.released
                        and entrance_lease is not None
                        and message.type == WSMsgType.TEXT
                        and isinstance(message.data, str) and len(message.data) <= 64
                    ):
                        try:
                            action = json.loads(message.data)
                        except (ValueError, TypeError):
                            action = None
                        if audio_owner is not None and isinstance(action, dict):
                            if (action.get("type") == "audio" and action.get("v") == 1
                                and action.get("action") in (
                                    "listen", "unlisten", "claim", "mute", "unmute", "release", "off",
                                )):
                                is_claim = action["action"] == "claim"
                                expected_keys = {"type", "v", "action", "binding"} if is_claim else {
                                    "type", "v", "action",
                                }
                                if not exit_queued and set(action) == expected_keys:
                                    audio_control(action["action"], action.get("binding"))
                                continue
                        if av_independent and action == {"type": "video_pause"}:
                            if not exit_queued:
                                await queue.put(("video_pause", "video_pause"))
                            continue
                        if (
                            av_independent and isinstance(action, dict)
                            and set(action) == {"type", "generation"}
                            and action["type"] == "video_retry"
                            and type(action["generation"]) is int
                            and 0 < action["generation"] <= 0x7FFFFFFF
                        ):
                            if not exit_queued:
                                await queue.put(("video_retry", action["generation"]))
                            continue
                        if action == {"type": "viewer_active"} and activity_required:
                            now = time.monotonic()
                            # Late activity must not revive an expired lease or
                            # extend the original absolute/auth deadline.
                            if (
                                not exit_queued and activity_deadline is not None
                                and now < effective_deadline()
                                and (stream_timeout is None or not stream_timeout.expired())
                            ):
                                activity_deadline = now + webcodecs_mod.WEBCODECS_VIEWER_ACTIVITY_SECONDS
                                if stream_timeout is not None:
                                    stream_timeout.reschedule(
                                        asyncio.get_running_loop().time()
                                        + max(0.0, effective_deadline() - time.monotonic())
                                    )
                            continue
                        if expires_at is not None and action == {"type": "app_exit"}:
                            if not exit_queued:
                                exit_queued = True
                                exit_pending = "app_exit"
                                _LOGGER.info("Comelit call_exit received=app_exit attached=%s", attached_webcodecs)
                                audio_revoke(detach=True, cause="app_exit")
                                await queue.put(("app_exit", "app_exit"))
                            # Keep observing disconnect until the queued action
                            # is admitted; duplicate commands have no effect.
                            continue
                        if attached_webcodecs and action == {"type": "answer"}:
                            accepted = False
                            if not exit_queued and audio_current():
                                accepted = self.controller.request_attached_answer(
                                    event_id, entrance_lease
                                )
                            await queue.put(("answer", "accepted" if accepted else "rejected"))
                            continue
                        if attached_webcodecs and action == {"type": "hangup"}:
                            if not exit_queued:
                                exit_queued = True
                                exit_pending = "hangup"
                                _LOGGER.info("Comelit call_exit received=hangup attached=%s", attached_webcodecs)
                                audio_revoke(detach=True, cause="hangup")
                                await queue.put(("hangup", "hangup"))
                            continue
                    break
            except _WEBSOCKET_SEND_ERRORS:
                pass
            if server_closing:
                return
            # Receive-side termination, not the socket's generic
            # closed state, is the evidence for client_close.
            audio_revoke(detach=True, cause="client_receive_ended")
            log_event("client_close")
            client_closed.set()
            await queue.put(("client_close", "client_close"))

        def client_current() -> bool:
            nonlocal reason
            if websocket.closed or client_closed.is_set() or not ha_access_current():
                return False
            if activity_deadline_first() and not activity_current():
                if reason == "cancelled":
                    reason = "viewer_inactive"
                return False
            return time.monotonic() < deadline

        try:
            try:
                first = await websocket.receive(timeout=5)
            except TimeoutError:
                await close_with_error("invalid_webcodecs_command")
                return websocket
            command = (
                webcodecs_mod.parse_webcodecs_command(first.data)
                if first.type == WSMsgType.TEXT else None
            )
            if command is None:
                await close_with_error("invalid_webcodecs_command")
                return websocket
            event_id = command.get("event_id")
            if event_id is not None and target.kind != "entrance":
                await close_with_error("invalid_webcodecs_command")
                return websocket
            if activity_required:
                activity_deadline = time.monotonic() + webcodecs_mod.WEBCODECS_VIEWER_ACTIVITY_SECONDS
            owner = None
            if event_id is not None:
                owner = self.controller.attached_webcodecs_owner(event_id, check_sdp=False)
                if owner is None:
                    await close_with_error("attached_webcodecs_bootstrap_not_ready")
                    return websocket

                client_watch_task = self.controller.hass.async_create_task(
                    watch_webcodecs_client_close()
                )

            async def notify_session_closing() -> None:
                if not await send_json({"type": "session_closing"}):
                    raise webcodecs_mod.WebCodecsSourceError(
                        "session_cleanup_timeout"
                    )

            # Select the slot from the server-validated Mini App principal,
            # never from the WebSocket command or a client-provided lane.
            attached_principal = None
            control_identity = None
            if event_id is not None and miniapp_session is not None:
                if panel_session is not None:
                    attached_principal = ("panel", None)
                    control_identity = ("panel", panel_session.panel_verifier)
                else:
                    attached_principal = ("telegram", miniapp_session.user_id)
                    control_identity = ("telegram", miniapp_session.bot_id, miniapp_session.user_id)
            elif event_id is not None and isinstance(ha_principal, str) and ha_principal:
                attached_principal = ("ha", ha_principal)
                control_identity = attached_principal
            if event_id is not None and attached_principal is None:
                await close_with_error("attached_webcodecs_bootstrap_not_ready")
                return websocket

            try:
                lease = await webcodecs_mod.SESSION_REGISTRY.acquire(
                    entity_id,
                    on_wait=notify_session_closing,
                    attached_principal=attached_principal,
                    attached_slots=(self.controller.attached_viewer_slots(event_id, owner)
                                    if event_id is not None else None),
                )
            except webcodecs_mod.WebCodecsSourceError as exc:
                if exc.code in {"session_cleanup_timeout", "attached_webcodecs_bootstrap_not_ready"}:
                    log_event(exc.code)
                    await close_with_error(exc.code)
                else:
                    log_event("session_limit")
                    await close_with_error(
                        "attached_webcodecs_session_limit"
                        if event_id is not None
                        else "session_limit"
                    )
                return websocket

            lease.defer_release()
            async with lease:
                if not client_current():
                    return websocket
                log_event("session_open")
                source_kind = "ordinary_rtsp"
                source_opener = webcodecs_mod.open_h264_access_unit_source
                if target.kind == "entrance":
                    try:
                        if event_id is not None:
                            entrance_lease = await self.controller.acquire_attached_webcodecs_entrance(
                                target, event_id, owner, client_current,
                                slot=lease.attached_slot, control_identity=control_identity,
                            )
                            attached_webcodecs = True
                        else:
                            entrance_lease = await self.controller.acquire_webcodecs_entrance(
                                target
                            )
                    except MiniAppOperationError as exc:
                        await close_with_error(str(exc))
                        return websocket
                    if not attached_webcodecs:
                        preview_owner = getattr(entrance_lease, "native_owner", None)
                    if terminal := preview_end_reason():
                        await send_eos(terminal)
                        return websocket
                    if not client_current():
                        return websocket
                    if miniapp_session is not None:
                        miniapp_session.panel_entrance = (entrance_lease, event_id)
                    source = str(entrance_lease.local_sdp_path)
                    source_kind = (
                        "comelit_attached_miniapp_rtp"
                        if attached_webcodecs
                        else "comelit_entrance_rtp"
                    )
                    source_opener = webcodecs_mod.open_h264_sdp_access_unit_source
                    native_owner = getattr(entrance_lease, "native_owner", None)
                    if getattr(native_owner, "audio_command", None) is not None:
                        audio_owner = native_owner
                        audio_owner.audio_listeners.add(audio_notify)
                    av_independent = av_requested and independent_current()
                    log_event("intercom_media_ready")
                    if not await send_json(
                        {
                            "type": "intercom_media_ready",
                            "server_elapsed_ms": webcodecs_mod.monotonic_ms(started),
                            **({"viewer_activity": True} if activity_required else {}),
                            **({"av_independent": True} if av_independent else {}),
                            **({"hangup": self.controller.attached_may_end_call(entrance_lease)}
                               if attached_webcodecs else {}),
                            **({"call_phase": audio_owner.call_phase}
                               if attached_webcodecs and audio_owner else {}),
                            **({
                                "audio": 1, "talk": True,
                                "audio_tx": tx_binding() is not None,
                                "binding": tx_binding(),
                                "audio_scope": audio_owner.audio_scope,
                            } if audio_owner else {}),
                        }
                    ):
                        return websocket

                else:
                    camera = target.camera
                    if camera is None:
                        await close_with_error("source_open_failed")
                        return websocket
                    try:
                        source = await camera.stream_source()
                    except Exception:
                        log_event("source_open_failed")
                        await close_with_error("source_open_failed")
                        return websocket
                    if not webcodecs_mod.is_rtsp_source(source):
                        await close_with_error("source_not_h264_rtsp")
                        return websocket

                if client_watch_task is None:
                    client_watch_task = self.controller.hass.async_create_task(
                        watch_webcodecs_client_close()
                    )
                log_event("source_resolved")

                async def produce_units() -> None:
                    nonlocal queued_bytes, queued_units, source_owner_finished
                    unit_source: webcodecs_mod.H264AccessUnitSource | None = None
                    send_source_eof = True
                    first_source_packet_queued = False
                    source_open_queued = False
                    try:
                        unit_source = await source_opener(source)
                        source_owner_finished = getattr(unit_source, "owner_finished", None)
                        source_open_queued = True
                        await queue.put(
                            ("source_open", webcodecs_mod.monotonic_ms(started))
                        )
                        iterator = unit_source.__aiter__()
                        while True:
                            generation_at_read = video_generation
                            was_streaming = video_state == "streaming"
                            try:
                                unit = await anext(iterator)
                            except StopAsyncIteration:
                                break
                            # Drain paused RTP and reject a read crossing a
                            # pause/retry boundary, including blocked old reads.
                            if av_independent and (
                                not was_streaming or video_state != "streaming"
                                or generation_at_read != video_generation
                            ):
                                continue
                            if not first_source_packet_queued:
                                first_source_packet_queued = True
                                await queue.put(
                                    (
                                        "source_packet",
                                        webcodecs_mod.monotonic_ms(started),
                                    )
                                )
                            size = len(unit.payload)
                            if size > webcodecs_mod.WEBCODECS_MAX_UNIT_BYTES:
                                send_source_eof = False
                                await queue.put(("error", "unit_too_large"))
                                return
                            if (
                                queued_units
                                >= webcodecs_mod.WEBCODECS_MAX_QUEUE_UNITS
                                or queued_bytes + size
                                > webcodecs_mod.WEBCODECS_MAX_QUEUE_BYTES
                            ):
                                send_source_eof = False
                                await queue.put(
                                    (
                                        "error",
                                        "attached_webcodecs_backlog_exceeded"
                                        if attached_webcodecs
                                        else "backlog_exceeded",
                                    )
                                )
                                return
                            queued_item = (
                                ("video_unit", (generation_at_read, unit))
                                if av_independent else unit
                            )
                            await queue.put(queued_item)
                            queued_units += 1
                            queued_bytes += size
                    except asyncio.CancelledError:
                        send_source_eof = False
                        raise
                    except webcodecs_mod.WebCodecsSourceError as exc:
                        send_source_eof = False
                        if preview_end_reason():
                            return
                        code = exc.code
                        if source_open_queued and entrance_lease is not None and (
                            webcodecs_mod.is_expected_pyav_handoff_exit(
                                exc, handoff=entrance_lease.call_handoff
                            )
                        ):
                            await queue.put(("handoff_exit", code))
                            return
                        # Only bounded, known local video-source failures can
                        # degrade. Protocol violations, handoff, unexpected
                        # exceptions and native-output failures stay terminal.
                        if (
                            av_independent
                            and code in {"source_open_failed", "source_not_h264_sdp",
                                         "source_dependency_missing"}
                            and not isinstance(exc.__cause__, webcodecs_mod.WebCodecsProtocolError)
                        ):
                            await queue.put(("video_error", "source_unavailable"))
                            return
                        if attached_webcodecs:
                            detail = (
                                exc.code if exc.code in {
                                    "source_open_failed", "source_dependency_missing",
                                    "source_not_h264_rtsp", "source_not_h264_sdp",
                                } else "source_error"
                            )
                            if isinstance(exc.__cause__, webcodecs_mod.WebCodecsProtocolError):
                                detail = "source_access_unit_invalid"
                            attached_source_diagnostic(detail)
                            code = (
                                "attached_webcodecs_transport_closed"
                                if source_open_queued
                                else "attached_webcodecs_source_failed"
                            )
                        await queue.put(
                            (
                                "error",
                                code,
                            )
                        )
                    except Exception as exc:
                        send_source_eof = False
                        if preview_end_reason():
                            return
                        # On a proven call handoff PyAV may interrupt a
                        # blocked read when the upstream transport closes.
                        # It is a normal source terminal, not a camera fault.
                        handoff = (
                            entrance_lease is not None and entrance_lease.call_handoff
                        )
                        if source_open_queued and webcodecs_mod.is_expected_pyav_handoff_exit(
                            exc, handoff=handoff
                        ):
                            _LOGGER.info(
                                "Comelit WebCodecs source terminal "
                                "terminal_cause=source_transport_closed"
                            )
                            await queue.put(("handoff_exit", "source_open_failed"))
                            return
                        elif av_independent and isinstance(exc, TimeoutError):
                            # A bounded local PyAV read timeout is video-only
                            # when the native owner guard still succeeds.
                            await queue.put(("video_error", "source_unavailable"))
                            return
                        else:
                            if attached_webcodecs:
                                attached_source_diagnostic("unexpected_source_exception")
                            _LOGGER.warning(
                                "Comelit WebCodecs source failed unexpectedly: %s",
                                type(exc).__name__,
                            )
                        await queue.put(
                            (
                                "unexpected_error",
                                "attached_webcodecs_transport_closed"
                                if attached_webcodecs
                                and source_open_queued
                                else "attached_webcodecs_source_failed"
                                if attached_webcodecs
                                else "source_open_failed",
                            )
                        )
                    finally:
                        try:
                            if av_independent and send_source_eof:
                                # Notify before potentially slow retirement;
                                # retry remains blocked until the owner joins.
                                send_source_eof = False
                                await queue.put(("video_error", "source_unavailable"))
                        finally:
                            try:
                                if attached_webcodecs and entrance_lease is not None:
                                    await entrance_lease.retire_output()
                            finally:
                                if unit_source is not None:
                                    try:
                                        await unit_source.aclose()
                                    except Exception:
                                        if av_independent:
                                            await queue.put(("unexpected_error", "source_open_failed"))
                                        raise
                        if send_source_eof:
                            await queue.put(("eos", "source_eof"))

                async def watch_native_output() -> None:
                    if attached_webcodecs:
                        # The sink may still be activating when its upstream
                        # owner is lost. Both completions are independently
                        # meaningful to this one viewer.
                        inactive = asyncio.create_task(owner.inactive.wait())
                        try:
                            done, _ = await asyncio.wait(
                                {inactive, entrance_lease.activation_task},
                                return_when=asyncio.FIRST_COMPLETED,
                            )
                            if inactive not in done:
                                try:
                                    await entrance_lease.wait_activation()
                                except Exception:
                                    attached_source_diagnostic("output_activation_failed")
                                    await queue.put(("error", "attached_webcodecs_bootstrap_not_ready"))
                                    return
                                await inactive
                        finally:
                            inactive.cancel()
                            with contextlib.suppress(asyncio.CancelledError):
                                await inactive
                        attached_source_diagnostic("native_owner_inactive")
                        item = ("error", "attached_webcodecs_transport_closed")
                    else:
                        await preview_owner.inactive.wait()
                        item = ("eos", "intercom_media_ended")
                    if source_task is not None and not source_task.done() and not source_task.cancelling():
                        source_task.cancel()
                        log_event("source_cancel_requested")
                    await queue.put(item)

                if terminal := preview_end_reason():
                    await send_eos(terminal)
                    return websocket
                if attached_webcodecs or preview_owner is not None:
                    owner_watch_task = self.controller.hass.async_create_task(
                        watch_native_output()
                    )
                source_task = self.controller.hass.async_create_task(produce_units())
                duration = max(0.0, effective_deadline() - time.monotonic())
                codec: str | None = None
                hello_codec: str | None = None
                sequence = 0
                send_origin_ns: int | None = None

                try:
                    async with asyncio.timeout(duration) as stream_timeout:
                        while not websocket.closed and not client_closed.is_set():
                            if activity_deadline_first() and not activity_current():
                                reason = "viewer_inactive"
                                server_closing = True
                                break
                            item = await queue.get()
                            if audio_status_pending and not audio_queued:
                                audio_notify()
                            if terminal := preview_end_reason():
                                await send_eos(terminal)
                                break
                            if activity_deadline_first() and not activity_current():
                                reason = "viewer_inactive"
                                server_closing = True
                                break
                            if attached_webcodecs and self.controller.attached_webcodecs_owner(
                                event_id, check_sdp=False
                            ) is not owner:
                                attached_source_diagnostic("current_owner_guard_failed")
                                await close_with_error("attached_webcodecs_transport_closed")
                                break
                            if av_independent and not exit_queued and not independent_current():
                                await close_with_error("intercom_media_ended")
                                break
                            if isinstance(item, tuple) and item[0] == "video_unit":
                                _, (item_generation, item) = item
                                if item_generation != video_generation:
                                    queued_units = max(0, queued_units - 1)
                                    queued_bytes = max(0, queued_bytes - len(item.payload))
                                    continue
                            if isinstance(item, tuple):
                                kind, code = item
                                if kind in {"video_pause", "video_retry", "video_error"}:
                                    # The receive watcher already admitted an
                                    # explicit exit; queued video-only work
                                    # cannot reopen/ack a departing viewer.
                                    if exit_queued:
                                        continue
                                    if not independent_current():
                                        await close_with_error("intercom_media_ended")
                                        break
                                    if kind == "video_retry":
                                        if code != video_generation + 1 or video_state == "streaming":
                                            await close_with_error("invalid_webcodecs_command")
                                            break
                                        video_generation = int(code)
                                    if kind == "video_error":
                                        video_state = "failed"
                                        video_needs_key = True
                                        if not await send_json({
                                            "type": "video_unavailable", "code": "source_unavailable",
                                            "generation": video_generation,
                                        }):
                                            break
                                    elif kind == "video_pause":
                                        if video_state == "streaming":
                                            video_state = "paused"
                                            video_needs_key = True
                                    elif video_state == "paused":
                                        video_state = "streaming"
                                        video_needs_key = True
                                    elif video_state == "failed":
                                        # Retry exactly this admitted SDP output,
                                        # only after the previous reader retired.
                                        # Never reacquire the registry/native lease.
                                        if video_retry_count >= 3:
                                            retry_error = "retry_limit"
                                        elif (
                                            source_task is None or not source_task.done()
                                            or (source_owner_finished is not None
                                                and not source_owner_finished.done())
                                        ):
                                            retry_error = "retry_not_ready"
                                        elif source_task.cancelled() or source_task.exception() is not None:
                                            await close_with_error("source_open_failed")
                                            break
                                        elif (
                                            str(entrance_lease.local_sdp_path) != source
                                            or (attached_webcodecs and (
                                                self.controller.attached_webcodecs_owner(event_id, check_sdp=False) is not audio_owner
                                                or not entrance_lease.output_retired
                                            ))
                                            or (not attached_webcodecs and not entrance_lease.transport.local_sdp_ready)
                                        ):
                                            retry_error = "retry_not_ready"
                                        else:
                                            retry_error = None
                                            if attached_webcodecs:
                                                if owner_watch_task is not None:
                                                    owner_watch_task.cancel()
                                                    await asyncio.gather(owner_watch_task, return_exceptions=True)
                                                try:
                                                    await entrance_lease.restart_output()
                                                except MiniAppOperationError:
                                                    retry_error = "retry_not_ready"
                                                else:
                                                    owner_watch_task = self.controller.hass.async_create_task(watch_native_output())
                                            if retry_error is None:
                                                video_retry_count += 1
                                                video_state = "streaming"
                                                video_needs_key = True
                                                source_owner_finished = None
                                                source_task = self.controller.hass.async_create_task(produce_units())
                                        if retry_error is not None and not await send_json({
                                            "type": "video_unavailable", "code": retry_error,
                                            "generation": video_generation,
                                        }):
                                            break
                                    continue
                                if kind == "audio":
                                    audio_queued = False
                                    if not audio_current():
                                        notify_revoked = audio_status_pending or audio_listening or not audio_muted
                                        audio_status_pending = False
                                        audio_revoke(detach=True, cause="scope_or_authorization_lost")
                                        if notify_revoked and not await send_json({
                                            "type": "audio", "v": 1, "rx": "unavailable",
                                            "tx": False, "mic": "unavailable",
                                        }):
                                            break
                                        continue
                                    if audio_status_pending:
                                        audio_status_pending = False
                                        if (audio_status in {"ready", "muted"}
                                            and audio_owner.audio_mic is not websocket):
                                            audio_muted = True
                                            audio_status = "unavailable"
                                        if not await send_json({
                                            "type": "audio", "v": 1,
                                            "rx": audio_owner.audio_rx or (
                                                "pending" if audio_listening else
                                                "unavailable" if audio_listen_failed else "off"
                                            ),
                                            "tx": tx_binding() is not None,
                                            "binding": tx_binding(),
                                            "mic": audio_status,
                                            "audio_scope": audio_owner.audio_scope,
                                            "subscribed": audio_listening,
                                            **({"call_phase": audio_owner.call_phase,
                                                "hangup": self.controller.attached_may_end_call(entrance_lease)}
                                               if attached_webcodecs else {}),
                                        }):
                                            break
                                    latest, audio_latest = audio_latest, None
                                    if (audio_listening and audio_owner.audio_rx == "ready"
                                        and latest is not None
                                        and time.monotonic() - latest[0] < 0.06 and audio_current()):
                                        if not await send_bytes(_AUDIO_V1 + latest[1]):
                                            break
                                        audio_ws_rx_frames += 1
                                        if audio_ws_rx_frames == 1:
                                            _LOGGER.info("Comelit audio scope=%s viewer=first_ws_rx",
                                                         audio_owner.audio_scope)
                                    continue
                                if kind == "source_open":
                                    log_event("source_open")
                                    if not await send_json(
                                        {
                                            "type": "source_open",
                                            "server_elapsed_ms": int(code),
                                        }
                                    ):
                                        break
                                    continue
                                if kind == "source_packet":
                                    if not await send_json(
                                        {
                                            "type": "source_packet",
                                            "server_elapsed_ms": int(code),
                                        }
                                    ):
                                        break
                                    continue
                                if kind == "answer":
                                    if not await send_json({
                                        "type": "answer_result", "accepted": code == "accepted",
                                    }):
                                        break
                                    continue
                                if kind == "hangup":
                                    exit_pending = None
                                    confirmed = False
                                    if (
                                        attached_webcodecs and client_current() and lease is not None
                                        and not lease.closing and not lease.released
                                        and entrance_lease is not None
                                    ):
                                        try:
                                            authorize_action()
                                            confirmed = await self.controller.async_exit_attached_call(
                                                event_id, entrance_lease
                                            )
                                        except Exception as exc:
                                            _LOGGER.info(
                                                "Comelit explicit hangup unconfirmed type=%s",
                                                type(exc).__name__,
                                            )
                                    else:
                                        _LOGGER.info("Comelit call_exit rejected=client_or_lease")
                                    delivered = await send_json({
                                        "type": "hangup_result", "released": bool(confirmed),
                                    })
                                    _LOGGER.info("Comelit call_exit hangup released=%s sent=%s", confirmed, delivered)
                                    if not delivered:
                                        break
                                    if confirmed:
                                        await send_eos("intercom_media_ended")
                                        break
                                    continue
                                if kind == "app_exit":
                                    exit_pending = None
                                    confirmed = False
                                    local_only = False
                                    if (
                                        expires_at is not None
                                        and client_current()
                                        and lease is not None
                                        and not lease.closing and not lease.released
                                        and entrance_lease is not None
                                    ):
                                        try:
                                            # Revalidate the authenticated session
                                            # before sending a semantic action.
                                            self._require_session(request)
                                            if attached_webcodecs:
                                                # App exit is always a viewer-local operation.
                                                # Only an explicit authorized hangup may end
                                                # the shared native call, even for its owner.
                                                release_task = asyncio.ensure_future(
                                                    entrance_lease.release()
                                                )
                                                async with asyncio.timeout(16.0):
                                                    await asyncio.shield(release_task)
                                                confirmed = True
                                                local_only = True
                                            else:
                                                # Ordinary preview uses its existing
                                                # owner-scoped lease release. Do not
                                                # force-stop other HA consumers.
                                                native_owner = entrance_lease.native_owner
                                                release_task = asyncio.ensure_future(
                                                    entrance_lease.release()
                                                )
                                                # Keep the release alive if the confirmation
                                                # deadline or the handler cancels this wait.
                                                async with asyncio.timeout(16.0):
                                                    await asyncio.shield(release_task)
                                                    if native_owner is not None:
                                                        await native_owner.finished.wait()
                                                        confirmed = native_owner.released
                                        except Exception as exc:
                                            _LOGGER.info(
                                                "Comelit explicit app exit unconfirmed type=%s",
                                                type(exc).__name__,
                                            )
                                    else:
                                        _LOGGER.info("Comelit call_exit rejected=client_or_lease")
                                    if confirmed:
                                        app_exit_confirmed = True
                                        reason = "client_close"
                                    delivered = await send_json({
                                        "type": "app_exit_result",
                                        "released": bool(confirmed),
                                        **({"release_scope": "viewer"} if local_only else {}),
                                    })
                                    _LOGGER.info("Comelit call_exit app_exit released=%s sent=%s", confirmed, delivered)
                                    await send_eos(
                                        "client_close" if confirmed else "intercom_media_uncertain"
                                    )
                                    break
                                if kind == "client_close":
                                    reason = "client_close"
                                    break
                                if kind in {"error", "handoff_exit", "unexpected_error"}:
                                    if kind != "unexpected_error" and error_is_call_handoff(
                                        "attached_webcodecs_transport_closed"
                                        if attached_webcodecs else str(code),
                                        kind="attached"
                                        if attached_webcodecs
                                        else target.kind,
                                        delivered_units=units,
                                        ring_handoff=bool(entrance_lease and entrance_lease.call_handoff),
                                        attached_handoff=bool(entrance_lease and entrance_lease.call_handoff),
                                    ):
                                        log_event("source_eof")
                                        _LOGGER.info(
                                            "Comelit WebCodecs session ended on a "
                                            "call hand-off: code=%s",
                                            code,
                                        )
                                        await send_eos("call_handoff")
                                        break
                                    if kind == "handoff_exit" and attached_webcodecs:
                                        code = "attached_webcodecs_transport_closed"
                                    if code == "unit_too_large":
                                        log_event("unit_too_large")
                                    elif code == "backlog_exceeded":
                                        log_event("backlog_exceeded")
                                    else:
                                        log_event("source_open_failed")
                                    await close_with_error(str(code))
                                    break
                                if kind == "eos":
                                    log_event("source_eof")
                                    await send_eos(
                                        webcodecs_mod.entrance_eos_reason(
                                            str(code),
                                            kind="attached"
                                            if attached_webcodecs
                                            else target.kind,
                                            ring_handoff=bool(
                                                entrance_lease and entrance_lease.call_handoff
                                            ),
                                        )
                                    )
                                    break
                                continue

                            assert isinstance(item, webcodecs_mod.H264AccessUnit)
                            queued_units = max(0, queued_units - 1)
                            queued_bytes = max(0, queued_bytes - len(item.payload))
                            if av_independent and (video_state != "streaming" or exit_queued):
                                continue
                            if not first_source_logged:
                                first_source_logged = True
                                log_event("first_source_packet")
                            if item.codec:
                                codec = item.codec
                            keyframe = item.keyframe
                            if attached_webcodecs:
                                # WebCodecs requires a random-access first chunk.
                                # A late RTP consumer may initially demux only
                                # dependent pictures. Wait within the existing
                                # session/consumer lifetime, without a new OPEN,
                                # reclassifying arbitrary I pictures or disturbing
                                # the recording and other leases.
                                keyframe = webcodecs_mod.is_attached_random_access_unit(
                                    item.payload
                                )
                                if sequence == 0 and not keyframe:
                                    continue
                            retry_seed = None
                            if av_independent and video_needs_key:
                                keyframe = webcodecs_mod.is_attached_random_access_unit(item.payload)
                                if not keyframe:
                                    continue
                                if panel_session is not None and not webcodecs_mod.has_idr(item.payload):
                                    # WebView107 cannot initialize from recovery
                                    # SEI alone. Only the current attached owner's
                                    # compatible IDR seed may prime a fresh decoder.
                                    if (
                                        not attached_webcodecs
                                        or request.query.get("decoder_seed") != "idr-v1"
                                        or not independent_current()
                                    ):
                                        continue
                                    retry_seed = webcodecs_mod.compatible_decoder_seed(
                                        entrance_lease.decoder_seed(), item.payload
                                    )
                                    if retry_seed is None:
                                        continue
                            if codec is None:
                                sps, _pps = webcodecs_mod.split_sps_pps(item.payload)
                                codec = webcodecs_mod.derive_avc1_codec_from_sps(
                                    sps[0] if sps else None
                                )
                            if codec is None:
                                await close_with_error(
                                    "attached_webcodecs_source_failed"
                                    if attached_webcodecs
                                    else "source_open_failed"
                                )
                                break
                            if av_independent and hello_codec is not None and codec != hello_codec:
                                # A different codec cannot be decoded using
                                # the immutable hello configuration.
                                video_state = "paused"
                                video_needs_key = True
                                codec = hello_codec
                                if not await send_json({
                                    "type": "video_unavailable", "code": "source_unavailable",
                                    "generation": video_generation,
                                }):
                                    break
                                continue
                            if sequence == 0:
                                hello_codec = codec
                                hello_payload = {
                                    "type": "hello",
                                    "protocol": webcodecs_mod.WEBCODECS_PROTOCOL_VERSION,
                                    "entity_id": entity_id,
                                    "codec": codec,
                                    "max_unit_bytes": webcodecs_mod.WEBCODECS_MAX_UNIT_BYTES,
                                    "session_max_seconds": max_seconds,
                                    "zero_transcode": True,
                                    "source_kind": source_kind,
                                    "comelit_entrance_open": target.kind == "entrance",
                                    "comelit_media_started": target.kind == "entrance",
                                }
                                if attached_webcodecs:
                                    hello_payload["attached_webcodecs"] = True
                                    # Optional, authenticated panel-only decoder seed. The
                                    # real first live AU retains its sequence, PTS and bytes.
                                    # Old clients never opt in; old servers ignore the query.
                                    if (
                                        panel_session is not None
                                        and video_generation == 0
                                        and request.query.get("decoder_seed") == "idr-v1"
                                        and not webcodecs_mod.has_idr(item.payload)
                                        and entrance_lease is not None
                                        and not entrance_lease.released
                                        and client_current()
                                        and self.controller.attached_webcodecs_owner(
                                            event_id, check_sdp=False
                                        ) is entrance_lease.native_owner
                                    ):
                                        self._require_session(request)
                                        seed = webcodecs_mod.compatible_decoder_seed(
                                            entrance_lease.decoder_seed(), item.payload
                                        )
                                        if seed is not None:
                                            hello_payload["decoder_seed"] = str(base64.b64encode(seed), "ascii")
                                        _LOGGER.info("attached_panel_decoder_seed=%s", "provided" if seed is not None else "unavailable")
                                if not await send_json(hello_payload):
                                    break
                            if av_independent and exit_queued:
                                continue
                            if av_independent and video_needs_key and video_generation:
                                if not independent_current():
                                    await close_with_error("intercom_media_ended")
                                    break
                                # Ordered same-WSS acknowledgement: the next
                                # binary is this generation's proven random-access
                                # picture. No second hello or reset sequence.
                                retry_ready = {
                                    "type": "video_retry_ready",
                                    "generation": video_generation,
                                }
                                if retry_seed is not None:
                                    retry_ready["decoder_seed"] = str(base64.b64encode(retry_seed), "ascii")
                                if not await send_json(retry_ready):
                                    break
                                if exit_queued:
                                    continue
                                if not independent_current():
                                    await close_with_error("intercom_media_ended")
                                    break
                            video_needs_key = False
                            sequence += 1
                            send_now_ns = time.monotonic_ns()
                            if send_origin_ns is None:
                                send_origin_ns = send_now_ns
                            send_elapsed_us = max(
                                0,
                                (send_now_ns - send_origin_ns) // 1000,
                            )
                            frame = webcodecs_mod.WebCodecsFrame(
                                sequence=sequence,
                                media_pts_us=item.media_pts_us or 0,
                                pts_valid=item.media_pts_us is not None,
                                keyframe=keyframe,
                                payload=item.payload,
                                source_elapsed_us=item.source_elapsed_us,
                                send_elapsed_us=send_elapsed_us,
                            )
                            if not await send_bytes(
                                webcodecs_mod.encode_webcodecs_frame(frame)
                            ):
                                break
                            units += 1
                            bytes_sent += len(item.payload)
                            if keyframe:
                                keyframes += 1
                            if not first_binary_logged:
                                first_binary_logged = True
                                log_event("first_binary")
                except TimeoutError:
                    if (
                        activity_deadline_first()
                        and (not activity_current() or (
                            stream_timeout is not None and stream_timeout.expired()
                        ))
                    ):
                        # Do not spend the remaining cleanup budget writing a
                        # terminal frame to a lost viewer. The existing finally
                        # retires its exact lease; aiohttp ends the response.
                        reason = "viewer_inactive"
                        server_closing = True
                    else:
                        await send_eos("duration_limit")
                finally:
                    stream_timeout = None
        except asyncio.CancelledError:
            # Cancellation can happen in the streaming loop, before teardown
            # starts. Keep an already-established termination cause, but do
            # not fabricate a client_close when the client never closed.
            if reason == "client_close" and not (client_closed.is_set() or app_exit_confirmed):
                reason = "cancelled"
            raise
        finally:
            if (
                miniapp_session is not None and miniapp_session.panel_entrance is not None
                and miniapp_session.panel_entrance[0] is entrance_lease
            ):
                miniapp_session.panel_entrance = None
            if exit_pending:
                _LOGGER.info("Comelit call_exit dropped_before_dispatch=%s", exit_pending)
            audio_revoke(detach=True, cause="viewer_teardown")
            if panel_pacer is not None and audio_owner is not None:
                _LOGGER.info("Comelit audio scope=%s panel_tx_pacer=%d,%d,%d,%d,%d",
                    audio_owner.audio_scope, panel_pacer.accepted, panel_pacer.sent,
                    panel_pacer.expired, panel_pacer.overflow, panel_pacer.cleared)
            if audio_owner is not None:
                _LOGGER.info("Comelit audio scope=%s viewer=closed ws_rx_frames=%d ipc_rx_frames=%d",
                             audio_owner.audio_scope, audio_ws_rx_frames, audio_owner.audio_ipc_rx_frames)
            if terminal := preview_end_reason():
                reason = terminal
                _LOGGER.info("Comelit WebCodecs preview owner=%d terminal_cause=%s",
                             preview_owner.generation, preview_owner.terminal_cause)
            _LOGGER.info(
                webcodecs_mod.webcodecs_teardown_line(
                    entity_id,
                    phase="send_stalled" if send_stalled else reason,
                )
            )
            # One teardown body, one cancellation handler: whatever await is
            # interrupted, both child tasks are signalled synchronously before
            # this task unwinds, and the detached release keeps running.
            if owner_watch_task is not None:
                owner_watch_task.cancel()
            teardown_children = [
                task
                for task in (client_watch_task, source_task, owner_watch_task)
                if task is not None
            ]
            try:
                # Request producer cancellation while the old upstream can
                # still deliver packets. Its PyAV owner remains the only
                # thread that may close the container. Do not wait for the
                # source before scheduling the independent lease release.
                if source_task is not None and not source_task.done() and not source_task.cancelling():
                    source_task.cancel()
                    log_event("source_cancel_requested")
                if release_task is None and entrance_lease is not None:
                    release_task = asyncio.ensure_future(entrance_lease.release())
                if lease is not None:
                    await lease.mark_closing()
                if release_task is not None:
                    # Release first and never await it directly: `asyncio.wait`
                    # bounds the handler's wait without cancelling the release.
                    # An unfinished release keeps the manager in its own
                    # non-idle phase, which is what still refuses a second
                    # owner.
                    done, _pending = await asyncio.wait(
                        {release_task},
                        timeout=webcodecs_mod.WEBCODECS_RELEASE_JOIN_SECONDS,
                    )
                    if release_task in done:
                        try:
                            release_task.result()
                            # Local coroutine return is not remote terminal
                            # proof; the manager retains ownership authority.
                            log_event("media_release_returned")
                        except asyncio.CancelledError:
                            pass
                        except Exception:
                            errors += 1
                            _LOGGER.exception(
                                "Comelit Mini App WebCodecs entrance media "
                                "release failed"
                            )
                    else:
                        _LOGGER.info(
                            webcodecs_mod.webcodecs_teardown_line(
                                entity_id, phase="release_join_timeout"
                            )
                        )
                        release_task.add_done_callback(_consume_task_result)
                if client_watch_task is not None:
                    client_watch_task.cancel()
                    done, _pending = await asyncio.wait(
                        {client_watch_task},
                        timeout=webcodecs_mod.WEBCODECS_CLOSE_JOIN_SECONDS,
                    )
                    if client_watch_task in done:
                        _consume_task_result(client_watch_task)
                    else:
                        _LOGGER.info(
                            webcodecs_mod.webcodecs_teardown_line(
                                entity_id, phase="watcher_join_timeout"
                            )
                        )
                        client_watch_task.add_done_callback(_consume_task_result)
                if source_task is not None:
                    # Cancellation was already requested before release.
                    # A second cancel can interrupt the producer's aclose().
                    done, _pending = await asyncio.wait(
                        {source_task},
                        timeout=webcodecs_mod.WEBCODECS_SOURCE_CLOSE_JOIN_TIMEOUT,
                    )
                    if source_task in done:
                        log_event("source_task_joined")
                        try:
                            source_task.result()
                        except asyncio.CancelledError:
                            pass
                        except Exception:
                            errors += 1
                            _LOGGER.warning(
                                "Comelit Mini App WebCodecs source close failed",
                                exc_info=True,
                            )
                    else:
                        _LOGGER.info(
                            webcodecs_mod.webcodecs_teardown_line(
                                entity_id, phase="source_join_timeout"
                            )
                        )
                        source_task.add_done_callback(_consume_task_result)
            except asyncio.CancelledError:
                # A handoff can cancel the handler without a client-close
                # message. Preserve an already proven terminal reason, but
                # do not misreport an unacknowledged cancellation as a
                # deliberate viewer close.
                if reason == "client_close" and not (client_closed.is_set() or app_exit_confirmed):
                    reason = "cancelled"
                # The release may still be running detached; retrieve its late
                # result so a teardown failure cannot surface as an unhandled
                # task exception after this handler is gone.
                if release_task is not None:
                    release_task.add_done_callback(_consume_task_result)
                for task in teardown_children:
                    task.add_done_callback(_consume_task_result)
                    if not task.done() and not task.cancelling():
                        task.cancel()
                if teardown_children:
                    with contextlib.suppress(asyncio.CancelledError):
                        await asyncio.wait(
                            set(teardown_children),
                            timeout=webcodecs_mod.WEBCODECS_CLOSE_JOIN_SECONDS,
                        )
                _LOGGER.info(
                    webcodecs_mod.webcodecs_teardown_line(
                        entity_id, phase="handler_cancelled"
                    )
                )
                raise
            finally:
                async def _release_registry_after_owners_finish():
                    owners = [
                        owner
                        for owner in (source_task, release_task, source_owner_finished)
                        if owner is not None
                    ]
                    if owners:
                        await asyncio.gather(*owners, return_exceptions=True)
                    if attached_webcodecs and entrance_lease is not None:
                        if not await entrance_lease.ensure_output_retired():
                            log_event("output_retirement_unconfirmed")
                            return
                    if lease is not None:
                        await lease.release()

                registry_retirement = asyncio.create_task(_release_registry_after_owners_finish())
                registry_retirement.add_done_callback(_consume_task_result)
                # Cancellation of the handler used to skip session_close and
                # WEBCODECS_SUMMARY. Emit both synchronously, exactly once,
                # even if the release or child join was interrupted.
                # A receive-side peer CLOSE may race with the loop's
                # websocket.closed exit before its queued item is read.
                # Only the watcher event can resolve that ambiguity.
                if reason == "cancelled" and client_closed.is_set():
                    reason = "client_close"
                log_event("session_close")
                _LOGGER.info(
                    webcodecs_mod.webcodecs_summary_line(
                        entity_id,
                        units=units,
                        keyframes=keyframes,
                        bytes_sent=bytes_sent,
                        errors=errors,
                        reason=reason,
                    )
                )

        return websocket


class HAEntranceWebCodecsView(MiniAppCameraWebCodecsView):
    url = r"/api/comelit/entrance/{entity_id}/webcodecs"
    name = "api:comelit:entrance_webcodecs"
    requires_auth = True

    def _require_entrance_access(
        self, request: web.Request, entity_id: str
    ) -> MiniAppWebCodecsTarget:
        if request.headers.get("Origin") != f"{request.scheme}://{request.host}":
            raise web.HTTPForbidden
        # A long-lived WSS request carries a cached user object. Check the
        # exact live HA refresh token as well, including signed authSig paths.
        from homeassistant.components.http.auth_util import async_user_not_allowed_do_auth
        from homeassistant.components.http.const import KEY_HASS_REFRESH_TOKEN_ID

        user = request.get("hass_user")
        token_id = request.get(KEY_HASS_REFRESH_TOKEN_ID)
        if (user is None or not isinstance(getattr(user, "id", None), str) or not user.id
            or not isinstance(token_id, str) or not token_id):
            raise web.HTTPForbidden
        token = self.controller.hass.auth.async_get_refresh_token(token_id)
        if (token is None or token.user is not user
            or async_user_not_allowed_do_auth(self.controller.hass, user, request)
            or not user.permissions.check_entity(entity_id, "read")):
            raise web.HTTPForbidden
        try:
            return self.controller.get_ha_entrance_target(entity_id)
        except MiniAppOperationError:
            raise web.HTTPNotFound from None

    async def get(self, request: web.Request, entity_id: str) -> web.StreamResponse:
        if "authSig" not in request.query or request.headers.get("Authorization"):
            raise web.HTTPForbidden
        target = self._require_entrance_access(request, entity_id)
        principal = request["hass_user"].id
        loop = asyncio.get_running_loop()
        task = asyncio.current_task()
        timer = None
        revoked = False

        def authorize():
            self._require_entrance_access(request, entity_id)
            if request["hass_user"].id != principal:
                raise web.HTTPForbidden

        def check():
            nonlocal timer, revoked
            try:
                authorize()
            except web.HTTPException:
                revoked = True
                task.cancel()
            else:
                timer = loop.call_later(1, check)

        timer = loop.call_later(1, check)
        try:
            return await self._serve_webcodecs(
                request, target, authorize_hangup=authorize, ha_principal=principal,
            )
        except asyncio.CancelledError:
            if not revoked:
                raise
            if request.get("comelit_panel_response_started") and getattr(request, "transport", None):
                request.transport.close()
            raise web.HTTPForbidden from None
        finally:
            timer.cancel()

    async def post(self, request: web.Request, entity_id: str) -> web.Response:
        if "authSig" in request.query:
            raise web.HTTPForbidden
        self._require_entrance_access(request, entity_id)
        event_id = request.query.get("event_id")
        identity = ("ha", request["hass_user"].id)

        def authorize_attached_park():
            self._require_entrance_access(request, entity_id)
            if request["hass_user"].id != identity[1]:
                raise web.HTTPForbidden
            lease = self.controller.attached_viewer_for_identity(event_id, identity)
            if lease is None:
                raise web.HTTPForbidden
            if not self.controller.attached_may_end_call(lease, for_park=True):
                raise web.HTTPConflict

        try:
            result = await self.controller.async_park_webcodecs_entrance(
                **({"event_id": event_id, "authorize": authorize_attached_park}
                   if event_id is not None else {})
            )
        except MiniAppOperationError as exc:
            return _json_response({"error": str(exc)}, status=HTTPStatus.CONFLICT)
        return _json_response(result)


class MiniAppCameraDiagnosticsView(_MiniAppView):
    url = r"/api/comelit/miniapp/camera/{entity_id}/diagnostics"
    name = "api:comelit:miniapp:camera_diagnostics"

    def __init__(self, controller: ComelitMiniAppController) -> None:
        super().__init__(controller)
        self._rate_limiter = MiniAppDiagnosticsRateLimiter()

    async def post(self, request: web.Request, entity_id: str) -> web.Response:
        self._require_miniapp_marker(request)
        token, session = self._require_session(request)
        if (
            not entity_id.startswith("camera.")
            or entity_id not in self.controller._allowed_camera_entity_ids()
        ):
            raise web.HTTPNotFound

        body = await request.content.read(2049)
        self._require_session(request)
        try:
            payload = loads_limited(body)
            line = format_log_line(entity_id, payload)
        except MiniAppDiagnosticsError:
            return _json_response(
                {"error": "invalid_diagnostics_event"},
                status=HTTPStatus.BAD_REQUEST,
            )
        if not self._rate_limiter.accept(
            token,
            entity_id,
            expires_at=float(session.expires_at),
            now=time.time(),
        ):
            return _json_response(
                {"error": "diagnostics_rate_limited"},
                status=HTTPStatus.TOO_MANY_REQUESTS,
            )

        _LOGGER.info(line)
        return _json_response({"ok": True})


class MiniAppMediaView(_MiniAppView):
    url = r"/api/comelit/miniapp/media/{media_id}/{tail:.*}"
    name = "api:comelit:miniapp:media"

    @_while_panel_authorized
    async def get(
        self,
        request: web.Request,
        media_id: str,
        tail: str,
    ) -> web.StreamResponse:
        token, _session = self._require_session(request)
        try:
            upstream_path = self.controller.resolve_media_upstream_path(
                media_id,
                token,
                tail,
            )
        except MiniAppOperationError as exc:
            raise web.HTTPNotFound from exc

        try:
            base = get_url(
                self.controller.hass,
                allow_internal=True,
                allow_external=False,
                prefer_external=False,
                allow_cloud=False,
            )
        except (NoURLAvailableError, ValueError) as exc:
            raise web.HTTPServiceUnavailable from exc

        upstream_url = urljoin(
            base.rstrip("/") + "/",
            upstream_path.lstrip("/"),
        )
        if request.query_string:
            upstream_url = f"{upstream_url}?{request.query_string}"

        forward_headers: dict[str, str] = {}
        if range_header := request.headers.get("Range"):
            forward_headers["Range"] = range_header

        client = async_get_clientsession(self.controller.hass)
        try:
            async with client.get(
                upstream_url,
                headers=forward_headers,
                allow_redirects=False,
            ) as upstream:
                headers = {
                    "Cache-Control": "no-store",
                    "X-Content-Type-Options": "nosniff",
                }
                for header in ("Content-Type", "Content-Range", "Accept-Ranges"):
                    if value := upstream.headers.get(header):
                        headers[header] = value

                response = web.StreamResponse(
                    status=upstream.status,
                    headers=headers,
                )
                await response.prepare(request)
                if _session.panel_verifier is not None:
                    request["comelit_panel_response_started"] = True
                try:
                    async for chunk in upstream.content.iter_chunked(64 * 1024):
                        await response.write(chunk)
                except ConnectionResetError:
                    pass
                return response
        except TimeoutError as exc:
            raise web.HTTPGatewayTimeout from exc
        except ClientError as exc:
            raise web.HTTPBadGateway from exc


def async_register_miniapp_views(
    hass: HomeAssistant,
    controller: ComelitMiniAppController,
    frontend_url: str,
) -> None:
    """Register embedded Mini App views on Home Assistant's HTTP server."""
    hass.http.register_view(MiniAppIndexView(controller, frontend_url))
    hass.http.register_view(MiniAppSessionView(controller))
    hass.http.register_view(MiniAppPanelSessionView(controller))
    hass.http.register_view(MiniAppPanelMuteView(controller))
    hass.http.register_view(MiniAppPanelHomeView(controller))
    hass.http.register_view(MiniAppBootstrapView(controller))
    hass.http.register_view(MiniAppStateView(controller))
    hass.http.register_view(MiniAppDoorView(controller))
    hass.http.register_view(MiniAppEntranceParkView(controller))
    hass.http.register_view(MiniAppCameraStreamView(controller))
    hass.http.register_view(MiniAppCameraMSEView(controller))
    hass.http.register_view(MiniAppCameraWebCodecsView(controller))
    hass.http.register_view(HAEntranceWebCodecsView(controller))
    hass.http.register_view(MiniAppCameraWebRTCView(controller))
    hass.http.register_view(MiniAppCameraDiagnosticsView(controller))
    hass.http.register_view(MiniAppMediaView(controller))
