"""Event-level dependency graph construction for critical-path analysis."""

from __future__ import annotations

import math
from dataclasses import dataclass
from itertools import pairwise
from typing import Literal

from .input import CausalLink, TraceSpan


@dataclass(frozen=True, order=True, slots=True)
class EventNode:
    """A span boundary or a measured exclusive-time interval boundary."""

    span_id: str
    phase: Literal["start", "end", "work_start", "work_end"]
    ordinal: int = 0


@dataclass(frozen=True, slots=True)
class DependencyEdge:
    """A directed relation, with measured work and inferred waiting kept apart."""

    source: EventNode
    target: EventNode
    kind: str
    measured_duration: float = 0.0
    inferred_wait: float = 0.0


@dataclass(frozen=True, slots=True)
class ClockSkewFinding:
    """A raw timestamp contradiction on a declared dependency."""

    code: str
    source_span_id: str
    target_span_id: str
    source_timestamp: float
    target_timestamp: float

    def as_dict(self) -> dict[str, str | float]:
        return {
            "code": self.code,
            "source_span_id": self.source_span_id,
            "target_span_id": self.target_span_id,
            "source_timestamp": self.source_timestamp,
            "target_timestamp": self.target_timestamp,
        }


@dataclass(frozen=True, slots=True)
class DependencyGraph:
    """A deterministic weighted event DAG candidate and its diagnostics."""

    nodes: tuple[EventNode, ...]
    edges: tuple[DependencyEdge, ...]
    exclusive_intervals: dict[str, tuple[tuple[float, float], ...]]
    diagnostics: tuple[dict[str, object], ...]
    clock_skew_findings: tuple[ClockSkewFinding, ...]


def _finite_time(value: object) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _subtract_intervals(
    start: float,
    end: float,
    excluded: list[tuple[float, float]],
) -> tuple[tuple[float, float], ...]:
    clipped = sorted(
        (max(start, left), min(end, right)) for left, right in excluded if min(end, right) > max(start, left)
    )
    if end <= start:
        return ()
    merged: list[tuple[float, float]] = []
    for left, right in clipped:
        if merged and left <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], right))
        else:
            merged.append((left, right))
    result: list[tuple[float, float]] = []
    cursor = start
    for left, right in merged:
        if cursor < left:
            result.append((cursor, left))
        cursor = max(cursor, right)
    if cursor < end:
        result.append((cursor, end))
    return tuple(result)


