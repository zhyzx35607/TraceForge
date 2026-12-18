import json
import os
import shutil
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread

from fastapi.testclient import TestClient

from traceforge.api import create_app
from traceforge.config import Settings
from traceforge.request_replay import render_formats

FIXTURE = Path(__file__).parents[1] / "examples" / "traces" / "repro-case-demo.json"


def _bash_executable():
    if os.name != "nt":
        executable = shutil.which("bash")
        assert executable, "bash is required to verify the generated replay command"
        return executable

    git_executable = shutil.which("git")
    assert git_executable, "Git for Windows is required to verify the generated replay command"
    for directory in Path(git_executable).resolve().parents:
        for candidate in (directory / "bin" / "bash.exe", directory / "usr" / "bin" / "bash.exe"):
            if candidate.is_file():
                return str(candidate)
    raise AssertionError("Git Bash was not found alongside the Git for Windows installation")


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


def test_curl_from_imported_trace_replays_with_environment_token(tmp_path, monkeypatch):
    monkeypatch.setattr("traceforge.api.docker_available", lambda: False)
    secret = "local-curl-replay-canary"
    received_authorization = []

    class ProtectedHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            received_authorization.append(self.headers.get("Authorization"))
            body = b'{"replayed":true}'
            status = 200 if received_authorization[-1] == f"Bearer {secret}" else 401
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    assert shutil.which("curl"), "curl is required to verify the generated replay command"
    server = HTTPServer(("127.0.0.1", 0), ProtectedHandler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
        span = payload["resourceSpans"][0]["scopeSpans"][0]["spans"][0]
        for attribute in span["attributes"]:
            if attribute["key"] == "url.full":
                attribute["value"]["stringValue"] = (
                    f"http://127.0.0.1:{server.server_port}/protected?source=trace_fixture"
                )
        span["attributes"].append({
            "key": "http.request.header.authorization",
            "value": {"stringValue": f"Bearer {secret}"},
        })

        app = create_app(Settings(data_dir=tmp_path, allowed_roots=[tmp_path]), start_workers=False)
        with TestClient(app) as client:
            imported = client.post("/api/traces/import", json=payload)
            assert imported.status_code == 201
            trace_id = "e" * 32
            span_id = "a" * 16
            details = client.get(f"/api/traces/{trace_id}")
            assert details.status_code == 200
            assert details.json()["spans"][0]["http_request"]["headers"]["authorization"] == "Bearer ${API_TOKEN}"

            generated = client.post(
                f"/api/traces/{trace_id}/spans/{span_id}/repro-case"
            )
            assert generated.status_code == 200
            command = generated.json()["formats"]["curl"]
            assert '"${API_TOKEN}"' in command
            assert secret not in command

            env = os.environ.copy()
            env["API_TOKEN"] = secret
            replay = subprocess.run(
                [_bash_executable(), "-e", "-c", command],
                check=False,
                capture_output=True,
                text=True,
                env=env,
                timeout=10,
            )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    assert replay.returncode == 0, replay.stderr
    assert "HTTP 200" in replay.stdout
    assert received_authorization == [f"Bearer {secret}"]
    assert secret not in json.dumps(generated.json())


def test_imported_response_authentication_challenge_is_redacted(tmp_path, monkeypatch):
    monkeypatch.setattr("traceforge.api.docker_available", lambda: False)
    payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
    span = payload["resourceSpans"][0]["scopeSpans"][0]["spans"][0]
    span["attributes"].append({
        "key": "http.response.header.www-authenticate",
        "value": {"stringValue": "Bearer challenge-canary"},
    })

    app = create_app(Settings(data_dir=tmp_path, allowed_roots=[tmp_path]), start_workers=False)
    with TestClient(app) as client:
        imported = client.post("/api/traces/import", json=payload)
        assert imported.status_code == 201
        generated = client.post(
            "/api/traces/eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee/spans/aaaaaaaaaaaaaaaa/repro-case"
        )

    assert generated.status_code == 200
    assert "challenge-canary" not in json.dumps(generated.json())
    assert generated.json()["response_headers"]["www-authenticate"] == "${WWW_AUTHENTICATE}"


def test_generated_python_replays_placeholder_header_and_expected_http_error():
    received_authorization = []

    class ProtectedHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            received_authorization.append(self.headers.get("Authorization"))
            body = b"access denied"
            status = 403 if received_authorization[-1] == "Bearer local-replay-test-token" else 401
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    server = HTTPServer(("127.0.0.1", 0), ProtectedHandler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        generated = render_formats({
            "method": "GET",
            "url": f"http://127.0.0.1:{server.server_port}/protected",
            "headers": {"authorization": "Bearer ${API_TOKEN}"},
            "expected_status": 403,
        })["python"]
        assert "local-replay-test-token" not in generated
        env = os.environ.copy()
        env["API_TOKEN"] = "local-replay-test-token"
        replay = subprocess.run(
            [sys.executable, "-c", generated], check=False, capture_output=True, text=True, env=env, timeout=10
        )
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    assert replay.returncode == 0, replay.stderr
    assert "HTTP 403" in replay.stdout
    assert received_authorization == ["Bearer local-replay-test-token"]


def test_formatting_an_edited_case_redacts_credentials_from_every_copy_format():
    secret_values = (
        "url-user-secret", "url-password-secret", "url-token-secret", "header-secret",
        "key-secret", "query-secret", "body-secret", "response-cookie-secret",
        "two word-canary", "protocol-user-canary", "protocol-password-canary",
    )
    formats = render_formats({
        "method": "GET",
        "url": "http://url-user-secret:url-password-secret@127.0.0.1:8710/api/health?token=url-token-secret",
        "query": [{"name": "api_key", "value": "query-secret"}],
        "headers": {
            "authorization": "Bearer header-secret",
            "x-api-key": "key-secret",
        },
        "body": '{"password":"body-secret","note":"Bearer \\"two word-canary\\""}',
        "expected_status": 200,
        "response_headers": {"set-cookie": "response-cookie-secret"},
        "formats": {"python": "must not be copied"},
    })

    copied = json.dumps(formats)
    rendered_case = json.loads(formats["json"])

    protocol_relative_formats = render_formats({
        "method": "GET",
        "url": "//protocol-user-canary:protocol-password-canary@127.0.0.1/api/health",
    })
    copied += json.dumps(protocol_relative_formats)

    assert all(secret not in copied for secret in secret_values)
    assert rendered_case["headers"]["authorization"] == "Bearer ${API_TOKEN}"
    assert rendered_case["headers"]["x-api-key"] == "${X_API_KEY}"
    assert rendered_case["body"] == '{"password":"${PASSWORD}","note":"Bearer ${API_TOKEN}"}'
    assert json.loads(protocol_relative_formats["json"])["url"] == ""
    assert "must not be copied" not in copied


def test_import_redacts_sensitive_fields_before_trace_is_persisted(tmp_path):
    payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
    span = payload["resourceSpans"][0]["scopeSpans"][0]["spans"][0]
    span["name"] += "&token=local-name-token&session=local-name-session"
    span["attributes"][1]["value"]["stringValue"] += (
        "&token=local-test-value&session=local-session-value&jwt=local-jwt-value"
    )
    span["attributes"].extend([
        {"key": "http.request.header.authorization", "value": {"stringValue": "Bearer local-test-value"}},
        {"key": "http.request.header.x-authentication", "value": {"stringValue": "local-authentication-value"}},
        {"key": "http.request.header.x-session-id", "value": {"stringValue": "local-session-value"}},
        {"key": "http.request.header.x-signature", "value": {"stringValue": "local-signature-value"}},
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
        "local-test-value", "local-authentication-value", "local-session-value",
        "local-signature-value", "local-jwt-value", "local-credential-value",
    )
    assert all(secret not in persisted and secret not in raw_spans for secret in secrets)
    assert case["headers"]["authorization"] == "Bearer ${API_TOKEN}"
    assert case["headers"]["x-authentication"] == "${X_AUTHENTICATION}"
    assert case["headers"]["x-session-id"] == "${X_SESSION_ID}"
    assert case["headers"]["x-signature"] == "${X_SIGNATURE}"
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
