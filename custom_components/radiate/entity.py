"""Shared entity base: one device for the house, one per room."""

from __future__ import annotations

from collections.abc import Callable

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import RadiateCoordinator


def house_device(coordinator: RadiateCoordinator) -> DeviceInfo:
    house = coordinator.house
    return DeviceInfo(
        identifiers={(DOMAIN, house["id"])},
        name="Radiate",
        manufacturer="Radiate",
        model=f"Radiate ({house.get('driver', 'server')})",
        sw_version=house.get("version"),
    )


def appliances(state: dict) -> list[dict]:
    """The oil appliances on the tank besides the boiler, such as a range cooker."""
    return (state.get("oil") or {}).get("appliances") or []


def appliance(state: dict, appliance_id: str) -> dict:
    return next((a for a in appliances(state) if a["id"] == appliance_id), {})


def add_as_reported(
    entry,
    async_add_entities: AddConfigEntryEntitiesCallback,
    found: Callable[[dict], dict[str, Callable[[], Entity]]],
) -> None:
    """Add entities now and as the server comes to report them, such as a range cooker
    named in Radiate's settings. `found` gives each one's key and how to make it."""
    coordinator = entry.runtime_data.coordinator
    added: set[str] = set()

    @callback
    def add() -> None:
        new = {k: make for k, make in found(coordinator.data).items() if k not in added}
        added.update(new)
        if new:
            async_add_entities([make() for make in new.values()])

    add()
    entry.async_on_unload(coordinator.async_add_listener(add))


class RadiateEntity(CoordinatorEntity[RadiateCoordinator]):
    _attr_has_entity_name = True
    _appliance_id: str | None = None  # the oil appliance it is named after

    def __init__(self, coordinator: RadiateCoordinator, key: str, room: dict | None = None) -> None:
        super().__init__(coordinator)
        house_id = coordinator.house["id"]
        self._room_id = room["id"] if room else None
        self._attr_unique_id = f"{house_id}_{self._room_id or 'house'}_{key}"
        if room:
            self._attr_device_info = DeviceInfo(
                identifiers={(DOMAIN, f"{house_id}_{room['id']}")},
                name=room["name"],
                manufacturer="Radiate",
                model="Room",
                via_device_id=coordinator.house_device_id,
            )
        else:
            self._attr_device_info = house_device(coordinator)

    @callback
    def _handle_coordinator_update(self) -> None:
        self._follow_name()
        super()._handle_coordinator_update()

    def _follow_name(self) -> None:
        """Take an appliance's new name. Home Assistant keeps a name it has worked out, so
        that one goes."""
        if self._appliance_id is None:
            return
        name = appliance(self.coordinator.data, self._appliance_id).get("name")
        if name and self._attr_translation_placeholders != {"appliance": name}:
            self._attr_translation_placeholders = {"appliance": name}
            self.__dict__.pop("name", None)

    @property
    def room(self) -> dict:
        return self.coordinator.data["rooms_by_id"].get(self._room_id, {})
