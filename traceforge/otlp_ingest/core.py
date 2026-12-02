"""A dependency-free, bounded normalizer for OTLP JSON trace exports."""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_HEX = re.compile(r"^[0-9a-fA-F]+$")


@dataclass(frozen=True)
class IngestLimits:
    max_payload_bytes: int = 16_000_000
    max_resources: int = 10_000
    max_spans: int = 100_000
    max_attributes_per_record: int = 256
    max_attribute_value_bytes: int = 16_384
    max_string_bytes: int = 4_096


@dataclass
class IngestResult:
    spans: list[dict[str, Any]] = field(default_factory=list)
    diagnostics: list[dict[str, Any]] = field(default_factory=list)
    summary: dict[str, int] = field(default_factory=lambda: {
        "accepted": 0, "rejected": 0, "truncated_resources": 0,
        "truncated_spans": 0, "truncated_attributes": 0,
    })


def _diag(result: IngestResult, code: str, record: str, message: str) -> None:
    result.diagnostics.append({"code": code, "record": record, "message": message[:256]})


def _bounded_value(value: Any, limit: int) -> tuple[Any, bool]:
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
            number = float(val)
            if not math.isfinite(number):
                raise ValueError("doubleValue must be finite")
            return number, False
        if key == "bytesValue":
            raw = str(val).encode("utf-8")
            return {"bytes": raw[:limit].decode("utf-8", "ignore")}, len(raw) > limit
        if key == "arrayValue":
            values = val.get("values", []) if isinstance(val, dict) else []
            out = []
            truncated = False
            for item in values[:limit]:
                converted, cut = _bounded_value(item, limit)
                out.append(converted)
                truncated |= cut
            return out, truncated or len(values) > limit
        values = val.get("values", []) if isinstance(val, dict) else []
        attrs, _ = _attributes(values, limit, limit)
        return attrs, False
    if isinstance(value, (str, int, float, bool)) or value is None:
        if isinstance(value, str):
            raw = value.encode("utf-8")
            return raw[:limit].decode("utf-8", "ignore"), len(raw) > limit
        return value, False
    raise ValueError("invalid attribute value")


def _attributes(items: Any, count_limit: int, value_limit: int) -> tuple[list[dict[str, Any]], int]:
    if not isinstance(items, list):
        raise TypeError("attributes must be a list")
    found: dict[str, Any] = {}
    duplicates = 0
    for item in items[:count_limit]:
        if not isinstance(item, dict) or not isinstance(item.get("key"), str) or "value" not in item:
            raise ValueError("malformed attribute")
        key = item["key"]
        val, _cut = _bounded_value(item["value"], value_limit)
        if key in found:
            duplicates += 1
        found[key] = val
    return [{"key": key, "value": found[key]} for key in sorted(found)], duplicates


