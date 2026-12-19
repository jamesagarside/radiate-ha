"""The range cooker's switch and sensors, the cost sensors, and reporting the oil price."""

import copy
from datetime import timedelta

import pytest
from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant, State
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import async_fire_time_changed

from custom_components.radiate.const import CONF_OIL_PRICE, CONF_PEOPLE
from custom_components.radiate.oil_price import oil_price

from .conftest import mock_server, posts, setup_integration
from .test_away import setup_with

PRICE = "input_number.oil_price_per_litre"
SWITCH = "switch.radiate_range_cooker"
COOKER = (
    "sensor.radiate_range_cooker_oil_per_day_estimate",
    "sensor.radiate_range_cooker_heat_today_estimate",
)
COSTS = (
    "sensor.radiate_range_cooker_cost_today_estimate",
    "sensor.radiate_range_cooker_cost_this_month_estimate",
    "sensor.radiate_boiler_cost_today_estimate",
    "sensor.radiate_boiler_cost_this_month_estimate",
    "sensor.radiate_oil_cost_today_estimate",
    "sensor.radiate_oil_cost_this_month_estimate",
)
BOILER_ONLY = "sensor.radiate_days_of_oil_left_boiler_only_estimate"


def price_posts(aioclient_mock) -> list[dict]:
    return [body for path, body in posts(aioclient_mock) if path == "oil-price"]


async def update(hass: HomeAssistant, entry, state: dict) -> None:
    state = copy.deepcopy(state)
    state["rooms_by_id"] = {r["id"]: r for r in state["rooms"]}
    entry.runtime_data.coordinator.async_set_updated_data(state)
    await hass.async_block_till_done()


# --- sensors ---------------------------------------------------------------------------


async def test_what_the_range_cooker_uses(hass: HomeAssistant, radiate_api, house, state):
    await setup_integration(hass, house)
    cooker = state["oil"]["appliances"][0]
    used = hass.states.get(COOKER[0])
    assert float(used.state) == cooker["litres_per_day"]
    assert used.attributes["unit_of_measurement"] == "L/day"
    assert (used.attributes["low"], used.attributes["high"]) == (cooker["low"], cooker["high"])
    assert used.attributes["basis"] == "rated"
    assert used.attributes["rated"] == 5.6 and used.attributes["usual"] is None
    heat = hass.states.get(COOKER[1])
    assert float(heat.state) == state["oil"]["today"]["appliances"]["range_cooker"]["kwh"]
    assert heat.attributes["device_class"] == "energy"
    assert heat.attributes["state_class"] == "total"
    assert heat.attributes["efficiency"] == 0.6
    assert float(hass.states.get(BOILER_ONLY).state) == state["oil_tank"]["days_left_boiler_only"]


async def test_costs(hass: HomeAssistant, radiate_api, house, state):
    await setup_integration(hass, house)
    oil = state["oil"]
    expected = {
        COSTS[0]: oil["today"]["appliances"]["range_cooker"],
        COSTS[1]: oil["month"]["appliances"]["range_cooker"],
        COSTS[2]: oil["today"]["boiler"],
        COSTS[3]: oil["month"]["boiler"],
        COSTS[4]: oil["today"]["tank"],
        COSTS[5]: oil["month"]["tank"],
    }
    for entity_id, part in expected.items():
        found = hass.states.get(entity_id)
        assert float(found.state) == part["cost"], entity_id
        assert found.attributes["litres"] == part["litres"]
        assert found.attributes["unit_of_measurement"] == "GBP"
        assert found.attributes["device_class"] == "monetary"
        assert found.attributes["state_class"] == "total"
    boiler = hass.states.get(COSTS[2]).attributes
    assert boiler["heating"] == oil["today"]["boiler"]["heating"]["cost"]
    assert boiler["hot_water"] == oil["today"]["boiler"]["hot_water"]["cost"]
    month = hass.states.get(COSTS[5]).attributes
    assert month["days_missing"] == oil["month"]["days_missing"]
    assert month["unexplained"] is None
    first = dt_util.parse_date(oil["month"]["from"])
    assert month["last_reset"] == dt_util.start_of_local_day(first).isoformat()


async def test_the_parts_add_up_to_the_tank(hass: HomeAssistant, radiate_api, house):
    await setup_integration(hass, house)
    for cooker, boiler, total in (COSTS[::2], COSTS[1::2]):
        parts = float(hass.states.get(cooker).state) + float(hass.states.get(boiler).state)
        assert parts == pytest.approx(float(hass.states.get(total).state))


async def test_the_entities_take_the_appliances_name(
    hass: HomeAssistant, aioclient_mock, house, state
):
    state = copy.deepcopy(state)
    state["oil"]["appliances"][0]["name"] = "Workshop stove"
    mock_server(aioclient_mock, house, state)
    await setup_integration(hass, house)
    assert hass.states.get("switch.radiate_workshop_stove") is not None
    for entity_id in (*COOKER, *COSTS[:2]):
        assert hass.states.get(entity_id.replace("range_cooker", "workshop_stove")) is not None
    assert hass.states.get(SWITCH) is None


