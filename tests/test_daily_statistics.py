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
        self.played: set[datetime] = set()  # when each day with something recorded began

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
        self.played.add(dt_util.as_utc(dt_util.start_of_local_day(day)))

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
        """Compile every five minutes since the start, as the recorder would have. Not those of
        days with nothing recorded, which would only take time."""
        at = self.start.replace(minute=0, second=0, microsecond=0)
        end = dt_util.utcnow()
        self.clock.move_to(end.replace(minute=59) + timedelta(hours=1))
        while at <= end + timedelta(hours=1):
            if any(timedelta(0) <= at - day < timedelta(hours=25) for day in self.played):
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


MONTH = "sensor.radiate_oil_cost_this_month_estimate"
LAST = date(2026, 12, 31)
FIRST = date(2027, 1, 1)


class Month:
    """Plays a month's cost, with the closed month before it once there is one."""

    def __init__(self, server) -> None:
        self.server, self.oil = server, server.template["oil"]

    async def reads(
        self,
        day: date,
        clock: str,
        cost: float,
        closed: float | None = None,
        at: date | None = None,
        last: object = None,
        **month,
    ) -> None:
        """The server counts `cost` on `day`, or it says it is `day` when it is `at`. `last`
        is what it sends for the last month in place of a good one with the cost `closed`."""
        for period in ("today", "yesterday"):
            self.oil[period]["day"] = day.toordinal()
        self.oil["month"].update({"from": day.replace(day=1).isoformat(), **month})
        self.oil["month"]["tank"]["cost"] = cost
        self.oil["last_month"] = last
        if closed is not None:
            before = (day.replace(day=1) - timedelta(days=1)).replace(day=1)
            last = copy.deepcopy({**self.oil["month"], "from": before.isoformat()})
            last["tank"]["cost"] = closed
            self.oil["last_month"] = last
        self.server.move(at or day, clock)
        await self.server._poll(self.server.state(day, 1.0, None))

    async def sum(self) -> float:
        await self.server.compile()
        rows = await get_instance(self.server.hass).async_add_executor_job(
            statistics_during_period,
            self.server.hass,
            self.server.start - timedelta(hours=1),
            None,
            {MONTH},
            "5minute",
            None,
            {"sum"},
        )
        return rows[MONTH][-1]["sum"]


async def test_the_month_starts_again_on_the_1st(server):
    """A month's cost can go down a little. What the server added at the last close counts,
    once, over a restart too."""
    month = Month(server)
    await month.reads(LAST, "22:00", 250.0)
    await month.reads(LAST, "22:30", 249.5)
    await month.reads(LAST, "23:59", 251.0)
    await month.reads(FIRST, "00:00", 0.1, closed=254.4)
    await server.home_assistant_stops(FIRST, "00:10")
    await month.reads(FIRST, "01:00", 0.6, closed=254.4)
    state = server.hass.states.get(MONTH)
    assert state.attributes["last_reset"] == "2027-01-01T00:00:00+00:00"
    assert await month.sum() == pytest.approx(254.4 - 250.0 + 0.6)


@pytest.mark.parametrize("home_assistant_too", [False, True])
async def test_a_month_that_ends_in_an_outage(server, home_assistant_too):
    month = Month(server)
    await month.reads(LAST, "22:00", 250.0)
    await server.server_down(LAST, "22:30")
    if home_assistant_too:
        await server.home_assistant_stops(LAST, "22:40")
    await month.reads(date(2027, 1, 3), "09:00", 12.0, closed=255.0)
    await month.reads(date(2027, 1, 3), "10:00", 12.5, closed=255.0)
    assert await month.sum() == pytest.approx(255.0 - 250.0 + 12.5)


async def test_a_gain_just_before_an_outage_at_the_end_of_the_month(server):
    """The gain and the outage fall in the same five minutes, which statistics leave out.
    The closing total has it."""
    month = Month(server)
    await month.reads(LAST, "23:00", 250.0)
    await month.reads(LAST, "23:56", 250.7)
    await server.server_down(LAST, "23:58")
    await month.reads(FIRST, "00:20", 0.4, closed=251.0)
    await month.reads(FIRST, "01:00", 0.5, closed=251.0)
    assert await month.sum() == pytest.approx(251.0 - 250.0 + 0.5)


async def test_a_gain_just_before_an_outage_during_the_month(server):
    month = Month(server)
    await month.reads(MONDAY, "09:00", 100.0)
    await month.reads(MONDAY, "09:56", 100.7)
    await server.server_down(MONDAY, "09:58")
    await month.reads(MONDAY, "10:20", 100.9)
    assert await month.sum() == pytest.approx(0.9)


async def test_a_server_without_the_last_month_loses_only_the_end(server):
    month = Month(server)
    await month.reads(LAST, "22:00", 250.0)
    await month.reads(LAST, "23:59", 251.0)
    await month.reads(FIRST, "00:00", 0.1)
    await month.reads(FIRST, "01:00", 0.6)
    assert await month.sum() == pytest.approx(251.0 - 250.0 + 0.6)


async def test_totals_in_another_currency_are_not_mixed(server):
    """The closed day and month were in pounds, and the price is now in euros."""
    month = Month(server)
    await month.reads(LAST, "23:00", 250.0)
    server.template["oil"]["price"]["currency"] = "EUR"
    seen = []
    server.hass.bus.async_listen("state_changed", lambda e: seen.append(e.data))
    await month.reads(FIRST, "00:00", 0.1, closed=254.4, currency="GBP")
    costs = [e["new_state"] for e in seen if e["entity_id"] == MONTH]
    assert [s.state for s in costs] == ["0.1"]
    assert costs[0].attributes["unit_of_measurement"] == "EUR"


