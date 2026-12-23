import json
import subprocess
import sys

from traceforge.span_aggregation import AggregationLimits, SpanAggregationEngine, aggregate_spans


def test_streaming_nested_parallel_linked_and_disconnected_attribution():
    rows = [
        {"id": "request", "start": 0, "end": 12, "service": "gateway", "name": "request"},
        {"id": "db", "start": 1, "end": 14, "parent_id": "request", "service": "storage", "name": "query"},
        {"id": "leaf", "start": 5, "end": 14, "parent_id": "db", "service": "cache", "name": "fetch"},
        {"id": "parallel", "start": 2, "end": 6, "parent_id": "request", "service": "worker", "name": "task"},
        {"id": "callback", "start": 17, "end": 20, "links": ["leaf"], "service": "events", "name": "async"},
        {"id": "independent", "start": 0, "end": 2, "service": "other", "name": "detached"},
    ]
    result = aggregate_spans(row for row in rows)

    assert result["critical_path"] == ["request", "db", "leaf", "callback"]
    assert result["critical_path_duration"] == 20
    assert result["critical_path_timing"] == {
        "elapsed_duration": 20,
        "covered_duration": 17,
        "unresolved_gaps": 3,
        "off_path_overlap_duration": 6,
        "disconnected_components": 2,
    }
    assert result["timing"]["inclusive_time_total"] == 43
    assert result["timing"]["self_time_total"] == 23
    per_span = {row["span_id"]: row for row in result["per_span"]}
    assert per_span["request"]["self_time"] == 1
    assert per_span["db"]["self_time"] == 4
    assert per_span["leaf"]["self_time"] == 9
    assert sum(row["critical_path_time"] for row in result["per_span"]) == 17
    assert result["per_service"] == sorted(
        result["per_service"], key=lambda row: (-row["critical_path_time"], -row["self_time"],
                                                 -row["inclusive_time"], row["service"])
    )
    assert {item["code"] for item in result["diagnostics"]} >= {"child_ends_after_parent", "disconnected_components"}


def test_malformed_graph_reports_bounded_diagnostics_without_crashing():
    rows = [
        {"id": "duplicate", "start": 0, "end": 2},
        {"id": "duplicate", "start": 0, "end": 9},
        {"id": "orphan", "start": 1, "end": 3, "parent_id": "absent"},
        {"id": "parent", "start": 5, "end": 8},
        {"id": "early", "start": 2, "end": 4, "parent_id": "parent"},
        {"id": "a", "start": 4, "end": 7, "parent_id": "b"},
        {"id": "b", "start": 4, "end": 7, "parent_id": "a"},
        {"id": "linked", "start": 0, "end": 1, "links": ["later", "missing"]},
        {"id": "later", "start": 3, "end": 4},
        {"id": "invalid", "start": 3, "end": 2},
    ]
    result = aggregate_spans(rows)
    codes = {item["code"] for item in result["diagnostics"]}
    assert codes >= {
        "duplicate_span_id",
        "missing_parent",
        "child_starts_before_parent",
        "cycle",
        "link_timestamp_order",
        "missing_link",
        "invalid_interval",
    }
    assert result["span_count"] == 8
    assert json.dumps(result, sort_keys=True, allow_nan=False)

    bounded = SpanAggregationEngine(
        AggregationLimits(max_spans=100, max_links=10, max_memory_bytes=1_000_000, max_diagnostics=2)
    )
    for index in range(20):
        bounded.add({"id": f"invalid-{index}", "start": "bad", "end": 1})
    bounded_result = bounded.finish()
    assert len(bounded_result["diagnostics"]) == 2
    assert bounded_result["diagnostics_truncated"] > 0


def test_span_and_memory_limits_stop_retention_with_explicit_diagnostics():
    span_limited = SpanAggregationEngine(
        AggregationLimits(max_spans=1, max_links=1, max_memory_bytes=1_000_000)
    )
    assert span_limited.add({"id": "first", "start": 0, "end": 1})
    assert not span_limited.add({"id": "second", "start": 1, "end": 2})
    result = span_limited.finish()
    assert result["span_count"] == 1
    assert {item["code"] for item in result["diagnostics"]} >= {"span_limit_exceeded"}

    memory_limited = SpanAggregationEngine(
        AggregationLimits(max_spans=10, max_links=10, max_memory_bytes=1)
    )
    assert not memory_limited.add({"id": "first", "start": 0, "end": 1})
    memory_result = memory_limited.finish()
    assert memory_result["span_count"] == 0
    assert {item["code"] for item in memory_result["diagnostics"]} >= {"memory_limit_exceeded"}


def test_cli_json_is_byte_stable_and_text_includes_aggregation(tmp_path):
    trace = tmp_path / "trace.json"
    trace.write_text(
        json.dumps(
            {
                "metadata": {"source": "fixture"},
                "spans": [
                    {"id": "root", "start": 0, "end": 8, "service": "gateway", "name": "request"},
                    {"id": "db", "start": 1, "end": 10, "parent_id": "root", "service": "storage", "name": "query"},
                    {"id": "parallel", "start": 2, "end": 4, "parent_id": "root", "service": "worker", "name": "task"},
                ],
            }
        ),
        encoding="utf-8",
    )
    command = [sys.executable, "-m", "traceforge.span_aggregation", str(trace)]
    first = subprocess.check_output(command)
    second = subprocess.check_output(command)
    assert first == second
    report = json.loads(first)
    assert report["critical_path"] == ["root", "db"]
    assert report["per_service"][0]["service"] == "storage"

    text_report = subprocess.check_output([*command, "--format", "text"], text=True, encoding="utf-8")
    assert "Critical path: \"root\" -> \"db\"" in text_report
    assert "Inclusive time total:" in text_report
    assert "Self time total:" in text_report
