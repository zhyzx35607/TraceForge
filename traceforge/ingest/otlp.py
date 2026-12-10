"""Incrementally bounded OTLP JSON span intake.

Accepts OTLP/HTTP JSON ``resourceSpans[].scopeSpans[].spans[]`` and resource
``attributes``. IDs are hex strings; timestamps are unsigned nanoseconds as
decimal strings (or integers). Other span members are reported as unsupported.
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, TextIO

from ..cli import ChineseArgumentParser


@dataclass(frozen=True)
class IngestLimits:
    max_payload_bytes: int = 16 * 1024 * 1024
    max_spans: int = 100_000
    max_attribute_bytes: int = 16_384
    read_chunk_bytes: int = 65_536


@dataclass
class IngestResult:
    spans: list[dict]
    diagnostics: list[dict]

    def summary(self) -> dict:
        counts: dict[str, int] = {}
        for item in self.diagnostics:
            counts[item["code"]] = counts.get(item["code"], 0) + 1
        return {"diagnostic_counts": dict(sorted(counts.items())), "diagnostics": len(self.diagnostics),
                "spans": len(self.spans)}


def _value(item: dict) -> object:
    for key in ("stringValue", "boolValue", "intValue", "doubleValue", "bytesValue", "arrayValue", "kvlistValue"):
        if key in item:
            value = item[key]
            if key == "bytesValue" and isinstance(value, str):
                return value
            if key == "arrayValue" and isinstance(value, dict):
                return [_value(v) for v in value.get("values", []) if isinstance(v, dict)]
            if key == "kvlistValue" and isinstance(value, dict):
                return _attributes(value.get("values", []), 16_384)
            return value
    return None


def _attributes(items: object, limit: int, diagnostics: list[dict] | None = None, where: str = "span") -> dict:
    result = {}
    if not isinstance(items, list):
        return result
    for pair in items:
        if not isinstance(pair, dict) or not isinstance(pair.get("key"), str) or not isinstance(pair.get("value"), dict):
            if diagnostics is not None:
                diagnostics.append({"code": "malformed_attribute", "where": where})
            continue
        key, value = pair["key"], _value(pair["value"])
        try:
            size = len(json.dumps([key, value], ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        except (TypeError, ValueError):
            size = limit + 1
        if size > limit:
            if diagnostics is not None:
                diagnostics.append({"code": "attribute_too_large", "where": where, "key": key[:120]})
            continue
        result[key] = value
    return result


def _timestamp(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return None
    try:
        result = int(value)
    except (ValueError, TypeError):
        return None
    return result if 0 <= result <= 2**64 - 1 else None


def _hex_id(value: object, size: int) -> str | None:
    if not isinstance(value, str) or len(value) != size:
        return None
    try:
        bytes.fromhex(value)
    except ValueError:
        return None
    return value.lower()


def ingest_stream(stream: BinaryIO | TextIO, *, limits: IngestLimits = IngestLimits()) -> IngestResult:
    """Read at most ``max_payload_bytes + 1`` then normalize; oversized input fails."""
    if min(limits.max_payload_bytes, limits.max_spans, limits.max_attribute_bytes, limits.read_chunk_bytes) < 1:
        raise ValueError("all ingestion limits must be positive")
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = stream.read(min(limits.read_chunk_bytes, limits.max_payload_bytes + 1 - total))
        if not chunk:
            break
        if isinstance(chunk, str):
            chunk = chunk.encode("utf-8")
        chunks.append(chunk)
        total += len(chunk)
        if total > limits.max_payload_bytes:
            raise ValueError(f"payload byte limit exceeded: more than {limits.max_payload_bytes}")
    try:
        payload = json.loads(b"".join(chunks))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ValueError(f"invalid OTLP JSON: {exc}") from exc
    diagnostics: list[dict] = []
    spans: list[dict] = []
    resource_spans = payload.get("resourceSpans", []) if isinstance(payload, dict) else None
    if not isinstance(resource_spans, list):
        raise TypeError("OTLP JSON must contain resourceSpans array")
    for rs_index, resource_span in enumerate(resource_spans):
        if not isinstance(resource_span, dict):
            diagnostics.append({"code": "malformed_resource_spans", "index": rs_index})
            continue
        resource = resource_span.get("resource", {})
        resource_attrs = _attributes(resource.get("attributes", []) if isinstance(resource, dict) else [],
                                     limits.max_attribute_bytes, diagnostics, "resource")
        scope_spans = resource_span.get("scopeSpans", resource_span.get("instrumentationLibrarySpans", []))
        if not isinstance(scope_spans, list):
            diagnostics.append({"code": "malformed_scope_spans", "index": rs_index})
            continue
        for ss_index, scope_span in enumerate(scope_spans):
            if not isinstance(scope_span, dict) or not isinstance(scope_span.get("spans", []), list):
                diagnostics.append({"code": "malformed_spans", "resource_index": rs_index, "scope_index": ss_index})
                continue
            for span_index, raw in enumerate(scope_span.get("spans", [])):
                if len(spans) >= limits.max_spans:
                    raise ValueError(f"span limit exceeded: more than {limits.max_spans}")
                loc = {"resource_index": rs_index, "scope_index": ss_index, "span_index": span_index}
                if not isinstance(raw, dict):
                    diagnostics.append({"code": "malformed_span", **loc})
                    continue
                trace_id = _hex_id(raw.get("traceId"), 32)
                span_id = _hex_id(raw.get("spanId"), 16)
                parent_id = raw.get("parentSpanId")
                parent = _hex_id(parent_id, 16) if parent_id else None
                if not trace_id:
                    diagnostics.append({"code": "missing_or_invalid_trace_id", **loc})
                if not span_id:
                    diagnostics.append({"code": "missing_or_invalid_span_id", **loc})
                if parent_id and not parent:
                    diagnostics.append({"code": "malformed_parent_link", **loc})
                start, end = _timestamp(raw.get("startTimeUnixNano")), _timestamp(raw.get("endTimeUnixNano"))
                if start is None or end is None or end < start:
                    diagnostics.append({"code": "invalid_timestamps", **loc})
                attrs = _attributes(raw.get("attributes", []), limits.max_attribute_bytes, diagnostics, "span")
                kind = raw.get("kind")
                if isinstance(kind, bool) or not isinstance(kind, (str, int, type(None))):
                    diagnostics.append({"code": "invalid_span_kind", **loc})
                    kind = None
                status = raw.get("status")
                if status is not None and not isinstance(status, dict):
                    diagnostics.append({"code": "malformed_status", **loc})
                    status = None
                known = {"traceId", "spanId", "parentSpanId", "name", "kind", "startTimeUnixNano", "endTimeUnixNano",
                         "attributes", "droppedAttributesCount", "events", "droppedEventsCount", "links",
                         "droppedLinksCount", "status"}
                unsupported = sorted(raw.keys() - known)
                if any(field in raw for field in ("events", "links")):
                    diagnostics.append({"code": "unsupported_span_data", **loc})
                for field in unsupported:
                    diagnostics.append({"code": "unsupported_field", "field": field, **loc})
                spans.append({"trace_id": trace_id, "span_id": span_id, "parent_span_id": parent,
                              "name": raw.get("name") if isinstance(raw.get("name"), str) else "",
                              "kind": kind, "status": status, "start_time_unix_nano": start,
                              "end_time_unix_nano": end, "attributes": attrs,
                              "resource": resource_attrs})
    return IngestResult(spans, diagnostics)


def _canonical_line(value: dict) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def main(argv=None) -> int:
    parser = ChineseArgumentParser(prog="traceforge ingest", description="将有界 OTLP JSON span 转换为标准格式")
    parser.add_argument("input", help="OTLP JSON 文件，使用 - 从标准输入读取")
    parser.add_argument("--max-payload-bytes", type=int, default=IngestLimits.max_payload_bytes, help="载荷最大字节数")
    parser.add_argument("--max-spans", type=int, default=IngestLimits.max_spans, help="最大 span 数")
    parser.add_argument("--max-attribute-bytes", type=int, default=IngestLimits.max_attribute_bytes, help="属性最大字节数")
    args = parser.parse_args(argv)
    try:
        if args.input == "-":
            stream = sys.stdin.buffer
            result = ingest_stream(stream, limits=IngestLimits(args.max_payload_bytes, args.max_spans,
                                                                args.max_attribute_bytes))
        else:
            with Path(args.input).open("rb") as stream:
                result = ingest_stream(stream, limits=IngestLimits(args.max_payload_bytes, args.max_spans,
                                                                    args.max_attribute_bytes))
        for span in result.spans:
            print(_canonical_line({"type": "span", **span}))
        print(_canonical_line({"type": "diagnostics_summary", **result.summary()}), file=sys.stderr)
        return 1 if result.diagnostics else 0
    except (OSError, ValueError, TypeError) as exc:
        print(_canonical_line({"type": "error", "code": "ingest_failed", "detail": str(exc)}), file=sys.stderr)
        return 2