async def test_a_months_cost_starts_again_when_the_currency_changes(server):
    month = Month(server)
    await month.reads(MONDAY, "09:00", 100.0)
    await month.reads(MONDAY, "10:00", 3.0, cost_from="2026-12-14")
    state = server.hass.states.get(MONTH)
    assert state.attributes["last_reset"] == "2026-12-14T00:00:00+00:00"
    assert await month.sum() == pytest.approx(3.0)


async def test_an_outage_of_more_than_a_month_keeps_the_last_closed_month(server):
    """Home Assistant is off from 30 November to 5 January. The server has December's total.
    What was used on 30 November after the last reading is lost."""
    month = Month(server)
    november, january = date(2026, 11, 30), date(2027, 1, 5)
    await month.reads(november, "22:00", 100.0)
    await month.reads(november, "23:00", 101.0)
    await server.home_assistant_stops(november, "23:01")
    await month.reads(january, "09:00", 20.0, closed=250.0)
    await month.reads(january, "10:00", 21.0, closed=250.0)
    assert await month.sum() == pytest.approx(1.0 + 250.0 + 21.0)


@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize("home_assistant_too", [False, True])
async def test_a_clock_set_back_over_the_end_of_a_month_adds_no_month_twice(
    server, home_assistant_too, restart
):
    """The server's clock goes back to December for an hour, with Home Assistant's or not."""
    month = Month(server)
    await month.reads(FIRST, "09:00", 5.0, closed=250.0)
    await month.reads(FIRST, "10:00", 5.5, closed=250.0)
    if restart:
        await server.home_assistant_stops(FIRST, "10:01")
    for clock, cost in (("10:30", 249.0), ("11:00", 249.5)):
        if home_assistant_too:
            await month.reads(LAST, clock, cost)
        else:
            await month.reads(LAST, clock, cost, at=FIRST)
        assert server.hass.states.get(MONTH).state == "unknown"
    await month.reads(FIRST, "12:00", 6.0, closed=250.0)
    await month.reads(FIRST, "13:00", 6.5, closed=250.0)
    assert server.hass.states.get(MONTH).state == "6.5"
    assert await month.sum() == pytest.approx(6.5 - 5.0)


async def test_a_day_the_server_goes_back_to_is_not_added_twice(server):
    await server.reads(TUESDAY, "09:00", 1.0, closed=(MONDAY, 10.0))
    await server.reads(MONDAY, "23:00", 9.8)
    assert server.hass.states.get(OIL).state == "unknown"
    await server.reads(TUESDAY, "10:00", 1.4, closed=(MONDAY, 10.0))
    await server.check(1.4 - 1.0)


async def test_a_server_clock_far_ahead_is_not_followed(server):
    """It would hold every month until then back, or add this one again."""
    month = Month(server)
    await month.reads(MONDAY, "09:00", 100.0)
    await month.reads(date(2030, 5, 1), "09:30", 0.0, at=MONDAY, closed=100.0)
    assert server.hass.states.get(MONTH).state == "unknown"
    await month.reads(MONDAY, "10:00", 100.6)
    assert await month.sum() == pytest.approx(0.6)


async def test_a_month_recorded_by_a_clock_far_ahead_holds_nothing_back(server):
    month = Month(server)
    await month.reads(date(2026, 12, 14), "09:00", 100.0)
    await month.reads(date(2026, 8, 3), "10:00", 40.0)
    assert server.hass.states.get(MONTH).state == "40.0"


@pytest.mark.parametrize(
    "last",
    [
        "December", ["x"], 7, {"from": 5}, {"from": "2026-13-45"}, {"from": "2026-12-01"},
        {"from": "2026-12-01", "tank": "x", "boiler": {"cost": 1.0, "heating": "x"}, "appliances": []},
        {"from": "2026-12-01", "tank": {"cost": "x"}, "boiler": {"cost": None}},
        {"from": "2026-12-01", "cost_from": 12, "tank": {"cost": 9.0}},
        {"from": "2026-12-01", "currency": {}, "tank": {"cost": 9.0}},
    ],
)  # fmt: skip
async def test_a_last_month_that_cannot_be_read_is_left_out(server, last, caplog):
    """And nothing raises, in this sensor or the other cost ones."""
    month = Month(server)
    await month.reads(LAST, "23:00", 250.0)
    seen = []
    server.hass.bus.async_listen("state_changed", lambda e: seen.append(e.data))
    await month.reads(FIRST, "00:00", 0.1, last=last)
    assert [e["new_state"].state for e in seen if e["entity_id"] == MONTH] == ["0.1"]
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


@pytest.mark.parametrize("cost_from", [12, "2026-02-31", "soon", {}])
async def test_a_first_day_that_cannot_be_read_gives_no_figure(server, cost_from, caplog):
    month = Month(server)
    await month.reads(MONDAY, "09:00", 100.0)
    await month.reads(MONDAY, "10:00", 101.0, cost_from=cost_from)
    assert server.hass.states.get(MONTH).state == "unknown"
    await month.reads(MONDAY, "11:00", 102.0, cost_from=None)
    assert server.hass.states.get(MONTH).state == "102.0"
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
