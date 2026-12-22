"""Verify OTLP trace recovery through the API, exports, and browser UI."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.request import Request, urlopen

from smoke_trace_waterfall import choose_port, measured_trace, wait_for_service

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REPORT = ROOT / "docs" / "evidence" / "traceforge-current-ci-recovery-smoke.json"
PLAYWRIGHT_MODULE = ROOT / ".factory-tmp" / "node_modules" / "playwright" / "index.mjs"
PLAYWRIGHT_BROWSERS = Path(os.environ.get("PLAYWRIGHT_BROWSERS_PATH", ROOT / ".factory-tmp" / "browsers"))


def request(base_url: str, path: str, *, method: str = "GET", body: object | None = None):
    encoded = json.dumps(body).encode("utf-8") if body is not None else None
    req = Request(base_url + path, data=encoded, method=method,
                  headers={"Content-Type": "application/json"} if encoded is not None else {})
    with urlopen(req, timeout=10) as response:
        headers = {key.lower(): value for key, value in response.headers.items()}
        return response.status, response.read(), headers


def run_browser_smoke(base_url: str, trace_id: str, span_ids: dict[str, str]) -> dict:
    configured_module = os.environ.get("TRACEFORGE_PLAYWRIGHT_MODULE", str(PLAYWRIGHT_MODULE))
    playwright_module = Path(configured_module).expanduser().resolve()
    if not playwright_module.is_file():
        raise RuntimeError(
            f"Playwright module was not found at {playwright_module}. "
            "Set TRACEFORGE_PLAYWRIGHT_MODULE to the path to playwright/index.mjs."
        )

    browser_script = r'''import assert from 'node:assert/strict'
const { chromium } = await import(process.env.TRACEFORGE_PLAYWRIGHT_MODULE)
const baseUrl = process.env.TRACEFORGE_SMOKE_BASE_URL
const traceId = process.env.TRACEFORGE_SMOKE_TRACE_ID
const selectedSpanId = process.env.TRACEFORGE_SMOKE_SELECTED_SPAN_ID
const spanIds = JSON.parse(process.env.TRACEFORGE_SMOKE_SPAN_IDS)
const browser = await chromium.launch({ headless: true, args: ['--no-sandbox'] })
const page = await browser.newPage()
const pageErrors = []
const consoleErrors = []
const http5xx = []
page.on('pageerror', error => pageErrors.push(error.message))
page.on('console', message => {
  if (message.type() === 'error') consoleErrors.push(message.text())
})
page.on('response', response => {
  if (response.status() >= 500) http5xx.push({ status: response.status(), url: response.url() })
})
try {
  await page.goto(`${baseUrl}/?view=service_map&trace_id=${encodeURIComponent(traceId)}`, { waitUntil: 'domcontentloaded' })
  const waterfall = page.locator('section[aria-label="链路瀑布图"]')
  await waterfall.waitFor({ timeout: 30000 })
  const bars = waterfall.locator('.trace-waterfall-span-bar')
  await bars.first().waitFor()
  assert.equal(await bars.count(), 3)
  assert.equal(await waterfall.locator('.trace-waterfall-parallel-band').count(), 1)

  const positions = {}
  for (const [name, id] of Object.entries(spanIds)) {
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
  await page.waitForTimeout(250)
  assert.deepEqual(pageErrors, [])
  assert.deepEqual(consoleErrors, [])
  assert.deepEqual(http5xx, [])
  console.log(JSON.stringify({
    browser: 'Chromium',
    trace_detail_opened: true,
    visible_span_bars: await bars.count(),
    visible_parallel_bands: await waterfall.locator('.trace-waterfall-parallel-band').count(),
    sibling_bar_positions_percent: positions,
    clicked_span_details_visible: true,
    page_errors: pageErrors,
    console_errors: consoleErrors,
    http_5xx_responses: http5xx,
  }))
} finally {
  await browser.close()
}
'''
    browser_env = {
        **os.environ,
        "PLAYWRIGHT_BROWSERS_PATH": str(PLAYWRIGHT_BROWSERS),
        "TRACEFORGE_PLAYWRIGHT_MODULE": playwright_module.as_uri(),
        "TRACEFORGE_SMOKE_BASE_URL": base_url,
        "TRACEFORGE_SMOKE_TRACE_ID": trace_id,
        "TRACEFORGE_SMOKE_SELECTED_SPAN_ID": span_ids["right"],
        "TRACEFORGE_SMOKE_SPAN_IDS": json.dumps(span_ids),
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
        raise RuntimeError("Chromium current-CI recovery smoke failed:\n" + (result.stdout + result.stderr)[-6000:])
    return json.loads(result.stdout)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, default=DEFAULT_REPORT,
                        help="write successful smoke evidence as JSON")
    args = parser.parse_args()

    payload, trace_id, span_ids = measured_trace()
    right_span = next(
        span for span in payload["resourceSpans"][0]["scopeSpans"][0]["spans"]
        if span["spanId"] == span_ids["right"]
    )
    right_span["status"] = {"code": 2, "message": "inventory upstream timeout"}

    port = choose_port()
    base_url = f"http://127.0.0.1:{port}"
    with tempfile.TemporaryDirectory(prefix="traceforge-current-ci-recovery-") as data_dir:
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
            cwd=ROOT,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            health = wait_for_service(process, base_url)

            import_status, import_bytes, _ = request(base_url, "/api/traces/import", method="POST", body=payload)
            imported = json.loads(import_bytes)
            assert import_status == 201 and imported["accepted"] == 3 and imported["rejected"] == 0, imported

            detail_status, detail_bytes, _ = request(base_url, f"/api/traces/{trace_id}")
            detail = json.loads(detail_bytes)
            assert detail_status == 200, detail
            waterfall = detail["waterfall"]
            assert len(waterfall["rows"]) == 3, waterfall
            assert len(waterfall["parallel_intervals"]) == 1, waterfall
            overlap = waterfall["parallel_intervals"][0]
            assert set(overlap["span_ids"]) == {span_ids["left"], span_ids["right"]}, overlap
            assert overlap["duration_ns"] > 0, overlap

            json_status, report_bytes, _ = request(
                base_url, f"/api/traces/{trace_id}/incident-report?format=json")
            incident_report = json.loads(report_bytes)
            assert json_status == 200, incident_report
            assert incident_report["trace_ids"] == [trace_id], incident_report
            assert incident_report["error_count"] == 1, incident_report
            assert "inventory upstream timeout" in json.dumps(incident_report), incident_report

            markdown_status, markdown_bytes, headers = request(
                base_url, f"/api/traces/{trace_id}/incident-report?format=markdown")
            markdown = markdown_bytes.decode("utf-8")
            assert markdown_status == 200, markdown
            assert headers["content-type"].startswith("text/markdown"), headers
            assert "attachment;" in headers["content-disposition"], headers
            assert all(value in markdown for value in (trace_id, "checkout request", "fetch inventory",
                                                        "inventory upstream timeout")), markdown

            browser = run_browser_smoke(base_url, trace_id, span_ids)
            report = {
                "status": "passed",
                "verified_at_utc": datetime.now(UTC).isoformat(),
                "service": {
                    "health_status": health["status"],
                    "mode": "local isolated data directory",
                },
                "trace_source": "locally measured concurrent operations exported as OTLP",
                "trace_id": trace_id,
                "import": {
                    "http_status": import_status,
                    "accepted_spans": imported["accepted"],
                    "rejected_spans": imported["rejected"],
                },
                "detail": {
                    "http_status": detail_status,
                    "waterfall_rows": len(waterfall["rows"]),
                    "parallel_interval_ns": overlap["duration_ns"],
                    "overlapping_spans": len(overlap["span_ids"]),
                },
                "incident_reports": {
                    "json_http_status": json_status,
                    "markdown_http_status": markdown_status,
                    "error_count": incident_report["error_count"],
                    "error_message_present": "inventory upstream timeout" in markdown,
                    "markdown_content_type": headers["content-type"],
                    "markdown_attachment": "attachment;" in headers["content-disposition"],
                },
                "browser": browser,
            }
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
