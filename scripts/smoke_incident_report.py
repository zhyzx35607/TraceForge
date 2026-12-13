"""启动真实应用，导入示例链路并核对请求详情中的故障报告导出。"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "examples" / "traces" / "investigation-sample.json"


def request(base_url: str, path: str, *, body: object | None = None) -> tuple[int, bytes, dict[str, str]]:
    encoded = json.dumps(body).encode("utf-8") if body is not None else None
    request = Request(base_url + path, data=encoded,
                      headers={"Content-Type": "application/json"} if encoded is not None else {})
    with urlopen(request, timeout=5) as response:
        return response.status, response.read(), dict(response.headers.items())


def main() -> int:
    payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
    trace_id = payload["resourceSpans"][0]["scopeSpans"][0]["spans"][0]["traceId"]
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    base_url = f"http://127.0.0.1:{port}"
    process = None

    with tempfile.TemporaryDirectory(prefix=".incident-report-smoke-", dir=ROOT) as raw_data_dir:
        env = {**os.environ, "TRACEFORGE_DATA_DIR": raw_data_dir, "TRACEFORGE_ALLOWED_ROOTS": "[]",
               "TRACEFORGE_DEMO_ONLY": "1", "TRACEFORGE_API_KEY": "", "TRACEFORGE_API_TOKEN": ""}
        process = subprocess.Popen(
            [sys.executable, "-m", "traceforge", "serve", "--host", "127.0.0.1", "--port", str(port)],
            cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        try:
            deadline = time.monotonic() + 25
            while True:
                if process.poll() is not None:
                    raise RuntimeError(f"应用启动退出，退出码 {process.returncode}")
                try:
                    status, body, _ = request(base_url, "/api/health")
                    if status == 200 and json.loads(body)["status"] == "ok":
                        break
                except (OSError, URLError, TimeoutError, json.JSONDecodeError):
                    pass
                if time.monotonic() >= deadline:
                    raise RuntimeError("应用在 25 秒内未就绪")
                time.sleep(0.2)

            status, body, _ = request(base_url, "/api/traces/import", body=payload)
            imported = json.loads(body)
            assert status == 201 and imported["accepted"] == 3 and imported["rejected"] == 0, imported

            status, body, _ = request(base_url, f"/api/traces/{trace_id}")
            detail = json.loads(body)
            assert status == 200 and len(detail["spans"]) == 3, detail

            status, body, _ = request(base_url, f"/api/traces/{trace_id}/incident-report?format=json")
            preview = json.loads(body)
            assert status == 200 and preview["trace_ids"] == [trace_id], preview
            assert preview["span_count"] == 3 and preview["error_count"] == 2, preview
            timeline = preview["timeline"]
            root = next(span for span in timeline if span["name"] == "POST /checkout")
            database = next(span for span in [*timeline, *timeline[0]["children"]]
                            if span["name"] == "SELECT orders")
            assert root["duration"] == "250.00 ms", root
            assert database["duration"] == "190.00 ms" and database["error"], database
            assert "database timeout" in database["error_messages"], database

            status, markdown_bytes, headers = request(
                base_url, f"/api/traces/{trace_id}/incident-report?format=markdown")
            normalized_headers = {name.casefold(): value for name, value in headers.items()}
            assert status == 200 and normalized_headers["content-type"].startswith("text/markdown"), headers
            assert "attachment;" in normalized_headers["content-disposition"], headers
            exported = Path(raw_data_dir) / normalized_headers["content-disposition"].split('filename="', 1)[1].rstrip('"')
            exported.write_bytes(markdown_bytes)
            markdown = exported.read_text(encoding="utf-8")
            for expected in (trace_id, "POST /checkout", "SELECT orders", "database timeout", "250.00 ms", "190.00 ms"):
                assert expected in markdown, expected

            print(json.dumps({"status": "passed", "trace_id": trace_id, "imported_spans": imported["accepted"],
                              "preview_errors": preview["error_count"], "entry_duration": root["duration"],
                              "failed_call": database["name"], "failed_call_duration": database["duration"],
                              "exported_file_read": exported.name, "markdown_bytes": len(markdown_bytes)},
                             ensure_ascii=False, indent=2))
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
