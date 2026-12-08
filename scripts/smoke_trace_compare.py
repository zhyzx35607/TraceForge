"""启动真实本地服务，使用仓库 fixture 验证链路比较与时间线跳转。"""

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


def wait_for_service(process: subprocess.Popen, base_url: str, log_path: Path) -> dict:
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if process.poll() is not None:
            output = log_path.read_text(encoding="utf-8", errors="replace")
            raise RuntimeError(
                f"TraceForge 服务在启动期间退出，退出码 {process.returncode}。服务日志：\n{output}"
            )
        try:
            status, health = get_json(base_url, "/api/health")
            if status == 200 and health.get("status") == "ok":
                return health
        except (OSError, URLError, TimeoutError, json.JSONDecodeError):
            pass
        time.sleep(0.2)
    output = log_path.read_text(encoding="utf-8", errors="replace")
    raise RuntimeError(f"TraceForge 服务在 60 秒内未就绪。服务日志：\n{output}")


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
    if not re.search(r"^\s*Tests?\s+1 passed(?:\s+\(1\))?\s*$", output, re.MULTILINE):
        raise RuntimeError("UI 冒烟没有确认恰好执行并通过一个端到端用例。\n" + output[-4000:])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--report",
        type=Path,
        default=ROOT / "docs" / "evidence" / "trace-compare-smoke.json",
        help="将可复核的冒烟证据写入 JSON 文件",
    )
    args = parser.parse_args()

    fixture_bytes = FIXTURE.read_bytes()
    fixture = json.loads(fixture_bytes)
    port = choose_port()
    base_url = f"http://127.0.0.1:{port}"
    report: dict = {"status": "running"}
    output_dir = ROOT / "output"
    output_dir.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="trace-compare-smoke-", dir=output_dir) as raw_data_dir:
        env = os.environ.copy()
        for name in (
            "TRACEFORGE_API_KEY", "TRACEFORGE_API_TOKEN", "TRACEFORGE_BASE_URL", "TRACEFORGE_MODEL",
        ):
            env.pop(name, None)
        env.update({
            "TMPDIR": raw_data_dir,
            "npm_config_cache": str(output_dir / "npm-cache"),
            "TRACEFORGE_DATA_DIR": raw_data_dir,
            "TRACEFORGE_ALLOWED_ROOTS": "[]",
            "TRACEFORGE_DEMO_ONLY": "1",
            "TRACEFORGE_API_KEY": "",
            "TRACEFORGE_API_TOKEN": "",
        })
        server_log = Path(raw_data_dir) / "server.log"
        with server_log.open("w", encoding="utf-8") as log_file:
            process = subprocess.Popen(
                [sys.executable, "-m", "traceforge", "serve", "--host", "127.0.0.1", "--port", str(port)],
                cwd=ROOT,
                env=env,
                stdout=log_file,
                stderr=subprocess.STDOUT,
            )
        try:
            health = wait_for_service(process, base_url, server_log)

            page_status, page_bytes = request(base_url, "/?view=trace_compare")
            page = page_bytes.decode("utf-8")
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

            live_path = "/api/traces/live-tail?" + urlencode({
                "service": "payments", "min_duration_ms": 110, "selected_trace_id": CURRENT_ID,
            })
            live_status, live = get_json(base_url, live_path)
            assert live_status == 200 and len(live["traces"]) == 1, live
            assert (live["traces"][0]["trace_id"], live["traces"][0]["latency_ms"]) == (
                BASELINE_ID, 120,
            ), live
            assert live["selected_trace"]["trace_id"] == CURRENT_ID, live
            map_status, service_map = get_json(base_url, "/api/service-map")
            assert map_status == 200 and service_map["span_count"] == 6, service_map
            assert next(node for node in service_map["nodes"] if node["id"] == "payments")["spans"] == 4

            references = [
                {"trace_id": target["trace_id"], "span_id": target["span_id"]}
                for target in timeline_targets.values()
            ]
            investigation_status, investigation_bytes = request(
                base_url, "/api/investigations", method="POST",
                body={"title": "链路比较冒烟调查", "owner": "冒烟验证", "span_ids": references},
            )
            investigation = json.loads(investigation_bytes)
            assert investigation_status == 201 and investigation["span_ids"] == references, investigation
            detail_status, detail = get_json(base_url, f"/api/investigations/{investigation['id']}")
            assert detail_status == 200 and len(detail["spans"]) == 2, detail
            list_status, list_bytes = request(base_url, "/api/investigations")
            investigations = json.loads(list_bytes)
            assert list_status == 200 and any(
                item["id"] == investigation["id"] and item["span_count"] == 2
                for item in investigations
            ), investigations
            _, linked = get_json(base_url, "/api/traces/live-tail?service=payments")
            assert len(linked["traces"]) == 2 and all(
                item["investigation_id"] == investigation["id"]
                and item["investigation_url"].endswith("investigation=" + investigation["id"])
                for item in linked["traces"]
            ), linked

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
                    "result": "React 交互测试已连接运行中的真实 HTTP 服务并通过",
                    "checks": [
                        "导航打开链路对比",
                        "通过搜索结果选择基线和当前 Trace 并提交比较",
                        "服务、耗时变化、错误状态筛选",
                        "差异行打开两侧时间线并聚焦目标 Span",
                    ],
                },
                "existing_entries": {
                    "search_status": search_status,
                    "live_tail_status": live_status,
                    "filtered_trace_count": len(live["traces"]),
                    "selected_trace_preserved": True,
                    "service_map_status": map_status,
                    "service_map_span_count": service_map["span_count"],
                    "investigation_create_status": investigation_status,
                    "investigation_detail_status": detail_status,
                    "investigation_list_status": list_status,
                    "investigation_span_count": len(detail["spans"]),
                    "live_tail_investigation_links": True,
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
