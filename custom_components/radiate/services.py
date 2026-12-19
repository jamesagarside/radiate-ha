"""The `radiate.*` services.

Registered once, in `async_setup`, whether or not a server is connected: an automation
that uses one stays valid while the server is down, and a call then says why it failed.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

import voluptuous as vol
from homeassistant.components.climate import DOMAIN as CLIMATE_DOMAIN
from homeassistant.const import ATTR_TEMPERATURE
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.service import async_register_platform_entity_service

from .api import RadiateClient, RadiateError
from .const import (
    ATTR_DURATION_MIN,
    ATTR_UNTIL,
    DOMAIN,
    OVERRIDE_MAX_MIN,
    OVERRIDE_UNTIL,
    SETPOINT_MAX_C,
    SETPOINT_MIN_C,
)
from .presence import async_register_away_services


def _entries(hass: HomeAssistant) -> list[Any]:
    """The connected servers' config entries."""
    entries = hass.config_entries.async_loaded_entries(DOMAIN)
    if not entries:
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="not_connected")
    return entries


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    async def each_server(send: Callable[[RadiateClient], Awaitable[None]]) -> None:
        for entry in _entries(hass):
            data = entry.runtime_data
            try:
                await send(data.client)
            except RadiateError as err:
                raise HomeAssistantError(f"Radiate: {err}") from err
            await data.coordinator.async_request_refresh()

    async def boost_store(call: ServiceCall) -> None:
        await each_server(lambda client: client.boost_store(call.data["minutes"]))

    async def set_mode(call: ServiceCall) -> None:
        await each_server(lambda client: client.set_mode(call.data["mode"]))

    hass.services.async_register(
        DOMAIN,
        "boost_store",
        boost_store,
        schema=vol.Schema(
            {vol.Optional("minutes", default=60): vol.All(cv.positive_int, vol.Range(max=180))}
        ),
    )
    hass.services.async_register(
        DOMAIN,
        "set_mode",
        set_mode,
        schema=vol.Schema({vol.Required("mode"): vol.In(["auto", "off", "frost"])}),
    )
    async_register_platform_entity_service(
        hass,
        DOMAIN,
        "set_override",
        entity_domain=CLIMATE_DOMAIN,
        schema={
            vol.Required(ATTR_TEMPERATURE): vol.All(
                vol.Coerce(float), vol.Range(min=SETPOINT_MIN_C, max=SETPOINT_MAX_C)
            ),
            vol.Optional(ATTR_UNTIL): vol.In(OVERRIDE_UNTIL),
            vol.Optional(ATTR_DURATION_MIN): vol.All(
                cv.positive_int, vol.Range(min=1, max=OVERRIDE_MAX_MIN)
            ),
        },
        func="async_set_override",
    )
    async_register_platform_entity_service(
        hass,
        DOMAIN,
        "clear_override",
        entity_domain=CLIMATE_DOMAIN,
        schema=None,
        func="async_clear_override",
    )
    async_register_away_services(hass, lambda: _entries(hass))
