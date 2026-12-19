"""One climate entity per controllable room, plus the override services."""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.components.climate import (
    ClimateEntity,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_platform
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import RadiateConfigEntry
from .api import RadiateError
from .const import DOMAIN
from .entity import RadiateEntity

SETPOINT_MIN_C = 5.0
SETPOINT_MAX_C = 28.0
OVERRIDE_UNTIL = ("next_change", "duration", "cleared")
OVERRIDE_MAX_MIN = 7 * 24 * 60
ATTR_UNTIL = "until"
ATTR_DURATION_MIN = "duration_min"
# Radiate's heating mode as Home Assistant's. In `frost`, rooms follow no schedule and only
# frost protection heats them, which is what "off" means on most thermostats.
HVAC_MODES = {"auto": HVACMode.AUTO, "frost": HVACMode.OFF, "off": HVACMode.OFF}


def heat_delivered(state: dict[str, Any]) -> bool:
    """Is the boiler sending heat to the radiators now?

    Its thermostat cycles the burner inside a burn while hot water keeps flowing, so a burner
    that is off for a moment doesn't count against it. Store recovery does: the boiler heats
    the hot-water store first, though only a metered store shows it. So does a burn Radiate
    has found no heat in. `boiler.relay` is Radiate's own command, so it proves nothing;
    `relay_read` is False when no relay could be read (no Shelly, or out of reach).
    """
    boiler = state.get("boiler") or {}
    if boiler.get("state") != "firing" or boiler.get("relay_read") is False:
        return False
    if (state.get("store") or {}).get("burner"):
        return False
    return not any(a.get("code") == "boiler.no_heat" for a in state.get("alert_details") or [])


async def async_setup_entry(
    hass: HomeAssistant,
    entry: RadiateConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data.coordinator
    async_add_entities(
        RadiateClimate(coordinator, room)
        for room in coordinator.house["rooms"]
        if room["controllable"]
    )
    platform = entity_platform.async_get_current_platform()
    platform.async_register_entity_service(
        "set_override",
        {
            vol.Required(ATTR_TEMPERATURE): vol.All(
                vol.Coerce(float), vol.Range(min=SETPOINT_MIN_C, max=SETPOINT_MAX_C)
            ),
            vol.Optional(ATTR_UNTIL): vol.In(OVERRIDE_UNTIL),
            vol.Optional(ATTR_DURATION_MIN): vol.All(
                cv.positive_int, vol.Range(min=1, max=OVERRIDE_MAX_MIN)
            ),
        },
        "async_set_override",
    )
    platform.async_register_entity_service("clear_override", None, "async_clear_override")


class RadiateClimate(RadiateEntity, ClimateEntity):
    _attr_name = None
    _attr_translation_key = "room"
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_supported_features = ClimateEntityFeature.TARGET_TEMPERATURE
    _attr_min_temp = SETPOINT_MIN_C
    _attr_max_temp = SETPOINT_MAX_C
    _attr_target_temperature_step = 0.5

    def __init__(self, coordinator, room: dict) -> None:
        super().__init__(coordinator, "climate", room)

    @property
    def native_current_temperature(self) -> float | None:
        return self.room.get("temperature")

    @property
    def native_target_temperature(self) -> float | None:
        return self.room.get("target")

    @property
    def hvac_mode(self) -> HVACMode | None:
        """The house's heating mode; None for one this integration doesn't know."""
        return HVAC_MODES.get(self.coordinator.data.get("mode", "auto"))

    @property
    def hvac_modes(self) -> list[HVACMode]:
        """Only the current mode: it belongs to the house, so a room offers no other. The
        "Heating mode" select changes it."""
        return [self.hvac_mode or HVACMode.AUTO]

    @property
    def hvac_action(self) -> HVACAction:
        """Heating only while this room takes heat the boiler is delivering. A room that
        waits for a burn, or whose valves are still opening, is idle."""
        r = self.room
        takes_heat = (r.get("calling") or r.get("topup")) and not r.get("fire")
        if takes_heat and heat_delivered(self.coordinator.data):
            return HVACAction.HEATING
        return HVACAction.OFF if self.hvac_mode == HVACMode.OFF else HVACAction.IDLE

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        r = self.room
        override = r.get("override") or {}
        return {
            "opening_limit": r.get("opening"),
            "calling": r.get("calling"),
            "preheating": r.get("preheating"),
            "fire": r.get("fire"),
            "learning": r.get("learning") or "active",
            "reason": r.get("reason"),
            "override_setpoint": override.get("setpoint"),
            "override_until": override.get("until"),
            "override_expires_in_min": override.get("expires_in_min"),
        }

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        return None  # only the current mode is offered, so there is nothing to change

    async def _post_setpoint(self, setpoint: float | None, **options: Any) -> None:
        try:
            await self.coordinator.client.set_setpoint(self._room_id, setpoint, **options)
        except RadiateError as err:
            raise HomeAssistantError(f"Radiate: {err}") from err
        await self.coordinator.async_request_refresh()

    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Override until the room's next scheduled change (the server's default)."""
        await self._post_setpoint(kwargs[ATTR_TEMPERATURE])

    async def async_set_override(
        self, temperature: float, until: str | None = None, duration_min: int | None = None
    ) -> None:
        if until == "duration" and duration_min is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="duration_needed"
            )
        if duration_min is not None and until not in (None, "duration"):
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="duration_conflict"
            )
        await self._post_setpoint(temperature, until=until, duration_min=duration_min)

    async def async_clear_override(self) -> None:
        await self._post_setpoint(None)
