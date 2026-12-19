"""Preview oil statistics scaled by the burn rate Radiate learned from the tank level.

Radiate counts litres as burner hours times the boiler's nozzle rating. The service
`radiate.recalculate_oil_statistics` shows what the long-term statistics (the hourly sums
the Energy dashboard and statistics cards read) of the entities it is given would come to
if they were multiplied by learned rate / nozzle rating, or by a factor given by hand.

It is a dry run only: it returns the totals before and after and writes nothing. `apply`
is refused (`APPLY_REFUSED` says why). `start` limits it to the hours from then on. Only
statistics with a sum (`total` or `total_increasing` entities) are worked out. The factor
comes from Radiate only once its burn rate is `learned`; `factor` overrides it, within
0.2 to 5.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError

FACTOR_MIN = 0.2
FACTOR_MAX = 5.0
APPLY_REFUSED = (
    "Nothing was changed, because applying isn't supported. One factor can't correct "
    "recorded oil while another appliance may draw from the same tank, and Home Assistant "
    "keeps its own running sum, so importing scaled hours would leave a jump where new "
    "hours join them. Run it without apply to see the totals"
)
EPOCH = datetime(2000, 1, 1, tzinfo=UTC)


def learned_factor(state: dict) -> float | None:
    """Learned rate / nozzle rating, or None until Radiate has learned a rate."""
    rate = (state.get("oil_tank") or {}).get("burn_rate") or {}
    if rate.get("status") != "learned":
        return None
    return rate.get("ratio")


def scale_rows(rows: list[dict], factor: float, start_ts: float | None) -> list[dict]:
    """The rows with `sum` and `state` scaled from `start_ts` on (all rows when None).

    Sums are cumulative, so a row's new sum is the sum before `start_ts` plus its
    scaled growth since then; hours before `start_ts` are not returned.
    """
    base = 0.0
    out = []
    for row in rows:
        if start_ts is not None and row["start"] < start_ts:
            base = row.get("sum") or 0.0
            continue
        new = dict(row)
        if row.get("sum") is not None:
            new["sum"] = base + (row["sum"] - base) * factor
        if row.get("state") is not None:
            new["state"] = row["state"] * factor
        out.append(new)
    return out


async def recalculate(
    hass: HomeAssistant,
    state: dict,
    entity_ids: list[str],
    *,
    factor: float | None = None,
    start: datetime | None = None,
) -> dict[str, Any]:
    """What the statistics of `entity_ids` would come to; see the module docstring."""
    from homeassistant.components.recorder import get_instance
    from homeassistant.components.recorder.statistics import (
        get_metadata,
        statistics_during_period,
    )

    if factor is None:
        factor = learned_factor(state)
        if factor is None:
            raise HomeAssistantError(
                "Radiate hasn't learned the burn rate from the tank level yet, so there "
                "is no corrected rate to recalculate with"
            )
    if not FACTOR_MIN <= factor <= FACTOR_MAX:
        raise HomeAssistantError(f"factor must be between {FACTOR_MIN} and {FACTOR_MAX}")

    recorder = get_instance(hass)
    ids = set(entity_ids)
    metadata = await recorder.async_add_executor_job(lambda: get_metadata(hass, statistic_ids=ids))
    stats = await recorder.async_add_executor_job(
        statistics_during_period,
        hass,
        EPOCH,
        None,
        ids,
        "hour",
        None,
        {"state", "sum", "last_reset", "mean", "min", "max"},
    )
    start_ts = start.timestamp() if start is not None else None
    result: dict[str, Any] = {"factor": round(factor, 4), "applied": False, "entities": {}}
    for entity_id in entity_ids:
        meta = (metadata.get(entity_id) or (None, None))[1]
        rows = [dict(r) for r in stats.get(entity_id, [])]
        if meta is None or not rows:
            result["entities"][entity_id] = {"skipped": "no statistics"}
            continue
        if not meta.get("has_sum"):
            result["entities"][entity_id] = {"skipped": "no sum: not a total"}
            continue
        scaled = scale_rows(rows, factor, start_ts)
        result["entities"][entity_id] = {
            "hours": len(scaled),
            "sum_before": round(rows[-1].get("sum") or 0.0, 3),
            "sum_after": round(scaled[-1].get("sum") or 0.0, 3)
            if scaled
            else round(rows[-1].get("sum") or 0.0, 3),
            "unit": meta.get("unit_of_measurement"),
        }
    return result


async def handle_service(hass: HomeAssistant, call: ServiceCall, state: dict) -> dict:
    if call.data.get("apply", False):
        raise HomeAssistantError(APPLY_REFUSED)
    return await recalculate(
        hass,
        state,
        list(call.data["entity_id"]),
        factor=call.data.get("factor"),
        start=call.data.get("start"),
    )
