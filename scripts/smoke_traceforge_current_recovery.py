"""Exercise the local TraceForge service-map recovery path in Chromium."""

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
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
FIXTURE = ROOT / "examples" / "error-groups" / "repeated-errors.json"
TRACE_ID = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
EXPECTED_SPAN_IDS = ("0000000000000001", "0000000000000002", "0000000000000003")
PLAYWRIGHT_CACHE = Path("/root/.cache/ms-playwright")


def choose_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def wait_for_http(url: str, process: subprocess.Popen[bytes], label: str) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"{label} exited during startup with code {process.returncode}")
        try:
            with urlopen(url, timeout=2) as response:
                if response.status == 200:
                    return
        except (OSError, URLError, TimeoutError):
            time.sleep(0.2)
    raise RuntimeError(f"{label} did not become ready within 30 seconds")


def stop_process(process: subprocess.Popen[bytes] | None) -> None:
    if process is None or process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def main() -> int:
    if not FIXTURE.is_file():
        raise FileNotFoundError(FIXTURE)
    if not PLAYWRIGHT_CACHE.is_dir():
        raise RuntimeError(f"Required cached Chromium directory is missing: {PLAYWRIGHT_CACHE}")

    suffix = f"{datetime.now(UTC):%Y%m%dT%H%M%SZ}-{os.getpid()}"
    artifact_dir = Path(tempfile.gettempdir())
    screenshot_path = artifact_dir / f"traceforge-current-recovery-{suffix}.png"
    report_path = artifact_dir / f"traceforge-current-recovery-{suffix}.json"
    report: dict[str, object] = {
        "status": "failed",
        "trace_id": TRACE_ID,
        "page_errors": [],
        "console_errors": [],
        "http_5xx": [],
        "artifacts": {"screenshot": str(screenshot_path), "report": str(report_path)},
    }
    api_process: subprocess.Popen[bytes] | None = None
    web_process: subprocess.Popen[bytes] | None = None
    failure: str | None = None

    try:
        api_port = choose_port()
        web_port = choose_port()
        while web_port == api_port:
            web_port = choose_port()
        api_url = f"http://127.0.0.1:{api_port}"
        web_url = f"http://127.0.0.1:{web_port}"
        report.update({"api_port": api_port, "web_port": web_port})

        with tempfile.TemporaryDirectory(prefix="traceforge-current-recovery-") as raw_data_dir:
            api_env = {
                **os.environ,
                "TRACEFORGE_DATA_DIR": raw_data_dir,
                "TRACEFORGE_ALLOWED_ROOTS": "[]",
                "TRACEFORGE_DEMO_ONLY": "1",
                "TRACEFORGE_API_KEY": "",
                "TRACEFORGE_API_TOKEN": "",
            }
            api_process = subprocess.Popen(
                [sys.executable, "-m", "traceforge", "serve", "--host", "127.0.0.1", "--port", str(api_port)],
                cwd=ROOT,
                env=api_env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            wait_for_http(f"{api_url}/api/health", api_process, "TraceForge API")

            web_env = {**os.environ, "TRACEFORGE_API_TARGET": api_url}
            web_process = subprocess.Popen(
                ["npm", "run", "dev", "--", "--host", "127.0.0.1", "--port", str(web_port)],
                cwd=WEB,
                env=web_env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            wait_for_http(web_url, web_process, "Vite frontend")

            os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(PLAYWRIGHT_CACHE)
            from playwright.sync_api import sync_playwright

            with sync_playwright() as playwright:
                executable = Path(playwright.chromium.executable_path).resolve()
                if PLAYWRIGHT_CACHE.resolve() not in executable.parents or not executable.is_file():
                    raise RuntimeError(f"Playwright Chromium is not available in {PLAYWRIGHT_CACHE}: {executable}")
                report["browser_executable"] = str(executable)
                browser = playwright.chromium.launch(executable_path=str(executable), headless=True)
                page = browser.new_page(viewport={"width": 1440, "height": 1000})
                page.on("pageerror", lambda error: report["page_errors"].append(str(error)))
                page.on("console", lambda message: report["console_errors"].append(message.text)
                        if message.type == "error" else None)
                page.on("response", lambda response: report["http_5xx"].append(
                    {"status": response.status, "url": response.url}) if response.status >= 500 else None)
                try:
                    page.goto(f"{web_url}/?view=service_map", wait_until="networkidle", timeout=30_000)
                    page.get_by_label("选择 OTLP JSON 文件").set_input_files(str(FIXTURE))
                    page.locator(".service-map-success").wait_for(state="visible", timeout=15_000)

                    trace_item = page.locator("article.trace-search-item").filter(has_text=TRACE_ID)
                    trace_item.wait_for(state="visible", timeout=15_000)
                    trace_item.locator("button").filter(has_text="打开").click()
                    detail_heading = page.locator("#trace-detail h3")
                    detail_heading.wait_for(state="visible", timeout=10_000)
                    if detail_heading.inner_text().strip() != TRACE_ID:
                        raise AssertionError(f"Opened unexpected trace: {detail_heading.inner_text()!r}")

                    waterfall = page.locator('section.trace-waterfall[aria-label="链路瀑布图"]')
                    waterfall.wait_for(state="visible", timeout=10_000)
                    rows = waterfall.locator(".trace-waterfall-chart-row")
                    rows.first.wait_for(state="visible", timeout=10_000)
                    row_ids = [rows.nth(index).get_attribute("id") for index in range(rows.count())]
                    missing_span_ids = [span_id for span_id in EXPECTED_SPAN_IDS
                                        if not any(row_id and row_id.endswith(f"-span-{span_id}") for row_id in row_ids)]
                    if missing_span_ids:
                        raise AssertionError(f"Waterfall is missing expected span IDs: {missing_span_ids}; rows={row_ids}")

                    report["checks"] = {
                        "import_status": page.locator(".service-map-success").inner_text().strip(),
                        "trace_search_result": TRACE_ID,
                        "detail_trace_id": detail_heading.inner_text().strip(),
                        "waterfall_row_count": len(row_ids),
                        "waterfall_row_ids": row_ids,
                    }
                    page.locator("#trace-detail").scroll_into_view_if_needed()
                    page.screenshot(path=str(screenshot_path), full_page=True)
                finally:
                    browser.close()

        if report["page_errors"] or report["console_errors"] or report["http_5xx"]:
            raise AssertionError("Browser reported page errors, console errors, or HTTP 5xx responses")
        report["status"] = "passed"
    except Exception as error:
        failure = f"{type(error).__name__}: {error}"
        report["failure"] = failure
    finally:
        stop_process(web_process)
        stop_process(api_process)
        if not screenshot_path.exists():
            report["artifacts"] = {"screenshot": None, "report": str(report_path)}
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
