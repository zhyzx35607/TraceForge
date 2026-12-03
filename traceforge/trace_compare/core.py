"""Compare compatible JSONL traces by operation path and latency."""

from __future__ import annotations

import json
import math
from collections import defaultdict
from pathlib import Path
from typing import Any


class TraceCompareError(ValueError):
    """A trace cannot be compared with the other input."""


_TIME_FIELDS = (
    ("start_time_unix_nano", "end_time_unix_nano", "ns"),
    ("start_us", "end_us", "us"),
    ("start", "end", None),
    ("start_time", "end_time", None),
)
_UNIT_TO_MS = {
    "ns": 1e-6,
    "nanosecond": 1e-6,
    "nanoseconds": 1e-6,
    "us": 1e-3,
    "µs": 1e-3,
    "microsecond": 1e-3,
    "microseconds": 1e-3,
    "ms": 1.0,
    "millisecond": 1.0,
    "milliseconds": 1.0,
    "s": 1e3,
    "sec": 1e3,
    "second": 1e3,
    "seconds": 1e3,
}


def _unit(value: Any, implied: str | None) -> str:
    candidate = implied if value is None else value
    if candidate is None:
        candidate = "ms"
    if not isinstance(candidate, str):
        raise TraceCompareError("timestamp_unit must be a string")
    normalized = candidate.strip().casefold()
    # casefold leaves the micro sign intact, but normalize the Greek mu too.
    normalized = normalized.replace("μ", "µ")
    if normalized not in _UNIT_TO_MS:
        raise TraceCompareError(f"unsupported timestamp_unit: {candidate!r}")
    return normalized


def _finite_number(value: Any, field: str, line: int) -> int | float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TraceCompareError(f"line {line}: {field} must be a finite number")
    try:
        if not math.isfinite(value):
            raise TraceCompareError(f"line {line}: {field} must be a finite number")
        float(value)
    except OverflowError as exc:
        raise TraceCompareError(f"line {line}: {field} must be a finite number") from exc
    return value


def _timestamp_pair(row: dict[str, Any], line: int) -> tuple[int | float, int | float, str]:
    for start_key, end_key, implied_unit in _TIME_FIELDS:
        if start_key in row or end_key in row:
            if start_key not in row or end_key not in row:
                raise TraceCompareError(f"line {line}: both {start_key} and {end_key} are required")
            unit = _unit(row.get("timestamp_unit"), implied_unit)
            start = _finite_number(row[start_key], start_key, line)
            end = _finite_number(row[end_key], end_key, line)
            if end < start:
                raise TraceCompareError(f"line {line}: end timestamp precedes start timestamp")
            return start, end, unit
    raise TraceCompareError(f"line {line}: expected start/end timestamps")


def _identifier(value: Any, field: str, line: int, *, optional: bool = False) -> str | None:
    if optional and value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise TraceCompareError(f"line {line}: {field} must be a non-empty string")
    return value


def _millisecond(value: float, unit: str) -> float:
    try:
        result = float(value) * _UNIT_TO_MS[unit]
    except OverflowError as exc:
        raise TraceCompareError("timestamp is too large") from exc
    if not math.isfinite(result):
        raise TraceCompareError("timestamp is too large")
    return result


def _read_trace(source: str | Path, label: str) -> dict[str, Any]:
    path = Path(source).expanduser().resolve()
    spans: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    trace_ids: set[str] = set()
    with path.open("r", encoding="utf-8") as stream:
        for line_number, raw in enumerate(stream, 1):
            if not raw.strip():
                continue
            try:
                row = json.loads(raw)
            except json.JSONDecodeError as exc:
                raise TraceCompareError(f"{path}:{line_number}: invalid JSON: {exc.msg}") from exc
            if not isinstance(row, dict):
                raise TraceCompareError(f"{path}:{line_number}: each JSONL record must be an object")

            span_id = _identifier(row.get("span_id", row.get("id")), "span_id", line_number)
            assert span_id is not None
            if span_id in seen_ids:
                raise TraceCompareError(f"{path}:{line_number}: duplicate span_id {span_id!r}")
            seen_ids.add(span_id)

            raw_trace_id = row.get("trace_id", "default")
            trace_id = _identifier(raw_trace_id, "trace_id", line_number)
            assert trace_id is not None
            trace_ids.add(trace_id)

            parent_id = _identifier(row.get("parent_span_id", row.get("parent_id")),
                                    "parent_span_id", line_number, optional=True)
            name = _identifier(row.get("name", row.get("operation")), "name", line_number)
            assert name is not None
            service = _identifier(row.get("service", row.get("service_name", row.get("component", "unknown"))),
                                  "service", line_number)
            assert service is not None
            start, end, unit = _timestamp_pair(row, line_number)

            # Subtract before converting so large integer nanosecond timestamps retain duration precision.
            try:
                duration_ms = float(end - start) * _UNIT_TO_MS[unit]
            except OverflowError as exc:
                raise TraceCompareError(f"{path}:{line_number}: duration is too large") from exc
            if not math.isfinite(duration_ms):
                raise TraceCompareError(f"{path}:{line_number}: duration is too large")
            start_ms = _millisecond(start, unit)
            source_uri = f"{path.as_uri()}#L{line_number}"
            spans.append({
                "span_id": span_id,
                "parent_span_id": parent_id,
                "name": name,
                "service": service,
                "start_ms": start_ms,
                "duration_ms": duration_ms,
                "end_ms": start_ms + duration_ms,
                "line": line_number,
                "source_uri": source_uri,
            })

    if not spans:
        raise TraceCompareError(f"{path}: trace contains no spans")
    if len(trace_ids) != 1:
        raise TraceCompareError(f"{path}: expected exactly one trace_id, found {len(trace_ids)}")
    return {"label": label, "path": str(path), "trace_id": next(iter(trace_ids)), "spans": spans}


