"""Previewing oil statistics at the learned burn rate (`oil_statistics.py`)."""

import copy
from datetime import UTC, datetime, timedelta

import pytest
import voluptuous as vol
from homeassistant.components.recorder.models import StatisticMeanType
from homeassistant.components.recorder.statistics import (
    async_import_statistics,
    statistics_during_period,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant.components.recorder.common import async_wait_recording_done

from custom_components.radiate.const import DOMAIN
from custom_components.radiate.oil_statistics import scale_rows

from .conftest import mock_server, setup_integration

OIL = "sensor.radiate_oil_used_today"
START = datetime(2026, 11, 23, 0, tzinfo=UTC)


def test_scale_rows_keeps_sums_continuous():
    rows = [
        {"start": 0.0, "sum": 10.0, "state": 1.0},
        {"start": 3600.0, "sum": 12.0, "state": 3.0},
        {"start": 7200.0, "sum": 16.0, "state": 7.0},
    ]
    assert scale_rows(rows, 0.5, None) == [
        {"start": 0.0, "sum": 5.0, "state": 0.5},
        {"start": 3600.0, "sum": 6.0, "state": 1.5},
        {"start": 7200.0, "sum": 8.0, "state": 3.5},
    ]
    # From the second hour on: the first stays, the rest grow by half as much.
    assert scale_rows(rows, 0.5, 3600.0) == [
        {"start": 3600.0, "sum": 11.0, "state": 1.5},
        {"start": 7200.0, "sum": 13.0, "state": 3.5},
    ]


def learned(state: dict, ratio: float = 1.25) -> dict:
    state = copy.deepcopy(state)
    state["oil_tank"]["burn_rate"].update(status="learned", litres_per_hour=0.75, ratio=ratio)
    return state


async def seed(hass: HomeAssistant) -> None:
    """Three hours of oil used: 1, 2 and 4 L cumulative."""
    metadata = {
        "mean_type": StatisticMeanType.NONE,
        "has_sum": True,
        "name": "Radiate Oil used today",
        "source": "recorder",
        "statistic_id": OIL,
        "unit_class": "volume",
        "unit_of_measurement": "L",
    }
    rows = [
        {"start": START + timedelta(hours=i), "state": s, "sum": s}
        for i, s in enumerate((1.0, 2.0, 4.0))
    ]
    async_import_statistics(hass, metadata, rows)
    await async_wait_recording_done(hass)


async def sums(hass: HomeAssistant) -> list[float]:
    from homeassistant.components.recorder import get_instance

    stats = await get_instance(hass).async_add_executor_job(
        statistics_during_period, hass, START, None, {OIL}, "hour", None, {"sum"}
    )
    return [round(r["sum"], 3) for r in stats[OIL]]


async def call(hass: HomeAssistant, **data) -> dict:
    return await hass.services.async_call(
        DOMAIN,
        "recalculate_oil_statistics",
        {"entity_id": [OIL], **data},
        blocking=True,
        return_response=True,
    )


async def test_dry_run_changes_nothing(
    recorder_mock, hass: HomeAssistant, aioclient_mock, house, state
):
    mock_server(aioclient_mock, house, learned(state))
    await setup_integration(hass, house)
    await seed(hass)
    result = await call(hass)
    assert result["factor"] == 1.25 and result["applied"] is False
    assert result["entities"][OIL] == {
        "hours": 3,
        "sum_before": 4.0,
        "sum_after": 5.0,
        "unit": "L",
    }
    assert await sums(hass) == [1.0, 2.0, 4.0]


async def test_apply_is_refused_and_changes_nothing(
    recorder_mock, hass: HomeAssistant, aioclient_mock, house, state
):
    mock_server(aioclient_mock, house, learned(state))
    await setup_integration(hass, house)
    await seed(hass)
    with pytest.raises(HomeAssistantError, match="another appliance may draw from the same tank"):
        await call(hass, apply=True)
    with pytest.raises(HomeAssistantError, match="keeps its own running sum"):
        await call(hass, apply=True, factor=0.8)
    await async_wait_recording_done(hass)
    assert await sums(hass) == [1.0, 2.0, 4.0]


async def test_entities_have_to_be_named(hass: HomeAssistant, radiate_api, house):
    await setup_integration(hass, house)
    with pytest.raises(vol.Invalid, match="entity_id"):
        await hass.services.async_call(
            DOMAIN, "recalculate_oil_statistics", {}, blocking=True, return_response=True
        )


async def test_refused_until_the_rate_is_learned(
    recorder_mock, hass: HomeAssistant, radiate_api, house
):
    await setup_integration(hass, house)
    await seed(hass)
    with pytest.raises(HomeAssistantError, match="hasn't learned the burn rate"):
        await call(hass)
    # A factor given by hand still works.
    result = await call(hass, factor=0.8)
    assert result["entities"][OIL]["sum_after"] == 3.2


async def test_an_entity_without_statistics_is_skipped(
    recorder_mock, hass: HomeAssistant, aioclient_mock, house, state
):
    mock_server(aioclient_mock, house, learned(state))
    await setup_integration(hass, house)
    result = await hass.services.async_call(
        DOMAIN,
        "recalculate_oil_statistics",
        {"entity_id": ["sensor.oil_cost_today"]},
        blocking=True,
        return_response=True,
    )
    assert result["entities"]["sensor.oil_cost_today"] == {"skipped": "no statistics"}
