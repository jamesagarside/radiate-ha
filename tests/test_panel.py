"""The Radiate panel and its sign-in tickets (ADR-0009 in the radiate repo).

A ticket names the Home Assistant user on the websocket connection that asks, says
whether they are an admin, and is signed with a key derived from the API token. The
panel is in the sidebar only when it is turned on in the options.
"""

import logging
from unittest.mock import MagicMock

import jwt
import pytest
from aiohttp import WSMsgType
from homeassistant.components.frontend import DATA_PANELS
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant.common import MockConfigEntry

from custom_components.radiate.const import (
    CONF_OIL_TANK,
    CONF_PANEL,
    CONF_PUBLIC_URL,
    CONF_TOKEN,
    CONF_URL,
    DOMAIN,
)
from custom_components.radiate.ticket import ticket_key, ws_ticket

TOKEN = "a-long-random-api-token"
PUBLIC_URL = "https://radiate.example.org"
KEY = ticket_key(TOKEN)


def decode(ticket: str) -> dict:
    """The claims of a ticket, checked as Radiate checks them: HS256 only, under the key
    derived from the token, for this Radiate, from radiate-ha."""
    return jwt.decode(
        ticket, KEY, algorithms=["HS256"], audience=PUBLIC_URL, issuer="radiate-ha", leeway=15
    )


async def setup_panel(
    hass: HomeAssistant, house: dict, token: str = TOKEN, **options
) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Radiate",
        unique_id=house["id"],
        data={CONF_URL: "http://radiate.test:8099", CONF_TOKEN: token},
        options={CONF_PANEL: True, CONF_PUBLIC_URL: PUBLIC_URL, **options},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


@pytest.fixture
def radiate_api(aioclient_mock, house, state):
    """The API at the address in `setup_panel`."""
    url = "http://radiate.test:8099"
    aioclient_mock.get(f"{url}/api/v1/house", json=house)
    aioclient_mock.get(f"{url}/api/v1/state", json=state)
    for path in ("ha/persons", "outdoor", "oil-tank"):
        aioclient_mock.post(f"{url}/api/v1/{path}", json={"ok": True})
    return aioclient_mock


async def access_token(hass: HomeAssistant, user) -> str:
    refresh = await hass.auth.async_create_refresh_token(
        user, None if user.system_generated else "https://example.com/app"
    )
    return hass.auth.async_create_access_token(refresh)


async def ask(client, entry_id: str, **extra) -> dict:
    await client.send_json_auto_id({"type": "radiate/ticket", "entry_id": entry_id, **extra})
    return await client.receive_json()


# --- Tickets -----------------------------------------------------------------------------


async def test_a_ticket_names_the_admin_on_the_connection(
    hass: HomeAssistant, radiate_api, house, hass_ws_client, hass_admin_user, caplog
):
    caplog.set_level(logging.DEBUG)
    entry = await setup_panel(hass, house)
    client = await hass_ws_client(hass)
    reply = await ask(client, entry.entry_id)
    assert reply["success"], reply
    ticket = reply["result"]["ticket"]

    assert jwt.get_unverified_header(ticket)["alg"] == "HS256"
    claims = decode(ticket)
    assert claims["sub"] == hass_admin_user.id
    assert claims["name"] == hass_admin_user.name
    assert claims["admin"] is True
    assert claims["exp"] - claims["iat"] == 60
    assert len(claims["jti"]) >= 22  # 128 bits, base64url
    assert set(claims) == {"iss", "aud", "sub", "name", "admin", "iat", "exp", "jti"}
    # Neither the ticket nor the token is logged, even at debug level. Home Assistant's
    # websocket debug log, off unless someone turns it on, shows every message sent,
    # this one too, as it does for any token Home Assistant itself hands out.
    logged = "\n".join(
        r.getMessage()
        for r in caplog.records
        if not r.name.startswith("homeassistant.components.websocket_api")
    )
    assert ticket not in logged
    assert TOKEN not in logged
    assert KEY.hex() not in logged


async def test_a_ticket_for_someone_else_says_they_are_not_an_admin(
    hass: HomeAssistant, radiate_api, house, hass_ws_client, hass_read_only_user
):
    entry = await setup_panel(hass, house)
    client = await hass_ws_client(hass, await access_token(hass, hass_read_only_user))
    reply = await ask(client, entry.entry_id)
    claims = decode(reply["result"]["ticket"])
    assert claims["sub"] == hass_read_only_user.id
    assert claims["admin"] is False


async def test_every_ticket_is_new(hass: HomeAssistant, radiate_api, house, hass_ws_client):
    entry = await setup_panel(hass, house)
    client = await hass_ws_client(hass)
    first = decode((await ask(client, entry.entry_id))["result"]["ticket"])
    second = decode((await ask(client, entry.entry_id))["result"]["ticket"])
    assert first["jti"] != second["jti"]


async def test_the_user_comes_from_the_connection_not_the_request(
    hass: HomeAssistant, radiate_api, house, hass_ws_client, hass_read_only_user
):
    entry = await setup_panel(hass, house)
    client = await hass_ws_client(hass)
    for extra in ({"sub": hass_read_only_user.id}, {"user_id": hass_read_only_user.id}):
        reply = await ask(client, entry.entry_id, **extra)
        assert not reply["success"]
        assert reply["error"]["code"] == "invalid_format"


