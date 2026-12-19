"""Room and boiler sensors, learned model parameters, daily accounting, the oil tank, what
the oil costs and alerts."""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date, datetime
from functools import partial
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfEnergy,
    UnitOfTemperature,
    UnitOfTime,
    UnitOfVolume,
    UnitOfVolumeFlowRate,
)
from homeassistant.core import HomeAssistant, State, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from . import RadiateConfigEntry
from .entity import RadiateEntity, add_as_reported, appliance, appliances
from .oil_tank import has_oil_tank

LITRES_PER_DAY = "L/day"
# The states read at most to find the last figure Home Assistant recorded, as an outage can
# end in many `unavailable` ones. They can be of any age: the recorder deletes old ones at
# night, so after a long time off they are still there.
RECORDED_STATES = 100
# How far the server's day can be ahead of Home Assistant's: the two clocks differ a little.
DAYS_AHEAD = 1
BURN_RATE_STATUS = ["waiting", "learning", "learned", "mismatch"]


@dataclass(frozen=True, kw_only=True)
class RadiateSensorDescription(SensorEntityDescription):
    value: Callable[[dict], Any]
    # Whether the server reports this value: litres and kWh need a nozzle rating. The entity
    # is created once it does, and is unavailable whenever it doesn't.
    exists: Callable[[dict], bool] = lambda _: True
    attrs: Callable[[dict], dict[str, Any]] | None = None
    # A total that starts again at midnight: see RadiateDailySensor.
    daily: bool = False
    # A total that starts again each month: see RadiateMonthSensor.
    monthly: bool = False
    # An amount of money, in the currency of the server's oil price.
    money: bool = False


def accounting(state: dict, day: str) -> dict:
    return (state.get("accounting") or {}).get(day) or {}


def counted_day(figures: dict) -> int | None:
    """The day these figures are for (`date.toordinal`). None for no day: a server with no
    saved state reports day 0 until its first tick."""
    day = figures.get("day")
    return day if isinstance(day, int) and day >= 1 else None


def _has_today_value(key: str) -> Callable[[dict], bool]:
    """Litres and kWh are null until a nozzle rating is configured."""
    return lambda s: accounting(s, "today").get(key) is not None


def metered(state: dict) -> bool:
    """The server meters the burner, so it can count the hot-water store. Yesterday too:
    today's figure is empty for the first moments after midnight."""
    return any(
        (accounting(state, day).get("burner") or {}).get("metered")
        for day in ("today", "yesterday")
    )


def _burner_today(state: dict, key: str) -> Any:
    return (accounting(state, "today").get("burner") or {}).get(key)


def _burner_starts_attrs(state: dict) -> dict[str, Any]:
    return {
        "heating": _burner_today(state, "heating_starts"),
        "hot_water": _burner_today(state, "store_starts"),
        "last_hour": state["boiler"].get("burner_starts_last_hour"),
        "max_in_hour": _burner_today(state, "max_starts_in_hour"),
        "relights": _burner_today(state, "relights"),
        "relights_per_relay_hour": _burner_today(state, "relights_per_relay_hour"),
    }


def _minutes(seconds: float | None) -> float | None:
    return None if seconds is None else round(seconds / 60, 2)


def _alerts(state: dict) -> list[dict[str, Any]]:
    return [
        {"code": a.get("code"), "message": a.get("message"), "room_id": a.get("room_id")}
        for a in state.get("alert_details") or []
    ]


def _short_cycle_attrs(state: dict) -> dict[str, Any]:
    boiler = state["boiler"]
    sc = boiler.get("short_cycle") or {}
    min_off_s = boiler.get("min_off_s")
    return {
        "ends_in_h": sc.get("ends_in_h"),
        "min_off_min": round(min_off_s / 60) if min_off_s is not None else None,
    }


def _tank(state: dict) -> dict:
    return state.get("oil_tank") or {}


