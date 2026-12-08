"""Verify route-latency ranking against the running local HTTP service and OTLP fixture."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "examples" / "route-latency" / "checkout-routes.json"
START = "2026-12-08T05:00:00Z"
WINDOW_END = "2026-12-08T05:02:00Z"
EXPANDED_END = "2026-12-08T05:04:00Z"
SLOWEST_TRACE_ID = "00000000000000000000000000000005"
SLOWEST_SPAN_ID = "0000000000000005"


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


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, help="write the successful smoke evidence as JSON")
    args = parser.parse_args()

    fixture_bytes = FIXTURE.read_bytes()
    fixture = json.loads(fixture_bytes)
    port = choose_port()
    base_url = f"http://127.0.0.1:{port}"
    with tempfile.TemporaryDirectory(prefix=".traceforge-route-latency-", dir=ROOT) as raw_data_dir:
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

            page_status, page_body = request(base_url, "/?view=route_latency")
            page = page_body.decode("utf-8")
            bundle_match = re.search(r'<script[^>]+src="([^"]+\.js)"', page)
            assert page_status == 200 and '<div id="root"></div>' in page, "请先运行 web/ 下的 npm run build"
            assert bundle_match, "已构建的前端页面没有 JavaScript bundle"
            bundle_status, _ = request(base_url, bundle_match.group(1))
            assert bundle_status == 200, "构建好的前端 JavaScript 资源无法加载"

            import_status, imported_bytes = request(base_url, "/api/traces/import", method="POST", body=fixture)
            imported = json.loads(imported_bytes)
            assert import_status == 201 and imported.get("accepted") == 10, imported

            filters = {"service": "checkout", "start": START, "end": WINDOW_END, "sort": "request_count"}
            status, filtered = get_json(base_url, "/api/route-latency?" + urlencode(filters))
            assert status == 200 and filtered["services"] == ["catalog", "checkout"], filtered
            orders = next(route for route in filtered["routes"] if route["route"] == "/v1/orders/{orderId}")
            assert filtered["routes"][0]["route"] == orders["route"], filtered["routes"]
            assert (orders["request_count"], orders["error_count"], orders["error_rate"]) == (5, 1, 0.2), orders
            assert (orders["p50_ms"], orders["p95_ms"]) == (120, 1500), orders
            assert (orders["slowest_trace_id"], orders["slowest_span_id"]) == (
                SLOWEST_TRACE_ID, SLOWEST_SPAN_ID,
            ), orders

            wider_filters = {"service": "checkout", "start": START, "end": EXPANDED_END, "sort": "p95"}
            wide_status, expanded = get_json(base_url, "/api/route-latency?" + urlencode(wider_filters))
            wide_orders = next(route for route in expanded["routes"] if route["route"] == orders["route"])
            assert wide_status == 200 and (wide_orders["request_count"], wide_orders["p95_ms"]) == (6, 5000), expanded

            trace_status, trace = get_json(base_url, f"/api/traces/{SLOWEST_TRACE_ID}")
            entry = next(span for span in trace["spans"] if span["span_id"] == SLOWEST_SPAN_ID)
            assert trace_status == 200 and entry["service"] == "checkout" and entry["kind"] == 2, entry
            assert entry["http_route"] == orders["route"], entry
            error_groups_status, error_groups = get_json(base_url, "/api/error-groups?service=checkout")
            assert error_groups_status == 200 and error_groups["total_failures"] == 2, error_groups
            timeline_url = (
                f"/?view=live_tail&trace_id={SLOWEST_TRACE_ID}&span_id={SLOWEST_SPAN_ID}"
                f"#live-tail-span-{SLOWEST_SPAN_ID}"
            )
            report = {
                "status": "passed",
                "verified_at_utc": datetime.now(UTC).isoformat(),
                "fixture": "examples/route-latency/checkout-routes.json",
                "fixture_sha256": hashlib.sha256(fixture_bytes).hexdigest(),
                "service": {"health_status": health_status, "page_status": page_status,
                            "bundle_status": bundle_status, "import_status": import_status,
                            "accepted_spans": imported["accepted"],
                            "error_groups_status": error_groups_status,
                            "error_group_failures": error_groups["total_failures"]},
                "time_window": {"start": START, "end": WINDOW_END, "sort": filters["sort"],
                                "service": filters["service"], "top_route": orders["route"],
                                "request_count": orders["request_count"], "error_count": orders["error_count"],
                                "p50_ms": orders["p50_ms"], "p95_ms": orders["p95_ms"]},
                "expanded_window": {"start": START, "end": EXPANDED_END,
                                    "request_count": wide_orders["request_count"], "p95_ms": wide_orders["p95_ms"]},
                "slowest_request": {"trace_id": SLOWEST_TRACE_ID, "span_id": SLOWEST_SPAN_ID,
                                    "duration_ms": orders["slowest_duration_ms"],
                                    "entry_service": entry["service"], "entry_route": entry["http_route"],
                                    "timeline_url": timeline_url},
            }
            if args.report:
                args.report.parent.mkdir(parents=True, exist_ok=True)
                args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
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
