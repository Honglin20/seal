"""Versioned, transport-independent records shared by producers and receivers."""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID

MAX_RECORD_BYTES = 64 * 1024
MAX_BATCH_BYTES = 1024 * 1024
MAX_SAFE_INTEGER = 2**53 - 1
MAX_COUNTER = MAX_SAFE_INTEGER
KINDS = {"usage_snapshot", "evaluation_result", "telemetry_health"}
ENVELOPE_FIELDS = {
    "schema_version",
    "record_id",
    "kind",
    "occurred_at",
    "stack_id",
    "project_id",
    "version",
    "build_id",
    "install_id",
    "process_session_id",
    "feature_id",
    "payload",
}


def canonical_json(value: Any) -> str:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def identifier(value: Any, name: str, limit: int = 128) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError(f"{name} must be a nonempty string of at most {limit} characters")
    if any(ord(c) < 32 for c in value):
        raise ValueError(f"{name} contains a control character")
    return value


def finite_number(value: Any) -> bool:
    try:
        return (type(value) is int and abs(value) <= MAX_SAFE_INTEGER) or (
            type(value) is float and math.isfinite(value)
        )
    except OverflowError:
        return False


def scalar(value: Any) -> bool:
    return (
        value is None
        or type(value) is bool
        or (finite_number(value) and abs(value) <= MAX_SAFE_INTEGER)
        or (isinstance(value, str) and len(value) <= 256)
    )


def _fields(value: Any, expected: set[str], name: str) -> dict:
    if not isinstance(value, dict) or set(value) != expected:
        raise ValueError(f"{name} fields must be {sorted(expected)}")
    return value


def _counter(value: Any, name: str, minimum: int = 0) -> None:
    if type(value) is not int or not minimum <= value <= MAX_COUNTER:
        raise ValueError(f"{name} must be an integer in [{minimum}, {MAX_COUNTER}]")


def _uuid(value: Any, name: str) -> None:
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a UUID string")  # noqa: TRY004 - schema errors share ValueError
    try:
        if str(UUID(value)) != value:
            raise ValueError()
    except (ValueError, AttributeError) as exc:
        raise ValueError(f"{name} must be a canonical UUID") from exc


def timestamp(value: Any) -> datetime:
    if not isinstance(value, str) or not re.fullmatch(
        r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z", value
    ):
        raise ValueError("timestamps must be UTC ISO-8601 strings ending in Z")
    try:
        result = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValueError("invalid timestamp") from exc
    if "T" not in value or result.utcoffset().total_seconds() != 0:
        raise ValueError("invalid UTC timestamp")
    return result


@dataclass(frozen=True)
class Metric:
    label: str | None = None
    unit: str | None = None
    direction: str | None = None
    baseline: str | None = None

    def __post_init__(self) -> None:
        for name, limit in (("label", 128), ("unit", 64), ("baseline", 64)):
            value = getattr(self, name)
            if value is not None:
                identifier(value, name, limit)
        if self.direction not in (None, "min", "max"):
            raise ValueError("metric direction must be min, max or None")

    def to_dict(self) -> dict:
        return asdict(self)


def metric_signature(metric: Mapping[str, Any], comparison_keys: Sequence[str]) -> str:
    body = {"metric": dict(metric), "comparison_keys": sorted(comparison_keys)}
    return hashlib.sha256(canonical_json(body).encode()).hexdigest()


def record_key(record: Mapping[str, Any]) -> str:
    keys = [record[k] for k in ("stack_id", "project_id")]
    if record["kind"] == "telemetry_health":
        keys.append(record["install_id"])
    elif record["kind"] == "usage_snapshot":
        keys.extend(
            record[k] for k in ("build_id", "install_id", "process_session_id", "feature_id")
        )
        keys.append(record["payload"]["day"])
    else:
        keys.append(record["record_id"])
    return canonical_json(keys)


