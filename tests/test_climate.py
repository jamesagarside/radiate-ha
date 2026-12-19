"""The climate entity's mode and action."""

import pytest
from homeassistant.components.climate import HVACAction, HVACMode
from homeassistant.core import HomeAssistant

from .conftest import mock_server, setup_integration

BED = "climate.bedroom_1"


def _room(state: dict, room_id: str = "bedroom_1") -> dict:
    return next(r for r in state["rooms"] if r["id"] == room_id)


async def _bedroom(hass: HomeAssistant, aioclient_mock, house, state):
    mock_server(aioclient_mock, house, state)
    await setup_integration(hass, house)
    return hass.states.get(BED)


async def test_a_calling_room_heats_while_the_boiler_fires(
    hass: HomeAssistant, radiate_api, house, state
):
    assert _room(state)["calling"] and state["boiler"]["state"] == "firing"  # the fixture
    await setup_integration(hass, house)
    bed = hass.states.get(BED)
    assert bed.state == HVACMode.AUTO
    assert bed.attributes["hvac_action"] == HVACAction.HEATING
    assert bed.attributes["calling"] is True


@pytest.mark.parametrize(
    "boiler",
    [
        {"state": "idle", "relay": False},  # waiting for more rooms to share a burn
        {"state": "lead", "relay": False},  # valves opening before the burn
        {"state": "rest", "relay": False},  # minimum off time
        {"state": "firing", "relay": True, "relay_read": False},  # no relay to be seen
    ],
)
async def test_a_calling_room_is_idle_until_heat_flows(
    hass: HomeAssistant, aioclient_mock, house, state, boiler
):
    state["boiler"].update(boiler, burner=False)
    bed = await _bedroom(hass, aioclient_mock, house, state)
    assert bed.attributes["hvac_action"] == HVACAction.IDLE
    assert bed.attributes["calling"] is True  # still shown as wanting heat


async def test_heat_going_to_the_hot_water_store_is_not_the_rooms(
    hass: HomeAssistant, aioclient_mock, house, state
):
    state["store"]["burner"] = True
    bed = await _bedroom(hass, aioclient_mock, house, state)
    assert bed.attributes["hvac_action"] == HVACAction.IDLE


async def test_a_burn_without_heat_is_not_heating(
    hass: HomeAssistant, aioclient_mock, house, state
):
    state["alert_details"].append({"code": "boiler.no_heat", "message": "No heat", "room_id": None})
    bed = await _bedroom(hass, aioclient_mock, house, state)
    assert bed.attributes["hvac_action"] == HVACAction.IDLE


@pytest.mark.parametrize("burner", [False, None])
async def test_the_burner_cycling_inside_a_burn_stays_heating(
    hass: HomeAssistant, aioclient_mock, house, state, burner
):
    state["boiler"]["burner"] = burner  # off on its own thermostat, or not metered
    bed = await _bedroom(hass, aioclient_mock, house, state)
    assert bed.attributes["hvac_action"] == HVACAction.HEATING


@pytest.mark.parametrize(
    ("room", "action"),
    [
        ({"calling": False, "topup": True}, HVACAction.HEATING),  # sharing another room's burn
        ({"calling": False, "topup": False}, HVACAction.IDLE),
        ({"calling": False, "topup": False, "preheating": True}, HVACAction.IDLE),
        ({"calling": True, "fire": True}, HVACAction.IDLE),  # valve shut while a fire burns
    ],
)
async def test_only_a_room_taking_heat_is_heating(
    hass: HomeAssistant, aioclient_mock, house, state, room, action
):
    _room(state).update(room)
    bed = await _bedroom(hass, aioclient_mock, house, state)
    assert bed.attributes["hvac_action"] == action


@pytest.mark.parametrize("mode", ["frost", "off"])
async def test_the_house_mode_shows_on_every_room(
    hass: HomeAssistant, aioclient_mock, house, state, mode
):
    state["mode"] = mode
    state["boiler"].update(state="idle", relay=False, burner=False)
    _room(state)["calling"] = False
    bed = await _bedroom(hass, aioclient_mock, house, state)
    assert bed.state == HVACMode.OFF
    assert bed.attributes["hvac_modes"] == [HVACMode.OFF]  # no button that does nothing
    assert bed.attributes["hvac_action"] == HVACAction.OFF


async def test_frost_protection_shows_as_heating(hass: HomeAssistant, aioclient_mock, house, state):
    state["mode"] = "frost"
    bed = await _bedroom(hass, aioclient_mock, house, state)
    assert bed.state == HVACMode.OFF
    assert bed.attributes["hvac_action"] == HVACAction.HEATING


async def test_a_mode_this_version_does_not_know(hass: HomeAssistant, aioclient_mock, house, state):
    state["mode"] = "holiday"
    bed = await _bedroom(hass, aioclient_mock, house, state)
    assert bed.state == "unknown"
