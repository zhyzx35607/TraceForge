"""Streaming Chrome Trace Event ingestion and latency analysis."""

from __future__ import annotations

import json
import math
import re
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TextIO


class TraceFormatError(ValueError):
    """The trace stream contains malformed or invalid events."""


@dataclass
class Span:
    trace_id: str
    span_id: str
    parent_id: str | None
    name: str
    component: str
    start_us: float
    end_us: float | None = None
    diagnostics: list[str] = field(default_factory=list)

    @property
    def duration_us(self) -> float:
        return max(0.0, (self.end_us or self.start_us) - self.start_us)


def _event_stream(stream: TextIO) -> Iterator[dict[str, Any]]:
    """Read the top-level traceEvents array one JSON object at a time."""
    decoder = json.JSONDecoder()
    buffer = ""
    position = 0
    found = False
    while True:
        chunk = stream.read(65536)
        if not chunk:
            break
        buffer += chunk
        if not found:
            match = re.search(r'"traceEvents"\s*:\s*\[', buffer)
            if match:
                buffer = buffer[match.end():]
                position = 0
                found = True
            else:
                if len(buffer) > 64:
                    buffer = buffer[-64:]
                continue
        while True:
            while position < len(buffer) and (buffer[position].isspace() or buffer[position] == ","):
                position += 1
            if position >= len(buffer):
                buffer, position = "", 0
                break
            if buffer[position] == "]":
                return
            try:
                event, end = decoder.raw_decode(buffer, position)
            except json.JSONDecodeError as exc:
                if exc.pos >= len(buffer) - 1 or "Unterminated" in exc.msg:
                    break
                raise TraceFormatError(f"invalid trace event JSON: {exc.msg}") from exc
            if not isinstance(event, dict):
                raise TraceFormatError("trace event must be an object")
            yield event
            position = end
        if position:
            buffer = buffer[position:]
            position = 0
    if not found:
        raise TraceFormatError("missing traceEvents array")
    raise TraceFormatError("truncated traceEvents array")


def iter_events(source: str | Path | TextIO) -> Iterator[dict[str, Any]]:
    """Yield trace events with memory bounded by the input chunk and largest event."""
    if hasattr(source, "read"):
        yield from _event_stream(source)  # type: ignore[arg-type]
    else:
        with Path(source).open("r", encoding="utf-8") as stream:
            yield from _event_stream(stream)


def _number(event: dict[str, Any], key: str) -> float:
    value = event.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise TraceFormatError(f"event {key} must be a finite number")
    return float(value)


def ingest(source: str | Path | TextIO) -> tuple[list[Span], list[str]]:
    """Correlate X complete events and B/E pairs, retaining spans for graph analysis."""
    spans: dict[tuple[str, str], Span] = {}
    open_events: dict[tuple[str, str], Span] = {}
    open_stacks: dict[tuple[str, str, str], list[tuple[str, str]]] = defaultdict(list)
    diagnostics: list[str] = []
    sequence = 0
    for event in iter_events(source):
        phase = event.get("ph")
        if phase not in {"X", "B", "E", "b", "e", "i", "I", "C", "M", "s", "t", "f", "n"}:
            raise TraceFormatError(f"unsupported event phase {phase!r}")
        timestamp = _number(event, "ts")
        args = event.get("args") if isinstance(event.get("args"), dict) else {}
        trace_id = str(args.get("trace_id", event.get("trace_id", "default")))
        span_id = str(args.get("span_id", event.get("id", f"event-{sequence}")))
        parent = args.get("parent_span_id", event.get("parent_span_id"))
        parent_id = str(parent) if parent is not None else None
        name = str(event.get("name", "unnamed"))
        component = str(args.get("component", event.get("cat", name)))
        key = (trace_id, span_id)
        sequence += 1
        if phase in {"M", "C", "i", "I", "s", "t", "f", "n"}:
            continue
        if phase == "X":
            duration = _number(event, "dur")
            if duration < 0:
                raise TraceFormatError("event dur must be non-negative")
            if key in spans:
                diagnostics.append(f"duplicate span {trace_id}/{span_id}")
                continue
            spans[key] = Span(trace_id, span_id, parent_id, name, component, timestamp, timestamp + duration)
        elif phase in {"B", "b"}:
            if key in open_events:
                diagnostics.append(f"duplicate begin {trace_id}/{span_id}")
                continue
            open_events[key] = Span(trace_id, span_id, parent_id, name, component, timestamp)
            if phase == "B":
                stack_key = (trace_id, str(event.get("pid", "")), str(event.get("tid", "")))
                open_stacks[stack_key].append(key)
        else:
            if phase == "E" and "span_id" not in args and "id" not in event:
                stack_key = (trace_id, str(event.get("pid", "")), str(event.get("tid", "")))
                stack = open_stacks.get(stack_key, [])
                match_index = next((index for index in range(len(stack) - 1, -1, -1)
                                    if event.get("name") is None or open_events[stack[index]].name == name), None)
                key = stack.pop(match_index) if match_index is not None else key
            elif phase == "E":
                stack_key = (trace_id, str(event.get("pid", "")), str(event.get("tid", "")))
                if key in open_stacks.get(stack_key, []):
                    open_stacks[stack_key].remove(key)
            span = open_events.pop(key, None)
            if span is None:
                diagnostics.append(f"end without begin {trace_id}/{span_id}")
            elif timestamp < span.start_us:
                diagnostics.append(f"negative duration {trace_id}/{span_id}")
            else:
                span.end_us = timestamp
                spans[key] = span
    for key, span in open_events.items():
        span.diagnostics.append("incomplete span closed at start")
        diagnostics.append(f"incomplete span {key[0]}/{key[1]}")
        span.end_us = span.start_us
        spans[key] = span
    return list(spans.values()), diagnostics


