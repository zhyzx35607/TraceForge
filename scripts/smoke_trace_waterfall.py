"""Run a real local OTLP import and Chromium smoke for the trace waterfall."""

from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "examples" / "traces" / "investigation-sample.json"
PLAYWRIGHT_MODULE = Path(
    os.environ.get(
        "TRACEFORGE_PLAYWRIGHT_MODULE",
        ROOT / ".factory-tmp" / "node_modules" / "playwright" / "index.mjs",
    )
).resolve()
PLAYWRIGHT_BROWSERS = Path(os.environ.get("PLAYWRIGHT_BROWSERS_PATH", ROOT / ".factory-tmp" / "browsers"))


def request(base_url: str, path: str, *, method: str = "GET", body: object | None = None):
    encoded = json.dumps(body).encode("utf-8") if body is not None else None
    req = Request(base_url + path, data=encoded, method=method,
                  headers={"Content-Type": "application/json"} if encoded is not None else {})
    with urlopen(req, timeout=10) as response:
        return response.status, response.read()


def get_json(base_url: str, path: str) -> tuple[int, dict]:
    status, body = request(base_url, path)
    return status, json.loads(body)


def choose_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def measured_trace() -> tuple[dict, str, dict[str, str]]:
    trace_id = uuid.uuid4().hex
    root_id, left_id, right_id = (uuid.uuid4().hex[:16] for _ in range(3))
    started = time.time_ns()
    barrier = threading.Barrier(2)

    def operation(span_id: str, name: str, delay: float) -> dict:
        barrier.wait(timeout=5)
        start = time.time_ns()
        time.sleep(delay)
        end = time.time_ns()
        return {
            "traceId": trace_id,
            "spanId": span_id,
            "parentSpanId": root_id,
            "name": name,
            "kind": 3,
            "startTimeUnixNano": str(start),
            "endTimeUnixNano": str(end),
            "attributes": [{"key": "peer.service", "value": {"stringValue": name}}],
        }

    with ThreadPoolExecutor(max_workers=2) as pool:
        left = pool.submit(operation, left_id, "fetch catalog", 0.04)
        right = pool.submit(operation, right_id, "fetch inventory", 0.07)
        children = [left.result(timeout=5), right.result(timeout=5)]
    ended = time.time_ns()
    root = {
        "traceId": trace_id,
        "spanId": root_id,
        "parentSpanId": "",
        "name": "checkout request",
        "kind": 2,
        "startTimeUnixNano": str(started),
        "endTimeUnixNano": str(ended),
        "attributes": [],
    }
    payload = {"resourceSpans": [{
        "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "waterfall-smoke"}}]},
        "scopeSpans": [{"spans": [root, *children]}],
    }]}
    return payload, trace_id, {"left": left_id, "right": right_id}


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


def fixture_expectations() -> tuple[str, list[dict]]:
    payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
    spans = [
        span
        for resource in payload.get("resourceSpans", [])
        for scope in resource.get("scopeSpans", [])
        for span in scope.get("spans", [])
    ]
    trace_ids = {span["traceId"] for span in spans}
    if len(trace_ids) != 1 or not spans:
        raise ValueError(f"Waterfall fixture must contain one non-empty trace: {FIXTURE}")
    return trace_ids.pop(), spans


