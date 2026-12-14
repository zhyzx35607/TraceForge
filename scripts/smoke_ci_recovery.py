"""Verify the trace import, request search, and waterfall UI against a local service.

Run with ``python scripts/smoke_ci_recovery.py``. The smoke imports the fixed
``examples/traces/investigation-sample.json`` fixture, checks a filtered request
search and trace detail, then opens the waterfall in Chromium and saves a
screenshot. It writes ``evidence.json`` and ``service-map-waterfall.png`` under
``$TMPDIR`` by default. Use ``--evidence-dir`` to choose another artifact folder.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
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
FIXTURE_PATH = Path("examples/traces/investigation-sample.json")
FIXTURE = ROOT / FIXTURE_PATH
LOCAL_PLAYWRIGHT_MODULE = ROOT / ".factory-tmp" / "node_modules" / "playwright" / "index.mjs"
LOCAL_PLAYWRIGHT_BROWSERS = ROOT / ".factory-tmp" / "browsers"
RUN_COMMAND = "python scripts/smoke_ci_recovery.py"


class SmokeFailure(RuntimeError):
    """A failed smoke assertion or service operation."""


def find_playwright_module() -> Path | None:
    if LOCAL_PLAYWRIGHT_MODULE.is_file():
        return LOCAL_PLAYWRIGHT_MODULE

    spec = importlib.util.find_spec("playwright")
    if spec is None or not spec.submodule_search_locations:
        return None
    package_dir = Path(next(iter(spec.submodule_search_locations)))
    module = package_dir / "driver" / "package" / "index.mjs"
    return module if module.is_file() else None


def playwright_browsers_path() -> str | None:
    configured_path = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
    if configured_path is not None:
        return configured_path
    if any(LOCAL_PLAYWRIGHT_BROWSERS.glob("chromium*")):
        return str(LOCAL_PLAYWRIGHT_BROWSERS)
    return None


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


def verify(checks: list[dict], name: str, condition: bool, details: dict) -> None:
    checks.append({"name": name, "status": "passed" if condition else "failed", "details": details})
    if not condition:
        raise SmokeFailure(f"Assertion failed: {name}: {json.dumps(details, ensure_ascii=False)}")


def wait_for_service(process: subprocess.Popen, base_url: str, log_path: Path) -> dict:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise SmokeFailure(
                f"TraceForge service exited during startup ({process.returncode}). See {log_path}"
            )
        try:
            status, health = get_json(base_url, "/api/health")
            if status == 200 and health.get("status") == "ok":
                return health
        except (OSError, URLError, TimeoutError, json.JSONDecodeError):
            pass
        time.sleep(0.2)
    raise SmokeFailure(f"TraceForge service did not become healthy within 30 seconds. See {log_path}")


def run_browser_smoke(base_url: str, trace_id: str, span_id: str, screenshot_path: Path) -> dict:
    playwright_module = find_playwright_module()
    if playwright_module is None:
        raise SmokeFailure(
            "Playwright is unavailable. Install its Node module under "
            f"{LOCAL_PLAYWRIGHT_MODULE} or install the Python Playwright package."
        )

    browser_script = r'''import assert from 'node:assert/strict'
const { chromium } = await import(process.env.TRACEFORGE_PLAYWRIGHT_MODULE)
const baseUrl = process.env.TRACEFORGE_SMOKE_BASE_URL
const traceId = process.env.TRACEFORGE_SMOKE_TRACE_ID
const spanId = process.env.TRACEFORGE_SMOKE_SPAN_ID
const screenshotPath = process.env.TRACEFORGE_SMOKE_SCREENSHOT
const browser = await chromium.launch({ headless: true, args: ['--no-sandbox'] })
let page
try {
  page = await browser.newPage({ viewport: { width: 1440, height: 1000 } })
  const pageErrors = []
  page.on('pageerror', error => pageErrors.push(error.message))

  const response = await page.goto(
    `${baseUrl}/?view=service_map&trace_id=${encodeURIComponent(traceId)}`,
    { waitUntil: 'domcontentloaded' },
  )
  assert.equal(response?.status(), 200, 'service-map route should return HTTP 200')
  const waterfall = page.locator('section[aria-label="链路瀑布图"]')
  await waterfall.waitFor({ timeout: 30000 })
  const bars = waterfall.locator('.trace-waterfall-span-bar')
  await bars.first().waitFor({ timeout: 30000 })
  assert.equal(await bars.count(), 3, 'fixture waterfall should render all three spans')

  await page.locator(`#trace-waterfall-span-${spanId} .trace-waterfall-span-bar`).click()
  const details = page.locator('aside[aria-label="跨度详情"]')
  await details.waitFor()
  const detailText = await details.innerText()
  assert.match(detailText, /POST \/checkout/)
  assert.match(detailText, new RegExp(`Span ID：${spanId}`))
  assert.deepEqual(pageErrors, [])

  const result = {
    browser: 'Chromium',
    route_status: response.status(),
    visible_span_bars: await bars.count(),
    selected_span_id: spanId,
    selected_span_details_visible: true,
    browser_page_errors: pageErrors,
  }
  console.log(`TRACEFORGE_BROWSER_EVIDENCE=${JSON.stringify(result)}`)
} finally {
  if (page) await page.screenshot({ path: screenshotPath, fullPage: true })
  await browser.close()
}
'''

    browser_env = os.environ.copy()
    for name in tuple(browser_env):
        if name.startswith("TRACEFORGE_"):
            browser_env.pop(name)
    browser_env.update({
        "TRACEFORGE_PLAYWRIGHT_MODULE": playwright_module.as_uri(),
        "TRACEFORGE_SMOKE_BASE_URL": base_url,
        "TRACEFORGE_SMOKE_TRACE_ID": trace_id,
        "TRACEFORGE_SMOKE_SPAN_ID": span_id,
        "TRACEFORGE_SMOKE_SCREENSHOT": str(screenshot_path),
    })
    browsers_path = playwright_browsers_path()
    if browsers_path is not None:
        browser_env["PLAYWRIGHT_BROWSERS_PATH"] = browsers_path
    result = subprocess.run(
        ["node", "--input-type=module", "-e", browser_script],
        cwd=ROOT,
        env=browser_env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    output = result.stdout + result.stderr
    if result.returncode != 0:
        raise SmokeFailure("Chromium smoke failed:\n" + output[-6000:])
    evidence_line = next(
        (line for line in result.stdout.splitlines() if line.startswith("TRACEFORGE_BROWSER_EVIDENCE=")),
        None,
    )
    if evidence_line is None:
        raise SmokeFailure("Chromium smoke did not return browser evidence:\n" + output[-4000:])
    return json.loads(evidence_line.partition("=")[2])


def stop_service(process: subprocess.Popen | None) -> None:
    if process is None or process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def default_evidence_dir() -> Path:
    parent = Path(os.environ.get("TMPDIR", tempfile.gettempdir()))
    return Path(tempfile.mkdtemp(prefix="traceforge-ci-recovery-", dir=parent))


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog=(
            f"Run with `{RUN_COMMAND}`. Assertions cover fixture import, filtered request search, "
            "trace detail, three visible waterfall spans, and selected-span detail. Expected artifacts "
            "are evidence.json and service-map-waterfall.png in the evidence directory."
        ),
    )
    parser.add_argument(
        "--evidence-dir",
        type=Path,
        help="artifact directory (default: a new directory under $TMPDIR)",
    )
    args = parser.parse_args()

    evidence_dir = args.evidence_dir.expanduser().resolve() if args.evidence_dir else default_evidence_dir()
    evidence_dir.mkdir(parents=True, exist_ok=True)
    evidence_path = evidence_dir / "evidence.json"
    screenshot_path = evidence_dir / "service-map-waterfall.png"
    log_path = evidence_dir / "service.log"
    checks: list[dict] = []
    process: subprocess.Popen | None = None
    error: str | None = None
    service_log = log_path.open("w", encoding="utf-8")
    fixture_bytes = FIXTURE.read_bytes()
    fixture = json.loads(fixture_bytes)
    trace_id = fixture["resourceSpans"][0]["scopeSpans"][0]["spans"][0]["traceId"]
    root_span_id = fixture["resourceSpans"][0]["scopeSpans"][0]["spans"][0]["spanId"]
    port = choose_port()
    base_url = f"http://127.0.0.1:{port}"
    health: dict | None = None
    imported: dict | None = None
    search: dict | None = None
    detail: dict | None = None
    browser: dict | None = None

    try:
        with tempfile.TemporaryDirectory(prefix="traceforge-ci-recovery-data-") as data_dir:
            env = os.environ.copy()
            for name in tuple(env):
                if name.startswith("TRACEFORGE_"):
                    env.pop(name)
            env.update({
                "TRACEFORGE_DATA_DIR": data_dir,
                "TRACEFORGE_ALLOWED_ROOTS": "[]",
                "TRACEFORGE_DEMO_ONLY": "1",
                "TRACEFORGE_API_KEY": "",
                "TRACEFORGE_API_TOKEN": "",
            })
            process = subprocess.Popen(
                [sys.executable, "-m", "traceforge", "serve", "--host", "127.0.0.1", "--port", str(port)],
                cwd=ROOT,
                env=env,
                stdout=service_log,
                stderr=subprocess.STDOUT,
            )

            health = wait_for_service(process, base_url, log_path)
            verify(checks, "service_health", health.get("status") == "ok", {"status": health.get("status")})

            status, imported_bytes = request(base_url, "/api/traces/import", method="POST", body=fixture)
            imported = json.loads(imported_bytes)
            verify(
                checks,
                "fixture_import",
                status == 201 and imported.get("accepted") == 3 and imported.get("rejected") == 0,
                {"http_status": status, "accepted": imported.get("accepted"), "rejected": imported.get("rejected")},
            )

            query = urlencode({"path": "/checkout", "status_code": "200", "min_duration_ms": "200"})
            search_status, search = get_json(base_url, f"/api/traces/search?{query}")
            matching_requests = [
                result for result in search.get("results", []) if result.get("trace_id") == trace_id
            ]
            matching_request = matching_requests[0] if matching_requests else {}
            verify(
                checks,
                "filtered_request_search",
                search_status == 200
                and search.get("results_total") == 1
                and len(matching_requests) == 1
                and matching_request.get("path") == "/checkout"
                and matching_request.get("http_status_code") == 200
                and matching_request.get("duration_ms") == 250,
                {
                    "http_status": search_status,
                    "results_total": search.get("results_total"),
                    "matching_request": matching_request,
                },
            )

            detail_status, detail = get_json(base_url, f"/api/traces/{trace_id}")
            span_names = {span.get("name") for span in detail.get("spans", [])}
            waterfall = detail.get("waterfall", {})
            verify(
                checks,
                "trace_detail",
                detail_status == 200
                and len(detail.get("spans", [])) == 3
                and span_names == {"POST /checkout", "SELECT orders", "orders query"}
                and waterfall.get("duration_ns") == 250_000_000
                and len(waterfall.get("rows", [])) == 3,
                {
                    "http_status": detail_status,
                    "span_count": len(detail.get("spans", [])),
                    "span_names": sorted(span_names),
                    "waterfall_duration_ns": waterfall.get("duration_ns"),
                    "waterfall_rows": len(waterfall.get("rows", [])),
                },
            )

            browser = run_browser_smoke(base_url, trace_id, root_span_id, screenshot_path)
            screenshot_exists = screenshot_path.is_file() and screenshot_path.stat().st_size > 0
            verify(
                checks,
                "chromium_waterfall_detail",
                browser.get("route_status") == 200
                and browser.get("visible_span_bars") == 3
                and browser.get("selected_span_details_visible") is True
                and browser.get("browser_page_errors") == []
                and screenshot_exists,
                {**browser, "screenshot_exists": screenshot_exists},
            )
    except (SmokeFailure, OSError, subprocess.SubprocessError, json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
        error = f"{type(exc).__name__}: {exc}"
    finally:
        try:
            stop_service(process)
        except (OSError, subprocess.SubprocessError) as exc:
            if error is None:
                error = f"Service shutdown failed: {type(exc).__name__}: {exc}"
        service_log.close()

    report = {
        "status": "failed" if error else "passed",
        "run_command": RUN_COMMAND,
        "verified_at_utc": datetime.now(UTC).isoformat(),
        "fixture": str(FIXTURE_PATH),
        "fixture_sha256": hashlib.sha256(fixture_bytes).hexdigest(),
        "trace_id": trace_id,
        "service": {
            "health_status": health.get("status") if health else None,
            "base_url": base_url,
            "stopped": process is None or process.poll() is not None,
        },
        "checks": checks,
        "artifacts": {
            "evidence_json": str(evidence_path),
            "screenshot": str(screenshot_path) if screenshot_path.is_file() else None,
            "screenshot_sha256": hashlib.sha256(screenshot_path.read_bytes()).hexdigest()
            if screenshot_path.is_file()
            else None,
            "service_log": str(log_path),
        },
    }
    if imported is not None:
        report["imported_spans"] = imported.get("accepted")
    if search is not None:
        report["search_results"] = search.get("results_total")
    if detail is not None:
        report["waterfall_rows"] = len(detail.get("waterfall", {}).get("rows", []))
    if browser is not None:
        report["browser"] = browser
    if error:
        report["error"] = error

    evidence_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 1 if error else 0


if __name__ == "__main__":
    raise SystemExit(main())
