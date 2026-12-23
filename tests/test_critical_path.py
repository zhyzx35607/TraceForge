import json
import subprocess
import sys

import pytest

from traceforge.critical_path import (
    Span,
    TraceInputError,
    adapt_repository_trace,
    aggregate_reports,
    analyze,
    build_dependency_graph,
    build_graph,
    parse_input,
    parse_trace,
)


def test_overlapping_parallel_branches_and_linked_causal_path():
    spans, diagnostics = parse_trace(
        {
            "spans": [
                {"id": "root", "start": 0, "end": 10},
                {"id": "slow", "start": 2, "end": 15, "parent_id": "root"},
                {"id": "fast", "start": 1, "end": 4, "parent_id": "root"},
                {"id": "async", "start": 15, "end": 23, "links": ["slow"]},
            ]
        }
    )
    result = analyze(spans, diagnostics)
    assert result["critical_path"] == ["root", "slow", "async"]
    assert result["critical_path_duration"] == 23
    attribution = result["attribution"]
    assert attribution["on_path_duration"] == 23
    assert attribution["contribution_total"] == 22
    assert attribution["parallel_overlap"] == 3
    assert attribution["unresolved_gaps"] == 0
    assert result["timing"]["critical_path_exclusive_time"] == 22
    assert {item["code"] for item in result["clock_skew_findings"]} == {"child_ends_after_parent"}
    assert [(row["span_id"], row["critical_path_contribution"]) for row in attribution["per_span"][:3]] == [
        ("slow", 13),
        ("async", 8),
        ("root", 1),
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
    assert result["critical_path"] == ["root", "parallel", "serial", "linked"]
    assert result["critical_path_duration"] == 11
    assert result["attribution"]["on_path_duration"] == 9
    assert result["attribution"]["parallel_overlap"] == 0
    assert result["attribution"]["unresolved_gaps"] == 2
    assert result["attribution"]["contribution_total"] == 9
    edges, edge_diagnostics = build_graph(spans, include_links=False)
    assert "linked" not in edges["serial"]
    assert edge_diagnostics == []
    without_links = analyze(spans, include_links=False)
    assert without_links["critical_path"] == ["root", "parallel", "serial"]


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
    assert result["status"] == "invalid"
    assert result["critical_path"] == []


def test_deterministic_tie_and_malformed_graph_diagnostics():
    valid_spans, valid_diagnostics = parse_trace(
        {
            "spans": [
                {"id": "r", "start": 0, "end": 1},
                {"id": "b", "start": 1, "end": 3, "parent_id": "r"},
                {"id": "a", "start": 1, "end": 3, "parent_id": "r"},
            ]
        }
    )
    result = analyze(valid_spans, valid_diagnostics)
    assert result["critical_path"] == ["r", "a"]
    invalid_spans, invalid_diagnostics = parse_trace(
        {
            "spans": [
                {"id": "bad", "start": 5, "end": 4},
                {"id": "x", "start": 0, "end": 1, "parent_id": "absent"},
                {"id": "y", "start": 0, "end": 1, "parent_id": "z"},
                {"id": "z", "start": 0, "end": 1, "parent_id": "y"},
            ]
        }
    )
    invalid_result = analyze(invalid_spans, invalid_diagnostics)
    assert invalid_result["status"] == "invalid"
    assert invalid_result["critical_path"] == []
    assert any(item.startswith("invalid_interval:bad") for item in invalid_result["diagnostics"])
    assert any(item.startswith("missing_parent:x:absent") for item in invalid_result["diagnostics"])
    assert any(item.startswith("cycle:") for item in invalid_result["diagnostics"])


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

    invalid = tmp_path / "cycle.json"
    invalid.write_text(
        json.dumps(
            {
                "spans": [
                    {"id": "a", "start": 0, "end": 1},
                    {"id": "b", "start": 1, "end": 2},
                ],
                "causal_links": [
                    {"source_span_id": "a", "target_span_id": "b"},
                    {"source_span_id": "b", "target_span_id": "a"},
                ],
            }
        ),
        encoding="utf-8",
    )
    completed = subprocess.run(command[:3] + [str(invalid)], capture_output=True, check=False,
                               text=True, encoding="utf-8")
    assert completed.returncode == 1
    invalid_report = json.loads(completed.stdout)
    assert invalid_report["status"] == "invalid"
    assert invalid_report["critical_path"] == []
    assert any(item.startswith("cycle:") for item in invalid_report["diagnostics"])


def test_explicit_causal_links_choose_measured_fork_branch_and_report_tied_alternative():
    spans, diagnostics = parse_trace(
        {
            "spans": [
                {"span_id": "root", "start": 0, "end": 1},
                {"span_id": "left", "start": 1, "end": 5},
                {"span_id": "right", "start": 1, "end": 8},
                {"span_id": "join", "start": 8, "end": 10},
            ],
            "causal_links": [
                {"source_span_id": "root", "target_span_id": "left", "kind": "follows"},
                {"source_span_id": "root", "target_span_id": "right", "kind": "follows"},
                {"source_span_id": "left", "target_span_id": "join", "kind": "follows"},
                {"source_span_id": "right", "target_span_id": "join", "kind": "follows"},
            ],
        }
    )
    result = analyze(spans, diagnostics, max_slack=0)
    assert result["critical_path"] == ["root", "right", "join"]
    assert result["timing"]["critical_path_exclusive_time"] == 10
    assert result["timing"]["inferred_wait_duration"] == 0
    assert result["bounded_slack_alternatives"] == [
        {
            "path": ["root", "left", "join"],
            "score": 10.0,
            "elapsed_duration": 10.0,
            "exclusive_time": 7.0,
            "inferred_wait": 3.0,
            "slack": 0.0,
        }
    ]

    typed_spans, links, typed_diagnostics = parse_input(
        {
            "spans": [
                {"span_id": "source", "start": 0, "end": 2},
                {"span_id": "target", "start": 5, "end": 7},
            ],
            "causal_links": [{"source_span_id": "source", "target_span_id": "target"}],
        }
    )
    typed_result = analyze(typed_spans, typed_diagnostics, causal_links=links)
    assert typed_result["critical_path"] == ["source", "target"]
    assert typed_result["timing"]["inferred_wait_duration"] == 3


def test_overlapping_causal_timestamps_do_not_claim_a_double_counted_critical_path():
    spans, diagnostics = parse_trace(
        {
            "spans": [
                {"span_id": "a", "start": 0, "end": 10},
                {"span_id": "b", "start": 5, "end": 15},
                {"span_id": "c", "start": 0, "end": 17},
            ],
            "causal_links": [{"source_span_id": "a", "target_span_id": "b"}],
        }
    )
    result = analyze(spans, diagnostics)
    assert result["status"] == "invalid"
    assert result["critical_path"] == []
    assert any(item["code"] == "causal_link_time_overlap" for item in result["clock_skew_findings"])


def test_overlapping_siblings_are_not_serialized_and_repository_units_are_preserved():
    spans, diagnostics = parse_trace(
        {
            "spans": [
                {"id": "root", "start": 0, "end": 10},
                {"id": "left", "start": 1, "end": 8, "parent_id": "root"},
                {"id": "right", "start": 2, "end": 9, "parent_id": "root"},
            ]
        }
    )
    graph = build_dependency_graph(spans)
    assert not any(edge.source.span_id == "left" and edge.target.span_id == "right" for edge in graph.edges)
    result = analyze(spans, diagnostics)
    assert len(set(result["critical_path"]).intersection({"left", "right"})) == 1
    assert result["timing"]["critical_path_exclusive_time"] == 9

    adapted, links, input_diagnostics = adapt_repository_trace(
        {
            "spans": [
                {
                    "trace_id": "trace-a",
                    "span_id": "parent",
                    "start_time_unix_nano": 100,
                    "end_time_unix_nano": 300,
                    "service_name": "gateway",
                    "name": "request",
                },
                {
                    "trace_id": "trace-a",
                    "span_id": "child",
                    "start_time_unix_nano": 150,
                    "end_time_unix_nano": 250,
                    "parent_span_id": "parent",
                    "service_name": "worker",
                    "name": "task",
                },
            ]
        }
    )
    assert not links
    assert not input_diagnostics
    assert [(span.span_id, span.start, span.timestamp_unit) for span in adapted] == [
        ("child", 150, "ns"),
        ("parent", 100, "ns"),
    ]


def test_integrity_multi_trace_envelope_requires_selection_and_scopes_links():
    data = {
        "normalized": {
            "spans": [
                {"trace_id": "trace-a", "span_id": "shared", "start": 0, "end": 1},
                {"trace_id": "trace-a", "span_id": "target-a", "start": 1, "end": 2},
                {"trace_id": "trace-b", "span_id": "shared", "start": 0, "end": 10},
                {"trace_id": "trace-b", "span_id": "target-b", "start": 10, "end": 20},
            ],
            "links": [
                {
                    "source_trace_id": "trace-a",
                    "source_span_id": "shared",
                    "target_trace_id": "trace-a",
                    "target_span_id": "target-a",
                },
                {
                    "source_trace_id": "trace-b",
                    "source_span_id": "shared",
                    "target_trace_id": "trace-b",
                    "target_span_id": "target-b",
                },
            ],
        }
    }
    with pytest.raises(TraceInputError, match="select a trace_id"):
        adapt_repository_trace(data)

    spans, links, diagnostics = adapt_repository_trace(data, trace_id="trace-a")
    assert [span.span_id for span in spans] == ["shared", "target-a"]
    assert [(link.source_span_id, link.target_span_id) for link in links] == [("shared", "target-a")]
    assert diagnostics == []

    ambiguous = {
        "normalized": {
            "spans": data["normalized"]["spans"],
            "links": [{"source_span_id": "shared", "target_span_id": "target-a"}],
        }
    }
    _spans, _links, ambiguous_diagnostics = adapt_repository_trace(ambiguous, trace_id="trace-a")
    assert {item["code"] for item in ambiguous_diagnostics} == {"ambiguous_link_reference"}

    cross_trace = {
        "normalized": {
            "spans": data["normalized"]["spans"],
            "links": [
                {
                    "source_trace_id": "trace-a",
                    "source_span_id": "shared",
                    "target_trace_id": "trace-b",
                    "target_span_id": "target-b",
                }
            ],
        }
    }
    selected, _links, cross_diagnostics = adapt_repository_trace(cross_trace, trace_id="trace-a")
    assert {item["code"] for item in cross_diagnostics} == {"cross_trace_link"}
    without_links = analyze(selected, ["cross_trace_link:trace-a:trace-b"], include_links=False)
    assert without_links["status"] == "ok"

    joined, joined_links, joined_diagnostics = adapt_repository_trace(
        {
            "traces": [
                {
                    "trace_id": "joined-trace",
                    "spans": [
                        {"span_id": "root", "start_time": 0, "end_time": 2},
                        {"span_id": "child", "start_time": 1, "end_time": 2, "parent_span_id": "root"},
                    ],
                }
            ]
        }
    )
    assert [(span.span_id, span.trace_id) for span in joined] == [
        ("child", "joined-trace"),
        ("root", "joined-trace"),
    ]
    assert joined_links == []
    assert joined_diagnostics == []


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
    assert result["status"] == "invalid"
    assert result["critical_path"] == []
    assert result["timing"] == {
        "wall_clock_duration": 14,
        "summed_span_duration": 23,
        "overlap_duration": 11,
        "critical_path_elapsed": 0.0,
        "critical_path_exclusive_time": 0.0,
        "inferred_wait_duration": 0.0,
        "critical_path_contribution": 0.0,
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
    assert {item["code"] for item in diagnostics} >= {
        "cycle",
        "negative_duration",
        "inconsistent_timestamps",
    }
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
    assert result["clock_skew_findings"] == [
        {
            "code": "child_starts_before_parent",
            "source_span_id": "parent",
            "target_span_id": "child",
            "source_timestamp": 5.0,
            "target_timestamp": 2.0,
        }
    ]
    assert "clock_skew" in result["uncertainty_flags"]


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
        {"service": "search", "contribution": 7},
        {"service": "gateway", "contribution": 1},
    ]
    assert result["per_operation"] == [
        {"operation": "query", "contribution": 7},
        {"operation": "request", "contribution": 1},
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
