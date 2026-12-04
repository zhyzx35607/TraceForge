from __future__ import annotations

import base64
import binascii
import json
import math
from datetime import UTC, datetime
from typing import Any


def _cursor_encode(position: tuple[int, str] | None) -> str | None:
    if position is None:
        return None
    value = json.dumps(position, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def _cursor_decode(value: str | None) -> tuple[int, str] | None:
    if value is None or value == "":
        return None
    try:
        padding = "=" * (-len(value) % 4)
        rowid, trace_id = json.loads(base64.urlsafe_b64decode(value + padding))
        if isinstance(rowid, bool) or not isinstance(rowid, int) or rowid < 1:
            raise ValueError
        if not isinstance(trace_id, str) or not trace_id:
            raise ValueError
        return rowid, trace_id
    except (ValueError, TypeError, binascii.Error, json.JSONDecodeError) as exc:
        raise ValueError("invalid live-tail cursor") from exc


def _span_contains_text(span: dict[str, Any], search: str) -> bool:
    pending: list[Any] = [
        span.get("error_message"),
        span.get("attributes"),
        span.get("resource_attributes"),
        span.get("http_attributes"),
    ]
    needle = search.casefold()
    while pending:
        value = pending.pop()
        if isinstance(value, str):
            if needle in value.casefold():
                return True
        elif isinstance(value, dict):
            pending.extend(value.keys())
            pending.extend(value.values())
        elif isinstance(value, list):
            pending.extend(value)
    return False


def _matches(trace: dict[str, Any], spans: list[dict[str, Any]], *, service: str | None, operation: str | None,
             status: str | None, min_duration_ms: float | None, max_duration_ms: float | None,
             search: str | None) -> bool:
    if service and not any(service.casefold() in item.casefold() for item in trace["services"]):
        return False
    if operation and operation.casefold() not in trace["operation"].casefold():
        return False
    if status == "error" and not trace["error"]:
        return False
    if status == "ok" and trace["error"]:
        return False
    if min_duration_ms is not None and trace["latency_ms"] < min_duration_ms:
        return False
    if max_duration_ms is not None and trace["latency_ms"] > max_duration_ms:
        return False
    if search:
        haystack = " ".join([trace["trace_id"], trace["operation"], *trace["services"]]).casefold()
        if search.casefold() not in haystack and not any(_span_contains_text(span, search) for span in spans):
            return False
    return True


def query_live_traces(
    store: Any,
    *,
    cursor: str | None = None,
    service: str | None = None,
    operation: str | None = None,
    status: str | None = None,
    min_duration_ms: float | None = None,
    max_duration_ms: float | None = None,
    search: str | None = None,
    selected_trace_id: str | None = None,
    newest_first: bool = True,
    limit: int = 100,
) -> dict[str, Any]:
    """Return the filtered current trace list and a global import high-water cursor.

    SQLite's import-table rowid gives imports a stable insertion order. The
    trace ID breaks ties for traces ingested in the same import.
    """
    if status not in (None, "", "all", "error", "ok"):
        raise ValueError("status must be 'error' or 'ok'")
    if min_duration_ms is not None and (not math.isfinite(min_duration_ms) or min_duration_ms < 0):
        raise ValueError("min_duration_ms must be finite and non-negative")
    if max_duration_ms is not None and (not math.isfinite(max_duration_ms) or max_duration_ms < 0):
        raise ValueError("max_duration_ms must be finite and non-negative")
    if min_duration_ms is not None and max_duration_ms is not None and min_duration_ms > max_duration_ms:
        raise ValueError("min_duration_ms cannot exceed max_duration_ms")
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
        raise ValueError("limit must be between 1 and 500")
    for field, value in (("service", service), ("operation", operation), ("search", search),
                         ("selected_trace_id", selected_trace_id)):
        if value is not None and (not isinstance(value, str) or len(value) > 256):
            raise ValueError(f"{field} must be text of at most 256 characters")

    previous = _cursor_decode(cursor)
    grouped: dict[str, dict[str, Any]] = {}
    investigations: dict[str, str] = {}
    with store.connect() as db:
        rows = db.execute("""
            SELECT t.trace_id, t.data, i.rowid AS import_order, i.created_at AS arrived_at
            FROM trace_spans AS t JOIN trace_imports AS i ON i.id=t.import_id
            ORDER BY i.rowid, t.trace_id, t.span_id
        """)
        for row in rows:
            span = json.loads(row["data"])
            trace_id = row["trace_id"]
            position = (row["import_order"], trace_id)
            trace = grouped.setdefault(trace_id, {
                "trace_id": trace_id,
                "spans": [],
                "arrival": position,
                "arrived_at": row["arrived_at"],
            })
            trace["spans"].append(span)
            if position > trace["arrival"]:
                trace["arrival"] = position
                trace["arrived_at"] = row["arrived_at"]

        for row in db.execute("""
            SELECT DISTINCT s.trace_id, i.id
            FROM investigation_spans AS s JOIN investigations AS i ON i.id=s.investigation_id
            ORDER BY i.updated_at DESC, i.id
        """):
            investigations.setdefault(row["trace_id"], row["id"])

    latest = max((trace["arrival"] for trace in grouped.values()), default=None)
    traces = []
    selected_trace = None
    for trace in grouped.values():
        spans = trace["spans"]
        started = min(int(span.get("start_time_unix_nano", 0)) for span in spans)
        ended = max(int(span.get("end_time_unix_nano", 0)) for span in spans)
        roots = [span for span in spans if not span.get("parent_span_id")]
        operation_name = next((span.get("name", "") for span in sorted(
            roots or spans, key=lambda item: (int(item.get("start_time_unix_nano", 0)), item.get("span_id", "")))
            if span.get("name")), "")
        services = sorted({str(span.get("service", "Unknown service")) for span in spans})
        error = any(bool(span.get("error")) or span.get("status_code") == 2 for span in spans)
        latency_ms = max(0, ended - started) / 1_000_000
        summary = {
            "trace_id": trace["trace_id"],
            "span_count": len(spans),
            "services": services,
            "operation": operation_name,
            "started_at": datetime.fromtimestamp(started / 1_000_000_000, UTC).isoformat(),
            "arrived_at": trace["arrived_at"],
            "status": "error" if error else "ok",
            "error": error,
            "latency_ms": latency_ms,
            "investigation_id": investigations.get(trace["trace_id"]),
            "detail_url": f"/?view=service_map&trace_id={trace['trace_id']}#trace-detail",
            "investigation_url": (f"/?view=service_map&investigation={investigations[trace['trace_id']]}"
                                  if trace["trace_id"] in investigations else None),
            "is_new": previous is not None and trace["arrival"] > previous,
        }
        if trace["trace_id"] == selected_trace_id:
            selected_trace = summary
        if _matches(summary, spans, service=service, operation=operation, status=status,
                    min_duration_ms=min_duration_ms, max_duration_ms=max_duration_ms, search=search):
            traces.append((trace["arrival"], summary))

    traces.sort(key=lambda item: item[0], reverse=newest_first)
    return {
        "traces": [summary for _, summary in traces[:limit]],
        "cursor": _cursor_encode(latest) or cursor,
        "selected_trace_id": selected_trace_id,
        "selected_trace": selected_trace,
    }