def validate_record(record: Any) -> dict:
    """Validate without normalizing identities or silently discarding unknown fields."""
    _fields(record, ENVELOPE_FIELDS, "record")
    if type(record["schema_version"]) is not int or record["schema_version"] != 1:
        raise ValueError("unsupported schema_version")
    if not isinstance(record["kind"], str) or record["kind"] not in KINDS:
        raise ValueError("unsupported record kind")
    for name in ("record_id", "install_id", "process_session_id"):
        _uuid(record[name], name)
    for name in ("stack_id", "project_id", "version", "build_id"):
        identifier(record[name], name)
    timestamp(record["occurred_at"])
    if record["kind"] == "telemetry_health":
        if record["feature_id"] is not None:
            raise ValueError("health feature_id must be null")
        _validate_health(record["payload"])
    else:
        identifier(record["feature_id"], "feature_id")
        if record["kind"] == "usage_snapshot":
            _validate_usage(record["payload"])
        else:
            _validate_result(record["payload"])
    if len(canonical_json(record).encode("utf-8")) > MAX_RECORD_BYTES:
        raise ValueError("record exceeds 64 KiB")
    return record


def _validate_usage(payload: Any) -> None:
    _fields(
        payload,
        {"day", "sequence", "started", "succeeded", "failed", "duration_ms_sum", "last_called_at"},
        "usage",
    )
    try:
        if date.fromisoformat(payload["day"]).isoformat() != payload["day"]:
            raise ValueError()
    except (TypeError, ValueError) as exc:
        raise ValueError("day must be YYYY-MM-DD") from exc
    _counter(payload["sequence"], "sequence", 1)
    for name in ("started", "succeeded", "failed"):
        _counter(payload[name], name)
    if payload["succeeded"] + payload["failed"] > payload["started"]:
        raise ValueError("completed calls exceed started calls")
    if (
        not finite_number(payload["duration_ms_sum"])
        or not 0 <= payload["duration_ms_sum"] <= MAX_COUNTER
    ):
        raise ValueError("duration must be finite and nonnegative")
    if timestamp(payload["last_called_at"]).date().isoformat() != payload["day"]:
        raise ValueError("last_called_at must belong to the call start day")


def _validate_result(payload: Any) -> None:
    _fields(
        payload,
        {"call_id", "values", "metrics", "tags", "comparison_keys", "valid", "issues"},
        "result",
    )
    _uuid(payload["call_id"], "call_id")
    for name in ("values", "metrics", "tags"):
        if not isinstance(payload[name], dict) or len(payload[name]) > 32:
            raise ValueError(f"{name} must contain at most 32 fields")
        for key in payload[name]:
            identifier(key, name, 64)
    for value in payload["values"].values():
        if not finite_number(value):
            raise ValueError("result values must be finite numbers")
    if not set(payload["values"]).issubset(payload["metrics"]):
        raise ValueError("values have no metric descriptor")
    for descriptor in payload["metrics"].values():
        _fields(descriptor, {"label", "unit", "direction", "baseline"}, "metric")
        Metric(**descriptor)
        if descriptor["baseline"] is not None and descriptor["baseline"] not in payload["metrics"]:
            raise ValueError("baseline has no metric descriptor")
    if not all(scalar(v) for v in payload["tags"].values()):
        raise ValueError("tags must be bounded scalar values")
    keys = payload["comparison_keys"]
    if not isinstance(keys, list) or len(keys) > 32 or not all(isinstance(k, str) for k in keys):
        raise ValueError("comparison_keys must be a string array")
    if len(set(keys)) != len(keys):
        raise ValueError("duplicate comparison key")
    for key in keys:
        identifier(key, "comparison key", 64)
    issues = payload["issues"]
    if (
        not isinstance(issues, list)
        or len(issues) > 128
        or not all(isinstance(v, str) and len(v) <= 256 for v in issues)
    ):
        raise ValueError("invalid issues")
    if type(payload["valid"]) is not bool or payload["valid"] != (not issues):
        raise ValueError("valid must agree with issues")
    if payload["valid"]:
        if set(payload["values"]) != set(payload["metrics"]):
            raise ValueError("valid result is missing metric values")
        if any(k not in payload["tags"] or payload["tags"][k] is None for k in keys):
            raise ValueError("valid result is missing comparison conditions")


def _validate_health(payload: Any) -> None:
    _fields(
        payload,
        {
            "sequence",
            "queue_records",
            "queue_bytes",
            "dropped_records",
            "quarantined_records",
            "last_error_code",
        },
        "health",
    )
    _counter(payload["sequence"], "sequence", 1)
    for name in ("queue_records", "queue_bytes", "dropped_records", "quarantined_records"):
        _counter(payload[name], name)
    if payload["last_error_code"] is not None:
        identifier(payload["last_error_code"], "last_error_code", 64)
