import json
import subprocess
import sys

import pytest

from traceforge.critical_path import Span, aggregate_reports, analyze, build_graph, parse_trace


def test_overlapping_parallel_branches_and_linked_causal_path():
    spans, diagnostics = parse_trace(
        {
            "spans": [
                {"id": "root", "start": 0, "end": 10},
                {"id": "slow", "start": 2, "end": 15, "parent_id": "root"},
                {"id": "fast", "start": 1, "end": 4, "parent_id": "root"},
                {"id": "async", "start": 14, "end": 22, "links": ["slow"]},
            ]
        }
    )
    result = analyze(spans, diagnostics)
    assert result["critical_path"] == ["root", "slow", "async"]
    assert result["critical_path_duration"] == 22
    attribution = result["attribution"]
    assert attribution["on_path_duration"] == 22
    assert attribution["contribution_total"] == 22
    assert attribution["parallel_overlap"] == 3
    assert attribution["unresolved_gaps"] == 0
    assert [(row["span_id"], row["contribution"]) for row in attribution["per_span"][:3]] == [
        ("root", 10),
        ("async", 7),
        ("slow", 5),
    ]


def test_serial_parallel_gaps_and_link_policy():
    spans, diagnostics = parse_trace(
        {
            "spans": [
                {"id": "root", "start": 0, "end": 4},
                {"id": "serial", "start": 4, "end": 7, "parent_id": "root"},
                {"id": "parallel", "start": 1, "end": 3, "parent_id": "root"},
                {"id": "linked", "start": 9, "end": 11, "links": ["serial"]},
            ]
        }
    )
    result = analyze(spans, diagnostics)
    assert result["critical_path"] == ["root", "serial", "linked"]
    assert result["critical_path_duration"] == 11
    assert result["attribution"] == {
        "on_path_duration": 9,
        "parallel_overlap": 2,
        "unresolved_gaps": 2,
        "contribution_total": 9,
        "per_span": [
            {"span_id": "root", "contribution": 4, "duration": 4},
            {"span_id": "serial", "contribution": 3, "duration": 3},
            {"span_id": "linked", "contribution": 2, "duration": 2},
            {"span_id": "parallel", "contribution": 0.0, "duration": 2},
        ],
        "per_service": [{"service": "unknown", "contribution": 9}],
        "per_operation": [{"operation": "unknown", "contribution": 9}],
    }
    edges, edge_diagnostics = build_graph(spans, include_links=False)
    assert "linked" not in edges["serial"]
    assert edge_diagnostics == []
    without_links = analyze(spans, include_links=False)
    assert without_links["critical_path"] == ["root", "serial"]


def test_duplicate_invalid_timing_and_cycle_are_diagnosed():
    spans, diagnostics = parse_trace(
        {
            "spans": [
                {"id": "dup", "start": 0, "end": 2},
                {"id": "dup", "start": 0, "end": 3},
                {"id": "negative", "start": 3, "end": 2},
                {"id": "a", "start": 0, "end": 1, "parent_id": "b"},
                {"id": "b", "start": 1, "end": 2, "parent_id": "a"},
            ]
        }
    )
    result = analyze(spans, diagnostics)
    assert "duplicate_span:dup" in result["diagnostics"]
    assert "invalid_interval:negative" in result["diagnostics"]
    assert "cycle:a,b" in result["diagnostics"]


def test_deterministic_tie_and_malformed_graph_diagnostics():
    spans, diagnostics = parse_trace(
        {
            "spans": [
                {"id": "r", "start": 0, "end": 1},
                {"id": "b", "start": 1, "end": 3, "parent_id": "r"},
                {"id": "a", "start": 1, "end": 3, "parent_id": "r"},
                {"id": "bad", "start": 5, "end": 4},
                {"id": "x", "start": 0, "end": 1, "parent_id": "absent"},
                {"id": "y", "start": 0, "end": 1, "parent_id": "z"},
                {"id": "z", "start": 0, "end": 1, "parent_id": "y"},
            ]
        }
    )
    result = analyze(spans, diagnostics)
    assert result["critical_path"] == ["r", "a"]
    assert any(item.startswith("invalid_interval:bad") for item in result["diagnostics"])
    assert any(item.startswith("missing_parent:x:absent") for item in result["diagnostics"])
    assert any(item.startswith("cycle:") for item in result["diagnostics"])
    assert any(item.startswith("disconnected_components:") for item in result["diagnostics"])


