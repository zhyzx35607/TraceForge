"""Run two instrumented local HTTP services and emit their OTLP JSON traces."""

from __future__ import annotations

import argparse
import json
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections import defaultdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def span_id() -> str:
    return uuid.uuid4().hex[:16]


def trace_id() -> str:
    return uuid.uuid4().hex


def attribute(key: str, value: str | int) -> dict:
    kind, value = ("intValue", str(value)) if isinstance(value, int) else ("stringValue", value)
    return {"key": key, "value": {kind: value}}


def otlp_span(trace: str, ident: str, parent: str | None, name: str, kind: int,
              started: int, status: int, http_status: int, peer: str | None = None,
              exception_message: str | None = None) -> dict:
    attrs = [attribute("http.status_code", http_status)]
    if peer:
        attrs.append(attribute("peer.service", peer))
    if exception_message:
        attrs.append(attribute("exception.message", exception_message))
    return {"traceId": trace, "spanId": ident, "parentSpanId": parent or "", "name": name, "kind": kind,
            "startTimeUnixNano": str(started), "endTimeUnixNano": str(time.time_ns()),
            "status": {"code": status}, "attributes": attrs}


def handler_for(service: str, records: dict, billing_url: str | None = None):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            incoming = self.headers.get("traceparent", "").split("-")
            trace = incoming[1] if len(incoming) == 4 else trace_id()
            parent = incoming[2] if len(incoming) == 4 else None
            server_id, started = span_id(), time.time_ns()
            status = 200
            body = b"ok"
            if service == "gateway":
                failed = "fail=1" in self.path
                client_id, client_started = span_id(), time.time_ns()
                headers = {"traceparent": f"00-{trace}-{client_id}-01"}
                try:
                    request = urllib.request.Request(
                        billing_url + ("/charge?fail=1" if failed else "/charge"), headers=headers)
                    with urllib.request.urlopen(request, timeout=2) as response:
                        status = response.status
                        body = response.read()
                except urllib.error.HTTPError as exc:
                    status, body = exc.code, exc.read()
                records["gateway"].append(otlp_span(trace, client_id, server_id, "GET billing/charge", 3,
                                                       client_started, 2 if status >= 500 else 1, status, "billing",
                                                       body.decode("utf-8", "replace") if status >= 500 else None))
            elif "fail=1" in self.path:
                status, body = 500, b"billing failure"
            records[service].append(otlp_span(trace, server_id, parent, self.path, 2, started,
                                               2 if status >= 500 else 1, status,
                                               exception_message=body.decode("utf-8", "replace")
                                               if status >= 500 else None))
            self.send_response(status)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, _format, *_args):
            return

    return Handler


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", help="Write OTLP JSON here instead of stdout")
    args = parser.parse_args()
    records = defaultdict(list)
    billing = ThreadingHTTPServer(("127.0.0.1", 0), handler_for("billing", records))
    billing_url = f"http://127.0.0.1:{billing.server_port}"
    gateway = ThreadingHTTPServer(("127.0.0.1", 0), handler_for("gateway", records, billing_url))
    threads = [threading.Thread(target=server.serve_forever, daemon=True) for server in (billing, gateway)]
    for thread in threads:
        thread.start()
    try:
        for path in ("/checkout", "/checkout?fail=1"):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{gateway.server_port}{path}", timeout=3).read()
            except urllib.error.HTTPError:
                pass
    finally:
        for server in (gateway, billing):
            server.shutdown()
            server.server_close()
        for thread in threads:
            thread.join(timeout=2)

    payload = {"resourceSpans": [
        {"resource": {"attributes": [attribute("service.name", service)]},
         "scopeSpans": [{"scope": {"name": "traceforge.service-map.example", "version": "1"}, "spans": spans}]}
        for service, spans in sorted(records.items())
    ]}
    content = json.dumps(payload, separators=(",", ":"))
    if args.output:
        with open(args.output, "w", encoding="utf-8") as stream:
            stream.write(content + "\n")
    else:
        print(content)


if __name__ == "__main__":
    main()
