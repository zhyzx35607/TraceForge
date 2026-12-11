"""Turn TraceForge's OTLP JSON and Chrome trace inputs into shareable reports."""

from __future__ import annotations

import html
import json
import math
import re
from collections import defaultdict
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from ..otlp_ingest.core import IngestResult, read_otlp_json
from ..profile import Span, ingest, iter_events

_MESSAGE_KEYS = {"message", "msg", "log", "text", "error", "detail", "description"}
_MESSAGE_ATTRIBUTE_KEYS = _MESSAGE_KEYS | {
    "error.message", "error.type", "exception.message", "exception.stacktrace", "exception.type",
    "http.method", "http.request.method", "http.response.status_code", "http.response.status_text",
    "http.route", "http.status_code", "rpc.grpc.status_code", "rpc.method", "rpc.service", "rpc.system",
}
_ERROR_WORDS = ("error", "exception", "failed", "failure")
_FAILED_VALUES = {"error", "failed", "failure", "false", "timeout", "timed_out"}


def _event_key(event: dict[str, Any], sequence: int) -> tuple[str, str]:
    args = event.get("args") if isinstance(event.get("args"), dict) else {}
    return (str(args.get("trace_id", event.get("trace_id", "default"))),
            str(args.get("span_id", event.get("id", f"event-{sequence}"))))


def _messages(value: Any, key: str = "") -> list[str]:
    found: list[str] = []
    if isinstance(value, dict):
        for name, item in value.items():
            if name.casefold() in _MESSAGE_KEYS and isinstance(item, (str, int, float)):
                text = str(item).strip()
                if text:
                    found.append(text)
            elif isinstance(item, (dict, list)):
                found.extend(_messages(item, name))
    elif isinstance(value, list):
        for item in value:
            found.extend(_messages(item, key))
    return list(dict.fromkeys(found))


def _locations(value: Any) -> list[str]:
    found: list[str] = []

    def visit(item: Any) -> None:
        if isinstance(item, dict):
            keys = {str(key).casefold(): val for key, val in item.items()}
            path = next((keys[key] for key in ("file", "filename", "path", "source", "url")
                         if isinstance(keys.get(key), str) and keys[key]), None)
            line = next((keys[key] for key in ("line", "lineno", "line_number")
                         if isinstance(keys.get(key), (int, str)) and str(keys[key]).isdigit()), None)
            column = next((keys[key] for key in ("column", "col", "column_number")
                           if isinstance(keys.get(key), (int, str)) and str(keys[key]).isdigit()), None)
            if path:
                location = str(path)
                if line is not None:
                    location += f":{line}"
                    if column is not None:
                        location += f":{column}"
                found.append(location)
            for child in item.values():
                if isinstance(child, (dict, list)):
                    visit(child)
        elif isinstance(item, list):
            for child in item:
                visit(child)

    visit(value)
    return list(dict.fromkeys(found))


def _explicit_outcome(event: dict[str, Any]) -> str | None:
    args = event.get("args") if isinstance(event.get("args"), dict) else {}
    for source in (event, args):
        for key in ("outcome", "status", "result"):
            value = source.get(key)
            if isinstance(value, (str, int, float)) and str(value).strip():
                return f"{key}: {value}"
    return None


def _is_error(event: dict[str, Any], messages: list[str]) -> bool:
    args = event.get("args") if isinstance(event.get("args"), dict) else {}
    label = " ".join((str(event.get("name", "")), str(event.get("cat", "")))).casefold()
    if any(word in label for word in _ERROR_WORDS):
        return True
    if any(key in args for key in ("error", "exception")):
        return True
    status = args.get("status", event.get("status"))
    if (status is False or status == 2 or
            (isinstance(status, str) and status.casefold() in _FAILED_VALUES)):
        return True
    status_code = args.get("http.response.status_code", args.get(
        "http.status_code", args.get("http_status_code", args.get("status_code"))))
    if isinstance(status_code, (int, float)) and not isinstance(status_code, bool) and status_code >= 500:
        return True
    return any("exception" in message.casefold() or message.casefold().startswith("error:")
               for message in messages)


