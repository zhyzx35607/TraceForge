import json
from pathlib import Path

from fastapi.testclient import TestClient

from traceforge.api import create_app
from traceforge.config import Settings

FIXTURE = Path(__file__).parents[1] / "examples" / "traces" / "repro-case-demo.json"


def test_imported_http_trace_creates_runnable_case_formats(tmp_path):
    app = create_app(Settings(data_dir=tmp_path, allowed_roots=[tmp_path]), start_workers=False)
    with TestClient(app) as client:
        imported = client.post("/api/traces/import", content=FIXTURE.read_bytes())
        assert imported.status_code == 201

        response = client.post(
            "/api/traces/eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee/spans/aaaaaaaaaaaaaaaa/repro-case"
        )
        assert response.status_code == 200
        case = response.json()
        assert (case["method"], case["url"], case["expected_status"]) == (
            "GET", "http://127.0.0.1:8710/api/health", 200
        )
        assert case["query"] == [{"name": "source", "value": "trace_fixture"}]
        assert case["headers"]["accept"] == "application/json"
        assert case["response_headers"]["content-type"] == "application/json"
        assert case["request_duration_ms"] == 12
        assert case["trace_url"] == "/api/traces/eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee"
        assert "curl --request GET" in case["formats"]["curl"]
        assert "urlopen(request" in case["formats"]["python"]
        assert json.loads(case["formats"]["json"])["expected_status"] == 200

        server_case = client.post(
            "/api/traces/eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee/spans/bbbbbbbbbbbbbbbb/repro-case"
        ).json()
        assert (server_case["method"], server_case["expected_status"]) == ("GET", 200)
        assert server_case["response_headers"]["content-type"] == "application/json"
        assert server_case["request_duration_ms"] == 12


def test_import_redacts_sensitive_fields_before_trace_is_persisted(tmp_path):
    payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
    span = payload["resourceSpans"][0]["scopeSpans"][0]["spans"][0]
    span["attributes"][1]["value"]["stringValue"] += "&token=local-test-value"
    span["attributes"].extend([
        {"key": "http.request.header.authorization", "value": {"stringValue": "Bearer local-test-value"}},
        {"key": "http.request.body", "value": {"stringValue": '{"password":"local-test-value"}'}},
    ])
    app = create_app(Settings(data_dir=tmp_path, allowed_roots=[tmp_path]), start_workers=False)
    with TestClient(app) as client:
        imported = client.post("/api/traces/import", json=payload)
        assert imported.status_code == 201
        case = client.post(
            "/api/traces/eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee/spans/aaaaaaaaaaaaaaaa/repro-case"
        ).json()

    persisted = json.dumps(app.state.store.trace_details("e" * 32), sort_keys=True)
    assert "local-test-value" not in persisted
    assert case["headers"]["authorization"] == "Bearer ${API_TOKEN}"
    assert case["query"][-1] == {"name": "token", "value": "${TOKEN}"}
    assert case["body"] == '{"password":"${PASSWORD}"}'
    assert "--url-query" in case["formats"]["curl"]
    assert "--data-raw" in case["formats"]["curl"]
