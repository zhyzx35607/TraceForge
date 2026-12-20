"""Exercise trace import, search, detail, and the built UI in local Chromium."""

from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
PLAYWRIGHT_BROWSERS = Path("/root/.cache/ms-playwright")


def discover_playwright_module() -> Path:
    candidates = []
    configured_module = os.environ.get("PLAYWRIGHT_MODULE")
    if configured_module:
        candidates.append(Path(configured_module))

    for parent in ROOT.parents:
        candidates.append(parent / "node_modules" / "playwright" / "index.mjs")

    workspace_root = ROOT.parent
    if workspace_root.is_dir():
        for workspace in sorted(workspace_root.iterdir()):
            if not workspace.is_dir() or workspace.resolve() == ROOT:
                continue
            for project_root in (workspace, workspace / "web", workspace / "frontend"):
                candidates.append(project_root / "node_modules" / "playwright" / "index.mjs")

    for candidate in candidates:
        resolved = candidate.resolve()
        if ROOT not in resolved.parents and resolved.is_file():
            return resolved
    raise RuntimeError("Playwright Node module was not found outside the repository")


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


def synthetic_trace() -> tuple[dict, str, dict[str, str], str]:
    trace_id = uuid.uuid4().hex
    root_id, left_id, right_id = (uuid.uuid4().hex[:16] for _ in range(3))
    service_name = f"ci-recovery-{trace_id[:8]}"
    started = time.time_ns()

    def span(span_id: str, parent_id: str, name: str, start: int, end: int) -> dict:
        return {
            "traceId": trace_id,
            "spanId": span_id,
            "parentSpanId": parent_id,
            "name": name,
            "kind": 2,
            "startTimeUnixNano": str(start),
            "endTimeUnixNano": str(end),
            "attributes": [{"key": "test.fixture", "value": {"boolValue": True}}],
        }

    root = span(root_id, "", "ci recovery request", started, started + 600_000_000)
    left = span(left_id, root_id, "read deployment state", started + 100_000_000, started + 350_000_000)
    right = span(right_id, root_id, "verify recovered service", started + 200_000_000, started + 450_000_000)
    payload = {
        "resourceSpans": [{
            "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": service_name}}]},
            "scopeSpans": [{"spans": [root, left, right]}],
        }],
    }
    return payload, trace_id, {"root": root_id, "left": left_id, "right": right_id}, service_name


def wait_for_service(process: subprocess.Popen, base_url: str) -> dict:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"TraceForge service exited during startup ({process.returncode})")
        try:
            status, health = get_json(base_url, "/api/health")
            if status == 200 and health.get("status") == "ok":
                return health
        except (OSError, URLError, TimeoutError, json.JSONDecodeError):
            pass
        time.sleep(0.2)
    raise RuntimeError("TraceForge service did not become healthy within 30 seconds")


def clean_environment() -> dict[str, str]:
    return {name: value for name, value in os.environ.items() if not name.startswith("TRACEFORGE_")}


