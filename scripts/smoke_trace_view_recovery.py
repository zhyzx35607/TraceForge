"""Import the packaged sample trace into a real local service and verify its detail API."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "examples" / "traces" / "investigation-sample.json"


def request(base_url: str, path: str, *, method: str = "GET", body: object | None = None):
    encoded = json.dumps(body).encode("utf-8") if body is not None else None
    req = Request(base_url + path, data=encoded, method=method,
                  headers={"Content-Type": "application/json"} if encoded is not None else {})
    with urlopen(req, timeout=10) as response:
        return response.status, response.read()


def get_json(base_url: str, path: str) -> tuple[int, dict]:
    status, body = request(base_url, path)
    return status, json.loads(body)


def choose_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_for_service(process: subprocess.Popen, base_url: str) -> dict:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"TraceForge service exited during startup ({process.returncode})")
        try:
            status, health = get_json(base_url, "/api/health")
            if status == 200 and health.get("status") == "ok":
                return health
        except (OSError, URLError, TimeoutError, json.JSONDecodeError):
            pass
        time.sleep(0.2)
    raise RuntimeError("TraceForge service did not become healthy within 30 seconds")


def main() -> int:
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    trace_id = fixture["resourceSpans"][0]["scopeSpans"][0]["spans"][0]["traceId"]
    port = choose_port()
    base_url = f"http://127.0.0.1:{port}"

    with tempfile.TemporaryDirectory(prefix="trace-view-recovery-") as data_dir:
        env = os.environ.copy()
        for name in (
            "TRACEFORGE_API_KEY",
            "TRACEFORGE_API_TOKEN",
            "TRACEFORGE_BASE_URL",
            "TRACEFORGE_MODEL",
            "OPENAI_API_KEY",
            "OPENAI_BASE_URL",
        ):
            env.pop(name, None)
        env.update({
            "TRACEFORGE_DATA_DIR": data_dir,
            "TRACEFORGE_ALLOWED_ROOTS": "[]",
            "TRACEFORGE_DEMO_ONLY": "1",
            "TRACEFORGE_API_KEY": "",
            "TRACEFORGE_API_TOKEN": "",
            "TMPDIR": data_dir,
            "TEMP": data_dir,
            "TMP": data_dir,
        })
        process = subprocess.Popen(
            [sys.executable, "-m", "traceforge", "serve", "--host", "127.0.0.1", "--port", str(port)],
            cwd=ROOT,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            health = wait_for_service(process, base_url)

            import_status, import_body = request(base_url, "/api/traces/import", method="POST", body=fixture)
            imported = json.loads(import_body)
            assert import_status == 201 and imported.get("accepted") == 3 and imported.get("rejected") == 0, imported

            detail_status, detail = get_json(base_url, f"/api/traces/{trace_id}")
            assert detail_status == 200, detail
            assert detail.get("trace_id") == trace_id, detail
            spans = detail.get("spans", [])
            assert len(spans) == 3, spans
            by_name = {span["name"]: span for span in spans}
            assert set(by_name) == {"POST /checkout", "SELECT orders", "orders query"}, by_name

            failed_span = by_name["SELECT orders"]
            assert failed_span["span_id"] == "2222222222222222", failed_span
            assert failed_span["parent_span_id"] == "1111111111111111", failed_span
            assert failed_span["status_code"] == 2 and failed_span["error"], failed_span
            assert failed_span["error_message"] == "database timeout", failed_span
            assert failed_span["status"] == {"code": 2, "message": "database timeout"}, failed_span

            report = {
                "status": "passed",
                "service_status": health["status"],
                "trace_id": trace_id,
                "accepted_spans": imported["accepted"],
                "trace_detail_spans": len(spans),
                "failed_span": {
                    "name": failed_span["name"],
                    "status_code": failed_span["status_code"],
                    "error_message": failed_span["error_message"],
                },
            }
            print(json.dumps(report, ensure_ascii=False, indent=2))
        finally:
            if process.poll() is None:
                process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
