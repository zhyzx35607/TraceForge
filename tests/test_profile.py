import io
import json
import tracemalloc
from pathlib import Path

import pytest

from traceforge.profile import Span, TraceFormatError, analyze, ingest, iter_events, report


def test_checked_in_trace_critical_path_self_time_and_cli(capsys):
    fixture = Path(__file__).parents[1] / "examples/traces/agent-workflow.json"
    result = report(fixture)
    assert result["critical_path_duration_us"] == 220
    assert result["critical_path"] == ["root", "plan", "model"]
    assert result["self_time_us"] == {"agent": 5.0, "gateway": 30.0, "llm": 50.0, "tools": 15.0}
    from traceforge.__main__ import main

    assert main(["profile", str(fixture), "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["critical_path_duration_us"] == 220


def test_generated_large_trace_reader_is_incremental_and_correlates(tmp_path):
    path = tmp_path / "large.json"
    count = 60_000
    with path.open("w", encoding="utf-8") as stream:
        stream.write('{"traceEvents":[')
        for index in range(count):
            if index:
                stream.write(",")
            stream.write(json.dumps({"ph": "X", "name": "work", "cat": "worker", "ts": index,
                                    "dur": 1, "args": {"trace_id": "large", "span_id": str(index)}}))
        stream.write("]}")
    assert path.stat().st_size > 5_000_000
    tracemalloc.start()
    read_count = sum(1 for _ in iter_events(path))
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert read_count == count
    assert peak < 2_000_000

    correlated = tmp_path / "correlation.json"
    correlated.write_text('{"traceEvents":['
                          '{"ph":"B","ts":2,"name":"parent","args":{"trace_id":"t","span_id":"p"}},'
                          '{"ph":"B","ts":3,"name":"child","args":{"trace_id":"t","span_id":"c","parent_span_id":"p"}},'
                          '{"ph":"E","ts":8,"args":{"trace_id":"t","span_id":"c"}},'
                          '{"ph":"E","ts":12,"args":{"trace_id":"t","span_id":"p"}}]}', encoding="utf-8")
    spans, diagnostics = ingest(correlated)
    assert not diagnostics
    result = analyze(spans)
    assert result["critical_path_duration_us"] == 15
    assert result["critical_path"] == ["p", "c"]
    assert result["self_time_us"] == {"parent": 5.0, "child": 5.0}
    chrome_spans, chrome_diagnostics = ingest(io.StringIO(
        '{"traceEvents":[{"ph":"B","pid":7,"tid":9,"ts":1,"name":"sync"},'
        '{"ph":"E","pid":7,"tid":9,"ts":4,"name":"sync"}]}'))
    assert not chrome_diagnostics
    assert chrome_spans[0].duration_us == 3


def test_invalid_timestamp_and_cycle_diagnostics():
    with pytest.raises(TraceFormatError, match="finite number"):
        ingest(io.StringIO('{"traceEvents":[{"ph":"X","ts":NaN,"dur":1}]}'))
    spans = [
        Span("t", "a", "b", "a", "x", 0, 2),
        Span("t", "b", "a", "b", "y", 0, 3),
    ]
    assert any("cycle detected" in item for item in analyze(spans)["diagnostics"])
