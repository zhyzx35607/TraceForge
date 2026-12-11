"""Compare compatible JSONL traces by operation path and latency."""

from __future__ import annotations

import json
import math
from collections import defaultdict
from pathlib import Path
from typing import Any

from traceforge.critical_path.core import analyze as analyze_critical_path
from traceforge.critical_path.input import TraceSpan as CriticalPathSpan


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
        raise TraceCompareError("timestamp_unit 必须是字符串")
    normalized = candidate.strip().casefold()
    # casefold leaves the micro sign intact, but normalize the Greek mu too.
    normalized = normalized.replace("μ", "µ")
    if normalized not in _UNIT_TO_MS:
        raise TraceCompareError(f"不支持的 timestamp_unit：{candidate!r}")
    return normalized


def _finite_number(value: Any, field: str, line: int) -> int | float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TraceCompareError(f"第 {line} 行的 {field} 必须是有限数值")
    try:
        if not math.isfinite(value):
            raise TraceCompareError(f"第 {line} 行的 {field} 必须是有限数值")
        float(value)
    except OverflowError as exc:
        raise TraceCompareError(f"第 {line} 行的 {field} 必须是有限数值") from exc
    return value


def _timestamp_pair(row: dict[str, Any], line: int) -> tuple[int | float, int | float, str]:
    for start_key, end_key, implied_unit in _TIME_FIELDS:
        if start_key in row or end_key in row:
            if start_key not in row or end_key not in row:
                raise TraceCompareError(f"第 {line} 行必须同时提供 {start_key} 和 {end_key}")
            unit = _unit(row.get("timestamp_unit"), implied_unit)
            start = _finite_number(row[start_key], start_key, line)
            end = _finite_number(row[end_key], end_key, line)
            if end < start:
                raise TraceCompareError(f"第 {line} 行的结束时间早于开始时间")
            return start, end, unit
    raise TraceCompareError(f"第 {line} 行缺少开始和结束时间")


def _identifier(value: Any, field: str, line: int, *, optional: bool = False) -> str | None:
    if optional and value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise TraceCompareError(f"第 {line} 行的 {field} 必须是非空字符串")
    return value


def _millisecond(value: float, unit: str) -> float:
    try:
        result = float(value) * _UNIT_TO_MS[unit]
    except OverflowError as exc:
        raise TraceCompareError("时间戳超出支持范围") from exc
    if not math.isfinite(result):
        raise TraceCompareError("时间戳超出支持范围")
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
                raise TraceCompareError(f"{path} 第 {line_number} 行的 JSON 无效") from exc
            if not isinstance(row, dict):
                raise TraceCompareError(f"{path} 第 {line_number} 行的 JSONL 记录必须是对象")

            span_id = _identifier(row.get("span_id", row.get("id")), "span_id", line_number)
            assert span_id is not None
            if span_id in seen_ids:
                raise TraceCompareError(f"{path} 第 {line_number} 行的 span_id {span_id!r} 重复")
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
                raise TraceCompareError(f"{path} 第 {line_number} 行的耗时超出支持范围") from exc
            if not math.isfinite(duration_ms):
                raise TraceCompareError(f"{path} 第 {line_number} 行的耗时超出支持范围")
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
        raise TraceCompareError(f"{path} 中没有 span")
    if len(trace_ids) != 1:
        raise TraceCompareError(f"{path} 必须包含唯一的 trace_id，实际有 {len(trace_ids)} 个")
    return {"label": label, "path": str(path), "trace_id": next(iter(trace_ids)), "spans": spans}


def _assign_match_keys(trace: dict[str, Any]) -> None:
    spans = trace["spans"]
    by_id = {span["span_id"]: span for span in spans}
    children: dict[str | None, list[dict[str, Any]]] = defaultdict(list)
    for span in spans:
        parent_id = span["parent_span_id"]
        if parent_id == span["span_id"]:
            raise TraceCompareError(f"{trace['path']} 中 span {span['span_id']!r} 的父节点指向自身")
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
        raise TraceCompareError(f"{trace['path']} 的父节点关系存在循环")
    for span in spans:
        span.pop("_tree_parent_id", None)
        span.pop("_depth", None)
    spans.sort(key=lambda item: (item["start_ms"], item["match_key"]))


