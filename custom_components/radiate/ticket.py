"""Sign-in tickets for Radiate's panel (ADR-0009 in the radiate repo).

The panel frames Radiate's web UI. Radiate's login page asks the panel for a ticket,
the panel asks this websocket command, and Radiate exchanges the ticket for a session,
so a Home Assistant user signs in to Radiate without a second password.

A ticket is an HS256 JWT naming the user on the websocket connection that asks, never
a user named in the request. It is valid for 60 seconds, once, for one Radiate (its
`auth.public_url`). The key is derived from the API token both sides already hold.
Tickets, the token and the key are never logged.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from typing import Any

import jwt
import voluptuous as vol
from homeassistant.auth.models import User
from homeassistant.components import websocket_api
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, callback

from .const import CONF_PANEL, CONF_PUBLIC_URL, CONF_TOKEN, DOMAIN

ISSUER = "radiate-ha"
ALGORITHM = "HS256"
KEY_LABEL = b"radiate home-assistant sign-in ticket v1"
LIFETIME_S = 60
WS_TICKET = f"{DOMAIN}/ticket"


def ticket_key(token: str) -> bytes:
    """HMAC-SHA256(API token, label): the HS256 key. Computed when needed, never kept."""
    return hmac.new(token.encode("utf-8"), KEY_LABEL, hashlib.sha256).digest()


def issue_ticket(token: str, audience: str, user: User, now: float | None = None) -> str:
    """A ticket for `user`, for the Radiate at `audience`. Raises ValueError for a user
    who may not have one: a system user, an inactive user or one with no name."""
    if user.system_generated or not user.is_active:
        raise ValueError("system or inactive user")
    if not user.name or not user.name.strip():
        raise ValueError("user has no name")
    iat = int(time.time() if now is None else now)
    claims = {
        "iss": ISSUER,
        "aud": audience,
        "sub": user.id,
        "name": user.name,
        "admin": bool(user.is_admin),
        "iat": iat,
        "exp": iat + LIFETIME_S,
        "jti": secrets.token_urlsafe(16),  # 128 random bits
    }
    return jwt.encode(claims, ticket_key(token), algorithm=ALGORITHM)


@callback
def async_register_ticket_command(hass: HomeAssistant) -> None:
    websocket_api.async_register_command(hass, ws_ticket)


@websocket_api.websocket_command(
    {vol.Required("type"): WS_TICKET, vol.Required("entry_id"): str},
)
@callback
def ws_ticket(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Issue a ticket for the user on this connection, for the entry's Radiate."""
    user = connection.user
    if user is None or user.system_generated or not user.is_active:
        connection.send_error(
            msg["id"], websocket_api.ERR_UNAUTHORIZED, "Only a signed-in person can sign in"
        )
        return
    entry = hass.config_entries.async_get_entry(msg["entry_id"])
    if entry is None or entry.domain != DOMAIN or entry.state is not ConfigEntryState.LOADED:
        connection.send_error(msg["id"], websocket_api.ERR_NOT_FOUND, "No such Radiate")
        return
    audience = entry.options.get(CONF_PUBLIC_URL)
    if not entry.options.get(CONF_PANEL) or not audience:
        connection.send_error(
            msg["id"], websocket_api.ERR_NOT_ALLOWED, "The Radiate panel is turned off"
        )
        return
    token = entry.data.get(CONF_TOKEN)
    if not token:
        connection.send_error(
            msg["id"],
            websocket_api.ERR_NOT_ALLOWED,
            "Radiate has no access token, so it can't check a ticket",
        )
        return
    try:
        ticket = issue_ticket(token, audience, user)
    except ValueError as err:
        connection.send_error(msg["id"], websocket_api.ERR_UNAUTHORIZED, str(err))
        return
    connection.send_result(msg["id"], {"ticket": ticket})
