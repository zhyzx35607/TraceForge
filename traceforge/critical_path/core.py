"""Span normalization, causal graph validation, and latency attribution."""

from __future__ import annotations

import heapq
import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True, slots=True)
class Span:
    span_id: str
    start: float
    end: float
    parent_id: str | None = None
    links: tuple[str, ...] = ()
    service: str = "unknown"
    operation: str = "unknown"

    @property
    def duration(self) -> float:
        return self.end - self.start


class TraceInputError(ValueError):
    """Invalid or over-limit trace input."""


def _identifier(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 256 or any(ord(c) < 32 for c in value):
        raise TraceInputError(f"{field} must be a non-empty string of at most 256 characters")
    return value


def parse_trace(data: Any, *, max_spans: int = 100_000) -> tuple[list[Span], list[str]]:
    """Normalize JSON span rows; malformed rows are excluded and diagnosed."""
    rows = data.get("spans") if isinstance(data, dict) else data
    if not isinstance(rows, list) or isinstance(max_spans, bool) or max_spans < 0 or len(rows) > max_spans:
        raise TraceInputError(f"spans must be an array with at most {max_spans} entries")
    spans: list[Span] = []
    diagnostics: list[str] = []
    seen: set[str] = set()
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            diagnostics.append(f"invalid_span:{index}:not_object")
            continue
        try:
            sid = _identifier(row.get("span_id", row.get("id")), f"span[{index}].id")
            if sid in seen:
                diagnostics.append(f"duplicate_span:{sid}")
                continue
            start, end = row.get("start"), row.get("end")
            if (
                isinstance(start, bool)
                or isinstance(end, bool)
                or not isinstance(start, (int, float))
                or not isinstance(end, (int, float))
                or not math.isfinite(start)
                or not math.isfinite(end)
                or end < start
            ):
                diagnostics.append(f"invalid_interval:{sid}")
                continue
            parent = row.get("parent_id", row.get("parent_span_id"))
            parent = _identifier(parent, f"span[{index}].parent_id") if parent is not None else None
            raw_links = row.get("links", [])
            if not isinstance(raw_links, list):
                diagnostics.append(f"invalid_links:{sid}")
                raw_links = []
            links = tuple(sorted({_identifier(link, f"span[{index}].link") for link in raw_links}))
            service = row.get("service", row.get("service_name", "unknown"))
            operation = row.get("operation", row.get("name", "unknown"))
            if not isinstance(service, str) or not service:
                service = "unknown"
            if not isinstance(operation, str) or not operation:
                operation = "unknown"
            spans.append(Span(sid, float(start), float(end), parent, links, service, operation))
            seen.add(sid)
        except TraceInputError as exc:
            diagnostics.append(f"invalid_span:{index}:{exc}")
    return sorted(spans, key=lambda span: span.span_id), diagnostics


def build_graph(spans: list[Span], *, include_links: bool = True,
                max_spans: int = 100_000) -> tuple[dict[str, set[str]], list[str]]:
    """Build a bounded predecessor-to-dependent graph."""
    if (not isinstance(spans, list) or isinstance(max_spans, bool)
            or not isinstance(max_spans, int) or max_spans < 0 or len(spans) > max_spans):
        raise TraceInputError(f"spans must be an array with at most {max_spans} entries")
    by_id = {span.span_id: span for span in spans}
    if len(by_id) != len(spans):
        raise TraceInputError("spans must have unique identifiers")
    edges = {sid: set() for sid in by_id}
    diagnostics: list[str] = []
    for span in spans:
        if span.duration < 0:
            diagnostics.append(f"negative_duration:{span.span_id}")
        if not math.isfinite(span.start) or not math.isfinite(span.end):
            diagnostics.append(f"invalid_timestamp:{span.span_id}")
        if span.end < span.start:
            diagnostics.append(f"inconsistent_timestamps:{span.span_id}")
        if span.parent_id in by_id and span.start < by_id[span.parent_id].start:
            diagnostics.append(f"inconsistent_timestamps:{span.span_id}")
        if include_links:
            for link in span.links:
                if link in by_id and span.start < by_id[link].start:
                    diagnostics.append(f"inconsistent_timestamps:{span.span_id}")
        refs = ([span.parent_id] if span.parent_id else []) + (list(span.links) if include_links else [])
        for ref in refs:
            if ref not in by_id:
                kind = "missing_parent" if ref == span.parent_id else "missing_link"
                diagnostics.append(f"{kind}:{span.span_id}:{ref}")
            else:
                edges[ref].add(span.span_id)
    return edges, diagnostics


def _union_length(intervals: list[tuple[float, float]]) -> float:
    intervals = sorted((start, end) for start, end in intervals if end > start)
    if not intervals:
        return 0.0
    total, left, right = 0.0, *intervals[0]
    for start, end in intervals[1:]:
        if start > right:
            total += right - left
            left, right = start, end
        else:
            right = max(right, end)
    return total + right - left


def analyze(spans: list[Span], diagnostics: list[str] | None = None, *, include_links: bool = True) -> dict[str, Any]:
    """Return a deterministic causal path and interval-based latency attribution.

    Path contributions are incremental timeline coverage in path order, so nested
    parent/child time is not counted twice. Gaps are elapsed path time without a
    selected span. Parallel overlap is the union of off-path work intersecting
    selected-path coverage; it is descriptive and does not inflate path duration.
    """
    messages = list(diagnostics or [])
    by_id = {span.span_id: span for span in spans}
    edges, graph_messages = build_graph(spans, include_links=include_links)
    messages.extend(graph_messages)
    indegree = {sid: 0 for sid in by_id}
    for targets in edges.values():
        for target in targets:
            indegree[target] += 1
    roots = sorted(sid for sid, degree in indegree.items() if degree == 0)
    ready = roots.copy()
    heapq.heapify(ready)
    order: list[str] = []
    while ready:
        sid = heapq.heappop(ready)
        order.append(sid)
        for target in sorted(edges[sid]):
            indegree[target] -= 1
            if indegree[target] == 0:
                heapq.heappush(ready, target)
    cyclic = sorted(set(by_id) - set(order))
    if cyclic:
        messages.append("cycle:" + ",".join(cyclic))
    undirected = {sid: set() for sid in by_id}
    for source, targets in edges.items():
        for target in targets:
            undirected[source].add(target)
            undirected[target].add(source)
    components = 0
    unseen = set(by_id)
    while unseen:
        components += 1
        stack = [min(unseen)]
        unseen.remove(stack[0])
        while stack:
            for neighbor in undirected[stack.pop()] & unseen:
                unseen.remove(neighbor)
                stack.append(neighbor)
    if components > 1:
        messages.append(f"disconnected_components:{components}")

    # Longest elapsed causal route, including idle gaps between linked spans.
    best: dict[str, float] = {}
    finish: dict[str, float] = {}
    successor: dict[str, str | None] = {}
    for sid in reversed(order):
        span = by_id[sid]
        children = [child for child in sorted(edges[sid]) if child in best]
        if children:
            child = min(children, key=lambda item: (-best[item], item))
            finish[sid] = max(span.end, finish[child])
            best[sid] = max(0.0, finish[sid] - span.start)
            successor[sid] = child
        else:
            finish[sid] = span.end
            best[sid] = span.duration
            successor[sid] = None
    root = min((sid for sid in roots if sid in best), key=lambda sid: (-best[sid], sid), default=None)
    path: list[str] = []
    cursor = root
    while cursor is not None:
        path.append(cursor)
        cursor = successor[cursor]
    path_intervals = [(by_id[sid].start, by_id[sid].end) for sid in path]
    path_coverage = _union_length(path_intervals)
    path_start = min((by_id[sid].start for sid in path), default=0.0)
    path_end = max((by_id[sid].end for sid in path), default=path_start)
    duration = max(0.0, path_end - path_start) if path else 0.0

    contributions: dict[str, float] = {}
    covered: list[tuple[float, float]] = []
    for sid in path:
        interval = (by_id[sid].start, by_id[sid].end)
        before = _union_length(covered)
        covered.append(interval)
        contributions[sid] = _union_length(covered) - before
    gaps = max(0.0, duration - path_coverage)
    off_path = [(span.start, span.end) for span in spans if span.span_id not in path]
    overlap = _union_length(
        [(max(a, c), min(b, d)) for a, b in path_intervals for c, d in off_path if min(b, d) > max(a, c)]
    )
    rankings = sorted(
        (
            {"span_id": sid, "contribution": value, "duration": by_id[sid].duration}
            for sid, value in contributions.items()
        ),
        key=lambda row: (-row["contribution"], row["span_id"]),
    )
    # Include all span IDs in rankings, with zero contribution for parallel/non-path work.
    ranked_ids = {row["span_id"] for row in rankings}
    rankings.extend(
        {"span_id": sid, "contribution": 0.0, "duration": by_id[sid].duration} for sid in by_id if sid not in ranked_ids
    )
    rankings.sort(key=lambda row: (-row["contribution"], row["span_id"]))
    trace_start = min((span.start for span in spans), default=0.0)
    trace_end = max((span.end for span in spans), default=trace_start)
    wall_clock = max(0.0, trace_end - trace_start)
    summed_duration = sum(span.duration for span in spans)
    structured = []
    for message in sorted(set(messages)):
        if message.startswith("cycle:"):
            structured.append({"code": "cycle", "span_ids": message.partition(":")[2].split(",")})
        elif message.startswith("negative_duration:"):
            structured.append({"code": "negative_duration", "span_id": message.partition(":")[2]})
        elif message.startswith("inconsistent_timestamps:"):
            structured.append({"code": "inconsistent_timestamps", "span_id": message.partition(":")[2]})
        elif message.startswith("invalid_timestamp:"):
            structured.append({"code": "invalid_timestamp", "span_id": message.partition(":")[2]})
        else:
            structured.append({"code": message.partition(":")[0], "message": message})
    return {
        "critical_path_duration": duration,
        "critical_path": path,
        "contributing_spans": path,
        "span_count": len(spans),
        "timing": {
            "wall_clock_duration": wall_clock,
            "summed_span_duration": summed_duration,
            "overlap_duration": max(0.0, summed_duration - _union_length(
                [(span.start, span.end) for span in spans]
            )),
            "critical_path_contribution": sum(contributions.values()),
        },
        "attribution": {
            "on_path_duration": path_coverage,
            "parallel_overlap": overlap,
            "unresolved_gaps": gaps,
            "contribution_total": sum(contributions.values()),
            "per_span": rankings,
            "per_service": _group_contributions(path, contributions, by_id, "service"),
            "per_operation": _group_contributions(path, contributions, by_id, "operation"),
        },
        "diagnostics": sorted(messages),
        "diagnostics_structured": structured,
    }


def _group_contributions(
    path: list[str], contributions: dict[str, float], by_id: dict[str, Span], field: str
) -> list[dict[str, Any]]:
    totals: dict[str, float] = {}
    for sid in path:
        key = getattr(by_id[sid], field)
        totals[key] = totals.get(key, 0.0) + contributions[sid]
    return [{field: key, "contribution": totals[key]} for key in sorted(totals)]


def aggregate_reports(reports: list[dict[str, Any]], *, tail_quantile: float = 0.95) -> dict[str, Any]:
    """Summarize causal contribution totals for the slowest traces."""
    if not reports or isinstance(tail_quantile, bool) or not 0 < tail_quantile <= 1:
        raise TraceInputError("reports must be non-empty and tail_quantile must be in (0, 1]")
    ordered = sorted(reports, key=lambda item: item["critical_path_duration"])
    cutoff_index = min(len(ordered) - 1, math.ceil((len(ordered) - 1) * tail_quantile))
    cutoff = ordered[cutoff_index]["critical_path_duration"]
    tail = [item for item in ordered if item["critical_path_duration"] >= cutoff]
    services: dict[str, float] = {}
    operations: dict[str, float] = {}
    for item in tail:
        for row in item["attribution"]["per_service"]:
            services[row["service"]] = services.get(row["service"], 0.0) + row["contribution"]
        for row in item["attribution"]["per_operation"]:
            operations[row["operation"]] = operations.get(row["operation"], 0.0) + row["contribution"]

    def rows(values: dict[str, float], field: str) -> list[dict[str, Any]]:
        return [
            {field: key, "contribution": values[key]} for key in sorted(values, key=lambda key: (-values[key], key))
        ]

    return {
        "trace_count": len(reports),
        "tail_quantile": tail_quantile,
        "tail_trace_count": len(tail),
        "tail_cutoff": cutoff,
        "tail_mean_duration": sum(item["critical_path_duration"] for item in tail) / len(tail),
        "per_service": rows(services, "service"),
        "per_operation": rows(operations, "operation"),
    }


def report(
    source: str | Path, *, max_bytes: int = 16 * 1024 * 1024, max_spans: int = 100_000, include_links: bool = True
) -> dict[str, Any]:
    path = Path(source)
    if max_bytes < 0 or path.stat().st_size > max_bytes:
        raise TraceInputError(f"input exceeds {max_bytes} bytes")
    spans, diagnostics = parse_trace(json.loads(path.read_text(encoding="utf-8")), max_spans=max_spans)
    return analyze(spans, diagnostics, include_links=include_links)
