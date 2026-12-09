"""Oil tank: the options flow, reading the entity, reporting it and the tank sensors."""

import copy
from datetime import timedelta

import pytest
from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.const import UnitOfVolume
from homeassistant.core import HomeAssistant, State
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import async_fire_time_changed

from custom_components.radiate.const import CONF_OIL_TANK, CONF_PEOPLE
from custom_components.radiate.oil_tank import tank_litres

from .conftest import mock_server, posts, setup_integration
from .test_away import setup_with

TANK = "sensor.oil_tank_litres"
SENSORS = (
    "sensor.radiate_oil_left",
    "sensor.radiate_days_of_oil_left",
    "sensor.radiate_burn_rate",
    "sensor.radiate_last_oil_refill",
)


def tank_posts(aioclient_mock) -> list[dict]:
    return [body for path, body in posts(aioclient_mock) if path == "oil-tank"]


def tank(hass: HomeAssistant, value, unit: str = UnitOfVolume.LITERS):
    attrs = {"device_class": "volume_storage", "unit_of_measurement": unit}
    hass.states.async_set(TANK, value, attrs)


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        (State(TANK, "1034", {"unit_of_measurement": "L"}), 1034.0),
        (State(TANK, "1", {"unit_of_measurement": "m³"}), 1000.0),
        (State(TANK, "100", {"unit_of_measurement": "gal"}), 378.5),
        (State(TANK, "1034"), 1034.0),
        (State(TANK, "-3"), None),
        (State(TANK, "unknown"), None),
        (State(TANK, "unavailable"), None),
        (State(TANK, "full"), None),
        (State(TANK, "nan"), None),
        (None, None),
    ],
)
def test_tank_litres(state, expected):
    assert tank_litres(state) == expected


async def test_no_entity_posts_nothing(hass: HomeAssistant, radiate_api, house):
    await setup_integration(hass, house)
    assert tank_posts(radiate_api) == []


async def test_reported_at_setup_on_change_and_on_the_heartbeat(
    hass: HomeAssistant, radiate_api, house
):
    tank(hass, "1034")
    await setup_with(hass, house, {CONF_OIL_TANK: TANK})
    assert tank_posts(radiate_api) == [
        {
            "litres": 1034.0,
            "measured_at": hass.states.get(TANK).last_reported.isoformat(),
            "source": TANK,
        }
    ]
    tank(hass, "1056")
    await hass.async_block_till_done()
    tank(hass, "unavailable")
    await hass.async_block_till_done()
    assert [b["litres"] for b in tank_posts(radiate_api)] == [1034.0, 1056.0]
    tank(hass, "1056")
    await hass.async_block_till_done()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=15, seconds=1))
    await hass.async_block_till_done()
    sent = tank_posts(radiate_api)
    assert len(sent) == 4  # the change back from unavailable, then the heartbeat
    assert sent[-1]["measured_at"] == hass.states.get(TANK).last_reported.isoformat()


async def test_options_flow_sets_and_clears_the_tank_entity(
    hass: HomeAssistant, radiate_api, house
):
    tank(hass, "1034")
    entry = await setup_integration(hass, house)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_OIL_TANK: TANK}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options == {CONF_PEOPLE: {}, CONF_OIL_TANK: TANK}
    assert [b["source"] for b in tank_posts(radiate_api)] == [TANK]

    result = await hass.config_entries.options.async_init(entry.entry_id)
    await hass.config_entries.options.async_configure(result["flow_id"], {})
    await hass.async_block_till_done()
    assert entry.options == {CONF_PEOPLE: {}}
    assert tank_posts(radiate_api)[-1] == {"litres": None}  # the server drops its readings


async def test_tank_sensors(hass: HomeAssistant, radiate_api, house, state):
    await setup_integration(hass, house)
    t = state["oil_tank"]

    left = hass.states.get("sensor.radiate_oil_left")
    assert float(left.state) == t["level_litres"]
    assert left.attributes["unit_of_measurement"] == "L"
    assert left.attributes["device_class"] == SensorDeviceClass.VOLUME_STORAGE
    assert left.attributes["reading_litres"] == t["reading_litres"]
    assert left.attributes["measured_since"] == t["measured_since"]
    assert left.attributes["noisy_readings"] == t["noisy_readings"]

    days = hass.states.get("sensor.radiate_days_of_oil_left")
    assert float(days.state) == t["days_left"]
    assert days.attributes["unit_of_measurement"] == "d"
    assert days.attributes["use_rate"] == "nozzle"

    rate = hass.states.get("sensor.radiate_burn_rate")
    assert rate.state == "unknown"  # still learning
    assert rate.attributes["status"] == "learning"
    assert rate.attributes["days_needed"] == 21

    refill = hass.states.get("sensor.radiate_last_oil_refill")
    assert refill.state == "unknown"


async def test_a_learned_rate_and_a_refill(hass: HomeAssistant, aioclient_mock, house, state):
    state = copy.deepcopy(state)
    state["oil_tank"]["burn_rate"].update(status="learned", litres_per_hour=0.72, ratio=1.2)
    state["oil_tank"]["last_refill"] = {
        "at": "2026-12-20T10:15+00:00",
        "before_litres": 300,
        "after_litres": 2200,
        "added_litres": 1900,
    }
    mock_server(aioclient_mock, house, state)
    await setup_integration(hass, house)
    rate = hass.states.get("sensor.radiate_burn_rate")
    assert float(rate.state) == 0.72 and rate.attributes["ratio"] == 1.2
    refill = hass.states.get("sensor.radiate_last_oil_refill")
    assert refill.state == "2026-12-20T10:15:00+00:00"
    assert refill.attributes["added_litres"] == 1900


async def test_no_tank_sensors_without_an_entity_or_readings(
    hass: HomeAssistant, aioclient_mock, house, state
):
    state = copy.deepcopy(state)
    state["oil_tank"]["measured_since"] = None
    mock_server(aioclient_mock, house, state)
    await setup_integration(hass, house)
    assert all(hass.states.get(e) is None for e in SENSORS)


async def test_no_tank_sensors_from_an_older_server(
    hass: HomeAssistant, aioclient_mock, house, state
):
    state = copy.deepcopy(state)
    del state["oil_tank"]
    mock_server(aioclient_mock, house, state)
    tank(hass, "1034")
    await setup_with(hass, house, {CONF_OIL_TANK: TANK})
    assert all(hass.states.get(e) is None for e in SENSORS)
