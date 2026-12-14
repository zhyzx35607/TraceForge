"""Run the checked-in OTLP fixture through the UI and smoke the trace waterfall."""

from __future__ import annotations

import argparse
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
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "examples" / "traces" / "investigation-sample.json"
TRACE_ID = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
EXPECTED_SPANS = [
    {"span_id": "1111111111111111", "parent_span_id": None, "name": "POST /checkout", "depth": 0},
    {"span_id": "2222222222222222", "parent_span_id": "1111111111111111", "name": "SELECT orders", "depth": 1},
    {"span_id": "3333333333333333", "parent_span_id": "2222222222222222", "name": "orders query", "depth": 2},
]
PLAYWRIGHT_MODULE = ROOT / ".factory-tmp" / "node_modules" / "playwright" / "index.mjs"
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


def fixture_spans() -> list[dict]:
    payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
    spans = [
        span
        for resource_span in payload["resourceSpans"]
        for scope_span in resource_span["scopeSpans"]
        for span in scope_span["spans"]
    ]
    if len(spans) != len(EXPECTED_SPANS):
        raise AssertionError(f"Expected {len(EXPECTED_SPANS)} fixture spans, found {len(spans)}")
    for expected, span in zip(EXPECTED_SPANS, spans, strict=True):
        actual = {
            "span_id": span["spanId"],
            "parent_span_id": span.get("parentSpanId") or None,
            "name": span["name"],
        }
        for key, value in actual.items():
            if expected[key] != value:
                raise AssertionError(f"Fixture span {expected['span_id']} expected {key}={expected[key]!r}, got {value!r}")
        expected["duration_ms"] = (int(span["endTimeUnixNano"]) - int(span["startTimeUnixNano"])) / 1_000_000
    if any(span["traceId"] != TRACE_ID for span in spans):
        raise AssertionError(f"Fixture must contain only trace {TRACE_ID}")
    return spans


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


