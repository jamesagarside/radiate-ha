"""Recalculate oil statistics with the burn rate Radiate learned from the tank level.

Radiate counts litres as burner hours times the boiler's nozzle rating. Once it has
learned the real burn rate from the tank level (`oil_tank.burn_rate` in its state), the
litres and cost recorded so far are off by learned rate / nozzle rating. The service
`radiate.recalculate_oil_statistics` scales the long-term statistics (the hourly sums
the Energy dashboard and statistics cards read) of the entities it is given by that
factor, so their history matches the corrected rate.

- A dry run by default: it returns the totals before and after and writes nothing.
- With `apply`, it first saves each entity's statistics and metadata to a JSON file in
  `<config>/radiate/backups/`, then imports the scaled rows over the old ones.
- `start` limits it to the hours from then on; earlier hours stay as they are and the
  sums carry on from them, so totals stay continuous.
- Only statistics with a sum (`total` or `total_increasing` entities) are changed.
  Cost scales by the same factor, which is exact while the oil price stays the same.
- The factor comes from Radiate only once its burn rate is `learned`; `factor` overrides
  it, within 0.2 to 5.

Short-term (5-minute) statistics and the entities' state history are left alone.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError

FACTOR_MIN = 0.2
FACTOR_MAX = 5.0
DEFAULT_ENTITIES = (
    "sensor.radiate_oil_used_today",
    "sensor.oil_used_this_month",
    "sensor.oil_cost_today",
    "sensor.oil_cost_this_month",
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


def _ts(value: Any) -> datetime | None:
    return None if value is None else datetime.fromtimestamp(value, UTC)


def _statistic(row: dict) -> dict:
    data: dict[str, Any] = {"start": _ts(row["start"])}
    for key in ("sum", "state", "mean", "min", "max"):
        if row.get(key) is not None:
            data[key] = row[key]
    if row.get("last_reset") is not None:
        data["last_reset"] = _ts(row["last_reset"])
    return data


def _write_backup(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=1, default=str))


async def recalculate(
    hass: HomeAssistant,
    state: dict,
    entity_ids: list[str],
    *,
    factor: float | None = None,
    start: datetime | None = None,
    apply: bool = False,
) -> dict[str, Any]:
    """Scale the statistics of `entity_ids`; see the module docstring."""
    from homeassistant.components.recorder import get_instance
    from homeassistant.components.recorder.statistics import (
        async_import_statistics,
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
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    result: dict[str, Any] = {"factor": round(factor, 4), "applied": apply, "entities": {}}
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
        item: dict[str, Any] = {
            "hours": len(scaled),
            "sum_before": round(rows[-1].get("sum") or 0.0, 3),
            "sum_after": round(scaled[-1].get("sum") or 0.0, 3)
            if scaled
            else round(rows[-1].get("sum") or 0.0, 3),
            "unit": meta.get("unit_of_measurement"),
        }
        if apply and scaled:
            backup = Path(hass.config.path("radiate", "backups")) / (f"{entity_id}-{stamp}.json")
            await hass.async_add_executor_job(
                _write_backup,
                backup,
                {"statistic_id": entity_id, "metadata": meta, "hourly": rows},
            )
            async_import_statistics(hass, dict(meta), [_statistic(r) for r in scaled])
            item["backup"] = str(backup)
        result["entities"][entity_id] = item
    return result


async def handle_service(hass: HomeAssistant, call: ServiceCall, state: dict) -> dict:
    return await recalculate(
        hass,
        state,
        list(call.data.get("entity_id") or DEFAULT_ENTITIES),
        factor=call.data.get("factor"),
        start=call.data.get("start"),
        apply=call.data.get("apply", False),
    )
