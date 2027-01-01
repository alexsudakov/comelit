from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers.selector import TextSelector, TextSelectorConfig, TextSelectorType

from .const import (
    CONF_DEVICE_UUID,
    CONF_MINIAPP_ALLOWED_USER_IDS,
    CONF_MINIAPP_BOT_ID,
    CONF_MINIAPP_ENABLED,
    CONF_PANEL_ENABLED,
    CONF_RECORD_VISITOR_AUDIO,
    CONF_RECORD_VISITOR_AUDIO_REVISION,
    CONF_RECORD_VISITOR_AUDIO_FULL_CLIP,
    CONF_RECORD_VISITOR_AUDIO_EXTENDED_CLIP,
    CONF_PANEL_GENERATION,
    DATA_MINIAPP,
    CONF_MINIAPP_SURVEILLANCE_LABEL,
    CONF_OAUTH_ACCESS_TOKEN,
    CONF_OAUTH_EXPIRES_AT,
    CONF_OAUTH_REFRESH_TOKEN,
    CONF_OAUTH_SCOPE,
    CONF_VIP_TOKEN,
    DOMAIN,
)


def _clean_required(value: object) -> str:
    result = str(value or "").strip()
    if not result:
        raise ValueError("required value is empty")
    return result


def _vip_token(value: object) -> str:
    result = _clean_required(value)
    if len(result) != 32 or any(ch not in "0123456789abcdefABCDEF" for ch in result):
        raise ValueError("VIP token must be 32 hex characters")
    return result


def _normalized_user_ids(value: object) -> str:
    raw = str(value or "")
    result: set[int] = set()
    for item in raw.split(","):
        item = item.strip()
        if not item:
            continue
        user_id = int(item)
        if user_id <= 0:
            raise ValueError("Telegram user ids must be positive")
        result.add(user_id)
    if not result:
        raise ValueError("at least one Telegram user id is required")
    return ",".join(str(user_id) for user_id in sorted(result))


def _normalized_bot_id(value: object) -> str:
    bot_id = int(str(value or "").strip())
    if bot_id <= 0:
        raise ValueError("Telegram bot id must be positive")
    return str(bot_id)


class ComelitConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Configure the direct Home Assistant Comelit P2P ring listener."""

    VERSION = 2

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> config_entries.OptionsFlow:
        """Return the Comelit options flow."""
        return ComelitOptionsFlow()

    async def async_step_user(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}

        if user_input is not None:
            try:
                device_uuid = _clean_required(user_input[CONF_DEVICE_UUID])
                vip_token = _vip_token(user_input[CONF_VIP_TOKEN])
                oauth_access_token = _clean_required(
                    user_input[CONF_OAUTH_ACCESS_TOKEN]
                )
                oauth_refresh_token = str(
                    user_input.get(CONF_OAUTH_REFRESH_TOKEN) or ""
                ).strip()
                oauth_scope = str(user_input.get(CONF_OAUTH_SCOPE) or "").strip()
            except (ValueError, KeyError):
                errors["base"] = "invalid_config"
            else:
                await self.async_set_unique_id(device_uuid)
                self._abort_if_unique_id_configured()
                data = {
                    CONF_DEVICE_UUID: device_uuid,
                    CONF_VIP_TOKEN: vip_token,
                    CONF_OAUTH_ACCESS_TOKEN: oauth_access_token,
                }
                if oauth_refresh_token:
                    data[CONF_OAUTH_REFRESH_TOKEN] = oauth_refresh_token
                if oauth_scope:
                    data[CONF_OAUTH_SCOPE] = oauth_scope
                return self.async_create_entry(title="Comelit", data=data)

        schema = vol.Schema(
            {
                vol.Required(CONF_DEVICE_UUID): TextSelector(
                    TextSelectorConfig(type=TextSelectorType.TEXT)
                ),
                vol.Required(CONF_VIP_TOKEN): TextSelector(
                    TextSelectorConfig(type=TextSelectorType.PASSWORD)
                ),
                vol.Required(CONF_OAUTH_ACCESS_TOKEN): TextSelector(
                    TextSelectorConfig(type=TextSelectorType.PASSWORD)
                ),
                vol.Optional(CONF_OAUTH_REFRESH_TOKEN): TextSelector(
                    TextSelectorConfig(type=TextSelectorType.PASSWORD)
                ),
                vol.Optional(CONF_OAUTH_SCOPE): TextSelector(
                    TextSelectorConfig(type=TextSelectorType.TEXT)
                ),
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_reauth(
        self, entry_data: dict[str, Any]
    ):
        """Start reauthentication after an OAuth invalid_grant."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ):
        """Replace only OAuth credentials and reload the existing entry."""
        errors: dict[str, str] = {}
        entry = self._get_reauth_entry()
        if user_input is not None:
            try:
                access = _clean_required(user_input[CONF_OAUTH_ACCESS_TOKEN])
                refresh = str(
                    user_input.get(CONF_OAUTH_REFRESH_TOKEN) or ""
                ).strip()
                scope = str(user_input.get(CONF_OAUTH_SCOPE) or "").strip()
            except (ValueError, KeyError):
                errors["base"] = "invalid_config"
            else:
                data = dict(entry.data)
                data[CONF_OAUTH_ACCESS_TOKEN] = access
                if refresh:
                    data[CONF_OAUTH_REFRESH_TOKEN] = refresh
                else:
                    data.pop(CONF_OAUTH_REFRESH_TOKEN, None)
                if scope:
                    data[CONF_OAUTH_SCOPE] = scope
                else:
                    data.pop(CONF_OAUTH_SCOPE, None)
                data.pop(CONF_OAUTH_EXPIRES_AT, None)
                return self.async_update_reload_and_abort(entry, data=data)

        schema = vol.Schema(
            {
                vol.Required(CONF_OAUTH_ACCESS_TOKEN): TextSelector(
                    TextSelectorConfig(type=TextSelectorType.PASSWORD)
                ),
                vol.Optional(CONF_OAUTH_REFRESH_TOKEN): TextSelector(
                    TextSelectorConfig(type=TextSelectorType.PASSWORD)
                ),
                vol.Optional(
                    CONF_OAUTH_SCOPE,
                    default=str(entry.data.get(CONF_OAUTH_SCOPE) or ""),
                ): TextSelector(TextSelectorConfig(type=TextSelectorType.TEXT)),
            }
        )
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=schema,
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ):
        """Replace only the ViP token and reload the existing entry."""
        errors: dict[str, str] = {}
        entry = self._get_reconfigure_entry()

        if user_input is not None:
            try:
                vip_token = _vip_token(user_input[CONF_VIP_TOKEN])
            except (ValueError, KeyError):
                errors["base"] = "invalid_config"
            else:
                if vip_token == entry.data.get(CONF_VIP_TOKEN):
                    return self.async_abort(reason="vip_token_unchanged")
                return self.async_update_reload_and_abort(
                    entry,
                    data_updates={CONF_VIP_TOKEN: vip_token},
                )

        schema = vol.Schema(
            {
                vol.Required(CONF_VIP_TOKEN): TextSelector(
                    TextSelectorConfig(type=TextSelectorType.PASSWORD)
                )
            }
        )
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=schema,
            errors=errors,
        )


