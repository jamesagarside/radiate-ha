"""Home Assistant's long-term statistics for the daily sensors, against the server's totals.

Each test plays what the server counted, with restarts and outages, lets the recorder
compile every five minutes of it, and checks that the sum equals what the server counted.
"""

import copy
import logging
from datetime import date, datetime, timedelta

import pytest
from freezegun import freeze_time
from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.statistics import statistics_during_period
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import UpdateFailed
from homeassistant.util import dt as dt_util
from pytest_homeassistant.components.recorder.common import (
    async_wait_recording_done,
    do_adhoc_statistics,
)

from custom_components.radiate.sensor import RadiateDailySensor

from .conftest import mock_server, setup_integration

# Each daily sensor, and where the server reports it in `accounting.today` or `oil.today`.
DAILY = {
    "sensor.radiate_burner_hours_today": ("burner_hours",),
    "sensor.radiate_starts_today": ("starts",),
    "sensor.radiate_oil_used_today": ("litres",),
    "sensor.radiate_heat_delivered_today": ("kwh",),
    "sensor.radiate_total_oil_used_today_estimate": ("litres_total",),
    "sensor.radiate_hot_water_burner_hours_today_measured": ("burner", "store_hours"),
    "sensor.radiate_hot_water_oil_used_today_estimate": ("burner", "store_litres"),
    "sensor.radiate_burner_starts_today_measured": ("burner", "starts"),
    "sensor.radiate_relay_unread_today": ("relay_unread_s",),
    "sensor.radiate_range_cooker_cost_today_estimate": (
        "oil",
        "appliances",
        "range_cooker",
        "cost",
    ),
    "sensor.radiate_range_cooker_heat_today_estimate": ("oil", "appliances", "range_cooker", "kwh"),
    "sensor.radiate_boiler_cost_today_estimate": ("oil", "boiler", "cost"),
    "sensor.radiate_oil_cost_today_estimate": ("oil", "tank", "cost"),
}
OIL = "sensor.radiate_oil_used_today"
MONDAY = date(2026, 12, 14)
TUESDAY = date(2026, 12, 15)
WEDNESDAY = date(2026, 12, 16)