def run_browser_smoke(
    base_url: str,
    trace_id: str,
    span_ids: dict[str, str],
    fixture_trace_id: str,
    fixture_spans: list[dict],
) -> dict:
    if not PLAYWRIGHT_MODULE.is_file():
        raise RuntimeError(f"Missing local Playwright module: {PLAYWRIGHT_MODULE}")
    browser_script = r'''import assert from 'node:assert/strict'
const { chromium } = await import(process.env.TRACEFORGE_PLAYWRIGHT_MODULE)
const baseUrl = process.env.TRACEFORGE_SMOKE_BASE_URL
const traceId = process.env.TRACEFORGE_SMOKE_TRACE_ID
const selectedSpanId = process.env.TRACEFORGE_SMOKE_SELECTED_SPAN_ID
const fixtureTraceId = process.env.TRACEFORGE_SMOKE_FIXTURE_TRACE_ID
const fixtureSpanIds = JSON.parse(process.env.TRACEFORGE_SMOKE_FIXTURE_SPAN_IDS)
const fixtureSpanNames = JSON.parse(process.env.TRACEFORGE_SMOKE_FIXTURE_SPAN_NAMES)
const browser = await chromium.launch({ headless: true, args: ['--no-sandbox'] })
const page = await browser.newPage()
const pageErrors = []
page.on('pageerror', error => pageErrors.push(error.message))
try {
  await page.goto(`${baseUrl}/?view=service_map`, { waitUntil: 'domcontentloaded' })
  await page.getByLabel('选择 OTLP JSON 文件').setInputFiles(process.env.TRACEFORGE_SMOKE_FIXTURE)
  await page.getByText(`${fixtureSpanIds.length} spans 已导入。`, { exact: true }).waitFor({ timeout: 30000 })

  await page.goto(`${baseUrl}/?view=service_map&trace_id=${encodeURIComponent(fixtureTraceId)}`, { waitUntil: 'domcontentloaded' })
  const fixtureWaterfall = page.locator('section[aria-label="链路瀑布图"]')
  await fixtureWaterfall.waitFor({ timeout: 30000 })
  const fixtureBars = fixtureWaterfall.locator('.trace-waterfall-span-bar')
  await fixtureBars.first().waitFor()
  const fixtureRowCount = await fixtureBars.count()
  assert.equal(fixtureRowCount, fixtureSpanIds.length)
  for (const spanId of fixtureSpanIds) {
    assert.equal(await page.locator(`#trace-waterfall-span-${spanId}`).count(), 1)
  }
  for (const spanName of fixtureSpanNames) {
    await fixtureWaterfall.getByText(spanName, { exact: true }).waitFor()
  }

  await page.goto(`${baseUrl}/?view=service_map&trace_id=${encodeURIComponent(traceId)}`, { waitUntil: 'domcontentloaded' })
  const waterfall = page.locator('section[aria-label="链路瀑布图"]')
  await waterfall.waitFor({ timeout: 30000 })
  const bars = waterfall.locator('.trace-waterfall-span-bar')
  await bars.first().waitFor()
  assert.equal(await bars.count(), 3)
  assert.equal(await waterfall.locator('.trace-waterfall-parallel-band').count(), 1)

  const positions = {}
  for (const [name, id] of Object.entries(JSON.parse(process.env.TRACEFORGE_SMOKE_SPAN_IDS))) {
    const bar = page.locator(`#trace-waterfall-span-${id} .trace-waterfall-span-bar`)
    const style = await bar.getAttribute('style')
    const left = Number(style.match(/left:\s*([\d.]+)%/)[1])
    const width = Number(style.match(/width:\s*([\d.]+)%/)[1])
    positions[name] = { left, end: left + width }
  }
  assert.ok(Math.max(positions.left.left, positions.right.left) < Math.min(positions.left.end, positions.right.end), positions)

  await page.locator(`#trace-waterfall-span-${selectedSpanId} .trace-waterfall-span-bar`).click()
  const details = page.locator('aside[aria-label="跨度详情"]')
  await details.waitFor()
  assert.match(await details.innerText(), /fetch inventory/)
  assert.match(await details.innerText(), /Span ID：/)
  assert.deepEqual(pageErrors, [])
  console.log(JSON.stringify({
    browser: 'Chromium',
    fixture_uploaded_through_browser: true,
    fixture_trace_id: fixtureTraceId,
    fixture_waterfall_rows: fixtureRowCount,
    fixture_span_names_visible: fixtureSpanNames,
    trace_detail_opened: true,
    visible_span_bars: await bars.count(),
    visible_parallel_bands: await waterfall.locator('.trace-waterfall-parallel-band').count(),
    sibling_bar_positions_percent: positions,
    clicked_span_details_visible: true,
    browser_page_errors: pageErrors,
  }))
} finally {
  await browser.close()
}
'''
    browser_env = {
        **os.environ,
        "PLAYWRIGHT_BROWSERS_PATH": str(PLAYWRIGHT_BROWSERS),
        "TRACEFORGE_PLAYWRIGHT_MODULE": PLAYWRIGHT_MODULE.as_uri(),
        "TRACEFORGE_SMOKE_BASE_URL": base_url,
        "TRACEFORGE_SMOKE_TRACE_ID": trace_id,
        "TRACEFORGE_SMOKE_SELECTED_SPAN_ID": span_ids["right"],
        "TRACEFORGE_SMOKE_SPAN_IDS": json.dumps(span_ids),
        "TRACEFORGE_SMOKE_FIXTURE": str(FIXTURE),
        "TRACEFORGE_SMOKE_FIXTURE_TRACE_ID": fixture_trace_id,
        "TRACEFORGE_SMOKE_FIXTURE_SPAN_IDS": json.dumps([span["spanId"] for span in fixture_spans]),
        "TRACEFORGE_SMOKE_FIXTURE_SPAN_NAMES": json.dumps([span["name"] for span in fixture_spans]),
    }
    result = subprocess.run(["node", "--input-type=module", "-e", browser_script], cwd=ROOT,
                            env=browser_env, capture_output=True, text=True, timeout=120, check=False)
    if result.returncode != 0:
        raise RuntimeError("Chromium trace waterfall smoke failed:\n" + (result.stdout + result.stderr)[-6000:])
    return json.loads(result.stdout)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, help="write allowlisted successful smoke evidence as JSON")
    args = parser.parse_args()

    payload, trace_id, span_ids = measured_trace()
    fixture_trace_id, fixture_spans = fixture_expectations()
    port = choose_port()
    base_url = f"http://127.0.0.1:{port}"
    with tempfile.TemporaryDirectory(prefix="trace-waterfall-smoke-") as data_dir:
        env = os.environ.copy()
        for name in ("TRACEFORGE_API_KEY", "TRACEFORGE_API_TOKEN", "TRACEFORGE_BASE_URL", "TRACEFORGE_MODEL"):
            env.pop(name, None)
        env.update({
            "TRACEFORGE_DATA_DIR": data_dir,
            "TRACEFORGE_ALLOWED_ROOTS": "[]",
            "TRACEFORGE_DEMO_ONLY": "1",
            "TRACEFORGE_API_KEY": "",
            "TRACEFORGE_API_TOKEN": "",
        })
        process = subprocess.Popen(
            [sys.executable, "-m", "traceforge", "serve", "--host", "127.0.0.1", "--port", str(port)],
            cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        try:
            wait_for_service(process, base_url)
            import_status, imported_bytes = request(base_url, "/api/traces/import", method="POST", body=payload)
            imported = json.loads(imported_bytes)
            assert import_status == 201 and imported["accepted"] == 3 and imported["rejected"] == 0, imported

            detail_status, detail = get_json(base_url, f"/api/traces/{trace_id}")
            assert detail_status == 200, detail
            waterfall = detail["waterfall"]
            assert len(waterfall["rows"]) == 3, waterfall
            assert len(waterfall["parallel_intervals"]) == 1, waterfall
            overlap = waterfall["parallel_intervals"][0]
            assert set(overlap["span_ids"]) == {span_ids["left"], span_ids["right"]}, overlap
            assert overlap["duration_ns"] > 0, overlap

            browser = run_browser_smoke(base_url, trace_id, span_ids, fixture_trace_id, fixture_spans)
            report = {
                "status": "passed",
                "verified_at_utc": datetime.now(UTC).isoformat(),
                "trace_source": "locally measured concurrent operations exported as OTLP",
                "trace_id": trace_id,
                "imported_spans": imported["accepted"],
                "waterfall": {
                    "rows": len(waterfall["rows"]),
                    "duration_ns": waterfall["duration_ns"],
                    "parallel_interval_ns": overlap["duration_ns"],
                    "overlapping_spans": len(overlap["span_ids"]),
                },
                "browser": browser,
            }
            if args.report:
                args.report.parent.mkdir(parents=True, exist_ok=True)
                args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(json.dumps(report, ensure_ascii=False, indent=2))
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