def _error_details(event: dict[str, Any], messages: list[str]) -> list[str]:
    args = event.get("args") if isinstance(event.get("args"), dict) else {}
    details: list[str] = []
    for source in (event, args):
        for key in ("error", "exception"):
            value = source.get(key)
            if isinstance(value, str) and value.strip():
                details.append(value.strip())
            elif isinstance(value, (dict, list)):
                details.extend(_messages(value))
    return list(dict.fromkeys(details or messages))


def _format_duration(duration_us: float) -> str:
    if duration_us >= 1_000_000:
        return f"{duration_us / 1_000_000:.2f} s"
    if duration_us >= 1_000:
        return f"{duration_us / 1_000:.2f} ms"
    return f"{duration_us:g} µs"


def _node(span: Span, records: list[dict[str, Any]], slow_us: float) -> dict[str, Any]:
    messages: list[str] = []
    locations: list[str] = []
    errors: list[str] = []
    outcomes: list[str] = []
    for event in records:
        event_messages = _messages(event)
        messages.extend(event_messages)
        locations.extend(_locations(event))
        outcome = _explicit_outcome(event)
        if outcome:
            outcomes.append(outcome)
        if _is_error(event, event_messages):
            errors.extend(_error_details(event, event_messages))
    messages = list(dict.fromkeys(messages))
    locations = list(dict.fromkeys(locations))
    errors = list(dict.fromkeys(errors))
    return {
        "trace_id": span.trace_id,
        "span_id": span.span_id,
        "parent_id": span.parent_id,
        "name": span.name,
        "component": span.component,
        "start_us": span.start_us,
        "duration_us": span.duration_us,
        "end_us": span.start_us + span.duration_us,
        "duration": _format_duration(span.duration_us),
        "slow": span.duration_us >= slow_us,
        "messages": messages,
        "error": bool(errors) or any(_is_error(event, _messages(event)) for event in records),
        "error_messages": errors,
        "locations": locations,
        "recorded_outcomes": outcomes,
        "span_notes": [],
        "children": [],
    }


def build_report(trace: str | Path, *, slow_ms: float = 500.0) -> dict[str, Any]:
    """Load an OTLP JSON or Chrome Trace Event file through TraceForge's readers."""
    if not math.isfinite(slow_ms) or slow_ms < 0:
        raise ValueError("slow_ms must be a finite non-negative number")
    source = Path(trace)
    otlp = read_otlp_json(source)
    diagnostic_codes = {item["code"] for item in otlp.diagnostics}
    if not diagnostic_codes.intersection({"invalid_payload", "invalid_json", "input_error", "payload_too_large"}):
        return _build_otlp_report(source.name, otlp, slow_ms)

    events = list(iter_events(source))
    spans, diagnostics = ingest(source)
    by_span: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    outcome_events: list[tuple[float, int, str]] = []
    for sequence, event in enumerate(events):
        key = _event_key(event, sequence)
        by_span[key].append(event)
        outcome = _explicit_outcome(event)
        if outcome:
            timestamp = event.get("ts", sequence)
            if isinstance(timestamp, (int, float)) and not isinstance(timestamp, bool):
                if event.get("ph") == "X":
                    timestamp += event["dur"]
                outcome_events.append((float(timestamp), sequence, outcome))

    threshold_us = slow_ms * 1_000
    nodes = {_key(span): _node(span, by_span.get(_key(span), []), threshold_us) for span in spans}
    return _assemble_report(source.name, {span.trace_id for span in spans}, nodes, diagnostics,
                            outcome_events, slow_ms)


