"""验证导入的 OTLP 链路在服务重启后仍可搜索和查看。"""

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
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
TRACE_ID = "11111111111111111111111111111111"
ROOT_SPAN_ID = "1111111111111111"
CHILD_SPAN_ID = "2222222222222222"
SERVICE_NAME = "ci recovery 订单服务"
ROOT_START_NS = 1_798_761_600_000_000_000
ROOT_END_NS = ROOT_START_NS + 12_000_000
CHILD_START_NS = ROOT_START_NS + 2_000_000
CHILD_END_NS = ROOT_START_NS + 8_000_000


def otlp_fixture() -> dict:
    return {
        "resourceSpans": [{
            "resource": {
                "attributes": [{"key": "service.name", "value": {"stringValue": SERVICE_NAME}}],
            },
            "scopeSpans": [{
                "scope": {"name": "traceforge.ci.recovery", "version": "1.0"},
                "spans": [
                    {
                        "traceId": TRACE_ID,
                        "spanId": ROOT_SPAN_ID,
                        "name": "提交订单 / recovery fixture",
                        "kind": 2,
                        "startTimeUnixNano": str(ROOT_START_NS),
                        "endTimeUnixNano": str(ROOT_END_NS),
                        "attributes": [
                            {"key": "http.method", "value": {"stringValue": "POST"}},
                            {"key": "http.route", "value": {"stringValue": "/api/orders"}},
                            {"key": "http.response.status_code", "value": {"intValue": 201}},
                        ],
                    },
                    {
                        "traceId": TRACE_ID,
                        "spanId": CHILD_SPAN_ID,
                        "parentSpanId": ROOT_SPAN_ID,
                        "name": "load 库存",
                        "kind": 3,
                        "startTimeUnixNano": str(CHILD_START_NS),
                        "endTimeUnixNano": str(CHILD_END_NS),
                        "attributes": [
                            {"key": "peer.service", "value": {"stringValue": "inventory"}},
                        ],
                    },
                ],
            }],
        }],
    }


def request(base_url: str, path: str, *, method: str = "GET", body: object | bytes | None = None):
    if isinstance(body, bytes):
        encoded = body
    else:
        encoded = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = Request(
        base_url + path,
        data=encoded,
        method=method,
        headers={"Content-Type": "application/json"} if encoded is not None else {},
    )
    with urlopen(req, timeout=5) as response:
        return response.status, response.read()


def get_json(base_url: str, path: str) -> tuple[int, dict]:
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


def stop_service(process: subprocess.Popen) -> None:
    if process.poll() is None:
        process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def wait_for_service(process: subprocess.Popen, base_url: str) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"TraceForge 服务启动失败，退出码为 {process.returncode}")
        try:
            status, health = get_json(base_url, "/api/health")
            if status == 200 and health.get("status") == "ok":
                return
        except (OSError, URLError, TimeoutError, json.JSONDecodeError):
            pass
        time.sleep(0.2)
    raise RuntimeError("TraceForge 服务未能在 30 秒内就绪")


