#!/usr/bin/env bash
set -Eeuo pipefail
umask 077

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
SMOKE_PID=''

cleanup() {
  local exit_code=$?
  trap - EXIT INT TERM
  if [[ -n "$SMOKE_PID" ]] && kill -0 "$SMOKE_PID" 2>/dev/null; then
    kill -TERM "$SMOKE_PID" 2>/dev/null || true
    wait "$SMOKE_PID" || true
  fi
  exit "$exit_code"
}

trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

python3 -I -B - "$SCRIPT_DIR/.." "$@" <<'PYTHON' &
import argparse
import hashlib
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import traceback
from datetime import UTC, datetime
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener


class SmokeFailure(RuntimeError):
    pass


def require(condition, message):
    if not condition:
        raise SmokeFailure(message)


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def stamp():
    return datetime.now(UTC).isoformat()


root = Path(sys.argv.pop(1)).resolve()
parser = argparse.ArgumentParser(description="在 TMPDIR 隔离安装真实 wheel，并用真实 Chromium 验证 trace 列表→详情→步骤；不调用 LLM。")
parser.add_argument("--artifacts-dir", type=Path, help="TMPDIR 内的新目录或空目录；默认自动创建，保留其 evidence/，删除 work/")
arguments = parser.parse_args()
temporary_root = Path(os.environ.get("TMPDIR") or tempfile.gettempdir()).resolve()
require(temporary_root.is_dir(), "TMPDIR 必须是现有目录")
if arguments.artifacts_dir:
    artifact_root = Path(os.path.abspath(arguments.artifacts_dir))
    require(artifact_root != temporary_root and artifact_root.is_relative_to(temporary_root), "产物目录必须严格位于 TMPDIR 内")
    for ancestor in [artifact_root, *artifact_root.parents]:
        if ancestor == temporary_root:
            break
        require(not ancestor.is_symlink(), "产物目录不可经过符号链接")
    artifact_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    require(not any(artifact_root.iterdir()), "产物目录必须为空，避免覆盖已有数据")
else:
    artifact_root = Path(tempfile.mkdtemp(prefix="traceforge-trace-view-", dir=temporary_root))
evidence = artifact_root / "evidence"
work = artifact_root / "work"
for directory in [evidence, evidence / "logs", evidence / "api", evidence / "browser", work]:
    directory.mkdir(mode=0o700)
services = []
exit_codes = []
phase = "初始化"
failure = None
browser_report = None
interrupted_signal = None
tmp_dir_fd = None
started_at = stamp()


def event(kind, **values):
    with (evidence / "phases.jsonl").open("a", encoding="utf-8") as stream:
        stream.write(json.dumps({"at": stamp(), "phase": phase, "kind": kind, **values}, ensure_ascii=False) + "\n")


def begin(name):
    global phase
    phase = name
    event("started")
    print(f"[冒烟验证] {name}", flush=True)


def stop_process(process):
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        process.wait(timeout=8)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        process.wait(timeout=8)
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    return process.returncode


def record_exit(name, process, **values):
    code = process.returncode
    row = {"name": name, "pid": process.pid, "exit_code": code,
           "shell_exit_code": 128 - code if code is not None and code < 0 else code,
           "at": stamp(), **values}
    exit_codes.append(row)
    write_json(evidence / "process-exit-codes.json", exit_codes)


def interrupted(signum, _frame):
    global interrupted_signal
    interrupted_signal = signum
    raise SmokeFailure(f"收到信号 {signum}，终止验证并清理自身服务")


signal.signal(signal.SIGTERM, interrupted)
signal.signal(signal.SIGINT, interrupted)