class ComelitOptionsFlow(config_entries.OptionsFlow):
    """Configure optional Comelit product surfaces."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None):
        errors: dict[str, str] = {}
        current = self.config_entry.options

        if user_input is not None:
            panel_enabled = bool(user_input.get(CONF_PANEL_ENABLED, False))
            enabled = bool(user_input.get(CONF_MINIAPP_ENABLED, False))
            try:
                if enabled:
                    bot_id = _normalized_bot_id(user_input.get(CONF_MINIAPP_BOT_ID))
                    allowed_users = _normalized_user_ids(
                        user_input.get(CONF_MINIAPP_ALLOWED_USER_IDS)
                    )
                else:
                    bot_id = str(user_input.get(CONF_MINIAPP_BOT_ID) or "").strip()
                    allowed_users = str(
                        user_input.get(CONF_MINIAPP_ALLOWED_USER_IDS) or ""
                    ).strip()
                surveillance_label = str(
                    user_input.get(CONF_MINIAPP_SURVEILLANCE_LABEL) or ""
                ).strip()
            except (TypeError, ValueError):
                errors["base"] = "invalid_miniapp_config"
            else:
                generation = current.get(CONF_PANEL_GENERATION, 0)
                if (not panel_enabled and current.get(CONF_PANEL_ENABLED)
                        or user_input.get("panel_revoke")):
                    generation += 1
                record_audio = user_input.get(CONF_RECORD_VISITOR_AUDIO) is True
                full_clip = record_audio and user_input.get(CONF_RECORD_VISITOR_AUDIO_FULL_CLIP) is True
                extended_clip = full_clip and user_input.get(CONF_RECORD_VISITOR_AUDIO_EXTENDED_CLIP) is True
                audio_revision = current.get(CONF_RECORD_VISITOR_AUDIO_REVISION, 0)
                if type(audio_revision) is not int or audio_revision < 0:
                    audio_revision = 0
                if (record_audio != (current.get(CONF_RECORD_VISITOR_AUDIO) is True)
                        or full_clip != (current.get(CONF_RECORD_VISITOR_AUDIO_FULL_CLIP) is True)
                        or extended_clip != (current.get(CONF_RECORD_VISITOR_AUDIO_EXTENDED_CLIP) is True)):
                    audio_revision += 1
                options = {
                    CONF_PANEL_ENABLED: panel_enabled,
                    CONF_RECORD_VISITOR_AUDIO: record_audio,
                    CONF_RECORD_VISITOR_AUDIO_FULL_CLIP: full_clip,
                    CONF_RECORD_VISITOR_AUDIO_EXTENDED_CLIP: extended_clip,
                    CONF_RECORD_VISITOR_AUDIO_REVISION: audio_revision,
                    CONF_PANEL_GENERATION: generation,
                    CONF_MINIAPP_ENABLED: enabled,
                    CONF_MINIAPP_BOT_ID: bot_id,
                    CONF_MINIAPP_ALLOWED_USER_IDS: allowed_users,
                    CONF_MINIAPP_SURVEILLANCE_LABEL: surveillance_label,
                }
                if panel_enabled and user_input.get("panel_pair"):
                    controller = self.hass.data.get(DOMAIN, {}).get(DATA_MINIAPP)
                    scope = f"{self.config_entry.entry_id}:{generation}"
                    if controller is None or controller.panel_scope != scope:
                        errors["base"] = "panel_enable_first"
                    else:
                        self._panel_code = controller.panel.issue(scope)
                        return await self.async_step_panel_code()
                else:
                    return self.async_create_entry(title="", data=options)

        schema = vol.Schema(
            {
                vol.Optional(
                    CONF_PANEL_ENABLED,
                    default=bool(current.get(CONF_PANEL_ENABLED, False)),
                ): bool,
                vol.Optional(
                    CONF_RECORD_VISITOR_AUDIO,
                    default=current.get(CONF_RECORD_VISITOR_AUDIO) is True,
                ): bool,
                vol.Optional(
                    CONF_RECORD_VISITOR_AUDIO_FULL_CLIP,
                    default=current.get(CONF_RECORD_VISITOR_AUDIO_FULL_CLIP) is True,
                ): bool,
                vol.Optional(
                    CONF_RECORD_VISITOR_AUDIO_EXTENDED_CLIP,
                    default=current.get(CONF_RECORD_VISITOR_AUDIO_EXTENDED_CLIP) is True,
                ): bool,
                vol.Optional("panel_pair", default=False): bool,
                vol.Optional("panel_revoke", default=False): bool,
                vol.Optional(
                    CONF_MINIAPP_ENABLED,
                    default=bool(current.get(CONF_MINIAPP_ENABLED, False)),
                ): bool,
                vol.Optional(
                    CONF_MINIAPP_BOT_ID,
                    default=str(current.get(CONF_MINIAPP_BOT_ID, "")),
                ): TextSelector(TextSelectorConfig(type=TextSelectorType.TEXT)),
                vol.Optional(
                    CONF_MINIAPP_ALLOWED_USER_IDS,
                    default=str(current.get(CONF_MINIAPP_ALLOWED_USER_IDS, "")),
                ): TextSelector(TextSelectorConfig(type=TextSelectorType.TEXT)),
                vol.Optional(
                    CONF_MINIAPP_SURVEILLANCE_LABEL,
                    default=str(current.get(CONF_MINIAPP_SURVEILLANCE_LABEL, "")),
                ): TextSelector(TextSelectorConfig(type=TextSelectorType.TEXT)),
            }
        )
        return self.async_show_form(
            step_id="init",
            data_schema=schema,
            errors=errors,
        )

    async def async_step_panel_code(self, user_input=None):
        if user_input is not None:
            return self.async_abort(reason="panel_code_closed")
        return self.async_show_form(
            step_id="panel_code",
            description_placeholders={"code": self._panel_code},
        )
