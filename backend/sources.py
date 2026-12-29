"""Mock data sources, generated deterministically per org.

In a real system these would be a warehouse, a data catalog and a pipeline
monitor. Each source function takes ``org_id`` first and returns plain dicts.
Some records deliberately carry fields that must never reach a client
(``owner_email``, ``error_detail``); the tool configs' ``response_fields``
allowlists are what strip them.
"""

from __future__ import annotations

import random
import zlib
from datetime import UTC, datetime, timedelta

_NOW = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)

_DATASETS: dict[str, list[dict]] = {
    "customers": [
        {"name": "customer_id", "type": "STRING", "pii": False},
        {"name": "email", "type": "STRING", "pii": True},
        {"name": "phone", "type": "STRING", "pii": True},
        {"name": "country", "type": "STRING", "pii": False},
        {"name": "lifetime_value", "type": "FLOAT", "pii": False},
        {"name": "signup_date", "type": "DATE", "pii": False},
    ],
    "orders": [
        {"name": "order_id", "type": "STRING", "pii": False},
        {"name": "customer_id", "type": "STRING", "pii": False},
        {"name": "order_total", "type": "FLOAT", "pii": False},
        {"name": "channel", "type": "STRING", "pii": False},
        {"name": "shipping_address", "type": "STRING", "pii": True},
        {"name": "ordered_at", "type": "TIMESTAMP", "pii": False},
    ],
}


def _rng(*parts: str) -> random.Random:
    # zlib.crc32 rather than hash(): str hashes are randomized per process.
    return random.Random(zlib.crc32("|".join(parts).encode()))


class SourceError(LookupError):
    """A lookup for something that doesn't exist in this org."""


# --- catalog ---------------------------------------------------------------


def list_datasets(org_id: str) -> dict:
    items = []
    for name, columns in _DATASETS.items():
        rng = _rng(org_id, name)
        items.append(
            {
                "dataset": name,
                "row_count": rng.randint(10_000, 5_000_000),
                "column_count": len(columns),
                "pii_column_count": sum(c["pii"] for c in columns),
                "updated_at": (_NOW - timedelta(hours=rng.randint(1, 48))).isoformat(),
            }
        )
    return {"items": items}


def describe_dataset(org_id: str, dataset: str, pii_only: bool = False) -> dict:
    columns = _DATASETS.get(dataset)
    if columns is None:
        raise SourceError(f"Unknown dataset '{dataset}'. Known: {sorted(_DATASETS)}")
    items = [dict(c) for c in columns if c["pii"] or not pii_only]
    return {"dataset": dataset, "items": items}


def column_stats(org_id: str, dataset: str, columns: list[str]) -> dict:
    schema = {c["name"]: c for c in _DATASETS.get(dataset, [])}
    if not schema:
        raise SourceError(f"Unknown dataset '{dataset}'")
    unknown = [c for c in columns if c not in schema]
    if unknown:
        raise SourceError(f"Unknown columns in '{dataset}': {unknown}")
    items = []
    for col in columns:
        rng = _rng(org_id, dataset, col)
        stat = {
            "column": col,
            "type": schema[col]["type"],
            "null_rate": round(rng.uniform(0, 0.25), 3),
            "distinct_count": rng.randint(5, 2_000_000),
        }
        if schema[col]["type"] == "FLOAT":
            lo = round(rng.uniform(0, 20), 2)
            stat.update(min=lo, max=round(lo + rng.uniform(100, 5000), 2), mean=round(rng.uniform(40, 400), 2))
        if schema[col]["pii"]:
            # Aggregate stats on PII columns are fine; sample values never are.
            stat["note"] = "PII column: aggregates only, no sample values"
        items.append(stat)
    return {"dataset": dataset, "items": items}


# --- pipelines -------------------------------------------------------------


def _pipelines(org_id: str) -> list[dict]:
    rng = _rng(org_id, "pipelines")
    names = ["daily_customer_sync", "orders_ingest", "churn_scores", "email_export", "ad_audience_push"]
    pipelines = []
    for i, name in enumerate(names):
        schedule = rng.choice([1, 6, 24])
        runs = []
        start = _NOW - timedelta(hours=schedule * 10)
        for _ in range(10):
            duration = round(rng.uniform(4, 30), 1)
            status = "failed" if rng.random() < 0.12 else "succeeded"
            runs.append(
                {
                    "started_at": start.isoformat(),
                    "duration_min": duration,
                    "status": status,
                    "rows_out": 0 if status == "failed" else rng.randint(1_000, 900_000),
                    # Internal-only: stack-trace-ish detail that must not leave the backend.
                    "error_detail": "java.io.IOException: upstream reset at worker-7" if status == "failed" else None,
                }
            )
            start += timedelta(hours=schedule)
        # Make one pipeline stale so "late" detection has something to find.
        if i == 3:
            runs = runs[:6]
        pipelines.append(
            {
                "id": f"{org_id}-p{i + 1}",
                "name": name,
                "schedule_hours": schedule,
                "owner_email": f"{name}@{org_id}.example.com",  # PII: never in a response
                "runs": runs,
            }
        )
    return pipelines


def _verdict(p: dict) -> tuple[str, list[str]]:
    runs = p["runs"]
    if not runs:
        return "unknown", ["No runs recorded"]
    last = runs[-1]
    reasons: list[str] = []
    if last["status"] == "failed":
        reasons.append("Most recent run failed")
    hours_since = (_NOW - datetime.fromisoformat(last["started_at"])).total_seconds() / 3600
    if hours_since > p["schedule_hours"] * 1.5:
        reasons.append(f"Late: last run {hours_since:.0f}h ago on a {p['schedule_hours']}h schedule")
    durations = [r["duration_min"] for r in runs[:-1]] or [last["duration_min"]]
    avg = sum(durations) / len(durations)
    if last["duration_min"] > 2 * avg:
        reasons.append(f"Last run took {last['duration_min']}m vs {avg:.1f}m average")
    if last["status"] == "failed":
        return "failing", reasons
    return ("degraded", reasons) if reasons else ("healthy", [])


def pipeline_health(org_id: str, status: str | None = None, limit: int = 50) -> dict:
    items = []
    for p in _pipelines(org_id):
        verdict, reasons = _verdict(p)
        if status and verdict != status:
            continue
        durations = [r["duration_min"] for r in p["runs"]]
        items.append(
            {
                **p,
                "verdict": verdict,
                "reasons": reasons,
                "last_run_at": p["runs"][-1]["started_at"] if p["runs"] else None,
                "avg_duration_min": round(sum(durations) / len(durations), 1) if durations else None,
            }
        )
    order = {"failing": 0, "degraded": 1, "unknown": 2, "healthy": 3}
    items.sort(key=lambda x: order[x["verdict"]])
    return {"total": len(items), "items": items[:limit], "truncated": len(items) > limit}


def pipeline_runs(org_id: str, pipeline_id: str, limit: int = 10) -> dict:
    for p in _pipelines(org_id):
        if p["id"] == pipeline_id:
            return {"pipeline_id": pipeline_id, "name": p["name"], "items": list(reversed(p["runs"]))[:limit]}
    # Same message whether the id is unknown or belongs to another org: no cross-tenant probing.
    raise SourceError(f"Unknown pipeline '{pipeline_id}'")


SOURCES = {
    "catalog.list_datasets": list_datasets,
    "catalog.describe_dataset": describe_dataset,
    "catalog.column_stats": column_stats,
    "pipelines.health": pipeline_health,
    "pipelines.runs": pipeline_runs,
}