def _has_tank(state: dict) -> bool:
    """The server reports the oil tank (Radiate 1.1 and later)."""
    return state.get("oil_tank") is not None


def _reports(key: str) -> Callable[[dict], bool]:
    """The server reports this part of the oil tank (Radiate 1.3 and later)."""
    return lambda s: key in _tank(s)


def _part(state: dict, part: str, key: str) -> Any:
    return (_tank(state).get(part) or {}).get(key)


def _refill_time(state: dict) -> Any:
    at = (_tank(state).get("last_refill") or {}).get("at")
    return dt_util.parse_datetime(at) if at else None


def _refill_attrs(state: dict) -> dict[str, Any]:
    last = _tank(state).get("last_refill") or {}
    return {k: last.get(k) for k in ("added_litres", "before_litres", "after_litres")}


def _burn_rate_status(state: dict) -> str | None:
    status = _part(state, "burn_rate", "status")
    if status == "implausible":  # what Radiate 1.1 and 1.2 called a mismatch
        return "mismatch"
    return status if status in BURN_RATE_STATUS else None


def _burn_rate_attrs(state: dict) -> dict[str, Any]:
    rate = _tank(state).get("burn_rate") or {}
    return {
        k: rate.get(k)
        for k in (
            "status",
            "nozzle_lph",
            "ratio",
            "margin_lph",
            "standing_litres_per_day",
            "days",
            "days_needed",
            "drop_litres",
            "drop_needed_litres",
        )
    }


def _dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _oil(state: dict, period: str) -> dict:
    """What burned oil and what it cost in a period, such as `today` or this `month`
    (Radiate 1.3 and later)."""
    return _dict(_dict(state.get("oil")).get(period))


def _price(state: dict) -> dict:
    return (state.get("oil") or {}).get("price") or {}


def _priced(state: dict) -> bool:
    return bool(_price(state))


def _cooker(state: dict, period: str, appliance_id: str, key: str) -> Any:
    return _dict(_dict(_oil(state, period).get("appliances")).get(appliance_id)).get(key)


def _boiler_cost_attrs(period: str) -> Callable[[dict], dict[str, Any]]:
    def attrs(state: dict) -> dict[str, Any]:
        boiler = _dict(_oil(state, period).get("boiler"))
        return {
            "litres": boiler.get("litres"),
            "heating": _dict(boiler.get("heating")).get("cost"),
            "hot_water": _dict(boiler.get("hot_water")).get("cost"),
        }

    return attrs


def _oil_cost_attrs(period: str) -> Callable[[dict], dict[str, Any]]:
    def attrs(state: dict) -> dict[str, Any]:
        oil = _oil(state, period)
        found = {
            "litres": _dict(oil.get("tank")).get("litres"),
            # The part that nothing explains, only while there is some.
            "unexplained": _dict(oil.get("unexplained")).get("cost"),
        }
        return found | ({"days_missing": oil.get("days_missing")} if period == "month" else {})

    return attrs


ROOM_SENSORS = (
    RadiateSensorDescription(
        key="temperature",
        translation_key="temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        value=lambda r: r.get("temperature"),
    ),
    RadiateSensorDescription(
        key="opening_limit",
        translation_key="opening_limit",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        value=lambda r: r.get("opening"),
    ),
    RadiateSensorDescription(
        key="heating_gain",
        translation_key="heating_gain",
        native_unit_of_measurement="K/h",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        suggested_display_precision=2,
        value=lambda r: (r.get("model") or {}).get("a"),
    ),
    RadiateSensorDescription(
        key="loss_rate",
        translation_key="loss_rate",
        native_unit_of_measurement="1/h",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        suggested_display_precision=3,
        value=lambda r: (r.get("model") or {}).get("b"),
    ),
    RadiateSensorDescription(
        key="arrival_lag",
        translation_key="arrival_lag",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value=lambda r: (r.get("model") or {}).get("arrival_lag_min"),
    ),
    RadiateSensorDescription(
        key="learning",
        translation_key="learning",
        entity_category=EntityCategory.DIAGNOSTIC,
        value=lambda r: r.get("learning") or "active",
    ),
    RadiateSensorDescription(
        key="confidence",
        translation_key="confidence",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value=lambda r: round(r["model"]["confidence"] * 100) if r.get("model") else None,
    ),
)

