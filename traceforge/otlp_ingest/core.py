"""A dependency-free, bounded normalizer for OTLP JSON trace exports."""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_HEX = re.compile(r"^[0-9a-fA-F]+$")
_U64_MAX = 2**64 - 1


@dataclass(frozen=True)
class IngestLimits:
    max_payload_bytes: int = 16_000_000
    max_resources: int = 10_000
    max_scopes: int = 50_000
    max_spans: int = 100_000
    max_events_per_span: int = 128
    max_total_events: int = 100_000
    max_attributes_per_record: int = 256
    max_attribute_value_bytes: int = 16_384
    max_string_bytes: int = 4_096
    max_nesting_depth: int = 32


@dataclass
class IngestResult:
    spans: list[dict[str, Any]] = field(default_factory=list)
    diagnostics: list[dict[str, Any]] = field(default_factory=list)
    summary: dict[str, int] = field(
        default_factory=lambda: {
            "accepted": 0,
            "rejected": 0,
            "truncated_resources": 0,
            "truncated_scopes": 0,
            "truncated_spans": 0,
            "accepted_events": 0,
            "rejected_events": 0,
            "truncated_events": 0,
            "truncated_attributes": 0,
        }
    )


def _diag(result: IngestResult, code: str, record: str, message: str) -> None:
    result.diagnostics.append({"code": code, "record": record, "message": message[:256]})


def _check_depth(value: Any, max_depth: int, depth: int = 0) -> bool:
    if depth > max_depth:
        return False
    if isinstance(value, dict):
        return all(
            _check_depth(key, max_depth, depth + 1) and _check_depth(child, max_depth, depth + 1)
            for key, child in value.items()
        )
    if isinstance(value, list):
        return all(_check_depth(child, max_depth, depth + 1) for child in value)
    return True


def _bounded_value(value: Any, limit: int, max_depth: int, depth: int = 0) -> tuple[Any, bool]:
    if depth > max_depth:
        raise ValueError("attribute nesting depth exceeds configured limit")
    if isinstance(value, dict):
        if len(value) != 1:
            raise ValueError("OTLP AnyValue must contain exactly one value")
        key, val = next(iter(value.items()))
        allowed = {"stringValue", "boolValue", "intValue", "doubleValue", "arrayValue", "kvlistValue", "bytesValue"}
        if key not in allowed:
            raise ValueError("unsupported AnyValue type")
        if key == "stringValue":
            if not isinstance(val, str):
                raise ValueError("stringValue must be a string")
            raw = val.encode("utf-8")
            return raw[:limit].decode("utf-8", "ignore"), len(raw) > limit
        if key == "boolValue":
            if not isinstance(val, bool):
                raise ValueError("boolValue must be boolean")
            return val, False
        if key == "intValue":
            if isinstance(val, bool) or not isinstance(val, (int, str)):
                raise ValueError("intValue must be an integer")
            try:
                return int(val), False
            except (ValueError, OverflowError) as exc:
                raise ValueError("invalid intValue") from exc
        if key == "doubleValue":
            try:
                number = float(val)
            except (ValueError, TypeError, OverflowError) as exc:
                raise ValueError("invalid doubleValue") from exc
            if not math.isfinite(number):
                raise ValueError("doubleValue must be finite")
            return number, False
        if key == "bytesValue":
            if not isinstance(val, str):
                raise ValueError("bytesValue must be base64 text")
            raw = val.encode("utf-8")
            return {"bytes": raw[:limit].decode("utf-8", "ignore")}, len(raw) > limit
        if key == "arrayValue":
            values = val.get("values", []) if isinstance(val, dict) else None
            if not isinstance(values, list):
                raise ValueError("arrayValue.values must be a list")
            out = []
            truncated = False
            for item in values[:limit]:
                converted, cut = _bounded_value(item, limit, max_depth, depth + 1)
                out.append(converted)
                truncated |= cut
            return out, truncated or len(values) > limit
        values = val.get("values", []) if isinstance(val, dict) else None
        if not isinstance(values, list):
            raise TypeError("kvlistValue.values must be a list")
        attrs, _ = _attributes(values, limit, limit, max_depth, depth + 1)
        return attrs, False
    if isinstance(value, str):
        raw = value.encode("utf-8")
        return raw[:limit].decode("utf-8", "ignore"), len(raw) > limit
    if isinstance(value, (int, float, bool)) or value is None:
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError("attribute number must be finite")
        return value, False
    raise ValueError("invalid attribute value")


