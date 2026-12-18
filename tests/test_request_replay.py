import copy
import json
import os
import shutil
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from fastapi.testclient import TestClient

from traceforge.api import create_app
from traceforge.config import Settings

FIXTURE = Path(__file__).parents[1] / "examples" / "traces" / "investigation-sample.json"
TRACE_ID = "a" * 32
HTTP_SPAN_ID = "1" * 16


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


def test_imported_trace_request_produces_redacted_copyable_curl(tmp_path, monkeypatch):
    payload = copy.deepcopy(json.loads(FIXTURE.read_text(encoding="utf-8")))
    attributes = payload["resourceSpans"][0]["scopeSpans"][0]["spans"][0]["attributes"]
    server = HTTPServer(("127.0.0.1", 0), _ReplayHandler)
    server.observed = None
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    attributes.extend([
        {"key": "http.request.method", "value": {"stringValue": "POST"}},
        {"key": "url.full", "value": {"stringValue": f"http://127.0.0.1:{server.server_port}/orders?token=replay-query-secret"}},
        {"key": "http.request.header.authorization", "value": {"stringValue": "Bearer replay-auth-secret"}},
        {"key": "http.request.header.cookie", "value": {"stringValue": "session=replay-cookie-secret"}},
        {"key": "http.request.header.content-type", "value": {"stringValue": "application/json"}},
        {"key": "http.request.body", "value": {"stringValue": '{"order_id":"replay-order-42","token":"replay-body-secret"}'}},
    ])
    monkeypatch.setattr("traceforge.api.docker_available", lambda: False)
    app = create_app(Settings(data_dir=tmp_path, allowed_roots=[tmp_path]), start_workers=False)

    try:
        with TestClient(app) as client:
            imported = client.post("/api/traces/import", json=payload)
            assert imported.status_code == 201

            generated = client.post(f"/api/traces/{TRACE_ID}/spans/{HTTP_SPAN_ID}/repro-case")
            assert generated.status_code == 200
            case = generated.json()

        command = case["formats"]["curl"]
        assert case["method"] == "POST"
        assert case["url"] == f"http://127.0.0.1:{server.server_port}/orders"
        assert case["body"] == '{"order_id":"replay-order-42","token":"${TOKEN}"}'
        assert "curl --request POST" in command
        assert "--data-raw" in command and "replay-order-42" in command
        assert "${API_TOKEN}" in command
        for secret in ("replay-auth-secret", "replay-cookie-secret", "replay-query-secret", "replay-body-secret"):
            assert secret not in command

        subprocess.run(
            [_bash_executable(), "-c", command], check=True, capture_output=True, text=True,
            env={**os.environ, "API_TOKEN": "local-replay-auth", "COOKIE": "local-replay-cookie", "TOKEN": "local-replay-query"},
        )
        assert server.observed == {
            "method": "POST",
            "path": "/orders?token=local-replay-query",
            "authorization": "Bearer local-replay-auth",
            "cookie": "local-replay-cookie",
            "body": '{"order_id":"replay-order-42","token":"local-replay-query"}',
        }
    finally:
        server.shutdown()
        server.server_close()
        server_thread.join(timeout=2)


class _ReplayHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        self.server.observed = {
            "method": self.command,
            "path": self.path,
            "authorization": self.headers.get("Authorization"),
            "cookie": self.headers.get("Cookie"),
            "body": self.rfile.read(length).decode("utf-8"),
        }
        self.send_response(200)
        self.end_headers()

    def log_message(self, *_args):
        pass
