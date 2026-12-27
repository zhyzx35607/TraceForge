"""Bounded validation and normalization for distributed spans and causal links."""
from __future__ import annotations

import json
import math
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from itertools import pairwise
from typing import Any, TextIO


@dataclass(frozen=True, slots=True)
class IntegrityLimits:
    max_line_bytes: int = 1_048_576
    max_spans: int = 100_000
    max_links: int = 200_000
    clock_skew_tolerance: float = 0.0

    def __post_init__(self) -> None:
        if min(self.max_line_bytes, self.max_spans, self.max_links) < 1:
            raise ValueError("input limits must be positive")
        if not math.isfinite(self.clock_skew_tolerance) or self.clock_skew_tolerance < 0:
            raise ValueError("clock skew tolerance must be finite and nonnegative")


def _diag(code: str, **fields: Any) -> dict[str, Any]:
    return {"code": code, **fields}


def validate(spans: Iterable[dict[str, Any]], links: Iterable[dict[str, Any]] = (), *,
             limits: IntegrityLimits = IntegrityLimits()) -> dict[str, Any]:
    """Validate records and return deterministic diagnostics and an edge-safe graph."""
    diagnostics: list[dict[str, Any]] = []
    rows: list[dict[str, Any]] = []
    seen: dict[tuple[str, str], int] = {}
    for index, row in enumerate(spans, 1):
        if index > limits.max_spans:
            diagnostics.append(_diag("span_limit_exceeded", limit=limits.max_spans, source="spans"))
            break
        source = row.get("_source", {"record": index})
        tid, sid = row.get("trace_id"), row.get("span_id", row.get("id"))
        if not isinstance(tid, str) or not tid or not isinstance(sid, str) or not sid:
            diagnostics.append(_diag("invalid_identifier", source=source, trace_id=tid, span_id=sid))
            continue
        key = (tid, sid)
        if key in seen:
            diagnostics.append(_diag("duplicate_span_id", source=source, trace_id=tid, span_id=sid,
                                     first_source=seen[key]))
            continue
        seen[key] = source
        rows.append(dict(row, span_id=sid))

    by_trace: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
    global_ids: dict[str, list[str]] = defaultdict(list)
    for row in rows:
        by_trace[row["trace_id"]][row["span_id"]] = row
        global_ids[row["span_id"]].append(row["trace_id"])

    valid_edges: list[dict[str, str]] = []
    cyclic_edges: set[tuple[str, str, str]] = set()
    for tid in sorted(by_trace):
        members = by_trace[tid]
        adjacency: dict[str, list[str]] = defaultdict(list)
        edge_candidates: list[tuple[str, str]] = []
        for sid, row in sorted(members.items()):
            parent = row.get("parent_span_id", row.get("parent_id"))
            if parent is not None:
                if not isinstance(parent, str) or not parent:
                    diagnostics.append(_diag("invalid_parent_id", source=row.get("_source"), trace_id=tid,
                                             span_id=sid))
                elif parent not in members:
                    other_trace = next((t for t in sorted(global_ids.get(parent, [])) if t != tid), None)
                    code = "trace_boundary_violation" if other_trace else "orphan_span"
                    diagnostics.append(_diag(code, source=row.get("_source"), trace_id=tid,
                                             span_id=sid, parent_span_id=parent,
                                             parent_trace_id=other_trace))
                else:
                    adjacency[parent].append(sid)
                    edge_candidates.append((parent, sid))
            start, end = row.get("start", row.get("start_time")), row.get("end", row.get("end_time"))
            if not _finite_number(start) or not _finite_number(end):
                diagnostics.append(_diag("invalid_timestamp", source=row.get("_source"), trace_id=tid,
                                         span_id=sid))
            elif end < start:
                diagnostics.append(_diag("invalid_interval", source=row.get("_source"), trace_id=tid,
                                         span_id=sid, start=start, end=end))
            else:
                duration = row.get("duration")
                if duration is not None and (not _finite_number(duration) or duration < 0):
                    diagnostics.append(_diag("invalid_duration", source=row.get("_source"), trace_id=tid,
                                             span_id=sid, duration=duration))
                elif duration is not None and abs((end - start) - duration) > limits.clock_skew_tolerance:
                    diagnostics.append(_diag("duration_mismatch", source=row.get("_source"), trace_id=tid,
                                             span_id=sid, expected=end - start, observed=duration,
                                             tolerance=limits.clock_skew_tolerance))
        # DFS colors identify only edges that participate in a cycle.
        color: dict[str, int] = {}
        stack: list[str] = []
        def visit(node: str, *, trace_id: str = tid, graph: dict[str, list[str]] = adjacency,
                  colors: dict[str, int] = color, path: list[str] = stack) -> None:
            colors[node] = 1
            path.append(node)
            for child in sorted(graph.get(node, [])):
                if colors.get(child, 0) == 0:
                    visit(child, trace_id=trace_id, graph=graph, colors=colors, path=path)
                elif colors.get(child) == 1:
                    pos = path.index(child)
                    cycle = path[pos:] + [child]
                    diagnostics.append(_diag("cycle", trace_id=trace_id, span_ids=cycle[:-1]))
                    for left, right in pairwise(cycle):
                        cyclic_edges.add((trace_id, left, right))
            path.pop()
            colors[node] = 2
        for node in sorted(members):
            if color.get(node, 0) == 0:
                visit(node)
        for parent, child in edge_candidates:
            if (tid, parent, child) not in cyclic_edges:
                valid_edges.append({"trace_id": tid, "parent_span_id": parent, "child_span_id": child})

    link_count = 0
    normalized_links: list[dict[str, str]] = []
    for index, link in enumerate(links, 1):
        if index > limits.max_links:
            diagnostics.append(_diag("link_limit_exceeded", limit=limits.max_links, source="links"))
            break
        source = link.get("_source", {"record": index})
        a, b = link.get("source_span_id", link.get("from_span_id")), link.get("target_span_id", link.get("to_span_id"))
        ta, tb = link.get("source_trace_id"), link.get("target_trace_id")
        if not all(isinstance(v, str) and v for v in (a, b, ta, tb)):
            diagnostics.append(_diag("invalid_link", source=source))
            continue
        if a not in by_trace.get(ta, {}) or b not in by_trace.get(tb, {}):
            diagnostics.append(_diag("link_target_missing", source=source, source_trace_id=ta,
                                     source_span_id=a, target_trace_id=tb, target_span_id=b))
            continue
        normalized_links.append({"source_trace_id": ta, "source_span_id": a,
                                 "target_trace_id": tb, "target_span_id": b})
        link_count += 1
    diagnostics.sort(key=lambda d: json.dumps(d, sort_keys=True, ensure_ascii=False, separators=(",", ":")))
    normalized_spans = [{key: value for key, value in row.items() if key != "_source"}
                        for row in sorted(rows, key=lambda r: (r["trace_id"], r["span_id"]))]
    return {"diagnostics": diagnostics, "normalized": {"spans": normalized_spans,
            "parent_edges": sorted(valid_edges, key=lambda e: (e["trace_id"], e["parent_span_id"], e["child_span_id"])),
            "links": sorted(normalized_links, key=lambda e: (e["source_trace_id"], e["source_span_id"],
                                                              e["target_trace_id"], e["target_span_id"]))}}