def _attributes(
    items: Any, count_limit: int, value_limit: int, max_depth: int, depth: int = 0
) -> tuple[list[dict[str, Any]], int, int]:
    if not isinstance(items, list):
        raise TypeError("attributes must be a list")
    found: dict[str, Any] = {}
    duplicates = 0
    truncated_values = 0
    for item in items[:count_limit]:
        if not isinstance(item, dict) or not isinstance(item.get("key"), str) or "value" not in item:
            raise ValueError("malformed attribute")
        key = item["key"]
        if len(key.encode("utf-8")) > value_limit:
            key = key.encode("utf-8")[:value_limit].decode("utf-8", "ignore")
            truncated_values += 1
        val, cut = _bounded_value(item["value"], value_limit, max_depth, depth)
        truncated_values += int(cut)
        if key in found:
            duplicates += 1
        found[key] = val
    return [{"key": key, "value": found[key]} for key in sorted(found)], duplicates, truncated_values


def _timestamp(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise TypeError("timestamp must be decimal nanoseconds")
    if isinstance(value, str) and not value.isdecimal():
        raise ValueError("timestamp must be decimal nanoseconds")
    number = int(value)
    if number < 0 or number > _U64_MAX:
        raise ValueError("timestamp outside uint64 range")
    return number


def _id(value: Any, digits: int, label: str, optional: bool = False) -> str | None:
    if optional and value == "":
        return None
    if not isinstance(value, str) or len(value) != digits or not _HEX.fullmatch(value) or int(value, 16) == 0:
        raise ValueError(f"invalid {label}")
    return value.lower()


def _status(span: dict[str, Any], string_limit: int) -> dict[str, Any]:
    raw = span.get("status", {}) or {}
    if not isinstance(raw, dict):
        raise TypeError("status must be an object")
    code = raw.get("code", 0)
    try:
        code = int(code)
    except (TypeError, ValueError) as exc:
        raise ValueError("invalid status code") from exc
    if code not in (0, 1, 2):
        raise ValueError("status code outside OTLP range")
    message = raw.get("message", "")
    if not isinstance(message, str):
        raise TypeError("status message must be a string")
    return {"code": code, "message": message.encode("utf-8")[:string_limit].decode("utf-8", "ignore")}


def _scope_info(scope: dict[str, Any], limits: IngestLimits, record: str, result: IngestResult) -> dict[str, Any]:
    raw = scope.get("scope", {}) or {}
    if not isinstance(raw, dict):
        raise TypeError("scope must be an object")
    name, version = raw.get("name", ""), raw.get("version", "")
    if not isinstance(name, str) or not isinstance(version, str):
        raise TypeError("scope name and version must be strings")
    attrs, duplicates, truncated = _attributes(
        raw.get("attributes", []),
        limits.max_attributes_per_record,
        limits.max_attribute_value_bytes,
        limits.max_nesting_depth,
    )
    if duplicates:
        _diag(result, "duplicate_attribute", record, f"{duplicates} duplicate scope attribute key(s); last value kept")
    result.summary["truncated_attributes"] += truncated
    if len(raw.get("attributes", [])) > limits.max_attributes_per_record:
        result.summary["truncated_attributes"] += len(raw["attributes"]) - limits.max_attributes_per_record
    return {
        "name": name.encode("utf-8")[: limits.max_string_bytes].decode("utf-8", "ignore"),
        "version": version.encode("utf-8")[: limits.max_string_bytes].decode("utf-8", "ignore"),
        "attributes": attrs,
    }


def ingest(payload: dict[str, Any], limits: IngestLimits | None = None) -> IngestResult:
    limits = limits or IngestLimits()
    result = IngestResult()
    if not _check_depth(payload, limits.max_nesting_depth):
        _diag(result, "nesting_too_deep", "payload", "payload exceeds configured nesting depth")
        result.summary["rejected"] += 1
        return result
    resources = payload.get("resourceSpans") if isinstance(payload, dict) else None
    if not isinstance(resources, list):
        _diag(result, "invalid_payload", "payload", "resourceSpans must be a list")
        result.summary["rejected"] += 1
        return result
    if len(resources) > limits.max_resources:
        result.summary["truncated_resources"] += len(resources) - limits.max_resources
        resources = resources[: limits.max_resources]
    scope_count = 0
    event_count = 0
    seen_spans: set[tuple[str, str]] = set()
    parent_links: list[tuple[str, str, str]] = []
    for ri, resource_span in enumerate(resources):
        rid = f"resourceSpans[{ri}]"
        if not isinstance(resource_span, dict):
            result.summary["rejected"] += 1
            _diag(result, "invalid_resource", rid, "resource entry must be an object")
            continue
        raw_resource = resource_span.get("resource", {}) or {}
        try:
            if not isinstance(raw_resource, dict):
                raise TypeError("resource must be an object")
            attrs, duplicates, truncated = _attributes(
                raw_resource.get("attributes", []),
                limits.max_attributes_per_record,
                limits.max_attribute_value_bytes,
                limits.max_nesting_depth,
            )
        except (ValueError, TypeError, AttributeError) as exc:
            result.summary["rejected"] += 1
            _diag(result, "invalid_resource", rid, str(exc))
            continue
        if duplicates:
            _diag(
                result, "duplicate_attribute", rid, f"{duplicates} duplicate resource attribute key(s); last value kept"
            )
        result.summary["truncated_attributes"] += truncated
        raw_resource_attrs = raw_resource.get("attributes", [])
        if len(raw_resource_attrs) > limits.max_attributes_per_record:
            result.summary["truncated_attributes"] += len(raw_resource_attrs) - limits.max_attributes_per_record
        scopes = resource_span.get("scopeSpans", [])
        if not isinstance(scopes, list):
            result.summary["rejected"] += 1
            _diag(result, "invalid_scope", rid, "scopeSpans must be a list")
            continue
        for si, scope in enumerate(scopes):
            if scope_count >= limits.max_scopes:
                result.summary["truncated_scopes"] += len(scopes) - si
                result.summary["truncated_spans"] += sum(
                    len(s.get("spans", []))
                    for s in scopes[si:]
                    if isinstance(s, dict) and isinstance(s.get("spans", []), list)
                )
                break
            scope_count += 1
            scope_record = f"{rid}.scopeSpans[{si}]"
            if not isinstance(scope, dict):
                result.summary["rejected"] += 1
                _diag(result, "invalid_scope", scope_record, "scope entry must be an object")
                continue
            try:
                scope_data = _scope_info(scope, limits, scope_record, result)
            except (ValueError, TypeError, AttributeError) as exc:
                result.summary["rejected"] += 1
                _diag(result, "invalid_scope", scope_record, str(exc))
                scope_data = {"name": "", "version": "", "attributes": []}
            spans = scope.get("spans", [])
            if not isinstance(spans, list):
                result.summary["rejected"] += 1
                _diag(result, "invalid_scope", scope_record, "spans must be a list")
                continue
            for pi, span in enumerate(spans):
                record = f"{scope_record}.spans[{pi}]"
                if result.summary["accepted"] + result.summary["rejected"] >= limits.max_spans:
                    result.summary["truncated_spans"] += len(spans) - pi
                    break
                try:
                    if not isinstance(span, dict):
                        raise TypeError("span must be an object")
                    try:
                        trace_id = _id(span.get("traceId"), 32, "trace ID")
                        span_id = _id(span.get("spanId"), 16, "span ID")
                        parent = _id(span.get("parentSpanId", ""), 16, "parent span ID", optional=True)
                    except ValueError as exc:
                        _diag(result, "invalid_identifier", record, str(exc))
                        raise
                    try:
                        start, end = _timestamp(span.get("startTimeUnixNano")), _timestamp(span.get("endTimeUnixNano"))
                    except (TypeError, ValueError) as exc:
                        _diag(result, "invalid_timestamp", record, str(exc))
                        raise
                    if end < start:
                        _diag(result, "timestamp_order", record, "end timestamp precedes start timestamp")
                        raise ValueError("end timestamp precedes start timestamp")
                    span_attrs, dups, truncated = _attributes(
                        span.get("attributes", []),
                        limits.max_attributes_per_record,
                        limits.max_attribute_value_bytes,
                        limits.max_nesting_depth,
                    )
                    if dups:
                        _diag(
                            result,
                            "duplicate_attribute",
                            record,
                            f"{dups} duplicate span attribute key(s); last value kept",
                        )
                    result.summary["truncated_attributes"] += truncated
                    raw_span_attrs = span.get("attributes", [])
                    if len(raw_span_attrs) > limits.max_attributes_per_record:
                        result.summary["truncated_attributes"] += len(raw_span_attrs) - limits.max_attributes_per_record
                    name = span.get("name", "")
                    if not isinstance(name, str):
                        raise TypeError("span name must be a string")
                    kind = span.get("kind", 0)
                    if isinstance(kind, bool) or not isinstance(kind, int):
                        raise TypeError("span kind must be an integer")
                    status = _status(span, limits.max_string_bytes)
                    if (trace_id, span_id) in seen_spans:
                        _diag(result, "duplicate_span_id", record, "span ID is duplicated within the trace")
                        raise ValueError("duplicate span ID")
                    raw_events = span.get("events", [])
                    normalized_events: list[dict[str, Any]] = []
                    if not isinstance(raw_events, list):
                        result.summary["rejected_events"] += 1
                        _diag(result, "invalid_events", record, "events must be a list")
                    else:
                        event_limit = min(limits.max_events_per_span, limits.max_total_events - event_count)
                        limited_events = raw_events[: max(0, event_limit)]
                        if len(raw_events) > len(limited_events):
                            result.summary["truncated_events"] += len(raw_events) - len(limited_events)
                            _diag(result, "truncated_events", record, "span events exceed configured limit")
                        for ei, event in enumerate(limited_events):
                            event_count += 1
                            event_record = f"{record}.events[{ei}]"
                            try:
                                if not isinstance(event, dict):
                                    raise TypeError("event must be an object")
                                event_name = event.get("name", "")
                                if not isinstance(event_name, str):
                                    raise TypeError("event name must be a string")
                                event_time = _timestamp(event.get("timeUnixNano"))
                                event_attrs, event_dups, event_truncated = _attributes(
                                    event.get("attributes", []),
                                    limits.max_attributes_per_record,
                                    limits.max_attribute_value_bytes,
                                    limits.max_nesting_depth,
                                )
                                if event_dups:
                                    _diag(
                                        result,
                                        "duplicate_attribute",
                                        event_record,
                                        f"{event_dups} duplicate event attribute key(s); last value kept",
                                    )
                                result.summary["truncated_attributes"] += event_truncated
                                raw_event_attrs = event.get("attributes", [])
                                if len(raw_event_attrs) > limits.max_attributes_per_record:
                                    result.summary["truncated_attributes"] += (
                                        len(raw_event_attrs) - limits.max_attributes_per_record
                                    )
                                normalized_events.append({
                                    "name": event_name.encode("utf-8")[: limits.max_string_bytes].decode("utf-8", "ignore"),
                                    "time_unix_nano": event_time,
                                    "attributes": event_attrs,
                                })
                                result.summary["accepted_events"] += 1
                            except (ValueError, TypeError, OverflowError, AttributeError) as exc:
                                result.summary["rejected_events"] += 1
                                _diag(result, "invalid_event", event_record, str(exc))
                    seen_spans.add((trace_id, span_id))
                    result.spans.append(
                        {
                            "trace_id": trace_id,
                            "span_id": span_id,
                            "parent_span_id": parent,
                            "start_time_unix_nano": start,
                            "end_time_unix_nano": end,
                            "name": name.encode("utf-8")[: limits.max_string_bytes].decode("utf-8", "ignore"),
                            "kind": kind,
                            "status": status,
                            "resource_attributes": attrs,
                            "scope": scope_data,
                            "attributes": span_attrs,
                            "events": normalized_events,
                        }
                    )
                    result.summary["accepted"] += 1
                    if parent:
                        parent_links.append((trace_id, parent, record))
                except (ValueError, TypeError, OverflowError, AttributeError) as exc:
                    result.summary["rejected"] += 1
                    _diag(result, "invalid_span", record, str(exc))
    known = {(span["trace_id"], span["span_id"]) for span in result.spans}
    for trace_id, parent_id, record in parent_links:
        if (trace_id, parent_id) not in known:
            _diag(result, "unresolved_parent", record, "parent span ID was not found in this trace payload")
    return result


def read_otlp_json(path: str | Path, limits: IngestLimits | None = None) -> IngestResult:
    limits = limits or IngestLimits()
    file_path = Path(path)
    result = IngestResult()
    try:
        with file_path.open("rb") as stream:
            raw = stream.read(limits.max_payload_bytes + 1)
    except OSError as exc:
        result.summary["rejected"] += 1
        _diag(result, "input_error", "payload", str(exc))
        return result
    if len(raw) > limits.max_payload_bytes:
        result.summary["rejected"] += 1
        _diag(result, "payload_too_large", "payload", "payload exceeds configured byte limit")
        return result
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        result.summary["rejected"] += 1
        _diag(result, "invalid_json", "payload", str(exc))
        return result
    return ingest(payload, limits)
