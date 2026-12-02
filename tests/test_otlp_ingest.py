import io
import json

import pytest

from traceforge.ingest import IngestLimits, ingest_stream


def fixture():
    return {"resourceSpans": [{"resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "checkout"}}]},
            "scopeSpans": [{"spans": [{"traceId": "a" * 32, "spanId": "b" * 16, "parentSpanId": "c" * 16,
            "name": "GET /", "startTimeUnixNano": "100", "endTimeUnixNano": "250",
            "attributes": [{"key": "http.status_code", "value": {"intValue": "200"}}]}]}]}]}


def test_normalizes_context_ids_timing_and_attributes_deterministically():
    payload = json.dumps(fixture(), sort_keys=True).encode()
    result = ingest_stream(io.BytesIO(payload))
    span = result.spans[0]
    assert (span["trace_id"], span["span_id"], span["parent_span_id"]) == ("a" * 32, "b" * 16, "c" * 16)
    assert (span["start_time_unix_nano"], span["end_time_unix_nano"]) == (100, 250)
    assert span["resource"] == {"service.name": "checkout"}
    assert span["attributes"] == {"http.status_code": "200"}
    assert result.summary() == {"diagnostic_counts": {}, "diagnostics": 0, "spans": 1}


def test_reports_malformed_fields_and_omits_oversized_attribute():
    payload = fixture()
    span = payload["resourceSpans"][0]["scopeSpans"][0]["spans"][0]
    span.update(traceId="bad", parentSpanId="broken", startTimeUnixNano="NaN", mystery=True)
    span["attributes"].append({"key": "big", "value": {"stringValue": "x" * 100}})
    result = ingest_stream(io.BytesIO(json.dumps(payload).encode()), limits=IngestLimits(max_attribute_bytes=32))
    codes = {item["code"] for item in result.diagnostics}
    assert {"missing_or_invalid_trace_id", "malformed_parent_link", "invalid_timestamps",
            "unsupported_field", "attribute_too_large"} <= codes
    assert "big" not in result.spans[0]["attributes"]


@pytest.mark.parametrize("limits", [IngestLimits(max_payload_bytes=8), IngestLimits(max_spans=1)])
def test_rejects_payload_and_span_limit_excess(limits):
    payload = fixture()
    if limits.max_spans == 1:
        spans = payload["resourceSpans"][0]["scopeSpans"][0]["spans"]
        spans.append(spans[0])
    with pytest.raises(ValueError, match="limit exceeded"):
        ingest_stream(io.BytesIO(json.dumps(payload).encode()), limits=limits)
