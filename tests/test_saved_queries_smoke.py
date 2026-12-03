from fastapi.testclient import TestClient

from traceforge.api import create_app
from traceforge.config import Settings


def _attribute(key, value):
    return {"key": key, "value": {"stringValue": value}}


def _span(trace_id, span_id, name, start):
    return {
        "traceId": trace_id,
        "spanId": span_id,
        "name": name,
        "kind": 2,
        "startTimeUnixNano": str(start),
        "endTimeUnixNano": str(start + 10_000_000),
        "status": {"code": 1},
        "attributes": [],
    }


def _otlp_payload():
    traces = [
        ("a" * 32, "0000000000000001", "checkout", "GET /checkout", 1_700_000_000_000_000_000),
        ("b" * 32, "0000000000000002", "checkout", "POST /checkout", 1_700_000_001_000_000_000),
        ("c" * 32, "0000000000000003", "catalog", "GET /items", 1_700_000_002_000_000_000),
    ]
    return {
        "resourceSpans": [
            {
                "resource": {"attributes": [_attribute("service.name", service)]},
                "scopeSpans": [{"spans": [_span(trace_id, span_id, name, start)]}],
            }
            for trace_id, span_id, service, name, start in traces
        ]
    }


def test_saved_trace_query_reopens_imported_results(tmp_path, monkeypatch):
    monkeypatch.setattr("traceforge.api.docker_available", lambda: False)
    app = create_app(Settings(data_dir=tmp_path, allowed_roots=[tmp_path]), start_workers=False)
    owner = "1" * 32
    other_owner = "2" * 32
    headers = {"X-TraceForge-User": owner}
    with TestClient(app) as client:
        imported = client.post("/api/traces/import", json=_otlp_payload())
        assert imported.status_code == 201
        assert imported.json()["accepted"] == 3

        filters = {"search": "checkout"}
        initial = client.get("/api/traces/search", params={"search": "checkout"}).json()
        expected_ids = {"a" * 32, "b" * 32}
        assert initial["total"] == 2
        assert {trace["trace_id"] for trace in initial["traces"]} == expected_ids

        saved_response = client.post(
            "/api/saved-queries",
            headers=headers,
            json={"name": "Checkout traffic", "filters": filters},
        )
        assert saved_response.status_code == 201
        saved = saved_response.json()
        assert saved["filters"] == {"search": "checkout"}
        assert saved["result_count"] == 2

        listed = client.get("/api/saved-queries", headers=headers).json()
        saved_queries = listed["queries"] if isinstance(listed, dict) else listed
        assert len(saved_queries) == 1
        assert saved_queries[0]["id"] == saved["id"]
        restarted = create_app(Settings(data_dir=tmp_path, allowed_roots=[tmp_path]), start_workers=False)
        with TestClient(restarted) as reopened_client:
            persisted = reopened_client.get("/api/saved-queries", headers=headers).json()
            assert persisted[0]["id"] == saved["id"]
        assert client.get(
            "/api/saved-queries", headers={"X-TraceForge-User": other_owner}
        ).json() == []

        restored_filters = saved_queries[0]["filters"]
        reopened = client.get(
            "/api/traces/search",
            params={key: value for key, value in restored_filters.items() if value},
        ).json()
        assert reopened["total"] == saved["result_count"] == 2
        assert {trace["trace_id"] for trace in reopened["traces"]} == expected_ids

        renamed = client.patch(
            f"/api/saved-queries/{saved['id']}",
            headers=headers,
            json={"name": "Checkout requests"},
        )
        assert renamed.status_code == 200
        assert renamed.json()["name"] == "Checkout requests"
        removed = client.delete(f"/api/saved-queries/{saved['id']}", headers=headers)
        assert removed.status_code in {200, 204}
        final_list = client.get("/api/saved-queries", headers=headers).json()
        assert final_list == [] or final_list == {"queries": []}
