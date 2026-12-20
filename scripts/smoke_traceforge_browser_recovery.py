"""Exercise an imported trace through the local UI in real Chromium."""

from __future__ import annotations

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
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "examples" / "traces" / "investigation-sample.json"
TRACE_ID = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
EXPECTED_SPANS = {"POST /checkout", "SELECT orders", "orders query"}
ARTIFACT_DIR = Path(tempfile.gettempdir()) / "browser-recovery-evidence"
REPORT_PATH = ARTIFACT_DIR / "report.json"
SCREENSHOT_PATH = ARTIFACT_DIR / "screenshot.png"


def sanitize_text(value: object, limit: int = 500) -> str:
    text = str(value)
    text = re.sub(r"(?i)\bbearer\s+[^\s,;]+", "Bearer [REDACTED]", text)
    text = re.sub(
        r"(?i)\b(authorization|api[_-]?key|token|password|secret)\b\s*[:=]\s*"
        r"(?:\"[^\"]*\"|'[^']*'|[^\s,;]+)",
        r"\1=[REDACTED]",
        text,
    )
    text = re.sub(r"(?i)(://)[^/@\s]+:[^/@\s]+@", r"\1[REDACTED]@", text)
    text = re.sub(r"(?:/root|/home|/data|/tmp)/[^\s:'\"]+", "[LOCAL_PATH]", text)
    return text[:limit]


def safe_url(value: str) -> str:
    parsed = urlsplit(value)
    host = parsed.hostname or "unknown-host"
    if parsed.port is not None:
        host = f"{host}:{parsed.port}"
    return sanitize_text(f"{parsed.scheme}://{host}{parsed.path or '/'}", 300)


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


def wait_for_service(process: subprocess.Popen, base_url: str) -> None:
    deadline = time.monotonic() + 30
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
    raise RuntimeError("TraceForge service did not become healthy within 30 seconds")


def browser_smoke(base_url: str, evidence: dict) -> None:
    from playwright.sync_api import sync_playwright

    def append_event(name: str, entry: dict) -> None:
        values = evidence["browser_events"][name]
        if len(values) < 50:
            values.append(entry)

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--no-sandbox"])
        page = None
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 1000})
            page.set_default_timeout(20_000)
            page.on(
                "console",
                lambda message: append_event(
                    "console_errors", {"message": sanitize_text(message.text)}
                ) if message.type == "error" else None,
            )
            page.on(
                "pageerror",
                lambda error: append_event(
                    "page_errors", {"message": sanitize_text(error.message)}
                ),
            )
            page.on(
                "requestfailed",
                lambda req: append_event(
                    "failed_requests",
                    {
                        "url": safe_url(req.url),
                        "failure": sanitize_text(req.failure or "unknown request failure"),
                    },
                ),
            )
            page.on(
                "response",
                lambda response: append_event(
                    "http_5xx", {"status": response.status, "url": safe_url(response.url)}
                ) if response.status >= 500 else None,
            )

            response = page.goto(f"{base_url}/?view=service_map", wait_until="domcontentloaded")
            assert response is not None and response.status == 200, "frontend did not load successfully"
            search = page.locator('section[aria-label="请求搜索"]')
            search.wait_for(state="visible")
            open_timeline = search.get_by_role("button", name="查看时间线")
            open_timeline.wait_for(state="visible")
            open_timeline.click()

            detail = page.locator("#trace-detail")
            detail.wait_for(state="visible")
            trace_heading = detail.locator("h3")
            trace_heading.wait_for(state="visible")
            assert trace_heading.inner_text().strip() == TRACE_ID, "opened trace ID did not match imported fixture"

            waterfall = detail.locator('section[aria-label="链路瀑布图"]')
            waterfall.wait_for(state="visible")
            span_bars = waterfall.locator(".trace-waterfall-span-bar")
            assert span_bars.count() == len(EXPECTED_SPANS), "visible timeline span count did not match fixture"
            span_names = set(
                name.strip()
                for name in waterfall.locator(".trace-waterfall-span-select strong").all_text_contents()
            )
            assert span_names == EXPECTED_SPANS, f"visible span names did not match fixture: {span_names}"

            span_bars.first.click()
            span_detail = page.locator('aside[aria-label="跨度详情"]')
            span_detail.wait_for(state="visible")
            assert "Span ID：1111111111111111" in span_detail.inner_text(), "selected span detail was not visible"

            evidence.update(
                {
                    "frontend_loaded": True,
                    "request_search_visible": True,
                    "timeline_opened_from_request_search": True,
                    "opened_trace_id": TRACE_ID,
                    "visible_span_count": span_bars.count(),
                    "visible_span_names": sorted(span_names),
                    "clicked_span_detail_visible": True,
                }
            )
        finally:
            if page is not None:
                try:
                    page.screenshot(path=str(SCREENSHOT_PATH), full_page=True)
                    evidence["screenshot_saved"] = True
                except Exception as exc:
                    evidence["screenshot_error"] = sanitize_text(type(exc).__name__)
            browser.close()


