"""Black-box installed-wheel smoke for generated trace viewing and reports."""
from __future__ import annotations

import argparse
import json
import os
import signal
import socket
import subprocess
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit
from urllib.request import ProxyHandler, Request, build_opener


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


class TraceViewSmoke:
    def __init__(self, python: Path, root: Path, timeout: float):
        self.python = python
        self.root = root
        self.cwd = root / "empty-cwd"
        self.cwd.mkdir()
        self.deadline = time.monotonic() + timeout
        self.env = {
            key: value for key, value in os.environ.items()
            if not key.upper().startswith("TRACEFORGE_") and key.upper() != "PYTHONPATH"
        }
        self.env.update(TMPDIR=str(root), TEMP=str(root), TMP=str(root))
        self.opener = build_opener(ProxyHandler({}))
        self.base_url = ""

    def remaining(self, maximum: float) -> float:
        value = min(maximum, self.deadline - time.monotonic())
        require(value > 0, "Trace-view smoke exceeded its overall time budget")
        return value

    def command(self, *args: str) -> list[str]:
        return [str(self.python), "-I", "-B", "-X", "utf8", *args]

    def start(self, args: list[str], env: dict[str, str], log):
        return subprocess.Popen(
            self.command(*args), cwd=self.cwd, env=env, stdout=log, stderr=log,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            start_new_session=os.name != "nt",
        )

    @staticmethod
    def stop(process) -> None:
        if process.poll() is not None:
            process.wait()
            return
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"], capture_output=True,
                timeout=10, check=False, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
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

    def run_command(self, args: list[str], log_name: str) -> str:
        output = self.root / log_name
        with output.open("wb") as log:
            process = self.start(args, self.env, log)
            try:
                code = process.wait(timeout=self.remaining(90))
            except subprocess.TimeoutExpired as exc:
                self.stop(process)
                raise RuntimeError(f"{log_name} exceeded its command timeout") from exc
            finally:
                self.stop(process)
        text = output.read_text(encoding="utf-8", errors="replace")
        require(code == 0, f"{log_name} exited {code}: {text[-2000:]}")
        return text

    def request(self, path: str, *, method: str = "GET", payload=None, raw: bytes | None = None):
        body = raw if raw is not None else None if payload is None else json.dumps(payload).encode("utf-8")
        headers = {"Content-Type": "application/json"} if body is not None else {}
        request = Request(self.base_url + path, data=body, headers=headers, method=method)
        try:
            with self.opener.open(request, timeout=self.remaining(5)) as response:
                content = response.read(2_000_001)
                require(len(content) <= 2_000_000, f"HTTP response too large: {path}")
                return response.status, content, dict(response.headers)
        except HTTPError as error:
            content = error.read(2_000_001)
            status, headers = error.code, dict(error.headers)
            error.close()
            return status, content, headers

    def expect_status(self, path: str, status: int, *, method: str = "GET", payload=None,
                      raw: bytes | None = None) -> tuple[bytes, dict]:
        actual, content, headers = self.request(path, method=method, payload=payload, raw=raw)
        require(actual == status, f"{method} {path}: expected HTTP {status}, received {actual}: "
                                   f"{content[:500].decode('utf-8', 'replace')}")
        return content, headers

    @staticmethod
    def response_header(headers: dict, name: str) -> str | None:
        normalized_name = name.lower()
        return next((value for key, value in headers.items() if key.lower() == normalized_name), None)

    def json_request(self, path: str) -> dict:
        status, content, _headers = self.request(path)
        require(status == 200, f"GET {path}: expected HTTP 200, received {status}")
        result = json.loads(content)
        require(isinstance(result, dict), f"GET {path} did not return a JSON object")
        return result

    def serve(self) -> subprocess.Popen:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        self.base_url = f"http://127.0.0.1:{port}"
        log = (self.root / "server.log").open("wb")
        env = {**self.env, "TRACEFORGE_DATA_DIR": str(self.root / "api-data")}
        process = self.start(["-m", "traceforge", "serve", "--host", "127.0.0.1", "--port", str(port)],
                             env, log)
        process._traceforge_log = log
        try:
            ready_deadline = time.monotonic() + self.remaining(30)
            while time.monotonic() < ready_deadline:
                require(process.poll() is None, "Installed API exited before becoming ready")
                try:
                    status, content, _headers = self.request("/api/health")
                    if status == 200:
                        health = json.loads(content)
                        require(not health["provider"]["configured"], "Unexpected configured model provider")
                        return process
                except (URLError, TimeoutError, ConnectionError):
                    time.sleep(0.15)
            raise RuntimeError("Installed API did not become ready")
        except Exception:
            self.close_server(process)
            raise

    @staticmethod
    def close_server(process) -> None:
        try:
            TraceViewSmoke.stop(process)
        finally:
            process._traceforge_log.close()