async def test_the_entities_follow_a_new_name(hass: HomeAssistant, radiate_api, house, state):
    """Renamed in Radiate, with the same ID. The entity IDs stay."""
    entry = await setup_integration(hass, house)
    state = copy.deepcopy(state)
    state["oil"]["appliances"][0]["name"] = "Workshop stove"
    await update(hass, entry, state)
    assert hass.states.get(SWITCH).name == "Radiate Workshop stove"
    for entity_id in (*COOKER, *COSTS[:2]):
        assert hass.states.get(entity_id).name.startswith("Radiate Workshop stove ")
    er.async_get(hass).async_update_entity(SWITCH, name="My stove")
    await update(hass, entry, state)
    assert hass.states.get(SWITCH).name == "Radiate My stove"  # the owner's own name wins


async def test_costs_appear_when_there_is_a_price(
    hass: HomeAssistant, aioclient_mock, house, state
):
    """And the range cooker's entities when it is named in Radiate, without a reload."""
    before = copy.deepcopy(state)
    before["oil"].update(price=None, appliances=[])
    before["oil_tank"]["shares"]["other_name"] = None
    mock_server(aioclient_mock, house, before)
    entry = await setup_integration(hass, house)
    assert all(hass.states.get(e) is None for e in (*COOKER, *COSTS, SWITCH, BOILER_ONLY))
    assert hass.states.get("sensor.radiate_other_oil_per_day_estimate") is not None
    for _ in range(2):  # and once only
        await update(hass, entry, state)
    assert all(hass.states.get(e) is not None for e in (*COOKER, *COSTS, SWITCH, BOILER_ONLY))
    # The range cooker's own sensor has replaced it.
    other = hass.states.get("sensor.radiate_other_oil_per_day_estimate")
    assert other.state == STATE_UNAVAILABLE
    await update(hass, entry, before)
    assert all(hass.states.get(e).state == STATE_UNAVAILABLE for e in (*COOKER, *COSTS, SWITCH))


async def test_no_cost_yet_is_unknown(hass: HomeAssistant, aioclient_mock, house, state):
    state = copy.deepcopy(state)
    state["oil"]["today"]["appliances"]["range_cooker"] = dict.fromkeys(("litres", "cost", "kwh"))
    mock_server(aioclient_mock, house, state)
    await setup_integration(hass, house)
    assert hass.states.get(COSTS[0]).state == "unknown"


async def test_an_older_server_has_none_of_them(hass: HomeAssistant, aioclient_mock, house, state):
    state = copy.deepcopy(state)
    del state["oil"], state["oil_tank"]["days_left_boiler_only"]
    mock_server(aioclient_mock, house, state)
    await setup_integration(hass, house)
    assert all(hass.states.get(e) is None for e in (*COOKER, *COSTS, SWITCH, BOILER_ONLY))
    assert hass.states.get("sensor.radiate_other_oil_per_day_estimate") is not None


# --- the switch ------------------------------------------------------------------------


async def test_the_switch(hass: HomeAssistant, radiate_api, house):
    await setup_integration(hass, house)
    assert hass.states.get(SWITCH).state == "on"
    for service, on in (("turn_off", False), ("turn_on", True)):
        await hass.services.async_call("switch", service, {"entity_id": SWITCH}, blocking=True)
        assert posts(radiate_api)[-1] == ("appliances/range_cooker", {"on": on})


async def test_the_switch_shows_what_the_server_says(
    hass: HomeAssistant, aioclient_mock, house, state
):
    state = copy.deepcopy(state)
    state["oil"]["appliances"][0].update(on=False, switched_at="2026-12-19T10:00+00:00")
    mock_server(aioclient_mock, house, state)
    await setup_integration(hass, house)
    cooker = hass.states.get(SWITCH)
    assert cooker.state == "off"
    assert cooker.attributes["switched_at"] == "2026-12-19T10:00+00:00"


# --- the price -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        (State(PRICE, "1.08"), 1.08),
        (State(PRICE, "0"), None),
        (State(PRICE, "-1"), None),
        (State(PRICE, "nan"), None),
        (State(PRICE, "unknown"), None),
        (State(PRICE, "unavailable"), None),
        (State(PRICE, "dear"), None),
        (None, None),
    ],
)
def test_oil_price(state, expected):
    assert oil_price(state) == expected


async def test_the_price_is_sent_at_setup_on_change_and_on_the_heartbeat(
    hass: HomeAssistant, radiate_api, house
):
    hass.config.currency = "GBP"
    hass.states.async_set(PRICE, "1.08")
    await setup_with(hass, house, {CONF_OIL_PRICE: PRICE})
    sent = {"price_per_litre": 1.08, "currency": "GBP", "source": PRICE}
    assert price_posts(radiate_api) == [sent]
    hass.states.async_set(PRICE, "0.92")
    await hass.async_block_till_done()
    assert price_posts(radiate_api)[1:] == [{**sent, "price_per_litre": 0.92}]
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=15, seconds=1))
    await hass.async_block_till_done()
    assert [p["price_per_litre"] for p in price_posts(radiate_api)] == [1.08, 0.92, 0.92]