def main() -> int:
    ARTIFACT_DIR.mkdir(parents=True, exist_ok=True)
    evidence = {
        "status": "failed",
        "verified_at_utc": datetime.now(UTC).isoformat(),
        "fixture": FIXTURE.name,
        "browser": "Chromium",
        "browser_events": {
            "console_errors": [],
            "page_errors": [],
            "failed_requests": [],
            "http_5xx": [],
        },
        "span_events_present": False,
        "span_event_rendering_tested": False,
        "artifacts": {"report": str(REPORT_PATH), "screenshot": str(SCREENSHOT_PATH)},
    }
    process = None
    try:
        fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
        port = choose_port()
        base_url = f"http://127.0.0.1:{port}"
        with tempfile.TemporaryDirectory(prefix="traceforge-browser-recovery-") as data_dir:
            env = os.environ.copy()
            for name in (
                "TRACEFORGE_API_KEY",
                "TRACEFORGE_API_TOKEN",
                "TRACEFORGE_BASE_URL",
                "TRACEFORGE_MODEL",
            ):
                env.pop(name, None)
            env.update(
                {
                    "TRACEFORGE_DATA_DIR": data_dir,
                    "TRACEFORGE_ALLOWED_ROOTS": "[]",
                    "TRACEFORGE_DEMO_ONLY": "1",
                    "TRACEFORGE_API_KEY": "",
                    "TRACEFORGE_API_TOKEN": "",
                }
            )
            process = subprocess.Popen(
                [sys.executable, "-m", "traceforge", "serve", "--host", "127.0.0.1", "--port", str(port)],
                cwd=ROOT,
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            wait_for_service(process, base_url)

            import_status, imported_bytes = request(
                base_url, "/api/traces/import", method="POST", body=fixture
            )
            imported = json.loads(imported_bytes)
            assert import_status == 201 and imported.get("accepted") == 3, "fixture import was incomplete"
            assert imported.get("rejected") == 0, "fixture import rejected one or more spans"
            detail_status, imported_detail = get_json(base_url, f"/api/traces/{TRACE_ID}")
            assert detail_status == 200, "imported trace detail could not be retrieved"
            spans = imported_detail.get("spans", [])
            assert len(spans) == 3, "imported trace did not contain three spans"
            evidence["span_events_present"] = any(span.get("events") for span in spans)
            assert not evidence["span_events_present"], "fixture unexpectedly contains span events"
            evidence["imported_span_count"] = len(spans)
            evidence["import_accepted"] = imported.get("accepted")
            evidence["import_rejected"] = imported.get("rejected")

            browser_smoke(base_url, evidence)
            if not evidence.get("screenshot_saved"):
                raise AssertionError("browser screenshot could not be saved")
        if any(evidence["browser_events"].values()):
            raise AssertionError("browser reported console, page, request, or HTTP 5xx errors")
        evidence["status"] = "passed"
    except Exception as exc:
        evidence["failure"] = sanitize_text(f"{type(exc).__name__}: {exc}", 1000)
    finally:
        if process is not None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        REPORT_PATH.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(json.dumps(evidence, ensure_ascii=False, indent=2))
    return 0 if evidence["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
