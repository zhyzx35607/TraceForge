"""用实际 HTTP 请求生成跨度，再验证运行详情、交互火焰图及 SVG 导出。"""

from __future__ import annotations

import argparse
import json
import math
import os
import socket
import subprocess
import sys
import tempfile
import time
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from urllib.error import URLError
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
SCRATCH = ROOT / ".factory-tmp"


def request(base_url: str, path: str, body: dict | None = None):
    encoded = json.dumps(body).encode() if body is not None else None
    req = Request(base_url + path, data=encoded,
                  headers={"Content-Type": "application/json"} if encoded else {})
    with urlopen(req, timeout=15) as response:
        return response.status, response.headers, response.read()


def get_json(base_url: str, path: str, body: dict | None = None):
    status, _, content = request(base_url, path, body)
    return status, json.loads(content)


def check_graph(base_url: str, trace_id: str, spans: list[dict]) -> dict:
    status, graph = get_json(base_url, f"/api/traces/{trace_id}/flamegraph")
    assert status == 200 and graph["span_count"] == len(spans)
    by_id = {span["spanId"]: span for span in spans}
    rows = {row["span_id"]: row for row in graph["rows"]}
    first = min(int(span["startTimeUnixNano"]) for span in spans)
    last = max(int(span["endTimeUnixNano"]) for span in spans)
    assert graph["total_duration_ms"] == (last - first) / 1_000_000
    for ident, span in by_id.items():
        row = rows[ident]
        parent = span["parentSpanId"] or None
        start, end = int(span["startTimeUnixNano"]), int(span["endTimeUnixNano"])
        duration = (end - start) / 1_000_000
        # 此真实示例每个父跨度只有一个直接子跨度。
        children = [child for child in spans if child["parentSpanId"] == ident]
        child_time = sum(int(child["endTimeUnixNano"]) - int(child["startTimeUnixNano"]) for child in children)
        assert row["name"] == span["name"] and row["service"] == span["service"]
        assert row["parent_span_id"] == parent and row["call_count"] == 1
        assert row["duration_ms"] == duration and row["start_offset_ms"] == (start - first) / 1_000_000
        assert math.isclose(row["exclusive_ms"], (end - start - child_time) / 1_000_000)
        assert row["depth"] == (rows[parent]["depth"] + 1 if parent else 0)
        assert row["row"] >= row["depth"]
        assert row["raw"]["span_id"] == ident and row["raw"]["start_time_unix_nano"] == start
        link = urlsplit(row["detail_url"])
        assert parse_qs(link.query)["span_id"] == [ident]
    assert graph["row_count"] == 3 and sorted(row["depth"] for row in graph["rows"]) == [0, 1, 2]
    return graph


