import json
import subprocess
import sys
from io import StringIO

from traceforge.span_aggregation import Span, analyze, ingest_jsonl


def test_nested_and_parallel_work_accounting():
    spans = [
        Span("root", 0, 10, service="api"),
        Span("left", 1, 7, "root", service="worker"),
        Span("nested", 2, 4, "left", service="db"),
        Span("parallel", 1, 5, "root", service="cache"),
    ]
    result = analyze(spans)
    assert result["critical_path"] == ["root", "left", "nested"]
    assert result["critical_path_duration"] == 10
    assert {row["span_id"]: row["self_duration"] for row in result["spans"]} == {
        "root": 4, "left": 4, "nested": 2, "parallel": 4,
    }
    assert result["inclusive_duration_total"] == 22
    assert result["self_duration_total"] == 14
    assert {row["service"]: row["duration"] for row in result["per_service"]}["cache"] == 4


def test_stream_limits_graph_diagnostics_and_cycle_do_not_crash():
    rows = [
        {"id": "a", "start": 0, "end": 3, "parent_id": "b"},
        {"id": "b", "start": 0, "end": 2, "parent_id": "a"},
        {"id": "c", "start": 1, "end": 2, "parent_id": "missing", "links": ["elsewhere"]},
        {"id": "c", "start": 2, "end": 3},
    ]
    source = "".join(json.dumps(row) + "\n" for row in rows)
    spans, diagnostics = ingest_jsonl(StringIO(source))
    result = analyze(spans, diagnostics)
    codes = {item["code"] for item in result["diagnostics"]}
    assert {"cycle", "missing_parent", "missing_link", "duplicate_span_id"} <= codes
    limited, limited_diagnostics = ingest_jsonl(StringIO(source), max_spans=1)
    assert len(limited) == 1
    assert limited_diagnostics[-1] == {"code": "span_limit_exceeded", "limit": 1}


def test_json_cli_is_deterministic_and_text_report_is_available(tmp_path):
    source = tmp_path / "trace.jsonl"
    source.write_text('{"id":"root","start":0,"end":5}\n{"id":"child","start":1,"end":3,"parent_id":"root"}\n')
    command = [sys.executable, "-m", "traceforge.span_aggregation", str(source)]
    first, second = subprocess.check_output(command), subprocess.check_output(command)
    assert first == second
    assert json.loads(first)["self_duration_total"] == 5
    text = subprocess.check_output([*command, "--format", "text"], text=True)
    assert "Critical path: root -> child" in text
