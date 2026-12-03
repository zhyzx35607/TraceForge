"""Bounded span ingestion, graph diagnostics, and latency attribution."""

from __future__ import annotations

import heapq
import json
import math
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO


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


def _union_length(intervals: Iterable[tuple[float, float]]) -> float:
    ordered = sorted((start, end) for start, end in intervals if end > start)
    total = 0.0
    if not ordered:
        return total
    left, right = ordered[0]
    for start, end in ordered[1:]:
        if start > right:
            total += right - left
            left, right = start, end
        else:
            right = max(right, end)
    return total + right - left


def ingest_jsonl(
    stream: TextIO, *, max_spans: int = 100_000, max_bytes: int = 64 * 1024 * 1024,
    max_memory_bytes: int = 128 * 1024 * 1024, max_diagnostics: int = 1_000,
) -> tuple[list[Span], list[dict[str, Any]]]:
    """Read one span object per line while enforcing input and diagnostic bounds."""
    if any(isinstance(value, bool) or not isinstance(value, int) or value < 1
           for value in (max_spans, max_bytes, max_memory_bytes, max_diagnostics)):
        raise ValueError("limits must be positive integers")
    spans: list[Span] = []
    diagnostics: list[dict[str, Any]] = []
    seen: set[str] = set()
    bytes_read = 0
    estimated_memory = 0

    def add(code: str, **fields: Any) -> None:
        if len(diagnostics) < max_diagnostics:
            diagnostics.append({"code": code, **fields})

    line_no = 0
    while True:
        line = stream.readline(max_bytes - bytes_read + 1)
        if not line:
            break
        line_no += 1
        bytes_read += len(line.encode("utf-8"))
        if bytes_read > max_bytes:
            add("byte_limit_exceeded", limit=max_bytes)
            break
        if len(spans) >= max_spans:
            add("span_limit_exceeded", limit=max_spans)
            break
        estimated_memory += len(line.encode("utf-8")) * 2 + 1_024
        if estimated_memory > max_memory_bytes:
            add("memory_limit_exceeded", limit=max_memory_bytes)
            break
        try:
            row = json.loads(line)
        except (json.JSONDecodeError, TypeError):
            add("malformed_json", line=line_no)
            continue
        if not isinstance(row, dict):
            add("invalid_span", line=line_no, reason="not_object")
            continue
        sid = row.get("span_id", row.get("id"))
        if not isinstance(sid, str) or not sid or len(sid) > 256:
            add("invalid_span_id", line=line_no)
            continue
        if sid in seen:
            add("duplicate_span_id", span_id=sid)
            continue
        start, end = row.get("start"), row.get("end")
        if (isinstance(start, bool) or isinstance(end, bool) or
                not isinstance(start, (int, float)) or not isinstance(end, (int, float)) or
                not math.isfinite(start) or not math.isfinite(end) or end < start):
            add("invalid_interval", span_id=sid)
            continue
        parent = row.get("parent_id", row.get("parent_span_id"))
        if parent is not None and (not isinstance(parent, str) or not parent or len(parent) > 256):
            add("invalid_parent_id", span_id=sid)
            parent = None
        raw_links = row.get("links", [])
        links: list[str] = []
        if isinstance(raw_links, list):
            for link in raw_links:
                if isinstance(link, str) and link and len(link) <= 256:
                    links.append(link)
                else:
                    add("invalid_link", span_id=sid)
        else:
            add("invalid_links", span_id=sid)
        service, operation = row.get("service", "unknown"), row.get("operation", row.get("name", "unknown"))
        spans.append(Span(sid, float(start), float(end), parent, tuple(sorted(set(links))),
                          service if isinstance(service, str) and service else "unknown",
                          operation if isinstance(operation, str) and operation else "unknown"))
        estimated_memory += len(links) * 256 + len(sid) * 4
        if estimated_memory > max_memory_bytes:
            spans.pop()
            add("memory_limit_exceeded", limit=max_memory_bytes)
            break
        seen.add(sid)
    if len(diagnostics) == max_diagnostics:
        diagnostics[-1] = {"code": "diagnostics_truncated", "limit": max_diagnostics}
    return spans, diagnostics