def _critical_path(trace: dict[str, Any]) -> list[str]:
    result, by_id = _critical_path_analysis(trace)
    return [by_id[span_id]["match_key"] for span_id in result["critical_path"]]


def _critical_path_analysis(trace: dict[str, Any]) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    spans = trace["spans"]
    by_id = {span["span_id"]: span for span in spans}
    origin = min(span["start_ms"] for span in spans)
    typed_spans = []
    for span in spans:
        start = span["start_ms"] - origin
        parent_id = span["parent_span_id"]
        typed_spans.append(CriticalPathSpan(
            span_id=span["span_id"],
            start=start,
            end=start + span["duration_ms"],
            parent_id=parent_id if parent_id in by_id else None,
            service=span["service"],
            operation=span["name"],
            timestamp_unit="ms",
            trace_id=trace["trace_id"],
        ))
    result = analyze_critical_path(typed_spans)
    return result, by_id


def _import_attributes(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, list):
        return {
            item["key"]: item.get("value")
            for item in value
            if isinstance(item, dict) and isinstance(item.get("key"), str)
        }
    return {}


def _imported_span_payload(span: dict[str, Any]) -> dict[str, Any]:
    return {
        "trace_id": span["trace_id"],
        "span_id": span["span_id"],
        "name": span["name"],
        "service": span["service"],
        "start_time_unix_nano": span["start_time_unix_nano"],
        "end_time_unix_nano": span["end_time_unix_nano"],
        "duration_ms": span["duration_ms"],
        "parent_span_id": span["parent_span_id"],
        "attributes": span["attributes"],
        "resource_attributes": span["resource_attributes"],
        "status_code": span["status_code"],
        "error": span["error"],
    }


def _imported_trace(records: list[dict[str, Any]], label: str) -> dict[str, Any]:
    if not records:
        raise TraceCompareError(f"{label}链路中没有 span")

    trace_ids: set[str] = set()
    seen_ids: set[str] = set()
    parsed: list[dict[str, Any]] = []
    for index, row in enumerate(records, 1):
        if not isinstance(row, dict):
            raise TraceCompareError(f"{label}链路的第 {index} 个 span 必须是对象")
        trace_id = row.get("trace_id")
        span_id = row.get("span_id")
        name = row.get("name")
        service = row.get("service")
        if not all(isinstance(value, str) and value.strip() for value in (trace_id, span_id, name, service)):
            raise TraceCompareError(f"{label}链路的第 {index} 个 span 缺少 trace_id、span_id、名称或服务标识")
        parent_span_id = row.get("parent_span_id")
        if not isinstance(parent_span_id, str) or not parent_span_id.strip():
            parent_span_id = None
        if span_id in seen_ids:
            raise TraceCompareError(f"{label}链路的 span_id {span_id!r} 重复")
        seen_ids.add(span_id)
        trace_ids.add(trace_id)

        start = _finite_number(row.get("start_time_unix_nano"), "start_time_unix_nano", index)
        end = _finite_number(row.get("end_time_unix_nano"), "end_time_unix_nano", index)
        if end < start:
            raise TraceCompareError(f"{label}链路的第 {index} 个 span 结束时间早于开始时间")
        duration_ms = float(end - start) / 1_000_000
        if not math.isfinite(duration_ms):
            raise TraceCompareError(f"{label}链路的第 {index} 个 span 耗时超出支持范围")
        try:
            status_code = int(row.get("status_code", 0))
        except (TypeError, ValueError, OverflowError):
            status_code = 0
        attributes = _import_attributes(row.get("attributes"))
        parsed.append({
            "trace_id": trace_id,
            "span_id": span_id,
            "parent_span_id": parent_span_id,
            "name": name,
            "service": service,
            "start_time_unix_nano": start,
            "end_time_unix_nano": end,
            "duration_ms": duration_ms,
            "start_ms": 0.0,
            "end_ms": duration_ms,
            "attributes": attributes,
            "resource_attributes": _import_attributes(row.get("resource_attributes")),
            "status_code": status_code,
            "error": bool(row.get("error", False)) or status_code == 2,
        })

    if len(trace_ids) != 1:
        raise TraceCompareError(f"{label}输入必须包含唯一的 trace_id")
    origin = min(span["start_time_unix_nano"] for span in parsed)
    for span in parsed:
        span["start_ms"] = float(span["start_time_unix_nano"] - origin) / 1_000_000
        span["end_ms"] = span["start_ms"] + span["duration_ms"]

    trace = {"label": label, "path": label, "trace_id": next(iter(trace_ids)), "spans": parsed}
    _assign_match_keys(trace)
    return trace


