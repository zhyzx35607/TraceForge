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
    span["name"] += "&token=local-name-token&session=local-name-session"
    span["attributes"][1]["value"]["stringValue"] += (
        "&token=local-test-value&session=local-session-value&jwt=local-jwt-value"
    )
    span["attributes"].extend([
        {"key": "http.request.header.authorization", "value": {"stringValue": "Bearer local-test-value"}},
        {"key": "http.request.header.x-session-id", "value": {"stringValue": "local-session-value"}},
        {"key": "http.response.header.x-jwt", "value": {"stringValue": "local-jwt-value"}},
        {"key": "http.request.body", "value": {"stringValue": (
            '{"password":"local-test-value","credential":"local-credential-value",'
            '"session":"local-session-value","jwt":"local-jwt-value"}'
        )}},
    ])
    app = create_app(Settings(data_dir=tmp_path, allowed_roots=[tmp_path]), start_workers=False)
    with TestClient(app) as client:
        imported = client.post("/api/traces/import", json=payload)
        assert imported.status_code == 201
        case = client.post(
            "/api/traces/eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee/spans/aaaaaaaaaaaaaaaa/repro-case"
        ).json()

    persisted = json.dumps(app.state.store.trace_details("e" * 32), sort_keys=True)
    with app.state.store.connect() as db:
        stored = db.execute("SELECT data FROM trace_spans WHERE trace_id=?", ("e" * 32,)).fetchall()
    raw_spans = json.dumps([row[0] for row in stored], sort_keys=True)
    secrets = (
        "local-test-value", "local-session-value", "local-jwt-value", "local-credential-value",
    )
    assert all(secret not in persisted and secret not in raw_spans for secret in secrets)
    assert case["headers"]["authorization"] == "Bearer ${API_TOKEN}"
    assert case["headers"]["x-session-id"] == "${X_SESSION_ID}"
    assert case["response_headers"]["x-jwt"] == "${X_JWT}"
    assert case["query"][-3:] == [
        {"name": "token", "value": "${TOKEN}"},
        {"name": "session", "value": "${SESSION}"},
        {"name": "jwt", "value": "${JWT}"},
    ]
    assert case["body"] == (
        '{"password":"${PASSWORD}","credential":"${CREDENTIAL}",'
        '"session":"${SESSION}","jwt":"${JWT}"}'
    )
    assert "--url-query" in case["formats"]["curl"]
    assert "--data-raw" in case["formats"]["curl"]
    assert all(secret not in json.dumps(case) for secret in secrets)


def test_import_redacts_session_jwt_and_credential_in_form_body(tmp_path):
    payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
    span = payload["resourceSpans"][0]["scopeSpans"][0]["spans"][0]
    span["attributes"].append({"key": "http.request.body", "value": {"stringValue": (
        "credential=local-credential-value&session_id=local-session-value&jwt=local-jwt-value"
    )}})
    app = create_app(Settings(data_dir=tmp_path, allowed_roots=[tmp_path]), start_workers=False)
    with TestClient(app) as client:
        imported = client.post("/api/traces/import", json=payload)
        assert imported.status_code == 201
        case = client.post(
            "/api/traces/eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee/spans/aaaaaaaaaaaaaaaa/repro-case"
        ).json()

    assert case["body"] == (
        "credential=${CREDENTIAL}&session_id=${SESSION_ID}&jwt=${JWT}"
    )
    assert all(secret not in json.dumps(case) for secret in (
        "local-credential-value", "local-session-value", "local-jwt-value"
    ))


def test_import_redacts_compound_form_credentials_and_basic_auth(tmp_path):
    payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
    span = payload["resourceSpans"][0]["scopeSpans"][0]["spans"][0]
    span["attributes"].append({"key": "http.request.body", "value": {"stringValue": (
        "access_token=local-access-token&user_session_id=local-session-id&"
        "user_credential=local-credential&authorization=Basic local-basic-secret&"
        "cookie=local-cookie-secret"
    )}})
    app = create_app(Settings(data_dir=tmp_path, allowed_roots=[tmp_path]), start_workers=False)
    with TestClient(app) as client:
        imported = client.post("/api/traces/import", json=payload)
        assert imported.status_code == 201
        case = client.post(
            "/api/traces/eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee/spans/aaaaaaaaaaaaaaaa/repro-case"
        ).json()

    assert case["body"] == (
        "access_token=${API_TOKEN}&user_session_id=${USER_SESSION_ID}&"
        "user_credential=${USER_CREDENTIAL}&authorization=${API_TOKEN}&"
        "cookie=${COOKIE}"
    )
    assert all(secret not in json.dumps(case) for secret in (
        "local-access-token", "local-session-id", "local-credential",
        "local-basic-secret", "local-cookie-secret",
    ))