class House:
    """Plays the server's figures to the integration and keeps the clock."""

    def __init__(self, hass, aioclient_mock, house, state, clock) -> None:
        self.hass, self.mock, self.house, self.clock = hass, aioclient_mock, house, clock
        self.template = state
        self.entry = None
        self.start: datetime | None = None

    def state(self, day: date, value: float, closed: tuple[date, float] | None) -> dict:
        """The server's state with every daily total at `value`. Minutes are sent in seconds."""
        state = copy.deepcopy(self.template)
        for name, figures in (("today", (day, value)), ("yesterday", closed)):
            if figures is None:
                state["accounting"][name] = state["oil"][name] = None
                continue
            state["oil"][name]["day"] = figures[0].toordinal()
            part = state["accounting"][name]
            part["day"] = figures[0].toordinal()
            part["burner"]["metered"] = True
            for path in DAILY.values():
                target = part
                if path[0] == "oil":
                    target, path = state["oil"][name], path[1:]
                for key in path[:-1]:
                    target = target[key]
                target[path[-1]] = figures[1] * (60 if path[-1] == "relay_unread_s" else 1)
        return state

    def move(self, day: date, clock: str) -> None:
        now = datetime.fromisoformat(f"{day}T{clock}:10").replace(
            tzinfo=dt_util.get_default_time_zone()
        )
        self.clock.move_to(dt_util.as_utc(now))
        self.start = self.start or dt_util.utcnow()

    async def reads(self, day: date, clock: str, value: float, closed=None) -> None:
        """Home Assistant polls the server. `closed`: the last finished day and its total."""
        self.move(day, clock)
        await self._poll(self.state(day, value, closed))

    async def reads_before_the_first_tick(self, day: date, clock: str) -> None:
        """A server with no saved state reports day 0 until its first tick, and nothing
        metered or closed."""
        self.move(day, clock)
        state = self.state(day, 0.0, None)
        state["accounting"]["today"]["day"] = 0
        state["accounting"]["today"]["burner"]["metered"] = False
        await self._poll(state)

    async def _poll(self, state: dict) -> None:
        if self.entry is None:
            mock_server(self.mock, self.house, state)
            self.entry = await setup_integration(self.hass, self.house)
        else:
            state["rooms_by_id"] = {r["id"]: r for r in state["rooms"]}
            self.entry.runtime_data.coordinator.async_set_updated_data(state)
        await async_wait_recording_done(self.hass)

    async def server_down(self, day: date, clock: str) -> None:
        self.move(day, clock)
        self.entry.runtime_data.coordinator.async_set_update_error(UpdateFailed("down"))
        await async_wait_recording_done(self.hass)

    async def home_assistant_stops(self, day: date, clock: str) -> None:
        self.move(day, clock)
        assert await self.hass.config_entries.async_remove(self.entry.entry_id)
        self.entry = None
        await async_wait_recording_done(self.hass)

    async def compile(self) -> None:
        """Compile every five minutes since the start, as the recorder would have."""
        at = self.start.replace(minute=0, second=0, microsecond=0)
        end = dt_util.utcnow()
        self.clock.move_to(end.replace(minute=59) + timedelta(hours=1))
        while at <= end + timedelta(hours=1):
            do_adhoc_statistics(self.hass, start=at)
            at += timedelta(minutes=5)
        await async_wait_recording_done(self.hass)

    async def sums(self, period: str) -> dict[str, list[float]]:
        rows = await get_instance(self.hass).async_add_executor_job(
            statistics_during_period,
            self.hass,
            self.start - timedelta(hours=1),
            None,
            set(DAILY),
            period,
            None,
            {"sum"},
        )
        return {k: [r["sum"] for r in v] for k, v in rows.items()}

    async def check(self, counted: float, negative: float = 0.0, only=None) -> None:
        """The sums end at `counted` in both tables. No hour falls by more than `negative`."""
        await self.compile()
        for period in ("5minute", "hour"):
            sums = await self.sums(period)
            assert set(sums) >= set(only or DAILY)
            for entity_id in only or DAILY:
                values = sums[entity_id]
                assert values[-1] == pytest.approx(counted, abs=0.011), (period, entity_id)
                falls = [a - b for a, b in zip(values, values[1:], strict=False)]
                assert max(falls, default=0.0) <= negative + 1e-6, (period, entity_id, values)


@pytest.fixture
async def server(recorder_mock, hass: HomeAssistant, aioclient_mock, house, state):
    await hass.config.async_set_time_zone("Europe/London")
    # The clock runs on from each time it is moved to, as two states written in one poll
    # are microseconds apart in real life too.
    with freeze_time("2026-12-14T06:00:00+00:00", tick=True) as clock:
        yield House(hass, aioclient_mock, house, state, clock)


@pytest.mark.parametrize("dip", [1.95, 1.2])
async def test_a_restart_dip_leaves_the_sum_equal_to_the_servers(server, dip):
    """The server comes back from a save a little older than what it last reported: a dip
    under 10% and one over, which `total_increasing` treats differently and both wrongly."""
    await server.reads(MONDAY, "08:00", 1.0)
    await server.reads(MONDAY, "09:00", 2.0)
    await server.reads(MONDAY, "09:10", dip)
    await server.reads(MONDAY, "09:50", 2.4)
    await server.reads(MONDAY, "11:00", 3.0)
    await server.check(3.0 - 1.0, negative=2.0 - dip)


async def test_an_ordinary_midnight(server):
    """What burned between the last poll of the day and midnight counts too."""
    await server.reads(MONDAY, "22:00", 9.0)
    await server.reads(MONDAY, "23:59", 10.0)
    await server.reads(TUESDAY, "00:00", 0.1, closed=(MONDAY, 10.2))
    await server.reads(TUESDAY, "01:00", 0.6, closed=(MONDAY, 10.2))
    await server.check(10.2 - 9.0 + 0.6)


