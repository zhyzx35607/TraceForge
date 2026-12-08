"""Exercise the Trace comparison screen against a real local API and fixture."""

from __future__ import annotations

import argparse
import hashlib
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
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "examples" / "error-groups" / "repeated-errors.json"
BASELINE_ID = "a" * 32
CURRENT_ID = "b" * 32
UI_TEST = "src/TraceCompareSmoke.test.tsx"


def request(base_url: str, path: str, *, method: str = "GET", body: object | None = None):
    encoded = json.dumps(body).encode("utf-8") if body is not None else None
    req = Request(
        base_url + path,
        data=encoded,
        method=method,
        headers={"Content-Type": "application/json"} if encoded is not None else {},
    )
    with urlopen(req, timeout=10) as response:
        return response.status, response.read()


def get_json(base_url: str, path: str) -> tuple[int, dict]:
    status, body = request(base_url, path)
    return status, json.loads(body)


def choose_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_for_service(process: subprocess.Popen, base_url: str) -> dict:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"TraceForge 服务在启动期间退出，退出码 {process.returncode}")
        try:
            status, health = get_json(base_url, "/api/health")
            if status == 200 and health.get("status") == "ok":
                return health
        except (OSError, URLError, TimeoutError, json.JSONDecodeError):
            pass
        time.sleep(0.2)
    raise RuntimeError("TraceForge 服务在 30 秒内未就绪")


