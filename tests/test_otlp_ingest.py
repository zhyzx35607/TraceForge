import io
import json

import pytest

from traceforge.ingest import IngestLimits as StreamLimits
from traceforge.ingest import ingest_stream
from traceforge.otlp_ingest import IngestLimits as CoreLimits
from traceforge.otlp_ingest import ingest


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
    result = ingest_stream(io.BytesIO(json.dumps(payload).encode()), limits=StreamLimits(max_attribute_bytes=32))
    codes = {item["code"] for item in result.diagnostics}
    assert {"missing_or_invalid_trace_id", "malformed_parent_link", "invalid_timestamps",
            "unsupported_field", "attribute_too_large"} <= codes
    assert "big" not in result.spans[0]["attributes"]


@pytest.mark.parametrize("limits", [StreamLimits(max_payload_bytes=8), StreamLimits(max_spans=1)])
def test_rejects_payload_and_span_limit_excess(limits):
    payload = fixture()
    if limits.max_spans == 1:
        spans = payload["resourceSpans"][0]["scopeSpans"][0]["spans"]
        spans.append(spans[0])
    with pytest.raises(ValueError, match="limit exceeded"):
        ingest_stream(io.BytesIO(json.dumps(payload).encode()), limits=limits)



def _span(**updates):
    value = {"traceId": "a" * 32, "spanId": "b" * 16, "parentSpanId": "", "name": "work",
             "startTimeUnixNano": "10", "endTimeUnixNano": "20", "status": {"code": 2},
             "attributes": [{"key": "z", "value": {"intValue": "5"}},
                            {"key": "a", "value": {"stringValue": "hello"}}]}
    return {**value, **updates}


def test_ingest_isolates_bad_spans_and_canonicalizes_order_and_limits():
    payload = {"resourceSpans": [{"resource": {"attributes": []}, "scopeSpans": [{"spans": [
        _span(), _span(traceId="bad"), _span(attributes=[{"key": "long", "value": {"stringValue": "abcdef"}}])
    ]}]}]}
    result = ingest(payload, CoreLimits(max_attribute_value_bytes=3))
    assert [span["trace_id"] for span in result.spans] == ["a" * 32, "a" * 32]
    assert [attr["key"] for attr in result.spans[0]["attributes"]] == ["a", "z"]
    assert result.spans[1]["attributes"][0]["value"] == "abc"
    assert result.summary["accepted"] == 2
    assert result.summary["rejected"] == 1


def test_duplicate_attribute_last_wins_and_json_output_is_stable():
    payload = {"resourceSpans": [{"scopeSpans": [{"spans": [_span(attributes=[
        {"key": "x", "value": {"intValue": "1"}}, {"key": "x", "value": {"intValue": "2"}}
    ])]}]}]}
    result = ingest(payload)
    assert result.spans[0]["attributes"] == [{"key": "x", "value": 2}]
    assert result.diagnostics[0]["code"] == "duplicate_attribute"
    assert json.dumps(result.spans, sort_keys=True) == json.dumps(ingest(payload).spans, sort_keys=True)
