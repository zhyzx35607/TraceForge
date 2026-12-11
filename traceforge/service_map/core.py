from __future__ import annotations

import hashlib
from collections import defaultdict
from datetime import UTC, datetime
from typing import Any


def _attributes(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, list):
        return {item["key"]: item.get("value") for item in value if isinstance(item, dict) and isinstance(item.get("key"), str)}
    return {}


def normalize_span(span: dict[str, Any]) -> dict[str, Any]:
    """Normalize span fields for trace search, mapping, and investigation."""
    resource = _attributes(span.get("resource_attributes", span.get("resource")))
    attributes = _attributes(span.get("attributes"))
    status = span.get("status") if isinstance(span.get("status"), dict) else {}
    service = span.get("service", resource.get("service.name"))
    if not isinstance(service, str) or not service.strip():
        service = "Unknown service"
    kind = span.get("kind")
    try:
        status_code = int(span.get("status_code", status.get("code", 0)))
    except (TypeError, ValueError):
        status_code = 0
    http_status = span.get("http_status_code", attributes.get("http.response.status_code", attributes.get("http.status_code")))
    grpc_status = span.get("grpc_status_code", attributes.get("rpc.grpc.status_code"))
    try:
        http_status = int(http_status) if http_status is not None else None
    except (TypeError, ValueError):
        http_status = None
    try:
        grpc_status = int(grpc_status) if grpc_status is not None else None
    except (TypeError, ValueError):
        grpc_status = None
    error = bool(span.get("error", False)) or status_code == 2 or (http_status is not None and http_status >= 500) \
        or (grpc_status is not None and grpc_status != 0)
    error_message = (span.get("error_message") or status.get("message") or attributes.get("exception.message")
                     or attributes.get("error.message"))
    if error and isinstance(error_message, str) and error_message.strip():
        from ..retrieval import redact
        error_message = redact(error_message.strip())[:1000]
    else:
        error_message = None
    try:
        start = int(span.get("start_time_unix_nano", 0))
        end = int(span.get("end_time_unix_nano", 0))
    except (TypeError, ValueError):
        start, end = 0, 0
    start = max(0, start)
    end = max(start, end)
    name = span.get("name")
    return {
        "trace_id": str(span.get("trace_id", "")),
        "span_id": str(span.get("span_id", "")),
        "parent_span_id": span.get("parent_span_id") or None,
        "service": service.strip()[:256],
        "name": name[:512] if isinstance(name, str) else "",
        "kind": kind,
        "kind_name": {1: "INTERNAL", 2: "SERVER", 3: "CLIENT", 4: "PRODUCER", 5: "CONSUMER"}.get(kind, "UNSPECIFIED"),
        "start_time_unix_nano": start,
        "end_time_unix_nano": end,
        "status_code": status_code,
        "http_status_code": http_status,
        "grpc_status_code": grpc_status,
        "error_message": error_message,
        "peer_service": span.get("peer_service") or next((str(attributes[key]).strip()[:256] for key in
                               ("peer.service", "server.address", "net.peer.name", "http.host")
                               if isinstance(attributes.get(key), (str, int)) and str(attributes[key]).strip()), None),
        "error": error,
    }


def _time(value: int) -> str:
    return datetime.fromtimestamp(value / 1_000_000_000, UTC).isoformat()


def _edge_id(source: str, target: str, relation: str) -> str:
    raw = f"{source}\0{target}\0{relation}".encode()
    return hashlib.sha256(raw).hexdigest()[:20]


def _call(span: dict, *, client: dict | None = None, servers: list[dict] | None = None,
          parent: dict | None = None, child: dict | None = None) -> dict:
    server_spans = servers or []
    involved = [span, *server_spans]
    if parent is not None and child is not None:
        involved = [parent, child]
    error = any(item["error"] for item in involved)
    status_span = client if client and client["http_status_code"] is not None else None
    if status_span is None:
        status_span = next((item for item in sorted(server_spans,
                                                    key=lambda item: (item["start_time_unix_nano"], item["span_id"]))
                            if item["http_status_code"] is not None), None)
    if status_span is None:
        status_span = child if child is not None else span
    duration = None
    if client is not None:
        duration = (client["end_time_unix_nano"] - client["start_time_unix_nano"]) / 1_000_000
    return {
        "trace_id": span["trace_id"],
        "span_id": span["span_id"],
        "client_span_id": client["span_id"] if client else None,
        "server_span_ids": [item["span_id"] for item in server_spans],
        "span_ids": list(dict.fromkeys(item["span_id"] for item in involved)),
        "started_at_unix_nano": span["start_time_unix_nano"],
        "started_at": _time(span["start_time_unix_nano"]),
        "name": client["name"] if client else span["name"],
        "http_status_code": status_span["http_status_code"],
        "error": error,
        "duration_ms": duration,
        "duration_source": "client span" if duration is not None else None,
    }