def run_browser_smoke(base_url: str, trace_id: str, span_ids: dict[str, str], screenshot: Path) -> dict:
    playwright_module = discover_playwright_module()

    browser_script = r'''import assert from 'node:assert/strict'
const { chromium } = await import(process.env.TRACEFORGE_PLAYWRIGHT_MODULE)
const baseUrl = process.env.TRACEFORGE_SMOKE_BASE_URL
const traceId = process.env.TRACEFORGE_SMOKE_TRACE_ID
const selectedSpanId = process.env.TRACEFORGE_SMOKE_SELECTED_SPAN_ID
const screenshotPath = process.env.TRACEFORGE_SMOKE_SCREENSHOT
const browser = await chromium.launch({ headless: true, args: ['--no-sandbox'] })
const page = await browser.newPage({ viewport: { width: 1440, height: 1100 } })
const pageErrors = []
const consoleErrors = []
const httpErrors = []
page.on('pageerror', error => pageErrors.push(error.message))
page.on('console', message => {
  if (message.type() === 'error') consoleErrors.push(message.text())
})
page.on('response', response => {
  if (response.status() >= 500) httpErrors.push(`${response.status()} ${response.url()}`)
})
try {
  await page.goto(`${baseUrl}/?view=service_map`, { waitUntil: 'domcontentloaded' })
  const traceResults = page.locator('section[aria-label="匹配的 trace"]')
  await traceResults.waitFor({ timeout: 30000 })
  const traceItem = traceResults.locator('.trace-search-item').filter({ hasText: traceId })
  await traceItem.waitFor({ timeout: 30000 })
  await traceItem.getByRole('button', { name: '打开' }).click()
  const traceDetail = page.locator('section#trace-detail')
  await traceDetail.waitFor({ timeout: 30000 })
  const waterfall = page.locator('section[aria-label="链路瀑布图"]')
  await waterfall.waitFor({ timeout: 30000 })
  const bars = waterfall.locator('.trace-waterfall-span-bar')
  await bars.first().waitFor()
  assert.equal(await bars.count(), 3)
  assert.equal(await waterfall.locator('.trace-waterfall-parallel-band').count(), 1)

  await page.locator(`#trace-waterfall-span-${selectedSpanId} .trace-waterfall-span-bar`).click()
  const details = page.locator('aside[aria-label="跨度详情"]')
  await details.waitFor()
  assert.match(await details.innerText(), /verify recovered service/)
  assert.match(await details.innerText(), /Span ID：/)
  assert.deepEqual(pageErrors, [])
  assert.deepEqual(consoleErrors, [])
  assert.deepEqual(httpErrors, [])
  await page.screenshot({ path: screenshotPath, fullPage: true })
  console.log(JSON.stringify({
    browser: 'Chromium',
    opened_from_matching_trace: true,
    trace_detail_opened: true,
    visible_span_bars: await bars.count(),
    visible_parallel_bands: await waterfall.locator('.trace-waterfall-parallel-band').count(),
    clicked_span_details_visible: true,
    browser_page_errors: pageErrors,
    browser_console_errors: consoleErrors,
    http_5xx_responses: httpErrors,
    screenshot: screenshotPath,
  }))
} finally {
  await browser.close()
}
'''
    browser_env = {
        **clean_environment(),
        "PLAYWRIGHT_BROWSERS_PATH": str(PLAYWRIGHT_BROWSERS),
        "TRACEFORGE_PLAYWRIGHT_MODULE": playwright_module.as_uri(),
        "TRACEFORGE_SMOKE_BASE_URL": base_url,
        "TRACEFORGE_SMOKE_TRACE_ID": trace_id,
        "TRACEFORGE_SMOKE_SELECTED_SPAN_ID": span_ids["right"],
        "TRACEFORGE_SMOKE_SCREENSHOT": str(screenshot),
    }
    result = subprocess.run(
        ["node", "--input-type=module", "-e", browser_script],
        cwd=ROOT,
        env=browser_env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError("Chromium trace recovery smoke failed:\n" + (result.stdout + result.stderr)[-6000:])
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError("Chromium smoke did not return a JSON browser report:\n" + result.stdout[-4000:]) from exc


def main() -> int:
    temp_root = Path(tempfile.gettempdir()).resolve()
    if temp_root == ROOT or ROOT in temp_root.parents:
        raise RuntimeError(f"TMPDIR must be outside the repository: {temp_root}")
    artifact_dir = Path(tempfile.mkdtemp(prefix="traceforge-ci-recovery-", dir=temp_root))
    report_path = artifact_dir / "report.json"
    screenshot_path = artifact_dir / "screenshot.png"
    server_log_path = artifact_dir / "server.log"
    payload, trace_id, span_ids, service_name = synthetic_trace()
    port = choose_port()
    base_url = f"http://127.0.0.1:{port}"
    report = {
        "status": "failed",
        "started_at_utc": datetime.now(UTC).isoformat(),
        "trace_source": "synthetic OTLP JSON fixture; no source repository data",
        "trace_id": trace_id,
        "checks": {},
        "artifacts": {
            "directory": str(artifact_dir),
            "report": str(report_path),
            "screenshot": str(screenshot_path),
            "server_log": str(server_log_path),
        },
    }
    process = None
    log_file = None
    error = None

    try:
        if not (ROOT / "web" / "dist" / "index.html").is_file():
            raise RuntimeError("Missing web/dist/index.html; build the frontend before running this smoke")

        env = clean_environment()
        env.update({
            "TMPDIR": str(artifact_dir),
            "TRACEFORGE_DATA_DIR": str(artifact_dir / "app-data"),
            "TRACEFORGE_ALLOWED_ROOTS": "[]",
            "TRACEFORGE_DEMO_ONLY": "1",
            "TRACEFORGE_API_KEY": "",
            "TRACEFORGE_API_TOKEN": "",
        })
        Path(env["TRACEFORGE_DATA_DIR"]).mkdir()
        log_file = server_log_path.open("w", encoding="utf-8")
        log_file.write(f"Starting TraceForge smoke service on {base_url}\n")
        log_file.flush()
        process = subprocess.Popen(
            [sys.executable, "-m", "traceforge", "serve", "--host", "127.0.0.1", "--port", str(port)],
            cwd=ROOT,
            env=env,
            stdout=log_file,
            stderr=subprocess.STDOUT,
        )

        health = wait_for_service(process, base_url)
        report["checks"]["health"] = {"status": "passed", "http_status": 200}

        page_status, page_bytes = request(base_url, "/")
        page = page_bytes.decode("utf-8")
        bundle_match = re.search(r'<script[^>]+src="([^"]+\.js)"', page)
        assert page_status == 200 and '<div id="root"></div>' in page, "built frontend entry did not load"
        assert bundle_match, "built frontend entry has no JavaScript bundle"
        bundle_status, _ = request(base_url, bundle_match.group(1))
        assert bundle_status == 200, "built frontend JavaScript bundle did not load"
        report["checks"]["built_frontend"] = {"status": "passed", "entry_status": page_status, "bundle_status": bundle_status}

        import_status, imported_bytes = request(base_url, "/api/traces/import", method="POST", body=payload)
        imported = json.loads(imported_bytes)
        assert import_status == 201 and imported.get("accepted") == 3 and imported.get("rejected") == 0, imported
        report["checks"]["import"] = {
            "status": "passed",
            "http_status": import_status,
            "accepted_spans": imported["accepted"],
            "rejected_spans": imported["rejected"],
        }

        search_status, search = get_json(base_url, "/api/traces/search?" + urlencode({"search": service_name}))
        matches = [item for item in search.get("traces", []) if item.get("trace_id") == trace_id]
        assert search_status == 200 and search.get("total") == 1 and len(matches) == 1, search
        assert matches[0].get("span_count") == 3 and service_name in matches[0].get("services", []), matches[0]
        report["checks"]["search"] = {"status": "passed", "http_status": search_status, "trace_count": search["total"]}

        detail_status, detail = get_json(base_url, f"/api/traces/{trace_id}")
        detail_ids = {span.get("span_id") for span in detail.get("spans", [])}
        waterfall = detail.get("waterfall", {})
        overlap = waterfall.get("parallel_intervals", [])
        assert detail_status == 200 and detail.get("trace_id") == trace_id, detail
        assert detail_ids == {span_ids["root"], span_ids["left"], span_ids["right"]}
        assert len(waterfall.get("rows", [])) == 3 and len(overlap) == 1, waterfall
        assert set(overlap[0].get("span_ids", [])) == {span_ids["left"], span_ids["right"]}, overlap
        report["checks"]["detail"] = {
            "status": "passed",
            "http_status": detail_status,
            "span_count": len(detail["spans"]),
            "waterfall_rows": len(waterfall["rows"]),
            "overlapping_sibling_spans": len(overlap[0]["span_ids"]),
        }

        report["checks"]["browser"] = run_browser_smoke(base_url, trace_id, span_ids, screenshot_path)
        if not screenshot_path.is_file():
            raise RuntimeError("Chromium did not retain the requested screenshot")
        report["status"] = "passed"
        report["verified_at_utc"] = datetime.now(UTC).isoformat()
        report["health"] = {
            "status": health.get("status"),
            "provider_configured": health.get("provider", {}).get("configured"),
        }
    except Exception as exc:  # noqa: BLE001 - record every smoke failure in the report
        error = f"{type(exc).__name__}: {exc}"
        report["error"] = error
    finally:
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        if log_file is not None:
            log_file.close()
        report["artifacts"]["screenshot_exists"] = screenshot_path.is_file()
        report["artifacts"]["screenshot_nonempty"] = screenshot_path.is_file() and screenshot_path.stat().st_size > 0
        report["artifacts"]["server_log_exists"] = server_log_path.is_file()
        report["artifacts"]["server_log_nonempty"] = server_log_path.is_file() and server_log_path.stat().st_size > 0
        empty_artifacts = [
            name
            for name, is_nonempty in (
                ("screenshot", report["artifacts"]["screenshot_nonempty"]),
                ("server log", report["artifacts"]["server_log_nonempty"]),
            )
            if not is_nonempty
        ]
        if empty_artifacts:
            error = error or "Smoke artifacts are missing or empty: " + ", ".join(empty_artifacts)
            report["status"] = "failed"
            report["error"] = error
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(json.dumps(report, ensure_ascii=False, indent=2))
    print(f"Artifacts retained in {artifact_dir}")
    if not report_path.is_file() or report_path.stat().st_size == 0:
        print(f"Smoke report is missing or empty: {report_path}", file=sys.stderr)
        return 1
    return 1 if error else 0


if __name__ == "__main__":
    raise SystemExit(main())