HOUSE_SENSORS = (
    RadiateSensorDescription(
        key="boiler_state",
        translation_key="boiler_state",
        device_class=SensorDeviceClass.ENUM,
        options=["idle", "lead", "firing", "rest"],
        value=lambda s: s["boiler"]["state"],
    ),
    RadiateSensorDescription(
        key="starts_last_hour",
        translation_key="starts_last_hour",
        state_class=SensorStateClass.MEASUREMENT,
        value=lambda s: s["boiler"]["starts_last_hour"],
    ),
    RadiateSensorDescription(
        key="predicted_burn",
        translation_key="predicted_burn",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        value=lambda s: s["boiler"]["predicted_burn_min"],
    ),
    # Minutes of full radiator output the calling rooms need between them (spec 5.3).
    # In eco a room on its own waits until this is worth a burn.
    RadiateSensorDescription(
        key="pooled_demand",
        translation_key="pooled_demand",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        suggested_display_precision=0,
        value=lambda s: s["boiler"]["pooled_demand_min"],
    ),
    RadiateSensorDescription(
        key="outdoor_temperature",
        translation_key="outdoor_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        value=lambda s: s.get("outdoor"),
    ),
    RadiateSensorDescription(
        key="short_cycle_extra_off",
        translation_key="short_cycle_extra_off",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        state_class=SensorStateClass.MEASUREMENT,
        value=lambda s: (s["boiler"]["short_cycle"] or {}).get("extra_off_min", 0),
        attrs=_short_cycle_attrs,
    ),
    # Daily totals restart from zero at local midnight. They are `total` with a `last_reset`,
    # not `total_increasing`: a server restored from a save a few minutes old reports a little
    # less, which statistics would count as a reset and add again.
    RadiateSensorDescription(
        key="burner_hours_today",
        translation_key="burner_hours_today",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.HOURS,
        state_class=SensorStateClass.TOTAL,
        daily=True,
        suggested_display_precision=2,
        value=lambda s: accounting(s, "today").get("burner_hours"),
        attrs=lambda s: {"basis": accounting(s, "today").get("basis")},
    ),
    RadiateSensorDescription(
        key="relay_starts_today",
        translation_key="relay_starts_today",
        state_class=SensorStateClass.TOTAL,
        daily=True,
        value=lambda s: accounting(s, "today").get("starts"),
        attrs=lambda s: {
            "max_starts_in_hour": accounting(s, "today").get("max_starts_in_hour"),
        },
    ),
    RadiateSensorDescription(
        key="oil_today",
        translation_key="oil_today",
        device_class=SensorDeviceClass.VOLUME,
        native_unit_of_measurement=UnitOfVolume.LITERS,
        state_class=SensorStateClass.TOTAL,
        daily=True,
        suggested_display_precision=2,
        exists=_has_today_value("litres"),
        value=lambda s: accounting(s, "today").get("litres"),
        attrs=lambda s: {"basis": accounting(s, "today").get("basis")},
    ),
    # `oil_today` is heating only. These add the hot-water store.
    RadiateSensorDescription(
        key="store_burner_hours_today",
        translation_key="store_burner_hours_today",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.HOURS,
        state_class=SensorStateClass.TOTAL,
        daily=True,
        suggested_display_precision=2,
        exists=metered,
        value=lambda s: _burner_today(s, "store_hours"),
    ),
    RadiateSensorDescription(
        key="store_oil_today",
        translation_key="store_oil_today",
        device_class=SensorDeviceClass.VOLUME,
        native_unit_of_measurement=UnitOfVolume.LITERS,
        state_class=SensorStateClass.TOTAL,
        daily=True,
        suggested_display_precision=2,
        exists=lambda s: metered(s) and _has_today_value("litres")(s),
        value=lambda s: _burner_today(s, "store_litres"),
    ),
    RadiateSensorDescription(
        key="total_oil_today",
        translation_key="total_oil_today",
        device_class=SensorDeviceClass.VOLUME,
        native_unit_of_measurement=UnitOfVolume.LITERS,
        state_class=SensorStateClass.TOTAL,
        daily=True,
        suggested_display_precision=2,
        exists=_has_today_value("litres_total"),
        value=lambda s: accounting(s, "today").get("litres_total"),
        attrs=lambda s: {"basis": accounting(s, "today").get("basis")},
    ),
    RadiateSensorDescription(
        key="heat_today",
        translation_key="heat_today",
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        state_class=SensorStateClass.TOTAL,
        daily=True,
        suggested_display_precision=1,
        exists=_has_today_value("kwh"),
        value=lambda s: accounting(s, "today").get("kwh"),
        attrs=lambda s: {"basis": accounting(s, "today").get("basis")},
    ),
    # The burner lighting, for heating or hot water. `relay_starts_today` is Radiate's calls.
    RadiateSensorDescription(
        key="burner_starts_today",
        translation_key="burner_starts_today",
        state_class=SensorStateClass.TOTAL,
        daily=True,
        exists=lambda s: metered(s) and "starts" in (accounting(s, "today").get("burner") or {}),
        value=lambda s: _burner_today(s, "starts"),
        attrs=_burner_starts_attrs,
    ),
    # Time the server ran but couldn't read the relay or its power, so counted no burner.
    RadiateSensorDescription(
        key="relay_unread_today",
        translation_key="relay_unread_today",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        state_class=SensorStateClass.TOTAL,
        daily=True,
        entity_category=EntityCategory.DIAGNOSTIC,
        suggested_display_precision=0,
        exists=lambda s: "relay_unread_s" in accounting(s, "today"),
        value=lambda s: _minutes(accounting(s, "today").get("relay_unread_s")),
        attrs=lambda s: {
            "unseen_min": _minutes(accounting(s, "today").get("unseen_s")),
            "no_heat_min": _minutes(accounting(s, "today").get("no_heat_s")),
            "partial": accounting(s, "today").get("partial"),
        },
    ),
    RadiateSensorDescription(
        key="balance_score_yesterday",
        translation_key="balance_score_yesterday",
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value=lambda s: (accounting(s, "yesterday").get("balance") or {}).get("score"),
        attrs=lambda s: {
            k: (accounting(s, "yesterday").get("balance") or {}).get(k)
            for k in ("arrival_spread_min", "starts_measured")
        },
    ),
    RadiateSensorDescription(
        key="alerts",
        translation_key="alerts",
        state_class=SensorStateClass.MEASUREMENT,
        value=lambda s: len(_alerts(s)),
        attrs=lambda s: {"alerts": _alerts(s)},
    ),
)