def test_cli_output_is_byte_identical(tmp_path):
    fixture = tmp_path / "trace.json"
    fixture.write_text(
        json.dumps(
            {
                "spans": [
                    {"id": "a", "start": 0, "end": 1},
                    {"id": "b", "start": 1, "end": 5, "parent_id": "a"},
                ]
            }
        ),
        encoding="utf-8",
    )
    command = [sys.executable, "-m", "traceforge.critical_path", str(fixture)]
    first = subprocess.check_output(command)
    second = subprocess.check_output(command)
    assert first == second
    assert json.loads(first)["critical_path"] == ["a", "b"]


def test_reports_wall_clock_and_summed_duration_with_parent_diagnostic():
    spans, diagnostics = parse_trace(
        {
            "spans": [
                {"id": "root", "start": 0, "end": 10},
                {"id": "left", "start": 1, "end": 8, "parent_id": "root"},
                {"id": "right", "start": 2, "end": 6, "parent_id": "root"},
                {"id": "orphan", "start": 12, "end": 14, "parent_id": "missing"},
            ]
        }
    )
    result = analyze(spans, diagnostics)
    assert result["critical_path"] == ["root", "left"]
    assert result["critical_path_duration"] == 10
    assert result["timing"] == {
        "wall_clock_duration": 14,
        "summed_span_duration": 23,
        "overlap_duration": 11,
        "critical_path_contribution": 10,
    }
    assert "missing_parent:orphan:missing" in result["diagnostics"]


def test_bounded_graph_and_machine_readable_timing_and_cycle_diagnostics():
    spans = [
        # Span permits direct callers to supply invalid timestamps; analyze must still diagnose them.
        Span("negative", 4, 2),
        Span("a", 0, 1, "b"),
        Span("b", 0, 1, "a"),
    ]
    result = analyze(spans)
    diagnostics = result["diagnostics_structured"]
    assert {item["code"] for item in diagnostics} >= {"cycle", "negative_duration", "inconsistent_timestamps"}
    assert {"code": "cycle", "span_ids": ["a", "b"]} in diagnostics
    with pytest.raises(ValueError, match="at most 2"):
        build_graph(spans, max_spans=2)
    ordered, input_diagnostics = parse_trace(
        {
            "spans": [
                {"id": "parent", "start": 5, "end": 9},
                {"id": "child", "start": 2, "end": 4, "parent_id": "parent"},
            ]
        }
    )
    result = analyze(ordered, input_diagnostics)
    assert {"code": "inconsistent_timestamps", "span_id": "child"} in result["diagnostics_structured"]


def test_service_operation_tail_attribution_and_aggregate_cli(tmp_path):
    traces = [
        {
            "spans": [
                {"id": "r", "start": 0, "end": 4, "service": "gateway", "name": "request"},
                {"id": "a", "start": 1, "end": 8, "parent_id": "r", "service": "search", "name": "query"},
                {"id": "b", "start": 1, "end": 3, "parent_id": "r", "service": "cache", "name": "get"},
            ]
        },
        {
            "spans": [
                {"id": "r", "start": 0, "end": 2, "service": "gateway", "name": "request"},
                {"id": "a", "start": 2, "end": 5, "parent_id": "r", "service": "search", "name": "query"},
            ]
        },
    ]
    reports = [analyze(*parse_trace(trace)) for trace in traces]
    result = aggregate_reports(reports, tail_quantile=0.5)
    assert result["tail_trace_count"] == 1
    assert result["per_service"] == [
        {"service": "gateway", "contribution": 4},
        {"service": "search", "contribution": 4},
    ]
    assert result["per_operation"] == [
        {"operation": "query", "contribution": 4},
        {"operation": "request", "contribution": 4},
    ]
    inputs = []
    for index, trace in enumerate(traces):
        path = tmp_path / f"trace-{index}.json"
        path.write_text(json.dumps(trace), encoding="utf-8")
        inputs.append(str(path))
    output = subprocess.check_output(
        [sys.executable, "-m", "traceforge.critical_path", *inputs, "--aggregate", "--tail-quantile", "0.5"]
    )
    assert json.loads(output)["tail_trace_count"] == 1
