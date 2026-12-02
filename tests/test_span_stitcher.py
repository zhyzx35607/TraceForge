import json
import subprocess
import sys
from io import StringIO

from traceforge.span_stitcher import SpanIndex, StitchLimits, ingest_jsonl


def test_out_of_order_parent_join_and_permuted_cli_graphs(tmp_path):
    spans = [
        {"trace_id": "t", "span_id": "child", "parent_span_id": "root", "start": 2, "end": 3},
        {"trace_id": "t", "span_id": "root", "start": 1, "end": 4},
        {"trace_id": "t", "span_id": "leaf", "parent_span_id": "child", "start": 3, "end": 5},
    ]
    outputs = []
    for number, rows in enumerate((spans, list(reversed(spans)))):
        source = tmp_path / f"{number}.jsonl"
        source.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
        output = subprocess.check_output([sys.executable, "-m", "traceforge.span_stitcher", str(source)])
        trace = json.loads(output.splitlines()[0])
        outputs.append([(item["span_id"], item["parent_span_id"], item["children"]) for item in trace["spans"]])
        assert trace["roots"] == ["root"]
        assert trace["diagnostics"] == []
    assert outputs[0] == outputs[1]


def test_conflicts_orphans_cycles_invalid_times_and_capacity_are_deterministic():
    limits = StitchLimits(expiry_seconds=10, max_traces=1)
    index = SpanIndex(limits)
    index.add({"trace_id": "a", "span_id": "orphan", "parent_id": "missing", "start": 0, "end": 1})
    index.add({"trace_id": "a", "span_id": "orphan", "parent_id": "other", "start": 0, "end": 1})
    index.add({"trace_id": "a", "span_id": "x", "parent_id": "y", "start": 0, "end": 1})
    index.add({"trace_id": "a", "span_id": "y", "parent_id": "x", "start": 0, "end": 1})
    evicted = index.add({"trace_id": "b", "span_id": "bad", "start": 2, "end": 1})
    assert evicted[0]["trace_id"] == "a"
    assert evicted[0]["eviction"]["reason"] == "capacity"
    codes = {item["code"] for item in evicted[0]["diagnostics"]}
    assert {"orphan_span", "cycle", "incomplete_trace_roots"} <= codes
    assert {item["code"] for item in index.diagnostics} == {"duplicate_span_id"}
    expired = index.expire(13)
    assert expired[0]["trace_id"] == "b"
    assert expired[0]["eviction"]["reason"] == "expired"


def test_jsonl_records_bad_lines_and_invalid_timestamp():
    result = ingest_jsonl(StringIO('{"trace_id":"t","span_id":"s","start":"bad","end":2}\nnope\n'))
    assert result["traces"][0]["diagnostics"][0]["code"] == "invalid_timestamp_interval"
    assert {item["code"] for item in result["diagnostics"]} == {"invalid_timestamp", "malformed_jsonl"}
