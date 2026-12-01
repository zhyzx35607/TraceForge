"""Bounded, deterministic causal critical-path analysis for JSON spans."""
from __future__ import annotations

import argparse
import heapq
import json
import math
import sys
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


class TraceInputError(ValueError):
    pass


def _identifier(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 256 or any(ord(c) < 32 for c in value):
        raise TraceInputError(f"{field} must be a non-empty string of at most 256 characters")
    return value


def parse_trace(data: Any, *, max_spans: int = 100_000) -> tuple[list[Span], list[str]]:
    if isinstance(data, dict):
        rows = data.get("spans")
    else:
        rows = data
    if not isinstance(rows, list) or len(rows) > max_spans:
        raise TraceInputError(f"spans must be an array with at most {max_spans} entries")
    spans: list[Span] = []
    diagnostics: list[str] = []
    ids: set[str] = set()
    for index, row in enumerate(rows):
        if not isinstance(row, dict):
            diagnostics.append(f"invalid_span:{index}:not_object")
            continue
        try:
            sid = _identifier(row.get("span_id", row.get("id")), f"span[{index}].id")
            start, end = row.get("start"), row.get("end")
            if (isinstance(start, bool) or isinstance(end, bool) or not isinstance(start, (int, float))
                    or not isinstance(end, (int, float)) or not math.isfinite(start) or not math.isfinite(end)
                    or end < start):
                diagnostics.append(f"invalid_interval:{sid}")
                continue
            parent = row.get("parent_id", row.get("parent_span_id"))
            parent = _identifier(parent, f"span[{index}].parent_id") if parent is not None else None
            links = row.get("links", [])
            if not isinstance(links, list):
                diagnostics.append(f"invalid_links:{sid}")
                links = []
            valid_links = tuple(sorted({_identifier(link, f"span[{index}].link") for link in links}))
            if sid in ids:
                diagnostics.append(f"duplicate_span:{sid}")
                continue
            ids.add(sid)
            spans.append(Span(sid, float(start), float(end), parent, valid_links))
        except TraceInputError as exc:
            diagnostics.append(f"invalid_span:{index}:{exc}")
    spans.sort(key=lambda span: span.span_id)
    return spans, diagnostics


def analyze(spans: list[Span], diagnostics: list[str] | None = None) -> dict[str, Any]:
    messages = list(diagnostics or [])
    by_id = {span.span_id: span for span in spans}
    edges: dict[str, set[str]] = {sid: set() for sid in by_id}
    for span in spans:
        refs = ([span.parent_id] if span.parent_id else []) + list(span.links)
        for ref in refs:
            if ref not in by_id:
                messages.append(f"missing_reference:{span.span_id}:{ref}")
            elif ref != span.span_id:
                # Parent and causal links both encode predecessor -> dependent.
                edges[ref].add(span.span_id)
            else:
                edges[ref].add(span.span_id)
    indegree = {sid: 0 for sid in by_id}
    for targets in edges.values():
        for target in targets:
            indegree[target] += 1
    initial_roots = sorted(sid for sid, degree in indegree.items() if degree == 0)
    ready = [sid for sid, degree in indegree.items() if degree == 0]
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
    # Analyze the acyclic induced portion; retain diagnostics for all excluded cyclic nodes.
    valid = set(order)
    best_duration: dict[str, float] = {}
    best_finish: dict[str, float] = {}
    next_span: dict[str, str | None] = {}
    for sid in reversed(order):
        span = by_id[sid]
        candidates = [target for target in sorted(edges[sid]) if target in valid and target in best_duration]
        if candidates:
            target = min(candidates, key=lambda candidate: (-best_duration[candidate], candidate))
            finish = max(span.end, best_finish[target])
            best_finish[sid] = finish
            best_duration[sid] = max(0.0, finish - span.start)
            next_span[sid] = target
        else:
            best_finish[sid] = span.end
            best_duration[sid] = max(0.0, span.end - span.start)
            next_span[sid] = None
    roots = initial_roots
    root = min((sid for sid in roots if sid in best_duration),
               key=lambda sid: (-best_duration[sid], sid), default=None)
    critical_path: list[str] = []
    cursor = root
    while cursor is not None:
        critical_path.append(cursor)
        cursor = next_span[cursor]
    critical_duration = best_duration[root] if root is not None else 0.0
    # Components include isolated and cyclic nodes; count undirected reachability deterministically.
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
    return {"critical_path_duration": critical_duration, "critical_path": critical_path,
            "contributing_spans": critical_path, "span_count": len(spans),
            "diagnostics": sorted(messages)}


def report(source: str | Path, *, max_bytes: int = 16 * 1024 * 1024,
           max_spans: int = 100_000) -> dict[str, Any]:
    path = Path(source)
    if path.stat().st_size > max_bytes:
        raise TraceInputError(f"input exceeds {max_bytes} bytes")
    data = json.loads(path.read_text(encoding="utf-8"))
    spans, diagnostics = parse_trace(data, max_spans=max_spans)
    return analyze(spans, diagnostics)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace")
    parser.add_argument("--max-bytes", type=int, default=16 * 1024 * 1024)
    parser.add_argument("--max-spans", type=int, default=100_000)
    args = parser.parse_args(argv)
    try:
        result = report(args.trace, max_bytes=args.max_bytes, max_spans=args.max_spans)
    except (OSError, json.JSONDecodeError, TraceInputError) as exc:
        print(json.dumps({"error": str(exc)}, sort_keys=True), file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
