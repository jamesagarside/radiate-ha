"""Diagnostics: the entry's settings and what the server last reported.

People attach these to public issues, so the token, addresses and everything about the
household's people are redacted, and so are the writes a dry run holds back, whose MQTT
topics carry device names. The README lists what is left. An empty token stays empty, which says none is set.
"""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from . import RadiateConfigEntry
from .const import CONF_PEOPLE, CONF_PUBLIC_URL, CONF_TOKEN, CONF_URL

TO_REDACT = {
    CONF_TOKEN,
    CONF_URL,
    CONF_PUBLIC_URL,
    CONF_PEOPLE,
    "household",
    "host",
    "recent_intended",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: RadiateConfigEntry
) -> dict[str, Any]:
    coordinator = entry.runtime_data.coordinator
    # `rooms_by_id` is the coordinator's own index of `rooms`.
    state = {k: v for k, v in coordinator.data.items() if k != "rooms_by_id"}
    return async_redact_data(
        {
            "entry": {"data": dict(entry.data), "options": dict(entry.options)},
            "last_update_success": coordinator.last_update_success,
            "house": coordinator.house,
            "state": state,
        },
        TO_REDACT,
    )
