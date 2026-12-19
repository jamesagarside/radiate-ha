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
    "sensor.radiate_days_of_oil_left_low_estimate",
    "sensor.radiate_days_of_oil_left_high_estimate",
    "sensor.radiate_oil_used_per_day_measured",
    "sensor.radiate_boiler_oil_per_day_estimate",
    "sensor.radiate_other_oil_per_day_estimate",
    "sensor.radiate_burn_rate_status",
)
STALE = "binary_sensor.radiate_oil_tank_reading_stale"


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
    reported = hass.states.get(TANK).last_reported
    started = dt_util.utcnow()
    assert started > reported
    beat = started + timedelta(minutes=15, seconds=1)
    async_fire_time_changed(hass, beat)
    await hass.async_block_till_done()
    sent = tank_posts(radiate_api)
    assert len(sent) == 4  # the change back from unavailable, then the heartbeat
    assert sent[-2]["measured_at"] == reported.isoformat()
    # The template sensor never reported again, but the heartbeat is measured now.
    assert hass.states.get(TANK).last_reported == reported
    assert sent[-1]["litres"] == 1056.0
    assert started <= dt_util.parse_datetime(sent[-1]["measured_at"]) <= dt_util.utcnow()
    # A sender that has stopped is unavailable, and the heartbeat says nothing.
    tank(hass, "unavailable")
    async_fire_time_changed(hass, beat + timedelta(minutes=15, seconds=1))
    await hass.async_block_till_done()
    assert len(tank_posts(radiate_api)) == 4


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
    assert days.attributes["use_rate"] == "expected"  # the boiler's and the range cooker's

    rate = hass.states.get("sensor.radiate_burn_rate")
    assert rate.state == "unknown"  # still learning
    assert rate.attributes["status"] == "learning"
    assert rate.attributes["days_needed"] == 21

    refill = hass.states.get("sensor.radiate_last_oil_refill")
    assert refill.state == "unknown"


async def test_measured_use_and_shares(hass: HomeAssistant, aioclient_mock, house, state):
    state = copy.deepcopy(state)
    t = state["oil_tank"]
    t.update(days_left=139, days_left_low=94, days_left_high=262, use_rate="measured")
    t["measured_use"].update(status="provisional", litres_per_day=7.0, low=3.7, high=10.3, days=10)
    t["shares"].update(
        boiler_litres_per_day=2.1,
        other_litres_per_day=4.9,
        other_low=1.6,
        other_high=8.2,
        boiler_ratio=0.3,
        other_name=None,
    )
    t["mismatch"] = "faster"
    state["oil"]["appliances"] = []  # a named one has its own sensor: see test_oil_costs.py
    mock_server(aioclient_mock, house, state)
    await setup_integration(hass, house)
    used = hass.states.get("sensor.radiate_oil_used_per_day_measured")
    assert float(used.state) == 7.0 and used.attributes["unit_of_measurement"] == "L/day"
    assert (used.attributes["low"], used.attributes["high"]) == (3.7, 10.3)
    assert used.attributes["status"] == "provisional"
    boiler = hass.states.get("sensor.radiate_boiler_oil_per_day_estimate")
    assert float(boiler.state) == 2.1 and boiler.attributes["ratio"] == 0.3
    other = hass.states.get("sensor.radiate_other_oil_per_day_estimate")
    assert float(other.state) == 4.9
    assert other.attributes["appliance"] is None
    assert other.attributes["mismatch"] == "faster"
    assert float(hass.states.get("sensor.radiate_days_of_oil_left_low_estimate").state) == 94
    assert float(hass.states.get("sensor.radiate_days_of_oil_left_high_estimate").state) == 262


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ("waiting", "waiting"),
        ("learned", "learned"),
        ("mismatch", "mismatch"),
        ("implausible", "mismatch"),
        ("something new", "unknown"),
    ],
)
async def test_burn_rate_status(
    hass: HomeAssistant, aioclient_mock, house, state, status, expected
):
    state = copy.deepcopy(state)
    state["oil_tank"]["burn_rate"]["status"] = status
    mock_server(aioclient_mock, house, state)
    await setup_integration(hass, house)
    assert hass.states.get("sensor.radiate_burn_rate_status").state == expected


async def test_the_heartbeat_believes_a_steady_level_for_three_weeks(
    hass: HomeAssistant, radiate_api, house, freezer
):
    tank(hass, "1034")
    reported = hass.states.get(TANK).last_reported
    await setup_with(hass, house, {CONF_OIL_TANK: TANK})
    for days, believed in ((11, True), (20, True), (22, False)):
        freezer.move_to(reported + timedelta(days=days))
        async_fire_time_changed(hass, dt_util.utcnow())
        await hass.async_block_till_done()
        measured = dt_util.parse_datetime(tank_posts(radiate_api)[-1]["measured_at"])
        assert measured == (dt_util.utcnow() if believed else reported), days


async def test_no_level_yet_is_not_a_stale_reading(
    hass: HomeAssistant, aioclient_mock, house, state
):
    state = copy.deepcopy(state)
    state["oil_tank"].update(level_litres=None, stale=True)
    mock_server(aioclient_mock, house, state)
    await setup_integration(hass, house)
    assert hass.states.get(STALE).state == "unknown"


@pytest.mark.parametrize("stale", [False, True])
async def test_a_stale_reading_is_a_problem(
    hass: HomeAssistant, aioclient_mock, house, state, stale
):
    state = copy.deepcopy(state)
    state["oil_tank"]["stale"] = stale
    mock_server(aioclient_mock, house, state)
    await setup_integration(hass, house)
    sensor = hass.states.get(STALE)
    assert sensor.state == ("on" if stale else "off")
    assert sensor.attributes["device_class"] == "problem"


async def test_a_server_before_1_3_gets_the_sensors_it_supports(
    hass: HomeAssistant, aioclient_mock, house, state
):
    state = copy.deepcopy(state)
    for key in ("measured_use", "shares", "days_left_low", "days_left_high", "mismatch"):
        del state["oil_tank"][key]
    for day in ("today", "yesterday"):
        for key in ("burner_hours_total", "litres_total", "kwh_total"):
            (state["accounting"][day] or {}).pop(key, None)
    mock_server(aioclient_mock, house, state)
    await setup_integration(hass, house)
    assert hass.states.get("sensor.radiate_days_of_oil_left") is not None
    assert hass.states.get("sensor.radiate_burn_rate_status") is not None
    assert hass.states.get("sensor.radiate_oil_used_per_day_measured") is None
    assert hass.states.get("sensor.radiate_other_oil_per_day_estimate") is None
    assert hass.states.get("sensor.radiate_days_of_oil_left_low_estimate") is None
    assert hass.states.get("sensor.radiate_total_oil_used_today_estimate") is None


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
    assert all(hass.states.get(e) is None for e in (*SENSORS, STALE))


async def test_no_tank_sensors_from_an_older_server(
    hass: HomeAssistant, aioclient_mock, house, state
):
    state = copy.deepcopy(state)
    del state["oil_tank"]
    mock_server(aioclient_mock, house, state)
    tank(hass, "1034")
    await setup_with(hass, house, {CONF_OIL_TANK: TANK})
    assert all(hass.states.get(e) is None for e in (*SENSORS, STALE))
