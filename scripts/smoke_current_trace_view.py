"""Run the checked-in OTLP fixture through the UI and smoke the trace waterfall."""

from __future__ import annotations

import argparse
import json
import os
import shlex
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
PLAYWRIGHT_VERSION = "1.65.2"
TEMP_ROOT = Path(os.environ.get("TMPDIR") or tempfile.gettempdir()).expanduser().resolve()
EXPECTED_SPANS = [
    {"span_id": "1111111111111111", "parent_span_id": None, "name": "POST /checkout", "depth": 0},
    {"span_id": "2222222222222222", "parent_span_id": "1111111111111111", "name": "SELECT orders", "depth": 1},
    {"span_id": "3333333333333333", "parent_span_id": "2222222222222222", "name": "orders query", "depth": 2},
]


class SmokeCommandError(RuntimeError):
    def __init__(self, message: str, exit_code: int):
        super().__init__(message)
        self.exit_code = exit_code


class ExecutionEvidence:
    def __init__(self, directory: Path):
        self.directory = directory
        self.directory.mkdir(parents=True, exist_ok=True)
        self.exit_codes: dict[str, dict] = {}
        self.log_path = self.directory / "execution.log"
        self.codes_path = self.directory / "exit-codes.json"
        self.log("smoke started")

    def log(self, message: str) -> None:
        with self.log_path.open("a", encoding="utf-8") as output:
            output.write(f"{datetime.now(UTC).isoformat()} {message}\n")

    def record(self, step: str, exit_code: int | None, *, expected_termination: bool = False) -> None:
        self.exit_codes[step] = {
            "exit_code": exit_code,
            "expected_termination": expected_termination,
        }
        self.codes_path.write_text(json.dumps(self.exit_codes, indent=2) + "\n", encoding="utf-8")
        self.log(f"{step} exit_code={exit_code} expected_termination={expected_termination}")

    def run(self, step: str, command: list[str], *, cwd: Path, env: dict[str, str], timeout: int = 300) -> subprocess.CompletedProcess:
        self.log(f"{step} started: {shlex.join(command)}")
        started = time.monotonic()
        try:
            result = subprocess.run(command, cwd=cwd, env=env, capture_output=True, text=True,
                                    timeout=timeout, check=False)
        except subprocess.TimeoutExpired as exc:
            stdout = exc.stdout.decode(errors="replace") if isinstance(exc.stdout, bytes) else exc.stdout or ""
            stderr = exc.stderr.decode(errors="replace") if isinstance(exc.stderr, bytes) else exc.stderr or ""
            self._write_command_log(step, command, -1, stdout, stderr)
            self.record(step, -1)
            raise SmokeCommandError(
                f"{step} timed out after {timeout} seconds; see {self.directory / f'{step}.log'}",
                124,
            ) from exc
        self._write_command_log(step, command, result.returncode, result.stdout, result.stderr)
        self.record(step, result.returncode)
        self.log(f"{step} duration_seconds={time.monotonic() - started:.3f}")
        if result.returncode:
            exit_code = result.returncode if result.returncode > 0 else 128 - result.returncode
            raise SmokeCommandError(
                f"{step} exited with code {result.returncode}; see {self.directory / f'{step}.log'}",
                exit_code,
            )
        return result

    def _write_command_log(self, step: str, command: list[str], exit_code: int, stdout: str, stderr: str) -> None:
        output = (
            f"COMMAND: {shlex.join(command)}\nEXIT_CODE: {exit_code}\n"
            f"\nSTDOUT:\n{stdout}\nSTDERR:\n{stderr}"
        )
        (self.directory / f"{step}.log").write_text(output, encoding="utf-8")


def clean_environment(temp_root: Path, browsers_path: Path, extra: dict[str, str] | None = None) -> dict[str, str]:
    safe_names = ("PATH", "HOME", "SYSTEMROOT", "WINDIR")
    env = {name: os.environ[name] for name in safe_names if name in os.environ}
    env.update({
        "PYTHONUNBUFFERED": "1",
        "TMPDIR": str(temp_root),
        "TEMP": str(temp_root),
        "TMP": str(temp_root),
        "UV_PROJECT_ENVIRONMENT": str(temp_root / "venv"),
        "UV_CACHE_DIR": str(temp_root / "uv-cache"),
        "PLAYWRIGHT_BROWSERS_PATH": str(browsers_path),
        "PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD": "1",
        "npm_config_userconfig": os.devnull,
        "npm_config_audit": "false",
        "npm_config_fund": "false",
    })
    if extra:
        env.update(extra)
    return env


