import copy
import json
from pathlib import Path

from fastapi.testclient import TestClient

from traceforge.api import create_app
from traceforge.config import Settings

FIXTURE = Path(__file__).parents[1] / "examples" / "traces" / "investigation-sample.json"
BASELINE_ID = "a" * 32
CURRENT_ID = "b" * 32


def test_imported_fixture_pair_compares_spans_and_keeps_timeline_targets(tmp_path):
    baseline_payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
    current_payload = copy.deepcopy(baseline_payload)
    baseline_spans = baseline_payload["resourceSpans"][0]["scopeSpans"][0]["spans"]
    current_spans = current_payload["resourceSpans"][0]["scopeSpans"][0]["spans"]

    baseline_sql = baseline_spans[1]
    current_sql = current_spans[1]
    baseline_sql["attributes"][0]["value"]["stringValue"] = "orders-db-v1"
    current_sql["traceId"] = CURRENT_ID
    current_sql["attributes"][0]["value"]["stringValue"] = "orders-db-v2"
    current_sql["endTimeUnixNano"] = "1700000000300000000"
    current_sql["status"] = {"code": 1}
    for span in current_spans:
        span["traceId"] = CURRENT_ID
    current_spans[0]["endTimeUnixNano"] = "1700000000300000000"

    app = create_app(Settings(data_dir=tmp_path, allowed_roots=[tmp_path]), start_workers=False)
    with TestClient(app) as client:
        assert client.post("/api/traces/import", json=baseline_payload).status_code == 201
        assert client.post("/api/traces/import", json=current_payload).status_code == 201

        comparison = client.post("/api/traces/compare", json={
            "baseline_trace_id": BASELINE_ID,
            "current_trace_id": CURRENT_ID,
        })
        assert comparison.status_code == 200, comparison.text
        report = comparison.json()

        assert (report["baseline"]["duration_ms"], report["current"]["duration_ms"]) == (250, 300)
        sql_delta = next(row for row in report["span_deltas"] if row["name"] == "SELECT orders")
        assert sql_delta["delta_ms"] == 60
        assert sql_delta["error_changed"] is True
        assert sql_delta["attribute_deltas"] == [{
            "key": "peer.service", "baseline": "orders-db-v1", "current": "orders-db-v2",
        }]

        baseline_target = sql_delta["baseline"]
        current_target = sql_delta["current"]
        for trace_id, target in ((BASELINE_ID, baseline_target), (CURRENT_ID, current_target)):
            timeline = client.get(f"/api/traces/{trace_id}")
            assert timeline.status_code == 200
            assert target["span_id"] in {span["span_id"] for span in timeline.json()["spans"]}