def analyze(spans: list[Span], diagnostics: list[dict[str, Any]] | None = None, *,
            max_spans: int = 100_000) -> dict[str, Any]:
    """Analyze a trace using parent edges for path selection and links for validation."""
    if isinstance(max_spans, bool) or max_spans < 1 or len(spans) > max_spans:
        raise ValueError(f"span count exceeds limit {max_spans}")
    messages = list(diagnostics or [])
    by_id = {span.span_id: span for span in spans}
    children: dict[str, list[str]] = {sid: [] for sid in by_id}
    parent_edges: list[tuple[str, str]] = []
    undirected: dict[str, set[str]] = {sid: set() for sid in by_id}
    for span in sorted(spans, key=lambda item: item.span_id):
        refs = [(span.parent_id, "missing_parent")] if span.parent_id else []
        refs.extend((link, "missing_link") for link in span.links)
        for ref, missing_code in refs:
            if ref not in by_id:
                messages.append({"code": missing_code, "span_id": span.span_id, "reference": ref})
            elif span.parent_id == ref:
                if span.start < by_id[ref].start:
                    messages.append({"code": "timestamp_order", "span_id": span.span_id,
                                     "parent_id": ref, "relation": "starts_before_parent"})
                elif span.end > by_id[ref].end:
                    messages.append({"code": "timestamp_order", "span_id": span.span_id,
                                     "parent_id": ref, "relation": "ends_after_parent"})
                children[ref].append(span.span_id)
                parent_edges.append((ref, span.span_id))
                undirected[ref].add(span.span_id)
                undirected[span.span_id].add(ref)
        for link in span.links:
            if link in by_id and span.start < by_id[link].start:
                messages.append({"code": "timestamp_order_link", "span_id": span.span_id, "link_id": link})

    indegree = {sid: 0 for sid in by_id}
    for _, child in parent_edges:
        indegree[child] += 1
    ready = [sid for sid, count in indegree.items() if count == 0]
    heapq.heapify(ready)
    order: list[str] = []
    while ready:
        sid = heapq.heappop(ready)
        order.append(sid)
        for child in sorted(children[sid]):
            indegree[child] -= 1
            if indegree[child] == 0:
                heapq.heappush(ready, child)
    cyclic_ids: set[str] = set()
    finished: set[str] = set()
    for sid in sorted(by_id):
        trail: list[str] = []
        positions: dict[str, int] = {}
        cursor: str | None = sid
        while cursor in by_id and cursor not in finished:
            if cursor in positions:
                cyclic_ids.update(trail[positions[cursor]:])
                break
            positions[cursor] = len(trail)
            trail.append(cursor)
            cursor = by_id[cursor].parent_id
        finished.update(trail)
    cyclic = sorted(cyclic_ids)
    if cyclic:
        messages.append({"code": "cycle", "span_ids": cyclic})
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
        messages.append({"code": "disconnected_components", "count": components})

    # Cyclic vertices are excluded from dynamic programming, but remain reported.
    valid_order = [sid for sid in order if sid not in cyclic]
    best: dict[str, float] = {}
    next_child: dict[str, str | None] = {}
    for sid in reversed(valid_order):
        span = by_id[sid]
        candidates = [child for child in children[sid] if child in best]
        chosen = min(candidates, key=lambda child: (-best[child], child), default=None)
        next_child[sid] = chosen
        best[sid] = max(span.duration, by_id[chosen].end - span.start) if chosen else span.duration
    roots = [sid for sid in valid_order if by_id[sid].parent_id not in by_id]
    root = min(roots, key=lambda sid: (-best[sid], sid), default=None)
    path: list[str] = []
    while root is not None:
        path.append(root)
        root = next_child[root]
    path_duration = max((by_id[sid].end for sid in path), default=0.0) - min(
        (by_id[sid].start for sid in path), default=0.0)

    inclusive = {sid: span.duration for sid, span in by_id.items()}
    self_time: dict[str, float] = {}
    for sid, span in by_id.items():
        child_intervals = [(max(span.start, by_id[c].start), min(span.end, by_id[c].end))
                           for c in children[sid] if c in by_id]
        self_time[sid] = max(0.0, span.duration - _union_length(child_intervals))

    def aggregate(field: str, values: dict[str, float]) -> list[dict[str, Any]]:
        totals: dict[str, float] = {}
        for sid, value in values.items():
            key = getattr(by_id[sid], field)
            totals[key] = totals.get(key, 0.0) + value
        return [{field: key, "duration": totals[key]} for key in sorted(totals, key=lambda k: (-totals[k], k))]

    path_coverage = _union_length((by_id[sid].start, by_id[sid].end) for sid in path)
    report = {
        "span_count": len(spans), "critical_path": path, "critical_path_duration": max(0.0, path_duration),
        "critical_path_covered_duration": path_coverage,
        "inclusive_duration_total": sum(inclusive.values()), "self_duration_total": sum(self_time.values()),
        "spans": [{"span_id": sid, "inclusive_duration": inclusive[sid], "self_duration": self_time[sid]}
                  for sid in sorted(by_id)],
        "per_service": aggregate("service", self_time), "per_operation": aggregate("operation", self_time),
        "diagnostics": sorted(messages, key=lambda item: json.dumps(item, sort_keys=True, separators=(",", ":"))),
    }
    return report


def report(source: str | Path, *, max_spans: int = 100_000, max_bytes: int = 64 * 1024 * 1024,
           max_memory_bytes: int = 128 * 1024 * 1024, max_diagnostics: int = 1_000) -> dict[str, Any]:
    path = Path(source)
    if path.stat().st_size > max_bytes:
        raise ValueError(f"input exceeds byte limit {max_bytes}")
    with path.open(encoding="utf-8") as stream:
        spans, diagnostics = ingest_jsonl(stream, max_spans=max_spans, max_bytes=max_bytes,
                                          max_memory_bytes=max_memory_bytes,
                                          max_diagnostics=max_diagnostics)
    return analyze(spans, diagnostics, max_spans=max_spans)
