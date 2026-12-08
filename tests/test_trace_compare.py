"""End-to-end checks for the trace comparison API and CLI."""

import json
import subprocess
import sys
from pathlib import Path

from traceforge.trace_compare import compare_imported_traces, compare_traces

ROOT = Path(__file__).parents[1]


def test_fixture_pair_reports_ranked_regression_and_service_percentiles():
    report = compare_traces(ROOT / "examples/baseline.jsonl", ROOT / "examples/current.jsonl",
                            percentiles=(50, 95))

    largest = report["span_deltas"][0]
    assert (largest["service"], largest["name"], largest["delta_ms"]) == (
        "inventory-db", "SELECT inventory", 75,
    )
    database = next(service for service in report["services"] if service["service"] == "inventory-db")
    assert database["baseline_percentiles"] == {"p50_ms": 50, "p95_ms": 50}
    assert database["current_percentiles"] == {"p50_ms": 125, "p95_ms": 125}


def test_compare_cli_writes_html_highlighting_largest_changed_span(tmp_path):
    output = tmp_path / "regression.html"
    result = subprocess.run(
        [sys.executable, "-m", "traceforge", "compare", "examples/baseline.jsonl", "examples/current.jsonl",
         "--html", str(output)],
        cwd=ROOT, capture_output=True, text=True, check=False,
    )

    assert result.returncode == 0, result.stderr
    assert "Largest regression: inventory-db / SELECT inventory" in result.stdout
    html = output.read_text(encoding="utf-8")
    largest_row = html.split('<tr class="largest">', 1)[1].split("</tr>", 1)[0]
    assert "SELECT inventory" in largest_row and "+75.00 ms" in largest_row
    assert "Synchronized zoom" in html and "file://" in html
    assert "baseline.jsonl#L3" in html and "current.jsonl#L3" in html
    assert "baseline.jsonl" in html and "current.jsonl" in html


def test_compare_normalizes_timestamp_units_and_rejects_unknown_units(tmp_path):
    baseline = tmp_path / "baseline.jsonl"
    current = tmp_path / "current.jsonl"
    baseline.write_text('{"trace_id":"a","span_id":"a","name":"op","start":0,"end":1,'
                        '"timestamp_unit":"ms"}\n', encoding="utf-8")
    current.write_text('{"trace_id":"b","span_id":"b","name":"op","start":0,"end":1000,'
                       '"timestamp_unit":"us"}\n', encoding="utf-8")

    report = compare_traces(baseline, current)
    assert report["span_deltas"][0]["delta_ms"] == 0

    current.write_text('{"trace_id":"b","span_id":"b","name":"op","start":0,"end":1,'
                       '"timestamp_unit":"fortnight"}\n', encoding="utf-8")

    try:
        compare_traces(baseline, current)
    except ValueError as exc:
        assert "timestamp_unit" in str(exc)
    else:
        raise AssertionError("unknown timestamp units must be rejected")


def test_critical_path_uses_exclusive_time_for_nested_spans(tmp_path):
    spans = [
        {"name": "request", "span_id": "root", "start": 0, "end": 100},
        {"name": "branch-a", "span_id": "a", "parent_span_id": "root", "start": 0, "end": 90},
        {"name": "nested-a", "span_id": "a-child", "parent_span_id": "a", "start": 0, "end": 80},
        {"name": "branch-b", "span_id": "b", "parent_span_id": "root", "start": 0, "end": 95},
    ]
    baseline = tmp_path / "baseline.jsonl"
    current = tmp_path / "current.jsonl"
    for trace_id, path in (("baseline", baseline), ("current", current)):
        records = "\n".join(
            json.dumps({**span, "trace_id": trace_id, "service": "api", "timestamp_unit": "ms"})
            for span in spans
        )
        path.write_text(records + "\n", encoding="utf-8")

    report = compare_traces(baseline, current)
    baseline_by_key = {span["match_key"]: span["name"] for span in report["baseline"]["spans"]}
    critical_names = [baseline_by_key[key] for key in report["critical_path"]["baseline"]]

    assert critical_names == ["request", "branch-b"]


def test_imported_trace_comparison_pairs_spans_and_reports_attributes_and_errors():
    baseline = [{
        "trace_id": "before", "span_id": "b1", "parent_span_id": None,
        "name": "GET /items", "service": "api", "start_time_unix_nano": 1_000_000_000,
        "end_time_unix_nano": 1_100_000_000, "attributes": {"region": "west", "retry": 0},
        "status_code": 1, "error": False,
    }]
    current = [{
        "trace_id": "after", "span_id": "c1", "parent_span_id": None,
        "name": "GET /items", "service": "api", "start_time_unix_nano": 2_000_000_000,
        "end_time_unix_nano": 2_250_000_000, "attributes": {"region": "east", "retry": 1},
        "status_code": 2, "error": True,
    }]

    report = compare_imported_traces(baseline, current)

    assert report["baseline"]["duration_ms"] == 100
    assert report["current"]["critical_path_ms"] == 250
    delta = report["span_deltas"][0]
    assert (delta["delta_ms"], delta["error_changed"]) == (150, True)
    assert delta["attribute_deltas"] == [
        {"key": "region", "baseline": "west", "current": "east"},
        {"key": "retry", "baseline": 0, "current": 1},
    ]
    assert delta["baseline"]["span_id"] == "b1"
    assert delta["current"]["span_id"] == "c1"
