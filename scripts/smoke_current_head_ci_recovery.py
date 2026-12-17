"""Exercise span bookmarks and request replay against the current CLI server."""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import closing
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
BOOKMARK_FIXTURE = ROOT / "examples" / "traces" / "slow-fast-db-comparison.json"
REPRO_FIXTURE = ROOT / "examples" / "traces" / "repro-case-demo.json"
BOOKMARK_TRACE_ID = "b" * 32
BOOKMARK_SPAN_ID = "2121212121212121"
REPRO_TRACE_ID = "e" * 32
REPRO_SPAN_ID = "a" * 16


class _ReplayHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.observed_path = self.path
        body = '{"replayed":true,"message":"回放成功"}'.encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


def request(base_url: str, path: str, *, method: str = "GET", body: object | None = None):
    encoded = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = Request(base_url + path, data=encoded, method=method,
                  headers={"Content-Type": "application/json"} if encoded is not None else {})
    try:
        with urlopen(req, timeout=5) as response:
            return response.status, response.read()
    except HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {error.code} for {method} {path}: {detail}") from error


def get_json(base_url: str, path: str) -> tuple[int, dict]:
    status, body = request(base_url, path)
    return status, json.loads(body)


def choose_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def require(condition: bool, detail: str) -> None:
    if not condition:
        raise RuntimeError(detail)


def curl_argv(command: str, env: dict[str, str]) -> list[str]:
    """Convert generated POSIX quoting to argv for the platform's cURL executable."""
    executable = shutil.which("curl")
    require(executable is not None, "curl is required to replay the generated request")
    arguments = shlex.split(command, comments=True)
    require(bool(arguments) and arguments.pop(0) == "curl", "Generated replay is not a cURL command")
    return [executable, *(
        re.sub(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", lambda match: env[match.group(1)], argument)
        for argument in arguments
    )]


def tail(path: Path, limit: int = 4000) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")[-limit:]
    except OSError:
        return ""


def stop_process(process: subprocess.Popen[bytes], timeout: float = 5) -> None:
    try:
        if process.poll() is None:
            process.terminate()
    except ProcessLookupError:
        pass
    try:
        process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=timeout)


