"""启动真实本地服务，导入快慢链路并验证比较结果与时间线目标。"""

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
FIXTURE_PATH = "examples/traces/slow-fast-db-comparison.json"
FIXTURE = ROOT / FIXTURE_PATH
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
    output = result.stdout + result.stderr
    if result.returncode != 0:
        raise RuntimeError("链路比较 UI 集成冒烟失败：\n" + output[-8000:])
    if not re.search(r"^\s*Tests?\s+1 passed(?:\s+\(1\))?\s*$", output, re.MULTILINE):
        raise RuntimeError("UI 冒烟没有确认恰好执行并通过一个真实 API 用例。\n" + output[-4000:])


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
            assert import_status == 201 and imported.get("accepted") == 11, imported

            search_status, selection = get_json(
                base_url,
                "/api/traces/search?" + urlencode({"search": "orders-db"}),
            )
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
            assert (baseline["duration_ms"], current["duration_ms"]) == (80, 150), comparison
            database = next(row for row in comparison["span_deltas"] if row["name"] == "SELECT orders")
            assert (database["match_kind"], database["delta_ms"]) == ("exact", 60), database
            database_delta = next(row for row in comparison["service_deltas"] if row["service"] == "orders-db")
            assert (database_delta["baseline_ms"], database_delta["current_ms"], database_delta["delta_ms"]) == (
                10, 70, 60,
            ), database_delta
            redis_delta = next(row for row in comparison["service_deltas"] if row["service"] == "redis")
            assert (redis_delta["baseline_calls"], redis_delta["current_calls"]) == (1, 2), redis_delta
            cart_rows = [row for row in comparison["span_deltas"] if row["name"] == "GET cart"]
            assert [(row["match_kind"], row["baseline"] is not None, row["current"] is not None)
                    for row in cart_rows] == [("exact", True, True), ("added", False, True)], cart_rows
            stock = next(row for row in comparison["span_deltas"] if row["name"] == "GET /stock")
            assert stock["match_kind"] == "approximate", stock
            authorization = next(
                row for row in comparison["span_deltas"] if row["name"] == "POST /authorize"
            )
            assert authorization["match_kind"] == "added", authorization

            timeline_targets = {}
            for row in (database, cart_rows[0], stock, authorization):
                for side in ("baseline", "current"):
                    target = row[side]
                    if target is None:
                        continue
                    timeline_status, timeline = get_json(base_url, f"/api/traces/{target['trace_id']}")
                    span_ids = {span["span_id"] for span in timeline["spans"]}
                    assert timeline_status == 200 and target["span_id"] in span_ids, (row, side, target)
                    timeline_targets[f"{row['service']} · {row['name']} · {side}"] = {
                        "trace_id": target["trace_id"],
                        "span_id": target["span_id"],
                        "present_in_timeline": True,
                    }

            run_ui_smoke(base_url, env)
            report = {
                "status": "passed",
                "verified_at_utc": datetime.now(UTC).isoformat(),
                "fixture": FIXTURE_PATH,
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
                    "duration_delta_ms": current["duration_ms"] - baseline["duration_ms"],
                    "orders_db_duration_ms": {
                        "baseline": database_delta["baseline_ms"],
                        "current": database_delta["current_ms"],
                        "delta": database_delta["delta_ms"],
                    },
                    "orders_query_match": database["match_kind"],
                    "service_call_counts": {
                        row["service"]: {
                            "baseline": row["baseline_calls"],
                            "current": row["current_calls"],
                        }
                        for row in comparison["service_deltas"]
                    },
                    "repeated_get_cart": [row["match_kind"] for row in cart_rows],
                    "get_stock_match": stock["match_kind"],
                    "authorize_match": authorization["match_kind"],
                    "timeline_targets": timeline_targets,
                },
                "ui": {
                    "entry": "应用侧栏 > 链路对比",
                    "test_file": UI_TEST,
                    "test_count": 1,
                    "result": "React 交互测试已连接运行中的真实 HTTP 服务并通过",
                    "checks": [
                        "通过搜索结果选择基线和当前 Trace 并提交比较",
                        "显示总耗时、服务耗时和调用差异",
                        "点击基线与当前差异链接并核对目标时间线 Span",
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
