"""Oil tank level: report a Home Assistant entity's litres to the server.

The entity is picked in the options flow (none by default): a `sensor` with device class
volume storage or volume, such as a tank sender's litres. Its state is converted to
litres and posted to `POST /api/v1/oil-tank` when it changes and every 15 minutes (the
heartbeat), with `measured_at` from the entity's `last_reported`, so a sender that
reports the same level again still counts as a new reading. `unknown`, `unavailable`
and non-numeric values are not sent.

The server keeps the readings, takes their median as the level, spots refills and
learns the burn rate; nothing here makes those decisions. Only live states are sent:
the entity's history is never read, so there is no tank history from before it was
picked.
"""

from __future__ import annotations

import logging
import math
from datetime import datetime, timedelta

from homeassistant.const import (
    ATTR_UNIT_OF_MEASUREMENT,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    UnitOfVolume,
)
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, State
from homeassistant.core import callback as ha_callback
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_time_interval,
)
from homeassistant.util.unit_conversion import VolumeConverter

from .api import RadiateError
from .const import CONF_OIL_TANK, PRESENCE_HEARTBEAT_MIN

_LOGGER = logging.getLogger(__name__)

UNITS = {u.value for u in UnitOfVolume}


def tank_litres(state: State | None) -> float | None:
    """The entity's level in litres, or None when it has no usable one."""
    if state is None or state.state in (STATE_UNKNOWN, STATE_UNAVAILABLE):
        return None
    try:
        value = float(state.state)
    except TypeError, ValueError:
        return None
    if not math.isfinite(value) or value < 0:
        return None
    unit = state.attributes.get(ATTR_UNIT_OF_MEASUREMENT)
    if unit in UNITS and unit != UnitOfVolume.LITERS:
        value = VolumeConverter.convert(value, unit, UnitOfVolume.LITERS)
    return round(value, 1)


async def async_setup_oil_tank(hass: HomeAssistant, entry) -> None:
    """Report the chosen tank entity now, when it changes and on the heartbeat."""
    data = entry.runtime_data
    entity_id: str | None = entry.options.get(CONF_OIL_TANK)

    if not entity_id:
        return  # clearing the option drops the server's readings: see options_flow.py

    warned = False

    async def report(state: State | None) -> None:
        nonlocal warned
        value = tank_litres(state)
        if value is None:
            return
        try:
            await data.client.report_oil_tank(value, state.last_reported.isoformat(), entity_id)
        except RadiateError as err:
            # Warn once: the heartbeat tries again in 15 minutes.
            if not warned:
                _LOGGER.warning("Radiate: could not report the oil tank level: %s", err)
                warned = True
            return
        warned = False

    await report(hass.states.get(entity_id))

    @ha_callback
    def changed(event: Event[EventStateChangedData]) -> None:
        if tank_litres(event.data["new_state"]) is None:
            return
        entry.async_create_task(hass, report(event.data["new_state"]))

    entry.async_on_unload(async_track_state_change_event(hass, [entity_id], changed))

    async def heartbeat(_now: datetime) -> None:
        await report(hass.states.get(entity_id))

    entry.async_on_unload(
        async_track_time_interval(hass, heartbeat, timedelta(minutes=PRESENCE_HEARTBEAT_MIN))
    )
