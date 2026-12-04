from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from datetime import UTC, datetime
from typing import Any


def _attributes(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, list):
        return {item["key"]: item.get("value") for item in value if isinstance(item, dict) and isinstance(item.get("key"), str)}
    return {}


def _repro_attributes(attributes: dict[str, Any]) -> dict[str, Any]:
    """Keep only bounded HTTP fields needed to build a local reproduction draft."""
    exact = {
        "http.request.method", "http.request.method_original", "http.method", "http.url", "http.scheme",
        "http.request.body", "http.request.body.json", "http.request.body.text", "http.request.body.content",
        "http.response.body", "http.response.status_code", "http.status_code",
        "url.full", "url.scheme", "url.path", "url.query", "url.domain",
        "server.address", "server.port", "net.peer.name", "net.peer.ip", "net.peer.port",
        "http.target", "http.host", "http.route", "user_agent.original",
    }
    result: dict[str, Any] = {}
    for key, value in attributes.items():
        lowered = key.lower()
        if lowered not in exact and not lowered.startswith(("http.request.header.", "http.response.header.")):
            continue
        if isinstance(value, str):
            result[key] = value[:8192]
        elif isinstance(value, (int, float)) and not isinstance(value, bool):
            result[key] = value
        elif isinstance(value, list):
            result[key] = [item[:4096] if isinstance(item, str) else item
                           for item in value[:20] if isinstance(item, (str, int, float, bool))]
        elif isinstance(value, dict):
            try:
                body = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
            except (TypeError, ValueError, RecursionError):
                continue
            if len(body) <= 8192:
                result[key] = body
        if len(result) >= 80:
            break
    return result


def normalize_span(span: dict[str, Any]) -> dict[str, Any]:
    """Retain call fields plus bounded HTTP context for explicit repro drafts."""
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
        "http_attributes": _repro_attributes(attributes),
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
        edges.append({
            "id": _edge_id(source, target, relation), "source": source, "target": target,
            "relation": relation, "calls": len(details), "errors": sum(call["error"] for call in details),
            "trace_count": len({call["trace_id"] for call in details}),
            "client_duration_ms": {
                "count": len(durations), "min": min(durations) if durations else None,
                "average": sum(durations) / len(durations) if durations else None,
                "max": max(durations) if durations else None,
            },
            "details": details,
        })
    return edges


def _in_window(timestamp: int, after_ns: int | None, before_ns: int | None) -> bool:
    return (after_ns is None or timestamp >= after_ns) and (before_ns is None or timestamp <= before_ns)


def build_service_map(spans: list[dict], after_ns: int | None = None,
                      before_ns: int | None = None) -> dict[str, Any]:
    """Aggregate OTLP parent-child relationships, counting each client span once."""
    normalized = [normalize_span(span) for span in spans]
    calls = _collect_calls(normalized, after_ns, before_ns)
    edges = _aggregate(calls)
    filtered_spans = [span for span in normalized if _in_window(span["start_time_unix_nano"], after_ns, before_ns)]
    services = sorted({span["service"] for span in filtered_spans} |
                      {edge["source"] for edge in edges} | {edge["target"] for edge in edges})
    nodes = [{"id": service, "service": service,
              "spans": sum(span["service"] == service for span in filtered_spans)} for service in services]
    for edge in edges:
        edge.pop("details")
    return {"nodes": nodes, "edges": edges, "span_count": len(filtered_spans)}


def edge_trace_details(spans: list[dict], edge_id: str, after_ns: int | None = None,
                       before_ns: int | None = None) -> list[dict]:
    """Return exact call records aggregated onto one selected edge."""
    calls = _collect_calls([normalize_span(span) for span in spans], after_ns, before_ns)
    return next((edge["details"] for edge in _aggregate(calls) if edge["id"] == edge_id), [])


def _collect_calls(spans: list[dict], after_ns: int | None, before_ns: int | None) -> list[dict]:
    """Collect call details from spans normalized by the public entry point."""
    normalized = spans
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
            calls.append({"source": client["service"], "target": target, "relation": "observed",
                          "detail": _call(client, client=client,
                                          servers=[item for item in servers if item["service"] == target])})
            represented.add((client["trace_id"], client["span_id"]))
    for child in normalized:
        if child["kind"] != 2 or not child["parent_span_id"] or not _in_window(child["start_time_unix_nano"], after_ns, before_ns):
            continue
        parent = by_id.get((child["trace_id"], child["parent_span_id"]))
        if parent is None:
            calls.append({"source": "Unknown parent", "target": child["service"], "relation": "missing_parent",
                          "detail": _call(child)})
        elif parent["service"] != child["service"] and parent["kind"] != 3:
            calls.append({"source": parent["service"], "target": child["service"], "relation": "observed_parent",
                          "detail": _call(child, parent=parent, child=child)})
        elif (parent["kind"] == 3 and parent["service"] != child["service"]
              and (parent["trace_id"], parent["span_id"]) not in represented
              and _in_window(parent["start_time_unix_nano"], after_ns, before_ns)):
            calls.append({"source": parent["service"], "target": child["service"], "relation": "observed",
                          "detail": _call(parent, client=parent, servers=[child])})
            represented.add((parent["trace_id"], parent["span_id"]))
    return calls
