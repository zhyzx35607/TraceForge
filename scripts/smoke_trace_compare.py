"""启动真实本地服务，导入快慢链路并验证比较结果与时间线目标。"""

from __future__ import annotations

import argparse
import hashlib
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
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
FIXTURE_PATH = "examples/traces/slow-fast-db-comparison.json"
FIXTURE = ROOT / FIXTURE_PATH
BASELINE_ID = "a" * 32
CURRENT_ID = "b" * 32
PLAYWRIGHT_MODULE = ROOT / ".factory-tmp" / "node_modules" / "playwright" / "index.mjs"
PLAYWRIGHT_BROWSERS = ROOT / ".factory-tmp" / "browsers"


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


def wait_for_service(process: subprocess.Popen, base_url: str, log_path: Path) -> dict:
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if process.poll() is not None:
            output = log_path.read_text(encoding="utf-8", errors="replace")
            raise RuntimeError(
                f"TraceForge 服务在启动期间退出，退出码 {process.returncode}。服务日志：\n{output}"
            )
        try:
            status, health = get_json(base_url, "/api/health")
            if status == 200 and health.get("status") == "ok":
                return health
        except (OSError, URLError, TimeoutError, json.JSONDecodeError):
            pass
        time.sleep(0.2)
    output = log_path.read_text(encoding="utf-8", errors="replace")
    raise RuntimeError(f"TraceForge 服务在 60 秒内未就绪。服务日志：\n{output}")