# The oil tank, from the level Home Assistant reports (oil_tank.py). The level is worked
# out from the last day's readings, not the latest one, which is an attribute.
# Created when a tank entity is picked or the server already has tank readings.
TANK_SENSORS = (
    RadiateSensorDescription(
        key="oil_left",
        translation_key="oil_left",
        device_class=SensorDeviceClass.VOLUME_STORAGE,
        native_unit_of_measurement=UnitOfVolume.LITERS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        exists=_has_tank,
        value=lambda s: _tank(s).get("level_litres"),
        attrs=lambda s: {
            k: _tank(s).get(k)
            for k in (
                "reading_litres",
                "measured_at",
                "stale",
                "readings",
                "noisy_readings",
                "measured_since",
                "source",
            )
        },
    ),
    RadiateSensorDescription(
        key="oil_days_left",
        translation_key="oil_days_left",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.DAYS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        exists=_has_tank,
        value=lambda s: _tank(s).get("days_left"),
        attrs=lambda s: {
            k: _tank(s).get(k) for k in ("use_litres_per_day", "use_days", "use_rate")
        },
    ),
    RadiateSensorDescription(
        key="oil_days_left_low",
        translation_key="oil_days_left_low",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.DAYS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        exists=_reports("days_left_low"),
        value=lambda s: _tank(s).get("days_left_low"),
    ),
    RadiateSensorDescription(
        key="oil_days_left_high",
        translation_key="oil_days_left_high",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.DAYS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        exists=_reports("days_left_high"),
        value=lambda s: _tank(s).get("days_left_high"),
    ),
    # How fast the tank falls, whatever uses the oil, then how that splits.
    RadiateSensorDescription(
        key="oil_per_day",
        translation_key="oil_per_day",
        native_unit_of_measurement=LITRES_PER_DAY,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        exists=_reports("measured_use"),
        value=lambda s: _part(s, "measured_use", "litres_per_day"),
        attrs=lambda s: {
            k: _part(s, "measured_use", k)
            for k in (
                "low",
                "high",
                "status",
                "trend",
                "usual_litres_per_day",
                "carried",
                "days",
                "drop_litres",
                "resolution_litres",
            )
        },
    ),
    RadiateSensorDescription(
        key="boiler_oil_per_day",
        translation_key="boiler_oil_per_day",
        native_unit_of_measurement=LITRES_PER_DAY,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        exists=_reports("shares"),
        value=lambda s: _part(s, "shares", "boiler_litres_per_day"),
        attrs=lambda s: {
            "ratio": _part(s, "shares", "boiler_ratio"),
            "days": _part(s, "shares", "boiler_days"),
        },
    ),
    RadiateSensorDescription(
        key="other_oil_per_day",
        translation_key="other_oil_per_day",
        native_unit_of_measurement=LITRES_PER_DAY,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        # A named appliance has its own sensor, and a leak its own alert.
        exists=lambda s: _reports("shares")(s) and not appliances(s),
        value=lambda s: _part(s, "shares", "other_litres_per_day"),
        attrs=lambda s: {
            "low": _part(s, "shares", "other_low"),
            "high": _part(s, "shares", "other_high"),
            "appliance": _part(s, "shares", "other_name"),
            "recent": _part(s, "shares", "other_recent_litres_per_day"),
            "usual": _part(s, "shares", "other_usual_litres_per_day"),
            "mismatch": _tank(s).get("mismatch"),
        },
    ),
    RadiateSensorDescription(
        key="oil_burn_rate_status",
        translation_key="oil_burn_rate_status",
        device_class=SensorDeviceClass.ENUM,
        options=BURN_RATE_STATUS,
        entity_category=EntityCategory.DIAGNOSTIC,
        exists=_has_tank,
        value=_burn_rate_status,
    ),
    RadiateSensorDescription(
        key="oil_burn_rate",
        translation_key="oil_burn_rate",
        device_class=SensorDeviceClass.VOLUME_FLOW_RATE,
        native_unit_of_measurement=UnitOfVolumeFlowRate.LITERS_PER_HOUR,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        suggested_display_precision=2,
        exists=_has_tank,
        value=lambda s: (_tank(s).get("burn_rate") or {}).get("litres_per_hour"),
        attrs=_burn_rate_attrs,
    ),
    RadiateSensorDescription(
        key="oil_last_refill",
        translation_key="oil_last_refill",
        device_class=SensorDeviceClass.TIMESTAMP,
        exists=_has_tank,
        value=_refill_time,
        attrs=_refill_attrs,
    ),
)


