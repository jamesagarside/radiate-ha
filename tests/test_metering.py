"""The burner as the relay's power metering shows it, and what metering missed."""

import copy

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .conftest import mock_server, setup_integration

HEATING = "binary_sensor.radiate_heating_burner"
STORE = "binary_sensor.radiate_hot_water_burner"
PROBLEM = "binary_sensor.radiate_burner_metering_problem"
STARTS = "sensor.radiate_burner_starts_today_measured"
UNREAD = "sensor.radiate_relay_unread_today"


async def update(hass: HomeAssistant, entry, aioclient_mock, house, state) -> None:
    mock_server(aioclient_mock, house, state)
    await entry.runtime_data.coordinator.async_refresh()
    await hass.async_block_till_done()


async def test_the_burner_on_each_circuit(hass: HomeAssistant, aioclient_mock, house, state):
    state["boiler"]["burner"], state["store"]["burner"] = False, True
    mock_server(aioclient_mock, house, state)
    entry = await setup_integration(hass, house)
    assert hass.states.get("binary_sensor.radiate_boiler_firing").state == "on"
    assert hass.states.get(HEATING).state == "off"  # the thermostat holds it off mid-call
    assert hass.states.get(HEATING).attributes["device_class"] == "running"
    assert hass.states.get(STORE).state == "on"
    registry = er.async_get(hass)
    assert registry.async_get(HEATING).unique_id == f"{house['id']}_house_heating_burner"
    assert registry.async_get(STORE).unique_id == f"{house['id']}_house_store_burner"

    state["boiler"]["burner"] = None  # a reading without power
    await update(hass, entry, aioclient_mock, house, state)
    assert hass.states.get(HEATING).state == "unknown"


async def test_no_burner_entities_without_metering(
    hass: HomeAssistant, aioclient_mock, house, state
):
    state["boiler"]["burner"] = state["store"]["burner"] = None
    for day in ("today", "yesterday"):
        state["accounting"][day]["burner"]["metered"] = False
    mock_server(aioclient_mock, house, state)
    await setup_integration(hass, house)
    for entity_id in (HEATING, STORE, STARTS):
        assert hass.states.get(entity_id) is None, entity_id


async def test_burner_entities_appear_when_metering_does(
    hass: HomeAssistant, aioclient_mock, house, state
):
    """The server meters the burner once it has seen it fire. No reload is needed."""
    metering = copy.deepcopy(state)
    state["boiler"]["burner"] = state["store"]["burner"] = None
    for day in ("today", "yesterday"):
        state["accounting"][day]["burner"]["metered"] = False
    mock_server(aioclient_mock, house, state)
    entry = await setup_integration(hass, house)
    before = set(hass.states.async_entity_ids())
    await update(hass, entry, aioclient_mock, house, metering)
    await update(hass, entry, aioclient_mock, house, metering)
    assert {HEATING, STORE, STARTS} <= set(hass.states.async_entity_ids()) - before
    assert hass.states.get(HEATING).state in ("on", "off")


async def test_a_server_without_the_burner_figures(
    hass: HomeAssistant, aioclient_mock, house, state
):
    del state["accounting"]["today"]["burner"]
    mock_server(aioclient_mock, house, state)
    await setup_integration(hass, house)
    assert hass.states.get("sensor.radiate_burner_hours_today") is not None
    assert hass.states.get(STARTS) is None


async def test_burner_starts(hass: HomeAssistant, radiate_api, house, state):
    await setup_integration(hass, house)
    burner = state["accounting"]["today"]["burner"]
    starts = hass.states.get(STARTS)
    assert int(starts.state) == burner["starts"]
    assert starts.attributes["state_class"] == "total"
    assert {k: starts.attributes[k] for k in ("heating", "hot_water", "max_in_hour")} == {
        "heating": burner["heating_starts"],
        "hot_water": burner["store_starts"],
        "max_in_hour": burner["max_starts_in_hour"],
    }
    assert starts.attributes["last_hour"] == state["boiler"]["burner_starts_last_hour"]
    assert starts.attributes["relights"] == burner["relights"]
    assert starts.attributes["relights_per_relay_hour"] == burner["relights_per_relay_hour"]


async def test_unread_time_and_metering_alerts(hass: HomeAssistant, aioclient_mock, house, state):
    state["accounting"]["today"].update(
        relay_unread_s=930, unseen_s=120, no_heat_s=5400, partial=True
    )
    mock_server(aioclient_mock, house, state)
    entry = await setup_integration(hass, house)
    unread = hass.states.get(UNREAD)
    assert float(unread.state) == 15.5 and unread.attributes["unit_of_measurement"] == "min"
    assert unread.attributes["no_heat_min"] == 90.0
    assert unread.attributes["unseen_min"] == 2.0 and unread.attributes["partial"] is True
    problem = hass.states.get(PROBLEM)
    assert problem.state == "off"
    assert problem.attributes["device_class"] == "problem"
    assert problem.attributes["messages"] == []

    state["alert_details"] += [
        {"code": "metering.unread", "message": "Relay unread", "room_id": None},
        {"code": "metering.marginal", "message": "Too close", "room_id": None},
    ]
    await update(hass, entry, aioclient_mock, house, state)
    problem = hass.states.get(PROBLEM)
    assert problem.state == "on"
    assert problem.attributes["messages"] == ["Relay unread", "Too close"]


async def test_a_server_before_1_3(hass: HomeAssistant, aioclient_mock, house, state):
    """1.2 has no unread time and no burner starts for either circuit."""
    for day in ("today", "yesterday"):
        part = state["accounting"][day]
        del part["relay_unread_s"], part["unseen_s"]
        for key in ("starts", "max_starts_in_hour", "relights", "relights_per_relay_hour"):
            del part["burner"][key]
    mock_server(aioclient_mock, house, state)
    await setup_integration(hass, house)
    for entity_id in (UNREAD, STARTS, PROBLEM):
        assert hass.states.get(entity_id) is None, entity_id
    assert hass.states.get(HEATING) is not None  # 1.2 reports the burner itself


async def test_the_upgrade_day_has_no_burner_starts_yesterday(
    hass: HomeAssistant, aioclient_mock, house, state
):
    """A day closed before the server was upgraded lacks the new figures."""
    yesterday = state["accounting"]["yesterday"]
    del yesterday["relay_unread_s"], yesterday["burner"]["starts"]
    mock_server(aioclient_mock, house, state)
    entry = await setup_integration(hass, house)
    state["accounting"]["today"]["day"] += 1
    yesterday["day"] += 1
    await update(hass, entry, aioclient_mock, house, state)
    today = state["accounting"]["today"]
    assert int(hass.states.get(STARTS).state) == today["burner"]["starts"]
    assert float(hass.states.get(UNREAD).state) == today["relay_unread_s"] / 60
