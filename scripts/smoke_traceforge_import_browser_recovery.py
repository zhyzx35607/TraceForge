"""Import the packaged OTLP fixture over HTTP and retain real Chromium recovery evidence."""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import tempfile
import traceback
from datetime import UTC, datetime
from pathlib import Path

from smoke_trace_waterfall import (
    FIXTURE,
    PLAYWRIGHT_BROWSERS,
    PLAYWRIGHT_MODULE,
    ROOT,
    choose_port,
    fixture_expectations,
    get_json,
    request,
    wait_for_service,
)

EXPECTED = [
    {"span_id": "1111111111111111", "name": "POST /checkout", "parent_span_id": None,
     "depth": 0, "duration_ms": 250},
    {"span_id": "2222222222222222", "name": "SELECT orders", "parent_span_id": "1111111111111111",
     "depth": 1, "duration_ms": 190},
    {"span_id": "3333333333333333", "name": "orders query", "parent_span_id": "2222222222222222",
     "depth": 2, "duration_ms": 170},
]

BROWSER_SCRIPT = r'''import assert from 'node:assert/strict'
import { writeFileSync } from 'node:fs'
const expected = JSON.parse(process.env.TRACEFORGE_SMOKE_EXPECTED)
const result = { browser: 'Chromium', rows: [], console_errors: [], page_errors: [], http_5xx: [] }
let browser
let page
try {
  const { chromium } = await import(process.env.TRACEFORGE_PLAYWRIGHT_MODULE)
  browser = await chromium.launch({ headless: true, args: ['--no-sandbox'] })
  page = await browser.newPage({ viewport: { width: 1440, height: 1100 } })
  page.setDefaultTimeout(15000)
  page.on('console', message => {
    if (message.type() === 'error') {
      result.console_errors.push(message.text())
      console.error(`console.error: ${message.text()}`)
    }
  })
  page.on('pageerror', error => {
    result.page_errors.push(error.message)
    console.error(`pageerror: ${error.stack || error.message}`)
  })
  page.on('response', response => {
    if (response.status() >= 500 && response.status() <= 599) {
      result.http_5xx.push({ status: response.status(), url: response.url() })
      console.error(`HTTP ${response.status()}: ${response.url()}`)
    }
  })
  await page.goto(`${process.env.TRACEFORGE_SMOKE_BASE_URL}/?view=service_map&trace_id=${
    encodeURIComponent(process.env.TRACEFORGE_SMOKE_TRACE_ID)}`, { waitUntil: 'networkidle' })
  const waterfall = page.locator('section[aria-label="链路瀑布图"]')
  await waterfall.locator('.trace-waterfall-span-bar').first().waitFor()
  assert.equal(await waterfall.locator('.trace-waterfall-chart-row').count(), 3)
  for (const span of expected) {
    const row = page.locator(`#trace-waterfall-span-${span.span_id}`)
    assert.equal(await row.locator('.trace-waterfall-span-select strong').innerText(), span.name)
    const padding = await row.locator('.trace-waterfall-row-label').evaluate(
      element => Number.parseFloat(getComputedStyle(element).paddingLeft))
    const depth = (padding - 5) / 14
    assert.equal(depth, span.depth, `${span.name}: rendered parent depth`)
    await row.getByText(`checkout-api · ${span.duration_ms.toFixed(2)} ms`, { exact: true }).waitFor()
    assert.equal(await row.locator('.trace-waterfall-status').innerText(), span.depth ? 'ERROR' : 'OK')
    result.rows.push({ ...span, rendered_depth: depth, duration_visible: true })
    console.log(`Verified ${span.name}: depth ${depth}, ${span.duration_ms} ms`)
  }
  await page.locator('#trace-waterfall-span-3333333333333333 .trace-waterfall-span-bar').click()
  const details = page.locator('aside[aria-label="跨度详情"]')
  await details.getByText('orders query', { exact: true }).waitFor()
  await details.getByText('170.00 ms', { exact: true }).waitFor()
  await details.getByText('2222222222222222', { exact: true }).waitFor()
  const errorRow = page.locator('#trace-waterfall-span-3333333333333333')
  assert.equal(await errorRow.locator('.trace-waterfall-status').innerText(), 'ERROR')
  await page.waitForLoadState('networkidle')
  result.depth_2_error_location = { name: 'orders query', span_id: '3333333333333333', status: 'ERROR' }
} catch (error) {
  result.error = error.stack || String(error)
  console.error(result.error)
} finally {
  if (page) {
    try {
      const waterfall = page.locator('section[aria-label="链路瀑布图"]')
      const target = await waterfall.isVisible() ? waterfall : page
      await target.screenshot({ path: process.env.TRACEFORGE_SMOKE_SCREENSHOT,
        animations: 'disabled', mask: [page.locator('input, textarea')] })
      result.screenshot = 'browser.png'
      result.screenshot_sanitization = 'isolated fixture-only service; input and textarea elements masked'
    } catch (error) {
      result.screenshot_error = error.stack || String(error)
      console.error(result.screenshot_error)
    }
  }
  if (browser) await browser.close()
  result.exit_code = result.error || result.screenshot_error || !result.screenshot ||
    result.console_errors.length || result.page_errors.length || result.http_5xx.length ? 1 : 0
  result.status = result.exit_code ? 'failed' : 'passed'
  writeFileSync(process.env.TRACEFORGE_SMOKE_BROWSER_REPORT, JSON.stringify(result, null, 2) + '\n')
  console.log(JSON.stringify(result))
  process.exitCode = result.exit_code
}
'''