def _assign_match_keys(trace: dict[str, Any]) -> None:
    spans = trace["spans"]
    by_id = {span["span_id"]: span for span in spans}
    children: dict[str | None, list[dict[str, Any]]] = defaultdict(list)
    for span in spans:
        parent_id = span["parent_span_id"]
        if parent_id == span["span_id"]:
            raise TraceCompareError(f"{trace['path']}: span {span['span_id']!r} is its own parent")
        span["_tree_parent_id"] = parent_id if parent_id in by_id else None
        children[span["_tree_parent_id"]].append(span)

    assigned = 0
    # Each sibling group gets an occurrence index, then its parent's full operation path.
    stack: list[tuple[str | None, tuple[tuple[str, str, int], ...], tuple[str, ...]]] = [(None, (), ())]
    while stack:
        parent_id, parent_path, parent_display_path = stack.pop()
        siblings = children.get(parent_id, [])
        grouped: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        for span in siblings:
            grouped[(span["service"], span["name"])].append(span)
        next_nodes: list[tuple[str, tuple[tuple[str, str, int], ...], tuple[str, ...]]] = []
        for (service, name), group in sorted(grouped.items()):
            group.sort(key=lambda item: (item["start_ms"], item["span_id"]))
            for occurrence, span in enumerate(group):
                path = (*parent_path, (service, name, occurrence))
                label = f"{service} / {name}"
                if len(group) > 1:
                    label += f" [{occurrence + 1}]"
                display_path = (*parent_display_path, label)
                span["match_key"] = json.dumps(path, ensure_ascii=False, separators=(",", ":"))
                span["display_path"] = " → ".join(display_path)
                span["_depth"] = len(path)
                assigned += 1
                next_nodes.append((span["span_id"], path, display_path))
        stack.extend(reversed(next_nodes))
    if assigned != len(spans):
        raise TraceCompareError(f"{trace['path']}: parent links contain a cycle")
    for span in spans:
        span.pop("_tree_parent_id", None)
        span.pop("_depth", None)
    spans.sort(key=lambda item: (item["start_ms"], item["match_key"]))


def _critical_path(trace: dict[str, Any]) -> list[str]:
    spans = trace["spans"]
    by_id = {span["span_id"]: span for span in spans}
    children: dict[str, list[dict[str, Any]]] = defaultdict(list)
    roots: list[dict[str, Any]] = []
    for span in spans:
        parent_id = span["parent_span_id"]
        if parent_id in by_id:
            children[parent_id].append(span)
        else:
            roots.append(span)

    best: dict[str, tuple[float, list[str]]] = {}
    for span in sorted(spans, key=lambda item: len(json.loads(item["match_key"])), reverse=True):
        best_child = max((best[child["span_id"]] for child in children.get(span["span_id"], [])),
                         default=(0.0, []), key=lambda item: (item[0], item[1]))
        best[span["span_id"]] = (span["duration_ms"] + best_child[0], [span["match_key"], *best_child[1]])
    return max((best[root["span_id"]] for root in roots), default=(0.0, []),
               key=lambda item: (item[0], item[1]))[1]


