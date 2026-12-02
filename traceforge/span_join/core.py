"""Validated bounded reconstruction of causal traces across services."""

from __future__ import annotations

import json
import math
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, TextIO


@dataclass(frozen=True, slots=True)
class Span:
    trace_id: str
    span_id: str
    service: str
    start_time: float
    end_time: float
    parent_span_id: str | None = None
    attributes: dict[str, Any] | None = None

    @classmethod
    def from_dict(cls, row: dict[str, Any]) -> Span:
        """Parse the canonical JSON span shape and reject invalid identifiers/times."""
        trace_id = _identifier(row.get("trace_id"), "trace_id")
        span_id = _identifier(row.get("span_id"), "span_id")
        service = _identifier(row.get("service"), "service")
        parent = row.get("parent_span_id")
        if parent is not None:
            parent = _identifier(parent, "parent_span_id")
            if parent == span_id:
                raise ValueError("parent_span_id cannot equal span_id")
        start = _timestamp(row.get("start_time"), "start_time")
        end = _timestamp(row.get("end_time"), "end_time")
        if end < start:
            raise ValueError("end_time must be greater than or equal to start_time")
        attributes = row.get("attributes")
        if attributes is not None and not isinstance(attributes, dict):
            raise ValueError("attributes must be a JSON object")
        return cls(trace_id, span_id, service, start, end, parent, attributes)

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {"trace_id": self.trace_id, "span_id": self.span_id,
                                  "service": self.service, "start_time": self.start_time,
                                  "end_time": self.end_time, "parent_span_id": self.parent_span_id}
        if self.attributes is not None:
            result["attributes"] = self.attributes
        return result


@dataclass(frozen=True, slots=True)
class JoinConfig:
    clock_skew_tolerance: float = 0.050
    max_spans: int = 1_000_000
    max_line_bytes: int = 1_048_576

    def __post_init__(self) -> None:
        if not math.isfinite(self.clock_skew_tolerance) or self.clock_skew_tolerance < 0:
            raise ValueError("clock_skew_tolerance must be finite and non-negative")
        if self.max_spans < 1 or self.max_line_bytes < 1:
            raise ValueError("span and line limits must be positive")


def _identifier(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise ValueError(f"{field} must be a non-empty trimmed string")
    if len(value) > 256 or any(ord(char) < 32 for char in value):
        raise ValueError(f"{field} exceeds identifier constraints")
    return value


def _timestamp(value: object, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{field} must be a finite number")
    return float(value)


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def join_spans(spans: Iterable[Span], *, config: JoinConfig = JoinConfig()) -> dict[str, Any]:
    """Join spans by trace and parent IDs, reporting stable duplicate/orphan/skew findings."""
    by_trace: dict[str, dict[str, Span]] = defaultdict(dict)
    diagnostics: list[dict[str, Any]] = []
    seen: dict[tuple[str, str], Span] = {}
    count = 0
    for span in spans:
        count += 1
        if count > config.max_spans:
            raise ValueError(f"span limit exceeded: more than {config.max_spans}")
        key = (span.trace_id, span.span_id)
        if key in seen:
            original = seen[key]
            diagnostics.append({"code": "duplicate_span", "trace_id": span.trace_id,
                                "span_id": span.span_id, "first_service": original.service,
                                "duplicate_service": span.service})
            continue
        seen[key] = span
        by_trace[span.trace_id][span.span_id] = span

    traces = []
    for trace_id in sorted(by_trace):
        items = by_trace[trace_id]
        children: dict[str, list[str]] = defaultdict(list)
        indegree = {span_id: 0 for span_id in items}
        for span_id, span in items.items():
            if span.parent_span_id is None:
                continue
            parent = items.get(span.parent_span_id)
            if parent is None:
                diagnostics.append({"code": "missing_parent", "trace_id": trace_id,
                                    "span_id": span_id, "parent_span_id": span.parent_span_id})
                continue
            children[parent.span_id].append(span_id)
            indegree[span_id] += 1
            delta = span.start_time - parent.end_time
            if delta < -config.clock_skew_tolerance and not math.isclose(
                delta, -config.clock_skew_tolerance, rel_tol=1e-12, abs_tol=1e-12
            ):
                diagnostics.append({"code": "cross_stream_time_inconsistency", "trace_id": trace_id,
                                    "parent_span_id": parent.span_id, "span_id": span_id,
                                    "parent_service": parent.service, "service": span.service,
                                    "gap_seconds": delta, "tolerance_seconds": config.clock_skew_tolerance})
        ready = sorted((sid for sid, degree in indegree.items() if degree == 0),
                       key=lambda sid: (items[sid].start_time, sid))
        order: list[str] = []
        while ready:
            current = ready.pop(0)
            order.append(current)
            for child in sorted(children[current]):
                indegree[child] -= 1
                if indegree[child] == 0:
                    ready.append(child)
                    ready.sort(key=lambda sid: (items[sid].start_time, sid))
        if len(order) != len(items):
            cycle_ids = sorted(set(items) - set(order))
            diagnostics.append({"code": "causal_cycle", "trace_id": trace_id, "span_ids": cycle_ids})
            order.extend(sorted(cycle_ids, key=lambda sid: (items[sid].start_time, sid)))
        traces.append({"trace_id": trace_id, "spans": [items[sid].to_dict() for sid in order]})
    diagnostics.sort(key=_canonical)
    return {"traces": traces, "diagnostics": diagnostics}


def ingest_jsonl(stream: TextIO, *, config: JoinConfig = JoinConfig()) -> dict[str, Any]:
    """Read and validate JSONL input, retaining malformed-line diagnostics."""
    spans: list[Span] = []
    diagnostics: list[dict[str, Any]] = []
    for line_number, raw in enumerate(stream, 1):
        if len(raw.encode("utf-8")) > config.max_line_bytes:
            diagnostics.append({"code": "line_too_large", "line": line_number})
            continue
        try:
            row = json.loads(raw)
            if not isinstance(row, dict):
                raise TypeError("record must be a JSON object")
            spans.append(Span.from_dict(row))
        except (json.JSONDecodeError, TypeError, ValueError) as exc:
            diagnostics.append({"code": "invalid_span", "line": line_number, "detail": str(exc)[:160]})
        if len(spans) > config.max_spans:
            raise ValueError(f"span limit exceeded: more than {config.max_spans}")
    joined = join_spans(spans, config=config)
    joined["diagnostics"].extend(diagnostics)
    joined["diagnostics"].sort(key=_canonical)
    return joined
