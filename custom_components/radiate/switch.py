"""Manual "fire lit" switch for rooms with an open fire or stove, and a switch for each oil
appliance such as a range cooker."""

from __future__ import annotations

from functools import partial
from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import RadiateConfigEntry
from .api import RadiateError
from .entity import RadiateEntity, add_as_reported, appliance, appliances


async def async_setup_entry(
    hass: HomeAssistant,
    entry: RadiateConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data.coordinator
    async_add_entities(
        RoomFireSwitch(coordinator, room)
        for room in coordinator.house["rooms"]
        if room.get("heat_source") == "episodic"
    )
    add_as_reported(
        entry,
        async_add_entities,
        lambda state: {
            a["id"]: partial(ApplianceSwitch, coordinator, a) for a in appliances(state)
        },
    )


class RoomFireSwitch(RadiateEntity, SwitchEntity):
    """Posts `rooms/{id}/fire`, and shows the server's manual flag (`fire_switch`)."""

    _attr_translation_key = "fire_switch"

    def __init__(self, coordinator, room: dict) -> None:
        super().__init__(coordinator, "fire_switch", room)

    @property
    def is_on(self) -> bool:
        return bool(self.room.get("fire_switch"))

    async def _set(self, lit: bool) -> None:
        try:
            await self.coordinator.client.set_fire(self._room_id, lit)
        except RadiateError as err:
            raise HomeAssistantError(f"Radiate: {err}") from err
        await self.coordinator.async_request_refresh()

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._set(False)


class ApplianceSwitch(RadiateEntity, SwitchEntity):
    """Posts `appliances/{id}`: whether the owner has the appliance on. It doesn't switch the
    appliance. It tells Radiate whether to expect it to use oil."""

    _attr_translation_key = "appliance"

    def __init__(self, coordinator, found: dict) -> None:
        super().__init__(coordinator, f"appliance_{found['id']}")
        self._appliance_id = found["id"]
        self._attr_translation_placeholders = {"appliance": found["name"]}

    @property
    def _appliance(self) -> dict:
        return appliance(self.coordinator.data, self._appliance_id)

    @property
    def available(self) -> bool:
        return super().available and bool(self._appliance)

    @property
    def is_on(self) -> bool | None:
        return self._appliance.get("on")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"switched_at": self._appliance.get("switched_at")}

    async def _set(self, on: bool) -> None:
        try:
            await self.coordinator.client.set_appliance(self._appliance_id, on)
        except RadiateError as err:
            raise HomeAssistantError(f"Radiate: {err}") from err
        await self.coordinator.async_request_refresh()

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._set(False)
