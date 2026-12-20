import io
import json
from pathlib import Path

import pytest

from traceforge.ingest import IngestLimits as StreamLimits
from traceforge.ingest import ingest_stream
from traceforge.otlp_ingest import IngestLimits as CoreLimits
from traceforge.otlp_ingest import ingest, read_otlp_json


def fixture():
    return {
        "resourceSpans": [
            {
                "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "checkout"}}]},
                "scopeSpans": [
                    {
                        "spans": [
                            {
                                "traceId": "a" * 32,
                                "spanId": "b" * 16,
                                "parentSpanId": "c" * 16,
                                "name": "GET /",
                                "startTimeUnixNano": "100",
                                "endTimeUnixNano": "250",
                                "attributes": [{"key": "http.status_code", "value": {"intValue": "200"}}],
                            }
                        ]
                    }
                ],
            }
        ]
    }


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
    assert {
        "missing_or_invalid_trace_id",
        "malformed_parent_link",
        "invalid_timestamps",
        "unsupported_field",
        "attribute_too_large",
    } <= codes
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
    value = {
        "traceId": "a" * 32,
        "spanId": "b" * 16,
        "parentSpanId": "",
        "name": "work",
        "startTimeUnixNano": "10",
        "endTimeUnixNano": "20",
        "status": {"code": 2},
        "attributes": [{"key": "z", "value": {"intValue": "5"}}, {"key": "a", "value": {"stringValue": "hello"}}],
    }
    return {**value, **updates}


def test_ingest_isolates_bad_spans_and_canonicalizes_order_and_limits():
    payload = {
        "resourceSpans": [
            {
                "resource": {"attributes": []},
                "scopeSpans": [
                    {
                        "spans": [
                            _span(),
                            _span(traceId="bad"),
                            _span(spanId="d" * 16, attributes=[{"key": "long", "value": {"stringValue": "abcdef"}}]),
                        ]
                    }
                ],
            }
        ]
    }
    result = ingest(payload, CoreLimits(max_attribute_value_bytes=3))
    assert [span["trace_id"] for span in result.spans] == ["a" * 32, "a" * 32]
    assert [attr["key"] for attr in result.spans[0]["attributes"]] == ["a", "z"]
    assert result.spans[1]["attributes"][0]["value"] == "abc"
    assert result.summary["accepted"] == 2
    assert result.summary["rejected"] == 1


def test_duplicate_attribute_last_wins_and_json_output_is_stable():
    payload = {
        "resourceSpans": [
            {
                "scopeSpans": [
                    {
                        "spans": [
                            _span(
                                attributes=[
                                    {"key": "x", "value": {"intValue": "1"}},
                                    {"key": "x", "value": {"intValue": "2"}},
                                ]
                            )
                        ]
                    }
                ]
            }
        ]
    }
    result = ingest(payload)
    assert result.spans[0]["attributes"] == [{"key": "x", "value": 2}]
    assert result.diagnostics[0]["code"] == "duplicate_attribute"
    assert json.dumps(result.spans, sort_keys=True) == json.dumps(ingest(payload).spans, sort_keys=True)


FIXTURES = Path(__file__).parent / "fixtures" / "otlp_ingest"


def test_committed_valid_fixture_preserves_scope_and_resolves_parent():
    result = read_otlp_json(FIXTURES / "valid.json")
    assert result.summary["accepted"] == 2
    assert result.spans[1]["parent_span_id"] == result.spans[0]["span_id"]
    assert result.spans[0]["resource_attributes"] == [{"key": "service.name", "value": "checkout"}]
    assert result.spans[0]["scope"] == {
        "name": "traceforge.instrumentation",
        "version": "1.2.0",
        "attributes": [{"key": "library.mode", "value": "http"}],
    }
    assert not {"unresolved_parent", "duplicate_span_id"} & {d["code"] for d in result.diagnostics}


def test_malformed_fixture_reports_validation_diagnostics():
    result = read_otlp_json(FIXTURES / "malformed.json")
    codes = {diagnostic["code"] for diagnostic in result.diagnostics}
    assert {"invalid_span", "invalid_identifier", "timestamp_order", "duplicate_span_id", "unresolved_parent"} <= codes


def test_over_limit_fixture_is_bounded_and_payload_rejection_is_structured(tmp_path):
    result = read_otlp_json(FIXTURES / "over_limit.json", CoreLimits(max_spans=1))
    assert result.summary["accepted"] == 1
    assert result.summary["truncated_spans"] == 1

    payload_path = tmp_path / "large.json"
    payload_path.write_text((FIXTURES / "valid.json").read_text() + " ", encoding="utf-8")
    too_large = read_otlp_json(payload_path, CoreLimits(max_payload_bytes=8))
    assert too_large.spans == []
    assert too_large.diagnostics[0]["code"] == "payload_too_large"


def test_nesting_and_scope_limits_reject_or_truncate_deterministically():
    payload = {
        "resourceSpans": [
            {
                "scopeSpans": [
                    {"scope": {"attributes": []}, "spans": [_span()]},
                    {"scope": {}, "spans": [_span(spanId="c" * 16)]},
                ]
            }
        ]
    }
    limited = ingest(payload, CoreLimits(max_scopes=1))
    assert limited.summary["accepted"] == 1
    assert limited.summary["truncated_scopes"] == 1
    assert limited.summary["truncated_spans"] == 1

    deep = {"resourceSpans": [], "extra": {"nested": {"again": True}}}
    rejected = ingest(deep, CoreLimits(max_nesting_depth=2))
    assert rejected.summary["rejected"] == 1
    assert rejected.diagnostics[0]["code"] == "nesting_too_deep"


def test_events_are_normalized_counted_and_limited():
    event = {
        "name": "exception",
        "timeUnixNano": "15",
        "attributes": [{"key": "exception.type", "value": {"stringValue": "ValueError"}}],
    }
    payload = {
        "resourceSpans": [{
            "scopeSpans": [{"spans": [
                _span(events=[event, {"name": 2, "timeUnixNano": "16"}, event]),
                _span(spanId="c" * 16, events=[event]),
            ]}],
        }],
    }

    result = ingest(payload, CoreLimits(max_events_per_span=3, max_total_events=3))

    assert result.spans[0]["events"] == [
        {
            "name": "exception",
            "time_unix_nano": 15,
            "attributes": [{"key": "exception.type", "value": "ValueError"}],
        },
        {
            "name": "exception",
            "time_unix_nano": 15,
            "attributes": [{"key": "exception.type", "value": "ValueError"}],
        },
    ]
    assert result.summary["accepted_events"] == 2
    assert result.summary["rejected_events"] == 1
    assert result.summary["truncated_events"] == 1
    assert {diagnostic["code"] for diagnostic in result.diagnostics} >= {"invalid_event", "truncated_events"}


def test_events_on_rejected_span_do_not_consume_total_event_limit():
    event = {"name": "kept", "timeUnixNano": "15", "attributes": []}
    payload = {
        "resourceSpans": [{
            "scopeSpans": [{"spans": [
                _span(spanId="b" * 16, kind="invalid", events=[event, event]),
                _span(spanId="c" * 16, events=[event]),
            ]}],
        }],
    }

    result = ingest(payload, CoreLimits(max_total_events=1))

    assert result.summary["rejected"] == 1
    assert result.summary["accepted"] == 1
    assert result.summary["accepted_events"] == 1
    assert result.summary["truncated_events"] == 0
    assert result.spans[0]["events"][0]["name"] == "kept"