def confined_path(path: Path, *, label: str, temp_root: Path) -> Path:
    resolved = path.expanduser().resolve()
    try:
        resolved.relative_to(temp_root)
    except ValueError as exc:
        raise ValueError(f"{label} must be located inside {temp_root}") from exc
    if resolved == temp_root:
        raise ValueError(f"{label} must be a file or subdirectory inside {temp_root}")
    return resolved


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
    normalized_spans = []
    for expected, span in zip(EXPECTED_SPANS, spans, strict=True):
        actual = {
            "span_id": span["spanId"],
            "parent_span_id": span.get("parentSpanId") or None,
            "name": span["name"],
        }
        for key, value in actual.items():
            if expected[key] != value:
                raise AssertionError(f"Fixture span {expected['span_id']} expected {key}={expected[key]!r}, got {value!r}")
        duration_ns = int(span["endTimeUnixNano"]) - int(span["startTimeUnixNano"])
        normalized_spans.append({
            **expected,
            "duration_ns": duration_ns,
            "duration_ms": duration_ns / 1_000_000,
        })
    if any(span["traceId"] != TRACE_ID for span in spans):
        raise AssertionError(f"Fixture must contain only trace {TRACE_ID}")
    return normalized_spans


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


def run_browser_smoke(base_url: str, spans: list[dict], screenshot_path: Path, playwright_module: Path,
                      browsers_path: Path, temp_root: Path, evidence: ExecutionEvidence) -> dict:
    browser_script = r'''import assert from 'node:assert/strict'
import { existsSync } from 'node:fs'
const { chromium } = await import(process.env.TRACEFORGE_PLAYWRIGHT_MODULE)
const baseUrl = process.env.TRACEFORGE_SMOKE_BASE_URL
const traceId = process.env.TRACEFORGE_SMOKE_TRACE_ID
const fixturePath = process.env.TRACEFORGE_SMOKE_FIXTURE
const expectedSpans = JSON.parse(process.env.TRACEFORGE_SMOKE_EXPECTED_SPANS)
const screenshotPath = process.env.TRACEFORGE_SMOKE_SCREENSHOT
assert.ok(existsSync(chromium.executablePath()), `Cached Chromium is missing at ${chromium.executablePath()}; browser download is disabled`)
const browser = await chromium.launch({ headless: true, args: ['--no-sandbox'] })
const page = await browser.newPage()
const browserErrors = { page: [], console: [], http: [], request: [] }
page.on('pageerror', error => browserErrors.page.push(error.message))
page.on('console', message => {
  if (message.type() === 'error') browserErrors.console.push(message.text())
})
page.on('response', response => {
  if (response.status() >= 400) browserErrors.http.push({ status: response.status(), url: response.url() })
})
page.on('requestfailed', request => {
  browserErrors.request.push({ url: request.url(), failure: request.failure()?.errorText ?? 'unknown failure' })
})
try {
  await page.goto(`${baseUrl}/?view=service_map`, { waitUntil: 'domcontentloaded' })
  await page.locator('input[aria-label="选择 OTLP JSON 文件"]').setInputFiles(fixturePath)
  const importMessage = page.locator('.service-map-success')
  await importMessage.waitFor({ state: 'visible', timeout: 30000 })
  const importMessageText = await importMessage.innerText()
  assert.match(importMessageText, new RegExp(`${expectedSpans.length} spans 已导入`))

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
  await details.waitFor({ state: 'visible' })
  assert.equal(await details.isVisible(), true)
  const detailText = await details.innerText()
  assert.match(detailText, new RegExp(expectedSpans[1].name.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')))
  assert.ok(detailText.includes(`Span ID：${expectedSpans[1].span_id}`), detailText)
  assert.ok(detailText.includes(`父跨度\n${expectedSpans[1].parent_span_id}`), detailText)
  assert.ok(detailText.includes(`${expectedSpans[1].duration_label} ms`), detailText)
  await waterfall.screenshot({ path: screenshotPath, animations: 'disabled' })
  assert.ok(existsSync(screenshotPath), `Screenshot was not written to ${screenshotPath}`)
  assert.deepEqual(browserErrors, { page: [], console: [], http: [], request: [] })
  console.log(`TRACE_WATERFALL_BROWSER_REPORT=${JSON.stringify({
    browser: 'Chromium',
    import_message: importMessageText,
    visible_span_rows: await rows.count(),
    span_hierarchy: expectedSpans.map(({ span_id, parent_span_id, depth }) => ({ span_id, parent_span_id, depth })),
    collapsed_root_and_child: true,
    selected_span_details: {
      span_id: expectedSpans[1].span_id,
      name: expectedSpans[1].name,
      parent_span_id: expectedSpans[1].parent_span_id,
      duration_ms: expectedSpans[1].duration_ms,
      visible: true,
    },
    screenshot_captured: true,
    browser_errors: browserErrors,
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
    browser_env = clean_environment(temp_root, browsers_path, {
        "TRACEFORGE_PLAYWRIGHT_MODULE": playwright_module.as_uri(),
        "TRACEFORGE_SMOKE_BASE_URL": base_url,
        "TRACEFORGE_SMOKE_TRACE_ID": TRACE_ID,
        "TRACEFORGE_SMOKE_FIXTURE": str(FIXTURE),
        "TRACEFORGE_SMOKE_EXPECTED_SPANS": json.dumps(expected_spans),
        "TRACEFORGE_SMOKE_SCREENSHOT": str(screenshot_path.resolve()),
    })
    result = evidence.run("chromium-smoke", ["node", "--input-type=module", "-e", browser_script],
                          cwd=ROOT, env=browser_env, timeout=120)
    output = result.stdout + result.stderr
    report_line = next((line for line in output.splitlines() if line.startswith("TRACE_WATERFALL_BROWSER_REPORT=")), None)
    if not report_line:
        raise RuntimeError(f"Chromium smoke did not return a browser report; see {evidence.directory / 'chromium-smoke.log'}")
    return json.loads(report_line.partition("=")[2])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, help="write allowlisted successful smoke evidence as JSON")
    parser.add_argument(
        "--screenshot",
        type=Path,
        default=TEMP_ROOT / "trace-waterfall-smoke.png",
        help="write the browser screenshot (defaults to the system temporary directory)",
    )
    parser.add_argument(
        "--artifacts",
        type=Path,
        default=TEMP_ROOT / f"trace-waterfall-smoke-{datetime.now(UTC):%Y%m%dT%H%M%S%fZ}-{os.getpid()}",
        help="write smoke logs, exit codes, report, and temporary browser tooling",
    )
    args = parser.parse_args()

    TEMP_ROOT.mkdir(parents=True, exist_ok=True)
    temp_root = TEMP_ROOT
    artifacts = confined_path(args.artifacts, label="--artifacts", temp_root=temp_root)
    screenshot_path = confined_path(args.screenshot, label="--screenshot", temp_root=temp_root)
    report_path_arg = (
        confined_path(args.report, label="--report", temp_root=temp_root)
        if args.report is not None else None
    )
    evidence = ExecutionEvidence(artifacts)
    spans = fixture_spans()
    tool_dir = artifacts / "playwright"
    playwright_module = tool_dir / "node_modules" / "playwright" / "index.mjs"
    browsers_path = Path(
        os.environ.get("PLAYWRIGHT_BROWSERS_PATH", Path.home() / ".cache" / "ms-playwright")
    ).expanduser().resolve()
    env = clean_environment(temp_root, browsers_path, {"npm_config_cache": str(artifacts / "npm-cache")})
    evidence.run(
        "frontend-build",
        ["npm", "run", "build", "--prefix", str(ROOT / "web")],
        cwd=ROOT,
        env=env,
    )
    evidence.run(
        "playwright-install",
        [
            "npm", "install", "--prefix", str(tool_dir), "--no-save", "--no-package-lock", "--ignore-scripts",
            f"playwright@{PLAYWRIGHT_VERSION}",
        ],
        cwd=ROOT,
        env=env,
    )
    if not playwright_module.is_file():
        raise RuntimeError(f"Playwright {PLAYWRIGHT_VERSION} install did not produce {playwright_module}")

    port = choose_port()
    base_url = f"http://127.0.0.1:{port}"
    with tempfile.TemporaryDirectory(prefix="trace-waterfall-smoke-", dir=temp_root) as data_dir:
        backend_env = clean_environment(temp_root, browsers_path, {
            "TRACEFORGE_DATA_DIR": data_dir,
            "TRACEFORGE_ALLOWED_ROOTS": "[]",
            "TRACEFORGE_DEMO_ONLY": "1",
            "TRACEFORGE_API_KEY": "",
            "TRACEFORGE_API_TOKEN": "",
        })
        backend_command = [
            "uv", "run", "--locked", "python", "-m", "traceforge", "serve",
            "--host", "127.0.0.1", "--port", str(port),
        ]
        backend_log_path = artifacts / "backend.log"
        with backend_log_path.open("w", encoding="utf-8") as backend_log:
            evidence.log(f"backend started: {shlex.join(backend_command)}")
            process = subprocess.Popen(
                backend_command,
                cwd=ROOT,
                env=backend_env,
                stdout=backend_log,
                stderr=subprocess.STDOUT,
            )
            try:
                try:
                    health = wait_for_service(process, base_url)
                except RuntimeError:
                    evidence.record("backend-startup", process.poll() if process.poll() is not None else -1)
                    raise
                evidence.record("backend-startup", 0)
                browser = run_browser_smoke(
                    base_url, spans, screenshot_path, playwright_module, browsers_path, temp_root, evidence,
                )

                detail_status, detail = get_json(base_url, f"/api/traces/{TRACE_ID}")
                if detail_status != 200:
                    raise AssertionError(f"Trace API returned {detail_status}: {detail}")
                waterfall = detail["waterfall"]
                rows = waterfall["rows"]
                expected_fields = (
                    ("span_id", "span_id"),
                    ("depth", "depth"),
                    ("parent_span_id", "parent_span_id"),
                    ("duration_ns", "duration_ns"),
                )
                for actual_field, expected_field in expected_fields:
                    actual_values = [row[actual_field] for row in rows]
                    expected_values = [span[expected_field] for span in spans]
                    if actual_values != expected_values:
                        raise AssertionError(
                            f"Trace API {actual_field} values do not match the fixture: "
                            f"expected {expected_values!r}, got {actual_values!r}"
                        )
                if waterfall["duration_ns"] != max(span["duration_ns"] for span in spans):
                    raise AssertionError(
                        f"Trace API duration_ns expected {max(span['duration_ns'] for span in spans)}, "
                        f"got {waterfall['duration_ns']}"
                    )
                if waterfall["parallel_intervals"]:
                    raise AssertionError(f"Fixture should not contain parallel intervals: {waterfall['parallel_intervals']}")
                evidence.record("trace-api-validation", 0)

                screenshot = screenshot_path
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
                    "health": {"status": health.get("status"), "version": health.get("version")},
                    "waterfall": {
                        "rows": len(rows),
                        "duration_ns": waterfall["duration_ns"],
                        "span_hierarchy": [
                            {
                                "span_id": row["span_id"],
                                "parent_span_id": row["parent_span_id"],
                                "depth": row["depth"],
                                "duration_ns": row["duration_ns"],
                            }
                            for row in rows
                        ],
                        "parallel_intervals": len(waterfall["parallel_intervals"]),
                    },
                    "screenshot": screenshot_label,
                    "browser": browser,
                }
                report_path = artifacts / "report.json"
                report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                if report_path_arg:
                    report_path_arg.parent.mkdir(parents=True, exist_ok=True)
                    report_path_arg.write_text(
                        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8",
                    )
                print(json.dumps(report, ensure_ascii=False, indent=2))
            except Exception as exc:
                evidence.log(f"smoke failed: {type(exc).__name__}: {exc}")
                raise
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=5)
                evidence.record("backend-stop", process.returncode, expected_termination=True)
                backend_log.flush()
                evidence.log(f"backend log: {backend_log_path}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SmokeCommandError as exc:
        print(exc, file=sys.stderr)
        raise SystemExit(exc.exit_code) from exc