def _attribute_deltas(before: dict[str, Any] | None, after: dict[str, Any] | None) -> list[dict[str, Any]]:
    changes = []
    for scope, field in (("span", "attributes"), ("resource", "resource_attributes")):
        baseline = before[field] if before else {}
        current = after[field] if after else {}
        changes.extend(
            {
                "key": key,
                "scope": scope,
                "baseline": baseline.get(key),
                "current": current.get(key),
                "baseline_present": key in baseline,
                "current_present": key in current,
            }
            for key in sorted(baseline.keys() | current.keys())
            if key not in baseline or key not in current or (
                json.dumps(baseline[key], sort_keys=True) != json.dumps(current[key], sort_keys=True)
            )
        )
    return changes


def _imported_span_delta(
    match_key: str,
    baseline: dict[str, Any] | None,
    current: dict[str, Any] | None,
    match_kind: str,
    critical_keys: set[str],
) -> dict[str, Any]:
    baseline_duration = baseline["duration_ms"] if baseline else None
    current_duration = current["duration_ms"] if current else None
    delta = (round(current_duration - baseline_duration, 6)
             if baseline_duration is not None and current_duration is not None else None)
    chosen = current or baseline
    assert chosen is not None
    baseline_key = baseline["match_key"] if baseline else None
    current_key = current["match_key"] if current else None
    return {
        "match_key": match_key,
        "name": chosen["name"],
        "service": chosen["service"],
        "baseline": _imported_span_payload(baseline) if baseline else None,
        "current": _imported_span_payload(current) if current else None,
        "match_kind": match_kind,
        "baseline_attributes": baseline["attributes"] if baseline else {},
        "current_attributes": current["attributes"] if current else {},
        "attribute_deltas": _attribute_deltas(baseline, current),
        "delta_ms": delta,
        "delta_pct": _percent_change(baseline_duration, current_duration),
        "error_changed": bool(baseline and baseline["error"]) != bool(current and current["error"]),
        "regressed": delta is not None and delta > 0,
        "on_critical_path": baseline_key in critical_keys or current_key in critical_keys,
    }


def _imported_span_deltas(
    baseline: dict[str, Any], current: dict[str, Any], critical_keys: set[str],
) -> list[dict[str, Any]]:
    before = {span["match_key"]: span for span in baseline["spans"]}
    after = {span["match_key"]: span for span in current["spans"]}
    exact_keys = before.keys() & after.keys()
    pairs = [(key, before[key], after[key], "exact") for key in exact_keys]
    unmatched_before = {key: span for key, span in before.items() if key not in exact_keys}
    unmatched_after = {key: span for key, span in after.items() if key not in exact_keys}

    # A call moved to a different parent path can still be a useful comparison when
    # its service and operation identify exactly one remaining candidate per trace.
    before_by_operation: dict[tuple[str, str], list[tuple[str, dict[str, Any]]]] = defaultdict(list)
    after_by_operation: dict[tuple[str, str], list[tuple[str, dict[str, Any]]]] = defaultdict(list)
    for key, span in unmatched_before.items():
        before_by_operation[(span["service"], span["name"])].append((key, span))
    for key, span in unmatched_after.items():
        after_by_operation[(span["service"], span["name"])].append((key, span))

    approximate_keys: set[str] = set()
    for operation in before_by_operation.keys() & after_by_operation.keys():
        old, new = before_by_operation[operation], after_by_operation[operation]
        if len(old) == len(new) == 1:
            old_key, old_span = old[0]
            new_key, new_span = new[0]
            pair_key = f"approximate:{old_key}→{new_key}"
            pairs.append((pair_key, old_span, new_span, "approximate"))
            approximate_keys.update((old_key, new_key))

    result = [
        _imported_span_delta(match_key, base_span, current_span, match_kind, critical_keys)
        for match_key, base_span, current_span, match_kind in pairs
    ]
    for key, base_span in unmatched_before.items():
        if key in approximate_keys:
            continue
        result.append(_imported_span_delta(key, base_span, None, "missing", critical_keys))
    for key, current_span in unmatched_after.items():
        if key in approximate_keys:
            continue
        result.append(_imported_span_delta(key, None, current_span, "added", critical_keys))
    return sorted(result, key=lambda item: (
        -item["delta_ms"] if item["delta_ms"] is not None else float("inf"), item["match_key"]
    ))


