import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from traceforge.api import create_app
from traceforge.config import Settings

FIXTURE = Path(__file__).parent / "fixtures" / "repro_cases" / "checkout-failure.json"
TRACE_ID = "a" * 32
CLIENT_SPAN = "1" * 16
SERVER_SPAN = "2" * 16


@pytest.fixture
def client(tmp_path):
    app = create_app(Settings(data_dir=tmp_path / "data"), start_workers=False)
    with TestClient(app) as test_client:
        yield test_client


def test_imported_http_trace_creates_redacted_repro_from_client_and_server_spans(client):
    imported = client.post("/api/traces/import", json=json.loads(FIXTURE.read_text(encoding="utf-8")))
    assert imported.status_code == 201
    assert imported.json()["accepted"] == 2

    client_case = client.post(f"/api/traces/{TRACE_ID}/spans/{CLIENT_SPAN}/repro-case").json()
    assert client_case["method"] == "POST"
    assert client_case["url"] == "http://127.0.0.1:18765/demo/orders/42?expand=items&api_key=${API_KEY}"
    assert client_case["headers"] == {
        "authorization": "${AUTHORIZATION}",
        "content-type": "application/json",
        "x-request-id": "checkout-demo-0007",
    }
    assert client_case["body"] == '{"order_id":"ord-42","items":["book"],"simulate_failure":true}'
    assert client_case["expected_status"] == 409
    assert client_case["response_headers"] == {
        "content-type": "application/json",
        "x-error-code": "inventory_conflict",
    }
    assert client_case["duration_ms"] == 47
    assert client_case["trace_url"] == f"/?view=service_map&trace_id={TRACE_ID}#trace-{TRACE_ID}"

    server_case = client.post(f"/api/traces/{TRACE_ID}/spans/{SERVER_SPAN}/repro-case").json()
    assert server_case["span_id"] == SERVER_SPAN
    assert server_case["method"] == "POST"
    assert server_case["expected_status"] == 409
    assert server_case["body"] == client_case["body"]

    trace = client.get(f"/api/traces/{TRACE_ID}").json()
    assert all("http_attributes" not in span for span in trace["spans"])
    assert "demo-placeholder" not in json.dumps(trace)
    investigation = client.post("/api/investigations", json={
        "title": "Review checkout request", "span_ids": [{"trace_id": TRACE_ID, "span_id": CLIENT_SPAN}],
    })
    assert investigation.status_code == 201
    assert "http_attributes" not in json.dumps(investigation.json())
    assert "demo-placeholder" not in json.dumps(investigation.json())


def test_repro_case_rejects_bad_ids_and_unknown_spans(client):
    assert client.post("/api/traces/nope/spans/nope/repro-case").status_code == 422
    assert client.post(f"/api/traces/{TRACE_ID}/spans/{CLIENT_SPAN}/repro-case").status_code == 404