async def test_a_server_outage_across_midnight(server):
    await server.reads(MONDAY, "22:00", 9.0)
    await server.reads(MONDAY, "23:00", 10.0)
    await server.server_down(MONDAY, "23:01")
    await server.reads(TUESDAY, "01:00", 0.3, closed=(MONDAY, 10.5))
    await server.reads(TUESDAY, "02:00", 0.8, closed=(MONDAY, 10.5))
    await server.check(10.5 - 9.0 + 0.8)


@pytest.mark.parametrize("server_down_first", [False, True])
async def test_home_assistant_down_across_midnight(server, server_down_first):
    await server.reads(MONDAY, "22:00", 9.0)
    await server.reads(MONDAY, "23:00", 10.0)
    if server_down_first:  # the last state recorded is then unavailable
        await server.server_down(MONDAY, "23:01")
    await server.home_assistant_stops(MONDAY, "23:02")
    await server.reads(TUESDAY, "01:00", 0.3, closed=(MONDAY, 10.5))
    await server.reads(TUESDAY, "02:00", 0.8, closed=(MONDAY, 10.5))
    await server.check(10.5 - 9.0 + 0.8)


async def test_a_restart_after_midnight_counts_yesterday_once(server):
    await server.reads(MONDAY, "23:00", 10.0)
    await server.reads(TUESDAY, "00:05", 0.1, closed=(MONDAY, 10.5))
    await server.home_assistant_stops(TUESDAY, "00:06")
    await server.reads(TUESDAY, "00:10", 0.2, closed=(MONDAY, 10.5))
    await server.check(10.5 - 10.0 + 0.2)


async def test_an_outage_over_two_midnights_counts_the_day_between(server):
    """Only the rest of the first day is lost: the server reports one closed day."""
    await server.reads(MONDAY, "23:00", 10.0)
    await server.server_down(MONDAY, "23:01")
    await server.reads(WEDNESDAY, "01:00", 0.3, closed=(TUESDAY, 8.0))
    await server.check(8.0 + 0.3)


def errors(caplog) -> list[str]:
    records = caplog.get_records("setup") + caplog.get_records("call")
    return [r.getMessage() for r in records if r.levelno >= logging.ERROR]


async def test_set_up_before_the_servers_first_tick(server, caplog):
    await server.reads_before_the_first_tick(MONDAY, "08:00")
    early = server.hass.states.get(OIL)
    assert early.state == "unknown" and "last_reset" not in early.attributes
    await server.reads(MONDAY, "08:01", 1.0)
    for entity_id in DAILY:  # the metered ones too, which the server only now reports
        state = server.hass.states.get(entity_id)
        assert float(state.state) == 1.0, entity_id
        assert state.attributes["last_reset"] == "2026-12-14T00:00:00+00:00", entity_id
    await server.reads(MONDAY, "09:00", 2.0)
    await server.check(2.0 - 1.0)
    assert errors(caplog) == []


async def test_no_day_on_a_later_poll(server, caplog):
    """Nothing is counted or lost, on the same day or across midnight."""
    await server.reads(MONDAY, "09:00", 9.0)
    await server.reads_before_the_first_tick(MONDAY, "09:10")
    assert server.hass.states.get(OIL).state == "unknown"
    await server.reads(MONDAY, "09:11", 10.0)
    await server.reads_before_the_first_tick(TUESDAY, "00:05")
    await server.reads(TUESDAY, "00:06", 0.1, closed=(MONDAY, 10.5))
    await server.reads(TUESDAY, "01:00", 0.6, closed=(MONDAY, 10.5))
    await server.check(10.5 - 9.0 + 0.6)
    assert errors(caplog) == []


