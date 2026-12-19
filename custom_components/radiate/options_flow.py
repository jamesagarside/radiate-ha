"""Options: map each Radiate person to a Home Assistant `person` entity, and pick an
outdoor temperature entity, an oil tank level entity and an oil price entity.

People come from the server's household (`GET /api/v1/house`), which can also link
them in Radiate's setup wizard (`ha_person`). A mapping here wins over that link; a
person left empty here uses it. A mapped person's presence is reported to the server
as it changes; see `presence.py`.

The outdoor entity (none by default) is a `weather` entity or a temperature `sensor`.
Its temperature is reported to the server; see `outdoor.py`. The oil tank entity (none
by default) is a volume sensor in litres or another volume unit; see `oil_tank.py`. The oil
price entity (none by default) is a number; see `oil_price.py`. The form shows them even when
the server has no people.

The panel (off by default) adds Radiate's web UI to the sidebar, framed at Radiate's
public address (its `auth.public_url`), and signs each Home Assistant user in to Radiate
with a ticket; see `panel.py` and `ticket.py`.
"""

from __future__ import annotations

import logging
from typing import Any
from urllib.parse import urlsplit

import voluptuous as vol
from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.config_entries import ConfigFlowResult, OptionsFlow
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    BooleanSelector,
    EntityFilterSelectorConfig,
    EntitySelector,
    EntitySelectorConfig,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .api import RadiateAuthError, RadiateClient, RadiateConnectionError, RadiateError
from .const import (
    CONF_OIL_PRICE,
    CONF_OIL_TANK,
    CONF_OUTDOOR,
    CONF_PANEL,
    CONF_PEOPLE,
    CONF_PUBLIC_URL,
    CONF_TOKEN,
    CONF_URL,
)

OUTDOOR_SELECTOR = EntitySelector(
    EntitySelectorConfig(
        filter=[
            EntityFilterSelectorConfig(domain="weather"),
            EntityFilterSelectorConfig(domain="sensor", device_class=SensorDeviceClass.TEMPERATURE),
        ]
    )
)

OIL_TANK_SELECTOR = EntitySelector(
    EntitySelectorConfig(
        filter=[
            EntityFilterSelectorConfig(
                domain="sensor", device_class=SensorDeviceClass.VOLUME_STORAGE
            ),
            EntityFilterSelectorConfig(domain="sensor", device_class=SensorDeviceClass.VOLUME),
        ]
    )
)

OIL_PRICE_SELECTOR = EntitySelector(
    EntitySelectorConfig(domain=["input_number", "number", "sensor"])
)

_LOGGER = logging.getLogger(__name__)


def public_url(value: str | None) -> str | None:
    """Radiate's public address without a trailing slash, as Radiate's `auth.public_url`
    names it, or None if it isn't an http or https address."""
    value = (value or "").strip().rstrip("/")
    try:
        parts = urlsplit(value)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None
    if parts.query or parts.fragment or parts.username or parts.password:
        return None
    return value


def _describe(person: dict) -> str:
    """`early_riser (Early riser)`, with the link from Radiate's wizard when it has one."""
    link = person.get("ha_person")
    extra = f", linked in Radiate to {link}" if link else ""
    return f"{person['id']} ({person['name']}{extra})"


class RadiateOptionsFlow(OptionsFlow):
    def __init__(self) -> None:
        self._people: list[dict] = []

    def _client(self) -> RadiateClient:
        entry = self.config_entry
        return RadiateClient(
            async_get_clientsession(self.hass), entry.data[CONF_URL], entry.data.get(CONF_TOKEN, "")
        )

    async def _forget_oil_tank(self) -> None:
        """The tank entity was cleared: drop the server's readings so its level goes
        unknown at once. What it learned (days, refills, burn rate) stays."""
        try:
            await self._client().report_oil_tank(None)
        except RadiateError as err:
            _LOGGER.debug("Radiate: could not forget the oil tank level: %s", err)

    async def _forget_oil_price(self) -> None:
        """The price entity was cleared: the server goes back to its own price. If it can't be
        told, it stops using the old one a day later."""
        try:
            await self._client().report_oil_price(None)
        except RadiateError as err:
            _LOGGER.warning("Radiate: could not clear the oil price: %s", err)

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            url = public_url(user_input.get(CONF_PUBLIC_URL))
            if user_input.get(CONF_PUBLIC_URL) and url is None:
                errors[CONF_PUBLIC_URL] = "invalid_public_url"
            elif user_input.get(CONF_PANEL) and url is None:
                errors[CONF_PUBLIC_URL] = "public_url_needed"
            else:
                return await self._save(user_input, url)
        else:
            try:
                house = await self._client().house()
            except RadiateConnectionError, RadiateAuthError:
                return self.async_abort(reason="cannot_connect")
            self._people = house.get("people") or []
        return self._form(user_input, errors)

    async def _save(self, user_input: dict[str, Any], url: str | None) -> ConfigFlowResult:
        chosen = {p["id"]: user_input.get(p["id"]) for p in self._people}
        options = {
            **self.config_entry.options,
            CONF_PEOPLE: {k: v for k, v in chosen.items() if v},
        }
        for key in (CONF_OUTDOOR, CONF_OIL_TANK, CONF_OIL_PRICE):
            options.pop(key, None)
            if user_input.get(key):
                options[key] = user_input[key]
        for key, value in ((CONF_PUBLIC_URL, url), (CONF_PANEL, user_input.get(CONF_PANEL))):
            options.pop(key, None)
            if value:
                options[key] = value
        if self.config_entry.options.get(CONF_OIL_TANK) and not options.get(CONF_OIL_TANK):
            await self._forget_oil_tank()
        if self.config_entry.options.get(CONF_OIL_PRICE) and not options.get(CONF_OIL_PRICE):
            await self._forget_oil_price()
        return self.async_create_entry(data=options)

    def _form(self, user_input: dict[str, Any] | None, errors: dict[str, str]) -> ConfigFlowResult:
        entry = self.config_entry
        # On a second try, keep what was entered; otherwise show what is saved.
        shown = user_input if user_input is not None else entry.options
        current = (entry.options.get(CONF_PEOPLE) or {}) if user_input is None else user_input
        selector = EntitySelector(EntitySelectorConfig(domain="person"))
        fields: dict[Any, Any] = {
            vol.Optional(p["id"], description={"suggested_value": current.get(p["id"])}): selector
            for p in self._people
        }
        for key, field_selector in (
            (CONF_OUTDOOR, OUTDOOR_SELECTOR),
            (CONF_OIL_TANK, OIL_TANK_SELECTOR),
            (CONF_OIL_PRICE, OIL_PRICE_SELECTOR),
            (CONF_PUBLIC_URL, TextSelector(TextSelectorConfig(type=TextSelectorType.URL))),
            (CONF_PANEL, BooleanSelector()),
        ):
            fields[vol.Optional(key, description={"suggested_value": shown.get(key)})] = (
                field_selector
            )
        names = ", ".join(_describe(p) for p in self._people) or "none yet"
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(fields),
            description_placeholders={"people": names},
            errors=errors,
        )
