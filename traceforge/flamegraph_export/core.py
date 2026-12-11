"""Build a time-aligned flame chart from the spans of one stored trace."""

from __future__ import annotations

from bisect import bisect_left
from collections import defaultdict
from typing import Any

from ..service_map import normalize_span
from ..trace_share_links import build_trace_share_url


def _child_time_ns(parent: dict, children: list[dict]) -> int:
    """Measure the union of direct child intervals inside the parent."""
    start, end = parent["start_time_unix_nano"], parent["end_time_unix_nano"]
    intervals = sorted(
        (max(start, child["start_time_unix_nano"]), min(end, child["end_time_unix_nano"]))
        for child in children
    )
    covered, previous_end = 0, start
    for child_start, child_end in intervals:
        covered += max(0, child_end - max(previous_end, child_start))
        previous_end = max(previous_end, child_end)
    return covered


def build_flamegraph(trace_id: str, spans: list[dict[str, Any]]) -> dict[str, Any]:
    """Keep every span visible, with separate rows for overlapping calls.

    Durations and relative offsets are calculated in integer nanoseconds before
    conversion to milliseconds. The raw span retains the original parent ID if
    a missing parent or cyclic relationship has to become a chart root.
    """
    trace_id = trace_id.lower()
    build_trace_share_url(trace_id)
    by_id: dict[str, dict] = {}
    originals: dict[str, dict] = {}
    for raw in spans:
        span = normalize_span(raw)
        span_id = span["span_id"].lower()
        if span["trace_id"].lower() != trace_id:
            raise ValueError("不能混入其他 Trace 的跨度")
        build_trace_share_url(trace_id, span_id)
        if span_id in by_id:
            raise ValueError("同一 Trace 中的跨度 ID 必须唯一")
        span["span_id"] = span_id
        span["parent_span_id"] = str(span["parent_span_id"]).lower() if span["parent_span_id"] else None
        by_id[span_id] = span
        originals[span_id] = {key: value for key, value in raw.items() if key != "http_attributes"}

    ordered = sorted(by_id.values(), key=lambda span: (span["start_time_unix_nano"], span["span_id"]))
    first = min((span["start_time_unix_nano"] for span in ordered), default=0)
    last = max((span["end_time_unix_nano"] for span in ordered), default=0)
    children: dict[str | None, list[dict]] = defaultdict(list)
    for span in ordered:
        parent = span["parent_span_id"]
        if parent not in by_id or parent == span["span_id"]:
            parent = None
        children[parent].append(span)

    tree: list[tuple[dict, str | None, int]] = []
    visited: set[str] = set()
    for root in [*children[None], *ordered]:
        pending = [(root, None, 0)]
        while pending:
            span, parent_id, depth = pending.pop()
            span_id = span["span_id"]
            if span_id in visited:
                continue
            visited.add(span_id)
            tree.append((span, parent_id, depth))
            pending.extend((child, span_id, depth + 1) for child in reversed(children[span_id]))

    resolved_children: dict[str, list[dict]] = defaultdict(list)
    for span, parent_id, _ in tree:
        if parent_id is not None:
            resolved_children[parent_id].append(span)

    occupied: list[list[tuple[int, int]]] = []
    row_by_id: dict[str, int] = {}
    rows = []
    groups: dict[tuple[str, str], dict] = {}
    for span, parent_id, depth in tree:
        span_id = span["span_id"]
        name = span["name"] or span_id
        start, end = span["start_time_unix_nano"], span["end_time_unix_nano"]
        duration_ns = end - start
        exclusive_ns = duration_ns - _child_time_ns(span, resolved_children[span_id])
        row = row_by_id[parent_id] + 1 if parent_id is not None else 0
        interval = (start, max(start + 1, end))
        while row < len(occupied):
            index = bisect_left(occupied[row], interval)
            previous_overlap = index > 0 and occupied[row][index - 1][1] > interval[0]
            next_overlap = index < len(occupied[row]) and occupied[row][index][0] < interval[1]
            if not previous_overlap and not next_overlap:
                break
            row += 1
        if row == len(occupied):
            occupied.append([])
        index = bisect_left(occupied[row], interval)
        occupied[row].insert(index, interval)
        row_by_id[span_id] = row
        rows.append({
            "span_id": span_id,
            "parent_span_id": parent_id,
            "name": name,
            "service": span["service"],
            "start_offset_ms": (start - first) / 1_000_000,
            "duration_ms": duration_ns / 1_000_000,
            "exclusive_ms": exclusive_ns / 1_000_000,
            "depth": depth,
            "row": row,
            "call_count": 1,
            "raw": originals[span_id],
            "detail_url": build_trace_share_url(trace_id, span_id),
        })
        group = groups.setdefault((span["service"], name), {
            "service": span["service"], "name": name,
            "call_count": 0, "total_duration_ns": 0, "exclusive_ns": 0, "span_ids": [],
        })
        group["call_count"] += 1
        group["total_duration_ns"] += duration_ns
        group["exclusive_ns"] += exclusive_ns
        group["span_ids"].append(span_id)

    summaries = [{
        "service": group["service"], "name": group["name"],
        "call_count": group["call_count"],
        "total_duration_ms": group["total_duration_ns"] / 1_000_000,
        "exclusive_ms": group["exclusive_ns"] / 1_000_000,
        "span_ids": group["span_ids"],
    } for group in groups.values()]
    summaries.sort(key=lambda group: (-group["total_duration_ms"], group["service"], group["name"]))
    return {
        "trace_id": trace_id,
        "total_duration_ms": (last - first) / 1_000_000,
        "span_count": len(rows),
        "row_count": len(occupied),
        "rows": rows,
        "groups": summaries,
    }
