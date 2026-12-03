"""Causality-aware critical-path reconstruction and latency attribution."""

from __future__ import annotations

import heapq
import json
import math
from collections import defaultdict
from itertools import pairwise
from pathlib import Path
from typing import Any

from .graph import DependencyEdge, EventNode, build_dependency_graph
from .input import CausalLink, TraceInputError, parse_input
from .input import TraceSpan as Span

_SUPPORTED_LINK_KINDS = {"causal", "follows", "causes", "awaits"}
_FATAL_CODES = {
    "cycle",
    "duplicate_span",
    "invalid_interval",
    "invalid_link",
    "invalid_links",
    "invalid_link_reference",
    "invalid_span",
    "invalid_timestamp",
    "inconsistent_timestamps",
    "negative_duration",
    "causal_link_time_overlap",
    "cross_trace_link",
    "ambiguous_link_reference",
    "missing_link_reference",
    "missing_parent",
    "mixed_timestamp_units",
    "unsupported_link_kind",
}


def _finite_timestamp(value: object) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _message_from_diagnostic(item: dict[str, Any]) -> str:
    code = str(item.get("code", "input_error"))
    if code == "duplicate_span":
        return f"duplicate_span:{item.get('span_id', '')}"
    if code == "missing_parent":
        return f"missing_parent:{item.get('span_id', '')}:{item.get('parent_span_id', '')}"
    if code == "missing_link_reference":
        return f"missing_link:{item.get('target_span_id', '')}:{','.join(item.get('missing_span_ids', []))}"
    if code == "invalid_span":
        return f"invalid_span:{item.get('index', '')}:{item.get('message', item.get('reason', 'invalid'))}"
    if code == "invalid_interval":
        return f"invalid_interval:{item.get('span_id', item.get('index', ''))}"
    if code == "invalid_link":
        return f"invalid_link:{item.get('index', '')}:{item.get('message', item.get('reason', 'invalid'))}"
    if code == "mixed_timestamp_units":
        return f"mixed_timestamp_units:{','.join(item.get('units', []))}"
    if code == "invalid_links":
        return "invalid_links"
    if code == "invalid_link_reference":
        return f"invalid_link_reference:{item.get('span_id', '')}"
    if code == "cross_trace_link":
        return f"cross_trace_link:{item.get('source_trace_id', '')}:{item.get('target_trace_id', '')}"
    if code == "ambiguous_link_reference":
        return f"ambiguous_link_reference:{item.get('span_id', '')}"
    return f"{code}:{item.get('message', item.get('reason', ''))}".rstrip(":")


def parse_trace(data: Any, *, max_spans: int = 100_000) -> tuple[list[Span], list[str]]:
    """Parse standalone JSON or the repository's normalized span records.

    The legacy return shape remains a pair of typed spans and string
    diagnostics. Top-level causal links are folded into each target span's
    predecessor references after validating their declared relation kind.
    """
    spans, links, parsed_diagnostics = parse_input(data, max_spans=max_spans)
    diagnostics = [_message_from_diagnostic(item) for item in parsed_diagnostics]
    supported_links = []
    for link in links:
        if link.kind not in _SUPPORTED_LINK_KINDS:
            diagnostics.append(f"unsupported_link_kind:{link.kind}")
            continue
        supported_links.append(link)

    sources_by_target: dict[str, set[str]] = defaultdict(set)
    for link in supported_links:
        sources_by_target[link.target_span_id].add(link.source_span_id)
    parsed_spans = [
        Span(
            span_id=span.span_id,
            start=span.start,
            end=span.end,
            parent_id=span.parent_id,
            links=tuple(sorted(set(span.links) | sources_by_target.get(span.span_id, set()))),
            service=span.service,
            operation=span.operation,
            timestamp_unit=span.timestamp_unit,
            trace_id=span.trace_id,
        )
        for span in spans
    ]
    return parsed_spans, sorted(set(diagnostics))