def _build_otlp_report(source: str, result: IngestResult, slow_ms: float) -> dict[str, Any]:
    threshold_us = slow_ms * 1_000
    nodes: dict[tuple[str, str], dict[str, Any]] = {}
    outcome_events: list[tuple[float, int, str]] = []
    for sequence, span in enumerate(result.spans):
        attributes = {item["key"]: item["value"] for item in span["attributes"]}
        resource_attributes = {item["key"]: item["value"] for item in span["resource_attributes"]}
        scope = span.get("scope", {})
        scope_attributes = {item["key"]: item["value"] for item in scope.get("attributes", [])}
        status = span["status"]
        status_code = status["code"]
        http_key, http_status = _http_status(attributes)
        exception_message = _string_attribute(attributes, "exception.message")
        exception_type = _string_attribute(attributes, "exception.type")
        status_message = status["message"].strip()
        is_error = status_code == 2 or (http_status is not None and http_status >= 500)
        is_error = is_error or bool(exception_message or exception_type)

        messages = [message for message in (status_message, exception_message) if message]
        if scope.get("name"):
            messages.append(f"scope.name: {scope['name']}")
        messages.extend(_attribute_messages(resource_attributes))
        messages.extend(_attribute_messages(scope_attributes, prefix="scope."))
        messages.extend(_attribute_messages(attributes))
        messages = list(dict.fromkeys(messages))

        error_messages = [message for message in (status_message, exception_message) if message]
        if is_error:
            for key in ("error.message", "error", "exception.type", "error.type"):
                value = _string_attribute(attributes, key)
                if value:
                    error_messages.append(f"{key}: {value}")
        error_messages = list(dict.fromkeys(error_messages))
        if is_error and not error_messages:
            error_messages.append("HTTP server error" if http_status is not None and http_status >= 500
                                  else "OTLP error status recorded")

        outcome_parts: list[str] = []
        if is_error:
            outcome_parts.append("status: error")
        elif status_code == 1:
            outcome_parts.append("status: ok")
        if http_key and http_status is not None:
            outcome_parts.append(f"{http_key}: {http_status}")
        if status_message:
            outcome_parts.append(f"status message: {status_message}")

        start_us = span["start_time_unix_nano"] / 1_000
        end_us = span["end_time_unix_nano"] / 1_000
        duration_us = end_us - start_us
        name = span["name"] or "unnamed"
        service = resource_attributes.get("service.name")
        scope_name = scope.get("name")
        component = service if isinstance(service, str) and service else (
            scope_name if isinstance(scope_name, str) and scope_name else name)
        locations = _otlp_locations(attributes)
        node = {
            "trace_id": span["trace_id"],
            "span_id": span["span_id"],
            "parent_id": span["parent_span_id"],
            "name": name,
            "component": component,
            "start_us": start_us,
            "duration_us": duration_us,
            "end_us": end_us,
            "duration": _format_duration(duration_us),
            "slow": duration_us >= threshold_us,
            "messages": messages,
            "error": is_error,
            "error_messages": list(dict.fromkeys(error_messages)),
            "locations": locations,
            "recorded_outcomes": outcome_parts,
            "span_notes": [],
            "children": [],
        }
        key = (span["trace_id"], span["span_id"])
        nodes[key] = node
        if outcome_parts:
            outcome_events.append((span["end_time_unix_nano"], sequence, " · ".join(outcome_parts)))

    diagnostics = [f"{item['code']}: {item['record']}: {item['message']}" for item in result.diagnostics]
    return _assemble_report(source, {span["trace_id"] for span in result.spans}, nodes,
                            diagnostics, outcome_events, slow_ms)


