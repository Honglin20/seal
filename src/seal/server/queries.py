"""Validated filters, usage aggregation and lossless result/CSV presentation."""

from __future__ import annotations

import csv
import io
import json
import re
import sqlite3
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from seal.records import canonical_json, metric_signature, timestamp

from .store import Store


class QueryError(ValueError):
    pass


@dataclass(frozen=True)
class Filters:
    start: date
    end: date
    stack: str | None = None
    project: str | None = None
    feature: str | None = None
    version: str | None = None
    limit: int = 50
    offset: int = 0

    @property
    def window(self) -> dict:
        return {"from": self.start.isoformat(), "to": self.end.isoformat()}


def parse_filters(
    parameters: Mapping[str, str], *, results: bool = False, export: bool = False
) -> Filters:
    allowed = {"stack", "project", "feature", "version", "from", "to"}
    if results:
        allowed |= {"limit", "offset"}
    if export:
        allowed.add("kind")
    if set(parameters) - allowed:
        raise QueryError("unknown query parameter: " + ", ".join(sorted(set(parameters) - allowed)))
    today = datetime.now(UTC).date()

    def parse_day(name: str, default: date) -> date:
        value = parameters.get(name)
        if value is None:
            return default
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            raise QueryError(f"{name} must be a UTC calendar date in YYYY-MM-DD format")
        try:
            return date.fromisoformat(value)
        except ValueError as exc:
            raise QueryError(f"invalid {name} date") from exc

    start = parse_day("from", today - timedelta(days=6))
    end = parse_day("to", today + timedelta(days=1))
    if not 0 < (end - start).days <= 366:
        raise QueryError("window must contain 1 to 366 UTC days")
    # The previous equal window must be representable for returning deployments.
    if start.toordinal() <= (end - start).days:
        raise QueryError("window starts too early to calculate the previous window")
    try:
        limit_text, offset_text = parameters.get("limit", "50"), parameters.get("offset", "0")
        if not re.fullmatch(r"[0-9]+", limit_text) or not re.fullmatch(r"[0-9]+", offset_text):
            raise ValueError()
        limit, offset = int(limit_text), int(offset_text)
        if not 1 <= limit <= 200 or not 0 <= offset <= 2**63 - 1:
            raise ValueError()
    except (ValueError, OverflowError) as exc:
        raise QueryError("limit must be 1..200 and offset a nonnegative SQLite integer") from exc
    selectors = {key: parameters.get(key) for key in ("stack", "project", "feature", "version")}
    if any(value is not None and (not value or len(value) > 128) for value in selectors.values()):
        raise QueryError("selectors must contain 1 to 128 characters")
    return Filters(start, end, **selectors, limit=limit, offset=offset)


def _where(
    filters: Filters,
    kind: str,
    *,
    dates: bool = True,
    project_scope: bool = False,
    start: date | None = None,
    end: date | None = None,
) -> tuple[str, list]:
    parts, values = ["r.kind=?"], [kind]
    if dates:
        parts += ["r.day>=?", "r.day<?"]
        values += [(start or filters.start).isoformat(), (end or filters.end).isoformat()]
    for parameter, column in (
        ("stack", "stack_id"),
        ("project", "project_id"),
        ("feature", "feature_id"),
        ("version", "version"),
    ):
        if project_scope and parameter in ("feature", "version"):
            continue
        value = getattr(filters, parameter)
        if value is not None:
            parts.append(f"r.{column}=?")
            values.append(value)
    return " AND ".join(parts), values


_CURRENT = "FROM current_records c JOIN records r ON r.record_id=c.record_id "


def _usage_rows(connection: sqlite3.Connection, filters: Filters, **date_overrides) -> list[dict]:
    where, args = _where(filters, "usage_snapshot", **date_overrides)
    rows = connection.execute("SELECT r.body " + _CURRENT + "WHERE " + where, args)
    return [json.loads(row["body"]) for row in rows]