def build_graph(
    spans: list[Span],
    *,
    include_links: bool = True,
    max_spans: int = 100_000,
) -> tuple[dict[str, set[str]], list[str]]:
    """Build a span-level compatibility view of predecessor relationships."""
    if (
        not isinstance(spans, list)
        or isinstance(max_spans, bool)
        or not isinstance(max_spans, int)
        or max_spans < 0
        or len(spans) > max_spans
    ):
        raise TraceInputError(f"spans must be an array with at most {max_spans} entries")
    by_id = {span.span_id: span for span in spans}
    if len(by_id) != len(spans):
        raise TraceInputError("spans must have unique identifiers")

    edges = {span_id: set() for span_id in by_id}
    diagnostics: set[str] = set()
    for span in spans:
        references = []
        if span.parent_id is not None:
            references.append((span.parent_id, "parent"))
        if include_links:
            references.extend((source_id, "link") for source_id in span.links)
        for source_id, relation in references:
            if source_id not in by_id:
                diagnostics.add(f"missing_{relation}:{span.span_id}:{source_id}")
            else:
                edges[source_id].add(span.span_id)
    return edges, sorted(diagnostics)


def _topological_order(
    nodes: tuple[EventNode, ...], edges: tuple[DependencyEdge, ...]
) -> tuple[list[EventNode], dict[EventNode, list[DependencyEdge]], dict[EventNode, list[EventNode]]]:
    outgoing: dict[EventNode, list[DependencyEdge]] = {node: [] for node in nodes}
    predecessors: dict[EventNode, list[EventNode]] = {node: [] for node in nodes}
    indegree = {node: 0 for node in nodes}
    for edge in edges:
        outgoing[edge.source].append(edge)
        predecessors[edge.target].append(edge.source)
        indegree[edge.target] += 1
    for node in nodes:
        outgoing[node].sort(key=lambda edge: (edge.target, edge.kind))
        predecessors[node].sort()

    ready = [node for node, degree in indegree.items() if degree == 0]
    heapq.heapify(ready)
    order: list[EventNode] = []
    while ready:
        node = heapq.heappop(ready)
        order.append(node)
        for edge in outgoing[node]:
            indegree[edge.target] -= 1
            if indegree[edge.target] == 0:
                heapq.heappush(ready, edge.target)
    return order, outgoing, predecessors


def _cycle_components(
    nodes: tuple[EventNode, ...],
    outgoing: dict[EventNode, list[DependencyEdge]],
    predecessors: dict[EventNode, list[EventNode]],
    topological_count: int,
) -> list[list[str]]:
    """Return true strongly connected span components, excluding blocked tails."""
    if topological_count == len(nodes):
        return []

    # Kahn's residual is recovered as nodes with both a forward and reverse
    # route into the residual cycle region using an iterative Kosaraju pass.
    indegree = {node: len(predecessors[node]) for node in nodes}
    queue = [node for node, degree in indegree.items() if degree == 0]
    heapq.heapify(queue)
    while queue:
        node = heapq.heappop(queue)
        for edge in outgoing[node]:
            indegree[edge.target] -= 1
            if indegree[edge.target] == 0:
                heapq.heappush(queue, edge.target)
    residual = {node for node, degree in indegree.items() if degree > 0}

    visited: set[EventNode] = set()
    finish_order: list[EventNode] = []
    for initial in sorted(residual):
        if initial in visited:
            continue
        visited.add(initial)
        stack: list[tuple[EventNode, int]] = [(initial, 0)]
        while stack:
            node, index = stack[-1]
            children = [edge.target for edge in outgoing[node] if edge.target in residual]
            if index < len(children):
                child = children[index]
                stack[-1] = (node, index + 1)
                if child not in visited:
                    visited.add(child)
                    stack.append((child, 0))
            else:
                finish_order.append(node)
                stack.pop()

    assigned: set[EventNode] = set()
    components: list[list[str]] = []
    for initial in reversed(finish_order):
        if initial in assigned:
            continue
        component: list[EventNode] = []
        assigned.add(initial)
        stack = [initial]
        while stack:
            node = stack.pop()
            component.append(node)
            for parent in predecessors[node]:
                if parent in residual and parent not in assigned:
                    assigned.add(parent)
                    stack.append(parent)
        cyclic = len(component) > 1 or any(edge.target == component[0] for edge in outgoing[component[0]])
        if cyclic:
            span_ids = sorted({node.span_id for node in component})
            components.append(span_ids)
    return sorted(components)


