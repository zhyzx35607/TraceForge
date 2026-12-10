"""Verify request search against TraceForge and the repository's OTLP fixture."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.error import URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "examples" / "route-latency" / "checkout-routes.json"
EXPECTED = {
    "5xx": {"00000000000000000000000000000005", "00000000000000000000000000000007"},
    "slow": {"00000000000000000000000000000005", "00000000000000000000000000000008",
             "0000000000000000000000000000000a"},
    "orders": {"00000000000000000000000000000001", "00000000000000000000000000000002",
               "00000000000000000000000000000003", "00000000000000000000000000000004",
               "00000000000000000000000000000005", "0000000000000000000000000000000a"},
}


def request(base_url: str, path: str, *, method: str = "GET", body: object | None = None):
    encoded = json.dumps(body).encode("utf-8") if body is not None else None
    req = Request(base_url + path, data=encoded, method=method,
                  headers={"Content-Type": "application/json"} if encoded is not None else {})
    with urlopen(req, timeout=5) as response:
        return response.status, response.read()


def get_json(base_url: str, path: str) -> tuple[int, dict]:
    status, body = request(base_url, path)
    return status, json.loads(body)


def choose_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def detail_request_path(span: dict) -> str | None:
    route = span.get("http_route")
    if isinstance(route, str) and route:
        return route
    request = span.get("http_request")
    url = request.get("url") if isinstance(request, dict) else None
    if isinstance(url, str) and url:
        return urlsplit(url).path or "/"
    name = span.get("name")
    if isinstance(name, str):
        _, separator, path = name.partition(" ")
        if separator and path.startswith("/"):
            return path
    return None


def main() -> int:
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    port = choose_port()
    base_url = f"http://127.0.0.1:{port}"
    with tempfile.TemporaryDirectory(prefix=".traceforge-request-search-", dir=ROOT) as raw_data_dir:
        env = os.environ.copy()
        for name in ("TRACEFORGE_API_KEY", "TRACEFORGE_API_TOKEN", "TRACEFORGE_BASE_URL", "TRACEFORGE_MODEL"):
            env.pop(name, None)
        env.update({
            "TRACEFORGE_DATA_DIR": raw_data_dir,
            "TRACEFORGE_ALLOWED_ROOTS": "[]",
            "TRACEFORGE_DEMO_ONLY": "1",
            "TRACEFORGE_API_KEY": "",
            "TRACEFORGE_API_TOKEN": "",
        })
        process = subprocess.Popen(
            [sys.executable, "-m", "traceforge", "serve", "--host", "127.0.0.1", "--port", str(port)],
            cwd=ROOT,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            deadline = time.monotonic() + 25
            while True:
                if process.poll() is not None:
                    raise RuntimeError(f"TraceForge service exited during startup ({process.returncode})")
                try:
                    health_status, health = get_json(base_url, "/api/health")
                    if health_status == 200 and health.get("status") == "ok":
                        break
                except (OSError, URLError, TimeoutError, json.JSONDecodeError):
                    pass
                if time.monotonic() >= deadline:
                    raise RuntimeError("TraceForge service did not become healthy within 25 seconds")
                time.sleep(0.2)

            import_status, imported_bytes = request(base_url, "/api/traces/import", method="POST", body=fixture)
            imported = json.loads(imported_bytes)
            assert import_status == 201 and imported.get("accepted") == 10, imported
            assert imported.get("rejected") == 0, imported

            searches = {
                "5xx": {"status_code": "5xx", "service": "checkout"},
                "slow": {"min_duration_ms": 1000},
                "orders": {"path": "/v1/orders"},
            }
            results_by_id = {}
            for name, filters in searches.items():
                status, payload = get_json(base_url, "/api/traces/search?" + urlencode(filters))
                assert status == 200, payload
                results = payload["results"]
                actual_ids = {item["trace_id"] for item in results}
                assert actual_ids == EXPECTED[name], {"filter": name, "expected": EXPECTED[name], "actual": actual_ids}
                assert payload["results_total"] == len(results) == len(EXPECTED[name]), payload
                for item in results:
                    assert {"started_at", "path", "http_status_code", "duration_ms", "entry_service"} <= item.keys(), item
                    results_by_id[item["trace_id"]] = item

            verified_details = {}
            for trace_id, result in results_by_id.items():
                detail_status, detail = get_json(base_url, f"/api/traces/{trace_id}")
                assert detail_status == 200, detail
                matching_entry = [
                    span for span in detail["spans"]
                    if span.get("kind") == 2
                    and span.get("service") == result["entry_service"]
                    and span.get("http_status_code") == result["http_status_code"]
                    and abs((span["end_time_unix_nano"] - span["start_time_unix_nano"]) / 1_000_000
                            - result["duration_ms"]) < 0.001
                ]
                assert matching_entry, {"trace_id": trace_id, "search_result": result, "detail": detail}
                entry = matching_entry[0]
                expected_path = detail_request_path(entry)
                assert expected_path and result["path"] == expected_path, {
                    "trace_id": trace_id, "expected_path": expected_path, "search_result": result,
                }
                verified_details[trace_id] = {"path": result["path"], "status_code": result["http_status_code"],
                                              "duration_ms": result["duration_ms"],
                                              "entry_service": result["entry_service"]}

            report = {
                "status": "passed",
                "verified_at_utc": datetime.now(UTC).isoformat(),
                "fixture": "examples/route-latency/checkout-routes.json",
                "application": {"health_status": health_status, "import_status": import_status,
                                "accepted_spans": imported["accepted"], "rejected_spans": imported["rejected"]},
                "filters": {name: sorted(EXPECTED[name]) for name in searches},
                "opened_trace_details": verified_details,
            }
            print(json.dumps(report, ensure_ascii=False, indent=2))
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