def _cost(key: str, period: str, part: str, attrs) -> RadiateSensorDescription:
    return RadiateSensorDescription(
        key=key,
        translation_key=key,
        device_class=SensorDeviceClass.MONETARY,
        state_class=SensorStateClass.TOTAL,
        daily=period == "today",
        monthly=period == "month",
        money=True,
        suggested_display_precision=2,
        exists=_priced,
        value=lambda s: _dict(_oil(s, period).get(part)).get("cost"),
        attrs=attrs(period),
    )


# What the oil costs, at the server's oil price.
COST_SENSORS = (
    _cost("boiler_cost_today", "today", "boiler", _boiler_cost_attrs),
    _cost("boiler_cost_month", "month", "boiler", _boiler_cost_attrs),
    _cost("oil_cost_today", "today", "tank", _oil_cost_attrs),
    _cost("oil_cost_month", "month", "tank", _oil_cost_attrs),
    RadiateSensorDescription(
        key="oil_days_left_boiler_only",
        translation_key="oil_days_left_boiler_only",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.DAYS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=0,
        exists=lambda s: _reports("days_left_boiler_only")(s) and bool(appliances(s)),
        value=lambda s: _tank(s).get("days_left_boiler_only"),
    ),
)


def appliance_sensors(aid: str) -> tuple[RadiateSensorDescription, ...]:
    """One oil appliance's sensors. Their names take the appliance's."""

    def on_tank(state: dict) -> bool:
        return bool(appliance(state, aid))

    def cost(period: str) -> RadiateSensorDescription:
        found = _cost(f"appliance_cost_{period}", period, "", _oil_cost_attrs)
        return replace(
            found,
            exists=lambda s: on_tank(s) and _priced(s),
            value=lambda s: _cooker(s, period, aid, "cost"),
            attrs=lambda s: {"litres": _cooker(s, period, aid, "litres")},
        )

    return (
        RadiateSensorDescription(
            key="appliance_oil_per_day",
            translation_key="appliance_oil_per_day",
            native_unit_of_measurement=LITRES_PER_DAY,
            state_class=SensorStateClass.MEASUREMENT,
            suggested_display_precision=1,
            exists=on_tank,
            value=lambda s: appliance(s, aid).get("litres_per_day"),
            attrs=lambda s: {
                "low": appliance(s, aid).get("low"),
                "high": appliance(s, aid).get("high"),
                "basis": appliance(s, aid).get("basis"),
                "usual": appliance(s, aid).get("usual_litres_per_day"),
                "rated": appliance(s, aid).get("rated_litres_per_day"),
            },
        ),
        RadiateSensorDescription(
            key="appliance_heat_today",
            translation_key="appliance_heat_today",
            device_class=SensorDeviceClass.ENERGY,
            native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
            state_class=SensorStateClass.TOTAL,
            daily=True,
            suggested_display_precision=1,
            exists=on_tank,
            value=lambda s: _cooker(s, "today", aid, "kwh"),
            attrs=lambda s: {"efficiency": appliance(s, aid).get("efficiency")},
        ),
        cost("today"),
        cost("month"),
    )