def build_report_from_spans(trace_id: str, spans: list[dict[str, Any]], *, slow_ms: float = 500.0) -> dict[str, Any]:
    """Build the same compact report from spans already stored by TraceForge."""
    if not math.isfinite(slow_ms) or slow_ms < 0:
        raise ValueError("slow_ms must be a finite non-negative number")
    selected = [span for span in spans if str(span.get("trace_id", "")).lower() == trace_id.lower()]
    if not selected:
        raise ValueError("trace has no stored spans")

    # Persisted OTLP spans already use this shape. Accept mappings too so reports
    # remain usable with data produced by TraceForge's other import paths.
    normalized: list[dict[str, Any]] = []
    for span in selected:
        item = dict(span)
        item["attributes"] = _attribute_map_to_list(item.get("attributes", []))
        item["resource_attributes"] = _attribute_map_to_list(item.get("resource_attributes", []))
        status = item.get("status")
        if not isinstance(status, dict):
            status = {"code": 2 if item.get("error") else 0,
                      "message": str(item.get("error_message", "") or "")}
        item["status"] = {
            "code": status.get("code", 0),
            "message": str(status.get("message", "") or ""),
        }
        if not isinstance(item.get("scope"), dict):
            item["scope"] = {}
        normalized.append(item)

    report = _build_otlp_report(f"Trace {trace_id}", IngestResult(spans=normalized), slow_ms)
    report["trace_id"] = trace_id.lower()
    report_nodes = {node["span_id"]: node for node, _ in _walk(report.get("timeline", []))}
    for span in normalized:
        node = report_nodes.get(span["span_id"])
        notes = span.get("span_notes")
        if node is not None and isinstance(notes, list):
            node["span_notes"] = [
                {key: note.get(key) for key in ("id", "body", "created_at", "updated_at")}
                for note in notes
                if isinstance(note, dict) and isinstance(note.get("body"), str) and note["body"].strip()
            ]
    entry = _entry_span(normalized)
    attributes = _attribute_map(entry.get("attributes", []))
    method = _first_string(attributes, "http.request.method", "http.method")
    name = str(entry.get("name") or "unnamed")
    route = _first_string(attributes, "http.route", "url.path", "http.target", "http.request.target")
    if route:
        route = urlsplit(route).path or route.split("?", 1)[0]
    if not route:
        route = _request_path_from_name(name)
    status_code = _http_status(attributes)[1]
    if status_code is None:
        raw_status = entry.get("status_code")
        if isinstance(raw_status, int) and not isinstance(raw_status, bool):
            status_code = raw_status
    if not method:
        method_match = re.match(r"^([A-Z]+)\s+", name)
        method = method_match.group(1) if method_match else None
    service = _first_string(_attribute_map(entry.get("resource_attributes", [])), "service.name")
    if not service:
        scope = entry.get("scope") if isinstance(entry.get("scope"), dict) else {}
        service = _first_string(_attribute_map(scope.get("attributes", [])), "service.name")
    report["request"] = {
        "method": method,
        "path": route,
        "status_code": status_code,
        "name": name,
        "service": service,
    }
    report["duration_us"] = _trace_duration_us(normalized)
    report["duration"] = _format_duration(report["duration_us"])
    report["summary"] = (
        f"该请求记录了 {report['span_count']} 个调用，其中 {report['error_count']} 个异常调用、"
        f"{report['slow_count']} 个慢调用，入口耗时 {report['duration']}。"
        "报告只汇总链路中已采集的信息，不推断未记录的根因。"
    )
    return report


def _attribute_map_to_list(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, dict):
        return [{"key": str(key), "value": item} for key, item in value.items()]
    if isinstance(value, list):
        result = []
        for item in value:
            if not isinstance(item, dict) or not isinstance(item.get("key"), str):
                continue
            raw = item.get("value")
            if isinstance(raw, dict) and len(raw) == 1:
                kind, wrapped = next(iter(raw.items()))
                if kind in {"stringValue", "boolValue", "intValue", "doubleValue", "arrayValue", "kvlistValue"}:
                    raw = wrapped
            result.append({"key": item["key"], "value": raw})
        return result
    return []


def _attribute_map(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, list):
        return {item["key"]: item.get("value") for item in value
                if isinstance(item, dict) and isinstance(item.get("key"), str)}
    return {}


def _first_string(attributes: dict[str, Any], *names: str) -> str | None:
    for name in names:
        value = attributes.get(name)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _entry_span(spans: list[dict[str, Any]]) -> dict[str, Any]:
    roots = [span for span in spans if not span.get("parent_span_id")]
    candidates = roots or spans
    server = [span for span in candidates if span.get("kind") == 2]
    return min(server or candidates, key=lambda span: (span.get("start_time_unix_nano", 0), span.get("span_id", "")))


def _request_path_from_name(name: str) -> str | None:
    match = re.match(r"^[A-Z]+\s+(\S+)", name)
    if not match:
        return None
    return match.group(1).split("?", 1)[0]


def _trace_duration_us(spans: list[dict[str, Any]]) -> float:
    entry = _entry_span(spans)
    start = entry.get("start_time_unix_nano")
    end = entry.get("end_time_unix_nano")
    if isinstance(start, (int, float)) and isinstance(end, (int, float)) and end >= start:
        return (end - start) / 1_000
    times = [(span.get("start_time_unix_nano"), span.get("end_time_unix_nano")) for span in spans]
    valid = [(start, end) for start, end in times
             if isinstance(start, (int, float)) and isinstance(end, (int, float)) and end >= start]
    return (max(end for _, end in valid) - min(start for start, _ in valid)) / 1_000 if valid else 0.0


