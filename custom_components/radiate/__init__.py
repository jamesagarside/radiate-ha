"""Radiate: whole-house hydronic balancing and boiler control.

This integration is a client of the Radiate server (standalone, Home Assistant App,
or cloud edge). It exposes rooms and the boiler as entities and adds services.
"""

from __future__ import annotations

from dataclasses import dataclass

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady, HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType

from .api import RadiateAuthError, RadiateClient, RadiateConnectionError, RadiateError
from .const import CONF_TOKEN, CONF_URL, DOMAIN
from .coordinator import RadiateCoordinator
from .entity import house_device
from .oil_statistics import FACTOR_MAX, FACTOR_MIN
from .oil_statistics import handle_service as recalculate_oil_statistics
from .oil_tank import async_setup_oil_tank
from .outdoor import async_setup_outdoor
from .panel import async_setup_panel
from .presence import async_register_away_services, async_setup_presence
from .ticket import async_register_ticket_command

PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.CLIMATE,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


@dataclass
class RadiateData:
    client: RadiateClient
    coordinator: RadiateCoordinator


type RadiateConfigEntry = ConfigEntry[RadiateData]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    async_register_ticket_command(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: RadiateConfigEntry) -> bool:
    client = RadiateClient(
        async_get_clientsession(hass), entry.data[CONF_URL], entry.data.get(CONF_TOKEN, "")
    )
    try:
        house = await client.house()
    except RadiateAuthError as err:
        raise ConfigEntryAuthFailed from err
    except RadiateConnectionError as err:
        raise ConfigEntryNotReady(str(err)) from err

    coordinator = RadiateCoordinator(hass, entry, client, house)
    await coordinator.async_config_entry_first_refresh()
    coordinator.house_device_id = (
        dr.async_get(hass)
        .async_get_or_create_from_info(
            config_entry_id=entry.entry_id, device_info=house_device(coordinator)
        )
        .id
    )
    entry.runtime_data = RadiateData(client, coordinator)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    _register_services(hass)
    async_register_away_services(hass, lambda: _entries(hass))
    await async_setup_presence(hass, entry)
    await async_setup_outdoor(hass, entry)
    await async_setup_oil_tank(hass, entry)
    await async_setup_panel(hass, entry)
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    return True


async def _async_options_updated(hass: HomeAssistant, entry: RadiateConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: RadiateConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


def _entries(hass: HomeAssistant) -> list[RadiateConfigEntry]:
    return [
        e
        for e in hass.config_entries.async_loaded_entries(DOMAIN)
        if isinstance(getattr(e, "runtime_data", None), RadiateData)
    ]


def _clients(hass: HomeAssistant) -> list[RadiateData]:
    return [
        e.runtime_data
        for e in hass.config_entries.async_loaded_entries(DOMAIN)
        if isinstance(getattr(e, "runtime_data", None), RadiateData)
    ]


def _register_services(hass: HomeAssistant) -> None:
    if hass.services.has_service(DOMAIN, "boost_store"):
        return

    async def boost_store(call: ServiceCall) -> None:
        for data in _clients(hass):
            try:
                await data.client.boost_store(call.data["minutes"])
            except RadiateError as err:
                raise HomeAssistantError(f"Radiate: {err}") from err
            await data.coordinator.async_request_refresh()

    async def set_mode(call: ServiceCall) -> None:
        for data in _clients(hass):
            try:
                await data.client.set_mode(call.data["mode"])
            except RadiateError as err:
                raise HomeAssistantError(f"Radiate: {err}") from err
            await data.coordinator.async_request_refresh()

    async def recalculate(call: ServiceCall) -> ServiceResponse:
        clients = _clients(hass)
        if not clients:
            raise HomeAssistantError("Radiate: no server is set up")
        return await recalculate_oil_statistics(hass, call, clients[0].coordinator.data)

    hass.services.async_register(
        DOMAIN,
        "recalculate_oil_statistics",
        recalculate,
        schema=vol.Schema(
            {
                vol.Optional("entity_id"): cv.entity_ids,
                vol.Optional("factor"): vol.All(
                    vol.Coerce(float), vol.Range(min=FACTOR_MIN, max=FACTOR_MAX)
                ),
                vol.Optional("start"): cv.datetime,
                vol.Optional("apply", default=False): cv.boolean,
            }
        ),
        supports_response=SupportsResponse.OPTIONAL,
    )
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
