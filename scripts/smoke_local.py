"""Exercise the built UI and trusted fixture replay, never a model or Docker job."""
from __future__ import annotations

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
from html.parser import HTMLParser
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

ROOT = Path(__file__).resolve().parents[1]


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


def manifest(root: Path) -> dict[str, str]:
    return {path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in root.rglob("*") if path.is_file()}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise RuntimeError(f"Unexpected HTTP redirect ({code})")


class AssetParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.assets: set[str] = set()

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        value = values.get("src") if tag == "script" else values.get("href") if tag == "link" else None
        if value and urlsplit(value).path.lower().endswith((".js", ".css")):
            parts = urlsplit(value)
            require(not parts.scheme and not parts.netloc and not value.startswith("//"),
                    f"Frontend asset is not local: {value}")
            self.assets.add(value)


def choose_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def stop(process: subprocess.Popen) -> None:
    if process.poll() is None:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True,
                           timeout=10, check=False, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        else:
            os.killpg(process.pid, signal.SIGTERM)
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            if os.name == "nt":
                process.kill()
            else:
                os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=5)


def fetch(opener, url: str, payload: dict | None = None, maximum: int = 2_000_000) -> tuple[object, bytes]:
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    headers = {"Accept": "*/*"}
    if data is not None:
        headers.update({"Content-Type": "application/json", "Origin": f"http://{urlsplit(url).netloc}"})
    request = Request(url, data=data, headers=headers)
    with opener.open(request, timeout=3) as response:
        require(response.status in {200, 201}, f"Unexpected HTTP status: {response.status}")
        body = response.read(maximum + 1)
        require(len(body) <= maximum, f"HTTP response is too large: {url}")
        return response.headers, body


def request_json(opener, base_url: str, path: str, payload: dict | None = None):
    return json.loads(fetch(opener, base_url + path, payload)[1])


def wait_for_health(process: subprocess.Popen, base_url: str, opener, log_path: Path) -> dict:
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline:
        if process.poll() is not None:
            detail = log_path.read_text(encoding="utf-8", errors="replace")[-2000:]
            raise RuntimeError(f"TraceForge exited during startup ({process.returncode}):\n{detail}")
        try:
            _, body = fetch(opener, base_url + "/api/health")
            health = json.loads(body)
            require(health.get("status") == "ok", "Health endpoint did not report status=ok")
            require(health.get("provider", {}).get("configured") is False,
                    "TraceForge unexpectedly inherited model configuration")
            return health
        except (OSError, URLError, TimeoutError, json.JSONDecodeError):
            time.sleep(0.2)
    detail = log_path.read_text(encoding="utf-8", errors="replace")[-2000:]
    raise RuntimeError(f"TraceForge did not become healthy within 25 seconds:\n{detail}")


def verify_frontend(base_url: str, opener) -> list[str]:
    headers, body = fetch(opener, base_url + "/")
    require(headers.get_content_type() == "text/html", "Root route did not serve built frontend HTML")
    parser = AssetParser()
    parser.feed(body.decode("utf-8"))
    assets = sorted(parser.assets)
    require(any(urlsplit(asset).path.lower().endswith(".js") for asset in assets),
            "Built frontend HTML does not reference a JavaScript asset")
    for asset in assets:
        asset_url = urljoin(base_url + "/", asset)
        require(urlsplit(asset_url).netloc == urlsplit(base_url).netloc,
                f"Frontend asset resolved outside the local app: {asset}")
        _, asset_body = fetch(opener, asset_url)
        require(bool(asset_body), f"Frontend asset is empty: {asset}")
    return assets


def verify_trace_comparison(base_url: str, opener) -> dict:
    fixture_path = ROOT / "examples" / "traces" / "slow-fast-db-comparison.json"
    fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
    imported = request_json(opener, base_url, "/api/traces/import", fixture)
    require(imported["accepted"] == 11, "OTLP comparison fixture did not import all 11 spans")

    baseline_id = "a" * 32
    current_id = "b" * 32
    comparison = request_json(opener, base_url, "/api/traces/compare", {
        "baseline_trace_id": baseline_id,
        "current_trace_id": current_id,
    })
    require((comparison["baseline"]["duration_ms"], comparison["current"]["duration_ms"]) == (80, 150)
            and comparison["duration_delta_ms"] == 70,
            "Imported trace comparison has unexpected total durations")
    database = next((row for row in comparison["span_deltas"] if row["name"] == "查询订单"), None)
    require(database is not None and database["delta_ms"] == 60,
            "Imported trace comparison has an unexpected database-span delta")
    service = next((row for row in comparison["service_deltas"] if row["service"] == "订单数据库"), None)
    require(service is not None and (service["baseline_ms"], service["current_ms"], service["delta_ms"])
            == (10, 70, 60), "Imported trace comparison has an unexpected database-service delta")
    return {"imported_spans": imported["accepted"], "baseline_ms": 80, "current_ms": 150,
            "duration_delta_ms": 70, "database_span_delta_ms": 60}


