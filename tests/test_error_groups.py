from traceforge.error_groups import query_error_groups


def _span(trace_id, span_id, timestamp, exception_type=None, message=None):
    return {
        "trace_id": trace_id,
        "span_id": span_id,
        "service": "payments",
        "start_time_unix_nano": timestamp,
        "end_time_unix_nano": timestamp + 1,
        "status": {"code": 2, "message": message or ""},
        "attributes": ([{"key": "exception.type", "value": exception_type}] if exception_type else []),
    }


def test_groups_count_requests_once_and_keep_exact_error_span_links():
    spans = [
        _span("a" * 32, "1" * 16, 100, "TimeoutError", "timeout"),
        _span("a" * 32, "2" * 16, 110, "TimeoutError", "timeout"),
        _span("b" * 32, "3" * 16, 120, "ValueError", "invalid value"),
        _span("c" * 32, "4" * 16, 130),
    ]

    result = query_error_groups(spans, after_ns=105, service="payments", keyword="timeout")

    assert result["total_failures"] == 1
    group = result["groups"][0]
    assert group["count"] == 1
    assert group["error_span_count"] == 1
    assert group["traces"][0]["span_id"] == "2" * 16
    assert query_error_groups(spans)["unclassified_failures"]["count"] == 1
