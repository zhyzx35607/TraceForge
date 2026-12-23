"""启动真实应用，验证本地 HTTP 示例的服务关系、时间筛选与链路详情。"""

from __future__ import annotations

import argparse
import json
import math
import os
import subprocess
import sys
import tempfile
import time
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from smoke_service_timing import EXAMPLE, ROOT, choose_port


def request(base_url: str, path: str, payload: dict | None = None, token: str = "") -> tuple[int, dict]:
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = json.dumps(payload).encode() if payload is not None else None
    with urlopen(Request(base_url + path, data=data, headers=headers), timeout=5) as response:
        return response.status, json.load(response)


def verify(base_url: str, token: str) -> dict:
    example = subprocess.run(
        [sys.executable, str(EXAMPLE), "--service-map"], cwd=ROOT, check=True, capture_output=True, text=True, encoding="utf-8",
    )
    payload = json.loads(example.stdout)
    calls = defaultdict(list)
    expected_span_ids = defaultdict(set)
    for resource in payload["resourceSpans"]:
        service = next(item["value"]["stringValue"] for item in resource["resource"]["attributes"]
                       if item["key"] == "service.name")
        for scope in resource["scopeSpans"]:
            for span in scope["spans"]:
                expected_span_ids[span["traceId"]].add(span["spanId"])
                if span["kind"] == 3:
                    target = next(item["value"]["stringValue"] for item in span["attributes"]
                                  if item["key"] == "peer.service")
                    calls[service, target].append(span)
    assert len(calls) >= 2, "示例应包含多条服务关系"
    status, imported = request(base_url, "/api/traces/import", payload, token)
    assert status == 201 and imported["accepted"] == sum(map(len, expected_span_ids.values())), imported
    assert imported["rejected"] == 0, imported
    starts = [int(span["startTimeUnixNano"]) for spans in calls.values() for span in spans]
    window = {"after": (min(starts) - 1_000_000) / 1e9, "before": (max(starts) + 1_000_000) / 1e9}
    query = "?" + urlencode(window)
    _, graph = request(base_url, "/api/service-map" + query, token=token)
    verified_edges = []
    for (source, target), spans in calls.items():
        edge = next(edge for edge in graph["edges"] if (edge["source"], edge["target"]) == (source, target))
        durations = [(int(span["endTimeUnixNano"]) - int(span["startTimeUnixNano"])) / 1e6 for span in spans]
        expected_errors = sum(span["status"]["code"] == 2 for span in spans)
        assert edge["calls"] == len(spans) and edge["errors"] == expected_errors, edge
        assert math.isclose(edge["error_rate"], edge["errors"] / edge["calls"]), edge
        assert edge["client_duration_ms"]["total"] == sum(durations), edge
        assert edge["client_duration_ms"]["average"] == sum(durations) / len(durations), edge
        _, details = request(base_url, f"/api/service-map/edges/{edge['id']}" + query, token=token)
        trace_ids = {span["traceId"] for span in spans}
        assert set(details["trace_ids"]) == trace_ids, details
        assert {call["client_span_id"] for call in details["calls"]} == {span["spanId"] for span in spans}, details
        for trace_id in details["trace_ids"]:
            _, trace = request(base_url, f"/api/traces/{trace_id}", token=token)
            assert {span["span_id"] for span in trace["spans"]} == expected_span_ids[trace_id], trace
            _, timing = request(base_url, f"/api/traces/{trace_id}/service-timing", token=token)
            assert {source, target} <= {service["service"] for service in timing["services"]}, timing
        verified_edges.append({"source": source, "target": target, "calls": edge["calls"],
                               "errors": edge["errors"], "duration_ms": edge["client_duration_ms"],
                               "trace_ids": details["trace_ids"]})

    billing = next(edge for edge in verified_edges if edge["target"] == "billing")
    catalog = next(edge for edge in verified_edges if edge["target"] == "catalog")
    assert billing["calls"] > catalog["calls"], verified_edges
    assert catalog["duration_ms"]["total"] > billing["duration_ms"]["total"], verified_edges
    assert catalog["duration_ms"]["average"] > billing["duration_ms"]["average"], verified_edges

    def verify_filtered_graph(filters: dict[str, str], expected: dict[tuple[str, str], list[dict]]) -> dict:
        filtered_query = "?" + urlencode({**window, **filters})
        _, filtered_graph = request(base_url, "/api/service-map" + filtered_query, token=token)
        actual = {(edge["source"], edge["target"]): edge for edge in filtered_graph["edges"]}
        assert set(actual) == set(expected), {"filters": filters, "edges": list(actual)}
        selected = {}
        for relation, expected_spans in expected.items():
            edge = actual[relation]
            expected_trace_ids = {span["traceId"] for span in expected_spans}
            expected_errors = sum(span["status"]["code"] == 2 for span in expected_spans)
            assert edge["calls"] == len(expected_spans) and edge["errors"] == expected_errors, edge
            assert math.isclose(edge["error_rate"], edge["errors"] / edge["calls"]), edge
            _, details = request(base_url, f"/api/service-map/edges/{edge['id']}" + filtered_query, token=token)
            assert set(details["trace_ids"]) == expected_trace_ids, details
            assert {call["client_span_id"] for call in details["calls"]} == {
                span["spanId"] for span in expected_spans
            }, details
            selected[f"{relation[0]}->{relation[1]}"] = {
                "calls": edge["calls"], "trace_ids": details["trace_ids"]}
        return selected

    service_filter = "catalog"
    service_calls = {relation: spans for relation, spans in calls.items()
                     if service_filter in relation[0:2]}
    assert service_calls, "真实链路应包含 catalog 服务调用"
    service_filtered = verify_filtered_graph({"service": service_filter}, service_calls)

    status_filter = 500

    def http_status(span: dict) -> int | None:
        for attribute in span["attributes"]:
            if attribute.get("key") not in {"http.status_code", "http.response.status_code"}:
                continue
            value = attribute.get("value", {})
            raw = value.get("intValue", value.get("stringValue"))
            try:
                return int(raw)
            except (TypeError, ValueError):
                return None
        return None

    status_calls = {relation: [span for span in spans if http_status(span) == status_filter]
                    for relation, spans in calls.items()}
    status_calls = {relation: spans for relation, spans in status_calls.items() if spans}
    assert status_calls, "真实链路应包含 HTTP 500 调用"
    status_filtered = verify_filtered_graph({"status_code": str(status_filter)}, status_calls)

    combined_calls = {relation: spans for relation, spans in status_calls.items()
                      if "billing" in relation[0:2]}
    combined_filtered = verify_filtered_graph(
        {"service": "billing", "status_code": str(status_filter)}, combined_calls)

    source, target = max(calls, key=lambda pair: len(calls[pair]))
    spans = sorted(calls[source, target], key=lambda span: int(span["startTimeUnixNano"]))
    assert len(spans) >= 2, "示例应包含可按时间筛选的重复调用"
    first, second = (int(span["startTimeUnixNano"]) for span in spans[:2])
    filtered_query = "?" + urlencode({"after": (first - 1_000_000) / 1e9, "before": (first + second) / 2e9})
    _, filtered = request(base_url, "/api/service-map" + filtered_query, token=token)
    edge = next(edge for edge in filtered["edges"] if (edge["source"], edge["target"]) == (source, target))
    assert edge["calls"] == 1, filtered
    _, details = request(base_url, f"/api/service-map/edges/{edge['id']}" + filtered_query, token=token)
    assert details["trace_ids"] == [spans[0]["traceId"]] and len(details["calls"]) == 1, details
    return {"status": "passed", "verified_at_utc": datetime.now(UTC).isoformat(),
            "example": "examples/service_calls/run.py --service-map", "accepted_spans": imported["accepted"],
            "edges": verified_edges,
            "service_filter": {"service": service_filter, "edges": service_filtered},
            "status_code_filter": {"status_code": status_filter, "edges": status_filtered},
            "combined_filter": {"service": "billing", "status_code": status_filter,
                                "edges": combined_filtered},
            "filtered_relation": {"source": source, "target": target, "calls": 1,
                                  "trace_ids": details["trace_ids"]},
            "trace_details_checked": len(expected_span_ids)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", help="使用已启动的本地应用，省略时自动启动并清理临时应用")
    parser.add_argument("--report", type=Path, help="保存验证通过的 JSON 证据")
    args = parser.parse_args()
    process = None
    with tempfile.TemporaryDirectory(prefix=".service-map-smoke-", dir=ROOT) as data_dir:
        base_url = args.base_url.rstrip("/") if args.base_url else f"http://127.0.0.1:{choose_port()}"
        token = os.environ.get("TRACEFORGE_API_TOKEN", "") if args.base_url else ""
        try:
            if not args.base_url:
                env = {**os.environ, "TRACEFORGE_DATA_DIR": data_dir, "TRACEFORGE_ALLOWED_ROOTS": "[]",
                       "TRACEFORGE_DEMO_ONLY": "1", "TRACEFORGE_API_KEY": "", "TRACEFORGE_API_TOKEN": ""}
                process = subprocess.Popen(
                    [sys.executable, "-m", "traceforge", "serve", "--host", "127.0.0.1", "--port", base_url.rsplit(":", 1)[1]],
                    cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
            deadline = time.monotonic() + 25
            while True:
                if process is not None and process.poll() is not None:
                    raise RuntimeError(f"应用启动退出，退出码 {process.returncode}")
                try:
                    _, health = request(base_url, "/api/health", token=token)
                    if health["status"] == "ok":
                        break
                except (OSError, URLError, TimeoutError, json.JSONDecodeError):
                    pass
                if time.monotonic() >= deadline:
                    raise RuntimeError("应用在 25 秒内未就绪")
                time.sleep(0.2)
            report = verify(base_url, token)
            if args.report:
                args.report.parent.mkdir(parents=True, exist_ok=True)
                args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(json.dumps(report, ensure_ascii=False, indent=2))
        finally:
            if process is not None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
