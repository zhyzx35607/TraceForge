"""通过本地正式服务和 Chromium 页面验证导入的追踪样例。"""

from __future__ import annotations

import argparse
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import traceback
from datetime import UTC, datetime
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request, urlopen

try:
    from playwright.sync_api import Error as PlaywrightError
except ImportError:

    class PlaywrightError(Exception):
        pass

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "examples" / "traces" / "investigation-sample.json"
TRACE_ID = "a" * 32
EXPECTED_SPANS = {
    "1111111111111111": {
        "name": "POST /checkout",
        "service": "checkout-api",
        "attribute": ("http.status_code", "200"),
        "error": False,
    },
    "2222222222222222": {
        "name": "SELECT orders",
        "service": "checkout-api",
        "attribute": ("peer.service", "orders-db"),
        "error": True,
    },
    "3333333333333333": {
        "name": "orders query",
        "service": "checkout-api",
        "attribute": ("db.system", "postgresql"),
        "error": True,
    },
}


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
        return int(sock.getsockname()[1])


def wait_for_service(process: subprocess.Popen, base_url: str) -> dict:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"TraceForge 服务启动时退出（退出码 {process.returncode}）")
        try:
            status, health = get_json(base_url, "/api/health")
            if status == 200 and health.get("status") == "ok":
                return health
        except (OSError, URLError, TimeoutError, json.JSONDecodeError):
            pass
        time.sleep(0.2)
    raise RuntimeError("TraceForge 服务未在 30 秒内就绪")


def verify_http(base_url: str, fixture: dict) -> dict:
    import_status, import_body = request(base_url, "/api/traces/import", method="POST", body=fixture)
    imported = json.loads(import_body)
    assert import_status == 201 and imported.get("accepted") == len(EXPECTED_SPANS), imported
    trace_status, trace = get_json(base_url, f"/api/traces/{TRACE_ID}")
    assert trace_status == 200 and trace["trace_id"] == TRACE_ID, trace
    spans = {span["span_id"]: span for span in trace["spans"]}
    assert set(spans) == set(EXPECTED_SPANS), spans
    for span_id, expected in EXPECTED_SPANS.items():
        span = spans[span_id]
        attributes = span.get("attributes", [])
        if isinstance(attributes, list):
            attributes = {item["key"]: item.get("value") for item in attributes if isinstance(item, dict)}
        assert span["name"] == expected["name"], span
        assert span["service"] == expected["service"], span
        assert span["error"] is expected["error"], span
        attribute_key, attribute_value = expected["attribute"]
        assert str(attributes.get(attribute_key)) == attribute_value, span
    service_map_status, service_map = get_json(
        base_url, f"/api/service-map?trace_id={TRACE_ID}"
    )
    assert service_map_status == 200 and service_map["span_count"] == len(EXPECTED_SPANS), service_map

    return {
        "import_status": import_status,
        "imported_spans": imported["accepted"],
        "trace_id": trace["trace_id"],
        "span_details": [
            {
                "span_id": span_id,
                "name": expected["name"],
                "service": expected["service"],
                "error": expected["error"],
                "attribute": {expected["attribute"][0]: expected["attribute"][1]},
            }
            for span_id, expected in EXPECTED_SPANS.items()
        ],
        "trace_status": trace_status,
        "service_map_status": service_map_status,
    }


def verify_browser(base_url: str, artifacts_dir: Path, chromium_executable: Path | None) -> dict:
    try:
        from playwright.sync_api import expect, sync_playwright
    except ImportError as exc:
        raise RuntimeError("运行此冒烟验证需要安装 Python Playwright") from exc

    page_errors: list[str] = []
    console_errors: list[str] = []
    http_responses: list[dict] = []
    http_5xx: list[dict] = []
    screenshots: dict[str, str] = {}
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            headless=True,
            executable_path=str(chromium_executable) if chromium_executable else None,
            args=["--no-sandbox", f"--disk-cache-dir={artifacts_dir / 'browser-cache'}"],
        )
        page = browser.new_page(viewport={"width": 1440, "height": 1050}, device_scale_factor=1)
        page.on("pageerror", lambda error: page_errors.append(str(error)))

        def record_console_error(message) -> None:
            if message.type == "error":
                console_errors.append(message.text)

        def record_response(response) -> None:
            record = {"url": response.url, "status": response.status}
            http_responses.append(record)
            if response.status >= 500:
                http_5xx.append(record)

        page.on("console", record_console_error)
        page.on("response", record_response)
        try:
            response = page.goto(
                f"{base_url}/?view=service_map&trace_id={TRACE_ID}#trace-detail",
                wait_until="domcontentloaded",
                timeout=30000,
            )
            assert response and response.status == 200, "服务拓扑页面未返回 HTTP 200"
            trace_detail = page.locator("#trace-detail")
            trace_detail.wait_for(timeout=30000)
            waterfall = page.locator('section[aria-label="链路瀑布图"]')
            waterfall.wait_for(timeout=30000)
            for expected in EXPECTED_SPANS.values():
                page.get_by_role("button", name=f"查看 {expected['name']} 详情").wait_for(timeout=30000)

            page.screenshot(path=str(artifacts_dir / "service-map-trace.png"), full_page=True)
            screenshots["service_map_trace"] = str(artifacts_dir / "service-map-trace.png")
            span_screenshots = {}
            for span_id, expected in EXPECTED_SPANS.items():
                page.get_by_role("button", name=f"查看 {expected['name']} 详情").click()
                detail_panel = page.locator('aside[aria-label="跨度详情"]')
                detail_panel.wait_for(timeout=30000)
                attribute_key, attribute_value = expected["attribute"]
                for expected_text in (expected["name"], expected["service"], span_id, attribute_key, attribute_value):
                    expect(detail_panel).to_contain_text(expected_text, timeout=30000)
                screenshot_path = artifacts_dir / f"span-detail-{span_id}.png"
                page.screenshot(path=str(screenshot_path), full_page=True)
                span_screenshots[span_id] = str(screenshot_path)

            assert not page_errors, page_errors
            assert not console_errors, console_errors
            assert not http_5xx, http_5xx
            return {
                "browser": "Chromium",
                "chromium_executable": str(chromium_executable) if chromium_executable else "Playwright 默认路径",
                "trace_detail_loaded": True,
                "opened_trace_id": TRACE_ID,
                "opened_span_details": [
                    {"span_id": span_id, "name": expected["name"]}
                    for span_id, expected in EXPECTED_SPANS.items()
                ],
                "browser_page_errors": page_errors,
                "browser_console_errors": console_errors,
                "browser_http_5xx": http_5xx,
                "browser_events_log": str(artifacts_dir / "browser-events.json"),
                "screenshots": screenshots,
                "span_detail_screenshots": span_screenshots,
            }
        finally:
            (artifacts_dir / "browser-events.json").write_text(
                json.dumps(
                    {
                        "page_errors": page_errors,
                        "console_errors": console_errors,
                        "http_5xx": http_5xx,
                        "http_responses": http_responses,
                    },
                    ensure_ascii=False,
                    indent=2,
                ) + "\n",
                encoding="utf-8",
            )
            browser.close()