def run_browser_smoke(base_url: str, spans: list[dict], screenshot_path: Path) -> dict:
    if not PLAYWRIGHT_MODULE.is_file():
        raise RuntimeError(f"Missing local Playwright module: {PLAYWRIGHT_MODULE}")
    browser_script = r'''import assert from 'node:assert/strict'
const { chromium } = await import(process.env.TRACEFORGE_PLAYWRIGHT_MODULE)
const baseUrl = process.env.TRACEFORGE_SMOKE_BASE_URL
const traceId = process.env.TRACEFORGE_SMOKE_TRACE_ID
const fixturePath = process.env.TRACEFORGE_SMOKE_FIXTURE
const expectedSpans = JSON.parse(process.env.TRACEFORGE_SMOKE_EXPECTED_SPANS)
const screenshotPath = process.env.TRACEFORGE_SMOKE_SCREENSHOT
const browser = await chromium.launch({ headless: true, args: ['--no-sandbox'] })
const page = await browser.newPage()
const pageErrors = []
page.on('pageerror', error => pageErrors.push(error.message))
try {
  await page.goto(`${baseUrl}/?view=service_map`, { waitUntil: 'domcontentloaded' })
  await page.locator('input[aria-label="选择 OTLP JSON 文件"]').setInputFiles(fixturePath)
  const importMessage = page.locator('.service-map-success')
  await importMessage.waitFor({ state: 'visible', timeout: 30000 })
  assert.match(await importMessage.innerText(), new RegExp(`${expectedSpans.length} spans 已导入`))

  await page.goto(`${baseUrl}/?view=service_map&trace_id=${encodeURIComponent(traceId)}`, { waitUntil: 'domcontentloaded' })
  const waterfall = page.locator('section[aria-label="链路瀑布图"]')
  await waterfall.waitFor({ timeout: 30000 })
  const rows = waterfall.locator('.trace-waterfall-chart-row')
  assert.equal(await rows.count(), expectedSpans.length)
  for (const expected of expectedSpans) {
    const row = page.locator(`#trace-waterfall-span-${expected.span_id}`)
    await row.waitFor()
    const label = await row.locator('.trace-waterfall-span-select').innerText()
    assert.match(label, new RegExp(expected.name.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')))
    assert.match(label, new RegExp(`${expected.duration_label} ms`))
    const padding = await row.locator('.trace-waterfall-row-label').evaluate(element => getComputedStyle(element).paddingLeft)
    assert.equal(padding, `${expected.depth * 14 + 5}px`)
  }

  const rootToggle = page.locator(`#trace-waterfall-span-${expectedSpans[0].span_id} .trace-waterfall-toggle`)
  await rootToggle.click()
  await page.locator(`#trace-waterfall-span-${expectedSpans[1].span_id}`).waitFor({ state: 'detached' })
  assert.equal(await rows.count(), 1)
  await rootToggle.click()
  await page.locator(`#trace-waterfall-span-${expectedSpans[2].span_id}`).waitFor()

  const childToggle = page.locator(`#trace-waterfall-span-${expectedSpans[1].span_id} .trace-waterfall-toggle`)
  await childToggle.click()
  await page.locator(`#trace-waterfall-span-${expectedSpans[2].span_id}`).waitFor({ state: 'detached' })
  assert.equal(await rows.count(), 2)
  await childToggle.click()
  await page.locator(`#trace-waterfall-span-${expectedSpans[2].span_id}`).waitFor()

  await page.locator(`#trace-waterfall-span-${expectedSpans[1].span_id} .trace-waterfall-span-select`).click()
  const details = page.locator('aside[aria-label="跨度详情"]')
  await details.waitFor()
  const detailText = await details.innerText()
  assert.match(detailText, new RegExp(expectedSpans[1].name.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')))
  assert.ok(detailText.includes(`Span ID：${expectedSpans[1].span_id}`), detailText)
  assert.ok(detailText.includes(`父跨度\n${expectedSpans[1].parent_span_id}`), detailText)
  assert.ok(detailText.includes(`${expectedSpans[1].duration_label} ms`), detailText)
  await waterfall.screenshot({ path: screenshotPath, animations: 'disabled' })
  assert.deepEqual(pageErrors, [])
  console.log(`TRACE_WATERFALL_BROWSER_REPORT=${JSON.stringify({
    browser: 'Chromium',
    import_message: await importMessage.innerText(),
    visible_span_rows: await rows.count(),
    span_hierarchy: expectedSpans.map(({ span_id, parent_span_id, depth }) => ({ span_id, parent_span_id, depth })),
    collapsed_root_and_child: true,
    selected_span_details: { span_id: expectedSpans[1].span_id, duration_ms: expectedSpans[1].duration_label },
    screenshot_captured: true,
    browser_page_errors: pageErrors,
  })}`)
} finally {
  await browser.close()
}
'''
    screenshot_path.parent.mkdir(parents=True, exist_ok=True)
    expected_spans = [
        {**span, "duration_label": f"{span['duration_ms']:.2f}"}
        for span in spans
    ]
    browser_env = {
        **os.environ,
        "PLAYWRIGHT_BROWSERS_PATH": str(PLAYWRIGHT_BROWSERS),
        "TRACEFORGE_PLAYWRIGHT_MODULE": PLAYWRIGHT_MODULE.as_uri(),
        "TRACEFORGE_SMOKE_BASE_URL": base_url,
        "TRACEFORGE_SMOKE_TRACE_ID": TRACE_ID,
        "TRACEFORGE_SMOKE_FIXTURE": str(FIXTURE),
        "TRACEFORGE_SMOKE_EXPECTED_SPANS": json.dumps(expected_spans),
        "TRACEFORGE_SMOKE_SCREENSHOT": str(screenshot_path.resolve()),
    }
    result = subprocess.run(["node", "--input-type=module", "-e", browser_script], cwd=ROOT,
                            env=browser_env, capture_output=True, text=True, timeout=120, check=False)
    output = result.stdout + result.stderr
    if result.returncode != 0:
        raise RuntimeError("Chromium trace waterfall smoke failed:\n" + output[-6000:])
    report_line = next((line for line in output.splitlines() if line.startswith("TRACE_WATERFALL_BROWSER_REPORT=")), None)
    if not report_line:
        raise RuntimeError("Chromium smoke did not return a browser report:\n" + output[-4000:])
    return json.loads(report_line.partition("=")[2])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, help="write allowlisted successful smoke evidence as JSON")
    parser.add_argument(
        "--screenshot",
        type=Path,
        default=ROOT / ".factory-tmp" / "trace-waterfall-smoke.png",
        help="write the browser screenshot (defaults to an ignored workspace path)",
    )
    args = parser.parse_args()

    spans = fixture_spans()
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
            browser = run_browser_smoke(base_url, spans, args.screenshot)

            detail_status, detail = get_json(base_url, f"/api/traces/{TRACE_ID}")
            assert detail_status == 200, detail
            waterfall = detail["waterfall"]
            assert [row["span_id"] for row in waterfall["rows"]] == [span["span_id"] for span in EXPECTED_SPANS], waterfall
            assert [row["depth"] for row in waterfall["rows"]] == [span["depth"] for span in EXPECTED_SPANS], waterfall
            assert [row["parent_span_id"] for row in waterfall["rows"]] == [span["parent_span_id"] for span in EXPECTED_SPANS], waterfall
            assert not waterfall["parallel_intervals"], waterfall
            screenshot = args.screenshot.resolve()
            try:
                screenshot_label = screenshot.relative_to(ROOT).as_posix()
            except ValueError:
                screenshot_label = screenshot.name
            report = {
                "status": "passed",
                "verified_at_utc": datetime.now(UTC).isoformat(),
                "trace_source": "checked-in investigation-sample.json uploaded through the service-map UI",
                "trace_id": TRACE_ID,
                "imported_spans": len(spans),
                "waterfall": {
                    "rows": len(waterfall["rows"]),
                    "duration_ns": waterfall["duration_ns"],
                    "span_hierarchy": [
                        {"span_id": row["span_id"], "parent_span_id": row["parent_span_id"], "depth": row["depth"]}
                        for row in waterfall["rows"]
                    ],
                    "parallel_intervals": len(waterfall["parallel_intervals"]),
                },
                "screenshot": screenshot_label,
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
