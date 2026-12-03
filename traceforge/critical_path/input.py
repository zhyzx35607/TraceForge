"""Typed input models and adapters for critical-path trace reconstruction.

The standalone JSON format is an object with ``spans`` and an optional
``causal_links`` array. A span has ``span_id``, ``start``, and ``end`` fields,
with optional ``parent_span_id``, ``service``, and ``operation`` fields. A
causal link has a directed ``source_span_id`` and ``target_span_id`` and an
optional descriptive ``kind``. The ``links`` top-level alias is accepted for
interoperability with TraceForge's normalized trace records.

For example::

    {"timestamp_unit":"ms","spans":[{"span_id":"send","start":0,"end":3},
     {"span_id":"receive","start":8,"end":10}],
     "causal_links":[{"source_span_id":"send","target_span_id":"receive","kind":"follows"}]}

Timestamps are retained in their input numeric form. The optional
``timestamp_unit`` field documents their unit. OTLP nanosecond fields and the
repository's profile microsecond fields carry their units in their names and
are never converted.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

Timestamp = int | float


@dataclass(frozen=True, slots=True)
class TraceSpan:
    """A validated span retaining source timestamps without normalization."""

    span_id: str
    start: Timestamp
    end: Timestamp
    parent_id: str | None = None
    links: tuple[str, ...] = ()
    service: str = "unknown"
    operation: str = "unknown"
    timestamp_unit: str = "unspecified"
    trace_id: str | None = None

    @property
    def duration(self) -> Timestamp:
        return self.end - self.start


@dataclass(frozen=True, slots=True)
class CausalLink:
    """A directed dependency from the source span to the target span."""

    source_span_id: str
    target_span_id: str
    kind: str = "causal"


class TraceInputError(ValueError):
    """Invalid or over-limit critical-path input."""


_MAX_IDENTIFIER_LENGTH = 256
_MAX_UNIT_LENGTH = 32


def _identifier(value: Any, field: str, *, limit: int = _MAX_IDENTIFIER_LENGTH) -> str:
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > limit
        or any(ord(character) < 32 for character in value)
    ):
        raise ValueError(f"{field} must be a non-empty string of at most {limit} characters")
    return value


def _timestamp(value: Any, field: str) -> Timestamp:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{field} must be a finite number")
    try:
        finite = math.isfinite(value)
    except OverflowError:
        finite = False
    if not finite:
        raise ValueError(f"{field} must be a finite number")
    return value


def _timestamp_fields(row: Mapping[str, Any]) -> tuple[Any, Any, str]:
    """Select one supported pair and preserve its declared unit."""
    choices = (
        ("start", "end", None),
        ("start_time", "end_time", None),
        ("start_time_unix_nano", "end_time_unix_nano", "ns"),
        ("start_us", "end_us", "us"),
    )
    for start_key, end_key, implied_unit in choices:
        if start_key in row or end_key in row:
            unit = row.get("timestamp_unit", implied_unit or "unspecified")
            return row.get(start_key), row.get(end_key), unit
    return None, None, row.get("timestamp_unit", "unspecified")


def _span_from_row(row: Mapping[str, Any], default_unit: str) -> tuple[TraceSpan, list[str]]:
    span_id = _identifier(row.get("span_id", row.get("id")), "span_id")
    start_value, end_value, row_unit = _timestamp_fields(row)
    start = _timestamp(start_value, "start")
    end = _timestamp(end_value, "end")
    if end < start:
        raise ValueError("end must be greater than or equal to start")
    try:
        finite_duration = math.isfinite(float(end) - float(start))
    except OverflowError:
        finite_duration = False
    if not finite_duration:
        raise ValueError("end minus start must be finite")
    if row_unit in (None, "unspecified"):
        row_unit = default_unit
    unit = _identifier(row_unit, "timestamp_unit", limit=_MAX_UNIT_LENGTH)

    parent = row.get("parent_span_id", row.get("parent_id"))
    if parent is not None:
        parent = _identifier(parent, "parent_span_id")
    service = row.get("service", row.get("service_name", "unknown"))
    operation = row.get("operation", row.get("name", "unknown"))
    if not isinstance(service, str) or not service or len(service) > _MAX_IDENTIFIER_LENGTH:
        service = "unknown"
    if not isinstance(operation, str) or not operation or len(operation) > _MAX_IDENTIFIER_LENGTH:
        operation = "unknown"

    raw_links = row.get("links", ())
    diagnostics: list[str] = []
    links: list[str] = []
    if raw_links is None:
        raw_links = ()
    if not isinstance(raw_links, (list, tuple)):
        diagnostics.append(f"invalid_links:{span_id}")
        raw_links = ()
    for index, linked_id in enumerate(raw_links):
        try:
            links.append(_identifier(linked_id, f"links[{index}]"))
        except ValueError:
            diagnostics.append(f"invalid_link_reference:{span_id}:{index}")

    trace_id = row.get("trace_id")
    if trace_id is not None:
        trace_id = _identifier(trace_id, "trace_id")
    span = TraceSpan(
        span_id=span_id,
        start=start,
        end=end,
        parent_id=parent,
        links=tuple(sorted(set(links))),
        service=service,
        operation=operation,
        timestamp_unit=unit,
        trace_id=trace_id,
    )
    return span, diagnostics


def parse_input(
    data: Any,
    *,
    max_spans: int = 100_000,
    max_links: int = 200_000,
    trace_id: str | None = None,
) -> tuple[list[TraceSpan], list[CausalLink], list[dict[str, Any]]]:
    """Parse standalone JSON or TraceForge-normalized span/link data.

    Invalid individual records are excluded and returned as structured
    diagnostics. A graph-level missing-reference diagnostic is retained while
    the corresponding typed link remains available for the analyzer to reject
    safely. Embedded ``span.links`` entries follow the repository convention
    that each referenced span is the source and the containing span is target.
    """
    for name, value in (("max_spans", max_spans), ("max_links", max_links)):
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise TraceInputError(f"{name} must be a nonnegative integer")

    root = data
    if isinstance(root, Mapping) and isinstance(root.get("normalized"), Mapping):
        # span_integrity emits a ``normalized`` envelope.
        root = root["normalized"]
    rows = root.get("spans") if isinstance(root, Mapping) else root
    if not isinstance(rows, Sequence) or isinstance(rows, (str, bytes, bytearray)):
        raise TraceInputError("input must contain a spans array")
    if len(rows) > max_spans:
        raise TraceInputError(f"spans must contain at most {max_spans} entries")

    if trace_id is not None:
        try:
            trace_id = _identifier(trace_id, "trace_id")
        except ValueError as exc:
            raise TraceInputError(str(exc)) from exc
    declared_trace_ids = {
        row.get("trace_id")
        for row in rows
        if isinstance(row, Mapping) and isinstance(row.get("trace_id"), str) and row.get("trace_id")
    }
    span_trace_owners: dict[str, set[str]] = {}
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        span_id = row.get("span_id", row.get("id"))
        row_trace_id = row.get("trace_id")
        if isinstance(span_id, str) and isinstance(row_trace_id, str) and row_trace_id:
            span_trace_owners.setdefault(span_id, set()).add(row_trace_id)
    has_unscoped_rows = any(
        isinstance(row, Mapping)
        and (not isinstance(row.get("trace_id"), str) or not row.get("trace_id"))
        for row in rows
    )
    if trace_id is None and (len(declared_trace_ids) > 1 or (declared_trace_ids and has_unscoped_rows)):
        raise TraceInputError("input contains multiple or unscoped traces; select a trace_id")
    if trace_id is not None:
        if not declared_trace_ids or trace_id not in declared_trace_ids:
            raise TraceInputError("trace_id does not identify a trace in the input")
        if has_unscoped_rows:
            raise TraceInputError("trace_id selection requires every span to declare its trace_id")
        rows = [row for row in rows if not isinstance(row, Mapping) or row.get("trace_id") == trace_id]

    declared_unit: Any = root.get("timestamp_unit", "unspecified") if isinstance(root, Mapping) else "unspecified"
    if not isinstance(declared_unit, str) or not declared_unit or len(declared_unit) > _MAX_UNIT_LENGTH:
        raise TraceInputError("timestamp_unit must be a non-empty string of at most 32 characters")

    spans: list[TraceSpan] = []
    diagnostics: list[dict[str, Any]] = []
    seen: set[str] = set()
    embedded_links: list[CausalLink] = []
    for index, row in enumerate(rows):
        if not isinstance(row, Mapping):
            diagnostics.append({"code": "invalid_span", "index": index, "reason": "not_object"})
            continue
        try:
            span, span_messages = _span_from_row(row, declared_unit)
        except (TypeError, ValueError) as exc:
            message = str(exc)[:160]
            code = (
                "invalid_interval"
                if message.startswith("end must be greater than or equal to start")
                else "invalid_span"
            )
            raw_id = row.get("span_id", row.get("id"))
            diagnostic: dict[str, Any] = {"code": code, "index": index, "message": message}
            if isinstance(raw_id, str) and raw_id:
                diagnostic["span_id"] = raw_id
            diagnostics.append(diagnostic)
            continue
        if span.span_id in seen:
            diagnostics.append({"code": "duplicate_span", "span_id": span.span_id, "index": index})
            continue
        seen.add(span.span_id)
        spans.append(span)
        for message in span_messages:
            diagnostics.append({"code": message.partition(":")[0], "span_id": span.span_id})
        embedded_links.extend(
            CausalLink(source_span_id=linked_id, target_span_id=span.span_id) for linked_id in span.links
        )

    raw_links: Any = None
    if isinstance(root, Mapping):
        raw_links = root.get("causal_links", root.get("links", ()))
        if raw_links is None:
            raw_links = ()
    if not isinstance(raw_links, Sequence) or isinstance(raw_links, (str, bytes, bytearray)):
        diagnostics.append({"code": "invalid_links", "reason": "not_array"})
        raw_links = ()
    if len(raw_links) + len(embedded_links) > max_links:
        raise TraceInputError(f"links must contain at most {max_links} entries")

    explicit_links: list[CausalLink] = []
    for index, row in enumerate(raw_links):
        if not isinstance(row, Mapping):
            diagnostics.append({"code": "invalid_link", "index": index, "reason": "not_object"})
            continue
        source_trace = row.get("source_trace_id")
        target_trace = row.get("target_trace_id")
        try:
            source = _identifier(row.get("source_span_id", row.get("from_span_id")), "source_span_id")
            target = _identifier(row.get("target_span_id", row.get("to_span_id")), "target_span_id")
            kind = _identifier(row.get("kind", row.get("relation", "causal")), "kind", limit=64)
        except ValueError as exc:
            diagnostics.append({"code": "invalid_link", "index": index, "message": str(exc)[:160]})
            continue
        if source_trace is not None or target_trace is not None:
            try:
                if source_trace is not None:
                    source_trace = _identifier(source_trace, "source_trace_id")
                if target_trace is not None:
                    target_trace = _identifier(target_trace, "target_trace_id")
            except ValueError as exc:
                diagnostics.append({"code": "invalid_link", "index": index, "message": str(exc)[:160]})
                continue
        source_owners = span_trace_owners.get(source, set())
        target_owners = span_trace_owners.get(target, set())
        ambiguous_id = next(
            (
                span_id
                for span_id, endpoint_trace, owners in (
                    (source, source_trace, source_owners),
                    (target, target_trace, target_owners),
                )
                if endpoint_trace is None and len(owners) > 1
            ),
            None,
        )
        if ambiguous_id is not None:
            diagnostics.append({"code": "ambiguous_link_reference", "span_id": ambiguous_id})
            continue

        declared_default = next(iter(declared_trace_ids)) if len(declared_trace_ids) == 1 else None
        source_scope = source_trace or (next(iter(source_owners)) if source_owners else declared_default)
        target_scope = target_trace or (next(iter(target_owners)) if target_owners else declared_default)
        if trace_id is not None:
            if source_scope is None:
                source_scope = trace_id
            if target_scope is None:
                target_scope = source_scope
            if source_scope != target_scope:
                if trace_id not in (source_scope, target_scope):
                    continue
                diagnostics.append(
                    {
                        "code": "cross_trace_link",
                        "source_trace_id": source_scope,
                        "target_trace_id": target_scope,
                    }
                )
                continue
            if source_scope != trace_id:
                continue
        elif (
            (source_trace is not None and source_trace not in declared_trace_ids)
            or (target_trace is not None and target_trace not in declared_trace_ids)
            or (source_scope is not None and target_scope is not None and source_scope != target_scope)
        ):
            diagnostics.append(
                {
                    "code": "cross_trace_link",
                    "source_trace_id": source_scope,
                    "target_trace_id": target_scope,
                }
            )
            continue
        explicit_links.append(CausalLink(source, target, kind))

    links = embedded_links + explicit_links
    span_ids = {span.span_id for span in spans}
    for span in spans:
        if span.parent_id is not None and span.parent_id not in span_ids:
            diagnostics.append({"code": "missing_parent", "span_id": span.span_id, "parent_span_id": span.parent_id})
    for link in links:
        missing = [span_id for span_id in (link.source_span_id, link.target_span_id) if span_id not in span_ids]
        if missing:
            diagnostics.append(
                {
                    "code": "missing_link_reference",
                    "source_span_id": link.source_span_id,
                    "target_span_id": link.target_span_id,
                    "missing_span_ids": sorted(set(missing)),
                }
            )

    units = sorted({span.timestamp_unit for span in spans})
    if len(units) > 1:
        diagnostics.append({"code": "mixed_timestamp_units", "units": units})
    spans.sort(key=lambda span: span.span_id)
    links.sort(key=lambda link: (link.source_span_id, link.target_span_id, link.kind))
    diagnostics.sort(key=lambda item: (str(item.get("code", "")), repr(sorted(item.items()))))
    return spans, links, diagnostics


def adapt_repository_trace(
    data: Any,
    *,
    max_spans: int = 100_000,
    max_links: int = 200_000,
    trace_id: str | None = None,
) -> tuple[list[TraceSpan], list[CausalLink], list[dict[str, Any]]]:
    """Adapt raw TraceForge span-join or integrity JSON output.

    The adapter uses the existing repository aliases for IDs, timestamps,
    parent IDs, service names, and operation names. Multi-trace integrity
    envelopes require ``trace_id`` so identical span IDs cannot be confused;
    links crossing the selected trace are rejected with diagnostics. Span-join
    reports are expanded into the same scoped span-row input format.
    """
    if isinstance(data, Mapping) and "traces" in data and "spans" not in data:
        raw_traces = data.get("traces")
        if not isinstance(raw_traces, Sequence) or isinstance(raw_traces, (str, bytes, bytearray)):
            raise TraceInputError("span-join output must contain a traces array")
        rows: list[Any] = []
        for item in raw_traces:
            if not isinstance(item, Mapping):
                raise TraceInputError("span-join traces must be objects")
            trace_spans = item.get("spans")
            if not isinstance(trace_spans, Sequence) or isinstance(trace_spans, (str, bytes, bytearray)):
                raise TraceInputError("span-join traces must contain a spans array")
            if len(trace_spans) > max_spans - len(rows):
                raise TraceInputError(f"spans must contain at most {max_spans} entries")
            trace = item.get("trace_id")
            for row in trace_spans:
                if isinstance(row, Mapping) and row.get("trace_id") is None:
                    rows.append({**row, "trace_id": trace})
                else:
                    rows.append(row)
        data = {"spans": rows, "links": data.get("links", ())}
    return parse_input(data, max_spans=max_spans, max_links=max_links, trace_id=trace_id)
