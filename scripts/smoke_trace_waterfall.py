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
PLAYWRIGHT_MODULE = Path(os.environ.get(
    "TRACEFORGE_PLAYWRIGHT_MODULE",
    ROOT / ".factory-tmp" / "node_modules" / "playwright" / "index.mjs",
)).resolve()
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
    root_id, parent_id, left_id, right_id = (uuid.uuid4().hex[:16] for _ in range(4))
    root_started = time.time_ns()
    parent_started = time.time_ns()
    barrier = threading.Barrier(2)

    def operation(span_id: str, name: str, delay: float) -> dict:
        barrier.wait(timeout=5)
        start = time.time_ns()
        time.sleep(delay)
        end = time.time_ns()
        return {
            "traceId": trace_id,
            "spanId": span_id,
            "parentSpanId": parent_id,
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
    parent_ended = time.time_ns()
    root_ended = time.time_ns()
    root = {
        "traceId": trace_id,
        "spanId": root_id,
        "parentSpanId": "",
        "name": "checkout request",
        "kind": 2,
        "startTimeUnixNano": str(root_started),
        "endTimeUnixNano": str(root_ended),
        "attributes": [],
    }
    parent = {
        "traceId": trace_id,
        "spanId": parent_id,
        "parentSpanId": root_id,
        "name": "load checkout data",
        "kind": 1,
        "startTimeUnixNano": str(parent_started),
        "endTimeUnixNano": str(parent_ended),
        "attributes": [],
    }
    payload = {"resourceSpans": [{
        "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "waterfall-smoke"}}]},
        "scopeSpans": [{"spans": [root, parent, *children]}],
    }]}
    return payload, trace_id, {"root": root_id, "parent": parent_id, "left": left_id, "right": right_id}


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


def run_browser_smoke(base_url: str, trace_id: str, span_ids: dict[str, str]) -> dict:
    if not PLAYWRIGHT_MODULE.is_file():
        raise RuntimeError(f"Missing local Playwright module: {PLAYWRIGHT_MODULE}")
    browser_script = r'''import assert from 'node:assert/strict'
const { chromium } = await import(process.env.TRACEFORGE_PLAYWRIGHT_MODULE)
const baseUrl = process.env.TRACEFORGE_SMOKE_BASE_URL
const traceId = process.env.TRACEFORGE_SMOKE_TRACE_ID
const spanIds = JSON.parse(process.env.TRACEFORGE_SMOKE_SPAN_IDS)
const selectedSpanId = process.env.TRACEFORGE_SMOKE_SELECTED_SPAN_ID
const chromiumExecutable = process.env.TRACEFORGE_CHROMIUM_EXECUTABLE
const browser = await chromium.launch({ ...(chromiumExecutable ? { executablePath: chromiumExecutable } : {}), headless: true, args: ['--no-sandbox'] })
const page = await browser.newPage({ viewport: { width: 1000, height: 850 } })
const pageErrors = []
const consoleErrors = []
const serverErrors = []
page.on('pageerror', error => pageErrors.push(error.message))
page.on('console', message => {
  if (message.type() === 'error') consoleErrors.push(message.text())
})
page.on('response', response => {
  if (response.status() >= 500) serverErrors.push({ status: response.status(), path: new URL(response.url()).pathname })
})
try {
  await page.goto(`${baseUrl}/?view=service_map&trace_id=${encodeURIComponent(traceId)}`, { waitUntil: 'domcontentloaded' })
  const waterfall = page.locator('section[aria-label="链路瀑布图"]')
  await waterfall.waitFor()
  await page.getByRole('button', { name: '收起瀑布图' }).click()
  await waterfall.waitFor({ state: 'hidden' })
  await page.getByRole('button', { name: '打开瀑布图' }).click()
  await waterfall.waitFor()
  const bars = waterfall.locator('.trace-waterfall-span-bar')
  await bars.first().waitFor()
  assert.equal(await bars.count(), 4)
  assert.equal(await waterfall.locator('.trace-waterfall-parallel-band').count(), 1)

  const chartWidth = () => waterfall.locator('.trace-waterfall-chart').evaluate(async chart => {
    await Promise.all(chart.getAnimations().map(animation => animation.finished))
    return chart.getBoundingClientRect().width
  })
  const initialWidth = await chartWidth()
  await waterfall.getByRole('button', { name: '放大时间轴' }).dblclick()
  const zoomedWidth = await chartWidth()
  assert.ok(zoomedWidth > initialWidth)
  await waterfall.getByRole('button', { name: '适合宽度' }).click()
  const fittedWidth = await chartWidth()
  assert.equal(fittedWidth, initialWidth)

  const row = id => waterfall.locator(`#trace-waterfall-span-${id}`)
  const indent = id => row(id).locator('.trace-waterfall-row-label').evaluate(node => parseFloat(getComputedStyle(node).paddingLeft))
  assert.ok(await indent(spanIds.root) < await indent(spanIds.parent))
  assert.ok(await indent(spanIds.parent) < await indent(spanIds.left))

  const bar = id => row(id).locator('.trace-waterfall-span-bar')
  const track = await waterfall.locator('.trace-waterfall-span-track').first().boundingBox()
  const percent = position => (position - track.x) * 100 / track.width
  const positions = {}
  for (const [name, id] of Object.entries(spanIds)) {
    const bounds = await bar(id).boundingBox()
    positions[name] = { left: percent(bounds.x), end: percent(bounds.x + bounds.width) }
  }
  assert.ok(Math.max(positions.left.left, positions.right.left) < Math.min(positions.left.end, positions.right.end), positions)

  await bar(selectedSpanId).click()
  const details = waterfall.locator('aside[aria-label="跨度详情"]')
  await details.getByText(`Span ID：${selectedSpanId}`, { exact: true }).waitFor()
  assert.match(await details.innerText(), /fetch inventory/)
  await details.getByRole('button', { name: '查看请求详情' }).click()
  await page.waitForFunction(id => {
    const target = document.getElementById(id)
    if (!target || document.activeElement !== target) return false
    const rect = target.getBoundingClientRect()
    return target.contains(document.elementFromPoint(rect.left + rect.width / 2, rect.top + rect.height / 2))
  }, `trace-span-${selectedSpanId}`)

  const kindFilter = waterfall.getByRole('combobox', { name: '按步骤类型筛选' })
  const parentRow = row(spanIds.parent)
  await kindFilter.selectOption('SERVER')
  await parentRow.waitFor({ state: 'hidden' })
  assert.equal(await bars.count(), 1)
  await row(spanIds.root).waitFor()
  await details.getByRole('button', { name: '定位父跨度' }).click()
  assert.equal(await kindFilter.inputValue(), '')
  await parentRow.waitFor()
  assert.match(await parentRow.getAttribute('class'), /\bselected\b/)
  await details.getByText(`Span ID：${spanIds.parent}`, { exact: true }).waitFor()

  const report = {
    browser: 'Chromium',
    trace_detail_opened: true,
    waterfall_collapsed_and_reopened: true,
    chart_widths_px: { initial: initialWidth, zoomed: zoomedWidth, fitted: fittedWidth },
    visible_span_bars: await bars.count(),
    visible_parallel_bands: await waterfall.locator('.trace-waterfall-parallel-band').count(),
    sibling_bar_positions_percent: positions,
    clicked_span_details_visible: true,
    clicked_span_id: selectedSpanId,
    clicked_span_name: 'fetch inventory',
    request_detail_focused_in_viewport: true,
    kind_filter_selected: 'SERVER',
    visible_span_bars_after_kind_filter: 1,
    filtered_parent_located: true,
    browser_page_errors: pageErrors,
    browser_console_errors: consoleErrors,
    browser_http_5xx: serverErrors,
  }
  assert.deepEqual(pageErrors, [])
  assert.deepEqual(consoleErrors, [])
  assert.deepEqual(serverErrors, [])
  console.log(JSON.stringify(report))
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
            assert import_status == 201 and imported["accepted"] == 4 and imported["rejected"] == 0, imported

            detail_status, detail = get_json(base_url, f"/api/traces/{trace_id}")
            assert detail_status == 200, detail
            waterfall = detail["waterfall"]
            assert len(waterfall["rows"]) == 4, waterfall
            rows = {row["span_id"]: row for row in waterfall["rows"]}
            assert rows[span_ids["root"]]["depth"] == 0, rows
            assert rows[span_ids["parent"]]["depth"] == 1, rows
            assert rows[span_ids["parent"]]["parent_span_id"] == span_ids["root"], rows
            assert rows[span_ids["left"]]["depth"] == rows[span_ids["right"]]["depth"] == 2, rows
            assert rows[span_ids["left"]]["parent_span_id"] == rows[span_ids["right"]]["parent_span_id"] == span_ids["parent"], rows
            assert all(row["end_time_unix_nano"] > row["start_time_unix_nano"] for row in rows.values()), rows
            assert len(waterfall["parallel_intervals"]) == 1, waterfall
            overlap = waterfall["parallel_intervals"][0]
            assert set(overlap["span_ids"]) == {span_ids["left"], span_ids["right"]}, overlap
            assert overlap["duration_ns"] > 0, overlap

            browser = run_browser_smoke(base_url, trace_id, span_ids)
            report = {
                "status": "passed",
                "verified_at_utc": datetime.now(UTC).isoformat(),
                "trace_source": "locally measured concurrent operations exported as OTLP",
                "trace_id": trace_id,
                "imported_spans": imported["accepted"],
                "waterfall": {
                    "rows": len(waterfall["rows"]),
                    "nested_parent_depth": rows[span_ids["parent"]]["depth"],
                    "parallel_children_depth": rows[span_ids["left"]]["depth"],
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