def main() -> int:
    port = choose_port()
    base_url = f"http://127.0.0.1:{port}"
    replay_server = HTTPServer(("127.0.0.1", 0), _ReplayHandler)
    replay_server.observed_path = None
    replay_thread = threading.Thread(target=replay_server.serve_forever, daemon=True)
    replay_thread.start()
    try:
        with tempfile.TemporaryDirectory(prefix="traceforge-ci-recovery-") as raw_data_dir:
            data_dir = Path(raw_data_dir)
            log_path = data_dir / "server.log"
            env = {key: value for key, value in os.environ.items()
                   if not key.startswith("TRACEFORGE_")}
            env.update({
                "TRACEFORGE_DATA_DIR": str(data_dir / "state"),
                "TRACEFORGE_ALLOWED_ROOTS": "[]",
                "TRACEFORGE_DEMO_ONLY": "1",
                "TRACEFORGE_API_KEY": "",
                "TRACEFORGE_API_TOKEN": "",
            })
            with log_path.open("wb") as log_file:
                process = subprocess.Popen(
                    [sys.executable, "-m", "traceforge", "serve", "--host", "127.0.0.1",
                     "--port", str(port)],
                    cwd=ROOT,
                    env=env,
                    stdout=log_file,
                    stderr=subprocess.STDOUT,
                )
                try:
                    deadline = time.monotonic() + 25
                    while True:
                        if process.poll() is not None:
                            raise RuntimeError(
                                f"TraceForge exited during startup ({process.returncode}):\n{tail(log_path)}"
                            )
                        try:
                            health_status, health = get_json(base_url, "/api/health")
                            if health_status == 200 and health.get("status") == "ok":
                                break
                        except (OSError, URLError, TimeoutError, json.JSONDecodeError):
                            pass
                        if time.monotonic() >= deadline:
                            raise RuntimeError(
                                f"TraceForge did not become healthy within 25 seconds:\n{tail(log_path)}"
                            )
                        time.sleep(0.2)

                    bookmark_import = json.loads(BOOKMARK_FIXTURE.read_text(encoding="utf-8"))
                    import_status, import_bytes = request(
                        base_url, "/api/traces/import", method="POST", body=bookmark_import
                    )
                    imported = json.loads(import_bytes)
                    require(import_status == 201, f"Bookmark fixture import returned HTTP {import_status}")
                    require(imported.get("accepted", 0) > 0 and imported.get("rejected") == 0,
                            f"Bookmark fixture import was incomplete: {imported}")

                    annotation = {
                        "bookmarked": True,
                        "labels": ["database"],
                        "note": "CI recovery smoke 检查数据库查询耗时",
                        "severity": "high",
                    }
                    annotation_status, annotation_bytes = request(
                        base_url,
                        f"/api/traces/{BOOKMARK_TRACE_ID}/spans/{BOOKMARK_SPAN_ID}/annotation",
                        method="PUT",
                        body=annotation,
                    )
                    annotation_result = json.loads(annotation_bytes)
                    require(annotation_status == 200 and annotation_result.get("bookmarked") is True,
                            f"Could not bookmark the fixture span: {annotation_result}")

                    bookmark_status, bookmarks = get_json(base_url, "/api/span-bookmarks")
                    require(bookmark_status == 200, "Bookmark list did not return HTTP 200")
                    matching_bookmarks = [item for item in bookmarks.get("bookmarks", [])
                                           if item.get("trace_id") == BOOKMARK_TRACE_ID
                                           and item.get("span_id") == BOOKMARK_SPAN_ID]
                    require(len(matching_bookmarks) == 1, f"Expected exactly one saved bookmark: {bookmarks}")
                    saved_bookmark = matching_bookmarks[0]
                    require(saved_bookmark.get("duration_ms") == 70
                            and saved_bookmark.get("service") == "订单数据库"
                            and saved_bookmark.get("name") == "查询订单"
                            and saved_bookmark.get("note") == annotation["note"]
                            and saved_bookmark.get("severity") == "high",
                            f"Saved bookmark fields did not match the fixture: {saved_bookmark}")

                    filtered_status, filtered = get_json(
                        base_url, "/api/span-bookmarks?service=%E8%AE%A2%E5%8D%95%E6%95%B0%E6%8D%AE%E5%BA%93"
                    )
                    require(filtered_status == 200 and any(
                        item.get("trace_id") == BOOKMARK_TRACE_ID and item.get("span_id") == BOOKMARK_SPAN_ID
                        for item in filtered.get("bookmarks", [])
                    ), f"Service-filtered bookmark list omitted the saved span: {filtered}")

                    repro_import = json.loads(REPRO_FIXTURE.read_text(encoding="utf-8"))
                    replay_span = repro_import["resourceSpans"][0]["scopeSpans"][0]["spans"][0]
                    replay_url = f"http://127.0.0.1:{replay_server.server_port}/api/health?source=trace_fixture"
                    next(attribute for attribute in replay_span["attributes"]
                         if attribute["key"] == "url.full")["value"]["stringValue"] = replay_url
                    repro_status, repro_bytes = request(
                        base_url, "/api/traces/import", method="POST", body=repro_import
                    )
                    repro_imported = json.loads(repro_bytes)
                    require(repro_status == 201, f"Repro fixture import returned HTTP {repro_status}")
                    require(repro_imported.get("accepted", 0) > 0 and repro_imported.get("rejected") == 0,
                            f"Repro fixture import was incomplete: {repro_imported}")

                    case_status, case_bytes = request(
                        base_url,
                        f"/api/traces/{REPRO_TRACE_ID}/spans/{REPRO_SPAN_ID}/repro-case",
                        method="POST",
                    )
                    case = json.loads(case_bytes)
                    require(case_status == 200, f"Repro case returned HTTP {case_status}")
                    require((case.get("method"), case.get("expected_status"), case.get("request_duration_ms"))
                            == ("GET", 200, 12), f"Repro case did not match the known fixture: {case}")
                    require(case.get("query") == [{"name": "source", "value": "trace_fixture"}],
                            f"Repro case query did not match the fixture: {case.get('query')}")
                    curl_command = case.get("formats", {}).get("curl", "")
                    require("curl --request GET" in curl_command
                            and f"http://127.0.0.1:{replay_server.server_port}/api/health" in curl_command,
                            f"Generated cURL did not match the fixture request: {curl_command}")
                    replay_env = {**os.environ, "TRACEFORGE_REPLAY_SMOKE": "1"}
                    replay = subprocess.run(
                        curl_argv(curl_command, replay_env), check=False, capture_output=True, text=True,
                        encoding="utf-8", env=replay_env, timeout=10,
                    )
                    require(replay.returncode == 0,
                            f"Generated cURL failed ({replay.returncode}): {replay.stderr}")
                    require("HTTP 200" in replay.stdout,
                            f"Generated cURL did not report HTTP 200: {replay.stdout}")
                    require("回放成功" in replay.stdout,
                            f"Generated cURL did not preserve the UTF-8 response: {replay.stdout}")
                    require(replay_server.observed_path == "/api/health?source=trace_fixture",
                            f"Replay target received an unexpected request: {replay_server.observed_path}")

                    db_uri = (data_dir / "state" / "traceforge.db").as_uri() + "?mode=ro"
                    with closing(sqlite3.connect(db_uri, uri=True)) as db:
                        import_audits = db.execute(
                            "SELECT id,kind,accepted,rejected FROM trace_imports"
                        ).fetchall()
                        annotation_audits = db.execute(
                            "SELECT payload FROM investigation_events "
                            "WHERE object_type='span' AND object_id=? AND kind='span.annotation.updated'",
                            (f"{BOOKMARK_TRACE_ID}/{BOOKMARK_SPAN_ID}",),
                        ).fetchall()
                    expected_import_audits = {
                        result["import_id"]: ("trace.imported", result["accepted"], result["rejected"])
                        for result in (imported, repro_imported)
                    }
                    require({row[0]: row[1:] for row in import_audits} == expected_import_audits,
                            "Fixture imports did not persist their matching audit summaries")
                    require(len(annotation_audits) == 1
                            and json.loads(annotation_audits[0][0]).get("after") == annotation,
                            "Bookmark update did not persist its matching UTF-8 annotation audit event")

                    report = {
                        "status": "passed",
                        "mode": "local-fixture-smoke",
                        "verified_at_utc": datetime.now(UTC).isoformat(),
                        "application": {
                            "health_status": health_status,
                            "provider_configured": health["provider"]["configured"],
                        },
                        "bookmark": {
                            "fixture": str(BOOKMARK_FIXTURE.relative_to(ROOT)),
                            "trace_id": BOOKMARK_TRACE_ID,
                            "span_id": BOOKMARK_SPAN_ID,
                            "service": saved_bookmark["service"],
                            "duration_ms": saved_bookmark["duration_ms"],
                            "utf8_roundtrip_verified": True,
                            "service_filter_verified": True,
                            "audit_event_verified": True,
                        },
                        "request_replay": {
                            "fixture": str(REPRO_FIXTURE.relative_to(ROOT)),
                            "trace_id": REPRO_TRACE_ID,
                            "span_id": REPRO_SPAN_ID,
                            "method": case["method"],
                            "expected_status": case["expected_status"],
                            "request_duration_ms": case["request_duration_ms"],
                            "generated_curl_verified": True,
                            "executed": True,
                            "http_status": 200,
                            "utf8_response_verified": True,
                        },
                        "import_audits_verified": len(import_audits),
                    }
                    print(json.dumps(report, ensure_ascii=True, indent=2))
                finally:
                    stop_process(process)
    finally:
        replay_server.shutdown()
        replay_server.server_close()
        replay_thread.join(timeout=2)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, RuntimeError, URLError, TimeoutError, subprocess.TimeoutExpired,
            json.JSONDecodeError) as error:
        print(f"CI recovery smoke failed: {error}", file=sys.stderr)
        raise SystemExit(1) from error
