import copy
import json
from pathlib import Path

from fastapi.testclient import TestClient

from traceforge.api import create_app
from traceforge.config import Settings
from traceforge.trace_sharing import render_trace_report

FIXTURE = Path(__file__).parents[1] / "examples" / "traces" / "investigation-sample.json"
TRACE_ID = "a" * 32


def _fixture_with_request_data():
    payload = copy.deepcopy(json.loads(FIXTURE.read_text(encoding="utf-8")))
    spans = payload["resourceSpans"][0]["scopeSpans"][0]["spans"]
    attributes = spans[0]["attributes"]
    attributes.extend([
        {"key": "http.request.method", "value": {"stringValue": "POST"}},
        {"key": "url.full", "value": {"stringValue": "https://share-test-user:share-test-password@shop.example/orders?token=share-test-query"}},
        {"key": "http.request.header.authorization", "value": {"stringValue": "Bearer share-test-token"}},
        {"key": "http.request.header.cookie", "value": {"stringValue": "session=share-test-cookie"}},
        {"key": "http.request.body", "value": {"stringValue": "share-test-body"}},
        {"key": "user_agent.original", "value": {"stringValue": "share-test-agent"}},
        {"key": "client.address", "value": {"stringValue": "192.0.2.45"}},
    ])
    return payload


def test_trace_report_preview_hides_selected_fields_and_preserves_trace_context(tmp_path, monkeypatch):
    monkeypatch.setattr("traceforge.api.docker_available", lambda: False)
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
        assert "Bearer [REDACTED]" in preview.text
        assert "share-test-token" not in preview.text
        assert "${COOKIE}" in preview.text
        assert "share-test-cookie" not in preview.text
        assert "${TOKEN}" in preview.text
        assert "192.0.2.45" in preview.text
        assert "share-test-body" in preview.text
        assert "share-test-agent" in preview.text
        assert "shop.example/orders" in preview.text
        assert "share-test-user" not in preview.text
        assert "share-test-password" not in preview.text

        hidden = client.get(
            f"/api/traces/{TRACE_ID}/share-report",
            params={"hidden_fields": "authorization"},
        )
        assert hidden.status_code == 200
        assert "授权头已隐藏" in hidden.text
        assert "${COOKIE}" in hidden.text
        assert "share-test-cookie" not in hidden.text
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


def test_report_redacts_credentials_and_hidden_queries_in_span_names_and_errors():
    span = {
        "name": "GET https://span-user:span-password@shop.example/orders?token=span-query-secret",
        "span_id": "span-1",
        "start_time_unix_nano": 1_000_000_000,
        "end_time_unix_nano": 1_001_000_000,
        "error": True,
        "error_message": (
            "upstream failed: https://error-user:error-password@shop.example/orders?token=error-secret."
        ),
        "attributes": {
            "http.request.headers": {
                "Authorization": "Bearer direct-auth-secret",
                "Cookie": "session=direct-cookie-secret",
            },
        },
    }

    report = render_trace_report("a" * 32, [span], hidden_fields=("query",))

    for secret in (
        "span-user", "span-password", "span-query-secret",
        "error-user", "error-password", "error-secret",
        "direct-auth-secret", "direct-cookie-secret",
    ):
        assert secret not in report
    assert "GET https://shop.example/orders" in report
    assert "upstream failed: https://shop.example/orders." in report
    assert "Bearer [REDACTED]" in report
    assert "${COOKIE}" in report


def test_trace_report_applies_hidden_fields_to_persisted_span_notes(tmp_path):
    app = create_app(Settings(data_dir=tmp_path, allowed_roots=[tmp_path]), start_workers=False)
    notes_url = f"/api/traces/{TRACE_ID}/spans/{'2' * 16}/notes"
    body = (
        "排查记录：https://shop.example/orders?customer=note-query-private\n"
        "client.address=203.0.113.9\n"
        "User-Agent: note-agent-private"
    )

    with TestClient(app) as client:
        imported = client.post("/api/traces/import", json=_fixture_with_request_data())
        assert imported.status_code == 201
        created = client.post(notes_url, json={"body": body})
        assert created.status_code == 201
        assert created.json()["body"] == body

        preview = client.get(f"/api/traces/{TRACE_ID}/share-report", params={"hidden_fields": ""})
        assert preview.status_code == 200
        for value in ("note-query-private", "203.0.113.9", "note-agent-private"):
            assert value in preview.text

        hidden = client.get(
            f"/api/traces/{TRACE_ID}/share-report",
            params={"hidden_fields": "query,client_address,user_agent"},
        )
        assert hidden.status_code == 200
        assert "排查记录：https://shop.example/orders" in hidden.text
        for value in ("note-query-private", "203.0.113.9", "note-agent-private"):
            assert value not in hidden.text

        assert client.get(notes_url).json()["notes"][0]["body"] == body


def test_report_applies_hidden_field_options_to_error_summaries():
    span = {
        "name": "GET /checkout",
        "span_id": "span-1",
        "start_time_unix_nano": 1_000_000_000,
        "end_time_unix_nano": 1_001_000_000,
        "error": True,
        "error_message": (
            "Authorization: Bearer error-auth-secret; "
            "Cookie: session=error-cookie-secret; "
            "client.address=203.0.113.9"
        ),
        "attributes": {},
    }

    report = render_trace_report(
        "a" * 32,
        [span],
        hidden_fields=("authorization", "cookies", "client_address"),
    )

    for secret in ("error-auth-secret", "error-cookie-secret", "203.0.113.9"):
        assert secret not in report
    # The timeline and aggregate error summary both render the same message.
    assert report.count("[已隐藏]") == 6

