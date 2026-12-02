import json
import subprocess
import sys
from io import StringIO

import pytest

from traceforge.span_join import JoinConfig, Span, ingest_jsonl, join_spans


def _span(span_id, service, start, end, parent=None):
    return Span("trace-1", span_id, service, start, end, parent)


def test_reordered_multiservice_join_has_stable_causal_order_and_diagnostics(tmp_path):
    rows = [
        {"trace_id": "t", "span_id": "child", "service": "payments", "start_time": 0.8,
         "end_time": 1.1, "parent_span_id": "root"},
        {"trace_id": "t", "span_id": "orphan", "service": "worker", "start_time": 2,
         "end_time": 2.1, "parent_span_id": "absent"},
        {"trace_id": "t", "span_id": "root", "service": "gateway", "start_time": 0,
         "end_time": 1},
        {"trace_id": "t", "span_id": "child", "service": "payments", "start_time": 0.8,
         "end_time": 1.1, "parent_span_id": "root"},
        {"trace_id": "t", "span_id": "skew", "service": "inventory", "start_time": 0.7,
         "end_time": 0.9, "parent_span_id": "root"},
    ]
    outputs = []
    for number, ordered in enumerate((rows, list(reversed(rows)))):
        path = tmp_path / f"{number}.jsonl"
        path.write_text("".join(json.dumps(row) + "\n" for row in ordered), encoding="utf-8")
        output = subprocess.check_output([sys.executable, "-m", "traceforge.span_join", str(path)])
        outputs.append(json.loads(output))
    assert outputs[0] == outputs[1]
    trace = outputs[0]["traces"][0]
    ordered_ids = [span["span_id"] for span in trace["spans"]]
    assert ordered_ids[0] == "root"
    assert ordered_ids.index("root") < ordered_ids.index("child")
    assert {item["code"] for item in outputs[0]["diagnostics"]} == {
        "missing_parent", "duplicate_span", "cross_stream_time_inconsistency"
    }


def test_span_validation_and_tolerance_boundary():
    with pytest.raises(ValueError, match="finite number"):
        Span.from_dict({"trace_id": "t", "span_id": "s", "service": "api",
                        "start_time": True, "end_time": 1})
    parent = _span("p", "api", 0, 1)
    within = _span("c", "db", 0.95, 1.2, "p")
    beyond = _span("d", "db", 0.949, 1.2, "p")
    result = join_spans([beyond, parent, within], config=JoinConfig(clock_skew_tolerance=0.05))
    skew = [item for item in result["diagnostics"] if item["code"] == "cross_stream_time_inconsistency"]
    assert [item["span_id"] for item in skew] == ["d"]


def test_jsonl_invalid_records_are_diagnosed():
    result = ingest_jsonl(StringIO('{"trace_id":"t"}\nnope\n'))
    assert result["traces"] == []
    assert [item["code"] for item in result["diagnostics"]] == ["invalid_span", "invalid_span"]
