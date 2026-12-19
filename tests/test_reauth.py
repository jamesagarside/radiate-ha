"""Signing in again when the server rejects the token."""

import pytest
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant.common import MockConfigEntry

from custom_components.radiate.const import CONF_TOKEN, CONF_URL, DOMAIN

from .conftest import URL, mock_server, setup_integration


def reauth_flow(hass: HomeAssistant) -> dict:
    (flow,) = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert flow["context"]["source"] == SOURCE_REAUTH
    assert flow["step_id"] == "reauth_confirm"
    return flow


async def answer(hass: HomeAssistant, token: str) -> dict:
    result = await hass.config_entries.flow.async_configure(
        reauth_flow(hass)["flow_id"], {CONF_TOKEN: token}
    )
    await hass.async_block_till_done()
    return result


async def rejected_at_setup(hass: HomeAssistant, aioclient_mock, house) -> MockConfigEntry:
    aioclient_mock.get(f"{URL}/api/v1/house", status=401)
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=house["id"], data={CONF_URL: URL, CONF_TOKEN: "old"}
    )
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    return entry


async def test_a_new_token_after_a_401_at_setup(hass: HomeAssistant, aioclient_mock, house, state):
    entry = await rejected_at_setup(hass, aioclient_mock, house)
    mock_server(aioclient_mock, house, state)
    result = await answer(hass, "new")
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "reauth_successful"
    assert entry.data == {CONF_URL: URL, CONF_TOKEN: "new"}
    assert entry.state is ConfigEntryState.LOADED
    assert aioclient_mock.mock_calls[-1][3]["Authorization"] == "Bearer new"


async def test_a_401_while_running_asks_for_a_token(
    hass: HomeAssistant, aioclient_mock, house, state
):
    mock_server(aioclient_mock, house, state)
    entry = await setup_integration(hass, house)
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{URL}/api/v1/state", status=401)
    await entry.runtime_data.coordinator.async_refresh()
    await hass.async_block_till_done()
    reauth_flow(hass)


@pytest.mark.parametrize(
    ("reply", "error"),
    [({"status": 401}, "invalid_auth"), ({"exc": TimeoutError}, "cannot_connect")],
)
async def test_a_token_that_does_not_work_can_be_tried_again(
    hass: HomeAssistant, aioclient_mock, house, state, reply, error
):
    entry = await rejected_at_setup(hass, aioclient_mock, house)
    aioclient_mock.clear_requests()
    aioclient_mock.get(f"{URL}/api/v1/house", **reply)
    result = await answer(hass, "wrong")
    assert result["type"] is FlowResultType.FORM and result["errors"] == {"base": error}
    assert entry.data[CONF_TOKEN] == "old"
    mock_server(aioclient_mock, house, state)
    assert (await answer(hass, "new"))["reason"] == "reauth_successful"


async def test_another_house_at_the_address_is_refused(
    hass: HomeAssistant, aioclient_mock, house, state
):
    entry = await rejected_at_setup(hass, aioclient_mock, house)
    mock_server(aioclient_mock, {**house, "id": "another"}, state)
    assert (await answer(hass, "new"))["reason"] == "wrong_house"
    assert entry.data[CONF_TOKEN] == "old"
