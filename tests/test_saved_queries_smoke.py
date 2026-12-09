import csv
from io import StringIO

from fastapi.testclient import TestClient

from traceforge.api import create_app
from traceforge.config import Settings


def _attribute(key, value):
    return {"key": key, "value": {"stringValue": value}}


def _span(trace_id, span_id, name, start, status=1):
    return {
        "traceId": trace_id,
        "spanId": span_id,
        "name": name,
        "kind": 2,
        "startTimeUnixNano": str(start),
        "endTimeUnixNano": str(start + 10_000_000),
        "status": {"code": status},
        "attributes": [],
    }


def _otlp_payload():
    traces = [
        ("a" * 32, "0000000000000001", "checkout", "GET /checkout", 1_700_000_000_000_000_000, 1),
        ("b" * 32, "0000000000000002", "checkout", "POST /checkout", 1_700_000_001_000_000_000, 2),
        ("c" * 32, "0000000000000003", "catalog", "GET /items", 1_700_000_002_000_000_000, 1),
    ]
    return {
        "resourceSpans": [
            {
                "resource": {"attributes": [_attribute("service.name", service)]},
                "scopeSpans": [{"spans": [_span(trace_id, span_id, name, start, status)]}],
            }
            for trace_id, span_id, service, name, start, status in traces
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

        filters = {
            "search": "checkout",
            "service": "checkout",
            "status": "error",
            "from": "2023-11-14T22:13:21Z",
            "until": "2023-11-14T22:13:21Z",
        }
        initial_response = client.get(
            "/api/traces/search",
            params={"search": "checkout", "service": "checkout", "status": "error", "after": 1_700_000_001, "before": 1_700_000_001},
        )
        assert initial_response.status_code == 200
        initial = initial_response.json()
        expected_ids = {"b" * 32}
        assert initial["total"] == 1
        assert {trace["trace_id"] for trace in initial["traces"]} == expected_ids
        service_only = client.get("/api/traces/search", params={"service": "catalog"})
        assert service_only.status_code == 200
        assert {trace["trace_id"] for trace in service_only.json()["traces"]} == {"c" * 32}

        saved_response = client.post(
            "/api/saved-queries",
            headers=headers,
            json={"name": "Checkout traffic", "filters": filters},
        )
        assert saved_response.status_code == 201
        saved = saved_response.json()
        assert saved["filters"] == filters
        assert saved["result_count"] == 1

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

        reapplied = client.get(f"/api/saved-queries/{saved['id']}/apply", headers=headers)
        assert reapplied.status_code == 200
        assert reapplied.json()["total"] == saved["result_count"] == 1
        assert {trace["trace_id"] for trace in reapplied.json()["traces"]} == expected_ids

        exported = client.get(f"/api/saved-queries/{saved['id']}/export", headers=headers)
        assert exported.status_code == 200
        rows = list(csv.DictReader(StringIO(exported.text)))
        assert [row["trace_id"] for row in rows] == ["b" * 32]
        assert "text/csv" in exported.headers["content-type"]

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
