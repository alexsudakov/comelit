from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .call_state import CALL_STATES
from .const import (
    CALL_STATE_ENTITY_ID,
    CALL_STATE_UNIQUE_ID,
    DATA_RUNTIMES,
    DATA_SUPERVISORS,
    DOMAIN,
    LISTENER_STATUS_ENTITY_ID,
    LISTENER_STATUS_UNIQUE_ID,
)
from .runtime import ComelitRingRuntime
from .supervisor import ComelitRuntimeSupervisor, LISTENER_STATES


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    domain_data = hass.data.get(DOMAIN, {})
    supervisor: ComelitRuntimeSupervisor | None = (
        domain_data.get(DATA_SUPERVISORS, {}).get(entry.entry_id)
    )
    runtime: ComelitRingRuntime | None = (
        domain_data.get(DATA_RUNTIMES, {}).get(entry.entry_id)
    )

    entities: list[SensorEntity] = []
    if supervisor is not None:
        entities.append(ComelitListenerStatusSensor(supervisor))
    if runtime is not None:
        entities.append(ComelitCallStateSensor(runtime))
    if entities:
        async_add_entities(entities)


class ComelitListenerStatusSensor(SensorEntity):
    """Diagnostic state of the persistent Comelit Ring/Door listener."""

    _attr_name = "Comelit — Listener"
    _attr_unique_id = LISTENER_STATUS_UNIQUE_ID
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = list(LISTENER_STATES)
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:connection"
    _attr_should_poll = False

    def __init__(self, supervisor: ComelitRuntimeSupervisor) -> None:
        self._supervisor = supervisor
        self.entity_id = LISTENER_STATUS_ENTITY_ID

    @property
    def native_value(self) -> str:
        return self._supervisor.state

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        status = self._supervisor.status()
        return {
            "supervisor_running": status["supervisor_running"],
            "runtime_running": status["runtime_running"],
            "listener_ready": status["listener_ready"],
            "preview_transport_ready": status.get("preview_transport_ready", False),
            "media_paused": status["media_paused"],
            "reconnect_count": status["reconnect_count"],
            "consecutive_failures": status.get("consecutive_failures"),
            "reconnect_delay_seconds": status.get("reconnect_delay_seconds"),
            "last_ready": status["last_ready"],
            "last_error": status["last_error"],
            "last_native_exit_code": status["last_native_exit_code"],
            "last_native_failure_markers": status[
                "last_native_failure_markers"
            ],
            "native_exit_context": status.get("native_exit_context"),
            "native_exit_classification": status.get(
                "native_exit_classification"
            ),
            "media_diagnostics": status.get("media_diagnostics"),
            "last_attached_stop_failure_stage": status.get(
                "last_attached_stop_failure_stage"
            ),
            "attached_stop_recovery_required": status.get(
                "attached_stop_recovery_required"
            ),
            "last_attached_stop_recovery_error": status.get(
                "last_attached_stop_recovery_error"
            ),
            "cycle_duration_seconds": status["cycle_duration_seconds"],
            "ring_episode": status.get("ring_episode"),
        }

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            self._supervisor.async_add_status_listener(
                self._handle_status_update, include_runtime=True
            )
        )

    def _handle_status_update(self) -> None:
        self.async_write_ha_state()


class ComelitCallStateSensor(SensorEntity):
    """Authoritative current Comelit call state reconstructed by the runtime."""

    _attr_name = "Comelit — Вызов"
    _attr_unique_id = CALL_STATE_UNIQUE_ID
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = list(CALL_STATES)
    _attr_icon = "mdi:phone-in-talk"
    _attr_should_poll = False

    def __init__(self, runtime: ComelitRingRuntime) -> None:
        self._runtime = runtime
        self.entity_id = CALL_STATE_ENTITY_ID

    @property
    def native_value(self) -> str:
        return str(self._runtime.call_status()["state"])

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        status = self._runtime.call_status()
        return {
            "panel": status["panel"],
            "event_id": status["event_id"],
            "started_at": status["started_at"],
            "media_attached": status["media_attached"],
            "conversation_active": status["conversation_active"],
            "last_error": status["last_error"],
            "state_timeout_seconds": status.get("state_timeout_seconds"),
        }

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            self._runtime.async_add_status_listener(self._handle_status_update)
        )

    def _handle_status_update(self) -> None:
        self.async_write_ha_state()