def assert_search_and_detail(base_url: str) -> tuple[dict, dict]:
    search_status, search = get_json(
        base_url,
        "/api/traces/search?" + urlencode({"search": TRACE_ID}),
    )
    assert search_status == 200, search
    assert search["total"] == 1, search
    assert len(search["traces"]) == 1, search
    trace = search["traces"][0]
    assert trace["trace_id"] == TRACE_ID, trace
    assert trace["span_count"] == 2, trace
    assert trace["services"] == [SERVICE_NAME], trace

    detail_status, detail = get_json(base_url, f"/api/traces/{TRACE_ID}")
    assert detail_status == 200, detail
    assert detail["trace_id"] == TRACE_ID, detail
    spans = detail["spans"]
    assert [span["span_id"] for span in spans] == [ROOT_SPAN_ID, CHILD_SPAN_ID], spans

    root, child = spans
    assert {
        "trace_id": root["trace_id"],
        "span_id": root["span_id"],
        "parent_span_id": root["parent_span_id"],
        "service": root["service"],
        "name": root["name"],
        "kind": root["kind"],
        "start_time_unix_nano": root["start_time_unix_nano"],
        "end_time_unix_nano": root["end_time_unix_nano"],
        "http_route": root["http_route"],
        "http_method": root["http_method"],
        "http_status_code": root["http_status_code"],
    } == {
        "trace_id": TRACE_ID,
        "span_id": ROOT_SPAN_ID,
        "parent_span_id": None,
        "service": SERVICE_NAME,
        "name": "提交订单 / recovery fixture",
        "kind": 2,
        "start_time_unix_nano": ROOT_START_NS,
        "end_time_unix_nano": ROOT_END_NS,
        "http_route": "/api/orders",
        "http_method": "POST",
        "http_status_code": 201,
    }, root
    assert {
        "trace_id": child["trace_id"],
        "span_id": child["span_id"],
        "parent_span_id": child["parent_span_id"],
        "service": child["service"],
        "name": child["name"],
        "kind": child["kind"],
        "peer_service": child["peer_service"],
        "start_time_unix_nano": child["start_time_unix_nano"],
        "end_time_unix_nano": child["end_time_unix_nano"],
    } == {
        "trace_id": TRACE_ID,
        "span_id": CHILD_SPAN_ID,
        "parent_span_id": ROOT_SPAN_ID,
        "service": SERVICE_NAME,
        "name": "load 库存",
        "kind": 3,
        "peer_service": "inventory",
        "start_time_unix_nano": CHILD_START_NS,
        "end_time_unix_nano": CHILD_END_NS,
    }, child

    waterfall = detail["waterfall"]
    assert waterfall["trace_id"] == TRACE_ID, waterfall
    assert waterfall["duration_ns"] == ROOT_END_NS - ROOT_START_NS, waterfall
    assert [row["span_id"] for row in waterfall["rows"]] == [ROOT_SPAN_ID, CHILD_SPAN_ID], waterfall
    assert waterfall["rows"][0]["depth"] == 0, waterfall
    assert waterfall["rows"][1]["depth"] == 1, waterfall
    return search, detail


def main() -> int:
    port = choose_port()
    base_url = f"http://127.0.0.1:{port}"
    fixture = otlp_fixture()
    with tempfile.TemporaryDirectory(prefix="TraceForge 恢复冒烟 ") as data_dir:
        fixture_path = Path(data_dir) / "OTLP 订单链路 fixture.json"
        fixture_path.write_text(json.dumps(fixture, ensure_ascii=False), encoding="utf-8")
        fixture_bytes = fixture_path.read_bytes()
        process = start_service(data_dir, port)
        try:
            wait_for_service(process, base_url)
            import_status, import_body = request(
                base_url, "/api/traces/import", method="POST", body=fixture_bytes,
            )
            imported = json.loads(import_body)
            assert import_status == 201, imported
            assert imported["accepted"] == 2 and imported["rejected"] == 0, imported
            assert imported["summary"]["accepted"] == 2, imported
            assert imported["import_id"], imported
            search, _ = assert_search_and_detail(base_url)
        finally:
            stop_service(process)

        process = start_service(data_dir, port)
        try:
            wait_for_service(process, base_url)
            persisted_search, persisted_detail = assert_search_and_detail(base_url)
        finally:
            stop_service(process)

    report = {
        "状态": "通过",
        "验证": "通过真实 CLI 启动和 HTTP 请求导入合成 OTLP 链路，并在服务重启后再次验证列表与详情",
        "导入跨度数": imported["accepted"],
        "导入后搜索结果数": search["total"],
        "重启后搜索结果数": persisted_search["total"],
        "重启后详情跨度数": len(persisted_detail["spans"]),
        "重启后瀑布图行数": len(persisted_detail["waterfall"]["rows"]),
    }
    print(json.dumps(report, ensure_ascii=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
