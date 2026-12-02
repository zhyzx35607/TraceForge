"""Bounded event-time span indexing and deterministic trace reconstruction."""

from __future__ import annotations

import json
import math
from collections import OrderedDict
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, TextIO


@dataclass(frozen=True, slots=True)
class StitchLimits:
    """Resource and event-time bounds for an incremental index."""

    expiry_seconds: float = 300.0
    max_traces: int = 10_000
    max_spans_per_trace: int = 10_000
    max_line_bytes: int = 1_048_576

    def __post_init__(self) -> None:
        if not math.isfinite(self.expiry_seconds) or self.expiry_seconds <= 0:
            raise ValueError("expiry_seconds must be finite and positive")
        if min(self.max_traces, self.max_spans_per_trace, self.max_line_bytes) < 1:
            raise ValueError("state and line limits must be positive")


def _json(value: dict[str, Any]) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


class SpanIndex:
    """Retain bounded traces and accept spans in arbitrary arrival order.

    Event time is the span's start timestamp. Advancing the watermark expires
    traces whose latest event time is strictly older than the configured window.
    Capacity eviction chooses the least recently observed trace, with trace ID
    as a deterministic tie-breaker.
    """

    def __init__(self, limits: StitchLimits = StitchLimits()) -> None:
        self.limits = limits
        self._traces: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._watermark = -math.inf
        self.diagnostics: list[dict[str, Any]] = []

    @property
    def trace_count(self) -> int:
        return len(self._traces)

    @property
    def span_count(self) -> int:
        return sum(len(trace["spans"]) for trace in self._traces.values())

    def add(self, row: dict[str, Any]) -> list[dict[str, Any]]:
        """Index one span and return deterministic eviction summaries."""
        trace_id = row.get("trace_id")
        span_id = row.get("span_id", row.get("id"))
        if not isinstance(trace_id, str) or not trace_id or not isinstance(span_id, str) or not span_id:
            self.diagnostics.append({"code": "invalid_identifier", "trace_id": trace_id, "span_id": span_id})
            return []
        timestamp = row.get("start", row.get("start_time"))
        valid_timestamp = (not isinstance(timestamp, bool) and isinstance(timestamp, (int, float))
                           and math.isfinite(timestamp))
        if not valid_timestamp:
            self.diagnostics.append({"code": "invalid_timestamp", "trace_id": trace_id, "span_id": span_id})
        event_time = float(timestamp) if valid_timestamp else self._watermark if math.isfinite(self._watermark) else 0.0
        self._watermark = max(self._watermark, event_time)
        evicted = self.expire(self._watermark)
        if trace_id not in self._traces:
            while len(self._traces) >= self.limits.max_traces:
                oldest = min(self._traces, key=lambda key: (self._traces[key]["last_seen"], key))
                evicted.append(self._summary(oldest, "capacity"))
                del self._traces[oldest]
            self._traces[trace_id] = {"spans": {}, "last_seen": event_time, "max_event_time": event_time}
        trace = self._traces[trace_id]
        trace["last_seen"] = max(trace["last_seen"], event_time)
        trace["max_event_time"] = max(trace["max_event_time"], event_time)
        spans = trace["spans"]
        if span_id in spans:
            self.diagnostics.append({"code": "duplicate_span_id", "trace_id": trace_id, "span_id": span_id})
            # Preserve the first arrival to make conflicting duplicates explicit and stable.
            return evicted
        if len(spans) >= self.limits.max_spans_per_trace:
            self.diagnostics.append({"code": "trace_span_limit", "trace_id": trace_id,
                                     "span_id": span_id, "limit": self.limits.max_spans_per_trace})
            return evicted
        spans[span_id] = dict(row)
        self._traces.move_to_end(trace_id)
        return evicted

    def expire(self, watermark: float | None = None) -> list[dict[str, Any]]:
        """Advance event time and summarize all traces beyond the expiry window."""
        if watermark is not None:
            if isinstance(watermark, bool) or not isinstance(watermark, (int, float)) or not math.isfinite(watermark):
                raise ValueError("watermark must be finite")
            self._watermark = max(self._watermark, float(watermark))
        cutoff = self._watermark - self.limits.expiry_seconds
        expired = sorted((key for key, value in self._traces.items()
                          if value["max_event_time"] < cutoff),
                         key=lambda key: (self._traces[key]["max_event_time"], key))
        summaries = [self._summary(key, "expired") for key in expired]
        for key in expired:
            del self._traces[key]
        return summaries

    def traces(self) -> list[dict[str, Any]]:
        """Return a sorted snapshot of all retained reconstructed traces."""
        return [self._reconstruct(key, self._traces[key]["spans"])
                for key in sorted(self._traces)]

    def _summary(self, trace_id: str, reason: str) -> dict[str, Any]:
        result = self._reconstruct(trace_id, self._traces[trace_id]["spans"])
        result["type"] = "trace_summary"
        result["eviction"] = {"reason": reason, "span_count": len(result["spans"]),
                              "event_time": self._traces[trace_id]["max_event_time"]}
        return result

    @staticmethod
    def _reconstruct(trace_id: str, spans: dict[str, dict[str, Any]]) -> dict[str, Any]:
        ids = set(spans)
        edges = {sid: set() for sid in ids}
        diagnostics: list[dict[str, Any]] = []
        invalid_intervals: set[str] = set()
        for sid in sorted(ids):
            span = spans[sid]
            start = span.get("start", span.get("start_time"))
            end = span.get("end", span.get("end_time"))
            if (isinstance(start, bool) or isinstance(end, bool) or not isinstance(start, (int, float))
                    or not isinstance(end, (int, float)) or not math.isfinite(start) or not math.isfinite(end)
                    or end < start):
                invalid_intervals.add(sid)
                diagnostics.append({"code": "invalid_timestamp_interval", "trace_id": trace_id, "span_id": sid})
            parent = span.get("parent_span_id", span.get("parent_id"))
            if parent is not None:
                if not isinstance(parent, str) or not parent:
                    diagnostics.append({"code": "invalid_parent_id", "trace_id": trace_id, "span_id": sid})
                elif parent not in ids:
                    diagnostics.append({"code": "orphan_span", "trace_id": trace_id,
                                        "span_id": sid, "parent_span_id": parent})
                else:
                    edges[parent].add(sid)
        indegree = {sid: 0 for sid in ids}
        for children in edges.values():
            for child in children:
                indegree[child] += 1
        roots = sorted(sid for sid, degree in indegree.items() if degree == 0)
        ready = sorted(roots)
        order: list[str] = []
        while ready:
            sid = ready.pop(0)
            order.append(sid)
            for child in sorted(edges[sid]):
                indegree[child] -= 1
                if indegree[child] == 0:
                    ready.append(child)
                    ready.sort()
        cycle_nodes = sorted(ids - set(order))
        if cycle_nodes:
            diagnostics.append({"code": "cycle", "trace_id": trace_id, "span_ids": cycle_nodes})
        if len(roots) != 1 or cycle_nodes:
            diagnostics.append({"code": "incomplete_trace_roots", "trace_id": trace_id, "root_span_ids": roots})
        children = {sid: sorted(values) for sid, values in edges.items()}
        records = [{"span_id": sid, "parent_span_id": spans[sid].get("parent_span_id", spans[sid].get("parent_id")),
                    "children": children[sid], "span": spans[sid]} for sid in sorted(ids)]
        return {"type": "trace", "trace_id": trace_id, "roots": roots, "spans": records,
                "diagnostics": sorted(diagnostics, key=lambda item: _json(item))}


