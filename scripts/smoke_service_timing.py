"""Check service timing against the repository's instrumented HTTP example."""

from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples" / "service_calls" / "run.py"


def request(base_url: str, path: str, *, method: str = "GET", body: object | None = None):
    encoded = json.dumps(body).encode("utf-8") if body is not None else None
    req = Request(base_url + path, data=encoded, method=method,
                  headers={"Content-Type": "application/json"} if encoded is not None else {})
    with urlopen(req, timeout=5) as response:
        return response.status, response.read()


def get_json(base_url: str, path: str) -> tuple[int, dict]:
    status, body = request(base_url, path)
    return status, json.loads(body)


def choose_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def source_trace_spans(payload: dict) -> dict[str, list[dict]]:
    traces: dict[str, list[dict]] = {}
    for resource in payload["resourceSpans"]:
        service = next(
            item["value"].get("stringValue")
            for item in resource["resource"]["attributes"]
            if item["key"] == "service.name"
        )
        for scope in resource["scopeSpans"]:
            for span in scope["spans"]:
                traces.setdefault(span["traceId"], []).append({
                    "span_id": span["spanId"],
                    "service": service,
                    "name": span["name"],
                    "duration_ns": int(span["endTimeUnixNano"]) - int(span["startTimeUnixNano"]),
                })
    return traces


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, help="write successful smoke evidence as JSON")
    args = parser.parse_args()

    example = subprocess.run(
        [sys.executable, str(EXAMPLE)], cwd=ROOT, check=True, capture_output=True, text=True, encoding="utf-8",
    )
    payload = json.loads(example.stdout)
    source_traces = source_trace_spans(payload)
    expected_span_count = sum(map(len, source_traces.values()))
    if len(source_traces) != 2 or expected_span_count != 6:
        raise AssertionError(f"example shape changed: {len(source_traces)} traces, {expected_span_count} spans")

    port = choose_port()
    base_url = f"http://127.0.0.1:{port}"
    with tempfile.TemporaryDirectory(prefix=".traceforge-service-timing-") as raw_data_dir:
        env = os.environ.copy()
        for name in ("TRACEFORGE_API_KEY", "TRACEFORGE_API_TOKEN", "TRACEFORGE_BASE_URL", "TRACEFORGE_MODEL"):
            env.pop(name, None)
        env.update({
            "TRACEFORGE_DATA_DIR": raw_data_dir,
            "TRACEFORGE_ALLOWED_ROOTS": "[]",
            "TRACEFORGE_DEMO_ONLY": "1",
            "TRACEFORGE_API_KEY": "",
            "TRACEFORGE_API_TOKEN": "",
        })
        process = subprocess.Popen(
            [sys.executable, "-m", "traceforge", "serve", "--host", "127.0.0.1", "--port", str(port)],
            cwd=ROOT,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            deadline = time.monotonic() + 25
            while True:
                if process.poll() is not None:
                    raise RuntimeError(f"TraceForge service exited during startup ({process.returncode})")
                try:
                    health_status, health = get_json(base_url, "/api/health")
                    if health_status == 200 and health.get("status") == "ok":
                        break
                except (OSError, URLError, TimeoutError, json.JSONDecodeError):
                    pass
                if time.monotonic() >= deadline:
                    raise RuntimeError("TraceForge service did not become healthy within 25 seconds")
                time.sleep(0.2)

            import_status, imported_bytes = request(base_url, "/api/traces/import", method="POST", body=payload)
            imported = json.loads(imported_bytes)
            assert import_status == 201 and imported["accepted"] == expected_span_count, imported
            assert imported["rejected"] == 0, imported

            trace_id = min(source_traces)
            expected_by_service: dict[str, dict[str, int]] = {}
            for span in source_traces[trace_id]:
                totals = expected_by_service.setdefault(span["service"], {"calls": 0, "total_duration_ns": 0})
                totals["calls"] += 1
                totals["total_duration_ns"] += span["duration_ns"]
            expected_services = [
                {
                    "service": service,
                    **totals,
                    "average_duration_ns": totals["total_duration_ns"] / totals["calls"],
                }
                for service, totals in expected_by_service.items()
            ]
            expected_services.sort(key=lambda item: (-item["total_duration_ns"], item["service"]))

            timing_status, timing = get_json(base_url, f"/api/traces/{trace_id}/service-timing")
            assert timing_status == 200 and timing["services"] == expected_services, timing
            selected_service = timing["services"][0]["service"]
            filtered_status, filtered = get_json(
                base_url,
                f"/api/traces/{trace_id}/service-timing?" + urlencode({"service": selected_service}),
            )
            expected_ids = {span["span_id"] for span in source_traces[trace_id]
                            if span["service"] == selected_service}
            actual_ids = {span["span_id"] for span in filtered["requests"]}
            assert filtered_status == 200 and filtered["selected_service"] == selected_service, filtered
            assert actual_ids == expected_ids and len(filtered["requests"]) == len(expected_ids), filtered

            detail_status, detail = get_json(base_url, f"/api/traces/{trace_id}")
            detail_ids = {span["span_id"] for span in detail["spans"]}
            assert detail_status == 200 and expected_ids <= detail_ids, detail
            report = {
                "status": "passed",
                "verified_at_utc": datetime.now(UTC).isoformat(),
                "example": "examples/service_calls/run.py",
                "application": {"health_status": health_status, "import_status": import_status,
                                "accepted_spans": imported["accepted"], "rejected_spans": imported["rejected"]},
                "trace_id": trace_id,
                "services": timing["services"],
                "selected_service": selected_service,
                "selected_requests": [
                    {"span_id": span["span_id"], "service": span["service"], "name": span["name"]}
                    for span in filtered["requests"]
                ],
                "trace_detail_span_count": len(detail["spans"]),
            }
            if args.report:
                args.report.parent.mkdir(parents=True, exist_ok=True)
                args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(json.dumps(report, ensure_ascii=False, indent=2))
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