def analyze(spans: list[Span], diagnostics: list[str] | None = None) -> dict[str, Any]:
    """Analyze parent-child DAG using duration weights and exclusive self time."""
    messages = list(diagnostics or [])
    by_id = {(span.trace_id, span.span_id): span for span in spans}
    children: dict[tuple[str, str], list[Span]] = defaultdict(list)
    roots: list[Span] = []
    for span in spans:
        parent_key = (span.trace_id, span.parent_id) if span.parent_id else None
        if parent_key and parent_key in by_id:
            children[parent_key].append(span)
        else:
            if span.parent_id:
                messages.append(f"missing parent {span.trace_id}/{span.parent_id} for {span.span_id}")
            roots.append(span)
    visiting: set[tuple[str, str]] = set()
    visited: set[tuple[str, str]] = set()
    order: list[Span] = []

    def visit(span: Span) -> None:
        key = (span.trace_id, span.span_id)
        if key in visiting:
            messages.append(f"cycle detected at {span.trace_id}/{span.span_id}")
            return
        if key in visited:
            return
        visiting.add(key)
        for child in children.get(key, []):
            visit(child)
        visiting.remove(key)
        visited.add(key)
        order.append(span)

    for span in spans:
        visit(span)
    self_time: dict[str, float] = defaultdict(float)
    for span in spans:
        child_time = sum(child.duration_us for child in children.get((span.trace_id, span.span_id), []))
        self_time[span.component] += max(0.0, span.duration_us - child_time)
    path_cache: dict[tuple[str, str], tuple[float, list[str]]] = {}
    for span in order:
        key = (span.trace_id, span.span_id)
        candidates = [(path_cache[(child.trace_id, child.span_id)][0], path_cache[(child.trace_id, child.span_id)][1])
                      for child in children.get(key, []) if (child.trace_id, child.span_id) in path_cache]
        tail_duration, tail = max(candidates, default=(0.0, []), key=lambda item: item[0])
        path_cache[key] = (span.duration_us + tail_duration, [span.span_id, *tail])
    critical = max((path_cache[(root.trace_id, root.span_id)] for root in roots), default=(0.0, []), key=lambda p: p[0])
    return {"critical_path_duration_us": critical[0], "critical_path": critical[1],
            "self_time_us": dict(sorted(self_time.items(), key=lambda item: (-item[1], item[0]))),
            "span_count": len(spans), "diagnostics": messages}


def report(source: str | Path | TextIO) -> dict[str, Any]:
    spans, diagnostics = ingest(source)
    return analyze(spans, diagnostics)