def _percentile(values: list[float], percentile: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * percentile / 100
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return round(ordered[lower], 6)
    fraction = position - lower
    return round(ordered[lower] + (ordered[upper] - ordered[lower]) * fraction, 6)


def _percentile_key(percentile: float) -> str:
    return f"p{percentile:g}_ms"


def _percent_change(baseline: float | None, current: float | None) -> float | None:
    if baseline is None or current is None or baseline == 0:
        return None
    return round((current - baseline) / baseline * 100, 3)


def _service_deltas(baseline: dict[str, Any], current: dict[str, Any], percentiles: list[float]) -> list[dict[str, Any]]:
    before: dict[str, list[float]] = defaultdict(list)
    after: dict[str, list[float]] = defaultdict(list)
    for span in baseline["spans"]:
        before[span["service"]].append(span["duration_ms"])
    for span in current["spans"]:
        after[span["service"]].append(span["duration_ms"])

    result = []
    for service in sorted(before.keys() | after.keys()):
        base_summary = {_percentile_key(p): _percentile(before.get(service, []), p) for p in percentiles}
        current_summary = {_percentile_key(p): _percentile(after.get(service, []), p) for p in percentiles}
        deltas = {}
        changes = {}
        for key, base_value in base_summary.items():
            current_value = current_summary[key]
            deltas[key] = (round(current_value - base_value, 6)
                           if base_value is not None and current_value is not None else None)
            changes[key] = _percent_change(base_value, current_value)
        result.append({
            "service": service,
            "baseline_count": len(before.get(service, [])),
            "current_count": len(after.get(service, [])),
            "baseline_percentiles": base_summary,
            "current_percentiles": current_summary,
            "delta_ms": deltas,
            "delta_pct": changes,
        })
    result.sort(key=lambda item: (
        -max((value for value in item["delta_ms"].values() if value is not None), default=float("-inf")),
        item["service"],
    ))
    return result


def _span_deltas(baseline: dict[str, Any], current: dict[str, Any]) -> list[dict[str, Any]]:
    before = {span["match_key"]: span for span in baseline["spans"]}
    after = {span["match_key"]: span for span in current["spans"]}
    result = []
    for match_key in before.keys() | after.keys():
        base_span, current_span = before.get(match_key), after.get(match_key)
        base_duration = base_span["duration_ms"] if base_span else None
        current_duration = current_span["duration_ms"] if current_span else None
        delta = (round(current_duration - base_duration, 6)
                 if base_duration is not None and current_duration is not None else None)
        chosen = current_span or base_span
        result.append({
            "match_key": match_key,
            "name": chosen["name"],
            "service": chosen["service"],
            "baseline_span_id": base_span["span_id"] if base_span else None,
            "current_span_id": current_span["span_id"] if current_span else None,
            "baseline_duration_ms": base_duration,
            "current_duration_ms": current_duration,
            "delta_ms": delta,
            "delta_pct": _percent_change(base_duration, current_duration),
            "regressed": delta is not None and delta > 0,
            "on_critical_path": False,
            "baseline_span": base_span,
            "current_span": current_span,
        })
    return sorted(result, key=lambda item: (
        -item["delta_ms"] if item["delta_ms"] is not None else float("inf"), item["match_key"]
    ))


def compare_traces(
    baseline_path: str | Path,
    current_path: str | Path,
    *,
    percentiles: tuple[int | float, ...] = (50, 95, 99),
) -> dict[str, Any]:
    """Compare two single-trace JSONL files and return span/service latency deltas."""
    if not percentiles:
        raise TraceCompareError("at least one percentile is required")
    normalized_percentiles: list[float] = []
    for value in percentiles:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise TraceCompareError("percentiles must be finite numbers from 0 to 100")
        if value < 0 or value > 100:
            raise TraceCompareError("percentiles must be from 0 to 100")
        if float(value) not in normalized_percentiles:
            normalized_percentiles.append(float(value))
    normalized_percentiles.sort()

    baseline = _read_trace(baseline_path, "baseline")
    current = _read_trace(current_path, "current")
    _assign_match_keys(baseline)
    _assign_match_keys(current)
    baseline_path_keys = _critical_path(baseline)
    current_path_keys = _critical_path(current)
    deltas = _span_deltas(baseline, current)
    for delta in deltas:
        delta["on_critical_path"] = delta["match_key"] in baseline_path_keys or delta["match_key"] in current_path_keys

    delta_by_key = {item["match_key"]: item for item in deltas}
    path_union = set(baseline_path_keys) | set(current_path_keys)
    path_only_one_side = set(baseline_path_keys) ^ set(current_path_keys)
    changed_segments = sorted(
        key for key in path_union
        if key in path_only_one_side or (delta_by_key.get(key) and delta_by_key[key]["delta_ms"] not in (None, 0))
    )
    return {
        "baseline": baseline,
        "current": current,
        "percentiles": [int(value) if value.is_integer() else value for value in normalized_percentiles],
        "span_deltas": deltas,
        "services": _service_deltas(baseline, current, normalized_percentiles),
        "critical_path": {
            "baseline": baseline_path_keys,
            "current": current_path_keys,
            "changed_segments": changed_segments,
        },
    }
