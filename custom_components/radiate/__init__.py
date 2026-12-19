"""Radiate: whole-house hydronic balancing and boiler control.

This integration is a client of the Radiate server (standalone, Home Assistant App,
or cloud edge). It exposes rooms and the boiler as entities and adds services.
"""

from __future__ import annotations

from dataclasses import dataclass

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType

from .api import RadiateAuthError, RadiateClient, RadiateConnectionError
from .const import CONF_TOKEN, CONF_URL, DOMAIN
from .coordinator import RadiateCoordinator
from .entity import house_device
from .oil_price import async_setup_oil_price
from .oil_tank import async_setup_oil_tank
from .outdoor import async_setup_outdoor
from .panel import async_setup_panel
from .presence import async_setup_presence
from .services import async_setup_services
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
    async_setup_services(hass)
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
    await async_setup_presence(hass, entry)
    await async_setup_outdoor(hass, entry)
    await async_setup_oil_tank(hass, entry)
    await async_setup_oil_price(hass, entry)
    await async_setup_panel(hass, entry)
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    return True


async def _async_options_updated(hass: HomeAssistant, entry: RadiateConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: RadiateConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