def run_browser_smoke(base_url: str, env: dict[str, str]) -> dict:
    if not PLAYWRIGHT_MODULE.is_file():
        raise RuntimeError(f"缺少本地 Playwright 模块：{PLAYWRIGHT_MODULE}")
    browser_env = env.copy()
    browser_env["PLAYWRIGHT_BROWSERS_PATH"] = str(PLAYWRIGHT_BROWSERS)
    browser_script = r'''import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { pathToFileURL } from 'node:url'
const { chromium } = await import(process.env.TRACEFORGE_PLAYWRIGHT_MODULE)

const baseUrl = process.env.TRACEFORGE_SMOKE_BASE_URL
const fixturePath = process.env.TRACEFORGE_SMOKE_FIXTURE
const baselineId = process.env.TRACEFORGE_SMOKE_BASELINE_ID
const currentId = process.env.TRACEFORGE_SMOKE_CURRENT_ID
const browser = await chromium.launch({ headless: true, args: ['--no-sandbox'] })
const context = await browser.newContext({ permissions: ['clipboard-read', 'clipboard-write'] })
const page = await context.newPage()
const pageErrors = []
page.on('pageerror', error => pageErrors.push(error.message))

try {
  await page.goto(`${baseUrl}/?view=service_map`, { waitUntil: 'networkidle' })
  const chooserPromise = page.waitForEvent('filechooser')
  await page.getByRole('button', { name: '导入 OTLP JSON' }).click()
  const chooser = await chooserPromise
  await chooser.setFiles(fixturePath)
  await page.getByText('11 spans 已导入。', { exact: true }).waitFor({ timeout: 30000 })

  await page.getByRole('button', { name: '链路对比' }).click()
  await page.getByLabel('基线链路').selectOption(baselineId)
  await page.getByLabel('当前链路').selectOption(currentId)
  await page.getByRole('button', { name: '开始比较' }).click()
  await page.getByRole('heading', { name: '链路耗时与属性差异' }).waitFor({ timeout: 30000 })
  const comparisonText = await page.locator('.trace-comparison-page').innerText()
  assert.match(comparisonText, /80\.00 ms/)
  assert.match(comparisonText, /150\.00 ms/)
  assert.match(comparisonText, /订单数据库[\s\S]*?10\.00 ms[\s\S]*?70\.00 ms[\s\S]*?60\.00 ms/)

  const reportDownloadPromise = page.waitForEvent('download')
  await page.getByRole('button', { name: '下载对比报告' }).click()
  const reportDownload = await reportDownloadPromise
  assert.match(reportDownload.suggestedFilename(), /^traceforge-comparison-/)
  const reportPath = await reportDownload.path()
  assert.ok(reportPath, '报告下载缺少本地文件')
  const reportHtml = await readFile(reportPath, 'utf8')
  assert.match(reportHtml, /<title>TraceForge 链路比较报告<\/title>/)
  assert.match(reportHtml, /<h1>链路耗时比较<\/h1>/)
  assert.match(reportHtml, /80\.00 ms/)
  assert.match(reportHtml, /150\.00 ms/)
  assert.match(reportHtml, /订单数据库/)
  const reportPage = await context.newPage()
  await reportPage.goto(pathToFileURL(reportPath).href)
  assert.equal(await reportPage.title(), 'TraceForge 链路比较报告')
  assert.equal(await reportPage.getByRole('heading', { name: '链路耗时比较' }).count(), 1)
  const openedReportText = await reportPage.locator('body').innerText()
  assert.match(openedReportText, /80\.000 ms/)
  assert.match(openedReportText, /150\.000 ms/)
  assert.match(openedReportText, /订单数据库/)

  await page.getByRole('button', { name: '复制分享链接' }).click()
  const sharedUrl = await page.evaluate(() => navigator.clipboard.readText())
  const shared = new URL(sharedUrl, baseUrl)
  assert.equal(shared.searchParams.get('view'), 'trace_compare')
  assert.equal(shared.searchParams.get('baseline_trace_id'), baselineId)
  assert.equal(shared.searchParams.get('current_trace_id'), currentId)

  const cartCard = page.locator('.trace-compare-delta').filter({ has: page.getByRole('heading', { name: '读取购物车', exact: true }) })
  await page.getByRole('heading', { name: '读取购物车', exact: true }).first().waitFor()
  assert.equal(await page.getByText('新增调用', { exact: true }).count(), 2)
  assert.ok(await cartCard.count() >= 2)
  const addedCart = page.locator('.trace-compare-delta').filter({ has: page.getByRole('heading', { name: '读取购物车', exact: true }) }).filter({ hasText: '新增调用' }).first()
  assert.equal(await addedCart.getByRole('heading', { name: '读取购物车', exact: true }).count(), 1)
  await page.getByRole('heading', { name: 'POST /授权', exact: true }).waitFor()
  await page.getByText('近似对应', { exact: true }).waitFor()
  const visibleAddedMarkers = await page.getByText('新增调用', { exact: true }).count()
  const visibleApproximateMarker = await page.getByText('近似对应', { exact: true }).count() > 0

  await page.getByRole('heading', { name: '基线原始调用详情' }).waitFor()
  const baselineDetails = page.locator('.trace-compare-original-span').filter({ has: page.getByRole('heading', { name: '基线原始调用详情' }) })
  assert.match(await baselineDetails.innerText(), /查询订单/)
  assert.match(await baselineDetails.innerText(), /db\.system/)

  const databaseCard = page.locator('.trace-compare-delta').filter({ has: page.getByRole('heading', { name: '查询订单', exact: true }) })
  const navigation = []
  for (const side of ['基线', '当前']) {
    const link = databaseCard.getByRole('link', { name: `查看${side}时间线` })
    const href = await link.getAttribute('href')
    assert.ok(href, `${side}时间线链接缺少地址`)
    const target = new URL(href, baseUrl)
    const traceId = target.searchParams.get('trace_id')
    const spanId = target.searchParams.get('span_id')
    assert.equal(traceId, side === '基线' ? baselineId : currentId)
    assert.ok(spanId)
    await link.click()
    await page.getByText('目标 span', { exact: true }).waitFor({ timeout: 30000 })
    const focusedSpan = page.locator(`#live-tail-span-${spanId}`)
    await focusedSpan.waitFor()
    assert.match(await focusedSpan.innerText(), /订单数据库 · 查询订单/)
    assert.match(page.url(), new RegExp(`trace_id=${traceId}`))
    navigation.push({ side, trace_id: traceId, span_id: spanId, target_span_visible: true })
    if (side === '基线') {
      await page.goBack({ waitUntil: 'networkidle' })
      await page.getByRole('heading', { name: '链路耗时与属性差异' }).waitFor({ timeout: 30000 })
    }
  }
  assert.deepEqual(pageErrors, [])
  console.log(`TRACE_COMPARE_BROWSER_REPORT=${JSON.stringify({
    browser: 'Chromium',
    entry: '服务地图 > 导入 OTLP JSON',
    import_status: 'passed',
    imported_spans: 11,
    comparison_selection: { baseline_trace_id: baselineId, current_trace_id: currentId },
    comparison_report: {
      downloaded: true,
      filename: reportDownload.suggestedFilename(),
      opened_in_browser: true,
      contains_total_durations: reportHtml.includes('80.00 ms') && reportHtml.includes('150.00 ms'),
      contains_database_call: reportHtml.includes('订单数据库'),
    },
    share_link: sharedUrl,
    visible_added_markers: visibleAddedMarkers,
    visible_approximate_marker: visibleApproximateMarker,
    database_call_details_visible: true,
    timeline_navigation: navigation,
    browser_page_errors: pageErrors,
  })}`)
} finally {
  await browser.close()
}
'''
    result = subprocess.run(
        ["node", "--input-type=module", "-e", browser_script],
        cwd=ROOT,
        env={
            **browser_env,
            "TRACEFORGE_PLAYWRIGHT_MODULE": PLAYWRIGHT_MODULE.as_uri(),
            "TRACEFORGE_SMOKE_BASE_URL": base_url,
            "TRACEFORGE_SMOKE_FIXTURE": str(FIXTURE),
            "TRACEFORGE_SMOKE_BASELINE_ID": BASELINE_ID,
            "TRACEFORGE_SMOKE_CURRENT_ID": CURRENT_ID,
        },
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=180,
        check=False,
    )
    output = result.stdout + result.stderr
    if result.returncode != 0:
        raise RuntimeError("真实 Chromium 链路比较冒烟失败：\n" + output[-8000:])
    report_line = next((line for line in output.splitlines() if line.startswith("TRACE_COMPARE_BROWSER_REPORT=")), None)
    if not report_line:
        raise RuntimeError("Chromium 冒烟未返回浏览器运行记录。\n" + output[-4000:])
    return json.loads(report_line.partition("=")[2])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--report",
        type=Path,
        help="可选：将冒烟证据写入仓库外的 JSON 文件；默认仅输出到终端",
    )
    args = parser.parse_args()

    fixture_bytes = FIXTURE.read_bytes()
    fixture = json.loads(fixture_bytes)
    port = choose_port()
    base_url = f"http://127.0.0.1:{port}"
    output_dir = ROOT / "output"
    output_dir.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="trace-compare-smoke-", dir=output_dir) as raw_data_dir:
        env = os.environ.copy()
        for name in (
            "TRACEFORGE_API_KEY", "TRACEFORGE_API_TOKEN", "TRACEFORGE_BASE_URL", "TRACEFORGE_MODEL",
        ):
            env.pop(name, None)
        env.update({
            "TMPDIR": raw_data_dir,
            "npm_config_cache": str(ROOT / ".factory-tmp" / "npm-cache"),
            "TRACEFORGE_DATA_DIR": raw_data_dir,
            "TRACEFORGE_ALLOWED_ROOTS": "[]",
            "TRACEFORGE_DEMO_ONLY": "1",
            "TRACEFORGE_API_KEY": "",
            "TRACEFORGE_API_TOKEN": "",
        })
        server_log = Path(raw_data_dir) / "server.log"
        with server_log.open("w", encoding="utf-8") as log_file:
            process = subprocess.Popen(
                [sys.executable, "-m", "traceforge", "serve", "--host", "127.0.0.1", "--port", str(port)],
                cwd=ROOT,
                env=env,
                stdout=log_file,
                stderr=subprocess.STDOUT,
            )
        try:
            health = wait_for_service(process, base_url, server_log)
            page_status, page_bytes = request(base_url, "/?view=trace_compare")
            page = page_bytes.decode("utf-8")
            bundle_match = re.search(r'<script[^>]+src="([^"]+\.js)"', page)
            assert page_status == 200 and '<div id="root"></div>' in page, "请先在 web/ 执行 npm run build"
            assert bundle_match, "构建好的应用入口缺少 JavaScript bundle"
            bundle_status, _ = request(base_url, bundle_match.group(1))
            assert bundle_status == 200, "构建好的应用 bundle 无法加载"

            browser = run_browser_smoke(base_url, env)
            import_status, imported_bytes = request(
                base_url, "/api/traces/import", method="POST", body=fixture,
            )
            imported = json.loads(imported_bytes)
            assert import_status == 201 and imported.get("accepted") == 0, imported

            search_status, selection = get_json(
                base_url,
                "/api/traces/search?" + urlencode({"search": "订单数据库"}),
            )
            selected_ids = {trace["trace_id"] for trace in selection["traces"]}
            assert search_status == 200 and selected_ids == {BASELINE_ID, CURRENT_ID}, selection

            compare_status, comparison_bytes = request(
                base_url,
                "/api/traces/compare",
                method="POST",
                body={"baseline_trace_id": BASELINE_ID, "current_trace_id": CURRENT_ID},
            )
            comparison = json.loads(comparison_bytes)
            assert compare_status == 200, comparison
            baseline, current = comparison["baseline"], comparison["current"]
            assert (baseline["duration_ms"], current["duration_ms"]) == (80, 150), comparison
            database = next(row for row in comparison["span_deltas"] if row["name"] == "查询订单")
            assert (database["match_kind"], database["delta_ms"]) == ("exact", 60), database
            database_delta = next(row for row in comparison["service_deltas"] if row["service"] == "订单数据库")
            assert (database_delta["baseline_ms"], database_delta["current_ms"], database_delta["delta_ms"]) == (
                10, 70, 60,
            ), database_delta
            cart_delta = next(row for row in comparison["service_deltas"] if row["service"] == "购物车缓存")
            assert (cart_delta["baseline_calls"], cart_delta["current_calls"]) == (1, 2), cart_delta
            cart_rows = [row for row in comparison["span_deltas"] if row["name"] == "读取购物车"]
            assert [(row["match_kind"], row["baseline"] is not None, row["current"] is not None)
                    for row in cart_rows] == [("exact", True, True), ("added", False, True)], cart_rows
            stock = next(row for row in comparison["span_deltas"] if row["name"] == "GET /库存")
            assert stock["match_kind"] == "approximate", stock
            authorization = next(
                row for row in comparison["span_deltas"] if row["name"] == "POST /授权"
            )
            assert authorization["match_kind"] == "added", authorization

            timeline_targets = {}
            for row in (database, cart_rows[0], stock, authorization):
                for side in ("baseline", "current"):
                    target = row[side]
                    if target is None:
                        continue
                    timeline_status, timeline = get_json(base_url, f"/api/traces/{target['trace_id']}")
                    span_ids = {span["span_id"] for span in timeline["spans"]}
                    assert timeline_status == 200 and target["span_id"] in span_ids, (row, side, target)
                    timeline_targets[f"{row['service']} · {row['name']} · {side}"] = {
                        "trace_id": target["trace_id"],
                        "span_id": target["span_id"],
                        "present_in_timeline": True,
                    }

            report = {
                "status": "passed",
                "verified_at_utc": datetime.now(UTC).isoformat(),
                "fixture": FIXTURE_PATH,
                "fixture_sha256": hashlib.sha256(fixture_bytes).hexdigest(),
                "service": {
                    "health_status": health["status"],
                    "page_status": page_status,
                    "bundle_status": bundle_status,
                    "import_status": import_status,
                    "accepted_spans": imported["accepted"],
                    "selected_trace_ids": sorted(selected_ids),
                    "compare_status": compare_status,
                },
                "comparison": {
                    "baseline_duration_ms": baseline["duration_ms"],
                    "current_duration_ms": current["duration_ms"],
                    "duration_delta_ms": current["duration_ms"] - baseline["duration_ms"],
                    "orders_db_duration_ms": {
                        "baseline": database_delta["baseline_ms"],
                        "current": database_delta["current_ms"],
                        "delta": database_delta["delta_ms"],
                    },
                    "orders_query_match": database["match_kind"],
                    "service_call_counts": {
                        row["service"]: {
                            "baseline": row["baseline_calls"],
                            "current": row["current_calls"],
                        }
                        for row in comparison["service_deltas"]
                    },
                    "repeated_get_cart": [row["match_kind"] for row in cart_rows],
                    "get_stock_match": stock["match_kind"],
                    "authorize_match": authorization["match_kind"],
                    "timeline_targets": timeline_targets,
                },
                "ui": {
                    **browser,
                },
            }
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)

    if args.report:
        report_path = args.report.resolve()
        if report_path.is_relative_to(ROOT.resolve()):
            parser.error("--report 必须指向仓库外路径，避免将运行证据写入仓库")
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