BROWSER_SCRIPT = r'''
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { readFile } from 'node:fs/promises'
import { join } from 'node:path'
import { pathToFileURL } from 'node:url'
const { chromium } = await import(process.env.TRACEFORGE_PLAYWRIGHT_MODULE)
const { baseUrl, graph, artifacts } = JSON.parse(process.env.TRACEFORGE_SMOKE_INPUT)
const leaf = graph.rows.find(row => row.depth === 2)
const browser = await chromium.launch({ headless: true, args: ['--no-sandbox'] })
const context = await browser.newContext({ viewport: { width: 1440, height: 1100 } })
const errors = []
context.on('page', page => page.on('pageerror', error => errors.push(error.message)))
const page = await context.newPage()
async function validateSvg(path) {
  const source = await readFile(path, 'utf8')
  const parsed = await page.evaluate(source => {
    const doc = new DOMParser().parseFromString(source, 'image/svg+xml')
    return { errors: doc.querySelectorAll('parsererror').length,
      graph: JSON.parse(doc.querySelector('#fg-data').textContent),
      blocks: doc.querySelectorAll('g.fg-block').length,
      scripts: doc.querySelectorAll('script').length }
  }, source)
  assert.equal(parsed.errors, 0)
  assert.deepEqual(parsed.graph, graph)
  assert.equal(parsed.blocks, graph.span_count)
  assert.ok(parsed.scripts >= 2)
  return { bytes: Buffer.byteLength(source), sha256: createHash('sha256').update(source).digest('hex') }
}
try {
  await page.goto(`${baseUrl}/?view=service_map&trace_id=${graph.trace_id}`, { waitUntil: 'networkidle' })
  await page.locator('#trace-detail').getByRole('button', { name: '打开火焰图', exact: true }).click()
  const section = page.getByRole('region', { name: '追踪火焰图', exact: true })
  await section.locator('g[data-span-id]').first().waitFor()
  assert.equal(await section.locator('g[data-span-id]').count(), graph.span_count)
  for (const row of graph.rows) {
    const block = section.locator(`g[data-span-id="${row.span_id}"]`)
    assert.equal(await block.getAttribute('data-parent-span-id'), row.parent_span_id || '')
    assert.equal(Number(await block.getAttribute('data-depth')), row.depth)
    assert.match(await block.getAttribute('aria-label'), /总耗时.*独占耗时/)
  }
  const search = section.getByLabel('搜索跨度', { exact: true })
  await search.fill('billing')
  await section.getByText('找到 2 个跨度', { exact: true }).waitFor()
  await search.fill(leaf.span_id)
  await section.getByText('找到 1 个跨度', { exact: true }).waitFor()
  await section.getByRole('button', { name: `定位跨度 ${leaf.name}`, exact: true }).click()
  const chart = section.locator('.flamegraph-chart')
  assert.ok(Number(await chart.getAttribute('data-range-end')) - Number(await chart.getAttribute('data-range-start')) < graph.total_duration_ms)
  await section.locator(`g[data-span-id="${leaf.span_id}"]`).click()
  const detail = section.getByTestId('flamegraph-span-detail')
  const metric = label => detail.locator('dl > div').filter({ has: page.getByText(label, { exact: true }) }).locator('dd').innerText()
  const duration = value => `${value.toLocaleString('zh-CN', { maximumFractionDigits: 3 })} ms`
  assert.equal(await metric('总耗时'), duration(leaf.duration_ms))
  assert.equal(await metric('独占耗时'), duration(leaf.exclusive_ms))
  assert.equal(await metric('调用次数'), String(leaf.call_count))
  await detail.getByText('原始跨度 JSON', { exact: true }).click()
  assert.deepEqual(JSON.parse(await detail.locator('pre').innerText()), leaf.raw)
  await section.getByRole('button', { name: '重置缩放', exact: true }).click()
  await section.getByRole('button', { name: '放大', exact: true }).click()
  const zoomedWidth = Number(await chart.getAttribute('data-range-end')) - Number(await chart.getAttribute('data-range-start'))
  assert.ok(zoomedWidth < graph.total_duration_ms)
  await section.getByRole('button', { name: '缩小', exact: true }).click()
  const zoomedOutWidth = Number(await chart.getAttribute('data-range-end')) - Number(await chart.getAttribute('data-range-start'))
  assert.ok(zoomedOutWidth > zoomedWidth)
  await page.screenshot({ path: join(artifacts, 'run-flamegraph.png'), fullPage: true })
  const appDownloadPromise = page.waitForEvent('download')
  await section.getByRole('button', { name: '导出 SVG', exact: true }).click()
  const appDownload = await appDownloadPromise
  assert.equal(appDownload.suggestedFilename(), `traceforge-${graph.trace_id}-flamegraph.svg`)
  const appPath = join(artifacts, 'app-export.svg')
  await appDownload.saveAs(appPath)
  const appExport = await validateSvg(appPath)
  await detail.getByRole('link', { name: '查看原始跨度详情', exact: true }).click()
  await page.locator(`#trace-span-${leaf.span_id}`).waitFor({ state: 'visible' })
  assert.equal(new URL(page.url()).searchParams.get('span_id'), leaf.span_id)

  const standalone = await context.newPage()
  await standalone.goto(`${baseUrl}/api/traces/${graph.trace_id}/flamegraph.html`, { waitUntil: 'networkidle' })
  assert.equal(await standalone.locator('g.fg-block').count(), graph.span_count)
  await standalone.locator('#fg-search').fill(leaf.span_id)
  assert.equal(await standalone.locator('#fg-search-status').innerText(), '1 个匹配')
  await standalone.locator('#fg-next').click()
  const svg = standalone.locator('#traceforge-flamegraph')
  assert.equal(await svg.getAttribute('data-selected-span-id'), leaf.span_id)
  await standalone.locator(`g.fg-block[data-span-id="${leaf.span_id}"]`).click()
  assert.equal(await standalone.locator('#fg-detail-name').innerText(), leaf.name)
  assert.equal(await standalone.locator('#fg-detail-timing').innerText(),
    `总耗时 ${leaf.duration_ms.toFixed(3)} ms · 独占耗时 ${leaf.exclusive_ms.toFixed(3)} ms · 调用次数 ${leaf.call_count}`)
  await standalone.locator('#fg-raw-details summary').click()
  assert.deepEqual(JSON.parse(await standalone.locator('#fg-detail-raw').innerText()), leaf.raw)
  assert.equal(new URL(await standalone.locator('#fg-detail-link').getAttribute('href'), baseUrl).searchParams.get('span_id'), leaf.span_id)
  await standalone.locator('#fg-focus').click()
  assert.ok(Number(await svg.getAttribute('data-view-end-ms')) - Number(await svg.getAttribute('data-view-start-ms')) < graph.total_duration_ms)
  const standaloneDownloadPromise = standalone.waitForEvent('download')
  await standalone.locator('#fg-export').click()
  const standaloneDownload = await standaloneDownloadPromise
  const interactivePath = join(artifacts, 'interactive-export.svg')
  await standaloneDownload.saveAs(interactivePath)
  const interactiveExport = await validateSvg(interactivePath)
  const appReopened = await context.newPage()
  await appReopened.goto(pathToFileURL(appPath).href, { waitUntil: 'load' })
  await appReopened.locator('#traceforge-flamegraph').waitFor()
  await appReopened.locator('#fg-search').fill(leaf.span_id)
  assert.equal(await appReopened.locator('#fg-search-status').innerText(), '1 个匹配')
  await appReopened.locator('#fg-next').click()
  await appReopened.locator(`g.fg-block[data-span-id="${leaf.span_id}"]`).click()
  assert.equal(await appReopened.locator('#fg-detail-name').innerText(), leaf.name)
  assert.deepEqual(JSON.parse(await appReopened.locator('#fg-detail-raw').innerText()), leaf.raw)
  const reopened = await context.newPage()
  await reopened.goto(pathToFileURL(interactivePath).href, { waitUntil: 'load' })
  assert.equal(await reopened.locator('#traceforge-flamegraph').getAttribute('data-selected-span-id'), leaf.span_id)
  await reopened.locator('#fg-search').fill('gateway')
  assert.equal(await reopened.locator('#fg-search-status').innerText(), '2 个匹配')
  await reopened.locator('#fg-next').click()
  assert.match(await reopened.locator('#fg-detail-service').innerText(), /gateway/)
  assert.deepEqual(errors, [])
  console.log(JSON.stringify({ browser: 'Chromium', real_detail_entry: true, parent_hierarchy_checked: true,
    search_and_location: true, metric_values_checked: true, raw_span_detail: true, zoom: true, original_detail_navigation: true,
    standalone_html: true, app_downloaded_svg_reopened_and_interactive: true,
    exported_svg_reopened_and_interactive: true,
    app_export: appExport, interactive_export: interactiveExport, page_errors: errors }))
} finally {
  await browser.close()
}
'''


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, help="保存 JSON 验证记录与同名目录内的截图和 SVG")
    args = parser.parse_args()
    SCRATCH.mkdir(exist_ok=True)
    env = os.environ.copy()
    for key in ("API_KEY", "API_TOKEN", "BASE_URL", "MODEL"):
        env.pop(f"TRACEFORGE_{key}", None)
    env.update(TRACEFORGE_ALLOWED_ROOTS="[]", TRACEFORGE_DEMO_ONLY="1")
    module = SCRATCH / "node_modules" / "playwright" / "index.mjs"
    if not module.is_file():
        raise RuntimeError("请先在 .factory-tmp 安装 Playwright 与 Chromium，参见火焰图验证记录")
    env["TRACEFORGE_PLAYWRIGHT_MODULE"] = module.as_uri()
    env["PLAYWRIGHT_BROWSERS_PATH"] = str(SCRATCH / "browsers")
    collected = subprocess.run([sys.executable, "examples/service_calls/run.py"], cwd=ROOT, env=env,
                               capture_output=True, text=True, encoding="utf-8", timeout=30, check=True)
    payload = json.loads(collected.stdout)
    traces = defaultdict(list)
    for resource in payload["resourceSpans"]:
        service = next(item["value"]["stringValue"] for item in resource["resource"]["attributes"]
                       if item["key"] == "service.name")
        for scope in resource["scopeSpans"]:
            for span in scope["spans"]:
                traces[span["traceId"]].append({**span, "service": service})
    assert len(traces) == 2 and sum(map(len, traces.values())) == 6
    with tempfile.TemporaryDirectory(prefix="flamegraph-", dir=SCRATCH) as scratch:
        work = Path(scratch)
        artifacts = args.report.resolve().with_suffix("") if args.report else work / "artifacts"
        artifacts.mkdir(parents=True, exist_ok=True)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        base_url = f"http://127.0.0.1:{port}"
        env["TRACEFORGE_DATA_DIR"] = str(work / "data")
        with (work / "server.log").open("w", encoding="utf-8") as log:
            process = subprocess.Popen([sys.executable, "-m", "traceforge", "serve", "--port", str(port)],
                                       cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
            try:
                for _ in range(300):
                    if process.poll() is not None:
                        raise RuntimeError((work / "server.log").read_text(encoding="utf-8", errors="replace"))
                    try:
                        if get_json(base_url, "/api/health")[1]["status"] == "ok":
                            break
                    except (OSError, URLError):
                        time.sleep(0.2)
                else:
                    raise TimeoutError("TraceForge 60 秒内未就绪")
                status, imported = get_json(base_url, "/api/traces/import", payload)
                assert status == 201 and imported["accepted"] == 6 and imported["rejected"] == 0
                graphs = [check_graph(base_url, ident, spans) for ident, spans in traces.items()]
                env["TRACEFORGE_SMOKE_INPUT"] = json.dumps({"baseUrl": base_url, "graph": graphs[0],
                                                            "artifacts": str(artifacts)})
                browser = subprocess.run(["node", "--input-type=module", "-e", BROWSER_SCRIPT], cwd=ROOT,
                                         env=env, capture_output=True, text=True, encoding="utf-8",
                                         timeout=120, check=False)
                if browser.returncode:
                    raise RuntimeError(browser.stdout + browser.stderr)
                report = {"status": "passed", "executed_at": datetime.now(UTC).isoformat(),
                          "source": "实际本地 gateway/billing HTTP 请求采集，未调用 LLM", "traces": len(graphs),
                          "spans": imported["accepted"], "api_parent_and_timing_checks": True,
                          "trace_durations_ms": [graph["total_duration_ms"] for graph in graphs],
                          "browser": json.loads(browser.stdout), "artifacts": str(artifacts.relative_to(ROOT))}
                if args.report:
                    args.report.parent.mkdir(parents=True, exist_ok=True)
                    args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                print(json.dumps(report, ensure_ascii=False, indent=2))
            finally:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)


if __name__ == "__main__":
    main()
