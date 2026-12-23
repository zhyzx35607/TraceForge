import json
import subprocess
import sys
from io import StringIO

from traceforge.span_integrity import IntegrityLimits, ingest_jsonl, validate


def test_parent_validation_cycles_duplicates_boundaries_and_edge_exclusion():
    spans = [
        {"trace_id": "a", "span_id": "root", "start": 0, "end": 2},
        {"trace_id": "a", "span_id": "child", "parent_span_id": "root", "start": 1, "end": 2},
        {"trace_id": "a", "span_id": "x", "parent_span_id": "y", "start": 0, "end": 1},
        {"trace_id": "a", "span_id": "y", "parent_span_id": "x", "start": 0, "end": 1},
        {"trace_id": "a", "span_id": "dup", "start": 0, "end": 1},
        {"trace_id": "a", "span_id": "dup", "start": 0, "end": 1},
        {"trace_id": "b", "span_id": "kid", "parent_span_id": "root", "start": 0, "end": 1},
    ]
    result = validate(spans)
    codes = {d["code"] for d in result["diagnostics"]}
    assert {"cycle", "duplicate_span_id", "trace_boundary_violation"} <= codes
    assert result["normalized"]["parent_edges"] == [
        {"trace_id": "a", "parent_span_id": "root", "child_span_id": "child"}
    ]


def test_jsonl_source_diagnostics_links_and_skew_tolerance_cli_is_stable(tmp_path):
    rows = [
        {"trace_id": "a", "span_id": "root", "start": 0, "end": 3, "duration": 3},
        {"trace_id": "b", "span_id": "child", "start": 3, "end": 5, "duration": 1},
        {"type": "link", "source_trace_id": "a", "source_span_id": "root",
         "target_trace_id": "b", "target_span_id": "child"},
        {"type": "link", "source_trace_id": "a", "source_span_id": "missing",
         "target_trace_id": "b", "target_span_id": "child"},
    ]
    contents = "".join(json.dumps(row) + "\n" for row in rows) + "bad\n"
    parsed = ingest_jsonl(StringIO(contents), limits=IntegrityLimits(clock_skew_tolerance=1))
    codes = {item["code"] for item in parsed["diagnostics"]}
    assert "duration_mismatch" not in codes
    assert {"link_target_missing", "malformed_jsonl"} <= codes
    assert parsed["diagnostics"][-1]["source"] == {"line": 5}
    source = tmp_path / "trace.jsonl"
    source.write_text(contents, encoding="utf-8")
    command = [sys.executable, "-m", "traceforge.span_integrity", str(source), "--clock-skew-tolerance", "1"]
    first = subprocess.run(command, check=False, capture_output=True, text=True, encoding="utf-8")
    second = subprocess.run(command, check=False, capture_output=True, text=True, encoding="utf-8")
    assert first.returncode == second.returncode == 1
    assert first.stdout == second.stdout
    report = json.loads(first.stdout.splitlines()[0])
    assert report["normalized"]["parent_edges"] == []
    assert len(report["normalized"]["links"]) == 1