def _http_status(attributes: dict[str, Any]) -> tuple[str | None, int | None]:
    for key in ("http.response.status_code", "http.status_code", "http_status_code", "status_code"):
        value = attributes.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            return key, value
    return None, None


def _string_attribute(attributes: dict[str, Any], key: str) -> str:
    value = attributes.get(key)
    return value.strip() if isinstance(value, str) else ""


def _attribute_messages(attributes: dict[str, Any], prefix: str = "") -> list[str]:
    messages = []
    for key, value in sorted(attributes.items()):
        if key.casefold() not in _MESSAGE_ATTRIBUTE_KEYS or value is None:
            continue
        display = json.dumps(value, ensure_ascii=False, sort_keys=True) if isinstance(value, (dict, list)) else str(value)
        if display.strip():
            messages.append(f"{prefix}{key}: {display}")
    return messages


def _otlp_locations(attributes: dict[str, Any]) -> list[str]:
    path = attributes.get("code.file.path", attributes.get("code.filepath"))
    line = attributes.get("code.line.number", attributes.get("code.lineno"))
    column = attributes.get("code.column.number", attributes.get("code.column"))
    if isinstance(path, str) and path:
        location = path
        if isinstance(line, (int, str)) and str(line).isdigit():
            location += f":{line}"
            if isinstance(column, (int, str)) and str(column).isdigit():
                location += f":{column}"
        return [location]

    stacktrace = _string_attribute(attributes, "exception.stacktrace")
    matches = re.findall(r"File [\"']([^\"']+)[\"'], line (\d+)", stacktrace)
    return list(dict.fromkeys(f"{path}:{line}" for path, line in matches))


def _assemble_report(source: str, trace_ids: set[str], nodes: dict[tuple[str, str], dict[str, Any]],
                     diagnostics: list[str], outcome_events: list[tuple[float, int, str]],
                     slow_ms: float) -> dict[str, Any]:
    roots: list[dict[str, Any]] = []
    for node in nodes.values():
        parent_key = (node["trace_id"], node["parent_id"]) if node["parent_id"] else None
        parent = nodes.get(parent_key) if parent_key else None
        if parent is None or parent is node:
            roots.append(node)
        else:
            parent["children"].append(node)

    def sort_tree(items: list[dict[str, Any]]) -> None:
        items.sort(key=lambda item: (item["start_us"], item["name"], item["span_id"]))
        for item in items:
            sort_tree(item["children"])

    sort_tree(roots)
    reachable: set[tuple[str, str]] = set()

    def mark_reachable(items: list[dict[str, Any]]) -> None:
        for item in items:
            key = (item["trace_id"], item["span_id"])
            if key not in reachable:
                reachable.add(key)
                mark_reachable(item["children"])

    mark_reachable(roots)
    # Broken parent cycles have no natural root; retain them as visibly separate entries.
    for key, node in nodes.items():
        if key not in reachable:
            node["children"] = []
            roots.append(node)
            reachable.add(key)
    sort_tree(roots)

    errors = [node for node in nodes.values() if node["error"]]
    explicit = max(outcome_events, default=None)
    if explicit:
        outcome = explicit[2]
    elif errors:
        outcome = "error event recorded"
    else:
        outcome = "not recorded"
    report = {
        "source": source,
        "trace_ids": sorted(trace_ids),
        "outcome": outcome,
        "outcome_recorded": bool(explicit or errors),
        "span_count": len(nodes),
        "error_count": len(errors),
        "slow_count": sum(node["slow"] for node in nodes.values()),
        "slow_ms": slow_ms,
        "timeline": roots,
        "diagnostics": diagnostics,
    }
    report["summary"] = render_text(report)
    return report


def _key(span: Span) -> tuple[str, str]:
    return span.trace_id, span.span_id