def _finite_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def ingest_jsonl(stream: TextIO, *, limits: IntegrityLimits = IntegrityLimits()) -> dict[str, Any]:
    spans: list[dict[str, Any]] = []
    links: list[dict[str, Any]] = []
    ingestion: list[dict[str, Any]] = []
    for line_no, raw in enumerate(stream, 1):
        if len(raw.encode("utf-8")) > limits.max_line_bytes:
            ingestion.append(_diag("line_too_large", source={"line": line_no}, limit=limits.max_line_bytes))
            continue
        try:
            record = json.loads(raw)
            if not isinstance(record, dict):
                raise TypeError("record must be an object")
            kind = record.get("type", "span")
            record["_source"] = {"line": line_no}
            if kind == "span":
                spans.append(record)
            elif kind == "link":
                links.append(record)
            else:
                raise ValueError("type must be span or link")
        except (json.JSONDecodeError, TypeError, ValueError) as exc:
            ingestion.append(_diag("malformed_jsonl", source={"line": line_no}, detail=str(exc)[:160]))
    result = validate(spans, links, limits=limits)
    result["diagnostics"] = sorted(result["diagnostics"] + ingestion,
        key=lambda d: json.dumps(d, sort_keys=True, ensure_ascii=False, separators=(",", ":")))
    return result