def _deployments(records: Iterable[dict]) -> set[tuple]:
    return {(r["stack_id"], r["install_id"]) for r in records if r["payload"]["started"] > 0}


def _summarize(records: list[dict]) -> dict:
    succeeded = sum(r["payload"]["succeeded"] for r in records)
    failed = sum(r["payload"]["failed"] for r in records)
    return {
        "deployments": len(_deployments(records)),
        "processes": len(
            {
                (r["stack_id"], r["process_session_id"])
                for r in records
                if r["payload"]["started"] > 0
            }
        ),
        "calls": sum(r["payload"]["started"] for r in records),
        "succeeded": succeeded,
        "failed": failed,
        "success_rate": succeeded / (succeeded + failed) if succeeded + failed else None,
        "duration_ms_sum": sum(r["payload"]["duration_ms_sum"] for r in records),
    }


def usage(store: Store, filters: Filters) -> dict:
    with store.read() as connection:
        records = _usage_rows(connection, filters)
        previous = _usage_rows(
            connection,
            filters,
            start=filters.start - (filters.end - filters.start),
            end=filters.start,
        )
        summary = _summarize(records)
        summary["returning_deployments"] = len(_deployments(records) & _deployments(previous))
        by_feature, by_day, by_version = defaultdict(list), defaultdict(list), defaultdict(list)
        for record in records:
            by_feature[(record["stack_id"], record["project_id"], record["feature_id"])].append(
                record
            )
            by_day[record["payload"]["day"]].append(record)
            by_version[(record["stack_id"], record["project_id"], record["version"])].append(record)
        features = [
            dict(zip(("stack_id", "project_id", "feature_id"), key), **_summarize(group))
            for key, group in sorted(by_feature.items())
        ]
        daily = []
        for offset in range((filters.end - filters.start).days):
            day = (filters.start + timedelta(days=offset)).isoformat()
            total = _summarize(by_day[day])
            daily.append(
                {
                    "date": day,
                    **{
                        k: total[k]
                        for k in ("deployments", "processes", "calls", "succeeded", "failed")
                    },
                }
            )
        versions = []
        for key, group in sorted(by_version.items()):
            total = _summarize(group)
            versions.append(
                dict(
                    zip(("stack_id", "project_id", "version"), key),
                    calls=total["calls"],
                    processes=total["processes"],
                )
            )
        # Catalog is project-scoped and independent of narrow feature/version/date filters.
        project_where, project_args = _where(
            filters, "usage_snapshot", dates=False, project_scope=True
        )
        result_where, result_args = _where(
            filters, "evaluation_result", dates=False, project_scope=True
        )
        projects = [
            dict(row)
            for row in connection.execute(
                "SELECT DISTINCT r.stack_id,r.project_id FROM records r WHERE "
                + project_where
                + " UNION SELECT DISTINCT r.stack_id,r.project_id FROM records r WHERE "
                + result_where
                + " ORDER BY stack_id,project_id",
                project_args + result_args,
            )
        ]
        health_where, health_args = _where(
            filters, "telemetry_health", dates=False, project_scope=True
        )
        health_records = [
            json.loads(row["body"])
            for row in connection.execute(
                "SELECT r.body " + _CURRENT + "WHERE " + health_where, health_args
            )
        ]
        received_conditions, received_args = [], []
        for name, value in (("stack_id", filters.stack), ("project_id", filters.project)):
            if value is not None:
                received_conditions.append(name + "=?")
                received_args.append(value)
        last_received = connection.execute(
            "SELECT MAX(received_at) FROM records"
            + (" WHERE " + " AND ".join(received_conditions) if received_conditions else ""),
            received_args,
        ).fetchone()[0]
        timestamps = [
            timestamp(r["occurred_at"]).isoformat(timespec="microseconds").replace("+00:00", "Z")
            for r in health_records
        ]
        health = {
            "last_received_at": last_received,
            "oldest_reported_at": min(timestamps) if timestamps else None,
            "newest_reported_at": max(timestamps) if timestamps else None,
            "dropped_records": sum(r["payload"]["dropped_records"] for r in health_records),
            "quarantined_records": sum(r["payload"]["quarantined_records"] for r in health_records),
            "pending_records": sum(r["payload"]["queue_records"] for r in health_records),
        }
    return {
        "schema_version": 1,
        "window": filters.window,
        "summary": summary,
        "features": features,
        "daily": daily,
        "versions": versions,
        "projects": projects,
        "health": health,
    }


