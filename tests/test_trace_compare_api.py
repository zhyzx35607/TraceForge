import copy
import json
from pathlib import Path

from fastapi.testclient import TestClient

from traceforge.api import create_app
from traceforge.config import Settings

FIXTURE = Path(__file__).parents[1] / "examples" / "traces" / "investigation-sample.json"
COMPARISON_FIXTURE = Path(__file__).parents[1] / "examples" / "traces" / "slow-fast-db-comparison.json"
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
    current_payload["resourceSpans"][0]["resource"]["attributes"].append({
        "key": "service.version", "value": {"stringValue": "2.4.0"},
    })
    current_sql["endTimeUnixNano"] = "1700000000300000000"
    current_sql["status"] = {"code": 1}
    for span in current_spans:
        span["traceId"] = CURRENT_ID
    current_spans[0]["endTimeUnixNano"] = "1700000000300000000"
    current_spans.pop()  # one real span disappears between the imported runs

    app = create_app(Settings(data_dir=tmp_path, allowed_roots=[tmp_path]), start_workers=False)
    with TestClient(app) as client:
        assert client.post("/api/traces/import", json=baseline_payload).status_code == 201
        assert client.post("/api/traces/import", json=current_payload).status_code == 201

        candidates = client.get("/api/traces/search", params={"search": "CHECKOUT"})
        assert candidates.status_code == 200
        assert {row["trace_id"] for row in candidates.json()["traces"]} == {BASELINE_ID, CURRENT_ID}
        selected = client.get("/api/traces/search", params={"search": CURRENT_ID.upper()}).json()
        assert selected["total"] == 1 and selected["traces"][0]["trace_id"] == CURRENT_ID
        assert client.get("/api/traces/search", params={
            "search": "checkout", "after": 1700000001,
        }).json()["total"] == 0

        assert client.post("/api/traces/compare", json={
            "baseline_trace_id": BASELINE_ID,
            "current_trace_id": BASELINE_ID.upper(),
        }).status_code == 422
        assert client.post("/api/traces/compare", json={
            "baseline_trace_id": BASELINE_ID,
            "current_trace_id": "c" * 32,
        }).status_code == 404
        comparison = client.post("/api/traces/compare", json={
            "baseline_trace_id": BASELINE_ID,
            "current_trace_id": CURRENT_ID.upper(),
        })
        assert comparison.status_code == 200, comparison.text
        report = comparison.json()

        assert (report["baseline"]["duration_ms"], report["current"]["duration_ms"]) == (250, 300)
        assert (report["duration_delta_ms"], report["duration_delta_pct"]) == (50, 20.0)
        sql_delta = next(row for row in report["span_deltas"] if row["name"] == "SELECT orders")
        assert sql_delta["delta_ms"] == 60
        assert sql_delta["error_changed"] is True
        missing_query = next(row for row in report["span_deltas"] if row["name"] == "orders query")
        assert (missing_query["match_kind"], missing_query["baseline"] is not None,
                missing_query["current"]) == ("missing", True, None)
        exported = client.get("/api/traces/compare/report", params={
            "baseline_trace_id": BASELINE_ID,
            "current_trace_id": CURRENT_ID,
        })
        assert exported.status_code == 200
        assert exported.headers["content-type"].startswith("text/html")
        assert 'attachment; filename="trace-comparison-aaaaaaaa-bbbbbbbb.html"' == exported.headers[
            "content-disposition"
        ]
        assert all(value in exported.text for value in (
            BASELINE_ID, CURRENT_ID, "250.000 ms", "300.000 ms", "+50.000 ms", "消失步骤",
        ))
        assert next(row for row in sql_delta["attribute_deltas"] if row["key"] == "peer.service") == {
            "key": "peer.service", "baseline": "orders-db-v1", "current": "orders-db-v2",
            "baseline_present": True, "current_present": True, "scope": "span",
        }
        assert next(row for row in sql_delta["attribute_deltas"] if row["key"] == "service.version") == {
            "key": "service.version", "baseline": None, "current": "2.4.0",
            "baseline_present": False, "current_present": True, "scope": "resource",
        }

        baseline_target = sql_delta["baseline"]
        current_target = sql_delta["current"]
        references = []
        for trace_id, target in ((BASELINE_ID, baseline_target), (CURRENT_ID, current_target)):
            timeline = client.get(f"/api/traces/{trace_id}")
            assert timeline.status_code == 200
            assert target["span_id"] in {span["span_id"] for span in timeline.json()["spans"]}
            references.append({"trace_id": trace_id, "span_id": target["span_id"]})

        investigation = client.post("/api/investigations", json={
            "title": "发布前后订单查询耗时差异", "span_ids": references,
        })
        assert investigation.status_code == 201, investigation.text
        restored = client.get(f"/api/investigations/{investigation.json()['id']}").json()
        assert {(span["trace_id"], span["span_id"]) for span in restored["spans"]} == {
            (ref["trace_id"], ref["span_id"]) for ref in references
        }


def test_slow_fast_fixture_reports_exact_approximate_and_added_calls(tmp_path):
    payload = json.loads(COMPARISON_FIXTURE.read_text(encoding="utf-8"))
    app = create_app(Settings(data_dir=tmp_path, allowed_roots=[tmp_path]), start_workers=False)
    with TestClient(app) as client:
        imported = client.post("/api/traces/import", json=payload)
        assert imported.status_code == 201 and imported.json()["accepted"] == 11

        candidates = client.get("/api/traces/search", params={"search": "订单数据库"}).json()
        assert {row["trace_id"] for row in candidates["traces"]} == {BASELINE_ID, CURRENT_ID}
        response = client.post("/api/traces/compare", json={
            "baseline_trace_id": BASELINE_ID,
            "current_trace_id": CURRENT_ID,
        })
        assert response.status_code == 200, response.text
        report = response.json()

        assert (report["baseline"]["duration_ms"], report["current"]["duration_ms"]) == (80, 150)
        assert (report["duration_delta_ms"], report["duration_delta_pct"]) == (70, 87.5)
        service_calls = {row["service"]: (row["baseline_calls"], row["current_calls"])
                         for row in report["service_deltas"]}
        assert service_calls["订单数据库"] == (1, 1)
        assert service_calls["购物车缓存"] == (1, 2)
        database = next(row for row in report["span_deltas"] if row["name"] == "查询订单")
        assert (database["match_kind"], database["delta_ms"]) == ("exact", 60)
        redis_rows = [row for row in report["span_deltas"] if row["name"] == "读取购物车"]
        assert [(row["match_kind"], row["baseline"] is not None, row["current"] is not None)
                for row in redis_rows] == [("exact", True, True), ("added", False, True)]
        inventory = next(row for row in report["span_deltas"] if row["name"] == "GET /库存")
        assert inventory["match_kind"] == "approximate"
        assert next(row for row in report["span_deltas"] if row["name"] == "POST /授权")["match_kind"] == "added"

        for row in (database, redis_rows[0], inventory):
            for side in ("baseline", "current"):
                target = row[side]
                timeline = client.get(f"/api/traces/{target['trace_id']}").json()
                assert target["span_id"] in {span["span_id"] for span in timeline["spans"]}