async def test_a_refresh_while_looking_up_the_last_figure(server, monkeypatch):
    """Set up just before midnight, with the first reading after it arriving during the
    look-up: yesterday still counts once."""
    await server.reads(MONDAY, "23:00", 10.0)
    await server.home_assistant_stops(MONDAY, "23:01")
    look_up = RadiateDailySensor._last_recorded

    async def slow_look_up(self):
        found = await look_up(self)
        state = server.state(TUESDAY, 0.1, (MONDAY, 10.5))
        state["rooms_by_id"] = {r["id"]: r for r in state["rooms"]}
        self.coordinator.async_set_updated_data(state)
        return found

    monkeypatch.setattr(RadiateDailySensor, "_last_recorded", slow_look_up)
    await server.reads(MONDAY, "23:59", 10.2)
    await server.reads(TUESDAY, "00:10", 0.2, closed=(MONDAY, 10.5))
    await server.check(10.5 - 10.0 + 0.2)


def recorded_by_1_2(server, day: date, clock: str, value: float) -> None:
    """The state 1.2.0 wrote: `total_increasing`, with no `last_reset`."""
    server.move(day, clock)
    server.hass.states.async_set(
        OIL,
        str(value),
        {"state_class": "total_increasing", "device_class": "volume", "unit_of_measurement": "L"},
        force_update=True,
    )


async def test_the_day_of_the_upgrade_counts_once(server):
    """`last_reset` appearing partway through a day would add that day's total again."""
    recorded_by_1_2(server, MONDAY, "08:00", 1.0)
    await async_wait_recording_done(server.hass)
    recorded_by_1_2(server, MONDAY, "09:00", 5.0)
    await async_wait_recording_done(server.hass)
    server.hass.states.async_remove(OIL)
    await server.reads(MONDAY, "09:05", 5.1)
    assert "last_reset" not in server.hass.states.get(OIL).attributes
    await server.home_assistant_stops(MONDAY, "10:00")
    await server.reads(MONDAY, "10:05", 6.0)  # a second restart the same day
    await server.reads(TUESDAY, "00:00", 0.1, closed=(MONDAY, 9.0))
    assert server.hass.states.get(OIL).attributes["last_reset"] == "2026-12-15T00:00:00+00:00"
    await server.check(9.0 - 1.0 + 0.1, only=[OIL])


async def test_an_upgrade_across_midnight(server):
    recorded_by_1_2(server, MONDAY, "08:00", 1.0)
    await async_wait_recording_done(server.hass)
    recorded_by_1_2(server, MONDAY, "23:30", 5.0)
    await async_wait_recording_done(server.hass)
    server.hass.states.async_remove(OIL)
    await server.reads(TUESDAY, "00:30", 0.4, closed=(MONDAY, 5.5))
    await server.check(5.5 - 1.0 + 0.4, only=[OIL])


async def test_the_month_starts_again_on_the_1st(server):
    """A month's cost can go down a little, and starts again on the 1st."""
    entity_id = "sensor.radiate_oil_cost_this_month_estimate"

    async def reads(day: date, clock: str, cost: float) -> None:
        for period in ("today", "yesterday"):
            server.template["oil"][period]["day"] = day.toordinal()
        server.template["oil"]["month"]["from"] = day.replace(day=1).isoformat()
        server.template["oil"]["month"]["tank"]["cost"] = cost
        await server.reads(day, clock, 1.0)

    last, first = date(2026, 12, 31), date(2027, 1, 1)
    await reads(last, "22:00", 250.0)
    await reads(last, "22:30", 249.5)
    await reads(last, "23:59", 251.0)
    await reads(first, "00:00", 0.1)
    await server.home_assistant_stops(first, "00:10")
    await reads(first, "01:00", 0.6)
    state = server.hass.states.get(entity_id)
    assert state.attributes["last_reset"] == "2027-01-01T00:00:00+00:00"
    await server.compile()
    rows = await get_instance(server.hass).async_add_executor_job(
        statistics_during_period,
        server.hass,
        server.start - timedelta(hours=1),
        None,
        {entity_id},
        "5minute",
        None,
        {"sum"},
    )
    assert rows[entity_id][-1]["sum"] == pytest.approx(251.0 - 250.0 + 0.6)
