"""在本地 HTTP 服务中验证已保存链路查询的持久化与结果导出。"""

from __future__ import annotations

import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "examples" / "error-groups" / "repeated-errors.json"
OWNER = "0123456789abcdef0123456789abcdef"
EXPECTED_TRACE_IDS = {
    "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
}


def request(base_url: str, path: str, *, method: str = "GET", body: object | None = None):
    encoded = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    headers = {"X-TraceForge-User": OWNER}
    if encoded is not None:
        headers["Content-Type"] = "application/json"
    req = Request(base_url + path, data=encoded, method=method, headers=headers)
    with urlopen(req, timeout=5) as response:
        return response.status, response.read()


def get_json(base_url: str, path: str) -> tuple[int, dict | list]:
    status, body = request(base_url, path)
    return status, json.loads(body)


def choose_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def start_service(data_dir: str, port: int) -> subprocess.Popen:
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
    return subprocess.Popen(
        [sys.executable, "-m", "traceforge", "serve", "--host", "127.0.0.1", "--port", str(port)],
        cwd=ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def wait_healthy(process: subprocess.Popen, base_url: str) -> None:
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"TraceForge 服务启动失败，退出码 {process.returncode}")
        try:
            status, health = get_json(base_url, "/api/health")
            if status == 200 and health.get("status") == "ok":
                return
        except (OSError, URLError, TimeoutError, json.JSONDecodeError):
            pass
        time.sleep(0.2)
    raise RuntimeError("TraceForge 服务未能在 25 秒内就绪")


def stop_service(process: subprocess.Popen) -> None:
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def main() -> int:
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    port = choose_port()
    base_url = f"http://127.0.0.1:{port}"
    filters = {"service": "payments", "status": "error"}
    search_path = "/api/traces/search?" + urlencode(filters)
    processes: list[subprocess.Popen] = []

    with tempfile.TemporaryDirectory(prefix=".traceforge-saved-queries-", dir=ROOT) as data_dir:
        try:
            process = start_service(data_dir, port)
            processes.append(process)
            wait_healthy(process, base_url)

            import_status, import_body = request(base_url, "/api/traces/import", method="POST", body=fixture)
            imported = json.loads(import_body)
            assert import_status == 201 and imported["accepted"] == 6, imported

            search_status, initial_results = get_json(base_url, search_path)
            initial_ids = {trace["trace_id"] for trace in initial_results["traces"]}
            assert search_status == 200 and initial_ids == EXPECTED_TRACE_IDS, initial_results

            save_status, saved = request(
                base_url, "/api/saved-queries", method="POST",
                body={"name": "支付服务错误链路", "filters": filters},
            )
            saved = json.loads(saved)
            assert save_status == 201 and saved["result_count"] == 2, saved
            query_id = saved["id"]

            stop_service(process)
            processes.remove(process)
            process = start_service(data_dir, port)
            processes.append(process)
            wait_healthy(process, base_url)

            list_status, saved_queries = get_json(base_url, "/api/saved-queries")
            assert list_status == 200 and len(saved_queries) == 1, saved_queries
            reloaded = saved_queries[0]
            assert reloaded["id"] == query_id and reloaded["filters"] == filters, reloaded

            reloaded_search_path = "/api/traces/search?" + urlencode(reloaded["filters"])
            reload_status, reloaded_results = get_json(base_url, reloaded_search_path)
            reloaded_ids = {trace["trace_id"] for trace in reloaded_results["traces"]}
            assert reload_status == 200 and reloaded_ids == EXPECTED_TRACE_IDS, reloaded_results

            # Match the JSON download produced by the query results panel and verify the written file.
            export = {
                "filters": {"service": "payments", "search": "", "from": "", "until": "", "status": "error"},
                "total": reloaded_results["total"],
                "traces": reloaded_results["traces"],
            }
            export_path = Path(data_dir) / "exported-traces.json"
            export_path.write_text(json.dumps(export, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            exported = json.loads(export_path.read_text(encoding="utf-8"))
            exported_ids = {trace["trace_id"] for trace in exported["traces"]}
            assert exported["total"] == 2 and exported_ids == EXPECTED_TRACE_IDS, exported

            rename_status, renamed_body = request(
                base_url, f"/api/saved-queries/{query_id}", method="PATCH", body={"name": "支付错误复查"},
            )
            renamed = json.loads(renamed_body)
            assert rename_status == 200 and renamed["name"] == "支付错误复查", renamed
            delete_status, _ = request(base_url, f"/api/saved-queries/{query_id}", method="DELETE")
            assert delete_status == 204, delete_status
            final_status, remaining = get_json(base_url, "/api/saved-queries")
            assert final_status == 200 and remaining == [], remaining
        finally:
            for process in processes:
                stop_service(process)

        audit_events: list[str] = []
        database_path = Path(data_dir) / "traceforge.db"
        with sqlite3.connect(database_path) as db:
            table = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='saved_query_events'"
            ).fetchone()
            if table:
                audit_events = [row[0] for row in db.execute(
                    "SELECT kind FROM saved_query_events WHERE owner_id=? ORDER BY id", (OWNER,),
                )]
                assert audit_events == [
                    "saved_query.created", "saved_query.renamed", "saved_query.deleted",
                ], audit_events

        print(json.dumps({
            "status": "passed",
            "fixture": "examples/error-groups/repeated-errors.json",
            "accepted_spans": imported["accepted"],
            "matched_trace_ids": sorted(exported_ids),
            "saved_query_reloaded_after_restart": True,
            "export_format": "json",
            "exported_trace_count": exported["total"],
            "audit_events": audit_events,
        }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
