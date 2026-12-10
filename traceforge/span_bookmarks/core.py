from __future__ import annotations

from datetime import UTC, datetime


def _trace_time(start_time_unix_nano: int) -> str:
    seconds, nanoseconds = divmod(int(start_time_unix_nano), 1_000_000_000)
    instant = datetime.fromtimestamp(seconds, UTC)
    fraction = f".{nanoseconds:09d}".rstrip("0") if nanoseconds else ""
    return f"{instant.strftime('%Y-%m-%dT%H:%M:%S')}{fraction}Z"


def list_span_bookmarks(store, service: str | None = None) -> dict:
    """Return bookmarked spans and all services represented in the list."""
    rows = store.bookmarked_trace_spans()
    bookmarks = []
    services = set()
    selected_service = service.strip().casefold() if service and service.strip() else None

    for span, annotation in rows:
        if not annotation.get("bookmarked", False):
            continue
        service_name = span.get("service") or "Unknown service"
        services.add(service_name)
        if selected_service and service_name.casefold() != selected_service:
            continue
        start = int(span.get("start_time_unix_nano", 0))
        end = int(span.get("end_time_unix_nano", start))
        bookmarks.append({
            "trace_id": span["trace_id"],
            "span_id": span["span_id"],
            "service": service_name,
            "name": span.get("name", ""),
            "duration_ms": max(0, end - start) / 1_000_000,
            "trace_time": _trace_time(start),
            "start_time_unix_nano": start,
            "end_time_unix_nano": end,
            "note": annotation.get("note", ""),
            "labels": annotation.get("labels", []),
            "severity": annotation.get("severity", "medium"),
            "bookmarked": True,
        })

    return {"bookmarks": bookmarks, "services": sorted(services, key=str.casefold)}