def poll_run(process: subprocess.Popen, opener, base_url: str, run_id: str, target: str) -> dict:
    deadline = time.monotonic() + 70
    while time.monotonic() < deadline:
        require(process.poll() is None, "TraceForge exited while processing the replay")
        run = request_json(opener, base_url, f"/api/runs/{run_id}")
        if run["status"] == target:
            return run
        require(run["status"] not in {"failed", "cancelled", "rejected", "completed"},
                f"Replay stopped at {run['status']}: {run.get('error')}")
        time.sleep(0.15)
    raise RuntimeError(f"Replay did not reach {target} within 70 seconds")


def verify_replay(process: subprocess.Popen, opener, base_url: str, source: Path) -> dict:
    demo_root = source / "examples" / "checkout-service"
    before = manifest(demo_root)
    created = request_json(opener, base_url, "/api/demo", {})
    project, run_id = created["project"], created["run"]["id"]
    require(Path(project["root"]).resolve() == demo_root.resolve()
            and project["runner"] == "local" and project["trusted"] is True,
            "Replay must execute only the isolated, explicitly trusted built-in fixture")
    require(created["run"]["mode"] == "replay", "Demo was not labelled as replay")
    ready = poll_run(process, opener, base_url, run_id, "awaiting_approval")
    state = ready["state"]
    require(state["execution_label"] == "OFFLINE FIXTURE REPLAY — no LLM call", "Replay label missing")
    evidence_ids = {item["id"] for item in state["evidence"] if item.get("content")}
    diagnosis = state["diagnosis"]
    citations = [diagnosis["evidence_ids"], *(patch["evidence_ids"] for patch in diagnosis["patches"])]
    require(diagnosis["patches"] and all(ids and set(ids) <= evidence_ids for ids in citations),
            "Diagnosis or patch cited evidence that was not retrieved")
    patch_digest = digest(diagnosis["patches"])
    require(state["patch_digest"] == patch_digest, "Proposed patch digest does not match its contents")
    path = f"/api/runs/{run_id}"
    events = request_json(opener, base_url, path + "/events")
    require(not state.get("verification") and not any(event["kind"].startswith("verification.") for event in events),
            "Tests ran before approval")
    wrong_digest = ("0" if patch_digest[0] != "0" else "1") + patch_digest[1:]
    try:
        request_json(opener, base_url, path + "/approve", {"decision": "approve", "patch_digest": wrong_digest})
    except HTTPError as error:
        require(error.code == 409, "Incorrect approval digest did not fail with 409")
        error.close()
    else:
        raise RuntimeError("Incorrect approval digest was accepted")
    unchanged = request_json(opener, base_url, path)
    require(unchanged["status"] == "awaiting_approval" and not unchanged["state"].get("approval"),
            "Rejected digest changed approval state")
    request_json(opener, base_url, path + "/approve", {"decision": "approve", "patch_digest": patch_digest})
    completed = poll_run(process, opener, base_url, run_id, "completed")
    verification = completed["state"]["verification"]
    require(verification["regression_fixed"] is True and verification["runner"] == "local",
            "Replay did not verify a local snapshot regression fix")
    phases = {}
    for phase in ("baseline", "patched"):
        observation = verification[phase]
        tests = observation["tests"]
        require(observation["observation_status"] == "completed" and not observation["timed_out"]
                and tests["source"] == "external_observer" and tests["completed"] is True
                and tests["executed"] == len(set(tests["identities"])) == 8 and tests["skipped"] == 0,
                f"{phase} did not have eight complete externally observed tests")
        phases[phase] = {key: tests[key] for key in ("executed", "passed", "failed", "skipped")}
        phases[phase]["exit_code"] = observation["exit_code"]
    require(phases["baseline"]["exit_code"] == 1 and phases["baseline"]["failed"] == 4
            and phases["patched"]["exit_code"] == 0 and phases["patched"]["passed"] == 8,
            "Expected four baseline failures followed by eight passing tests")
    require(set(verification["baseline"]["tests"]["identities"])
            == set(verification["patched"]["tests"]["identities"]), "Verified test identities changed")
    require(before == manifest(demo_root) == state["source_manifest"] == verification["source_manifest"],
            "Verification changed its source fixture or source manifest")
    events = request_json(opener, base_url, path + "/events")
    decisions = [event for event in events if event["kind"] == "approval.decided"]
    require(len(decisions) == 1
            and decisions[0]["payload"] == {"decision": "approve", "patch_digest": patch_digest},
            "Persisted approval audit does not match the exact approved patch")
    verification_events = [event for event in events if event["kind"].startswith("verification.")]
    kinds = [event["kind"] for event in verification_events]
    require(kinds.count("verification.started") == kinds.count("verification.result") == 2
            and kinds.count("verification.completed") == 1
            and all(event["id"] > decisions[0]["id"] for event in verification_events),
            "Verification audit is incomplete or precedes approval")
    transitions = [(event["payload"]["from"], event["payload"]["to"])
                   for event in events if event["kind"] == "run.status"]
    require(transitions == [("queued", "investigating"), ("investigating", "awaiting_approval"),
                            ("awaiting_approval", "verifying"), ("verifying", "completed")],
            "Persisted status transition audit is incomplete")
    metrics = request_json(opener, base_url, "/api/metrics")
    require(all(metrics[key] == 0 for key in ("provider_calls", "input_tokens", "output_tokens"))
            and not any(event["kind"].startswith("provider.") for event in events),
            "Offline replay unexpectedly called a model provider")
    report = request_json(opener, base_url, path + "/report?format=json")
    report_digest = report.pop("content_sha256")
    require(report_digest == digest(report) and report["run"]["mode"] == "replay"
            and report["verification"]["verified"] is True, "Exported report is not a verified replay")
    return {"run_id": run_id, "mode": "replay", "baseline": phases["baseline"], "patched": phases["patched"],
            "patch_digest": patch_digest, "report_digest": report_digest, "provider_calls": 0,
            "fixture_source_unchanged": True, "approval_and_status_audit": True}


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="traceforge-local-smoke-") as temporary:
        temporary_root = Path(temporary)
        source = temporary_root / "source"
        original_demo = ROOT / "examples" / "checkout-service"
        original_manifest = manifest(original_demo)
        for relative in ("traceforge", "examples/checkout-service", "web/dist"):
            shutil.copytree(ROOT / relative, source / relative,
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"))
        port = choose_port()
        base_url = f"http://127.0.0.1:{port}"
        env = {key: value for key, value in os.environ.items()
               if not key.upper().startswith("TRACEFORGE_")
               and key.upper() not in {"PYTHONPATH", "PYTHONHOME", "PYTHONSAFEPATH"}}
        env.update({
            "TRACEFORGE_DATA_DIR": str(temporary_root / "data"),
            "TRACEFORGE_DEMO_ONLY": "1",
            "TRACEFORGE_TEST_TIMEOUT": "25",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONNOUSERSITE": "1",
            "TMPDIR": str(temporary_root), "TEMP": str(temporary_root), "TMP": str(temporary_root),
        })
        opener = build_opener(ProxyHandler({}), NoRedirect())
        log_path = temporary_root / "server.log"
        with log_path.open("w", encoding="utf-8") as log:
            process = subprocess.Popen(
                [sys.executable, "-B", "-X", "utf8", "-m", "traceforge", "serve",
                 "--host", "127.0.0.1", "--port", str(port)],
                cwd=source,
                env=env,
                stdout=log,
                stderr=log,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                start_new_session=os.name != "nt",
            )
            try:
                wait_for_health(process, base_url, opener, log_path)
                assets = verify_frontend(base_url, opener)
                trace_comparison = verify_trace_comparison(base_url, opener)
                replay = verify_replay(process, opener, base_url, source)
                require(original_manifest == manifest(original_demo), "Smoke changed the checkout's source fixture")
            finally:
                stop(process)
        print(json.dumps({
            "status": "passed",
            "checks": ["api_health", "built_frontend_html", "referenced_frontend_assets", "otlp_import",
                       "trace_comparison", "retrieved_citations", "digest_bound_approval", "snapshot_regression",
                       "unchanged_source", "persisted_audit", "replay_report"],
            "assets": assets,
            "trace_comparison": trace_comparison,
            "replay": replay,
            "model_run": False,
            "docker_verification": False,
        }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
