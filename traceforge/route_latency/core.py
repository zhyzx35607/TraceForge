from __future__ import annotations

import math
from collections import defaultdict
from datetime import UTC, datetime
from typing import Any

_SORTS = {"request_count", "p95", "error_rate"}


def _percentile(values: list[int], percentile: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(percentile * len(ordered)))
    return ordered[rank - 1] / 1_000_000


def _iso_time(timestamp_ns: int) -> str:
    return datetime.fromtimestamp(timestamp_ns / 1_000_000_000, UTC).isoformat()


def query_route_latency(
    spans: list[dict[str, Any]],
    *,
    start_ns: int | None = None,
    end_ns: int | None = None,
    service: str | None = None,
    sort: str = "request_count",
) -> dict[str, Any]:
    """Rank HTTP server entry spans by exact route template and method.

    P50/P95 use the nearest-rank empirical quantile. A span without a usable
    ``http.route`` stays in an explicitly unnormalized group keyed by its exact
    span name, so the query never infers a template from a request path.
    """
    if sort not in _SORTS:
        raise ValueError("sort must be request_count, p95, or error_rate")
    if start_ns is not None and (isinstance(start_ns, bool) or start_ns < 0):
        raise ValueError("start_ns must be non-negative")
    if end_ns is not None and (isinstance(end_ns, bool) or end_ns < 0):
        raise ValueError("end_ns must be non-negative")
    if start_ns is not None and end_ns is not None and end_ns < start_ns:
        raise ValueError("end_ns must not precede start_ns")
    if service is not None and (not isinstance(service, str) or len(service) > 256):
        raise ValueError("service must be text of at most 256 characters")

    entries = []
    services = set()
    for span in spans:
        if span.get("kind") != 2:
            continue
        request = span.get("http_request")
        request = request if isinstance(request, dict) else {}
        response = span.get("http_response")
        response = response if isinstance(response, dict) else {}
        route = span.get("http_route")
        route = route.strip() if isinstance(route, str) and route.strip() else None
        method = span.get("http_method") or request.get("method")
        method = method if isinstance(method, str) and method.strip() else None
        http_status = span.get("http_status_code") or response.get("status")
        if not route and not method and http_status is None:
            continue

        started = int(span.get("start_time_unix_nano", 0))
        if start_ns is not None and started < start_ns:
            continue
        if end_ns is not None and started > end_ns:
            continue
        service_name = str(span.get("service") or "Unknown service")
        services.add(service_name)
        if service and service_name.casefold() != service.casefold():
            continue

        method = method or ""
        operation_name = span.get("name")
        operation_name = operation_name.strip() if isinstance(operation_name, str) else ""
        route_is_normalized = isinstance(route, str) and bool(route.strip())
        if route_is_normalized:
            route_key = (service_name, method, "normalized", route)
            route_label = route
            route_status = "normalized"
        else:
            operation_label = operation_name or "（无 span 名称）"
            route_key = (service_name, method, "untemplated", operation_label)
            route_label = f"未归一化 · {operation_label}"
            route_status = "untemplated"

        duration_ns = max(0, int(span.get("end_time_unix_nano", started)) - started)
        entries.append({
            "key": route_key,
            "service_name": service_name,
            "method": method,
            "route": route_label,
            "route_status": route_status,
            "operation_name": operation_name or None,
            "trace_id": str(span.get("trace_id", "")),
            "span_id": str(span.get("span_id", "")),
            "started_ns": started,
            "duration_ns": duration_ns,
            "error": bool(span.get("error")),
        })

    grouped: dict[tuple[str, str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for entry in entries:
        grouped[entry["key"]].append(entry)

    routes = []
    for group in grouped.values():
        durations = [entry["duration_ns"] for entry in group]
        errors = sum(entry["error"] for entry in group)
        slowest = max(group, key=lambda entry: (
            entry["duration_ns"], entry["started_ns"], entry["trace_id"], entry["span_id"]
        ))
        first = group[0]
        routes.append({
            "service_name": first["service_name"],
            "route": first["route"],
            "route_status": first["route_status"],
            "operation_name": first["operation_name"],
            "method": first["method"] or None,
            "request_count": len(group),
            "error_count": errors,
            "error_rate": errors / len(group),
            "p50_ms": _percentile(durations, 0.50),
            "p95_ms": _percentile(durations, 0.95),
            "slowest_trace_id": slowest["trace_id"],
            "slowest_span_id": slowest["span_id"],
            "slowest_duration_ms": slowest["duration_ns"] / 1_000_000,
            "slowest_started_at": _iso_time(slowest["started_ns"]),
        })

    sort_key = {
        "request_count": lambda route: route["request_count"],
        "p95": lambda route: route["p95_ms"] or 0,
        "error_rate": lambda route: route["error_rate"],
    }[sort]
    routes.sort(key=lambda route: (
        -sort_key(route), route["service_name"].casefold(), route["route"].casefold(), route["method"] or ""
    ))
    return {
        "services": sorted(services, key=str.casefold),
        "routes": routes,
        "sort": sort,
        "percentile_method": "nearest_rank",
    }