def _aggregate(calls: list[dict]) -> list[dict]:
    groups: dict[tuple[str, str, str], list[dict]] = defaultdict(list)
    for call in calls:
        groups[(call["source"], call["target"], call["relation"])].append(call["detail"])
    edges = []
    for (source, target, relation), details in sorted(groups.items()):
        durations = [call["duration_ms"] for call in details if call["duration_ms"] is not None]
        errors = sum(call["error"] for call in details)
        edges.append({
            "id": _edge_id(source, target, relation), "source": source, "target": target,
            "relation": relation, "calls": len(details), "errors": errors,
            "error_rate": errors / len(details) if details else 0.0,
            "trace_count": len({call["trace_id"] for call in details}),
            "client_duration_ms": {
                "count": len(durations), "total": sum(durations) if durations else None,
                "min": min(durations) if durations else None,
                "average": sum(durations) / len(durations) if durations else None,
                "max": max(durations) if durations else None,
            },
            "details": details,
        })
    return edges


def _in_window(timestamp: int, after_ns: int | None, before_ns: int | None) -> bool:
    return (after_ns is None or timestamp >= after_ns) and (before_ns is None or timestamp <= before_ns)


def normalize_status_filter(value: int | str | tuple[str, int] | None) -> tuple[str, int] | None:
    """Normalize an HTTP status filter to an exact code or 4xx/5xx class."""
    if value is None:
        return None
    if isinstance(value, tuple):
        return value
    if isinstance(value, bool):
        raise ValueError("status_code 必须是三位 HTTP 状态码或 4xx/5xx")
    if isinstance(value, int):
        code = value
    else:
        normalized = value.strip().lower()
        if len(normalized) == 3 and normalized[0] in "45" and normalized[1:] == "xx":
            return ("class", int(normalized[0]))
        if not normalized.isdecimal() or len(normalized) != 3:
            raise ValueError("status_code 必须是三位 HTTP 状态码或 4xx/5xx")
        code = int(normalized)
    if not 100 <= code <= 599:
        raise ValueError("status_code 必须是三位 HTTP 状态码或 4xx/5xx")
    return ("exact", code)


def _status_matches(status: int | None, status_filter: tuple[str, int] | None) -> bool:
    if status_filter is None or status is None:
        return status_filter is None
    kind, value = status_filter
    return status == value if kind == "exact" else status // 100 == value


def _call_status_matches(client: dict | None, servers: list[dict], status_filter: tuple[str, int] | None) -> bool:
    """Filter a call by its request status, preferring client then server status."""
    if status_filter is None:
        return True
    status = client.get("http_status_code") if client else None
    if status is None:
        status = next((item.get("http_status_code") for item in sorted(
            servers, key=lambda item: (item["start_time_unix_nano"], item["span_id"]))
                       if item.get("http_status_code") is not None), None)
    return _status_matches(status, status_filter)


def build_service_map(spans: list[dict], after_ns: int | None = None,
                      before_ns: int | None = None, service: str | None = None,
                      status_code: int | str | None = None,
                      trace_ids: set[str] | None = None) -> dict[str, Any]:
    """Aggregate OTLP parent-child relationships, counting each client span once."""
    normalized = [normalize_span(span) for span in spans]
    status_filter = normalize_status_filter(status_code)
    if trace_ids is not None:
        selected_traces = {trace_id.lower() for trace_id in trace_ids}
        normalized = [span for span in normalized if span["trace_id"].lower() in selected_traces]
    calls = _collect_calls(normalized, after_ns, before_ns, service, status_filter)
    edges = _aggregate(calls)
    filtered_spans = [span for span in normalized if _in_window(span["start_time_unix_nano"], after_ns, before_ns)]
    edge_services = {edge["source"] for edge in edges} | {edge["target"] for edge in edges}

    # Status and service filters apply to calls, so node counts must use the
    # exact spans represented by those calls instead of every span in the
    # selected time window.  Keep standalone service nodes useful when a
    # service filter has no cross-service call to represent.
    spans_by_key = {(span["trace_id"], span["span_id"]): span for span in normalized}
    matched_keys = {
        (call["detail"]["trace_id"], span_id)
        for call in calls
        for span_id in call["detail"].get("span_ids", [])
    }
    matched_spans = [spans_by_key[key] for key in matched_keys
                     if key in spans_by_key and _in_window(spans_by_key[key]["start_time_unix_nano"], after_ns, before_ns)]
    status_spans = [span for span in filtered_spans
                    if (not service or span["service"] == service)
                    and span["service"] not in edge_services
                    and _status_matches(span["http_status_code"], status_filter)]
    if status_filter is not None:
        visible_spans = list({(span["trace_id"], span["span_id"]): span
                              for span in [*matched_spans, *status_spans]}.values())
    elif service and calls:
        visible_spans = matched_spans
    elif service:
        visible_spans = [span for span in filtered_spans if span["service"] == service]
    else:
        visible_spans = filtered_spans

    if status_filter is not None:
        services = edge_services | {span["service"] for span in status_spans}
    elif service:
        services = edge_services
        if not calls and any(span["service"] == service for span in filtered_spans):
            services.add(service)
    else:
        services = {span["service"] for span in filtered_spans} | edge_services
    services = sorted(services)
    nodes = [{"id": service, "service": service,
              "spans": sum(span["service"] == service for span in visible_spans)} for service in services]
    for edge in edges:
        edge.pop("details")
    return {"nodes": nodes, "edges": edges, "span_count": len(visible_spans)}


