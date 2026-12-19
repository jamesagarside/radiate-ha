"""Diagnostics, which people attach to public issues."""

import json

from homeassistant.core import HomeAssistant
from pytest_homeassistant.common import MockConfigEntry

from custom_components.radiate.const import (
    CONF_OIL_TANK,
    CONF_PANEL,
    CONF_PEOPLE,
    CONF_PUBLIC_URL,
    CONF_TOKEN,
    CONF_URL,
    DOMAIN,
)
from custom_components.radiate.diagnostics import async_get_config_entry_diagnostics

from .conftest import URL, mock_server


async def test_diagnostics_hide_the_token_addresses_and_people(
    hass: HomeAssistant, aioclient_mock, house_people, state
):
    person = {"id": "home_worker", "name": "Home worker", "away": False, "presence": None}
    state["away"]["people"] = [person]
    write = {"topic": "zigbee2mqtt/Attic valve/set", "payload": {"valve_opening_degree": 40}}
    state["telemetry"]["recent_intended"] = [write]  # a live server's, in dry run
    mock_server(aioclient_mock, house_people, state)
    aioclient_mock.post(f"{URL}/api/v1/people/home_worker/presence", json={"ok": True})
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=house_people["id"],
        data={CONF_URL: URL, CONF_TOKEN: "s3cret-token"},
        options={
            CONF_PEOPLE: {"early_riser": "person.early_riser"},
            CONF_OIL_TANK: "sensor.tank",
            CONF_PUBLIC_URL: "http://radiate.example.org",
            CONF_PANEL: False,
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    result = await async_get_config_entry_diagnostics(hass, entry)
    text = json.dumps(result)
    for private in (
        "s3cret-token",
        "radiate.test",
        "example.org",
        "early_riser",
        "Home worker",
        "Attic",
    ):
        assert private not in text, private
    assert "home_worker" not in text
    assert result["entry"]["data"][CONF_TOKEN] == "**REDACTED**"
    assert result["entry"]["options"][CONF_OIL_TANK] == "sensor.tank"
    assert result["last_update_success"] is True
    assert result["house"]["version"] == house_people["version"]
    assert result["state"]["accounting"] == state["accounting"]
    assert [r["id"] for r in result["state"]["rooms"]] == [r["id"] for r in state["rooms"]]
    assert "rooms_by_id" not in result["state"]


async def test_an_empty_token_shows_that_none_is_set(hass: HomeAssistant, radiate_api, house):
    from .conftest import setup_integration

    entry = await setup_integration(hass, house)
    result = await async_get_config_entry_diagnostics(hass, entry)
    assert result["entry"]["data"][CONF_TOKEN] == ""