def _imported_services(trace: dict[str, Any]) -> list[dict[str, Any]]:
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for span in trace["spans"]:
        grouped[span["service"]].append(span)
    return [
        {
            "service": service,
            "duration_ms": round(sum(span["duration_ms"] for span in spans), 6),
            "span_count": len(spans),
            "error_count": sum(span["error"] for span in spans),
        }
        for service, spans in sorted(grouped.items())
    ]


def _imported_service_deltas(baseline: dict[str, Any], current: dict[str, Any]) -> list[dict[str, Any]]:
    before = {row["service"]: row for row in _imported_services(baseline)}
    after = {row["service"]: row for row in _imported_services(current)}
    result = []
    for service in sorted(before.keys() | after.keys()):
        base, after_row = before.get(service), after.get(service)
        baseline_ms = base["duration_ms"] if base else 0.0
        current_ms = after_row["duration_ms"] if after_row else 0.0
        result.append({
            "service": service,
            "baseline_ms": baseline_ms,
            "current_ms": current_ms,
            "delta_ms": round(current_ms - baseline_ms, 6),
            "delta_pct": _percent_change(baseline_ms, current_ms),
            "baseline_calls": base["span_count"] if base else 0,
            "current_calls": after_row["span_count"] if after_row else 0,
            "baseline_errors": base["error_count"] if base else 0,
            "current_errors": after_row["error_count"] if after_row else 0,
        })
    return sorted(result, key=lambda row: (-row["delta_ms"], row["service"]))


def _imported_summary(
    trace: dict[str, Any], analysis_result: tuple[dict[str, Any], dict[str, dict[str, Any]]],
) -> dict[str, Any]:
    analysis, by_id = analysis_result
    path_spans = [_imported_span_payload(by_id[span_id]) for span_id in analysis["critical_path"]]
    start = min(span["start_time_unix_nano"] for span in trace["spans"])
    end = max(span["end_time_unix_nano"] for span in trace["spans"])
    return {
        "trace_id": trace["trace_id"],
        "duration_ms": round(float(end - start) / 1_000_000, 6),
        "critical_path_ms": round(float(analysis["critical_path_duration"]), 6),
        "critical_path": path_spans,
        "services": _imported_services(trace),
    }


def compare_imported_traces(baseline_spans: list[dict[str, Any]], current_spans: list[dict[str, Any]]) -> dict[str, Any]:
    """Compare two imported OTLP traces, retaining data needed for timeline navigation."""
    baseline = _imported_trace(baseline_spans, "基准")
    current = _imported_trace(current_spans, "当前")
    baseline_analysis = _critical_path_analysis(baseline)
    current_analysis = _critical_path_analysis(current)
    baseline_summary = _imported_summary(baseline, baseline_analysis)
    current_summary = _imported_summary(current, current_analysis)
    baseline_duration = baseline_summary["duration_ms"]
    current_duration = current_summary["duration_ms"]
    critical_keys = set()
    for analysis, by_id in (baseline_analysis, current_analysis):
        critical_keys.update(by_id[span_id]["match_key"] for span_id in analysis["critical_path"])
    return {
        "baseline": baseline_summary,
        "current": current_summary,
        "duration_delta_ms": round(current_duration - baseline_duration, 6),
        "duration_delta_pct": _percent_change(baseline_duration, current_duration),
        "service_deltas": _imported_service_deltas(baseline, current),
        "span_deltas": _imported_span_deltas(baseline, current, critical_keys),
    }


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
        raise TraceCompareError("至少需要一个百分位")
    normalized_percentiles: list[float] = []
    for value in percentiles:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise TraceCompareError("百分位必须是 0 到 100 之间的有限数值")
        if value < 0 or value > 100:
            raise TraceCompareError("百分位必须在 0 到 100 之间")
        if float(value) not in normalized_percentiles:
            normalized_percentiles.append(float(value))
    normalized_percentiles.sort()

    baseline = _read_trace(baseline_path, "基准")
    current = _read_trace(current_path, "当前")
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