def _walk(items: list[dict[str, Any]], depth: int = 0):
    for item in sorted(items, key=lambda value: (value["start_us"], value["name"], value["span_id"])):
        yield item, depth
        yield from _walk(item["children"], depth + 1)


def render_text(report: dict[str, Any]) -> str:
    """Render a compact plain-text summary of the recorded timeline."""
    trace_ids = ", ".join(report.get("trace_ids", [])) or "unknown"
    lines = [
        f"Incident report: {report.get('source', 'trace')}",
        f"Trace ID(s): {trace_ids}",
        f"Recorded outcome: {report.get('outcome', 'not recorded')}",
        (f"Spans: {report.get('span_count', 0)} · Errors: {report.get('error_count', 0)} · "
         f"Slow spans: {report.get('slow_count', 0)} (threshold {report.get('slow_ms', 500):g} ms)"),
        "",
        "Timeline:",
    ]
    for node, depth in _walk(report.get("timeline", [])):
        flags = " [ERROR]" if node["error"] else ""
        flags += " [SLOW]" if node["slow"] else ""
        lines.append(f"{'  ' * depth}- {node['name']} ({node['duration']}){flags} [{node['span_id']}]")
        for location in node["locations"]:
            lines.append(f"{'  ' * (depth + 1)}at {location}")
        for message in node["messages"]:
            lines.append(f"{'  ' * (depth + 1)}{message}")
    if report.get("diagnostics"):
        lines.extend(("", "Trace diagnostics:"))
        lines.extend(f"- {message}" for message in report["diagnostics"])
    return "\n".join(lines)


def render_markdown(report: dict[str, Any]) -> str:
    """Render a portable Simplified Chinese report for issue trackers and chat."""
    request = report.get("request") if isinstance(report.get("request"), dict) else {}
    request_name = " ".join(str(value) for value in (request.get("method"), request.get("path")) if value)
    if not request_name:
        request_name = str(request.get("name") or report.get("source") or "未知请求")
    request_suffix = f" · HTTP {request['status_code']}" if request.get("status_code") is not None else ""
    service_suffix = f" · {request['service']}" if request.get("service") else ""
    trace_ids = report.get("trace_ids") or ([report["trace_id"]] if report.get("trace_id") else [])
    lines = [
        "# 故障分析报告",
        "",
        f"- 请求：{_md_inline(request_name)}{_md_inline(request_suffix)}{_md_inline(service_suffix)}",
        f"- Trace ID：`{_md_inline(', '.join(trace_ids) or '未知')}`",
        f"- 总耗时：**{_md_inline(str(report.get('duration', '未知')))}**",
        f"- 结果：{_md_inline(str(report.get('outcome', '未记录')))}",
        f"- 调用数：{report.get('span_count', 0)}；异常调用：{report.get('error_count', 0)}；慢调用：{report.get('slow_count', 0)}",
        "",
        "## 异常调用",
    ]
    errors = [node for node, _ in _walk(report.get("timeline", [])) if node.get("error")]
    if errors:
        for node in errors:
            label = node.get("name", "未知调用")
            component = f"（{node['component']}）" if node.get("component") else ""
            lines.append(f"- `{_md_inline(str(label))}`{_md_inline(component)}：{_md_inline(str(node.get('duration', '未知')))}")
            for message in node.get("error_messages", []):
                lines.append(f"  - {_md_inline(str(message))}")
    else:
        lines.append("- 未记录异常调用。")
    lines.extend(("", "## 链路时间线"))
    for node, depth in _walk(report.get("timeline", [])):
        flags = " · 异常" if node.get("error") else ""
        if node.get("slow"):
            flags += " · 慢调用"
        service = f"（{node['component']}）" if node.get("component") and node.get("component") != node.get("name") else ""
        lines.append(f"{'  ' * depth}- `{_md_inline(str(node.get('name', '未知调用')))}`{_md_inline(service)} — "
                     f"**{_md_inline(str(node.get('duration', '未知')))}**{flags}")
        for message in node.get("error_messages", []):
            lines.append(f"{'  ' * (depth + 1)}- {_md_inline(str(message))}")
        for note in node.get("span_notes", []):
            created_at = note.get("created_at") or "时间未知"
            updated_at = note.get("updated_at") or "时间未知"
            lines.append(f"{'  ' * (depth + 1)}- 排查注释（创建于 {_md_inline(str(created_at))}；更新于 {_md_inline(str(updated_at))}）：")
            body = str(note.get("body", ""))
            for note_line in body.splitlines() or [""]:
                lines.append(f"{'  ' * (depth + 2)}> {_md_note_line(note_line)}")
    return "\n".join(lines).rstrip() + "\n"