@pytest.mark.parametrize("gone", ["unavailable", "unknown", "0", None])
async def test_a_price_that_goes_is_cleared_once(hass: HomeAssistant, radiate_api, house, gone):
    hass.states.async_set(PRICE, "1.08")
    await setup_with(hass, house, {CONF_OIL_PRICE: PRICE})
    if gone is None:
        hass.states.async_remove(PRICE)
    else:
        hass.states.async_set(PRICE, gone)
    await hass.async_block_till_done()
    assert price_posts(radiate_api)[1:] == [{"price_per_litre": None}]
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=15, seconds=1))
    await hass.async_block_till_done()
    assert len(price_posts(radiate_api)) == 2
    hass.states.async_set(PRICE, "1.10")
    await hass.async_block_till_done()
    assert price_posts(radiate_api)[-1]["price_per_litre"] == 1.1


async def test_a_price_not_loaded_yet_at_the_start_is_not_cleared(
    hass: HomeAssistant, radiate_api, house
):
    """Home Assistant starts in any order. If it still has no price 15 minutes later, it
    has gone."""
    await setup_with(hass, house, {CONF_OIL_PRICE: PRICE})
    assert price_posts(radiate_api) == []
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=15, seconds=1))
    await hass.async_block_till_done()
    assert price_posts(radiate_api) == [{"price_per_litre": None}]


def no_price_route(aioclient_mock) -> None:
    aioclient_mock._mocks = [m for m in aioclient_mock._mocks if "oil-price" not in str(m._url)]
    aioclient_mock.post("http://radiate.test:8099/api/v1/oil-price", status=500)


async def test_a_failed_clear_is_a_warning_and_is_tried_again(
    hass: HomeAssistant, radiate_api, house, caplog
):
    hass.states.async_set(PRICE, "1.08")
    await setup_with(hass, house, {CONF_OIL_PRICE: PRICE})
    no_price_route(radiate_api)
    hass.states.async_set(PRICE, "unavailable")
    await hass.async_block_till_done()
    said = [r for r in caplog.records if "could not clear the oil price" in r.getMessage()]
    assert [r.levelname for r in said] == ["WARNING"]
    before = len(price_posts(radiate_api))
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=15, seconds=1))
    await hass.async_block_till_done()
    assert len(price_posts(radiate_api)) == before + 1
    assert caplog.text.count("could not clear the oil price") == 1


async def test_a_failed_clear_of_the_option_is_a_warning(
    hass: HomeAssistant, radiate_api, house, caplog
):
    hass.states.async_set(PRICE, "1.08")
    entry = await setup_with(hass, house, {CONF_OIL_PRICE: PRICE})
    no_price_route(radiate_api)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    await hass.config_entries.options.async_configure(result["flow_id"], {})
    await hass.async_block_till_done()
    assert CONF_OIL_PRICE not in entry.options
    said = [r for r in caplog.records if "could not clear the oil price" in r.getMessage()]
    assert [r.levelname for r in said] == ["WARNING"]


async def test_no_price_entity_sends_nothing(hass: HomeAssistant, radiate_api, house):
    await setup_integration(hass, house)
    assert price_posts(radiate_api) == []


async def test_options_flow_sets_and_clears_the_price(hass: HomeAssistant, radiate_api, house):
    hass.states.async_set(PRICE, "1.08")
    entry = await setup_integration(hass, house)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_OIL_PRICE: PRICE}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options == {CONF_PEOPLE: {}, CONF_OIL_PRICE: PRICE}
    assert [p["price_per_litre"] for p in price_posts(radiate_api)] == [1.08]
    result = await hass.config_entries.options.async_init(entry.entry_id)
    await hass.config_entries.options.async_configure(result["flow_id"], {})
    await hass.async_block_till_done()
    assert entry.options == {CONF_PEOPLE: {}}
    # The server goes back to its own price.
    assert price_posts(radiate_api)[-1] == {"price_per_litre": None}


async def test_a_server_that_takes_no_price_is_logged_once(
    hass: HomeAssistant, aioclient_mock, house, state, caplog
):
    mock_server(aioclient_mock, house, state)
    aioclient_mock.mock_calls.clear()
    aioclient_mock._mocks = [m for m in aioclient_mock._mocks if "oil-price" not in str(m._url)]
    aioclient_mock.post("http://radiate.test:8099/api/v1/oil-price", status=404)
    hass.states.async_set(PRICE, "1.08")
    await setup_with(hass, house, {CONF_OIL_PRICE: PRICE})
    hass.states.async_set(PRICE, "1.10")
    await hass.async_block_till_done()
    assert caplog.text.count("could not report the oil price") == 1