def _trace_path(
    terminal: EventNode,
    predecessor_edge: dict[EventNode, DependencyEdge | None],
) -> tuple[list[EventNode], list[DependencyEdge]]:
    nodes = [terminal]
    edges: list[DependencyEdge] = []
    cursor = terminal
    while predecessor_edge[cursor] is not None:
        edge = predecessor_edge[cursor]
        assert edge is not None
        edges.append(edge)
        cursor = edge.source
        nodes.append(cursor)
    return list(reversed(nodes)), list(reversed(edges))


def _span_ids(path_nodes: list[EventNode]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for node in path_nodes:
        if node.span_id not in seen:
            result.append(node.span_id)
            seen.add(node.span_id)
    return result


def _candidate_score(edges: list[DependencyEdge]) -> tuple[float, float, float]:
    measured = sum(edge.measured_duration for edge in edges)
    inferred_wait = sum(edge.inferred_wait for edge in edges)
    return measured + inferred_wait, measured, inferred_wait


def _path_summary(
    path_nodes: list[EventNode],
    path_edges: list[DependencyEdge],
    by_id: dict[str, Span],
    exclusive_intervals: dict[str, tuple[tuple[float, float], ...]],
) -> dict[str, Any]:
    path = _span_ids(path_nodes)
    intervals = [(float(by_id[span_id].start), float(by_id[span_id].end)) for span_id in path]
    start = min((left for left, _right in intervals), default=0.0)
    end = max((right for _left, right in intervals), default=start)
    duration = max(0.0, end - start) if path else 0.0
    interval_union = _union_length(intervals)
    _raw_score, _raw_measured, inferred_wait = _candidate_score(path_edges)
    work_by_span: dict[str, float] = defaultdict(float)
    covered_work: list[tuple[float, float]] = []
    for edge in path_edges:
        if edge.kind == "exclusive_interval":
            interval = exclusive_intervals[edge.source.span_id][edge.source.ordinal]
            before = _union_length(covered_work)
            covered_work.append(interval)
            added = _union_length(covered_work) - before
            work_by_span[edge.source.span_id] += added
    measured = sum(work_by_span.values())
    score = measured + inferred_wait
    return {
        "path": path,
        "score": score,
        "elapsed_duration": duration,
        "interval_union": interval_union,
        "exclusive_time": measured,
        "inferred_wait": inferred_wait,
        "work_by_span": dict(work_by_span),
        "edges": path_edges,
    }


def _union_length(intervals: list[tuple[float, float]]) -> float:
    ordered = sorted((left, right) for left, right in intervals if right > left)
    if not ordered:
        return 0.0
    total = 0.0
    left, right = ordered[0]
    for next_left, next_right in ordered[1:]:
        if next_left > right:
            total += right - left
            left, right = next_left, next_right
        else:
            right = max(right, next_right)
    return total + right - left


def _alternatives(
    path_nodes: list[EventNode],
    path_edges: list[DependencyEdge],
    outgoing: dict[EventNode, list[DependencyEdge]],
    order: list[EventNode],
    suffix_score: dict[EventNode, float],
    best_successor: dict[EventNode, DependencyEdge | None],
    by_id: dict[str, Span],
    exclusive_intervals: dict[str, tuple[tuple[float, float], ...]],
    *,
    max_slack: float,
    max_alternatives: int,
) -> list[dict[str, Any]]:
    if max_alternatives == 0:
        return []
    primary_next = {left: right for left, right in pairwise(path_nodes)}
    path_position = {node: index for index, node in enumerate(path_nodes)}
    primary_score = _path_summary(path_nodes, path_edges, by_id, exclusive_intervals)["score"]
    prefix_edges: dict[EventNode, list[DependencyEdge]] = {}
    prefix_score: dict[EventNode, float] = {}
    running: list[DependencyEdge] = []
    running_score = 0.0
    for index, node in enumerate(path_nodes):
        prefix_edges[node] = list(running)
        prefix_score[node] = running_score
        if index < len(path_edges):
            running.append(path_edges[index])
            running_score += path_edges[index].measured_duration + path_edges[index].inferred_wait

    deviations: list[tuple[float, EventNode, DependencyEdge]] = []
    for node_index, node in enumerate(path_nodes):
        for edge in outgoing[node]:
            if primary_next.get(node) == edge.target:
                continue
            candidate_score = (
                prefix_score[node] + edge.measured_duration + edge.inferred_wait + suffix_score[edge.target]
            )
            slack = max(0.0, primary_score - candidate_score)
            if slack <= max_slack:
                deviations.append((slack, node, edge))

    # A wholly disconnected component has no divergence node on the selected
    # route. Its earliest event node is the root of a candidate route.
    primary_signature = tuple(_span_ids(path_nodes))
    route_nodes = set(path_nodes)
    incoming: set[EventNode] = {edge.target for edges in outgoing.values() for edge in edges}
    for start in order:
        if start in route_nodes or start in incoming:
            continue
        slack = max(0.0, primary_score - suffix_score[start])
        if slack <= max_slack:
            deviations.append((slack, start, DependencyEdge(start, start, "alternative_start")))

    deviations.sort(key=lambda item: (item[0], item[1], item[2].target, item[2].kind))
    results: list[dict[str, Any]] = []
    seen_paths = {primary_signature}
    for slack, start, deviation in deviations:
        if deviation.kind == "alternative_start":
            suffix_nodes = [start]
            suffix_edges: list[DependencyEdge] = []
            prefix_nodes: list[EventNode] = []
            prefix_route_edges: list[DependencyEdge] = []
        else:
            node_index = path_position[start]
            suffix_nodes = [deviation.target]
            suffix_edges = [deviation]
            prefix_nodes = path_nodes[: node_index + 1]
            prefix_route_edges = prefix_edges[start]
            cursor = deviation.target
            while best_successor[cursor] is not None:
                edge = best_successor[cursor]
                assert edge is not None
                suffix_edges.append(edge)
                cursor = edge.target
                suffix_nodes.append(cursor)
        full_nodes = prefix_nodes + suffix_nodes
        full_edges = prefix_route_edges + suffix_edges
        summary = _path_summary(full_nodes, full_edges, by_id, exclusive_intervals)
        signature = tuple(summary["path"])
        if not signature or signature in seen_paths:
            continue
        seen_paths.add(signature)
        exact_slack = max(0.0, primary_score - summary["score"])
        if exact_slack <= max_slack:
            results.append(
                {
                    "path": list(signature),
                    "score": summary["score"],
                    "elapsed_duration": summary["elapsed_duration"],
                    "exclusive_time": summary["exclusive_time"],
                    "inferred_wait": summary["inferred_wait"],
                    "slack": exact_slack,
                }
            )
            if len(results) >= max_alternatives:
                break
    return results


def _structured_diagnostic(message: str) -> dict[str, Any]:
    code, _, detail = message.partition(":")
    if code == "cycle":
        return {"code": "cycle", "span_ids": detail.split(",") if detail else []}
    if code in {"inconsistent_timestamps", "invalid_timestamp", "negative_duration", "invalid_interval"}:
        return {"code": code, "span_id": detail}
    if code == "missing_parent":
        span_id, _, parent_id = detail.partition(":")
        return {"code": code, "span_id": span_id, "parent_span_id": parent_id}
    if code in {"missing_link", "missing_reference"}:
        target, _, source = detail.partition(":")
        return {"code": "missing_link_reference", "span_id": target, "source_span_id": source}
    return {"code": code, "message": detail}


def analyze(
    spans: list[Span],
    diagnostics: list[str] | list[dict[str, Any]] | None = None,
    *,
    causal_links: list[CausalLink] | None = None,
    include_links: bool = True,
    max_slack: float = 0.0,
    max_alternatives: int = 10,
) -> dict[str, Any]:
    """Compute the longest measured/inferred event path and its attribution.

    Exclusive interval edges carry measured parent/child-safe elapsed time.
    Explicit causal-link gaps carry inferred waiting time separately. Parent
    synchronization and causal edges have zero work weight. Clock conflicts
    remain raw findings and never rewrite span timestamps.
    """
    if (
        isinstance(max_slack, bool)
        or not isinstance(max_slack, (int, float))
        or not math.isfinite(max_slack)
        or max_slack < 0
    ):
        raise TraceInputError("max_slack must be finite and nonnegative")
    if isinstance(max_alternatives, bool) or not isinstance(max_alternatives, int) or max_alternatives < 0:
        raise TraceInputError("max_alternatives must be a nonnegative integer")

    messages: list[str] = []
    input_diagnostics: list[dict[str, Any]] = []
    for item in diagnostics or []:
        if isinstance(item, str):
            if not include_links and item.partition(":")[0] in {
                "invalid_link",
                "invalid_links",
                "invalid_link_reference",
                "cross_trace_link",
                "ambiguous_link_reference",
                "missing_link",
                "unsupported_link_kind",
            }:
                continue
            messages.append(item)
        elif isinstance(item, dict):
            if not include_links and "link" in str(item.get("code", "")):
                continue
            input_diagnostics.append(item)
            messages.append(_message_from_diagnostic(item))
        else:
            messages.append("invalid_diagnostic:unsupported_type")
    all_by_id: dict[str, Span] = {}
    duplicate_ids: set[str] = set()
    invalid_spans: set[str] = set()
    for span in spans:
        if span.span_id in all_by_id:
            duplicate_ids.add(span.span_id)
            continue
        all_by_id[span.span_id] = span
        if not _finite_timestamp(span.start) or not _finite_timestamp(span.end):
            messages.append(f"invalid_timestamp:{span.span_id}")
            invalid_spans.add(span.span_id)
        elif span.end < span.start:
            messages.extend((f"negative_duration:{span.span_id}", f"inconsistent_timestamps:{span.span_id}"))
            invalid_spans.add(span.span_id)
    messages.extend(f"duplicate_span:{span_id}" for span_id in duplicate_ids)

    by_id = {span_id: span for span_id, span in all_by_id.items() if span_id not in invalid_spans}
    graph = build_dependency_graph(list(by_id.values()), causal_links=causal_links, include_links=include_links)
    timestamp_units = sorted({span.timestamp_unit for span in all_by_id.values()})
    messages.extend(
        f"{item['code']}:{item.get('span_id', item.get('target_span_id', ''))}:{item.get('parent_span_id', ','.join(item.get('missing_span_ids', [])))}".rstrip(
            ":"
        )
        for item in graph.diagnostics
    )
    undirected: dict[str, set[str]] = {span_id: set() for span_id in by_id}
    for edge in graph.edges:
        source, target = edge.source.span_id, edge.target.span_id
        if source != target:
            undirected[source].add(target)
            undirected[target].add(source)
    unseen = set(undirected)
    component_count = 0
    while unseen:
        component_count += 1
        start = min(unseen)
        unseen.remove(start)
        stack = [start]
        while stack:
            for neighbor in undirected[stack.pop()] & unseen:
                unseen.remove(neighbor)
                stack.append(neighbor)
    if component_count > 1:
        messages.append(f"disconnected_components:{component_count}")
    order, outgoing, predecessors = _topological_order(graph.nodes, graph.edges)
    cycle_components = _cycle_components(graph.nodes, outgoing, predecessors, len(order))
    for component in cycle_components:
        messages.append(f"cycle:{','.join(component)}")

    structured = [_structured_diagnostic(message) for message in sorted(set(messages))]
    structured.extend(input_diagnostics)
    structured.extend(item for item in graph.diagnostics if item not in structured)
    structured.extend(item.as_dict() for item in graph.clock_skew_findings)
    structured.sort(key=lambda item: (str(item.get("code", "")), repr(sorted(item.items()))))
    messages = sorted(set(messages))
    fatal = (
        bool(duplicate_ids or cycle_components)
        or any(_structured_diagnostic(message).get("code") in _FATAL_CODES for message in messages)
        or any(str(item.get("code")) in _FATAL_CODES for item in graph.diagnostics)
        or any(item.code in _FATAL_CODES for item in graph.clock_skew_findings)
    )

    valid_for_timing = [span for span_id, span in all_by_id.items() if span_id not in invalid_spans]
    trace_start = min((float(span.start) for span in valid_for_timing), default=0.0)
    trace_end = max((float(span.end) for span in valid_for_timing), default=trace_start)
    wall_clock = max(0.0, trace_end - trace_start)
    summed_duration = sum(max(0.0, float(span.end) - float(span.start)) for span in valid_for_timing)
    all_intervals = [(float(span.start), float(span.end)) for span in valid_for_timing]
    overlap_duration = max(0.0, summed_duration - _union_length(all_intervals))

    if fatal or not by_id:
        return {
            "status": "invalid" if fatal else "empty",
            "critical_path_duration": 0.0,
            "critical_path": [],
            "contributing_spans": [],
            "critical_edges": [],
            "bounded_slack_alternatives": [],
            "span_count": len(all_by_id),
            "timestamp_units": timestamp_units,
            "timing": {
                "wall_clock_duration": wall_clock,
                "summed_span_duration": summed_duration,
                "overlap_duration": overlap_duration,
                "critical_path_elapsed": 0.0,
                "critical_path_exclusive_time": 0.0,
                "inferred_wait_duration": 0.0,
                "critical_path_contribution": 0.0,
            },
            "attribution": {
                "on_path_duration": 0.0,
                "parallel_overlap": 0.0,
                "unresolved_gaps": 0.0,
                "unattributed_elapsed": 0.0,
                "contribution_total": 0.0,
                "per_span": [],
                "per_service": [],
                "per_operation": [],
            },
            "uncertainty_flags": [],
            "clock_skew_findings": [item.as_dict() for item in graph.clock_skew_findings],
            "diagnostics": messages,
            "diagnostics_structured": structured,
        }

    score: dict[EventNode, float] = {node: 0.0 for node in graph.nodes}
    measured_score: dict[EventNode, float] = {node: 0.0 for node in graph.nodes}
    depth: dict[EventNode, int] = {node: 1 for node in graph.nodes}
    predecessor_edge: dict[EventNode, DependencyEdge | None] = {node: None for node in graph.nodes}
    for node in order:
        for edge in outgoing[node]:
            candidate_score = score[node] + edge.measured_duration + edge.inferred_wait
            candidate_measured = measured_score[node] + edge.measured_duration
            candidate_depth = depth[node] + 1
            if candidate_score > score[edge.target] or (
                candidate_score == score[edge.target]
                and (
                    candidate_measured > measured_score[edge.target]
                    or (candidate_measured == measured_score[edge.target] and candidate_depth > depth[edge.target])
                )
            ):
                score[edge.target] = candidate_score
                measured_score[edge.target] = candidate_measured
                depth[edge.target] = candidate_depth
                predecessor_edge[edge.target] = edge

    terminal = max(
        graph.nodes,
        key=lambda node: (
            score[node],
            measured_score[node],
            depth[node],
            tuple(-ord(character) for character in node.span_id),
            node,
        ),
    )
    primary_nodes, primary_edges = _trace_path(terminal, predecessor_edge)
    primary = _path_summary(primary_nodes, primary_edges, by_id, graph.exclusive_intervals)
    critical_path = primary["path"]
    selected_work = primary["work_by_span"]
    exclusive_by_span = {
        span_id: sum(right - left for left, right in graph.exclusive_intervals[span_id]) for span_id in by_id
    }
    path_intervals = [(float(by_id[span_id].start), float(by_id[span_id].end)) for span_id in critical_path]
    path_coverage = _union_length(path_intervals)
    critical_duration = primary["elapsed_duration"]
    path_contribution = sum(selected_work.values())
    path_wait = primary["inferred_wait"]
    unresolved_gaps = max(0.0, critical_duration - path_coverage)

    per_span = [
        {
            "span_id": span_id,
            "duration": max(0.0, float(by_id[span_id].end) - float(by_id[span_id].start)),
            "exclusive_time": exclusive_by_span[span_id],
            "critical_path_contribution": selected_work.get(span_id, 0.0),
            "contribution": selected_work.get(span_id, 0.0),
        }
        for span_id in by_id
    ]
    per_span.sort(key=lambda item: (-item["critical_path_contribution"], -item["exclusive_time"], item["span_id"]))
    per_service = _group_contributions(selected_work, by_id, "service")
    per_operation = _group_contributions(selected_work, by_id, "operation")
    off_path_intervals = [
        (float(span.start), float(span.end)) for span in by_id.values() if span.span_id not in set(critical_path)
    ]
    parallel_overlap = max(
        0.0,
        _union_length(path_intervals)
        + _union_length(off_path_intervals)
        - _union_length(path_intervals + off_path_intervals),
    )

    uncertainty_flags: set[str] = set()
    if any(edge.kind.startswith("parent_") for edge in graph.edges):
        uncertainty_flags.add("inferred_parent_child_synchronization")
    if any(edge.kind == "causal_link" for edge in graph.edges):
        uncertainty_flags.add("explicit_causal_links_used")
    if graph.clock_skew_findings:
        uncertainty_flags.add("clock_skew")
    if path_wait > 0:
        uncertainty_flags.add("causal_link_wait_inferred_from_timestamps")

    critical_edges = [
        {
            "source_span_id": edge.source.span_id,
            "target_span_id": edge.target.span_id,
            "source_event": {"phase": edge.source.phase, "ordinal": edge.source.ordinal},
            "target_event": {"phase": edge.target.phase, "ordinal": edge.target.ordinal},
            "kind": edge.kind,
            "measured_duration": edge.measured_duration,
            "inferred_wait": edge.inferred_wait,
        }
        for edge in primary_edges
    ]
    suffix_score: dict[EventNode, float] = {node: 0.0 for node in graph.nodes}
    suffix_measured: dict[EventNode, float] = {node: 0.0 for node in graph.nodes}
    suffix_depth: dict[EventNode, int] = {node: 0 for node in graph.nodes}
    best_successor: dict[EventNode, DependencyEdge | None] = {node: None for node in graph.nodes}
    for node in reversed(order):
        for edge in outgoing[node]:
            candidate_score = edge.measured_duration + edge.inferred_wait + suffix_score[edge.target]
            candidate_measured = edge.measured_duration + suffix_measured[edge.target]
            candidate_depth = 1 + suffix_depth[edge.target]
            if candidate_score > suffix_score[node] or (
                candidate_score == suffix_score[node]
                and (
                    candidate_measured > suffix_measured[node]
                    or (candidate_measured == suffix_measured[node] and candidate_depth > suffix_depth[node])
                )
            ):
                suffix_score[node] = candidate_score
                suffix_measured[node] = candidate_measured
                suffix_depth[node] = candidate_depth
                best_successor[node] = edge

    alternatives = _alternatives(
        primary_nodes,
        primary_edges,
        outgoing,
        order,
        suffix_score,
        best_successor,
        by_id,
        graph.exclusive_intervals,
        max_slack=float(max_slack),
        max_alternatives=max_alternatives,
    )

    return {
        "status": "ok",
        "critical_path_duration": critical_duration,
        "critical_path": critical_path,
        "contributing_spans": critical_path,
        "critical_edges": critical_edges,
        "bounded_slack_alternatives": alternatives,
        "span_count": len(all_by_id),
        "timestamp_units": timestamp_units,
        "timing": {
            "wall_clock_duration": wall_clock,
            "summed_span_duration": summed_duration,
            "overlap_duration": overlap_duration,
            "critical_path_elapsed": critical_duration,
            "critical_path_exclusive_time": path_contribution,
            "inferred_wait_duration": path_wait,
            "critical_path_contribution": path_contribution,
        },
        "attribution": {
            "on_path_duration": path_coverage,
            "parallel_overlap": parallel_overlap,
            "unresolved_gaps": unresolved_gaps,
            "unattributed_elapsed": max(0.0, critical_duration - path_contribution - path_wait),
            "contribution_total": path_contribution,
            "per_span": per_span,
            "per_service": per_service,
            "per_operation": per_operation,
        },
        "uncertainty_flags": sorted(uncertainty_flags),
        "clock_skew_findings": [item.as_dict() for item in graph.clock_skew_findings],
        "diagnostics": messages,
        "diagnostics_structured": structured,
    }


def _group_contributions(values: dict[str, float], by_id: dict[str, Span], field: str) -> list[dict[str, Any]]:
    totals: dict[str, float] = defaultdict(float)
    for span_id, contribution in values.items():
        if contribution > 0:
            totals[str(getattr(by_id[span_id], field))] += contribution
    return [{field: key, "contribution": totals[key]} for key in sorted(totals, key=lambda key: (-totals[key], key))]


def aggregate_reports(reports: list[dict[str, Any]], *, tail_quantile: float = 0.95) -> dict[str, Any]:
    """Summarize contribution totals for the slowest valid traces."""
    if (
        not reports
        or isinstance(tail_quantile, bool)
        or not isinstance(tail_quantile, (int, float))
        or not math.isfinite(tail_quantile)
        or not 0 < tail_quantile <= 1
    ):
        raise TraceInputError("reports must be non-empty and tail_quantile must be in (0, 1]")
    if any(item.get("status") == "invalid" for item in reports):
        raise TraceInputError("invalid trace graphs cannot be aggregated")
    ordered = sorted(reports, key=lambda item: item["critical_path_duration"])
    cutoff_index = min(len(ordered) - 1, math.ceil((len(ordered) - 1) * tail_quantile))
    cutoff = ordered[cutoff_index]["critical_path_duration"]
    tail = [item for item in ordered if item["critical_path_duration"] >= cutoff]
    services: dict[str, float] = defaultdict(float)
    operations: dict[str, float] = defaultdict(float)
    for item in tail:
        for row in item["attribution"]["per_service"]:
            services[row["service"]] += row["contribution"]
        for row in item["attribution"]["per_operation"]:
            operations[row["operation"]] += row["contribution"]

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
    source: str | Path,
    *,
    max_bytes: int = 16 * 1024 * 1024,
    max_spans: int = 100_000,
    include_links: bool = True,
    max_slack: float = 0.0,
) -> dict[str, Any]:
    path = Path(source)
    if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes < 0:
        raise TraceInputError("max_bytes must be a nonnegative integer")
    if not path.is_file() or path.stat().st_size > max_bytes:
        raise TraceInputError(f"input must be a file no larger than {max_bytes} bytes")
    data = json.loads(path.read_text(encoding="utf-8"))
    spans, diagnostics = parse_trace(data, max_spans=max_spans)
    return analyze(spans, diagnostics, include_links=include_links, max_slack=max_slack)