def _md_inline(value: str) -> str:
    return (value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace("\\", "\\\\").replace("`", "\\`"))


def _md_note_line(value: str) -> str:
    escaped = _md_inline(value)
    return re.sub(r"([*_\[\]()#+.!|])", r"\\\1", escaped)


def _render_item(node: dict[str, Any], counter: list[int]) -> str:
    counter[0] += 1
    token = f"span-{counter[0]}"
    classes = ["timeline-item"]
    if node["slow"]:
        classes.append("slow")
    if node["error"]:
        classes.append("error")
    search = " ".join((node["name"], node["component"], node["span_id"], *node["messages"],
                       *node["error_messages"], *node["locations"])).casefold()
    content = [
        f'<li id="{token}" class="{" ".join(classes)}" data-search="{html.escape(search, quote=True)}">',
        '<div class="span-line">',
        f'<input class="excerpt-select" type="checkbox" aria-label="Select {html.escape(node["name"], quote=True)}">',
        f'<span class="span-name">{html.escape(node["name"])}</span>',
        f'<span class="component">{html.escape(node["component"])}</span>',
        f'<span class="span-duration">{html.escape(node["duration"])}</span>',
        f'<code>{html.escape(node["span_id"])}</code>',
        '</div>',
    ]
    for location in node["locations"]:
        content.append(f'<div class="location">Location: {html.escape(location)}</div>')
    for message in node["messages"]:
        content.append(f'<div class="message">{html.escape(message)}</div>')
    if node["error"]:
        labels = node["error_messages"] or ["Error recorded in this span"]
        content.extend(f'<div class="error-message">{html.escape(label)}</div>' for label in labels)
    if node["recorded_outcomes"]:
        content.append(f'<div class="message">Recorded: {html.escape(node["recorded_outcomes"][-1])}</div>')
    if node["children"]:
        content.append('<ul class="timeline">')
        content.extend(_render_item(child, counter) for child in node["children"])
        content.append('</ul>')
    content.append('</li>')
    return "".join(content)