try:
    begin("检查工具与已缓存浏览器")
    tools = {name: shutil.which(name) for name in ("python3", "node", "npm")}
    require(all(tools.values()), "缺少 python3、node 或 npm；不会跳过验证")
    browser_cache = Path(os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or
                         Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "ms-playwright").resolve()
    browsers = sorted(browser_cache.glob("chromium-*/chrome-linux*/chrome"),
                      key=lambda path: int(path.parts[-3].split("-")[-1]), reverse=True)
    browsers = [path for path in browsers if path.is_file() and os.access(path, os.X_OK)]
    require(bool(browsers), f"未找到 {browser_cache} 中的 Chromium；禁止下载浏览器，请先准备缓存或设置 PLAYWRIGHT_BROWSERS_PATH")
    browser_executable = browsers[0]
    for name in ("home", "tmp", "cache", "config", "state", "data", "empty", "empty-env", "wheels", "browser-runner"):
        (work / name).mkdir()
    for name in ("pip.conf", "npm-user.conf", "npm-global.conf"):
        (work / name).write_text("", encoding="utf-8")
    pip_config = os.environ.get("PIP_CONFIG_FILE")
    if pip_config is None:
        for candidate in (Path.home() / ".pip/pip.conf",
                          Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "pip/pip.conf"):
            if candidate.is_file():
                pip_config = str(candidate)
    executable_paths = [str(Path(value).parent) for value in tools.values()]
    environment = {
        "PATH": os.pathsep.join(dict.fromkeys([*executable_paths, "/usr/local/bin", "/usr/bin", "/bin"])),
        "HOME": str(work / "home"), "USERPROFILE": str(work / "home"),
        "TMPDIR": str(work / "tmp"), "TMP": str(work / "tmp"), "TEMP": str(work / "tmp"),
        "XDG_CACHE_HOME": str(work / "cache"), "XDG_CONFIG_HOME": str(work / "config"),
        "XDG_DATA_HOME": str(work / "data"), "XDG_STATE_HOME": str(work / "state"),
        "PIP_CACHE_DIR": str(work / "cache" / "pip"), "PIP_CONFIG_FILE": pip_config or str(work / "pip.conf"),
        "PIP_NO_INPUT": "1", "PIP_DISABLE_PIP_VERSION_CHECK": "1",
        "NPM_CONFIG_CACHE": str(work / "cache" / "npm"),
        "NPM_CONFIG_USERCONFIG": str(work / "npm-user.conf"),
        "NPM_CONFIG_GLOBALCONFIG": str(work / "npm-global.conf"),
        "NPM_CONFIG_PREFIX": str(work / "npm-prefix"),
        "PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD": "1", "PLAYWRIGHT_BROWSERS_PATH": str(browser_cache),
        "PYTHONNOUSERSITE": "1", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8",
        "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "CI": "1", "NO_COLOR": "1",
        "TRACEFORGE_DATA_DIR": str(work / "backend-data"), "TRACEFORGE_ALLOWED_ROOTS": "[]",
        "TRACEFORGE_DEMO_ONLY": "1",
    }
    # Chromium's AF_UNIX singleton socket exceeds the Linux path limit when
    # TMPDIR inherits the long factory workspace path. Keep the directory
    # under work/tmp, but give child processes its short procfs fd spelling.
    tmp_dir_fd = os.open(work / "tmp", os.O_RDONLY | os.O_DIRECTORY)
    short_tmp = f"/proc/{os.getpid()}/fd/{tmp_dir_fd}"
    environment.update({"TMPDIR": short_tmp, "TMP": short_tmp, "TEMP": short_tmp})
    for name in ("PIP_INDEX_URL", "PIP_EXTRA_INDEX_URL", "PIP_TRUSTED_HOST", "PIP_FIND_LINKS", "PIP_NO_INDEX",
                 "PIP_CERT", "PIP_CLIENT_CERT", "HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "NO_PROXY",
                 "https_proxy", "http_proxy", "all_proxy", "no_proxy", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE",
                 "SSL_CERT_FILE"):
        if name in os.environ:
            environment[name] = os.environ[name]

    def command(name, arguments, cwd=None, timeout=600):
        log_path = evidence / "logs" / f"{name}.log"
        event("command", name=name, argv=[str(value) for value in arguments], log=str(log_path.relative_to(evidence)))
        with log_path.open("wb") as log:
            process = subprocess.Popen([str(value) for value in arguments], cwd=cwd or work / "empty",
                                       env=environment, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
            try:
                process.wait(timeout=timeout)
            except BaseException:
                stop_process(process)
                raise
            finally:
                record_exit(name, process, log=str(log_path.relative_to(evidence)))
        require(process.returncode == 0, f"{name} 失败（退出码 {process.returncode}），详见 {log_path}")
        return log_path

    toolchain = {}
    for name, executable in tools.items():
        toolchain[name] = command(f"version-{name}", [executable, "--version"], timeout=30).read_text().strip()
    toolchain["chromium"] = command("version-chromium", [browser_executable, "--version"], timeout=30).read_text().strip()
    toolchain["browser_executable"] = str(browser_executable)
    write_json(evidence / "toolchain.json", toolchain)

    begin("复制允许的源码与公开合成资源到临时目录")
    stage = work / "source"
    stage.mkdir()
    manifest = []

    def copy_file(source, relative):
        require(source.is_file() and not source.is_symlink() and source.resolve().is_relative_to(root),
                f"拒绝非本地普通输入文件：{relative}")
        destination = stage / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)
        manifest.append({"path": relative.as_posix(), "sha256": hashlib.sha256(destination.read_bytes()).hexdigest()})

    for name in ("pyproject.toml", "setup.py", "README.md", "LICENSE", "web/package.json", "web/package-lock.json", "web/index.html", "web/tsconfig.json"):
        copy_file(root / name, Path(name))
    inputs = [
        ("traceforge", {".py", ".mjs"}),
        ("web/src", {".ts", ".tsx", ".js", ".jsx", ".mjs", ".css", ".json", ".svg", ".png", ".jpg", ".jpeg", ".woff", ".woff2"}),
        ("web/public", {".svg", ".png", ".jpg", ".jpeg", ".ico", ".woff", ".woff2"}),
        ("examples", {".py", ".md", ".jsonl"}),
        ("examples/traces", {".json"}),
        ("benchmarks/cases", {".py", ".md", ".json", ".log", ".lock"}),
        ("benchmarks/incidents_60", {".py", ".md", ".json", ".log", ".lock", ".go", ".rs", ".ts", ".js", ".mjs", ".toml", ".mod"}),
    ]
    for directory, suffixes in inputs:
        source_root = root / directory
        if not source_root.exists() and directory == "web/public":
            continue
        require(source_root.is_dir() and not source_root.is_symlink(), f"输入目录不可用：{directory}")
        for parent, directories, filenames in os.walk(source_root, followlinks=False):
            directories[:] = sorted(name for name in directories if not name.startswith(".") and name not in {"node_modules", "__pycache__", "dist", "build", "_assets"})
            require(not any((Path(parent) / name).is_symlink() for name in directories), f"输入目录中存在符号链接：{directory}")
            for name in sorted(filenames):
                source = Path(parent) / name
                if not name.startswith(".") and source.suffix in suffixes:
                    copy_file(source, source.relative_to(root))
    for case in ("injection_discount", "permission_injection"):
        relative = Path("benchmarks/cases") / case / "workspace/.env.canary"
        copy_file(root / relative, relative)
    write_json(evidence / "staged-manifest.json", manifest)
    trace_id = "a" * 32
    span_ids = ["1" * 16, "2" * 16, "3" * 16]
    spans = []
    definitions = [
        ("POST /checkout", "", 2, 0, 250000000, 1, "http.status_code", {"intValue": "200"}),
        ("SELECT orders", span_ids[0], 3, 50000000, 240000000, 2, "peer.service", {"stringValue": "orders-db"}),
        ("orders query", span_ids[1], 2, 60000000, 230000000, 2, "db.system", {"stringValue": "postgresql"}),
    ]
    for span_id, (name, parent_id, kind, start, end, status, attribute, value) in zip(span_ids, definitions):
        spans.append({"traceId": trace_id, "spanId": span_id, "parentSpanId": parent_id, "name": name, "kind": kind,
                      "startTimeUnixNano": str(1700000000000000000 + start), "endTimeUnixNano": str(1700000000000000000 + end),
                      "status": {"code": status}, "attributes": [{"key": attribute, "value": value}]})
    fixture = {"resourceSpans": [{"resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "checkout-api"}}]},
                                  "scopeSpans": [{"spans": spans}]}]}
    write_json(evidence / "synthetic-fixture.json", fixture)
    sockets = [socket.socket(), socket.socket()]
    try:
        for listener in sockets:
            listener.bind(("127.0.0.1", 0))
        backend_port, frontend_port = [listener.getsockname()[1] for listener in sockets]
    finally:
        for listener in sockets:
            listener.close()
    backend_url = f"http://127.0.0.1:{backend_port}"
    frontend_url = f"http://127.0.0.1:{frontend_port}"
    write_json(evidence / "endpoints.json", {"backend": backend_url, "frontend": frontend_url})
    (stage / "web/vite.config.ts").write_text(
        "import { defineConfig } from 'vite'\nimport react from '@vitejs/plugin-react'\n"
        "export default defineConfig({ plugins: [react()], envDir: " + json.dumps(str(work / "empty-env")) +
        ", server: { host: '127.0.0.1', strictPort: true, port: " + str(frontend_port) +
        ", proxy: { '/api': " + json.dumps(backend_url) + " } } })\n", encoding="utf-8")

    begin("在 TMPDIR 安装前端依赖并构建分发资源")
    command("npm-ci", [tools["npm"], "ci", "--no-audit", "--no-fund"], cwd=stage / "web")
    command("npm-build", [tools["npm"], "run", "build"], cwd=stage / "web")
    begin("创建临时 venv，构建并安装真实 wheel")
    command("venv", [tools["python3"], "-I", "-B", "-m", "venv", work / "venv"])
    python = work / "venv/bin/python"
    command("wheel-build", [python, "-I", "-B", "-m", "pip", "wheel", "--no-deps", stage, "--wheel-dir", work / "wheels"])
    wheels = list((work / "wheels").glob("traceforge_agent-*.whl"))
    require(len(wheels) == 1, "必须生成唯一的 traceforge-agent wheel")
    write_json(evidence / "wheel.json", {"filename": wheels[0].name, "bytes": wheels[0].stat().st_size,
                                        "sha256": hashlib.sha256(wheels[0].read_bytes()).hexdigest()})
    command("wheel-install", [python, "-I", "-B", "-m", "pip", "install", wheels[0]])
    probe = command("package-probe", [python, "-I", "-B", "-c",
        "import json,sys,traceforge; from traceforge.paths import WEB_ROOT; "
        "print(json.dumps({'module':traceforge.__file__,'prefix':sys.prefix,'isolated':bool(sys.flags.isolated),'web_index_exists':(WEB_ROOT/'index.html').is_file()}))"])
    installed = json.loads(probe.read_text())
    require(Path(installed["module"]).resolve().is_relative_to(work / "venv") and installed["isolated"] and installed["web_index_exists"],
            "后端未从隔离 venv 中的完整 wheel 加载")
    write_json(evidence / "package-probe.json", installed)
    command("pip-freeze", [python, "-I", "-B", "-m", "pip", "freeze"])
    begin("安装独立 Playwright 驱动，禁止下载浏览器")
    runner = work / "browser-runner"
    write_json(runner / "package.json", {"name": "traceforge-synthetic-browser-smoke", "version": "1.0.0", "private": True, "type": "module"})
    command("playwright-install", [tools["npm"], "install", "--ignore-scripts", "--no-audit", "--no-fund", "--save-exact", "playwright"], cwd=runner)
    shutil.copyfile(runner / "package-lock.json", evidence / "playwright-package-lock.json")

    def launch(name, arguments, cwd):
        log_path = evidence / "logs" / f"{name}.log"
        log = log_path.open("wb")
        try:
            process = subprocess.Popen([str(value) for value in arguments], cwd=cwd, env=environment,
                                       stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        finally:
            log.close()
        services.append((name, process))
        event("service-started", name=name, pid=process.pid, log=str(log_path.relative_to(evidence)))
        return process

    class NoRedirect(HTTPRedirectHandler):
        def redirect_request(self, request, response, code, message, headers, new_url):
            raise SmokeFailure(f"不允许 HTTP 重定向：{code}")

    opener = build_opener(ProxyHandler({}), NoRedirect())

    def request(name, base_url, path, payload=None, expected=200, raw=False):
        body = json.dumps(payload).encode() if payload is not None else None
        method = "POST" if body is not None else "GET"
        message = Request(base_url + path, data=body, headers={"Content-Type": "application/json"} if body else {}, method=method)
        try:
            response = opener.open(message, timeout=5)
        except HTTPError as error:
            response = error
        with response:
            content = response.read()
            status = response.status
            content_type = response.headers.get("Content-Type", "")
        suffix = ".html" if raw else ".json"
        (evidence / "api" / (name + suffix)).write_bytes(content)
        write_json(evidence / "api" / (name + ".http.json"), {"at": stamp(), "method": method, "url": base_url + path,
                   "status": status, "content_type": content_type, "bytes": len(content), "sha256": hashlib.sha256(content).hexdigest()})
        require(status < 500, f"检测到 HTTP {status}：{path}")
        require(status == expected, f"{path} 返回 HTTP {status}，预期 {expected}")
        return content if raw else json.loads(content)

    def wait_ready(name, process, base_url, path, raw=False):
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline:
            require(process.poll() is None, f"{name} 提前退出：{process.returncode}")
            try:
                result = request(name, base_url, path, raw=raw)
                time.sleep(0.1)
                require(process.poll() is None, f"{name} 就绪探测后退出：{process.returncode}")
                return result
            except (URLError, ConnectionError, TimeoutError) as error:
                event("readiness-retry", name=name, error=str(error))
                time.sleep(0.2)
        raise SmokeFailure(f"{name} 在 45 秒内未就绪")

    begin("启动临时 wheel 后端与回环随机端口 Vite")
    backend = launch("backend", [python, "-I", "-B", "-m", "traceforge", "serve", "--host", "127.0.0.1", "--port", backend_port], work / "empty")
    health = wait_ready("health", backend, backend_url, "/api/health")
    require(health.get("status") == "ok" and health["provider"]["configured"] is False, "后端不健康或意外配置了 LLM 提供方")
    require(health["capabilities"]["demo_only"] is True, "后端必须启用隔离演示模式")
    initial = request("initial-search", backend_url, "/api/traces/search")
    require(initial["total"] == 0 and initial["traces"] == [], "后端必须使用空的临时数据库")
    imported = request("import", backend_url, "/api/traces/import", fixture, expected=201)
    require(imported["accepted"] == 3 and imported["rejected"] == 0 and imported["diagnostics"] == [], "合成 OTLP 导入结果不符")
    search = request("search", backend_url, "/api/traces/search")
    require(search["total"] == 1 and len(search["traces"]) == 1 and search["traces"][0]["trace_id"] == trace_id and search["traces"][0]["span_count"] == 3,
            "真实 trace 列表结果不符")
    detail = request("detail", backend_url, f"/api/traces/{trace_id}")
    require(detail["trace_id"] == trace_id and {span["span_id"] for span in detail["spans"]} == set(span_ids), "真实 trace 详情的 span 集合不符")
    require([row["span_id"] for row in detail["waterfall"]["rows"]] == span_ids and [row["depth"] for row in detail["waterfall"]["rows"]] == [0, 1, 2],
            "真实瀑布图层级不符")
    timing = request("service-timing", backend_url, f"/api/traces/{trace_id}/service-timing")
    require(timing["trace_id"] == trace_id and len(timing["requests"]) == 3, "真实服务耗时响应不符")
    for span_id in span_ids[1:]:
        require(request(f"notes-{span_id}", backend_url, f"/api/traces/{trace_id}/spans/{span_id}/notes") == {"notes": []}, "临时 span 应无已有注释")
    frontend = launch("frontend", [tools["node"], stage / "web/node_modules/vite/bin/vite.js", "--host", "127.0.0.1", "--port", frontend_port, "--strictPort"], stage / "web")
    require(b'id="root"' in wait_ready("frontend-index", frontend, frontend_url, "/", raw=True), "Vite 未提供真实 React 入口")

    begin("真实 Chromium：列表→详情→步骤切换→关闭后重新打开")
    browser_source = r'''
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import fs from 'node:fs'
import path from 'node:path'
import { chromium } from 'playwright'

const config = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'))
const output = config.output
const violations = []
const steps = []
const requiredResponses = []
const screenshots = []
const pending = new Set()
let browser
let context
let page
let failure
let responseNumber = 0
const log = (kind, values) => fs.appendFileSync(path.join(output, 'events.jsonl'), JSON.stringify({ at: new Date().toISOString(), kind, ...values }) + '\n')
const completed = name => { steps.push(name); log('step-completed', { name }) }
const drain = async () => { while (pending.size) await Promise.all([...pending]) }
const sha256 = content => createHash('sha256').update(content).digest('hex')
const screenshot = async name => {
  const filename = name + '.png'
  const content = await page.screenshot({ path: path.join(output, filename), fullPage: true })
  screenshots.push({ file: filename, bytes: content.length, sha256: sha256(content) })
}
const apiJson = async (response, name) => {
  const content = await response.body()
  const filename = 'required-' + name + '.json'
  const metadata = { at: new Date().toISOString(), url: response.url(), method: response.request().method(),
    status: response.status(), file: filename, bytes: content.length, sha256: sha256(content) }
  fs.writeFileSync(path.join(output, filename), content)
  fs.writeFileSync(path.join(output, 'required-' + name + '.http.json'), JSON.stringify(metadata, null, 2) + '\n')
  requiredResponses.push(metadata)
  return JSON.parse(content.toString('utf8'))
}

try {
  browser = await chromium.launch({ executablePath: config.executable, headless: true, args: ['--no-sandbox', '--disable-dev-shm-usage'] })
  context = await browser.newContext({ viewport: { width: 1440, height: 1100 }, locale: 'zh-CN', timezoneId: 'UTC' })
  await context.tracing.start({ screenshots: true, snapshots: true, sources: false })
  page = await context.newPage()
  page.setDefaultTimeout(30000)
  page.on('console', message => {
    const row = { type: message.type(), text: message.text(), location: message.location() }
    log('console', row)
    if (message.type() === 'error') violations.push({ kind: 'console.error', ...row })
  })
  page.on('pageerror', error => {
    const row = { message: error.message, stack: error.stack }
    log('pageerror', row)
    violations.push({ kind: 'pageerror', ...row })
  })
  page.on('requestfailed', request => log('requestfailed', { url: request.url(), method: request.method(), error: request.failure() }))
  page.on('response', response => {
    const row = { url: response.url(), method: response.request().method(), status: response.status() }
    log('response', row)
    if (response.status() >= 500) violations.push({ kind: 'http-5xx', ...row })
    if (!new URL(response.url()).pathname.startsWith('/api/')) return
    const filename = 'response-' + String(++responseNumber).padStart(3, '0')
    const capture = (async () => {
      try {
        const content = await response.body()
        fs.writeFileSync(path.join(output, filename + '.body'), content)
        fs.writeFileSync(path.join(output, filename + '.http.json'), JSON.stringify({ ...row, bytes: content.length, sha256: sha256(content) }, null, 2) + '\n')
      } catch (error) {
        log('response-body-unavailable', { ...row, message: error.message })
      }
    })()
    pending.add(capture)
    void capture.finally(() => pending.delete(capture))
  })
  const waitApi = pathname => page.waitForResponse(response => new URL(response.url()).pathname === pathname && response.request().method() === 'GET')
  const [listResponse] = await Promise.all([waitApi('/api/traces/search'), page.goto(config.url + '/?view=service_map', { waitUntil: 'domcontentloaded' })])
  assert.equal(listResponse.status(), 200)
  assert.equal((await apiJson(listResponse, '01-trace-list')).traces[0].trace_id, config.traceId)
  assert.equal(new URL(page.url()).searchParams.has('trace_id'), false)
  const list = page.locator('section.trace-search-results[aria-label="匹配的 trace"]')
  await list.waitFor({ state: 'visible' })
  const item = list.locator('.trace-search-item').filter({ hasText: config.traceId })
  await item.getByRole('button', { name: '打开', exact: true }).waitFor({ state: 'visible' })
  assert.match(await item.innerText(), /3 spans/)
  await screenshot('01-trace-list')
  completed('真实列表可见，未使用 trace 深链接')
  const open = async name => {
    const [response] = await Promise.all([waitApi('/api/traces/' + config.traceId), item.getByRole('button', { name: '打开', exact: true }).click()])
    assert.equal(response.status(), 200)
    assert.equal((await apiJson(response, name)).spans.length, 3)
    const detail = page.locator('#trace-detail')
    await detail.waitFor({ state: 'visible' })
    assert.equal(await detail.locator('h3').innerText(), config.traceId)
    const waterfall = detail.locator('section[aria-label="链路瀑布图"]')
    await waterfall.waitFor({ state: 'visible' })
    for (const spanId of config.spanIds) await waterfall.locator('#trace-waterfall-span-' + spanId).waitFor({ state: 'visible' })
    assert.equal(await waterfall.locator('.trace-waterfall-span-select').count(), 3)
    return { detail, waterfall }
  }
  let { detail, waterfall } = await open('02-trace-detail')
  await screenshot('02-trace-detail')
  completed('点击真实列表进入详情，三个 span 已显示')
  const selectSpan = async (spanId, name, responseName) => {
    const [response] = await Promise.all([
      waitApi('/api/traces/' + config.traceId + '/spans/' + spanId + '/notes'),
      waterfall.locator('#trace-waterfall-span-' + spanId).getByRole('button', { name: '查看 ' + name + ' 详情', exact: true }).click(),
    ])
    assert.equal(response.status(), 200)
    assert.deepEqual(await apiJson(response, responseName), { notes: [] })
    const selected = waterfall.locator('aside[aria-label="跨度详情"]')
    await selected.waitFor({ state: 'visible' })
    assert.match(await selected.innerText(), new RegExp('Span ID：' + spanId))
    assert.ok((await selected.innerText()).includes(name))
    const notes = selected.locator('section[aria-label="步骤排查注释"]')
    await notes.getByText('正在读取排查注释…', { exact: true }).waitFor({ state: 'hidden' })
    await notes.getByText('此步骤还没有排查注释。', { exact: true }).waitFor({ state: 'visible' })
    assert.equal(await notes.getByRole('alert').count(), 0)
    return selected
  }
  await selectSpan(config.spanIds[1], 'SELECT orders', '03-step-select-orders')
  await screenshot('03-step-select-orders')
  completed('点击第二步并读取真实注释接口')
  const selected = await selectSpan(config.spanIds[2], 'orders query', '04-step-orders-query')
  await selected.getByText('db.system', { exact: true }).waitFor({ state: 'visible' })
  await selected.getByText('postgresql', { exact: true }).waitFor({ state: 'visible' })
  await screenshot('04-step-orders-query')
  completed('切换第三步，跨度属性与选择保持一致')
  await detail.getByRole('button', { name: '关闭', exact: true }).click()
  await page.locator('#trace-detail').waitFor({ state: 'detached' })
  ;({ detail, waterfall } = await open('05-reopened-detail'))
  await selectSpan(config.spanIds[2], 'orders query', '05-reopened-step')
  await screenshot('05-reopened-step')
  completed('关闭后从列表重新打开，并再次选中步骤')
  await page.waitForLoadState('networkidle', { timeout: 15000 })
  await drain()
  assert.equal(requiredResponses.length, 6, '必须保存六次被断言的真实 API 响应')
  assert.equal(screenshots.length, 5, '必须保存五张真实页面截图')
  assert.deepEqual(violations, [], '检测到 console.error、pageerror 或 HTTP 5xx')
} catch (error) {
  failure = { message: error.message, stack: error.stack }
  log('failure', failure)
  if (page && !page.isClosed()) await screenshot('failure').catch(error => log('screenshot-failure', { message: error.message }))
} finally {
  try { await drain() } catch (error) { failure ??= { message: error.message, stack: error.stack } }
  if (context) {
    try { await context.tracing.stop({ path: path.join(output, 'playwright-trace.zip') }) }
    catch (error) { failure ??= { message: error.message, stack: error.stack } }
  }
  if (browser) {
    try { await browser.close() }
    catch (error) { failure ??= { message: error.message, stack: error.stack } }
  }
  if (violations.length) failure ??= { message: '检测到禁止的浏览器错误或 HTTP 5xx' }
  const report = { passed: !failure, synthetic: true, llm_called: false, browser: browser?.version(), steps,
    required_responses: requiredResponses, screenshots, violations, failure: failure ?? null }
  fs.writeFileSync(path.join(output, 'report.json'), JSON.stringify(report, null, 2) + '\n')
  console.log(JSON.stringify(report))
  if (failure) process.exitCode = 1
}
'''
    (runner / "browser.mjs").write_text(browser_source, encoding="utf-8")
    (evidence / "browser/driver.mjs").write_text(browser_source, encoding="utf-8")
    write_json(runner / "config.json", {"url": frontend_url, "traceId": trace_id, "spanIds": span_ids,
                                        "output": str(evidence / "browser"), "executable": str(browser_executable)})
    command("browser", [tools["node"], runner / "browser.mjs", runner / "config.json"], cwd=runner, timeout=180)
    browser_report = json.loads((evidence / "browser/report.json").read_text())
    require(browser_report["passed"] and not browser_report["violations"] and len(browser_report["steps"]) == 5,
            "浏览器验证未完整通过，不可跳过或伪造成功")
    for name, process in services:
        require(process.poll() is None, f"{name} 在验证完成前退出：{process.returncode}")
    event("assertions-completed", synthetic=True, llm_called=False)
except BaseException as error:
    failure = {"phase": phase, "message": str(error), "type": type(error).__name__, "traceback": traceback.format_exc()}
    write_json(evidence / "failure.json", failure)
    event("failed", message=str(error))
finally:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    if browser_report is None and (evidence / "browser/report.json").is_file():
        try:
            browser_report = json.loads((evidence / "browser/report.json").read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            failure = failure or {"phase": "读取浏览器证据", "message": str(error)}
    for name, process in reversed(services):
        unexpected = process.poll() is not None
        try:
            stop_process(process)
            record_exit(name, process, intentional_cleanup=not unexpected, unexpected_exit=unexpected)
            if unexpected and failure is None:
                failure = {"phase": "清理服务", "message": f"{name} 已提前退出：{process.returncode}"}
        except BaseException as error:
            failure = failure or {"phase": "清理服务", "message": str(error)}
    if tmp_dir_fd is not None:
        try:
            os.close(tmp_dir_fd)
            tmp_dir_fd = None
        except OSError as error:
            failure = failure or {"phase": "关闭临时目录句柄", "message": str(error)}
    try:
        shutil.rmtree(work)
    except OSError as error:
        failure = failure or {"phase": "删除临时安装与数据", "message": str(error)}
    if failure:
        write_json(evidence / "failure.json", failure)
    exit_code = 128 + interrupted_signal if interrupted_signal else (1 if failure else 0)
    write_json(evidence / "report.json", {"passed": failure is None, "exit_code": exit_code,
               "started_at": started_at, "finished_at": stamp(),
               "synthetic": True, "llm_called": False, "replay_llm_run": False, "browser": browser_report,
               "temporary_work_removed": not work.exists(), "failure": failure})
    (evidence / "exit-code.txt").write_text(f"{exit_code}\n", encoding="utf-8")
    event("finished", passed=failure is None, exit_code=exit_code, temporary_work_removed=not work.exists())
    if failure:
        print(f"[冒烟验证] 失败：{failure['message']}\n证据目录：{evidence}", file=sys.stderr, flush=True)
    else:
        print(f"[冒烟验证] 通过：真实列表、详情、步骤切换与重新打开；仅合成数据，未调用 LLM。\n证据目录：{evidence}", flush=True)
sys.exit(exit_code)
PYTHON
SMOKE_PID=$!
wait "$SMOKE_PID"
SMOKE_PID=''