def edge_trace_details(spans: list[dict], edge_id: str, after_ns: int | None = None,
                       before_ns: int | None = None, service: str | None = None,
                       status_code: int | str | None = None,
                       trace_ids: set[str] | None = None) -> list[dict]:
    """Return exact call records aggregated onto one selected edge."""
    normalized = [normalize_span(span) for span in spans]
    if trace_ids is not None:
        selected_traces = {trace_id.lower() for trace_id in trace_ids}
        normalized = [span for span in normalized if span["trace_id"].lower() in selected_traces]
    calls = _collect_calls(normalized, after_ns, before_ns, service,
                           normalize_status_filter(status_code))
    return next((edge["details"] for edge in _aggregate(calls) if edge["id"] == edge_id), [])


def _collect_calls(spans: list[dict], after_ns: int | None, before_ns: int | None,
                   service: str | None = None,
                   status_code: tuple[str, int] | int | str | None = None) -> list[dict]:
    """Collect call details from spans normalized by the public entry point."""
    normalized = spans
    status_filter = normalize_status_filter(status_code)
    by_id = {(span["trace_id"], span["span_id"]): span for span in normalized}
    children: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for span in normalized:
        if span["parent_span_id"]:
            children[(span["trace_id"], span["parent_span_id"])].append(span)
    calls = []
    represented: set[tuple[str, str]] = set()
    for client in normalized:
        if client["kind"] != 3 or not _in_window(client["start_time_unix_nano"], after_ns, before_ns):
            continue
        servers = [child for child in children.get((client["trace_id"], client["span_id"]), [])
                   if child["kind"] == 2 and child["service"] != client["service"]]
        targets = {item["service"] for item in servers}
        if not targets and client["peer_service"] and client["peer_service"] != client["service"]:
            targets.add(client["peer_service"])
        for target in sorted(targets):
            target_servers = [item for item in servers if item["service"] == target]
            involved = [client, *target_servers]
            if not _call_status_matches(client, target_servers, status_filter):
                continue
            if service and service not in {client["service"], target}:
                continue
            calls.append({"source": client["service"], "target": target, "relation": "observed",
                          "detail": _call(client, client=client,
                                          servers=target_servers)})
            represented.add((client["trace_id"], client["span_id"]))
    for child in normalized:
        if child["kind"] != 2 or not child["parent_span_id"] or not _in_window(child["start_time_unix_nano"], after_ns, before_ns):
            continue
        parent = by_id.get((child["trace_id"], child["parent_span_id"]))
        if parent is None:
            if status_filter is not None and not _status_matches(child["http_status_code"], status_filter):
                continue
            if service and service not in {"Unknown parent", child["service"]}:
                continue
            calls.append({"source": "Unknown parent", "target": child["service"], "relation": "missing_parent",
                          "detail": _call(child)})
        elif parent["service"] != child["service"] and parent["kind"] != 3:
            if not _call_status_matches(None, [child], status_filter):
                continue
            if service and service not in {parent["service"], child["service"]}:
                continue
            calls.append({"source": parent["service"], "target": child["service"], "relation": "observed_parent",
                          "detail": _call(child, parent=parent, child=child)})
        elif (parent["kind"] == 3 and parent["service"] != child["service"]
              and (parent["trace_id"], parent["span_id"]) not in represented
              and _in_window(parent["start_time_unix_nano"], after_ns, before_ns)):
            if not _call_status_matches(parent, [child], status_filter):
                continue
            if service and service not in {parent["service"], child["service"]}:
                continue
            calls.append({"source": parent["service"], "target": child["service"], "relation": "observed",
                          "detail": _call(parent, client=parent, servers=[child])})
            represented.add((parent["trace_id"], parent["span_id"]))
    return calls