def stitch(rows: Iterable[dict[str, Any]], *, limits: StitchLimits = StitchLimits()) -> dict[str, Any]:
    """Reconstruct a finite collection with a watermark covering all its spans."""
    index = SpanIndex(limits)
    for row in rows:
        index.add(row)
    expired = index.expire(math.inf if False else (index._watermark + limits.expiry_seconds + 1
                                                  if index._watermark != -math.inf else 0))
    summaries = index.traces() + expired
    summaries.sort(key=lambda item: item["trace_id"])
    return {"traces": summaries, "diagnostics": sorted(index.diagnostics, key=_json)}


def ingest_jsonl(stream: TextIO, *, limits: StitchLimits = StitchLimits()) -> dict[str, Any]:
    """Read JSONL spans, recording malformed or oversized records as diagnostics."""
    index = SpanIndex(limits)
    evictions: list[dict[str, Any]] = []
    for line_number, raw in enumerate(stream, 1):
        if len(raw.encode("utf-8")) > limits.max_line_bytes:
            index.diagnostics.append({"code": "line_too_large", "line": line_number})
            continue
        try:
            row = json.loads(raw)
            if not isinstance(row, dict):
                raise TypeError("record must be an object")
        except (json.JSONDecodeError, ValueError) as exc:
            index.diagnostics.append({"code": "malformed_jsonl", "line": line_number,
                                      "detail": str(exc)[:160]})
            continue
        evictions.extend(index.add(row))
    return {"traces": index.traces(), "evictions": evictions,
            "diagnostics": sorted(index.diagnostics, key=_json)}
