import copy
import json
from pathlib import Path

from fastapi.testclient import TestClient

from traceforge.api import create_app
from traceforge.config import Settings

FIXTURE = Path(__file__).parents[1] / "examples" / "traces" / "investigation-sample.json"
TRACE_ID = "a" * 32


def _fixture_with_request_data():
    payload = copy.deepcopy(json.loads(FIXTURE.read_text(encoding="utf-8")))
    attributes = payload["resourceSpans"][0]["scopeSpans"][0]["spans"][0]["attributes"]
    attributes.extend([
        {"key": "http.request.method", "value": {"stringValue": "POST"}},
        {"key": "url.full", "value": {"stringValue": "https://shop.example/orders?token=share-test-query"}},
        {"key": "http.request.header.authorization", "value": {"stringValue": "Bearer share-test-token"}},
        {"key": "http.request.header.cookie", "value": {"stringValue": "session=share-test-cookie"}},
        {"key": "http.request.body", "value": {"stringValue": "share-test-body"}},
        {"key": "user_agent.original", "value": {"stringValue": "share-test-agent"}},
        {"key": "client.address", "value": {"stringValue": "192.0.2.45"}},
    ])
    return payload


def test_trace_report_preview_hides_selected_fields_and_preserves_trace_context(tmp_path):
    app = create_app(Settings(data_dir=tmp_path, allowed_roots=[tmp_path]), start_workers=False)
    with TestClient(app) as client:
        imported = client.post("/api/traces/import", json=_fixture_with_request_data())
        assert imported.status_code == 201
        assert imported.json()["accepted"] == 3

        details = client.get(f"/api/traces/{TRACE_ID}")
        assert details.status_code == 200
        assert len(details.json()["spans"]) == 3

        preview = client.get(f"/api/traces/{TRACE_ID}/share-report", params={"hidden_fields": ""})
        assert preview.status_code == 200
        assert preview.headers["content-type"].startswith("text/html")
        assert preview.headers["cache-control"] == "no-store"
        assert "Content-Security-Policy" in preview.headers
        assert "<!doctype html>" in preview.text.casefold()
        assert "时间线" in preview.text
        assert "请求信息" in preview.text
        assert "错误摘要" in preview.text
        assert "POST /checkout" in preview.text
        assert "SELECT orders" in preview.text
        assert "database timeout" in preview.text
        assert "Bearer share-test-token" in preview.text
        assert "share-test-cookie" in preview.text
        assert "share-test-query" in preview.text
        assert "192.0.2.45" in preview.text
        assert "share-test-body" in preview.text
        assert "share-test-agent" in preview.text

        hidden = client.get(
            f"/api/traces/{TRACE_ID}/share-report",
            params={"hidden_fields": "authorization"},
        )
        assert hidden.status_code == 200
        assert "Bearer share-test-token" not in hidden.text
        assert "share-test-cookie" in hidden.text
        assert "share-test-body" in hidden.text

        all_hidden = client.get(
            f"/api/traces/{TRACE_ID}/share-report",
            params={"hidden_fields": "authorization,cookies,query,client_address,request_body,user_agent"},
        )
        assert all_hidden.status_code == 200
        for secret in (
            "share-test-token", "share-test-cookie", "share-test-query", "192.0.2.45",
            "share-test-body", "share-test-agent",
        ):
            assert secret not in all_hidden.text

        invalid = client.get(
            f"/api/traces/{TRACE_ID}/share-report",
            params={"hidden_fields": "unknown_field"},
        )
        assert invalid.status_code == 422

