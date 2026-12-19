"""Boiler firing, the burner, its metering, the hot-water store, a stale oil tank reading,
detected fire and stuck valves."""

from __future__ import annotations

from functools import partial
from typing import Any

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import RadiateConfigEntry
from .entity import RadiateEntity, add_as_reported
from .oil_tank import has_oil_tank
from .presence import away_entities
from .sensor import accounting, metered


async def async_setup_entry(
    hass: HomeAssistant,
    entry: RadiateConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data.coordinator
    entities: list[BinarySensorEntity] = [BoilerFiring(coordinator)]
    store = coordinator.data.get("store")
    entities += [
        cls(coordinator)
        for cls in (Store, StoreBoost)
        if isinstance(store, dict) and cls.FIELD in store
    ]
    add_as_reported(
        entry,
        async_add_entities,
        lambda state: {
            key: partial(Burner, coordinator, key, part)
            for key, part in (("heating_burner", "boiler"), ("store_burner", "store"))
            if metered(state) and "burner" in (state.get(part) or {})
        },
    )
    if "relay_unread_s" in accounting(coordinator.data, "today"):
        entities.append(MeteringProblem(coordinator))
    if has_oil_tank(entry, coordinator.data):
        entities.append(OilTankStale(coordinator))
    entities += [
        RoomFire(coordinator, room)
        for room in coordinator.house["rooms"]
        if room.get("heat_source") == "episodic"
    ]
    entities += [
        RoomValveUntrusted(coordinator, room)
        for room in coordinator.house["rooms"]
        if room["controllable"]
    ]
    async_add_entities(entities)
    async_add_entities(away_entities(coordinator))


class BoilerFiring(RadiateEntity, BinarySensorEntity):
    _attr_translation_key = "boiler_firing"
    _attr_device_class = BinarySensorDeviceClass.HEAT

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator, "boiler_firing")

    @property
    def is_on(self) -> bool:
        return self.coordinator.data["boiler"]["state"] == "firing"


class Burner(RadiateEntity, BinarySensorEntity):
    """The burner firing for one circuit, from the relay's power metering. "Boiler firing" is
    Radiate's call for heat, inside which the boiler's own thermostat cycles the burner."""

    _attr_device_class = BinarySensorDeviceClass.RUNNING

    def __init__(self, coordinator, key: str, part: str) -> None:
        super().__init__(coordinator, key)
        self._attr_translation_key = key
        self._part = part

    @property
    def is_on(self) -> bool | None:
        """None when this reading had no power value."""
        return (self.coordinator.data.get(self._part) or {}).get("burner")


class MeteringProblem(RadiateEntity, BinarySensorEntity):
    """On while the server has an alert about metering the burner: the relay couldn't be
    read today, or its power doesn't show the burner clearly."""

    _attr_translation_key = "metering_problem"
    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator, "metering_problem")

    @property
    def _messages(self) -> list[str]:
        alerts = self.coordinator.data.get("alert_details") or []
        return [a["message"] for a in alerts if (a.get("code") or "").startswith("metering.")]

    @property
    def is_on(self) -> bool:
        return bool(self._messages)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"messages": self._messages}


class _StoreField(RadiateEntity, BinarySensorEntity):
    """One flag from the server's `store` object, with no device class.

    `heat` would label the states Hot and Normal, and `running` would say the store is
    heating. The relay only enables the store; the boiler's own thermostat decides when it
    heats.
    """

    FIELD: str

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator, self._attr_translation_key)

    @property
    def available(self) -> bool:
        store = self.coordinator.data.get("store")
        return super().available and isinstance(store, dict) and self.FIELD in store

    @property
    def is_on(self) -> bool:
        return bool(self.coordinator.data["store"][self.FIELD])


class Store(_StoreField):
    """On while the store relay is on: in a store window or during a store boost."""

    FIELD = "relay"
    _attr_translation_key = "store"


class StoreBoost(_StoreField):
    """On while a store boost runs."""

    FIELD = "boost"
    _attr_translation_key = "store_boost"


class OilTankStale(RadiateEntity, BinarySensorEntity):
    """On when no fresh tank reading has reached Radiate for 6 hours. Radiate keeps the
    last level meanwhile."""

    _attr_translation_key = "oil_tank_stale"
    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator, "oil_tank_stale")

    @property
    def available(self) -> bool:
        return super().available and self.coordinator.data.get("oil_tank") is not None

    @property
    def is_on(self) -> bool | None:
        tank = self.coordinator.data["oil_tank"]
        if tank.get("level_litres") is None:
            return None  # no level yet: it takes three readings
        return bool(tank.get("stale"))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"measured_at": self.coordinator.data["oil_tank"].get("measured_at")}


class RoomFire(RadiateEntity, BinarySensorEntity):
    """Fire as Radiate sees it: detected from the room warming, or set by the switch."""

    _attr_translation_key = "fire"
    _attr_device_class = BinarySensorDeviceClass.HEAT

    def __init__(self, coordinator, room: dict) -> None:
        super().__init__(coordinator, "fire", room)

    @property
    def is_on(self) -> bool:
        return bool(self.room.get("fire"))


class RoomValveUntrusted(RadiateEntity, BinarySensorEntity):
    """On when the room stayed cold through burns that warmed other rooms."""

    _attr_translation_key = "valve_untrusted"
    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, room: dict) -> None:
        super().__init__(coordinator, "valve_untrusted", room)

    @property
    def available(self) -> bool:
        return super().available and isinstance(self.room.get("valve"), dict)

    @property
    def is_on(self) -> bool:
        return bool(self.room["valve"].get("untrusted"))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"misses": self.room["valve"].get("misses")}
