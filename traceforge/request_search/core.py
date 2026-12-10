from __future__ import annotations

import math
from collections import defaultdict
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit


def _http_path(span: dict[str, Any]) -> str | None:
    route = span.get("http_route")
    if isinstance(route, str) and route.strip():
        return route.strip()

    request = span.get("http_request")
    url = request.get("url") if isinstance(request, dict) else None
    if isinstance(url, str) and url.strip():
        path = urlsplit(url).path
        return path or "/"

    name = span.get("name")
    method = span.get("http_method") or (request.get("method") if isinstance(request, dict) else None)
    if isinstance(name, str) and isinstance(method, str) and method.strip():
        parts = name.split(maxsplit=1)
        if len(parts) == 2 and parts[0].casefold() == method.strip().casefold() and parts[1].startswith("/"):
            return urlsplit(parts[1]).path or "/"
    return None


def _http_status(span: dict[str, Any]) -> int | None:
    response = span.get("http_response")
    value = span.get("http_status_code")
    if value is None and isinstance(response, dict):
        value = response.get("status")
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _status_filter(value: int | str | None) -> tuple[str, int] | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise TypeError("status_code must be an HTTP status code or class such as 5xx")
    if isinstance(value, int):
        return ("exact", value)
    normalized = value.strip().lower()
    if len(normalized) == 3 and normalized[0] in "12345" and normalized[1:] == "xx":
        return ("class", int(normalized[0]))
    if normalized.isdecimal():
        return ("exact", int(normalized))
    raise ValueError("status_code must be an HTTP status code or class such as 5xx")


def _status_matches(status: int | None, filter_value: tuple[str, int] | None) -> bool:
    if filter_value is None:
        return True
    if status is None:
        return False
    kind, value = filter_value
    return status == value if kind == "exact" else status // 100 == value


def _entry_span(spans: list[dict[str, Any]]) -> dict[str, Any] | None:
    servers = [span for span in spans if span.get("kind") == 2]
    if not servers:
        return None
    return min(servers, key=lambda span: (
        bool(span.get("parent_span_id")),
        not bool(_http_path(span) or _http_status(span) is not None or span.get("http_method")),
        int(span.get("start_time_unix_nano", 0)),
        str(span.get("span_id", "")),
    ))


def search_requests(
    spans: list[dict[str, Any]],
    *,
    path: str | None = None,
    service: str | None = None,
    status_code: int | str | None = None,
    min_duration_ms: float | None = None,
    max_duration_ms: float | None = None,
) -> dict[str, Any]:
    """Find stored request entry spans and return one result per trace."""
    for name, value in (("min_duration_ms", min_duration_ms), ("max_duration_ms", max_duration_ms)):
        if value is not None and (isinstance(value, bool) or not math.isfinite(value) or value < 0):
            raise ValueError(f"{name} must be a non-negative finite number")
    if min_duration_ms is not None and max_duration_ms is not None and min_duration_ms > max_duration_ms:
        raise ValueError("min_duration_ms must not exceed max_duration_ms")

    status_filter = _status_filter(status_code)
    path_filter = path.strip().casefold() if isinstance(path, str) else ""
    service_filter = service.strip().casefold() if isinstance(service, str) else ""
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for span in spans:
        trace_id = span.get("trace_id")
        if isinstance(trace_id, str) and trace_id:
            grouped[trace_id].append(span)

    results = []
    for trace_id, trace_spans in grouped.items():
        span = _entry_span(trace_spans)
        if span is None:
            continue
        request_path = _http_path(span)
        http_status = _http_status(span)
        entry_service = str(span.get("service") or "Unknown service")
        started_ns = int(span.get("start_time_unix_nano", 0))
        duration_ms = max(0, int(span.get("end_time_unix_nano", started_ns)) - started_ns) / 1_000_000

        if path_filter and (request_path is None or path_filter not in request_path.casefold()):
            continue
        if service_filter and not any(
            service_filter == str(trace_span.get("service") or "").casefold()
            for trace_span in trace_spans
        ):
            continue
        if not _status_matches(http_status, status_filter):
            continue
        if min_duration_ms is not None and duration_ms < min_duration_ms:
            continue
        if max_duration_ms is not None and duration_ms > max_duration_ms:
            continue

        results.append({
            "trace_id": trace_id,
            "started_at": datetime.fromtimestamp(started_ns / 1_000_000_000, UTC).isoformat(),
            "path": request_path,
            "http_status_code": http_status,
            "duration_ms": duration_ms,
            "entry_service": entry_service,
        })

    results.sort(key=lambda result: (result["started_at"], result["trace_id"]), reverse=True)
    return {"results": results, "total": len(results)}
