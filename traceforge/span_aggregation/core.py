"""Bounded, deterministic aggregation for distributed trace spans.

The engine retains a normalized span graph up to explicit span, link, and
estimated-memory limits. ``max_memory_bytes`` applies to a conservative
estimate of retained graph state and its analysis workspace, not to Python's
process-wide resident set size.
"""

from __future__ import annotations

import copy
import heapq
import math
import sys
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from itertools import islice
from typing import Any

_MAX_IDENTIFIER_CHARS = 256
_MAX_CYCLE_IDS = 64
_SPAN_STATE_BYTES = 4096
_LINK_STATE_BYTES = 2048


@dataclass(frozen=True, slots=True)
class AggregationLimits:
    """Resource bounds for one trace graph."""

    max_spans: int = 100_000
    max_links: int = 200_000
    max_memory_bytes: int = 512 * 1024 * 1024
    max_diagnostics: int = 1_000

    def __post_init__(self) -> None:
        for name in ("max_spans", "max_links", "max_memory_bytes"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be a positive integer")
        if (isinstance(self.max_diagnostics, bool) or not isinstance(self.max_diagnostics, int)
                or self.max_diagnostics < 0):
            raise ValueError("max_diagnostics must be a nonnegative integer")


@dataclass(frozen=True, slots=True)
class Span:
    """A validated span used internally by the graph analysis."""

    span_id: str
    start: float
    end: float
    parent_id: str | None
    links: tuple[str, ...]
    service: str
    operation: str

    @property
    def duration(self) -> float:
        return self.end - self.start


class TraceInputError(ValueError):
    """Raised when an ingestion resource limit prevents further processing."""


def _valid_identifier(value: Any) -> bool:
    return (
        isinstance(value, str)
        and 0 < len(value) <= _MAX_IDENTIFIER_CHARS
        and all(ord(character) >= 32 for character in value)
    )


def _time_value(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        converted = float(value)
    except (OverflowError, ValueError):
        return None
    return converted if math.isfinite(converted) else None


def _bounded_text(value: Any) -> str | None:
    if (not isinstance(value, str) or not value or len(value) > _MAX_IDENTIFIER_CHARS
            or any(ord(character) < 32 for character in value)):
        return None
    return value


def _safe_add(left: float, right: float) -> float:
    if left >= sys.float_info.max - right:
        return sys.float_info.max
    return left + right


def _safe_difference(end: float, start: float) -> float:
    difference = end - start
    return difference if math.isfinite(difference) else sys.float_info.max


def _union_length(intervals: Iterable[tuple[float, float]]) -> float:
    ordered = sorted((start, end) for start, end in intervals if end > start)
    if not ordered:
        return 0.0
    total = 0.0
    left, right = ordered[0]
    for start, end in ordered[1:]:
        if start > right:
            total = _safe_add(total, _safe_difference(right, left))
            left, right = start, end
        else:
            right = max(right, end)
    return _safe_add(total, _safe_difference(right, left))


class _DiagnosticCollector:
    def __init__(self, limit: int, existing: list[dict[str, Any]], truncated: int = 0) -> None:
        self.limit = limit
        self.items = list(existing[:limit])
        self.truncated = truncated + max(0, len(existing) - limit)

    def add(self, code: str, **fields: Any) -> None:
        item = {"code": code, **fields}
        if len(self.items) < self.limit:
            self.items.append(item)
        else:
            self.truncated += 1

    def ordered(self) -> list[dict[str, Any]]:
        return sorted(self.items, key=lambda item: _diagnostic_key(item))


def _diagnostic_key(item: dict[str, Any]) -> str:
    # Diagnostic fields are strings, finite numbers, booleans, or bounded lists.
    import json

    return json.dumps(item, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


class SpanAggregationEngine:
    """Incrementally ingest spans and compute a bounded causal summary.

    Arrival order is preserved for duplicate-ID policy. The first occurrence
    of a syntactically valid ID owns that ID even when its interval is invalid.
    Call ``finish`` once ingestion is complete. Repeated calls return the same
    JSON-compatible result.
    """

    def __init__(self, limits: AggregationLimits = AggregationLimits(), *, include_links: bool = True) -> None:
        if not isinstance(limits, AggregationLimits):
            raise TypeError("limits must be an AggregationLimits instance")
        if not isinstance(include_links, bool):
            raise TypeError("include_links must be a boolean")
        self.limits = limits
        self.include_links = include_links
        self._spans: dict[str, Span] = {}
        self._seen_ids: set[str] = set()
        self._diagnostics: list[dict[str, Any]] = []
        self._diagnostics_truncated = 0
        self._rows_seen = 0
        self._link_count = 0
        self._estimated_memory_bytes = 0
        self._stopped = False
        self._finished = False
        self._result: dict[str, Any] | None = None

    @property
    def span_count(self) -> int:
        return len(self._spans)

    @property
    def estimated_memory_bytes(self) -> int:
        return self._estimated_memory_bytes

    def _diagnose(self, code: str, **fields: Any) -> None:
        item = {"code": code, **fields}
        if len(self._diagnostics) < self.limits.max_diagnostics:
            self._diagnostics.append(item)
        else:
            self._diagnostics_truncated += 1

    def _stop(self, code: str, **fields: Any) -> None:
        if not self._stopped:
            self._diagnose(code, **fields)
            self._stopped = True

    def add(self, row: Mapping[str, Any] | Any) -> bool:
        """Consume one record, returning whether a valid span was retained."""
        if self._finished:
            raise ValueError("cannot add spans after finish")
        if self._stopped:
            return False
        if self._rows_seen >= self.limits.max_spans:
            self._stop("span_limit_exceeded", limit=self.limits.max_spans)
            return False
        self._rows_seen += 1
        index = self._rows_seen
        if not isinstance(row, Mapping):
            self._diagnose("invalid_span", record=index, reason="not_object")
            return False

        raw_id = row.get("span_id", row.get("id"))
        if not _valid_identifier(raw_id):
            self._diagnose("invalid_span", record=index, reason="invalid_span_id")
            return False
        span_id = raw_id
        if span_id in self._seen_ids:
            self._diagnose("duplicate_span_id", span_id=span_id, record=index)
            return False

        start = _time_value(row.get("start", row.get("start_time")))
        end = _time_value(row.get("end", row.get("end_time")))
        if start is None or end is None:
            self._diagnose("invalid_timestamp", span_id=span_id)
            self._remember_invalid_id(span_id)
            return False
        duration = end - start
        if end < start or not math.isfinite(duration):
            self._diagnose("invalid_interval", span_id=span_id)
            self._remember_invalid_id(span_id)
            return False

        parent = row.get("parent_span_id", row.get("parent_id"))
        if parent is not None and not _valid_identifier(parent):
            self._diagnose("invalid_parent_id", span_id=span_id)
            parent = None

        service = _bounded_text(row.get("service", row.get("service_name", "unknown")))
        operation = _bounded_text(row.get("operation", row.get("name", "unknown")))
        if service is None:
            service = "unknown"
            self._diagnose("invalid_service", span_id=span_id)
        if operation is None:
            operation = "unknown"
            self._diagnose("invalid_operation", span_id=span_id)

        raw_links = row.get("links", [])
        if raw_links is None:
            raw_links = []
        if not isinstance(raw_links, (list, tuple)):
            self._diagnose("invalid_links", span_id=span_id)
            raw_links = []

        identifier_cost = 256 + 4 * len(span_id.encode("utf-8"))
        base_span_cost = _SPAN_STATE_BYTES + 4 * sum(
            len(value.encode("utf-8")) for value in (parent, service, operation) if value is not None
        )
        base_memory = identifier_cost + base_span_cost
        memory_remaining = self.limits.max_memory_bytes - self._estimated_memory_bytes - base_memory
        if memory_remaining < 0:
            self._stop("memory_limit_exceeded", limit=self.limits.max_memory_bytes)
            return False

        remaining_links = min(
            self.limits.max_links - self._link_count,
            memory_remaining // _LINK_STATE_BYTES,
        )
        inspect_limit = max(1, remaining_links + 1)
        candidates: set[str] = set()
        inspected = 0
        too_many_inputs = len(raw_links) > inspect_limit
        for raw_link in islice(raw_links, inspect_limit):
            inspected += 1
            if not _valid_identifier(raw_link):
                self._diagnose("invalid_link_id", span_id=span_id)
                continue
            candidates.add(raw_link)
        accepted_links = sorted(candidates)[:remaining_links]
        if len(candidates) > remaining_links or too_many_inputs:
            self._diagnose("link_limit_exceeded", span_id=span_id, limit=self.limits.max_links)

        extra_memory = base_memory + _LINK_STATE_BYTES * len(accepted_links)
        if self._estimated_memory_bytes + extra_memory > self.limits.max_memory_bytes:
            self._stop("memory_limit_exceeded", limit=self.limits.max_memory_bytes)
            return False

        self._seen_ids.add(span_id)
        self._spans[span_id] = Span(span_id, start, end, parent, tuple(accepted_links), service, operation)
        self._link_count += len(accepted_links)
        self._estimated_memory_bytes += extra_memory
        return True

    def _remember_invalid_id(self, span_id: str) -> None:
        cost = 256 + 4 * len(span_id.encode("utf-8"))
        if self._estimated_memory_bytes + cost > self.limits.max_memory_bytes:
            self._stop("memory_limit_exceeded", limit=self.limits.max_memory_bytes)
            return
        self._seen_ids.add(span_id)
        self._estimated_memory_bytes += cost

    def finish(self) -> dict[str, Any]:
        """Analyze the retained graph and return a deterministic JSON report."""
        if self._result is not None:
            return copy.deepcopy(self._result)
        self._finished = True
        diagnostics = _DiagnosticCollector(
            self.limits.max_diagnostics, self._diagnostics, self._diagnostics_truncated
        )
        spans = self._spans
        by_id = spans
        parent_children: dict[str, list[str]] = {span_id: [] for span_id in by_id}
        successors: dict[str, set[str]] = {span_id: set() for span_id in by_id}

        for span in spans.values():
            if span.parent_id is not None:
                parent = by_id.get(span.parent_id)
                if parent is None:
                    code = "invalid_parent_target" if span.parent_id in self._seen_ids else "missing_parent"
                    diagnostics.add(code, span_id=span.span_id, parent_id=span.parent_id)
                else:
                    parent_children[parent.span_id].append(span.span_id)
                    if span.start < parent.start:
                        diagnostics.add(
                            "child_starts_before_parent", span_id=span.span_id, parent_id=parent.span_id
                        )
                    if span.end > parent.end:
                        diagnostics.add(
                            "child_ends_after_parent", span_id=span.span_id, parent_id=parent.span_id
                        )
                    successors[parent.span_id].add(span.span_id)

            for linked_id in span.links:
                linked = by_id.get(linked_id)
                if linked is None:
                    code = "invalid_link_target" if linked_id in self._seen_ids else "missing_link"
                    diagnostics.add(code, span_id=span.span_id, linked_span_id=linked_id)
                elif span.start < linked.start:
                    diagnostics.add(
                        "link_timestamp_order", span_id=span.span_id, linked_span_id=linked.span_id
                    )
                if self.include_links and linked is not None:
                    successors[linked_id].add(span.span_id)

        for child_ids in parent_children.values():
            child_ids.sort()

        cycle_components = _cyclic_components(successors)
        cyclic_nodes: set[str] = set()
        for component in cycle_components:
            cyclic_nodes.update(component)
            diagnostics.add(
                "cycle",
                span_ids=component[:_MAX_CYCLE_IDS],
                span_count=len(component),
            )

        active_nodes = sorted(set(by_id) - cyclic_nodes)
        active_set = set(active_nodes)
        active_successors = {
            span_id: sorted(child for child in successors[span_id] if child in active_set)
            for span_id in active_nodes
        }
        order = _topological_order(active_nodes, active_successors)
        # Removing complete cyclic components leaves a DAG. Keep this guard as
        # a bounded diagnostic in case a future edge source violates that rule.
        if len(order) != len(active_nodes):
            stranded = sorted(active_set - set(order))
            diagnostics.add("cycle_residual", span_ids=stranded[:_MAX_CYCLE_IDS], span_count=len(stranded))
            active_nodes = order
            active_set = set(order)
            active_successors = {
                span_id: [child for child in active_successors[span_id] if child in active_set]
                for span_id in active_nodes
            }

        component_count = _component_count(sorted(by_id), successors)
        if component_count > 1:
            diagnostics.add("disconnected_components", count=component_count)

        path = _critical_path(active_nodes, active_successors, by_id, order)
        path_ids = set(path)
        path_intervals = [(by_id[span_id].start, by_id[span_id].end) for span_id in path]
        off_path_intervals = [
            (span.start, span.end) for span_id, span in by_id.items() if span_id not in path_ids
        ]
        path_covered = _union_length(path_intervals)
        path_start = min((start for start, _ in path_intervals), default=0.0)
        path_end = max((end for _, end in path_intervals), default=path_start)
        path_elapsed = _safe_difference(path_end, path_start) if path else 0.0
        path_gaps = max(0.0, path_elapsed - path_covered)
        off_path_overlap = max(
            0.0,
            _safe_add(
                _union_length(path_intervals),
                _union_length(off_path_intervals),
            ) - _union_length([*path_intervals, *off_path_intervals]),
        )

        path_time = _attribute_path_time(path, by_id)
        inclusive_by_id = {span_id: span.duration for span_id, span in by_id.items()}
        self_by_id: dict[str, float] = {}
        for span_id, span in by_id.items():
            child_intervals = [
                (max(span.start, by_id[child_id].start), min(span.end, by_id[child_id].end))
                for child_id in parent_children[span_id]
            ]
            child_union = _union_length(child_intervals)
            self_by_id[span_id] = max(0.0, span.duration - child_union)

        per_span = [
            {
                "span_id": span_id,
                "service": span.service,
                "operation": span.operation,
                "inclusive_time": inclusive_by_id[span_id],
                "self_time": self_by_id[span_id],
                "critical_path_time": path_time.get(span_id, 0.0),
            }
            for span_id, span in by_id.items()
        ]
        per_span.sort(
            key=lambda item: (
                -item["critical_path_time"], -item["self_time"], -item["inclusive_time"], item["span_id"]
            )
        )
        per_service = _group_attribution(by_id, inclusive_by_id, self_by_id, path_time, "service")
        per_operation = _group_attribution(by_id, inclusive_by_id, self_by_id, path_time, "operation")

        intervals = [(span.start, span.end) for span in by_id.values()]
        trace_start = min((span.start for span in by_id.values()), default=0.0)
        trace_end = max((span.end for span in by_id.values()), default=trace_start)
        wall_clock = _safe_difference(trace_end, trace_start) if by_id else 0.0
        summed_inclusive = _sum(inclusive_by_id.values())
        union_duration = _union_length(intervals)
        total_self = _sum(self_by_id.values())
        diagnostics_ordered = diagnostics.ordered()

        self._result = {
            "span_count": len(by_id),
            "link_count": self._link_count,
            "critical_path": path,
            "critical_path_duration": path_elapsed,
            "critical_path_timing": {
                "elapsed_duration": path_elapsed,
                "covered_duration": path_covered,
                "unresolved_gaps": path_gaps,
                "off_path_overlap_duration": off_path_overlap,
                "disconnected_components": component_count,
            },
            "timing": {
                "wall_clock_duration": wall_clock,
                "summed_inclusive_time": summed_inclusive,
                "union_duration": union_duration,
                "overlap_duration": max(0.0, summed_inclusive - union_duration),
                "inclusive_time_total": summed_inclusive,
                "self_time_total": total_self,
            },
            "per_span": per_span,
            "per_service": per_service,
            "per_operation": per_operation,
            "diagnostics": diagnostics_ordered,
            "diagnostics_truncated": diagnostics.truncated,
            "limits": {
                "max_spans": self.limits.max_spans,
                "max_links": self.limits.max_links,
                "max_memory_bytes": self.limits.max_memory_bytes,
                "max_diagnostics": self.limits.max_diagnostics,
                "estimated_memory_bytes": self._estimated_memory_bytes,
            },
        }
        return copy.deepcopy(self._result)


def _sum(values: Iterable[float]) -> float:
    total = 0.0
    for value in values:
        total = _safe_add(total, value)
    return total


def _group_attribution(
    spans: dict[str, Span],
    inclusive: dict[str, float],
    self_time: dict[str, float],
    path_time: dict[str, float],
    field: str,
) -> list[dict[str, Any]]:
    totals: dict[str, dict[str, Any]] = {}
    for span_id, span in spans.items():
        key = getattr(span, field)
        row = totals.setdefault(
            key,
            {field: key, "span_count": 0, "inclusive_time": 0.0, "self_time": 0.0, "critical_path_time": 0.0},
        )
        row["span_count"] += 1
        row["inclusive_time"] = _safe_add(row["inclusive_time"], inclusive[span_id])
        row["self_time"] = _safe_add(row["self_time"], self_time[span_id])
        row["critical_path_time"] = _safe_add(row["critical_path_time"], path_time.get(span_id, 0.0))
    return sorted(
        totals.values(),
        key=lambda item: (
            -item["critical_path_time"], -item["self_time"], -item["inclusive_time"], item[field]
        ),
    )


def _critical_path(
    nodes: list[str], successors: dict[str, list[str]], spans: dict[str, Span], order: list[str]
) -> list[str]:
    if not nodes:
        return []
    best_end: dict[str, float] = {}
    best_start: dict[str, float] = {}
    next_span: dict[str, str | None] = {}
    best_elapsed: dict[str, float] = {}
    for span_id in reversed(order):
        span = spans[span_id]
        chosen: str | None = None
        path_end = span.end
        path_start = span.start
        for child_id in successors[span_id]:
            candidate_end = max(span.end, best_end[child_id])
            candidate_start = min(span.start, best_start[child_id])
            candidate_elapsed = _safe_difference(candidate_end, candidate_start)
            if (chosen is None or candidate_elapsed > best_elapsed[span_id]
                    or (candidate_elapsed == best_elapsed[span_id] and child_id < chosen)):
                chosen = child_id
                path_end = candidate_end
                path_start = candidate_start
                best_elapsed[span_id] = candidate_elapsed
        if chosen is None:
            best_elapsed[span_id] = span.duration
        else:
            best_elapsed[span_id] = _safe_difference(path_end, path_start)
        best_end[span_id] = path_end
        best_start[span_id] = path_start
        next_span[span_id] = chosen

    indegree = {span_id: 0 for span_id in nodes}
    for targets in successors.values():
        for target in targets:
            if target in indegree:
                indegree[target] += 1
    roots = [span_id for span_id in nodes if indegree[span_id] == 0]
    root = min(roots, key=lambda span_id: (-best_elapsed[span_id], span_id))
    result: list[str] = []
    cursor: str | None = root
    while cursor is not None:
        result.append(cursor)
        cursor = next_span[cursor]
    return result


def _topological_order(nodes: list[str], successors: dict[str, list[str]]) -> list[str]:
    indegree = {span_id: 0 for span_id in nodes}
    for targets in successors.values():
        for target in targets:
            indegree[target] += 1
    ready = [span_id for span_id, degree in indegree.items() if degree == 0]
    heapq.heapify(ready)
    result: list[str] = []
    while ready:
        span_id = heapq.heappop(ready)
        result.append(span_id)
        for child in successors[span_id]:
            indegree[child] -= 1
            if indegree[child] == 0:
                heapq.heappush(ready, child)
    return result


def _cyclic_components(successors: dict[str, set[str]]) -> list[list[str]]:
    """Find cyclic strongly connected components without recursive DFS."""
    reverse: dict[str, list[str]] = {span_id: [] for span_id in successors}
    for span_id, targets in successors.items():
        for target in targets:
            reverse[target].append(span_id)
    for parents in reverse.values():
        parents.sort()

    visited: set[str] = set()
    finish_order: list[str] = []
    for start in sorted(successors):
        if start in visited:
            continue
        visited.add(start)
        stack: list[tuple[str, Any]] = [(start, iter(sorted(successors[start])))]
        while stack:
            span_id, children = stack[-1]
            try:
                child = next(children)
            except StopIteration:
                finish_order.append(span_id)
                stack.pop()
                continue
            if child not in visited:
                visited.add(child)
                stack.append((child, iter(sorted(successors[child]))))

    visited.clear()
    components: list[list[str]] = []
    for start in reversed(finish_order):
        if start in visited:
            continue
        component: list[str] = []
        stack = [start]
        visited.add(start)
        while stack:
            span_id = stack.pop()
            component.append(span_id)
            for parent in reverse[span_id]:
                if parent not in visited:
                    visited.add(parent)
                    stack.append(parent)
        component.sort()
        if len(component) > 1 or component[0] in successors[component[0]]:
            components.append(component)
    return sorted(components, key=lambda component: component[0])


def _component_count(nodes: list[str], successors: dict[str, list[str]]) -> int:
    if not nodes:
        return 0
    neighbors: dict[str, set[str]] = {span_id: set() for span_id in nodes}
    for parent, children in successors.items():
        for child in children:
            neighbors[parent].add(child)
            neighbors[child].add(parent)
    unseen = set(nodes)
    count = 0
    while unseen:
        count += 1
        start = min(unseen)
        unseen.remove(start)
        stack = [start]
        while stack:
            current = stack.pop()
            reached = neighbors[current] & unseen
            unseen.difference_update(reached)
            stack.extend(reached)
    return count


def _attribute_path_time(path: list[str], spans: dict[str, Span]) -> dict[str, float]:
    """Allocate covered path time to its deepest active span at each instant."""
    rank = {span_id: index for index, span_id in enumerate(path)}
    starts: dict[float, list[str]] = defaultdict(list)
    ends: dict[float, list[str]] = defaultdict(list)
    boundaries: set[float] = set()
    for span_id in path:
        span = spans[span_id]
        if span.end <= span.start:
            continue
        starts[span.start].append(span_id)
        ends[span.end].append(span_id)
        boundaries.update((span.start, span.end))
    ordered = sorted(boundaries)
    active: set[str] = set()
    heap: list[tuple[int, str]] = []
    totals = {span_id: 0.0 for span_id in path}
    for index, start in enumerate(ordered[:-1]):
        for span_id in ends.get(start, ()):
            active.discard(span_id)
        for span_id in starts.get(start, ()):
            active.add(span_id)
            heapq.heappush(heap, (-rank[span_id], span_id))
        while heap and heap[0][1] not in active:
            heapq.heappop(heap)
        end = ordered[index + 1]
        if heap and end > start:
            winner = heap[0][1]
            totals[winner] = _safe_add(totals[winner], _safe_difference(end, start))
    return totals


def aggregate_spans(
    rows: Iterable[Mapping[str, Any]],
    *,
    limits: AggregationLimits = AggregationLimits(),
    include_links: bool = True,
) -> dict[str, Any]:
    """Stream rows through a bounded engine and return its deterministic report."""
    engine = SpanAggregationEngine(limits, include_links=include_links)
    for row in rows:
        if not engine.add(row) and engine._stopped:
            break
    return engine.finish()

