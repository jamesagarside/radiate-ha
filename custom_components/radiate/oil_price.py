"""Oil price: report a Home Assistant entity's price of a litre to the server.

The entity is picked in the options flow (none by default): an `input_number`, `number` or
`sensor` whose state is the price of one litre in Home Assistant's currency. It is posted to
`POST /api/v1/oil-price` when it changes and every 15 minutes, so a server that has lost it
gets it again. `unknown`, `unavailable`, zero and non-numeric values are not sent.

The server prices the oil; nothing here does. Clearing the option sends `null`, which goes
back to the price in Radiate's settings (options_flow.py).
"""

from __future__ import annotations

import logging
import math
from datetime import datetime, timedelta

from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, State
from homeassistant.core import callback as ha_callback
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_time_interval,
)

from .api import RadiateError
from .const import CONF_OIL_PRICE, PRESENCE_HEARTBEAT_MIN

_LOGGER = logging.getLogger(__name__)


def oil_price(state: State | None) -> float | None:
    """The price of a litre, or None when the entity has no usable one."""
    if state is None or state.state in (STATE_UNKNOWN, STATE_UNAVAILABLE):
        return None
    try:
        value = float(state.state)
    except ValueError:
        return None
    return value if math.isfinite(value) and value > 0 else None


async def async_setup_oil_price(hass: HomeAssistant, entry) -> None:
    """Report the chosen price entity now, when it changes and on the heartbeat."""
    data = entry.runtime_data
    entity_id: str | None = entry.options.get(CONF_OIL_PRICE)
    if not entity_id:
        return

    warned = False

    async def report(state: State | None) -> None:
        nonlocal warned
        value = oil_price(state)
        if value is None:
            return
        try:
            await data.client.report_oil_price(value, hass.config.currency, entity_id)
        except RadiateError as err:
            # Warn once: the heartbeat tries again in 15 minutes.
            if not warned:
                _LOGGER.warning("Radiate: could not report the oil price: %s", err)
                warned = True
            return
        warned = False

    await report(hass.states.get(entity_id))

    @ha_callback
    def changed(event: Event[EventStateChangedData]) -> None:
        if oil_price(event.data["new_state"]) is not None:
            entry.async_create_task(hass, report(event.data["new_state"]))

    entry.async_on_unload(async_track_state_change_event(hass, [entity_id], changed))

    async def heartbeat(now: datetime) -> None:
        await report(hass.states.get(entity_id))

    entry.async_on_unload(
        async_track_time_interval(hass, heartbeat, timedelta(minutes=PRESENCE_HEARTBEAT_MIN))
    )
