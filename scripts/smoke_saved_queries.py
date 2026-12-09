"""在本地 HTTP 服务中验证已保存链路查询的持久化与结果导出。"""

from __future__ import annotations

import csv
import json
import os
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from io import StringIO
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
    filters = {
        "service": "payments",
        "status": "error",
        "from": "2026-12-01T00:00:00Z",
        "until": "2026-12-05T00:00:00Z",
    }
    search_path = "/api/traces/search?" + urlencode({
        "service": filters["service"],
        "status": filters["status"],
        "after": 1796083200,
        "before": 1796428800,
    })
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

            save_status, saved_body = request(
                base_url, "/api/saved-queries", method="POST",
                body={"name": "支付服务错误链路", "filters": filters},
            )
            saved = json.loads(saved_body)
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

            apply_status, applied = get_json(base_url, f"/api/saved-queries/{query_id}/apply")
            applied_ids = {trace["trace_id"] for trace in applied["traces"]}
            assert apply_status == 200 and applied["total"] == 2 and applied_ids == EXPECTED_TRACE_IDS, applied

            export_status, export_body = request(base_url, f"/api/saved-queries/{query_id}/export")
            assert export_status == 200, export_body
            exported_rows = list(csv.DictReader(StringIO(export_body.decode("utf-8"))))
            exported_ids = {row["trace_id"] for row in exported_rows}
            assert exported_ids == EXPECTED_TRACE_IDS and len(exported_rows) == 2, exported_rows
            export_path = Path(data_dir) / "exported-traces.csv"
            export_path.write_bytes(export_body)
            assert export_path.read_bytes() == export_body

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
            assert table, "saved query audit table was not created"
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
            "export_format": "csv",
            "exported_trace_count": len(exported_rows),
            "audit_events": audit_events,
        }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
