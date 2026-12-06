from __future__ import annotations

import hashlib
from collections import defaultdict
from datetime import UTC, datetime
from typing import Any

from ..service_map import normalize_span


def _attributes(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, list):
        return {
            item["key"]: item.get("value")
            for item in value
            if isinstance(item, dict) and isinstance(item.get("key"), str)
        }
    return {}


def _exception_type(span: dict[str, Any]) -> str | None:
    attributes = _attributes(span.get("attributes"))
    value = span.get("exception_type") or span.get("error_type")
    if not value:
        value = attributes.get("exception.type") or attributes.get("error.type")
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value[:256] or None


def _time(timestamp: int) -> str:
    return datetime.fromtimestamp(timestamp / 1_000_000_000, UTC).isoformat()


def _group_id(exception_type: str | None, message: str | None) -> str:
    raw = f"{exception_type or ''}\0{message or ''}".encode()
    return hashlib.sha256(raw).hexdigest()[:24]


def _matches_text(exception_type: str | None, message: str | None, keyword: str | None) -> bool:
    if not keyword:
        return True
    needle = keyword.casefold()
    return needle in (exception_type or "").casefold() or needle in (message or "").casefold()


def _summary(group_id: str, exception_type: str | None, message: str | None,
             spans: list[dict[str, Any]]) -> dict[str, Any]:
    spans.sort(key=lambda span: (span["timestamp_ns"], span["trace_id"], span["span_id"]))
    first = spans[0]
    latest = spans[-1]
    by_trace: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for span in spans:
        by_trace[span["trace_id"]].append(span)
    traces = []
    for trace_id, trace_spans in by_trace.items():
        representative_span = trace_spans[-1]
        traces.append({
            "trace_id": trace_id,
            "span_id": representative_span["span_id"],
            "span_ids": sorted({span["span_id"] for span in trace_spans}),
            "service": representative_span["service"],
            "services": sorted({span["service"] for span in trace_spans}),
            "time": _time(representative_span["timestamp_ns"]),
            "exception_type": representative_span["exception_type"],
            "message": representative_span["message"],
            "error_span_count": len(trace_spans),
            "timestamp_ns": representative_span["timestamp_ns"],
        })
    traces.sort(key=lambda trace: (trace["timestamp_ns"], trace["trace_id"], trace["span_id"]), reverse=True)
    for trace in traces:
        trace.pop("timestamp_ns")
    representative = traces[0]
    return {
        "id": group_id,
        "exception_type": exception_type,
        "message": message,
        "count": len(traces),
        "error_span_count": len(spans),
        "first_seen": _time(first["timestamp_ns"]),
        "last_seen": _time(latest["timestamp_ns"]),
        "services": sorted({span["service"] for span in spans}),
        "representative": representative,
        "traces": traces,
    }


def query_error_groups(
    spans: list[dict[str, Any]],
    *,
    after_ns: int | None = None,
    before_ns: int | None = None,
    service: str | None = None,
    keyword: str | None = None,
) -> dict[str, Any]:
    """Group failed requests by recorded exception type and message.

    A request is counted once per ``(trace_id, group_id)``. Repeated matching
    error spans in one trace remain visible through ``span_ids`` and
    ``error_span_count``. A type or message must have been recorded for a span
    to enter a named group. Failures with neither value are returned together
    in ``unclassified_failures``.
    """
    if after_ns is not None and (isinstance(after_ns, bool) or after_ns < 0):
        raise ValueError("after_ns must be non-negative")
    if before_ns is not None and (isinstance(before_ns, bool) or before_ns < 0):
        raise ValueError("before_ns must be non-negative")
    if after_ns is not None and before_ns is not None and before_ns < after_ns:
        raise ValueError("before_ns must not precede after_ns")
    if service is not None and (not isinstance(service, str) or len(service) > 256):
        raise ValueError("service must be text of at most 256 characters")
    if keyword is not None and (not isinstance(keyword, str) or len(keyword) > 256):
        raise ValueError("keyword must be text of at most 256 characters")

    grouped: dict[tuple[str | None, str | None], list[dict[str, Any]]] = defaultdict(list)
    unclassified: list[dict[str, Any]] = []
    for raw_span in spans:
        span = normalize_span(raw_span)
        if not span["error"]:
            continue
        timestamp = span["start_time_unix_nano"]
        if after_ns is not None and timestamp < after_ns:
            continue
        if before_ns is not None and timestamp > before_ns:
            continue
        if service and span["service"].casefold() != service.casefold():
            continue

        exception_type = _exception_type(raw_span)
        message = span["error_message"]
        if not _matches_text(exception_type, message, keyword):
            continue
        occurrence = {
            "trace_id": span["trace_id"],
            "span_id": span["span_id"],
            "service": span["service"],
            "timestamp_ns": timestamp,
            "exception_type": exception_type,
            "message": message,
        }
        if exception_type is None and message is None:
            unclassified.append(occurrence)
        else:
            grouped[(exception_type, message)].append(occurrence)

    groups = [
        _summary(_group_id(exception_type, message), exception_type, message, occurrences)
        for (exception_type, message), occurrences in grouped.items()
    ]
    groups.sort(key=lambda group: (group["count"], group["last_seen"], group["id"]), reverse=True)
    unclassified_summary = (
        _summary("unclassified", None, None, unclassified) if unclassified else None
    )
    return {
        "total_failures": sum(group["count"] for group in groups)
        + (unclassified_summary["count"] if unclassified_summary else 0),
        "groups": groups,
        "unclassified_failures": unclassified_summary,
    }