def load_generated(payload_path: Path) -> tuple[dict, dict[str, list[dict]], str]:
    payload = json.loads(payload_path.read_text(encoding="utf-8"))
    traces: dict[str, list[dict]] = {}
    service_names: set[str] = set()
    spans = []
    for resource in payload["resourceSpans"]:
        attributes = {item["key"]: item["value"] for item in resource.get("resource", {}).get("attributes", [])}
        service_names.add(attributes.get("service.name", {}).get("stringValue", ""))
        for scope in resource.get("scopeSpans", []):
            for span in scope.get("spans", []):
                trace_id = span["traceId"].lower()
                traces.setdefault(trace_id, []).append(span)
                spans.append(span)
    require(len(spans) == 12, f"Expected 12 generated spans, got {len(spans)}")
    require(len(traces) == 4, f"Expected 4 generated traces, got {len(traces)}")
    require(service_names == {"billing", "catalog", "gateway"}, "Generated service map is incomplete")
    failing = [
        span for span in spans
        if span.get("status", {}).get("code") == 2
        or any(item.get("key") == "http.status_code" and
               int(next(iter(item["value"].values()))) >= 500 for item in span.get("attributes", []))
    ]
    require(failing, "Generated trace set lacks an error span")
    error_trace = failing[0]["traceId"].lower()
    catalog_spans = [span for resource in payload["resourceSpans"]
                     if any(item["key"] == "service.name" and item["value"].get("stringValue") == "catalog"
                            for item in resource.get("resource", {}).get("attributes", []))
                     for scope in resource.get("scopeSpans", []) for span in scope.get("spans", [])]
    require(catalog_spans and max(int(span["endTimeUnixNano"]) - int(span["startTimeUnixNano"])
                                  for span in catalog_spans) >= 500_000_000,
            "Generated trace set lacks a measured slow catalog span")
    return payload, traces, error_trace