def results(store: Store, filters: Filters) -> dict:
    where, args = _where(filters, "evaluation_result")
    with store.read() as connection:
        total = connection.execute(
            "SELECT COUNT(*) FROM records r WHERE " + where, args
        ).fetchone()[0]
        rows = connection.execute(
            "SELECT r.body,r.received_at FROM records r WHERE "
            + where
            + " ORDER BY r.occurred_at DESC,r.record_id LIMIT ? OFFSET ?",
            args + [filters.limit, filters.offset],
        )
        items = [{**json.loads(row["body"]), "received_at": row["received_at"]} for row in rows]
        definitions = connection.execute(
            "SELECT DISTINCT r.stack_id,r.project_id,r.feature_id,"
            "json_extract(r.body,'$.payload.metrics') AS metrics,"
            "json_extract(r.body,'$.payload.comparison_keys') AS comparison_keys "
            "FROM records r WHERE " + where,
            args,
        )
        catalog = {}
        for row in definitions:
            keys = json.loads(row["comparison_keys"])
            for metric_id, descriptor in json.loads(row["metrics"]).items():
                signature = metric_signature(descriptor, keys)
                key = (row["stack_id"], row["project_id"], row["feature_id"], metric_id, signature)
                catalog[key] = dict(
                    zip(
                        ("stack_id", "project_id", "feature_id", "metric_id", "schema_signature"),
                        key,
                    ),
                    **descriptor,
                    comparison_keys=sorted(keys),
                )
    return {
        "schema_version": 1,
        "window": filters.window,
        "items": items,
        "total": total,
        "limit": filters.limit,
        "offset": filters.offset,
        "metric_catalog": [catalog[key] for key in sorted(catalog)],
    }


def _csv_line(values: Iterable) -> str:
    safe = []
    for value in values:
        if value is None:
            safe.append("")
        elif isinstance(value, str) and value.lstrip().startswith(
            ("=", "+", "-", "@", "\t", "\r", "\n")
        ):
            safe.append("'" + value)
        else:
            safe.append(value)
    output = io.StringIO(newline="")
    csv.writer(output).writerow(safe)
    return output.getvalue()


def export_csv(store: Store, filters: Filters, kind: str) -> Iterable[str]:
    """Stream complete filtered exports, without applying UI pagination."""
    if kind == "usage":
        fields = [
            "stack_id",
            "project_id",
            "feature_id",
            "deployments",
            "processes",
            "calls",
            "succeeded",
            "failed",
            "success_rate",
            "duration_ms_sum",
        ]
        rows = usage(store, filters)["features"]
        yield _csv_line(fields)
        for row in rows:
            yield _csv_line(row[field] for field in fields)
    else:
        fields = [
            "record_id",
            "occurred_at",
            "received_at",
            "stack_id",
            "project_id",
            "version",
            "build_id",
            "install_id",
            "process_session_id",
            "feature_id",
            "call_id",
            "valid",
            "values",
            "metrics",
            "tags",
            "comparison_keys",
            "issues",
        ]
        where, args = _where(filters, "evaluation_result")
        with store.read() as connection:
            rows = connection.execute(
                "SELECT r.body,r.received_at FROM records r WHERE "
                + where
                + " ORDER BY r.occurred_at DESC,r.record_id",
                args,
            )
            yield _csv_line(fields)
            for row in rows:
                record = json.loads(row["body"])
                flat = {**record, **record["payload"], "received_at": row["received_at"]}
                yield _csv_line(
                    canonical_json(flat[field])
                    if isinstance(flat[field], (dict, list))
                    else flat[field]
                    for field in fields
                )