def run_ui_smoke(base_url: str, env: dict[str, str]) -> None:
    ui_env = env.copy()
    ui_env["VITE_TRACE_COMPARE_API_BASE"] = base_url
    result = subprocess.run(
        ["npm", "test", "--", UI_TEST],
        cwd=ROOT / "web",
        env=ui_env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(
            "链路比较 UI 集成冒烟失败：\n" + (result.stdout + result.stderr)[-8000:]
        )
    output = result.stdout + result.stderr
    if "1 passed" not in output or "1 test" not in output:
        raise RuntimeError("UI 冒烟没有确认恰好执行并通过一个端到端用例。\n" + output[-4000:])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--report",
        type=Path,
        default=ROOT / "docs" / "evidence" / "trace-compare-smoke.json",
        help="write reproducible smoke evidence as JSON",
    )
    args = parser.parse_args()

    fixture_bytes = FIXTURE.read_bytes()
    fixture = json.loads(fixture_bytes)
    port = choose_port()
    base_url = f"http://127.0.0.1:{port}"
    report: dict = {"status": "running"}
    with tempfile.TemporaryDirectory(prefix=".trace-compare-smoke-", dir=ROOT) as raw_data_dir:
        env = os.environ.copy()
        for name in (
            "TRACEFORGE_API_KEY", "TRACEFORGE_API_TOKEN", "TRACEFORGE_BASE_URL", "TRACEFORGE_MODEL",
        ):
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
            health = wait_for_service(process, base_url)

            page_status, page_bytes = request(base_url, "/?view=trace_compare")
            page = page_bytes.decode("utf-8")
            import re

            bundle_match = re.search(r'<script[^>]+src="([^"]+\.js)"', page)
            assert page_status == 200 and '<div id="root"></div>' in page, "请先在 web/ 执行 npm run build"
            assert bundle_match, "构建好的应用入口缺少 JavaScript bundle"
            bundle_status, _ = request(base_url, bundle_match.group(1))
            assert bundle_status == 200, "构建好的应用 bundle 无法加载"

            import_status, imported_bytes = request(
                base_url, "/api/traces/import", method="POST", body=fixture,
            )
            imported = json.loads(imported_bytes)
            assert import_status == 201 and imported.get("accepted") == 6, imported

            search_path = "/api/traces/search?" + urlencode({"search": "payments", "status": "error"})
            search_status, selection = get_json(base_url, search_path)
            selected_ids = {trace["trace_id"] for trace in selection["traces"]}
            assert search_status == 200 and selected_ids == {BASELINE_ID, CURRENT_ID}, selection

            compare_status, comparison_bytes = request(
                base_url,
                "/api/traces/compare",
                method="POST",
                body={"baseline_trace_id": BASELINE_ID, "current_trace_id": CURRENT_ID},
            )
            comparison = json.loads(comparison_bytes)
            assert compare_status == 200, comparison
            baseline, current = comparison["baseline"], comparison["current"]
            assert (baseline["duration_ms"], current["duration_ms"]) == (120, 100), comparison
            assert (baseline["critical_path_ms"], current["critical_path_ms"]) == (120, 100), comparison
            critical_path_names = {
                "baseline": [span["name"] for span in baseline["critical_path"]],
                "current": [span["name"] for span in current["critical_path"]],
            }
            assert critical_path_names["baseline"] == [
                "POST /checkout", "authorize-payment", "retry-payment-authorization",
            ], critical_path_names
            assert critical_path_names["current"] == ["POST /checkout"], critical_path_names
            payment_services = {
                side: next(service for service in comparison[side]["services"] if service["service"] == "payments")
                for side in ("baseline", "current")
            }
            assert (payment_services["baseline"]["duration_ms"], payment_services["current"]["duration_ms"]) == (
                200, 100,
            ), payment_services
            payment_delta = next(row for row in comparison["service_deltas"] if row["service"] == "payments")
            assert (payment_delta["baseline_ms"], payment_delta["current_ms"], payment_delta["delta_ms"]) == (
                200, 100, -100,
            ), payment_delta

            root_delta = next(row for row in comparison["span_deltas"] if row["name"] == "POST /checkout")
            assert (root_delta["delta_ms"], root_delta["error_changed"]) == (-20, True), root_delta
            assert {
                (row["key"], row["baseline"], row["current"])
                for row in root_delta["attribute_deltas"]
            } >= {("http.response.status_code", 200, 504)}, root_delta["attribute_deltas"]
            removed = {row["name"] for row in comparison["span_deltas"] if row["current"] is None}
            assert {"authorize-payment", "retry-payment-authorization"} <= removed, removed
            timeline_targets = {}
            for side in ("baseline", "current"):
                target = root_delta[side]
                timeline_status, timeline = get_json(base_url, f"/api/traces/{target['trace_id']}")
                span_ids = {span["span_id"] for span in timeline["spans"]}
                assert timeline_status == 200 and target["span_id"] in span_ids, (side, target, span_ids)
                timeline_targets[side] = {
                    "trace_id": target["trace_id"],
                    "span_id": target["span_id"],
                    "present_in_timeline": True,
                }

            run_ui_smoke(base_url, env)
            report = {
                "status": "passed",
                "verified_at_utc": datetime.now(UTC).isoformat(),
                "fixture": "examples/error-groups/repeated-errors.json",
                "fixture_sha256": hashlib.sha256(fixture_bytes).hexdigest(),
                "service": {
                    "health_status": health["status"],
                    "page_status": page_status,
                    "bundle_status": bundle_status,
                    "import_status": import_status,
                    "accepted_spans": imported["accepted"],
                    "selected_trace_ids": sorted(selected_ids),
                    "compare_status": compare_status,
                },
                "comparison": {
                    "baseline_duration_ms": baseline["duration_ms"],
                    "current_duration_ms": current["duration_ms"],
                    "critical_path_ms": {
                        "baseline": baseline["critical_path_ms"],
                        "current": current["critical_path_ms"],
                    },
                    "critical_path_names": critical_path_names,
                    "payments_duration_ms": {
                        side: payment_services[side]["duration_ms"] for side in ("baseline", "current")
                    },
                    "payments_delta_ms": payment_delta["delta_ms"],
                    "checkout_delta_ms": root_delta["delta_ms"],
                    "checkout_error_changed": root_delta["error_changed"],
                    "checkout_http_status": {"baseline": 200, "current": 504},
                    "unpaired_baseline_spans": sorted(removed),
                    "timeline_targets": timeline_targets,
                },
                "ui": {
                    "entry": "应用侧栏 > 链路对比",
                    "test_file": UI_TEST,
                    "test_count": 1,
                    "result": "passed against the running local API",
                    "checks": [
                        "导航打开链路对比",
                        "通过搜索结果选择基线和当前 Trace 并提交比较",
                        "服务、耗时变化、错误状态筛选",
                        "差异行打开两侧时间线并聚焦目标 Span",
                    ],
                },
            }
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)

    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