def run_acceptance(smoke: TraceViewSmoke) -> dict:
    source_root = Path(__file__).resolve().parents[1]
    generated_path = smoke.root / "measured-traces.otlp.json"
    smoke.run_command([str(source_root / "examples" / "service_calls" / "run.py"), "--service-map",
                       "--interval", "0", "--output", str(generated_path)], "generator.log")
    payload, traces, error_trace = load_generated(generated_path)

    normalized_path = smoke.root / "normalized-spans.jsonl"
    ingest_log = smoke.run_command(["-m", "traceforge", "otlp-ingest", str(generated_path),
                                    "--output", str(normalized_path)], "otlp-ingest.log")
    ingest_summary = json.loads(ingest_log)
    normalized_count = sum(1 for line in normalized_path.read_text(encoding="utf-8").splitlines() if line.strip())
    require(ingest_summary["accepted"] == 12 and ingest_summary["rejected"] == 0 and normalized_count == 12,
            "Installed OTLP CLI did not normalize all generated spans")

    html_path = smoke.root / "standalone-incident-report.html"
    report_text = smoke.run_command(["-m", "traceforge", "incident-report", str(generated_path),
                                     "--out", str(html_path)], "incident-report-cli.log")
    require(html_path.is_file() and html_path.stat().st_size > 500, "CLI incident HTML report is missing")
    require("HTML report:" in report_text, "CLI incident report did not confirm its output")

    server = smoke.serve()
    try:
        import_path = "/api/traces/import"
        status, content, _headers = smoke.request(import_path, method="POST", payload=payload)
        require(status == 201, f"OTLP import returned HTTP {status}: {content[:500]!r}")
        imported = json.loads(content)
        require(imported["accepted"] == 12 and imported["rejected"] == 0,
                "API import did not accept the 12 measured spans")

        search = smoke.json_request("/api/traces/search")
        require(search["total"] == 4 and len(search["traces"]) == 4, "Trace search did not return all four traces")
        by_id = {item["trace_id"]: item for item in search["traces"]}
        require(set(by_id) == set(traces), "API trace IDs do not match generated trace IDs")
        require(all(item["span_count"] == 3 for item in by_id.values()), "A generated trace is missing spans")

        details = smoke.json_request(f"/api/traces/{error_trace}")
        require(details["trace_id"] == error_trace and len(details["spans"]) == 3,
                "Trace details did not return the selected error trace")
        require(len(details["waterfall"]["rows"]) == 3, "Trace detail waterfall is missing generated spans")
        span_id = details["spans"][0]["span_id"]

        link = smoke.json_request(f"/api/traces/{error_trace}/share-link?span_id={span_id}")
        parsed_link = urlsplit(link["url"])
        link_query = parse_qs(parsed_link.query)
        require(parsed_link.path == "/" and parsed_link.fragment == "trace-detail"
                and link_query.get("trace_id") == [error_trace] and link_query.get("span_id") == [span_id],
                "Trace share link did not retain trace and span focus")

        incident = smoke.json_request(f"/api/traces/{error_trace}/incident-report?format=json")
        require(incident["trace_id"] == error_trace and incident["span_count"] == 3,
                "Incident JSON report did not describe the selected trace")
        require(incident["error_count"] >= 1, "Incident JSON report omitted the generated failure")
        markdown, markdown_headers = smoke.expect_status(
            f"/api/traces/{error_trace}/incident-report?format=markdown", 200)
        content_type = smoke.response_header(markdown_headers, "Content-Type") or ""
        require("text/markdown" in content_type.lower()
                and error_trace.encode("ascii") in markdown,
                "Incident Markdown download omitted the selected trace")
        share_report, share_headers = smoke.expect_status(f"/api/traces/{error_trace}/share-report", 200)
        require(b"<!doctype html>" in share_report.lower(), "HTML trace report is not a rendered document")
        require(smoke.response_header(share_headers, "Cache-Control") == "no-store"
                and smoke.response_header(share_headers, "Content-Security-Policy") is not None,
                "HTML trace report is missing safe response headers")

        negatives = {}
        content, _headers = smoke.expect_status(import_path, 400, method="POST", raw=b"{")
        negatives["invalid_json"] = 400
        _, _headers = smoke.expect_status(import_path, 422, method="POST", payload=[])
        negatives["non_object"] = 422
        empty_payload = {"resourceSpans": [{"scopeSpans": [{"spans": [{"traceId": "invalid"}]}]}]}
        no_spans_body, _headers = smoke.expect_status(import_path, 422, method="POST", payload=empty_payload)
        require(b"diagnostics" in no_spans_body, "Invalid OTLP spans did not report import diagnostics")
        negatives["no_valid_spans"] = 422
        _, _headers = smoke.expect_status(f"/api/traces/{'invalid'}", 422)
        negatives["invalid_trace_id"] = 422
        _, _headers = smoke.expect_status(f"/api/traces/{'f' * 32}", 404)
        negatives["missing_trace"] = 404
        _, _headers = smoke.expect_status(
            f"/api/traces/{error_trace}/share-link?span_id={'e' * 16}", 404)
        negatives["missing_span"] = 404

        return {
            "generated": {"source": "locally measured HTTP service calls exported as OTLP",
                          "traces": len(traces), "spans": 12, "services": 3,
                          "has_error": True, "has_slow_catalog_span": True},
            "installed_cli": {"otlp_accepted": ingest_summary["accepted"],
                              "otlp_rejected": ingest_summary["rejected"],
                              "standalone_html_report": True},
            "api": {"import_status": status, "accepted": imported["accepted"], "rejected": imported["rejected"],
                    "search_traces": search["total"], "trace_details_spans": len(details["spans"]),
                    "share_link": True, "incident_json": True, "incident_markdown": True,
                    "share_report_html": True, "negative_cases": negatives},
            "model_capability": "not_measured",
        }
    finally:
        TraceViewSmoke.close_server(server)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--python", required=True, type=Path,
                        help="Python executable in a separate installed-wheel virtualenv")
    parser.add_argument("--report", required=True, type=Path, help="Write concise JSON evidence here")
    parser.add_argument("--timeout", type=float, default=120, help="Overall execution budget in seconds")
    args = parser.parse_args()
    started = time.monotonic()
    report = {"kind": "installed-wheel-trace-view-smoke", "status": "failed",
              "checked_at": datetime.now(UTC).isoformat(),
              "limitations": ["Uses locally generated HTTP trace data; does not measure model capability."]}
    try:
        require(args.timeout > 0, "--timeout must be positive")
        python = args.python.expanduser().absolute()
        require(python.is_file(), "Target Python executable does not exist")
        source_root = Path(__file__).resolve().parents[1]
        probe_code = (
            "import json,sys,traceforge; from pathlib import Path; "
            "print(json.dumps({'module':str(Path(traceforge.__file__).resolve()),"
            "'prefix':sys.prefix,'base_prefix':sys.base_prefix,'isolated':bool(sys.flags.isolated)}))"
        )
        probe = subprocess.run(
            [str(python), "-I", "-B", "-X", "utf8", "-c", probe_code],
            cwd=Path(tempfile.gettempdir()), env={key: value for key, value in os.environ.items()
                                                   if not key.upper().startswith("TRACEFORGE_")
                                                   and key.upper() != "PYTHONPATH"},
            capture_output=True, text=True, timeout=min(args.timeout, 20), check=False,
        )
        require(probe.returncode == 0, f"Installed-wheel probe failed: {probe.stderr[-1000:]}")
        installed = json.loads(probe.stdout)
        module_path = Path(installed["module"])
        prefix_path = Path(installed["prefix"]).resolve()
        checkout_package = (source_root / "traceforge").resolve()
        require(installed["isolated"] and installed["prefix"] != installed["base_prefix"],
                "Target interpreter is not an isolated virtualenv")
        require(module_path.is_relative_to(prefix_path),
                f"TraceForge imported outside the target virtualenv: {module_path}")
        require(not module_path.is_relative_to(checkout_package),
                f"TraceForge imported from the checkout instead of the installed wheel: {module_path}")
        report["installed_module"] = str(module_path)
        with tempfile.TemporaryDirectory(prefix="trace-view-smoke-") as tempdir:
            root = Path(tempdir)
            smoke = TraceViewSmoke(python, root, args.timeout)
            report["evidence"] = run_acceptance(smoke)
        report["status"] = "passed"
        return_code = 0
    except (RuntimeError, OSError, ValueError, TypeError, KeyError, IndexError,
            subprocess.SubprocessError, URLError) as exc:
        report["error"] = f"{type(exc).__name__}: {exc}"
        return_code = 1
    finally:
        report["duration_seconds"] = round(time.monotonic() - started, 3)
        report_path = args.report.expanduser().absolute()
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    return return_code


if __name__ == "__main__":
    raise SystemExit(main())
