import json
import subprocess
import sys

from traceforge.critical_path import analyze, parse_trace


def test_overlapping_parallel_branches_and_linked_causal_path():
    spans, diagnostics = parse_trace({"spans": [
        {"id": "root", "start": 0, "end": 10},
        {"id": "slow", "start": 2, "end": 15, "parent_id": "root"},
        {"id": "fast", "start": 1, "end": 4, "parent_id": "root"},
        {"id": "async", "start": 14, "end": 22, "links": ["slow"]},
    ]})
    result = analyze(spans, diagnostics)
    assert result["critical_path"] == ["root", "slow", "async"]
    assert result["critical_path_duration"] == 22


def test_deterministic_tie_and_malformed_graph_diagnostics():
    spans, diagnostics = parse_trace({"spans": [
        {"id": "r", "start": 0, "end": 1},
        {"id": "b", "start": 1, "end": 3, "parent_id": "r"},
        {"id": "a", "start": 1, "end": 3, "parent_id": "r"},
        {"id": "bad", "start": 5, "end": 4},
        {"id": "x", "start": 0, "end": 1, "parent_id": "absent"},
        {"id": "y", "start": 0, "end": 1, "parent_id": "z"},
        {"id": "z", "start": 0, "end": 1, "parent_id": "y"},
    ]})
    result = analyze(spans, diagnostics)
    assert result["critical_path"] == ["r", "a"]
    assert any(item.startswith("invalid_interval:bad") for item in result["diagnostics"])
    assert any(item.startswith("missing_reference:x:absent") for item in result["diagnostics"])
    assert any(item.startswith("cycle:") for item in result["diagnostics"])
    assert any(item.startswith("disconnected_components:") for item in result["diagnostics"])


def test_cli_output_is_byte_identical(tmp_path):
    fixture = tmp_path / "trace.json"
    fixture.write_text(json.dumps({"spans": [
        {"id": "a", "start": 0, "end": 1},
        {"id": "b", "start": 1, "end": 5, "parent_id": "a"},
    ]}), encoding="utf-8")
    command = [sys.executable, "-m", "traceforge.critical_path", str(fixture)]
    first = subprocess.check_output(command)
    second = subprocess.check_output(command)
    assert first == second
    assert json.loads(first)["critical_path"] == ["a", "b"]