def build_dependency_graph(
    spans: list[TraceSpan],
    *,
    causal_links: list[CausalLink] | None = None,
    include_links: bool = True,
    max_spans: int = 100_000,
) -> DependencyGraph:
    """Build start/end synchronization and exclusive-interval work edges.

    A parent starts before each child starts and completes after every child
    completes. Sibling spans receive no ordering edge by their parent relation.
    Causal links run from the source end to the target start. The measured work
    on a parent is split around the union of its direct child intervals, which
    lets a path include one parallel child branch without counting sibling time
    as serial execution.
    """
    if (
        not isinstance(spans, list)
        or isinstance(max_spans, bool)
        or not isinstance(max_spans, int)
        or max_spans < 0
        or len(spans) > max_spans
    ):
        raise ValueError(f"spans must be an array with at most {max_spans} entries")

    all_by_id = {span.span_id: span for span in spans}
    if len(all_by_id) != len(spans):
        raise ValueError("spans must have unique identifiers")

    diagnostics: list[dict[str, object]] = []
    invalid_ids: set[str] = set()
    for span in spans:
        if not _finite_time(span.start) or not _finite_time(span.end):
            diagnostics.append({"code": "invalid_timestamp", "span_id": span.span_id})
            invalid_ids.add(span.span_id)
        elif span.end < span.start or not math.isfinite(float(span.end) - float(span.start)):
            diagnostics.append({"code": "invalid_interval", "span_id": span.span_id})
            invalid_ids.add(span.span_id)
    by_id = {span_id: span for span_id, span in all_by_id.items() if span_id not in invalid_ids}

    children: dict[str, list[str]] = {span_id: [] for span_id in by_id}
    skew: list[ClockSkewFinding] = []
    edges: set[DependencyEdge] = set()
    nodes: set[EventNode] = set()

    def event(span_id: str, phase: Literal["start", "end", "work_start", "work_end"], ordinal: int = 0) -> EventNode:
        node = EventNode(span_id, phase, ordinal)
        nodes.add(node)
        return node

    for span in by_id.values():
        event(span.span_id, "start")
        event(span.span_id, "end")
        edges.add(DependencyEdge(event(span.span_id, "start"), event(span.span_id, "end"), "span_boundary"))
        if span.parent_id is not None:
            parent = by_id.get(span.parent_id)
            if parent is None:
                diagnostics.append(
                    {
                        "code": "missing_parent",
                        "span_id": span.span_id,
                        "parent_span_id": span.parent_id,
                    }
                )
            else:
                children[parent.span_id].append(span.span_id)
                edges.add(
                    DependencyEdge(event(parent.span_id, "start"), event(span.span_id, "start"), "parent_start_sync")
                )
                edges.add(DependencyEdge(event(span.span_id, "end"), event(parent.span_id, "end"), "parent_end_sync"))
                if span.start < parent.start:
                    skew.append(
                        ClockSkewFinding(
                            "child_starts_before_parent",
                            parent.span_id,
                            span.span_id,
                            float(parent.start),
                            float(span.start),
                        )
                    )
                if span.end > parent.end:
                    skew.append(
                        ClockSkewFinding(
                            "child_ends_after_parent",
                            span.span_id,
                            parent.span_id,
                            float(span.end),
                            float(parent.end),
                        )
                    )

    exclusive_intervals: dict[str, tuple[tuple[float, float], ...]] = {}
    for span in by_id.values():
        child_intervals = [
            (float(by_id[child_id].start), float(by_id[child_id].end)) for child_id in children[span.span_id]
        ]
        intervals = _subtract_intervals(float(span.start), float(span.end), child_intervals)
        exclusive_intervals[span.span_id] = intervals
        work_nodes: list[tuple[EventNode, EventNode, float, float]] = []
        for ordinal, (left, right) in enumerate(intervals):
            work_start = event(span.span_id, "work_start", ordinal)
            work_end = event(span.span_id, "work_end", ordinal)
            edges.add(DependencyEdge(work_start, work_end, "exclusive_interval", right - left))
            work_nodes.append((work_start, work_end, left, right))

        for work_start, _work_end, _left, _right in work_nodes:
            edges.add(DependencyEdge(event(span.span_id, "start"), work_start, "span_work_start"))
        for _work_start, work_end, _left, _right in work_nodes:
            edges.add(DependencyEdge(work_end, event(span.span_id, "end"), "span_work_end"))
        for previous, following in pairwise(work_nodes):
            edges.add(DependencyEdge(previous[1], following[0], "parent_exclusive_order"))

        for child_id in children[span.span_id]:
            child = by_id[child_id]
            for work_start, work_end, left, right in work_nodes:
                if right <= float(child.start):
                    edges.add(DependencyEdge(work_end, event(child_id, "start"), "parent_work_before_child"))
                if float(child.end) <= left:
                    edges.add(DependencyEdge(event(child_id, "end"), work_start, "parent_work_after_child"))

    for span in by_id.values():
        for source_id in span.links:
            if not include_links:
                continue
            source = by_id.get(source_id)
            if source is None:
                diagnostics.append(
                    {
                        "code": "missing_link_reference",
                        "source_span_id": source_id,
                        "target_span_id": span.span_id,
                        "missing_span_ids": [source_id],
                    }
                )
                continue
            if source.end > span.start:
                skew.append(
                    ClockSkewFinding(
                        "causal_link_time_overlap",
                        source.span_id,
                        span.span_id,
                        float(source.end),
                        float(span.start),
                    )
                )
                inferred_wait = 0.0
            else:
                inferred_wait = float(span.start - source.end)
            edges.add(
                DependencyEdge(
                    event(source.span_id, "end"),
                    event(span.span_id, "start"),
                    "causal_link",
                    inferred_wait=inferred_wait,
                )
            )

    if include_links:
        for link in causal_links or []:
            if link.kind not in {"causal", "follows", "causes", "awaits"}:
                diagnostics.append({"code": "unsupported_link_kind", "kind": link.kind})
                continue
            source = by_id.get(link.source_span_id)
            target = by_id.get(link.target_span_id)
            if source is None or target is None:
                missing = sorted(
                    span_id
                    for span_id, span in (
                        (link.source_span_id, source),
                        (link.target_span_id, target),
                    )
                    if span is None
                )
                diagnostics.append(
                    {
                        "code": "missing_link_reference",
                        "source_span_id": link.source_span_id,
                        "target_span_id": link.target_span_id,
                        "missing_span_ids": missing,
                    }
                )
                continue
            if source.end > target.start:
                skew.append(
                    ClockSkewFinding(
                        "causal_link_time_overlap",
                        source.span_id,
                        target.span_id,
                        float(source.end),
                        float(target.start),
                    )
                )
                inferred_wait = 0.0
            else:
                inferred_wait = float(target.start - source.end)
            edges.add(
                DependencyEdge(
                    event(source.span_id, "end"),
                    event(target.span_id, "start"),
                    "causal_link",
                    inferred_wait=inferred_wait,
                )
            )

    diagnostics.sort(key=lambda item: (str(item.get("code", "")), repr(sorted(item.items()))))
    skew = sorted(
        set(skew),
        key=lambda item: (
            item.code,
            item.source_span_id,
            item.target_span_id,
            item.source_timestamp,
            item.target_timestamp,
        ),
    )
    return DependencyGraph(
        nodes=tuple(sorted(nodes)),
        edges=tuple(sorted(edges, key=lambda edge: (edge.source, edge.target, edge.kind))),
        exclusive_intervals=exclusive_intervals,
        diagnostics=tuple(diagnostics),
        clock_skew_findings=tuple(skew),
    )