def render_html(report: dict[str, Any]) -> str:
    """Render a self-contained, searchable HTML report with selectable excerpts."""
    counter = [0]
    timeline = "".join(_render_item(node, counter) for node in report.get("timeline", []))
    summary = html.escape(report.get("summary") or render_text(report))
    trace_ids = ", ".join(report.get("trace_ids", [])) or "unknown"
    outcome = html.escape(str(report.get("outcome", "not recorded")))
    source = html.escape(str(report.get("source", "trace")))
    return f'''<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Incident report · {source}</title>
<style>
:root{{color-scheme:dark;--bg:#10151b;--panel:#171f28;--line:#2b3742;--text:#e7edf2;--muted:#9aa9b5;--cyan:#62d6e5;--red:#ff8585;--amber:#f2c56c}}
*{{box-sizing:border-box}}body{{margin:0;background:var(--bg);color:var(--text);font:15px/1.5 system-ui,sans-serif}}
main{{max-width:1120px;margin:32px auto;padding:0 22px}}h1{{margin:0 0 6px;font-size:28px}}h2{{font-size:18px;margin:26px 0 10px}}
.subtitle,.meta,.component,code{{color:var(--muted)}}.summary,.toolbar,.report-text{{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:16px}}
.summary{{display:flex;gap:24px;flex-wrap:wrap;margin:20px 0}}.summary strong{{display:block;color:var(--muted);font-size:12px;text-transform:uppercase;letter-spacing:.08em}}.summary span{{font-weight:650}}
.outcome{{color:var(--red)}}.toolbar{{display:flex;gap:10px;align-items:center;flex-wrap:wrap}}input[type=search]{{flex:1;min-width:220px;background:#0d1217;color:var(--text);border:1px solid var(--line);border-radius:6px;padding:10px}}
button{{background:#163942;color:var(--cyan);border:1px solid #28606b;border-radius:6px;padding:9px 13px;cursor:pointer}}button:hover{{filter:brightness(1.2)}}
ul.timeline{{list-style:none;margin:10px 0 0;padding:0 0 0 22px;border-left:1px solid var(--line)}}li.timeline-item{{list-style:none;margin:8px 0;padding:10px 12px;border:1px solid var(--line);border-radius:7px;background:#131a21}}li.timeline-item[hidden]{{display:none}}
.span-line{{display:flex;gap:12px;align-items:center;flex-wrap:wrap}}.span-name{{font-weight:650}}.component{{font-size:12px}}.span-duration{{font-variant-numeric:tabular-nums;margin-left:auto}}
li.slow{{border-left:3px solid var(--amber)}}li.error{{border-left:3px solid var(--red)}}.error-message{{color:var(--red);margin:5px 0 0 25px}}.location,.message{{color:var(--muted);margin:5px 0 0 25px;overflow-wrap:anywhere}}.location{{color:var(--cyan)}}
.report-text{{white-space:pre-wrap;overflow:auto;color:#c4d1d9}}.help{{color:var(--muted);font-size:13px}}
</style>
<main>
<h1>Incident report</h1><div class="subtitle">{source} · Trace ID(s): {html.escape(trace_ids)}</div>
<section class="summary" aria-label="Trace summary">
<div><strong>Recorded outcome</strong><span class="outcome">{outcome}</span></div>
<div><strong>Spans</strong><span>{report.get('span_count', 0)}</span></div>
<div><strong>Error spans</strong><span>{report.get('error_count', 0)}</span></div>
<div><strong>Slow spans</strong><span>{report.get('slow_count', 0)} · &gt;= {report.get('slow_ms', 500):g} ms</span></div>
</section>
<h2>Timeline</h2><div class="toolbar"><input id="search" type="search" placeholder="Search spans and messages" aria-label="Search spans and messages"><button id="copy">Copy selected excerpt</button><button id="select-errors">Select errors</button></div>
<p class="help">Select spans to share a focused excerpt. Slow spans are highlighted from their measured trace duration.</p>
<ul class="timeline">{timeline}</ul>
<h2>Selected excerpt</h2><textarea id="excerpt" class="report-text" rows="5" style="width:100%" aria-label="Selected excerpt"></textarea>
<h2>Plain-text summary</h2><pre class="report-text">{summary}</pre>
</main>
<script>
const search=document.querySelector('#search');
search.addEventListener('input',()=>{{const q=search.value.trim().toLocaleLowerCase();const items=[...document.querySelectorAll('.timeline-item')];items.forEach(item=>item.hidden=!!q&&!item.dataset.search.includes(q));if(q)items.filter(item=>!item.hidden).forEach(item=>{{let parent=item.parentElement.closest('.timeline-item');while(parent){{parent.hidden=false;parent=parent.parentElement.closest('.timeline-item')}}}})}});
const selectedText=()=>[...document.querySelectorAll('.excerpt-select:checked')].map(box=>{{const item=box.closest('.timeline-item');return [item.querySelector('.span-name').textContent+' ('+item.querySelector('.span-duration').textContent+')',...item.querySelectorAll(':scope > .location,:scope > .message,:scope > .error-message')].map(line=>line.textContent).join('\\n  ')}}).join('\\n');
document.querySelectorAll('.excerpt-select').forEach(box=>box.addEventListener('change',()=>document.querySelector('#excerpt').value=selectedText()));
document.querySelector('#select-errors').addEventListener('click',()=>{{document.querySelectorAll('.timeline-item.error > .span-line > .excerpt-select').forEach(box=>box.checked=true);document.querySelector('#excerpt').value=selectedText()}});
document.querySelector('#copy').addEventListener('click',async()=>{{const text=selectedText();document.querySelector('#excerpt').value=text;if(!text)return;try{{await navigator.clipboard.writeText(text)}}catch{{document.querySelector('#excerpt').select();document.execCommand('copy')}}}});
</script></html>'''