async def async_setup_entry(
    hass: HomeAssistant,
    entry: RadiateConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data.coordinator
    add_as_reported(
        entry,
        async_add_entities,
        lambda state: {
            d.key: partial(RadiateDailySensor if d.daily else RadiateHouseSensor, coordinator, d)
            for d in HOUSE_SENSORS
            if d.exists(state)
        },
    )
    entities: list[SensorEntity] = []
    if has_oil_tank(entry, coordinator.data):
        entities.extend(
            RadiateHouseSensor(coordinator, d) for d in TANK_SENSORS if d.exists(coordinator.data)
        )
    for room in coordinator.house["rooms"]:
        for d in ROOM_SENSORS:
            if d.key != "temperature" and not room["controllable"]:
                continue
            entities.append(RadiateRoomSensor(coordinator, d, room))
    async_add_entities(entities)
    add_as_reported(entry, async_add_entities, partial(_oil_sensors, coordinator))


def _oil_sensors(coordinator, state: dict) -> dict[str, Callable[[], SensorEntity]]:
    """The cost and appliance sensors the server has figures for."""

    def kind(d: RadiateSensorDescription) -> type[RadiateHouseSensor]:
        if d.monthly:
            return RadiateMonthSensor
        return RadiateDailySensor if d.daily else RadiateHouseSensor

    found = {d.key: partial(kind(d), coordinator, d) for d in COST_SENSORS if d.exists(state)}
    for a in appliances(state):
        for d in appliance_sensors(a["id"]):
            if d.exists(state):
                key = f"{d.key}_{a['id']}"
                found[key] = partial(kind(d), coordinator, d, key, a)
    return found


class RadiateRoomSensor(RadiateEntity, SensorEntity):
    entity_description: RadiateSensorDescription

    def __init__(self, coordinator, description: RadiateSensorDescription, room: dict) -> None:
        super().__init__(coordinator, description.key, room)
        self.entity_description = description

    @property
    def native_value(self) -> Any:
        return self.entity_description.value(self.room)


class RadiateHouseSensor(RadiateEntity, SensorEntity):
    entity_description: RadiateSensorDescription

    def __init__(
        self,
        coordinator,
        description: RadiateSensorDescription,
        key: str | None = None,
        of: dict | None = None,
    ) -> None:
        super().__init__(coordinator, key or description.key)
        self.entity_description = description
        if of is not None:  # an appliance
            self._appliance_id = of["id"]
            self._attr_translation_placeholders = {"appliance": of["name"]}

    @property
    def native_unit_of_measurement(self) -> str | None:
        if self.entity_description.money:
            return _price(self.coordinator.data).get("currency")
        return super().native_unit_of_measurement

    @property
    def figures(self) -> dict:
        """The server's state this sensor reads."""
        return self.coordinator.data

    @property
    def available(self) -> bool:
        return super().available and self.entity_description.exists(self.figures)

    @property
    def native_value(self) -> Any:
        return self.entity_description.value(self.figures)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        attrs = self.entity_description.attrs
        return attrs(self.figures) if attrs else None


class RadiatePeriodSensor(RadiateHouseSensor):
    """A total the server starts again each day or month, written so that the sum Home
    Assistant keeps of it equals what the server counted.

    Home Assistant adds up the changes between the states it has and starts again at a new
    `last_reset`. So on the first reading of a new period it is first given the last one's
    closing total, which holds what was counted after its last reading: 30 seconds of it on
    a normal night, hours after an outage. The recorder says which period that reading was
    from, as Home Assistant may have been restarted since.

    A server whose clock is wrong can go back to an earlier period, or far ahead. Home
    Assistant would add a period it goes back to again, so the sensor is unknown until the
    server has caught up.

    A period goes by its first day (`date.toordinal`).
    """

    # A recorded period this many days ahead of Home Assistant's clock came from a clock that
    # was wrong, and holds nothing back.
    _days_held: int

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self._period: int | None = None  # the period of the last figure Home Assistant has
        self._unmarked: int | None = None  # the period to finish without a `last_reset`
        self._closing: dict | None = None  # the closed period's figures, while writing them
        self._held = False  # the server is in another period than it should be

    def _counted(self, state: dict) -> int | None:
        """The period the figures in `state` are for, or None for none."""
        raise NotImplementedError

    def _closed(self, state: dict) -> dict | None:
        """`state` with the last closed period's figures in place of the open one's."""
        raise NotImplementedError

    def _whole(self, period: int) -> int:
        """The first day of the whole day or month that `period` is in."""
        return period

    async def async_added_to_hass(self) -> None:
        # Before `super()` subscribes to updates, so none is handled with the period unknown.
        if (last := await self._last_recorded()) is not None:
            reset = dt_util.parse_datetime(last.attributes.get("last_reset") or "")
            self._period = dt_util.as_local(reset or last.last_updated).toordinal()
            if reset is None:
                self._unmarked = self._period
        await super().async_added_to_hass()

    async def _last_recorded(self) -> State | None:
        """The last figure Home Assistant recorded, or None without one (or a recorder)."""
        if "recorder" not in self.hass.config.components:
            return None
        from homeassistant.components.recorder import get_instance
        from homeassistant.components.recorder.history import state_changes_during_period

        states = await get_instance(self.hass).async_add_executor_job(
            lambda: state_changes_during_period(
                self.hass,
                dt_util.utc_from_timestamp(0),
                entity_id=self.entity_id,
                descending=True,
                limit=RECORDED_STATES,
                include_start_time_state=False,
            )
        )
        numbers = (s for s in states.get(self.entity_id, []) if _is_number(s.state))
        return max(numbers, key=lambda s: s.last_updated, default=None)

    @callback
    def _async_write_ha_state(self) -> None:
        """In a new period, write the last closed one's total before the first figure. Every
        write comes through here, including the first after a restart."""
        if self.coordinator.last_update_success:
            data = self.coordinator.data
            now, closed = self._counted(data), self._closed(data)
            ended = self._counted(closed) if closed is not None else None
            today = dt_util.now().toordinal()
            if self._period is not None and self._period > today + self._days_held:
                self._period = None
            self._held = now is not None and (
                now > today + DAYS_AHEAD
                or (self._period is not None and self._whole(now) < self._whole(self._period))
            )
            if not self._held:
                if None not in (self._period, now, ended) and self._period <= ended < now:
                    self._closing = closed
                    if isinstance(self.native_value, int | float):
                        super()._async_write_ha_state()
                    self._closing = None
                self._period = now or self._period
        super()._async_write_ha_state()

    @property
    def figures(self) -> dict:
        return self._closing or self.coordinator.data

    @property
    def native_value(self) -> Any:
        """Unknown without a period: its zeros would be taken off the sum."""
        if self._held or self._counted(self.figures) is None:
            return None
        return super().native_value

    @property
    def last_reset(self) -> datetime | None:
        """Local midnight at the start of the period the server is counting."""
        period = self._counted(self.figures)
        if self._held or period is None or period == self._unmarked:
            return None
        return dt_util.start_of_local_day(date.fromordinal(period))


class RadiateDailySensor(RadiatePeriodSensor):
    """A total that starts again at midnight.

    An existing sensor that gains a `last_reset` partway through a day would have that day's
    total added again, so a day recorded without one (by 1.2.0 and earlier) is finished
    without one.
    """

    _days_held = 2

    def _counted(self, state: dict) -> int | None:
        return counted_day(accounting(state, "today"))

    def _closed(self, state: dict) -> dict | None:
        day = accounting(state, "yesterday")
        closed = {**state, "accounting": {"today": day}}
        if oil := state.get("oil"):
            last = oil.get("yesterday") or {}
            same = last.get("day") == day.get("day") and _same_money(state, last)
            closed["oil"] = {**oil, "today": last if same else None}
        return closed


class RadiateMonthSensor(RadiatePeriodSensor):
    """A total that starts again on the 1st. It can also go down a little, as the tank shows
    more about the days behind it. A cost starts again on the day the currency changes."""

    _days_held = 31

    def _counted(self, state: dict) -> int | None:
        month = _oil(state, "month")
        first = month.get("cost_from")
        if first is None:
            first = month.get("from")
        day = dt_util.parse_date(first) if isinstance(first, str) else None
        return day.toordinal() if day else None

    def _whole(self, period: int) -> int:
        return date.fromordinal(period).replace(day=1).toordinal()

    def _closed(self, state: dict) -> dict | None:
        last = _oil(state, "last_month")  # from servers that report it
        if not last or not _same_money(state, last):
            return None
        return {**state, "oil": {**state["oil"], "month": last}}


def _same_money(state: dict, closed: dict) -> bool:
    """A closed period's costs are in the currency the sensors are in now."""
    currency = closed.get("currency")
    return currency is None or currency == _price(state).get("currency")


def _is_number(state: str) -> bool:
    try:
        return math.isfinite(float(state))
    except ValueError:
        return False
