"""通过正式 HTTP 接口验证 Trace 导入、重启和详情恢复。"""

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
TRACE_ID = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
EXPECTED_SPANS = [
    {"span_id": "1111111111111111", "parent_span_id": None, "name": "POST /checkout",
     "depth": 0, "duration_ns": 250_000_000},
    {"span_id": "2222222222222222", "parent_span_id": "1111111111111111", "name": "SELECT orders",
     "depth": 1, "duration_ns": 190_000_000},
    {"span_id": "3333333333333333", "parent_span_id": "2222222222222222", "name": "orders query",
     "depth": 2, "duration_ns": 170_000_000},
]


def request(base_url: str, path: str, *, method: str = "GET", body: bytes | None = None):
    headers = {"Content-Type": "application/json"} if body is not None else {}
    req = Request(base_url + path, data=body, method=method, headers=headers)
    with urlopen(req, timeout=5) as response:
        return response.status, response.read()


def get_json(base_url: str, path: str) -> tuple[int, dict | list]:
    status, body = request(base_url, path)
    return status, json.loads(body)


def choose_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def start_service(data_dir: str, port: int) -> subprocess.Popen:
    env = {name: value for name, value in os.environ.items() if not name.startswith("TRACEFORGE_")}
    env.update({
        "TRACEFORGE_DATA_DIR": data_dir,
        "TRACEFORGE_ALLOWED_ROOTS": "[]",
        "TRACEFORGE_DEMO_ONLY": "1",
        "TRACEFORGE_API_KEY": "",
        "TRACEFORGE_API_TOKEN": "",
    })
    return subprocess.Popen(
        [sys.executable, "-m", "traceforge", "serve", "--host", "127.0.0.1", "--port", str(port)],
        cwd=ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def wait_healthy(process: subprocess.Popen, base_url: str) -> None:
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"TraceForge service exited during startup ({process.returncode})")
        try:
            status, health = get_json(base_url, "/api/health")
            if status == 200 and health.get("status") == "ok":
                return
        except (OSError, URLError, TimeoutError, json.JSONDecodeError):
            pass
        time.sleep(0.2)
    raise RuntimeError("TraceForge service did not become healthy within 25 seconds")


def stop_service(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def validate_trace(detail: dict) -> None:
    if detail.get("trace_id") != TRACE_ID:
        raise AssertionError(f"Unexpected trace ID: {detail.get('trace_id')!r}")

    span_by_id = {span["span_id"]: span for span in detail.get("spans", [])}
    if set(span_by_id) != {span["span_id"] for span in EXPECTED_SPANS}:
        raise AssertionError(f"Unexpected span IDs: {sorted(span_by_id)}")

    rows = detail.get("waterfall", {}).get("rows", [])
    expected_ids = [span["span_id"] for span in EXPECTED_SPANS]
    if [row.get("span_id") for row in rows] != expected_ids:
        raise AssertionError(f"Unexpected waterfall order: {rows}")
    for row, expected in zip(rows, EXPECTED_SPANS, strict=True):
        actual = {key: row.get(key) for key in ("span_id", "parent_span_id", "depth", "duration_ns")}
        required = {key: expected[key] for key in actual}
        if actual != required:
            raise AssertionError(f"Unexpected waterfall row: expected {required}, got {actual}")
        span = span_by_id[expected["span_id"]]
        if span.get("name") != expected["name"] or span.get("parent_span_id") != expected["parent_span_id"]:
            raise AssertionError(f"Unexpected span details for {expected['span_id']}: {span}")

    failed_span = span_by_id["3333333333333333"]
    if failed_span.get("status_code") != 2 or failed_span.get("error_message") != "database timeout":
        raise AssertionError(f"Expected database timeout on orders query: {failed_span}")


def main() -> int:
    fixture = FIXTURE.read_bytes()
    payload = json.loads(fixture)
    if not isinstance(payload, dict):
        raise TypeError(f"Trace fixture must be a JSON object: {FIXTURE}")

    port = choose_port()
    base_url = f"http://127.0.0.1:{port}"
    process: subprocess.Popen | None = None
    with tempfile.TemporaryDirectory(prefix="traceforge-trace-view-recovery-") as data_dir:
        try:
            process = start_service(data_dir, port)
            wait_healthy(process, base_url)

            import_status, import_body = request(base_url, "/api/traces/import", method="POST", body=fixture)
            imported = json.loads(import_body)
            if import_status != 201 or imported.get("accepted") != 3 or imported.get("rejected") != 0:
                raise AssertionError(f"Unexpected import response: {import_status}, {imported}")

            stop_service(process)
            process = start_service(data_dir, port)
            wait_healthy(process, base_url)

            detail_status, detail = get_json(base_url, f"/api/traces/{TRACE_ID}")
            if detail_status != 200:
                raise AssertionError(f"Trace detail returned HTTP {detail_status}: {detail}")
            validate_trace(detail)
        finally:
            if process is not None:
                stop_service(process)

    print(json.dumps({
        "status": "passed",
        "fixture": "examples/traces/investigation-sample.json",
        "trace_id": TRACE_ID,
        "accepted_spans": imported["accepted"],
        "detail_recovered_after_restart": True,
        "verified_waterfall_depths": [span["depth"] for span in EXPECTED_SPANS],
        "verified_durations_ms": [span["duration_ns"] // 1_000_000 for span in EXPECTED_SPANS],
        "verified_error": "database timeout",
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