def sanitized(value):
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from traceforge.retrieval import redact

    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {key: sanitized(item) for key, item in value.items()}
    if isinstance(value, list):
        return [sanitized(item) for item in value]
    return value


def stop_process(process: subprocess.Popen | None) -> None:
    if process is None or process.poll() is not None:
        return
    if os.name == "posix":
        os.killpg(process.pid, signal.SIGTERM)
    else:
        process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        if os.name == "posix":
            os.killpg(process.pid, signal.SIGKILL)
        else:
            process.kill()
        process.wait(timeout=5)


def run_browser(base_url: str, trace_id: str, evidence_dir: Path, report: dict) -> None:
    browser_report = evidence_dir / "browser.json"
    env = {
        **os.environ,
        "PLAYWRIGHT_BROWSERS_PATH": str(PLAYWRIGHT_BROWSERS),
        "TRACEFORGE_PLAYWRIGHT_MODULE": PLAYWRIGHT_MODULE.as_uri(),
        "TRACEFORGE_SMOKE_BASE_URL": base_url,
        "TRACEFORGE_SMOKE_TRACE_ID": trace_id,
        "TRACEFORGE_SMOKE_EXPECTED": json.dumps(EXPECTED),
        "TRACEFORGE_SMOKE_SCREENSHOT": str(evidence_dir / "browser.png"),
        "TRACEFORGE_SMOKE_BROWSER_REPORT": str(browser_report),
    }
    process = subprocess.Popen(
        ["node", "--input-type=module", "-e", BROWSER_SCRIPT], cwd=ROOT, env=env,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=os.name == "posix",
    )
    try:
        stdout, stderr = process.communicate(timeout=120)
    except subprocess.TimeoutExpired:
        stop_process(process)
        stdout, stderr = process.communicate()
        report["browser"]["timed_out"] = True
    finally:
        stop_process(process)
    report["browser"].update(exit_code=process.returncode, stdout=stdout, stderr=stderr)
    if browser_report.is_file():
        report["browser"]["observations"] = json.loads(browser_report.read_text(encoding="utf-8"))
    assert process.returncode == 0, f"Chromium smoke failed with exit code {process.returncode}"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence-dir", type=Path, default=ROOT / ".factory-tmp" / "import-browser-recovery")
    args = parser.parse_args()
    evidence_dir = args.evidence_dir.resolve()
    evidence_dir.mkdir(parents=True, exist_ok=True)
    for filename in ("browser.json", "browser.png"):
        (evidence_dir / filename).unlink(missing_ok=True)
    report = {
        "status": "failed", "exit_code": 1, "started_at_utc": datetime.now(UTC).isoformat(),
        "trace_source": "packaged OTLP fixture; no LLM run", "fixture": str(FIXTURE.relative_to(ROOT)),
        "browser": {"exit_code": None, "stdout": "", "stderr": ""},
        "service": {"exit_code": None, "stdout": "", "stderr": ""},
    }
    process = None
    with tempfile.TemporaryFile(mode="w+", encoding="utf-8") as service_stdout, \
            tempfile.TemporaryFile(mode="w+", encoding="utf-8") as service_stderr:
        try:
            with tempfile.TemporaryDirectory(prefix="traceforge-import-data-") as data_dir:
                env = os.environ.copy()
                for name in ("TRACEFORGE_API_KEY", "TRACEFORGE_API_TOKEN", "TRACEFORGE_BASE_URL", "TRACEFORGE_MODEL"):
                    env.pop(name, None)
                env.update({"TRACEFORGE_DATA_DIR": data_dir, "TRACEFORGE_ALLOWED_ROOTS": "[]",
                            "TRACEFORGE_DEMO_ONLY": "1", "TRACEFORGE_API_KEY": "", "TRACEFORGE_API_TOKEN": ""})
                base_url = f"http://127.0.0.1:{choose_port()}"
                process = subprocess.Popen(
                    [sys.executable, "-m", "traceforge", "serve", "--host", "127.0.0.1",
                     "--port", base_url.rsplit(":", 1)[1]], cwd=ROOT, env=env,
                    stdout=service_stdout, stderr=service_stderr, start_new_session=os.name == "posix",
                )
                wait_for_service(process, base_url)
                trace_id, _ = fixture_expectations()
                report["trace_id"] = trace_id
                status, body = request(base_url, "/api/traces/import", method="POST",
                                       body=json.loads(FIXTURE.read_text(encoding="utf-8")))
                imported = json.loads(body)
                report["import"] = {"method": "POST", "path": "/api/traces/import", "status": status, **imported}
                assert status == 201 and imported["accepted"] == 3 and imported["rejected"] == 0, imported
                status, detail = get_json(base_url, f"/api/traces/{trace_id}")
                assert status == 200, detail
                rows = {row["span_id"]: row for row in detail["waterfall"]["rows"]}
                spans = {span["span_id"]: span for span in detail["spans"]}
                assert len(rows) == 3 and len(spans) == 3, detail
                for expected in EXPECTED:
                    row = rows[expected["span_id"]]
                    for field in ("parent_span_id", "depth"):
                        assert row[field] == expected[field], row
                    assert row["duration_ns"] == expected["duration_ms"] * 1_000_000, row
                    assert spans[expected["span_id"]]["name"] == expected["name"], spans
                assert spans["3333333333333333"]["error_message"] == "database timeout", spans
                report["api_waterfall"] = {"rows": list(rows.values()), "depth_2_error": "database timeout"}
                run_browser(base_url, trace_id, evidence_dir, report)
                report.update(status="passed", exit_code=0)
        except (
            AssertionError,
            ImportError,
            IndexError,
            KeyError,
            OSError,
            RuntimeError,
            TypeError,
            ValueError,
            subprocess.SubprocessError,
        ):
            report["error"] = traceback.format_exc()
        finally:
            stop_process(process)
            service_stdout.seek(0)
            service_stderr.seek(0)
            report["service"].update(exit_code=process.returncode if process else None,
                                     stdout=service_stdout.read(), stderr=service_stderr.read(),
                                     stopped_by_smoke=True)
            report["finished_at_utc"] = datetime.now(UTC).isoformat()
            report = sanitized(report)
            for name in ("browser", "service"):
                for stream in ("stdout", "stderr"):
                    (evidence_dir / f"{name}.{stream}.log").write_text(report[name][stream], encoding="utf-8")
            browser_file = evidence_dir / "browser.json"
            if browser_file.is_file():
                browser_file.write_text(json.dumps(report["browser"]["observations"], ensure_ascii=False,
                                                   indent=2) + "\n", encoding="utf-8")
            encoded = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
            (evidence_dir / "report.json").write_text(encoded, encoding="utf-8")
            print(encoded, end="")
    return report["exit_code"]


if __name__ == "__main__":
    raise SystemExit(main())