async def test_a_ticket_is_signed_with_the_key_derived_from_the_token(
    hass: HomeAssistant, radiate_api, house, hass_ws_client
):
    entry = await setup_panel(hass, house)
    client = await hass_ws_client(hass)
    ticket = (await ask(client, entry.entry_id))["result"]["ticket"]
    with pytest.raises(jwt.InvalidSignatureError):
        jwt.decode(ticket, TOKEN, algorithms=["HS256"], audience=PUBLIC_URL)
    with pytest.raises(jwt.InvalidSignatureError):
        jwt.decode(ticket, ticket_key("another token"), algorithms=["HS256"], audience=PUBLIC_URL)


def test_the_key_matches_radiates():
    """HMAC-SHA256(key = token, message = the label): the value Radiate's own
    `ticket_key` gives for this token (radiate, src/radiate/server/auth/ticket.py)."""
    assert KEY.hex() == "d9258630f9a90f4113b8d19a7009792f6d589cffebce9426f72924e433e04ff2"


async def test_a_system_user_gets_no_ticket(
    hass: HomeAssistant, radiate_api, house, hass_ws_client
):
    entry = await setup_panel(hass, house)
    bot = await hass.auth.async_create_system_user("Bot")
    client = await hass_ws_client(hass, await access_token(hass, bot))
    reply = await ask(client, entry.entry_id)
    assert not reply["success"]
    assert reply["error"]["code"] == "unauthorized"


async def test_a_connection_with_no_user_gets_no_ticket(hass: HomeAssistant, radiate_api, house):
    entry = await setup_panel(hass, house)
    connection = MagicMock(user=None)
    ws_ticket(hass, connection, {"id": 1, "type": "radiate/ticket", "entry_id": entry.entry_id})
    connection.send_result.assert_not_called()
    assert connection.send_error.call_args.args[1] == "unauthorized"


# aiohttp re-arms the server's websocket heartbeat when the client's close reply
# arrives after Home Assistant has closed an unauthenticated socket, so a timer is left
# behind. That is aiohttp's, not the integration's.
@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_an_unauthenticated_connection_cannot_ask(
    hass: HomeAssistant, radiate_api, house, hass_client_no_auth
):
    entry = await setup_panel(hass, house)
    client = await hass_client_no_auth()
    async with client.ws_connect("/api/websocket") as ws:
        assert (await ws.receive_json())["type"] == "auth_required"
        await ws.send_json({"type": "radiate/ticket", "id": 1, "entry_id": entry.entry_id})
        reply = await ws.receive_json()
        assert reply["type"] == "auth_invalid"
        assert "ticket" not in reply
        assert (await ws.receive()).type is WSMsgType.CLOSE


@pytest.mark.parametrize(
    ("token", "options", "code"),
    [
        (TOKEN, {CONF_PANEL: False}, "not_allowed"),
        ("", {}, "not_allowed"),
    ],
    ids=["panel off", "no token"],
)
async def test_no_ticket_without_the_panel_or_a_token(
    hass: HomeAssistant, radiate_api, house, hass_ws_client, token, options, code
):
    entry = await setup_panel(hass, house, token=token, **options)
    client = await hass_ws_client(hass)
    reply = await ask(client, entry.entry_id)
    assert not reply["success"]
    assert reply["error"]["code"] == code


async def test_no_ticket_for_another_entry(hass: HomeAssistant, radiate_api, house, hass_ws_client):
    await setup_panel(hass, house)
    client = await hass_ws_client(hass)
    reply = await ask(client, "not-an-entry")
    assert reply["error"]["code"] == "not_found"


# --- The panel ---------------------------------------------------------------------------


async def test_the_panel_frames_the_public_address(
    hass: HomeAssistant, radiate_api, house, hass_client
):
    entry = await setup_panel(hass, house)
    panel = hass.data[DATA_PANELS]["radiate"]
    assert panel.require_admin is False
    assert panel.sidebar_title == "Radiate"
    config = panel.config
    assert config["url"] == PUBLIC_URL
    assert config["entry_id"] == entry.entry_id
    assert config["_panel_custom"]["name"] == "radiate-panel"
    # Nothing secret goes to the browser with the panel.
    assert TOKEN not in str(config)

    client = await hass_client()
    response = await client.get(config["_panel_custom"]["module_url"])
    assert response.status == 200
    assert "radiate-ticket-request" in await response.text()

    assert await hass.config_entries.async_unload(entry.entry_id)
    assert "radiate" not in hass.data[DATA_PANELS]


async def test_no_panel_unless_turned_on(hass: HomeAssistant, radiate_api, house):
    await setup_panel(hass, house, **{CONF_PANEL: False})
    assert "radiate" not in hass.data.get(DATA_PANELS, {})


# --- Options -----------------------------------------------------------------------------


async def test_options_turn_the_panel_on(hass: HomeAssistant, radiate_api, house):
    entry = await setup_panel(hass, house, **{CONF_PANEL: False, CONF_PUBLIC_URL: None})
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_PANEL: True}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {CONF_PUBLIC_URL: "public_url_needed"}

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_PANEL: True, CONF_PUBLIC_URL: "radiate.example.org"}
    )
    assert result["errors"] == {CONF_PUBLIC_URL: "invalid_public_url"}

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_PANEL: True, CONF_PUBLIC_URL: f" {PUBLIC_URL}/ "}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options[CONF_PANEL] is True
    assert entry.options[CONF_PUBLIC_URL] == PUBLIC_URL  # as Radiate's audience
    assert CONF_OIL_TANK not in entry.options
    assert hass.data[DATA_PANELS]["radiate"].config["url"] == PUBLIC_URL


async def test_options_turn_the_panel_off(hass: HomeAssistant, radiate_api, house):
    entry = await setup_panel(hass, house)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_PUBLIC_URL: PUBLIC_URL}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert CONF_PANEL not in entry.options
    assert "radiate" not in hass.data[DATA_PANELS]
