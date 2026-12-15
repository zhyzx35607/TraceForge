"""通过本机已有的 Chromium 验收本地 Live Tail 页面，不下载浏览器。

将固定 OTLP 样例回放到隔离的本地 API，并通过 Vite 的 /api 代理检查页面。
这是离线夹具回放，不配置或调用 LLM。运行前需安装 Python Playwright，
并确保它能找到已有的 Chromium；可用 PLAYWRIGHT_BROWSERS_PATH 指定缓存目录。
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
FIXTURE = ROOT / "examples" / "traces" / "investigation-sample.json"
TRACE_ID = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
TARGET_SPAN_ID = "2222222222222222"
READY_TIMEOUT_SECONDS = 90


class SmokeArgumentParser(argparse.ArgumentParser):
    def format_help(self) -> str:
        return super().format_help().replace("usage: ", "用法：", 1)

    def error(self, message: str) -> None:
        self.exit(2, "参数错误：请运行 --help 查看用法。\n")


def choose_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def request_json(base_url: str, path: str, *, method: str = "GET", body: object | None = None):
    encoded = json.dumps(body).encode("utf-8") if body is not None else None
    request = Request(
        base_url + path,
        data=encoded,
        method=method,
        headers={"Content-Type": "application/json"} if encoded is not None else {},
    )
    with urlopen(request, timeout=10) as response:
        return response.status, json.loads(response.read())


def wait_for_ready(process: subprocess.Popen, base_url: str, path: str, label: str) -> None:
    deadline = time.monotonic() + READY_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"{label} 启动时退出（退出码 {process.returncode}）。")
        try:
            with urlopen(base_url + path, timeout=2) as response:
                if response.status == 200:
                    response.read()
                    return
        except (OSError, URLError, TimeoutError):
            pass
        time.sleep(0.2)
    raise TimeoutError(f"{label} 未在 {READY_TIMEOUT_SECONDS} 秒内就绪。")


def stop_process(process: subprocess.Popen | None) -> None:
    if process is None:
        return
    if os.name == "nt":
        result = subprocess.run(
            ["taskkill", "/PID", str(process.pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
            check=False,
        )
        if result.returncode != 0 and process.poll() is None:
            process.kill()
            process.wait(timeout=5)
            raise RuntimeError("无法完成服务进程树清理。")
        process.wait(timeout=5)
        return
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        process.wait(timeout=5)
        return
    try:
        process.wait(timeout=8)
    except subprocess.TimeoutExpired:
        pass
    finally:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    process.wait(timeout=5)


def write_report(path: Path | None, report: dict) -> None:
    if path is not None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def finish_report(path: Path | None, report: dict, errors: list[str]) -> int:
    report["status"] = "failed" if errors else "passed"
    if errors:
        report["failures"] = errors
    try:
        write_report(path, report)
    except OSError:
        errors.append("无法写入 JSON 报告，请检查输出目录的写入权限。")
        report["status"] = "failed"
        report["failures"] = errors
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 1 if errors else 0


def main() -> int:
    parser = SmokeArgumentParser(description=__doc__, add_help=False)
    options = parser.add_argument_group("选项")
    options.add_argument("-h", "--help", action="help", help="显示帮助并退出")
    options.add_argument("--report", type=Path, metavar="路径", help="将验收证据写入 JSON 文件")
    options.add_argument("--screenshot", type=Path, metavar="路径", help="保存 Chromium 完整页面截图")
    args = parser.parse_args()

    report: dict = {
        "status": "running",
        "verified_at_utc": datetime.now(UTC).isoformat(),
        "source": {
            "kind": "offline fixture replay",
            "fixture": "examples/traces/investigation-sample.json",
            "llm_called": False,
        },
        "browser": "Chromium",
        "browser_downloaded": False,
        "browser_console_errors": [],
        "page_errors": [],
        "http_5xx_responses": [],
        "api_responses": [],
    }
    errors: list[str] = []
    try:
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import sync_playwright
    except ImportError:
        errors.append("缺少 Python Playwright，请先安装；脚本会复用已有的 Chromium，不会下载浏览器。")
        return finish_report(args.report, report, errors)

    stage = "初始化隔离环境"
    try:
        with tempfile.TemporaryDirectory(prefix="traceforge-local-trace-viewer-") as raw_temp:
            scratch = Path(raw_temp)
            api_port, web_port = choose_port(), choose_port()
            api_url = f"http://127.0.0.1:{api_port}"
            web_url = f"http://127.0.0.1:{web_port}"
            server_env = {key: value for key, value in os.environ.items() if not key.startswith("TRACEFORGE_")}
            server_env.update(
                {
                    "TRACEFORGE_DATA_DIR": str(scratch / "data"),
                    "TRACEFORGE_ALLOWED_ROOTS": "[]",
                    "TRACEFORGE_DEMO_ONLY": "1",
                    "TRACEFORGE_API_KEY": "",
                    "TRACEFORGE_API_TOKEN": "",
                }
            )
            vite_env = server_env | {"TRACEFORGE_API_PROXY_TARGET": api_url}
            process_options = (
                {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
                if os.name == "nt"
                else {"start_new_session": True}
            )
            with (
                (scratch / "api.log").open("w", encoding="utf-8") as api_log,
                (scratch / "vite.log").open("w", encoding="utf-8") as vite_log,
            ):
                api_process = vite_process = None
                try:
                    stage = "启动 TraceForge API"
                    api_process = subprocess.Popen(
                        [sys.executable, "-m", "traceforge", "serve", "--host", "127.0.0.1", "--port", str(api_port)],
                        cwd=ROOT,
                        env=server_env,
                        stdout=api_log,
                        stderr=subprocess.STDOUT,
                        **process_options,
                    )
                    wait_for_ready(api_process, api_url, "/api/health", "TraceForge API")

                    stage = "启动 Vite"
                    vite_process = subprocess.Popen(
                        [
                            "node",
                            "node_modules/vite/bin/vite.js",
                            "--host",
                            "127.0.0.1",
                            "--port",
                            str(web_port),
                            "--strictPort",
                        ],
                        cwd=WEB,
                        env=vite_env,
                        stdout=vite_log,
                        stderr=subprocess.STDOUT,
                        **process_options,
                    )
                    wait_for_ready(vite_process, web_url, "/src/main.tsx", "Vite")

                    stage = "回放 OTLP 夹具"
                    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
                    status, imported = request_json(web_url, "/api/traces/import", method="POST", body=fixture)
                    assert status == 201
                    assert imported.get("accepted") == 3 and imported.get("rejected") == 0
                    report["fixture_import"] = {"http_status": status, "accepted": 3, "rejected": 0}
                    report["servers"] = {"api": api_url, "vite": web_url}

                    stage = "使用已有 Chromium 验收页面（请确认 Playwright 可找到浏览器；脚本不会下载浏览器）"
                    with sync_playwright() as playwright:
                        browser = playwright.chromium.launch(headless=True, args=["--no-sandbox"])
                        report["browser_reused"] = True
                        try:
                            context = browser.new_context(viewport={"width": 1440, "height": 1050})
                            page = context.new_page()
                            page.on(
                                "console",
                                lambda message: (
                                    report["browser_console_errors"].append(
                                        "浏览器报告 console.error，原始内容未写入报告。"
                                    )
                                    if message.type == "error"
                                    else None
                                ),
                            )
                            page.on(
                                "pageerror",
                                lambda error: report["page_errors"].append(
                                    "页面发生 JavaScript 异常，原始内容未写入报告。"
                                ),
                            )

                            def capture_response(response) -> None:
                                path = urlsplit(response.url).path
                                known_api = path in ("/api/traces/live-tail", f"/api/traces/{TRACE_ID}")
                                if response.status >= 500:
                                    report["http_5xx_responses"].append(
                                        {"status": response.status, "path": path if known_api else "其他本地资源"}
                                    )
                                if known_api:
                                    report["api_responses"].append({"status": response.status, "path": path})

                            page.on("response", capture_response)
                            page.goto(
                                f"{web_url}/?view=live_tail",
                                wait_until="domcontentloaded",
                                timeout=45000,
                            )
                            page.get_by_role("region", name="实时 Trace 流", exact=True).wait_for(timeout=30000)
                            feed = page.get_by_role("region", name="新到达 Trace", exact=True)
                            trace_button = feed.locator("button.live-tail-item-main").filter(has_text=TRACE_ID)
                            trace_button.wait_for(state="visible", timeout=30000)
                            with page.expect_response(
                                lambda response: (
                                    urlsplit(response.url).path == f"/api/traces/{TRACE_ID}"
                                    and response.request.method == "GET"
                                    and response.status == 200
                                ),
                                timeout=30000,
                            ):
                                trace_button.click()
                            detail_region = page.get_by_role("region", name="选中 Trace 详情", exact=True)
                            detail_region.get_by_role("heading", name=TRACE_ID, exact=True).wait_for(
                                state="visible", timeout=30000
                            )
                            selected_timeline = detail_region.locator(".live-tail-timeline > article")
                            selected_timeline.nth(2).wait_for(state="visible", timeout=30000)
                            assert selected_timeline.count() == 3
                            assert detail_region.get_by_text("database timeout", exact=True).count() >= 1
                            for span_id in ("1111111111111111", TARGET_SPAN_ID, "3333333333333333"):
                                assert detail_region.locator(f"#live-tail-span-{span_id}").count() == 1
                            report["clicked_trace_id"] = TRACE_ID
                            report["selected_trace_detail"] = {
                                "trace_id": TRACE_ID,
                                "span_ids": [
                                    "1111111111111111",
                                    TARGET_SPAN_ID,
                                    "3333333333333333",
                                ],
                                "error_message": "database timeout",
                            }

                            page.goto(
                                f"{web_url}/?view=live_tail&trace_id={TRACE_ID}&span_id={TARGET_SPAN_ID}"
                                f"#live-tail-span-{TARGET_SPAN_ID}",
                                wait_until="domcontentloaded",
                                timeout=45000,
                            )
                            page.get_by_role("region", name="实时 Trace 流", exact=True).wait_for(timeout=30000)
                            page.locator(f"#live-tail-span-{TARGET_SPAN_ID}").wait_for(state="visible", timeout=30000)
                            page.wait_for_function(
                                "([tracePath, livePath]) => performance.getEntriesByType('resource').some(x => x.name.includes(tracePath)) && performance.getEntriesByType('resource').some(x => x.name.includes(livePath))",
                                arg=[f"/api/traces/{TRACE_ID}", "/api/traces/live-tail"],
                                timeout=20000,
                            )
                            timeline = page.locator(".live-tail-timeline > article")
                            assert timeline.count() == 3
                            for span_id in ("1111111111111111", TARGET_SPAN_ID, "3333333333333333"):
                                assert page.locator(f"#live-tail-span-{span_id}").count() == 1
                            assert page.get_by_text("SELECT orders", exact=False).count() >= 1
                            assert page.get_by_text("database timeout", exact=True).count() >= 1
                            target = page.locator(f"#live-tail-span-{TARGET_SPAN_ID}")
                            assert "is-error-focus" in (target.get_attribute("class") or "")
                            assert "目标 span" in target.inner_text()
                            assert all(item["status"] == 200 for item in report["api_responses"])
                            assert any(item["path"] == "/api/traces/live-tail" for item in report["api_responses"])
                            assert any(item["path"] == f"/api/traces/{TRACE_ID}" for item in report["api_responses"])
                            if args.screenshot:
                                args.screenshot.parent.mkdir(parents=True, exist_ok=True)
                                page.screenshot(path=str(args.screenshot), full_page=True)
                                report["screenshot_saved"] = True
                            report["verified_spans"] = [
                                {"span_id": span_id, "visible": page.locator(f"#live-tail-span-{span_id}").is_visible()}
                                for span_id in ("1111111111111111", TARGET_SPAN_ID, "3333333333333333")
                            ]
                            report["fixture_error_visible"] = True
                            report["target_span_focused"] = True
                            context.close()
                        finally:
                            browser.close()
                finally:
                    for label, process in (("Vite", vite_process), ("TraceForge API", api_process)):
                        try:
                            stop_process(process)
                        except (OSError, RuntimeError, subprocess.SubprocessError):
                            errors.append(f"{label} 进程树清理失败，请检查本地进程。")
    except (AssertionError, OSError, RuntimeError, ValueError, subprocess.SubprocessError, PlaywrightError) as exc:
        errors.append(f"{stage}失败（{type(exc).__name__}），原始错误与服务日志未写入报告。")
    except KeyboardInterrupt:
        errors.append("验收已中断。")

    for label, rows in (
        ("浏览器 console.error", report["browser_console_errors"]),
        ("页面 JavaScript 异常", report["page_errors"]),
        ("HTTP 5xx 响应", report["http_5xx_responses"]),
    ):
        if rows:
            errors.append(f"{label}：共 {len(rows)} 条。")

    return finish_report(args.report, report, errors)


if __name__ == "__main__":
    raise SystemExit(main())
