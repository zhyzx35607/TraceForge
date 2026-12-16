"""在隔离数据目录中验证 OTLP trace 恢复和 Live Tail 浏览器界面。"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import signal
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
API_HOST = "127.0.0.1"
WEB_HOST = "127.0.0.1"
RESERVED_PORTS = {8710, 5173}


class SmokeIncomplete(RuntimeError):
    """验收依赖不可用，无法完成检查。"""


class SmokeFailure(RuntimeError):
    """验收已执行并发现失败。"""


def utc_now() -> str:
    return datetime.now(UTC).isoformat()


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


def available_port(host: str, excluded: set[int]) -> int:
    for _ in range(100):
        with socket.socket() as sock:
            sock.bind((host, 0))
            port = int(sock.getsockname()[1])
        if port not in excluded:
            return port
    raise SmokeFailure("无法分配动态本地端口")


def process_options() -> dict:
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def stop_process_tree(process: subprocess.Popen | None) -> None:
    if process is None:
        return

    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                capture_output=True,
                check=False,
                timeout=10,
            )
        except (OSError, subprocess.TimeoutExpired):
            try:
                process.kill()
            except OSError:
                pass
        try:
            process.wait(timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            pass
        return

    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            os.killpg(process.pid, 0)
        except ProcessLookupError:
            break
        try:
            process.wait(timeout=0.1)
        except subprocess.TimeoutExpired:
            time.sleep(0.1)
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass


def synthetic_otlp_trace() -> tuple[dict, str, dict[str, str]]:
    trace_id = uuid.uuid4().hex
    root_span_id, child_span_id = (uuid.uuid4().hex[:16] for _ in range(2))
    started = time.time_ns()
    root_end = started + 80_000_000
    child_start = started + 10_000_000
    child_end = started + 55_000_000

    def span(span_id: str, parent_id: str, name: str, kind: int, start: int, end: int) -> dict:
        return {
            "traceId": trace_id,
            "spanId": span_id,
            "parentSpanId": parent_id,
            "name": name,
            "kind": kind,
            "startTimeUnixNano": str(start),
            "endTimeUnixNano": str(end),
            "attributes": [],
        }

    payload = {
        "resourceSpans": [
            {
                "resource": {
                    "attributes": [
                        {"key": "service.name", "value": {"stringValue": "traceforge-ci-recovery"}}
                    ]
                },
                "scopeSpans": [
                    {
                        "spans": [
                            span(root_span_id, "", "CI recovery request", 2, started, root_end),
                            span(
                                child_span_id,
                                root_span_id,
                                "load recovery fixture",
                                3,
                                child_start,
                                child_end,
                            ),
                        ]
                    }
                ],
            }
        ]
    }
    return payload, trace_id, {"root": root_span_id, "child": child_span_id}


def wait_for_health(process: subprocess.Popen, base_url: str) -> dict:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise SmokeFailure(f"TraceForge 后端启动时退出，退出码 {process.returncode}")
        try:
            status, health = get_json(base_url, "/api/health")
            if status == 200 and health.get("status") == "ok":
                return health
        except (OSError, URLError, TimeoutError, json.JSONDecodeError):
            pass
        time.sleep(0.2)
    raise SmokeFailure("TraceForge 后端在 30 秒内未能通过健康检查")


def wait_for_frontend(process: subprocess.Popen, base_url: str) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise SmokeFailure(f"Vite 启动时退出，退出码 {process.returncode}")
        try:
            status, body = request(base_url, "/")
            if status == 200 and b'<div id="root">' in body:
                return
        except (OSError, URLError, TimeoutError):
            pass
        time.sleep(0.2)
    raise SmokeFailure("Vite 在 30 秒内未能提供前端页面")


def playwright_module(module_argument: str | None, node: str) -> str:
    if module_argument:
        candidate = Path(module_argument).expanduser()
        if candidate.exists():
            if candidate.is_dir():
                candidates = [candidate / "index.mjs", candidate / "index.js"]
                candidate = next((path for path in candidates if path.is_file()), candidate)
            if candidate.is_file():
                return candidate.resolve().as_uri()
            raise SmokeIncomplete("指定的 Playwright 路径不是可导入的模块")
        result = subprocess.run(
            [node, "-e", "process.stdout.write(require.resolve(process.argv[1]))", module_argument],
            cwd=ROOT / "web",
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        if result.returncode == 0:
            return Path(result.stdout.strip()).resolve().as_uri()
        raise SmokeIncomplete("无法解析指定的 Node.js Playwright 模块")

    result = subprocess.run(
        [node, "-e", "process.stdout.write(require.resolve('playwright'))"],
        cwd=ROOT / "web",
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    if result.returncode != 0:
        raise SmokeIncomplete(
            "未找到 Node.js Playwright。请安装 playwright 包并通过 --playwright-module 指定入口"
        )
    return Path(result.stdout.strip()).resolve().as_uri()


def run_browser_smoke(
    frontend_url: str,
    trace_id: str,
    span_ids: dict[str, str],
    output_dir: Path,
    *,
    node: str,
    module: str,
    chromium_executable: str | None,
    env: dict[str, str],
    temporary_paths: list[str],
) -> tuple[dict, list[str]]:
    list_screenshot = output_dir / "trace-list.png"
    detail_screenshot = output_dir / "trace-selected-detail.png"
    browser_script = r'''import assert from 'node:assert/strict'
import { existsSync, readdirSync } from 'node:fs'
import { homedir } from 'node:os'
import { delimiter, join } from 'node:path'
const { chromium } = await import(process.env.TRACEFORGE_PLAYWRIGHT_MODULE)
const frontendUrl = process.env.TRACEFORGE_SMOKE_FRONTEND_URL
const traceId = process.env.TRACEFORGE_SMOKE_TRACE_ID
const spanIds = JSON.parse(process.env.TRACEFORGE_SMOKE_SPAN_IDS)
const listScreenshot = process.env.TRACEFORGE_SMOKE_LIST_SCREENSHOT
const detailScreenshot = process.env.TRACEFORGE_SMOKE_DETAIL_SCREENSHOT
const requestedExecutable = process.env.TRACEFORGE_SMOKE_CHROMIUM_EXECUTABLE
const browserErrors = { consoleErrors: [], pageErrors: [], http5xx: [] }
const installedChromium = () => {
  if (requestedExecutable) {
    if (existsSync(requestedExecutable)) return requestedExecutable
    throw new Error('指定的浏览器可执行文件不存在')
  }
  const expectedExecutable = chromium.executablePath()
  if (existsSync(expectedExecutable)) return undefined

  const browserRoots = []
  if (process.env.PLAYWRIGHT_BROWSERS_PATH && process.env.PLAYWRIGHT_BROWSERS_PATH !== '0') {
    browserRoots.push(process.env.PLAYWRIGHT_BROWSERS_PATH)
  }
  if (process.platform === 'win32') {
    if (process.env.LOCALAPPDATA) browserRoots.push(join(process.env.LOCALAPPDATA, 'ms-playwright'))
  } else if (process.platform === 'darwin') {
    browserRoots.push(join(homedir(), 'Library', 'Caches', 'ms-playwright'))
  } else {
    browserRoots.push(join(homedir(), '.cache', 'ms-playwright'))
  }

  const browserFiles = process.platform === 'win32'
    ? ['chrome-win64/chrome.exe', 'chrome-win/chrome.exe']
    : process.platform === 'darwin'
      ? [
          'chrome-mac-arm64/Chromium.app/Contents/MacOS/Chromium',
          'chrome-mac/Chromium.app/Contents/MacOS/Chromium',
        ]
      : ['chrome-linux64/chrome', 'chrome-linux/chrome']
  for (const root of browserRoots) {
    if (!existsSync(root)) continue
    const revisions = readdirSync(root, { withFileTypes: true })
      .filter(entry => entry.isDirectory() && /^chromium(?:_headless_shell)?-/.test(entry.name))
      .map(entry => entry.name)
      .sort()
      .reverse()
    for (const revision of revisions) {
      for (const browserFile of browserFiles) {
        const executable = join(root, revision, browserFile)
        if (existsSync(executable)) return executable
      }
    }
  }

  const pathExecutables = process.platform === 'win32'
    ? ['chrome.exe', 'msedge.exe', 'chromium.exe']
    : ['chromium', 'chromium-browser', 'google-chrome', 'google-chrome-stable', 'microsoft-edge']
  for (const name of pathExecutables) {
    const found = (process.env.PATH || '').split(delimiter)
      .map(directory => join(directory, name))
      .find(existsSync)
    if (found) return found
  }
  if (process.platform === 'win32') {
    const roots = [
      process.env.PROGRAMFILES,
      process.env['PROGRAMFILES(X86)'],
      process.env.LOCALAPPDATA,
    ].filter(Boolean)
    const installedBrowsers = roots.flatMap(root => [
      join(root, 'Google', 'Chrome', 'Application', 'chrome.exe'),
      join(root, 'Microsoft', 'Edge', 'Application', 'msedge.exe'),
      join(root, 'Chromium', 'Application', 'chrome.exe'),
    ])
    const found = installedBrowsers.find(existsSync)
    if (found) return found
  }
  if (process.platform === 'darwin') {
    const installedBrowsers = [
      '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
      '/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge',
      '/Applications/Chromium.app/Contents/MacOS/Chromium',
    ]
    const found = installedBrowsers.find(existsSync)
    if (found) return found
  }
  throw new Error('未发现已安装的 Chromium、Chrome 或 Edge。脚本不会下载浏览器')
}
const launchOptions = { headless: true }
let executablePath
try {
  executablePath = installedChromium()
} catch (error) {
  console.error('TRACEFORGE_BROWSER_INCOMPLETE: ' + error.message)
  process.exit(2)
}
if (executablePath) launchOptions.executablePath = executablePath
if (process.platform === 'linux') launchOptions.args = ['--no-sandbox']
let browser
try {
  browser = await chromium.launch(launchOptions)
} catch (error) {
  console.error('TRACEFORGE_BROWSER_INCOMPLETE: Chromium 启动失败：' + error.message)
  process.exit(2)
}
try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } })
  page.on('console', message => {
    if (message.type() === 'error') browserErrors.consoleErrors.push(message.text())
  })
  page.on('pageerror', error => browserErrors.pageErrors.push(error.message))
  page.on('response', response => {
    if (response.status() >= 500) {
      browserErrors.http5xx.push({ status: response.status(), url: response.url() })
    }
  })
  try {
    await page.goto(frontendUrl + '/?view=live_tail', { waitUntil: 'domcontentloaded' })
    const liveTail = page.locator('section[aria-label="实时 Trace 流"]')
    await liveTail.waitFor({ state: 'visible', timeout: 30000 })
    const traceRow = page.locator('.live-tail-item-main').filter({ hasText: traceId })
    await traceRow.waitFor({ state: 'visible', timeout: 30000 })
    assert.match(await traceRow.innerText(), /CI recovery request/)
    assert.match(await traceRow.innerText(), /traceforge-ci-recovery/)
    await page.screenshot({ path: listScreenshot, fullPage: true })

    await traceRow.click()
    const detail = page.locator('section[aria-label="选中 Trace 详情"]')
    await detail.locator('.live-tail-timeline article').first().waitFor({
      state: 'visible',
      timeout: 30000,
    })
    assert.match(await detail.locator('h2').innerText(), new RegExp(traceId))
    const spanRows = detail.locator('.live-tail-timeline article')
    assert.equal(await spanRows.count(), 2)
    assert.match(await spanRows.nth(0).innerText(), /CI recovery request/)
    assert.match(await spanRows.nth(1).innerText(), /load recovery fixture/)
    assert.equal(await page.locator('#live-tail-span-' + spanIds.root).count(), 1)
    assert.equal(await page.locator('#live-tail-span-' + spanIds.child).count(), 1)
    assert.equal(await traceRow.getAttribute('aria-pressed'), 'true')
    assert.deepEqual(browserErrors, { consoleErrors: [], pageErrors: [], http5xx: [] })
    await page.screenshot({ path: detailScreenshot, fullPage: true })

    console.log(JSON.stringify({
      browser: await browser.version(),
      list_trace_visible: true,
      selected_detail_visible: true,
      visible_spans: await spanRows.count(),
      screenshot_files: ['trace-list.png', 'trace-selected-detail.png'],
      browser_errors: browserErrors,
    }))
  } catch (error) {
    console.error('TRACEFORGE_BROWSER_ERRORS=' + JSON.stringify(browserErrors))
    throw error
  }
} finally {
  await browser.close()
}
'''
    browser_env = {
        **env,
        "TRACEFORGE_PLAYWRIGHT_MODULE": module,
        "TRACEFORGE_SMOKE_FRONTEND_URL": frontend_url,
        "TRACEFORGE_SMOKE_TRACE_ID": trace_id,
        "TRACEFORGE_SMOKE_SPAN_IDS": json.dumps(span_ids),
        "TRACEFORGE_SMOKE_LIST_SCREENSHOT": str(list_screenshot),
        "TRACEFORGE_SMOKE_DETAIL_SCREENSHOT": str(detail_screenshot),
        "TRACEFORGE_SMOKE_CHROMIUM_EXECUTABLE": chromium_executable or "",
    }
    command = [node, "--input-type=module", "-e", browser_script]
    process = subprocess.Popen(
        command,
        cwd=ROOT,
        env=browser_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        **process_options(),
    )
    try:
        stdout, stderr = process.communicate(timeout=120)
    except subprocess.TimeoutExpired as exc:
        stop_process_tree(process)
        stdout, stderr = process.communicate()
        browser_log = redact_text(
            (stdout + stderr)[-12000:],
            [*temporary_paths, str(output_dir)],
        )
        (output_dir / "browser.log").write_text(browser_log, encoding="utf-8")
        raise SmokeFailure("浏览器验收超过 120 秒，浏览器进程树已结束") from exc
    browser_log = redact_text(
        (stdout + stderr)[-12000:],
        [*temporary_paths, str(output_dir)],
    )
    browser_log_path = output_dir / "browser.log"
    browser_log_path.write_text(browser_log, encoding="utf-8")
    if process.returncode != 0:
        detail = browser_log[-6000:].strip()
        if "TRACEFORGE_BROWSER_INCOMPLETE:" in detail:
            raise SmokeIncomplete(detail.split("TRACEFORGE_BROWSER_INCOMPLETE:", 1)[1].strip())
        raise SmokeFailure("Chromium Live Tail 浏览器验收失败：\n" + detail)
    try:
        browser_result = json.loads(stdout.strip().splitlines()[-1])
    except (IndexError, json.JSONDecodeError) as exc:
        raise SmokeFailure("Chromium 返回的验收结果不是有效 JSON") from exc
    browser_result["screenshots"] = [
        str(path.relative_to(output_dir))
        for path in (list_screenshot, detail_screenshot)
        if path.is_file()
    ]
    return browser_result, command


def clean_process_environment() -> dict[str, str]:
    env = os.environ.copy()
    sensitive_name = re.compile(
        r"(?:TOKEN|API.?KEY|SECRET|PASSWORD|PASSWD|CREDENTIAL|PRIVATE.?KEY|AUTHORIZATION|COOKIE)",
        re.IGNORECASE,
    )
    for name in list(env):
        if (
            name.startswith(("TRACEFORGE_", "VITE_"))
            or sensitive_name.search(name)
        ):
            env.pop(name, None)
    return env


def redact_text(content: str, temporary_paths: list[str]) -> str:
    content = content.replace(str(ROOT), "<workspace>")
    for path in sorted((item for item in temporary_paths if item), key=len, reverse=True):
        content = content.replace(path, "<temporary-data>")
    content = re.sub(
        r"(?i)(authorization\s*[:=]\s*bearer\s+)[^\s'\"]+",
        r"\1<redacted>",
        content,
    )
    content = re.sub(
        r"(?i)\b(?:gh[pousr]_[A-Za-z0-9_]{12,}|github_pat_[A-Za-z0-9_]{12,}|"
        r"glpat-[A-Za-z0-9_-]{12,}|npm_[A-Za-z0-9_-]{12,}|xox[baprs]-[A-Za-z0-9-]{12,}|"
        r"(?:sk|rk)-[A-Za-z0-9_-]{12,})\b",
        "<redacted-token>",
        content,
    )
    content = re.sub(
        r"(?i)([A-Z0-9_.-]*(?:TOKEN|API[_-]?KEY|SECRET|PASSWORD|PASSWD|CREDENTIAL|"
        r"PRIVATE[_-]?KEY|AUTHORIZATION|COOKIE)[A-Z0-9_.-]*\s*[:=]\s*)"
        r"['\"]?[^\s,'\";]+",
        r"\1<redacted>",
        content,
    )
    content = re.sub(
        r"(?i)(api[_-]?key|api[_-]?token|access[_-]?token|password|passwd|secret)\s*[:=]\s*"
        r"[^\s,;]+",
        r"\1=<redacted>",
        content,
    )
    content = re.sub(
        r"(?i)(https?://)[^/\s:@]+:[^/@\s]+@",
        r"\1<redacted>@",
        content,
    )
    return content


def redact_log(raw_path: Path, output_path: Path, temporary_paths: list[str]) -> None:
    if raw_path.exists():
        content = raw_path.read_text(encoding="utf-8", errors="replace")
        output_path.write_text(redact_text(content, temporary_paths), encoding="utf-8")
        raw_path.unlink(missing_ok=True)
    elif not output_path.exists():
        output_path.write_text("", encoding="utf-8")


def current_git_head() -> str | None:
    try:
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return result.stdout.strip() if result.returncode == 0 else None


def browser_errors_from_log(path: Path) -> dict | None:
    if not path.is_file():
        return None
    prefix = "TRACEFORGE_BROWSER_ERRORS="
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.startswith(prefix):
            try:
                return json.loads(line[len(prefix):])
            except json.JSONDecodeError:
                return None
    return None


def run(args: argparse.Namespace) -> int:
    if args.output_dir is None:
        output_dir = Path(tempfile.mkdtemp(prefix="traceforge-ci-recovery-smoke-"))
    else:
        output_dir = args.output_dir.expanduser().resolve()
        output_dir.mkdir(parents=True, exist_ok=True)
    report_path = output_dir / "result.json"
    backend_log = output_dir / "backend.log"
    vite_log = output_dir / "vite.log"
    browser_log = output_dir / "browser.log"

    api_port = available_port(API_HOST, RESERVED_PORTS)
    web_port = available_port(WEB_HOST, RESERVED_PORTS | {api_port})
    api_url = f"http://{API_HOST}:{api_port}"
    frontend_url = f"http://{WEB_HOST}:{web_port}"
    report = {
        "status": "running",
        "started_at_utc": utc_now(),
        "git_head_sha": current_git_head(),
        "command": redact_command(
            [sys.executable, *sys.argv], [str(output_dir)]
        ),
        "artifact_directory": str(output_dir),
        "source": "synthetic OTLP trace imported into an isolated TraceForge data directory",
        "ports": {"backend": api_port, "frontend": web_port},
        "checks": {
            "browser_dependencies": "not_run",
            "backend_health": "not_run",
            "otlp_import": "not_run",
            "live_tail_list_api": "not_run",
            "trace_detail_api": "not_run",
            "vite_frontend": "not_run",
            "browser_list_and_selection": "not_run",
            "browser_errors": "not_run",
        },
        "artifacts": {
            "report": "result.json",
            "backend_log": "backend.log",
            "vite_log": "vite.log",
            "browser_log": "browser.log",
            "screenshots": [],
        },
    }
    backend: subprocess.Popen | None = None
    vite: subprocess.Popen | None = None
    backend_stream = None
    vite_stream = None
    temp_data = None
    temp_data_path = ""
    env = clean_process_environment()
    backend_raw_log = output_dir / "backend.raw.log"
    vite_raw_log = output_dir / "vite.raw.log"
    stage = "browser_dependencies"

    try:
        node = shutil.which("node")
        if node is None:
            raise SmokeIncomplete("当前环境没有 Node.js，无法运行 Chromium 浏览器验收")
        module = playwright_module(args.playwright_module, node)
        report["checks"]["browser_dependencies"] = "passed"

        if (
            api_port in RESERVED_PORTS
            or web_port in RESERVED_PORTS
            or api_port == web_port
        ):
            raise SmokeFailure("动态端口错误地占用了保留端口")

        payload, trace_id, span_ids = synthetic_otlp_trace()
        report["trace_id"] = trace_id
        report["span_ids"] = span_ids
        temp_data = tempfile.TemporaryDirectory(prefix="traceforge-ci-recovery-")
        temp_data_path = temp_data.name
        backend_raw_log = Path(temp_data_path) / "backend.raw.log"
        vite_raw_log = Path(temp_data_path) / "vite.raw.log"

        backend_env = {
            **env,
            "TRACEFORGE_DATA_DIR": temp_data_path,
            "TRACEFORGE_ALLOWED_ROOTS": "[]",
            "TRACEFORGE_DEMO_ONLY": "1",
            "TRACEFORGE_API_KEY": "",
            "TRACEFORGE_API_TOKEN": "",
        }
        stage = "backend_startup"
        backend_stream = backend_raw_log.open("w", encoding="utf-8")
        backend_command = [
            sys.executable,
            "-m",
            "traceforge",
            "serve",
            "--host",
            API_HOST,
            "--port",
            str(api_port),
        ]
        backend = subprocess.Popen(
            backend_command,
            cwd=ROOT,
            env=backend_env,
            stdout=backend_stream,
            stderr=subprocess.STDOUT,
            **process_options(),
        )
        health = wait_for_health(backend, api_url)
        report["checks"]["backend_health"] = "passed"
        report["backend"] = {
            "status": health.get("status"),
            "provider_configured": health.get("provider", {}).get("configured"),
        }

        stage = "otlp_import"
        import_status, imported_bytes = request(api_url, "/api/traces/import", method="POST", body=payload)
        imported = json.loads(imported_bytes)
        if import_status != 201 or imported.get("accepted") != 2 or imported.get("rejected") != 0:
            raise SmokeFailure(f"OTLP 导入结果不符合预期：{imported}")
        report["checks"]["otlp_import"] = "passed"
        report["imported_spans"] = imported["accepted"]

        stage = "live_tail_list_api"
        live_path = "/api/traces/live-tail?" + urlencode(
            {"search": trace_id, "selected_trace_id": trace_id, "newest_first": "true"}
        )
        live_status, live_tail = get_json(api_url, live_path)
        live_trace = next(
            (item for item in live_tail.get("traces", []) if item.get("trace_id") == trace_id),
            None,
        )
        if (
            live_status != 200
            or live_trace is None
            or live_trace.get("operation") != "CI recovery request"
            or "traceforge-ci-recovery" not in live_trace.get("services", [])
            or live_tail.get("selected_trace", {}).get("trace_id") != trace_id
        ):
            raise SmokeFailure(f"Live Tail 列表 API 未返回导入的 trace：{live_tail}")
        report["checks"]["live_tail_list_api"] = "passed"
        report["live_tail"] = {
            "trace_visible": True,
            "selected_trace_visible": True,
            "operation": live_trace["operation"],
            "services": live_trace["services"],
        }

        stage = "trace_detail_api"
        detail_status, trace_detail = get_json(api_url, f"/api/traces/{trace_id}")
        spans = trace_detail.get("spans", [])
        names = {span.get("name") for span in spans}
        ids = {span.get("span_id") for span in spans}
        if (
            detail_status != 200
            or trace_detail.get("trace_id") != trace_id
            or len(spans) != 2
            or names != {"CI recovery request", "load recovery fixture"}
            or ids != set(span_ids.values())
        ):
            raise SmokeFailure(f"Trace 详情 API 返回了非预期 spans：{trace_detail}")
        report["checks"]["trace_detail_api"] = "passed"
        report["trace_detail"] = {"span_count": len(spans), "span_names": sorted(names)}

        stage = "vite_startup"
        vite_stream = vite_raw_log.open("w", encoding="utf-8")
        vite_script = (
            "import { createServer } from 'vite'; "
            "const host = process.env.TRACEFORGE_SMOKE_WEB_HOST; "
            "const port = Number(process.env.TRACEFORGE_SMOKE_WEB_PORT); "
            "const api = process.env.TRACEFORGE_SMOKE_API_URL; "
            "const server = await createServer({ "
            "server: { host, port, strictPort: true, proxy: { '/api': api } } }); "
            "await server.listen();"
        )
        vite_command = [node, "--input-type=module", "-e", vite_script]
        vite_env = {
            **env,
            "TRACEFORGE_SMOKE_WEB_HOST": WEB_HOST,
            "TRACEFORGE_SMOKE_WEB_PORT": str(web_port),
            "TRACEFORGE_SMOKE_API_URL": api_url,
        }
        vite = subprocess.Popen(
            vite_command,
            cwd=ROOT / "web",
            env=vite_env,
            stdout=vite_stream,
            stderr=subprocess.STDOUT,
            **process_options(),
        )
        wait_for_frontend(vite, frontend_url)
        report["checks"]["vite_frontend"] = "passed"

        stage = "browser_smoke"
        browser_result, browser_command = run_browser_smoke(
            frontend_url,
            trace_id,
            span_ids,
            output_dir,
            node=node,
            module=module,
            chromium_executable=args.chromium_executable,
            env=env,
            temporary_paths=[temp_data_path],
        )
        report["commands"] = {
            "browser": redact_command(browser_command, [temp_data_path, str(output_dir)])
        }
        report["checks"]["browser_list_and_selection"] = "passed"
        report["checks"]["browser_errors"] = "passed"
        report["browser"] = browser_result
        report["artifacts"]["screenshots"] = browser_result["screenshots"]
        report["status"] = "passed"
    except SmokeIncomplete as exc:
        report["status"] = "incomplete"
        report["error"] = redact_text(str(exc), [temp_data_path, str(output_dir)])
        report["failure_stage"] = stage
    except Exception as exc:  # noqa: BLE001 - persist unexpected smoke failures in the report
        report["status"] = "failed"
        report["error"] = redact_text(f"{type(exc).__name__}: {exc}", [temp_data_path, str(output_dir)])
        report["failure_stage"] = stage
    finally:
        stop_process_tree(vite)
        stop_process_tree(backend)
        if vite_stream is not None:
            vite_stream.flush()
            vite_stream.close()
        if backend_stream is not None:
            backend_stream.flush()
            backend_stream.close()
        redact_log(vite_raw_log, vite_log, [temp_data_path, str(output_dir)])
        redact_log(backend_raw_log, backend_log, [temp_data_path, str(output_dir)])
        if not browser_log.exists():
            browser_log.write_text("", encoding="utf-8")
        if temp_data is not None:
            temp_data.cleanup()
        if report["status"] != "passed":
            errors = browser_errors_from_log(browser_log)
            if errors is not None:
                report["browser_errors"] = errors
                if any(errors.get(key) for key in ("consoleErrors", "pageErrors", "http5xx")):
                    report["checks"]["browser_errors"] = "failed"
                else:
                    report["checks"]["browser_errors"] = "passed"

    report["finished_at_utc"] = utc_now()
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"验收产物目录：{output_dir}")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["status"] == "passed" else 1


def redact_command(command: list[str], temporary_paths: list[str]) -> list[str]:
    return [redact_text(argument, temporary_paths) for argument in command]


def main() -> int:
    parser = argparse.ArgumentParser(
        description="在隔离数据目录中导入合成 OTLP trace，并验证 API 与 Live Tail 浏览器界面。"
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help="验收产物目录，默认创建于系统临时目录",
    )
    parser.add_argument(
        "--playwright-module",
        help="Node.js Playwright 模块入口或模块名，默认从 web/ 解析",
    )
    parser.add_argument(
        "--chromium-executable",
        help="已安装的 Chromium、Chrome 或 Edge 可执行文件路径",
    )
    args = parser.parse_args()
    try:
        return run(args)
    except OSError as exc:
        print(
            json.dumps(
                {"status": "failed", "error": f"无法写入验收产物：{exc}"},
                ensure_ascii=False,
                indent=2,
            )
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

