"""启动本地 HTTP 服务并输出实际请求产生的 OTLP JSON 链路。"""

from __future__ import annotations

import argparse
import json
import math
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


def handler_for(service: str, records: dict, downstream_urls: dict[str, str] | None = None):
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
                target = "catalog" if self.path == "/catalog" else "billing"
                target_path = "/products" if target == "catalog" else "/charge"
                if failed:
                    target_path += "?fail=1"
                client_id, client_started = span_id(), time.time_ns()
                headers = {"traceparent": f"00-{trace}-{client_id}-01"}
                try:
                    request = urllib.request.Request(
                        downstream_urls[target] + target_path, headers=headers)
                    with urllib.request.urlopen(request, timeout=2) as response:
                        status = response.status
                        body = response.read()
                except urllib.error.HTTPError as exc:
                    status, body = exc.code, exc.read()
                records["gateway"].append(otlp_span(
                    trace, client_id, server_id, f"GET {target}{target_path.split('?')[0]}", 3,
                    client_started, 2 if status >= 500 else 1, status, target,
                    body.decode("utf-8", "replace") if status >= 500 else None))
            elif service == "catalog":
                time.sleep(1)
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
    parser = argparse.ArgumentParser(description=__doc__, add_help=False)
    parser.add_argument("-h", "--help", action="help", help="显示帮助并退出")
    parser.add_argument("--output", help="将 OTLP JSON 写入指定文件，默认输出到终端")
    parser.add_argument("--service-map", action="store_true", help="生成含 billing 高频调用和约 1 秒 catalog 慢调用的服务关系示例")
    parser.add_argument("--interval", type=float, default=0.2, help="服务关系示例中相邻请求的间隔秒数（默认 0.2）")
    args = parser.parse_args()
    if not math.isfinite(args.interval) or args.interval < 0:
        parser.error("--interval 必须是非负有限秒数")
    records = defaultdict(list)
    billing = ThreadingHTTPServer(("127.0.0.1", 0), handler_for("billing", records))
    downstreams = {"billing": f"http://127.0.0.1:{billing.server_port}"}
    servers = [billing]
    if args.service_map:
        catalog = ThreadingHTTPServer(("127.0.0.1", 0), handler_for("catalog", records))
        downstreams["catalog"] = f"http://127.0.0.1:{catalog.server_port}"
        servers.append(catalog)
    gateway = ThreadingHTTPServer(("127.0.0.1", 0), handler_for("gateway", records, downstreams))
    servers.append(gateway)
    threads = [threading.Thread(target=server.serve_forever, daemon=True) for server in servers]
    for thread in threads:
        thread.start()
    try:
        paths = ("/checkout", "/checkout?fail=1")
        if args.service_map:
            paths = (*paths, "/checkout", "/catalog")
        for index, path in enumerate(paths):
            if args.service_map and index:
                time.sleep(args.interval)
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{gateway.server_port}{path}", timeout=3).read()
            except urllib.error.HTTPError:
                pass
    finally:
        for server in reversed(servers):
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
