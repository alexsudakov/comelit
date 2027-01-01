from __future__ import annotations

import asyncio
from collections.abc import Callable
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
from . import webcodecs_session as webcodecs_session_mod


_LOGGER = logging.getLogger(__name__)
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
        self, controller: ComelitMiniAppController, frontend_url: str,
        *, panel_frontend_url: str | None = None, frontend_revision: str | None = None,
    ) -> None:
        super().__init__(controller)
        self._frontend_url = frontend_url
        self._panel_frontend_url = panel_frontend_url or frontend_url
        self._frontend_revision = frontend_revision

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
                text=html.replace(
                    "__COMELIT_FRONTEND_URL__",
                    self._panel_frontend_url if panel else self._frontend_url,
                ).replace(
                    # Only remotely served panel assets get a query suffix.
                    # The APK's native host/viewer intercept requires exact
                    # query-free URLs. Telegram already uses the revised path.
                    "__COMELIT_EXTERNAL_ASSET_QUERY__",
                    f"?rev={self._frontend_revision}" if panel and self._frontend_revision else "",
                ).replace(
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
            # Every Mini App viewer must park only its own live session.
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
        session = webcodecs_session_mod.WebCodecsViewerSession(
            self.controller, self._require_session,
        )
        return await session.run(
            request, target, expires_at=expires_at,
            authorize_hangup=authorize_hangup, panel_session=panel_session,
            miniapp_session=miniapp_session, ha_principal=ha_principal,
        )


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
    *, panel_frontend_url: str | None = None, frontend_revision: str | None = None,
) -> None:
    """Register embedded Mini App views on Home Assistant's HTTP server."""
    hass.http.register_view(MiniAppIndexView(
        controller, frontend_url,
        panel_frontend_url=panel_frontend_url, frontend_revision=frontend_revision,
    ))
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