def _timestamp(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise TypeError("timestamp must be decimal nanoseconds")
    number = int(value)
    if number < 0 or number > 2**64 - 1:
        raise ValueError("timestamp outside uint64 range")
    return number


def _id(value: Any, digits: int, label: str, optional: bool = False) -> str | None:
    if optional and not value:
        return None
    if not isinstance(value, str) or len(value) != digits or not _HEX.fullmatch(value) or int(value, 16) == 0:
        raise ValueError(f"invalid {label}")
    return value.lower()


def _status(span: dict[str, Any]) -> dict[str, Any]:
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
    return {"code": code, "message": message}


def ingest(payload: dict[str, Any], limits: IngestLimits | None = None) -> IngestResult:
    limits = limits or IngestLimits()
    result = IngestResult()
    resources = payload.get("resourceSpans") if isinstance(payload, dict) else None
    if not isinstance(resources, list):
        _diag(result, "invalid_payload", "payload", "resourceSpans must be a list")
        result.summary["rejected"] += 1
        return result
    if len(resources) > limits.max_resources:
        result.summary["truncated_resources"] += len(resources) - limits.max_resources
        resources = resources[:limits.max_resources]
    for ri, resource_span in enumerate(resources):
        rid = f"resourceSpans[{ri}]"
        if not isinstance(resource_span, dict):
            result.summary["rejected"] += 1
            _diag(result, "invalid_resource", rid, "resource entry must be an object")
            continue
        try:
            attrs, duplicates = _attributes(resource_span.get("resource", {}).get("attributes", []),
                                            limits.max_attributes_per_record, limits.max_attribute_value_bytes)
        except (ValueError, TypeError, AttributeError) as exc:
            result.summary["rejected"] += 1
            _diag(result, "invalid_resource", rid, str(exc))
            continue
        if duplicates:
            _diag(result, "duplicate_attribute", rid, f"{duplicates} duplicate resource attribute key(s); last value kept")
        scopes = resource_span.get("scopeSpans", [])
        if not isinstance(scopes, list):
            result.summary["rejected"] += 1
            _diag(result, "invalid_scope", rid, "scopeSpans must be a list")
            continue
        for si, scope in enumerate(scopes):
            spans = scope.get("spans", []) if isinstance(scope, dict) else None
            if not isinstance(spans, list):
                result.summary["rejected"] += 1
                _diag(result, "invalid_scope", f"{rid}.scopeSpans[{si}]", "spans must be a list")
                continue
            for pi, span in enumerate(spans):
                record = f"{rid}.scopeSpans[{si}].spans[{pi}]"
                if result.summary["accepted"] + result.summary["rejected"] >= limits.max_spans:
                    result.summary["truncated_spans"] += 1
                    continue
                try:
                    if not isinstance(span, dict):
                        raise TypeError("span must be an object")
                    trace_id = _id(span.get("traceId"), 32, "trace ID")
                    span_id = _id(span.get("spanId"), 16, "span ID")
                    parent = _id(span.get("parentSpanId", ""), 16, "parent span ID", optional=True)
                    start, end = _timestamp(span.get("startTimeUnixNano")), _timestamp(span.get("endTimeUnixNano"))
                    if end < start:
                        raise ValueError("end timestamp precedes start timestamp")
                    span_attrs, dups = _attributes(span.get("attributes", []), limits.max_attributes_per_record,
                                                  limits.max_attribute_value_bytes)
                    if dups:
                        _diag(result, "duplicate_attribute", record, f"{dups} duplicate span attribute key(s); last value kept")
                    if len(span.get("attributes", [])) > limits.max_attributes_per_record:
                        result.summary["truncated_attributes"] += len(span["attributes"]) - limits.max_attributes_per_record
                    if any(isinstance(a["value"], str) and len(a["value"].encode()) >= limits.max_attribute_value_bytes for a in span_attrs):
                        result.summary["truncated_attributes"] += 1
                    result.spans.append({"trace_id": trace_id, "span_id": span_id, "parent_span_id": parent,
                                         "start_time_unix_nano": start, "end_time_unix_nano": end,
                                         "name": str(span.get("name", ""))[:limits.max_string_bytes],
                                         "kind": int(span.get("kind", 0)), "status": _status(span),
                                         "resource_attributes": attrs, "attributes": span_attrs})
                    result.summary["accepted"] += 1
                except (ValueError, TypeError, OverflowError, AttributeError) as exc:
                    result.summary["rejected"] += 1
                    _diag(result, "invalid_span", record, str(exc))
    return result


def read_otlp_json(path: str | Path, limits: IngestLimits | None = None) -> IngestResult:
    limits = limits or IngestLimits()
    file_path = Path(path)
    if file_path.stat().st_size > limits.max_payload_bytes:
        result = IngestResult()
        result.summary["rejected"] = 1
        _diag(result, "payload_too_large", "payload", "payload exceeds configured byte limit")
        return result
    try:
        payload = json.loads(file_path.read_text(encoding="utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        result = IngestResult()
        result.summary["rejected"] = 1
        _diag(result, "invalid_json", "payload", str(exc))
        return result
    return ingest(payload, limits)