def run_smoke(artifacts_dir: Path, fixture: dict, chromium_executable: Path | None) -> dict:
    port = choose_port()
    base_url = f"http://127.0.0.1:{port}"
    server_data_dir = artifacts_dir / "server-data"
    server_data_dir.mkdir()
    env = os.environ.copy()
    for name in ("TRACEFORGE_API_KEY", "TRACEFORGE_API_TOKEN", "TRACEFORGE_BASE_URL", "TRACEFORGE_MODEL"):
        env.pop(name, None)
    env.update(
        {
            "TRACEFORGE_DATA_DIR": str(server_data_dir),
            "TRACEFORGE_ALLOWED_ROOTS": "[]",
            "TRACEFORGE_DEMO_ONLY": "1",
            "TRACEFORGE_API_KEY": "",
            "TRACEFORGE_API_TOKEN": "",
        }
    )

    stdout_path = artifacts_dir / "service.stdout.log"
    stderr_path = artifacts_dir / "service.stderr.log"
    with stdout_path.open("w", encoding="utf-8") as stdout, stderr_path.open("w", encoding="utf-8") as stderr:
        process = subprocess.Popen(
            [sys.executable, "-m", "traceforge", "serve", "--host", "127.0.0.1", "--port", str(port)],
            cwd=ROOT,
            env=env,
            stdout=stdout,
            stderr=stderr,
        )
        try:
            health = wait_for_service(process, base_url)
            page_status, page_body = request(base_url, "/?view=service_map")
            page = page_body.decode("utf-8")
            assert page_status == 200 and '<div id="root"></div>' in page, "请先在 web/ 下运行 npm run build"
            bundle_match = re.search(r'<script[^>]+src="([^"]+\.js)"', page)
            assert bundle_match, "已构建的前端页面没有 JavaScript bundle"
            bundle_status, _ = request(base_url, bundle_match.group(1))
            assert bundle_status == 200, "构建好的前端 JavaScript 资源无法加载"

            http = verify_http(base_url, fixture)
            browser = verify_browser(base_url, artifacts_dir, chromium_executable)
            return {
                "status": "passed",
                "verified_at_utc": datetime.now(UTC).isoformat(),
                "fixture_mode": "replay",
                "source_fixture": "examples/traces/investigation-sample.json",
                "limitations": [
                    "此样例验证三条调用跨度及其属性详情，未覆盖 OTLP events。"
                ],
                "service": {
                    "health_status": health["status"],
                    "page_status": page_status,
                    "bundle_status": bundle_status,
                    **http,
                },
                "browser": browser,
            }
        finally:
            if process.poll() is None:
                process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--artifacts-dir",
        type=Path,
        help="持久化输出目录，默认在 TMPDIR 下创建唯一目录",
    )
    parser.add_argument(
        "--chromium-executable",
        type=Path,
        help="复用已有 Chromium 可执行文件，默认使用 Playwright 配套浏览器",
    )
    args = parser.parse_args()
    if args.artifacts_dir:
        artifacts_dir = args.artifacts_dir.expanduser().resolve()
        artifacts_dir.mkdir(parents=True, exist_ok=False)
    else:
        temp_root = Path(os.environ.get("TMPDIR", tempfile.gettempdir())).expanduser()
        artifacts_dir = Path(tempfile.mkdtemp(prefix="traceforge-current-ci-recovery-", dir=temp_root)).resolve()

    report_path = artifacts_dir / "report.json"
    report: dict = {
        "status": "failed",
        "artifacts_dir": str(artifacts_dir),
        "service_stdout_log": str(artifacts_dir / "service.stdout.log"),
        "service_stderr_log": str(artifacts_dir / "service.stderr.log"),
    }
    try:
        fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
        report.update(run_smoke(artifacts_dir, fixture, args.chromium_executable))
        report["status"] = "passed"
    except (
        AssertionError,
        ImportError,
        KeyError,
        OSError,
        PlaywrightError,
        RuntimeError,
        TimeoutError,
        TypeError,
        ValueError,
        subprocess.SubprocessError,
    ) as exc:
        report["error"] = str(exc)
        report["traceback"] = traceback.format_exc()
    report["artifacts_dir"] = str(artifacts_dir)
    report["report_path"] = str(report_path)
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
