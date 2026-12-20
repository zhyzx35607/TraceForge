"""Exercise an imported trace through Vite in real Chromium."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from datetime import UTC, datetime
from pathlib import Path
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "examples" / "traces" / "investigation-sample.json"
TRACE_ID = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
SENTINEL = "TRACEFORGE-SYNTHETIC-SENSITIVE-SENTINEL-9F31"
BACKEND_URL = "http://127.0.0.1:8710"
FRONTEND_URL = "http://127.0.0.1:5173"
ARTIFACT_DIR = Path(tempfile.gettempdir()) / "browser-recovery-evidence"
REPORT_PATH = ARTIFACT_DIR / "report.json"
SCREENSHOT_PATH = ARTIFACT_DIR / "screenshot.png"


def sanitize_text(value: object, limit: int = 500) -> str:
    text = str(value).replace(SENTINEL, "[SENSITIVE_REDACTED]")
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


class BoundedProcessLog:
    def __init__(self, process: subprocess.Popen, label: str):
        self.label = label
        self._lines: deque[str] = deque(maxlen=40)
        self._lock = threading.Lock()
        self._reader = threading.Thread(target=self._read, args=(process,), daemon=True)
        self._reader.start()

    def _read(self, process: subprocess.Popen) -> None:
        if process.stdout is None:
            return
        for line in iter(process.stdout.readline, ""):
            safe_line = sanitize_text(line.rstrip(), 600)
            with self._lock:
                self._lines.append(safe_line)

    def snapshot(self) -> list[str]:
        with self._lock:
            return list(self._lines)

    def finish(self) -> list[str]:
        self._reader.join(timeout=1)
        return self.snapshot()


def wait_for_backend(process: subprocess.Popen, base_url: str) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"TraceForge backend exited during startup ({process.returncode})")
        try:
            status, health = get_json(base_url, "/api/health")
            if status == 200 and health.get("status") == "ok":
                return
        except (OSError, URLError, TimeoutError, json.JSONDecodeError):
            pass
        time.sleep(0.2)
    raise RuntimeError("TraceForge backend did not become healthy within 30 seconds")


def wait_for_frontend(process: subprocess.Popen, frontend_url: str) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"Vite frontend exited during startup ({process.returncode})")
        try:
            with urlopen(frontend_url, timeout=3) as response:
                if response.status == 200:
                    return
        except (OSError, URLError, TimeoutError):
            pass
        time.sleep(0.2)
    raise RuntimeError("Vite frontend did not become ready within 30 seconds")


def fixture_expectations(fixture: dict) -> tuple[list[dict], dict, dict[str, object]]:
    spans = [
        span
        for resource in fixture.get("resourceSpans", [])
        for scope in resource.get("scopeSpans", [])
        for span in scope.get("spans", [])
    ]
    events = [
        (span, event)
        for span in spans
        for event in span.get("events", [])
        if isinstance(event, dict)
    ]
    if len(spans) != 3:
        raise AssertionError(f"fixture should contain exactly three spans, found {len(spans)}")
    if len(events) != 1:
        raise AssertionError(f"fixture should contain exactly one span event, found {len(events)}")
    event_span, event = events[0]
    raw_attributes = event.get("attributes", [])
    expected_attributes = {
        item["key"]: next(iter(item["value"].values()))
        for item in raw_attributes
        if isinstance(item, dict)
        and isinstance(item.get("key"), str)
        and isinstance(item.get("value"), dict)
        and item["value"]
    }
    return spans, event, {
        "span_names": sorted({span["name"] for span in spans}),
        "event_span_id": event_span["spanId"],
        "event_span_name": event_span["name"],
        "event_name": event.get("name", ""),
        "event_attributes": expected_attributes,
    }


def browser_smoke(frontend_url: str, evidence: dict, expectations: dict[str, object]) -> None:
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

            response = page.goto(f"{frontend_url}/?view=service_map", wait_until="domcontentloaded")
            assert response is not None and response.status == 200, "Vite frontend did not load successfully"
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
            assert span_bars.count() == 3, "visible timeline span count did not match fixture"
            raw_span_names = set(expectations["span_names"])
            rendered_span_names = {
                name.strip()
                for name in waterfall.locator(".trace-waterfall-span-select strong").all_text_contents()
            }
            assert rendered_span_names == raw_span_names, (
                f"visible span names did not match raw fixture: {rendered_span_names}"
            )
            assert "ERROR" in waterfall.inner_text(), "timeline did not show an ERROR status"

            event_span_name = str(expectations["event_span_name"])
            event_span_button = waterfall.get_by_role("button", name=f"查看 {event_span_name} 详情")
            event_span_button.click()
            span_detail = page.locator('aside[aria-label="跨度详情"]')
            span_detail.wait_for(state="visible")
            span_detail_text = span_detail.inner_text()
            event_span_id = str(expectations["event_span_id"])
            assert f"Span ID：{event_span_id}" in span_detail_text, "event-bearing span details were not selected"

            event_section = span_detail.locator(".trace-waterfall-events")
            event_section.wait_for(state="visible")
            event_text = event_section.inner_text()
            assert str(expectations["event_name"]) in event_text, "rendered span event name did not match fixture"
            for key, value in expectations["event_attributes"].items():
                assert key in event_text and str(value) in event_text, (
                    f"rendered span event attribute was missing: {key}"
                )
            page_text = page.locator("body").inner_text()
            page_html = page.content()
            evidence["sensitive_sentinel_absent_from_page_text"] = SENTINEL not in page_text
            evidence["sensitive_sentinel_absent_from_page_html"] = SENTINEL not in page_html
            assert evidence["sensitive_sentinel_absent_from_page_text"], "sensitive fixture sentinel appeared in page text"
            assert evidence["sensitive_sentinel_absent_from_page_html"], "sensitive fixture sentinel appeared in page HTML"
            assert "database timeout" in event_text, "span event did not show the fixture error message"

            evidence.update(
                {
                    "frontend_http_status": response.status,
                    "request_search_visible": True,
                    "timeline_opened_from_request_search": True,
                    "opened_trace_id": TRACE_ID,
                    "visible_span_count": span_bars.count(),
                    "raw_fixture_span_names": sorted(raw_span_names),
                    "visible_span_names": sorted(rendered_span_names),
                    "event_span_selected_id": event_span_id,
                    "event_span_selected_name": event_span_name,
                    "event_rendering_status": "rendered",
                    "span_event_rendering_tested": True,
                    "error_status_visible": True,
                    "database_timeout_visible": True,
                    "clicked_span_detail_visible": True,
                }
            )
        finally:
            if page is not None:
                evidence["screenshot_attempted"] = True
                try:
                    page.screenshot(path=str(SCREENSHOT_PATH), full_page=True)
                    screenshot = SCREENSHOT_PATH.read_bytes()
                    screenshot_safe = SENTINEL.encode("utf-8") not in screenshot
                    evidence["sensitive_sentinel_absent_from_screenshot"] = screenshot_safe
                    if not screenshot_safe:
                        SCREENSHOT_PATH.unlink(missing_ok=True)
                        evidence["screenshot_saved"] = False
                        evidence["screenshot_error"] = "sensitive fixture sentinel detected; screenshot removed"
                    else:
                        evidence["screenshot_saved"] = True
                except Exception as exc:
                    evidence["screenshot_saved"] = False
                    evidence["screenshot_error"] = sanitize_text(type(exc).__name__)
            browser.close()


def attempt_fallback_screenshot(evidence: dict) -> None:
    from playwright.sync_api import sync_playwright

    evidence["screenshot_attempted"] = True
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, args=["--no-sandbox"])
            try:
                page = browser.new_page(viewport={"width": 1440, "height": 1000})
                page.screenshot(path=str(SCREENSHOT_PATH), full_page=True)
                screenshot_safe = SENTINEL.encode("utf-8") not in SCREENSHOT_PATH.read_bytes()
                evidence["sensitive_sentinel_absent_from_screenshot"] = screenshot_safe
                if not screenshot_safe:
                    SCREENSHOT_PATH.unlink(missing_ok=True)
                    evidence["screenshot_saved"] = False
                    evidence["screenshot_error"] = "sensitive fixture sentinel detected; screenshot removed"
                else:
                    evidence["screenshot_saved"] = True
            finally:
                browser.close()
    except Exception as exc:
        evidence["screenshot_saved"] = False
        evidence["screenshot_error"] = sanitize_text(type(exc).__name__)


def stop_process(process: subprocess.Popen | None) -> None:
    if process is None or process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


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
        "event_rendering_status": "not tested",
        "artifacts": {"report": REPORT_PATH.name, "screenshot": SCREENSHOT_PATH.name},
        "process_diagnostics": {"backend": [], "frontend": []},
    }
    backend = None
    frontend = None
    backend_logs = None
    frontend_logs = None
    try:
        fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
        raw_spans, raw_event, expectations = fixture_expectations(fixture)
        if any(SENTINEL not in json.dumps(resource) for resource in fixture.get("resourceSpans", [])):
            raise AssertionError("synthetic sensitive sentinel was not present in the fixture")
        evidence.update(
            {
                "raw_fixture_span_names": expectations["span_names"],
                "raw_event_span_id": expectations["event_span_id"],
                "raw_event_span_name": expectations["event_span_name"],
                "raw_event_name": expectations["event_name"],
                "raw_event_attributes": expectations["event_attributes"],
                "fixture_span_count": len(raw_spans),
            }
        )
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
            backend = subprocess.Popen(
                [sys.executable, "-m", "traceforge", "serve", "--host", "127.0.0.1", "--port", "8710"],
                cwd=ROOT,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
            )
            backend_logs = BoundedProcessLog(backend, "backend")
            wait_for_backend(backend, BACKEND_URL)

            frontend = subprocess.Popen(
                ["npm", "run", "dev", "--", "--host", "127.0.0.1", "--port", "5173", "--strictPort"],
                cwd=ROOT / "web",
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
            )
            frontend_logs = BoundedProcessLog(frontend, "frontend")
            wait_for_frontend(frontend, FRONTEND_URL)

            import_status, imported_bytes = request(
                BACKEND_URL, "/api/traces/import", method="POST", body=fixture
            )
            imported = json.loads(imported_bytes)
            assert import_status == 201 and imported.get("accepted") == 3, "fixture import was incomplete"
            assert imported.get("rejected") == 0, "fixture import rejected one or more spans"
            detail_status, imported_detail = get_json(BACKEND_URL, f"/api/traces/{TRACE_ID}")
            assert detail_status == 200, "imported trace detail could not be retrieved"
            spans = imported_detail.get("spans", [])
            assert len(spans) == 3, "imported trace did not contain exactly three spans"
            evidence["span_events_present"] = any(span.get("events") for span in spans)
            assert evidence["span_events_present"], "imported trace detail omitted fixture span events"
            event_span = next(
                (span for span in spans if span.get("span_id") == expectations["event_span_id"]),
                None,
            )
            assert event_span is not None, "imported trace detail omitted the event-bearing span"
            imported_events = event_span.get("events", [])
            imported_event = next(
                (
                    event
                    for event in imported_events
                    if isinstance(event, dict) and event.get("name") == expectations["event_name"]
                ),
                None,
            )
            assert imported_event is not None, "imported trace detail did not preserve the fixture event content"
            imported_event_attributes = {
                attribute["key"]: attribute.get("value")
                for attribute in imported_event.get("attributes", [])
                if isinstance(attribute, dict) and isinstance(attribute.get("key"), str)
            }
            assert imported_event_attributes == expectations["event_attributes"], (
                "imported trace detail did not preserve the fixture event content"
            )
            evidence["event_rendering_status"] = "available for UI verification"
            evidence["imported_span_count"] = len(spans)
            evidence["import_accepted"] = imported.get("accepted")
            evidence["import_rejected"] = imported.get("rejected")
            evidence["backend_http_status"] = detail_status

            browser_smoke(FRONTEND_URL, evidence, expectations)

        if any(evidence["browser_events"].values()):
            raise AssertionError("browser reported console, page, request, or HTTP 5xx errors")
        if not evidence.get("screenshot_saved"):
            raise AssertionError("browser screenshot could not be saved")
        evidence["status"] = "passed"
    except Exception as exc:
        evidence["failure"] = sanitize_text(f"{type(exc).__name__}: {exc}", 1000)
    finally:
        stop_process(frontend)
        stop_process(backend)
        if backend_logs is not None:
            evidence["process_diagnostics"]["backend"] = backend_logs.finish()
        if frontend_logs is not None:
            evidence["process_diagnostics"]["frontend"] = frontend_logs.finish()
        if not evidence.get("screenshot_attempted"):
            attempt_fallback_screenshot(evidence)
        diagnostics = json.dumps(
            {"browser_events": evidence["browser_events"], "process_diagnostics": evidence["process_diagnostics"], "failure": evidence.get("failure", "")},
            ensure_ascii=False,
        )
        evidence["sensitive_sentinel_absent_from_diagnostics"] = SENTINEL not in diagnostics
        evidence["sensitive_sentinel_absent_from_report"] = SENTINEL not in json.dumps(evidence, ensure_ascii=False)
        if not evidence["sensitive_sentinel_absent_from_diagnostics"]:
            evidence["status"] = "failed"
            evidence["failure"] = "sensitive fixture sentinel appeared in captured diagnostics"
        if not evidence["sensitive_sentinel_absent_from_report"]:
            evidence["status"] = "failed"
            evidence["failure"] = "sensitive fixture sentinel appeared in report evidence"
        report_text = json.dumps(evidence, ensure_ascii=False, indent=2) + "\n"
        if SENTINEL in report_text:
            report_text = report_text.replace(SENTINEL, "[SENSITIVE_REDACTED]")
            evidence["status"] = "failed"
            evidence["failure"] = "sensitive fixture sentinel was redacted from report evidence"
            evidence["sensitive_sentinel_absent_from_report"] = False
            report_text = json.dumps(evidence, ensure_ascii=False, indent=2) + "\n"
        REPORT_PATH.write_text(report_text, encoding="utf-8")
        if SENTINEL.encode("utf-8") in REPORT_PATH.read_bytes():
            evidence["status"] = "failed"
            evidence["failure"] = "sensitive fixture sentinel remained in report JSON"
            evidence["sensitive_sentinel_absent_from_report"] = False
            REPORT_PATH.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(json.dumps(evidence, ensure_ascii=False, indent=2))
    return 0 if evidence["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
