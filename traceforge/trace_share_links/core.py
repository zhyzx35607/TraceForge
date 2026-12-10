from __future__ import annotations

from urllib.parse import urlencode


def build_trace_share_url(trace_id: str, span_id: str | None = None) -> str:
    """Return a relative workbench URL for a trace, optionally focused on a span."""
    if len(trace_id) != 32 or any(char not in "0123456789abcdef" for char in trace_id):
        raise ValueError("trace ID 必须是 32 位十六进制值")
    if span_id is not None and (
        len(span_id) != 16 or any(char not in "0123456789abcdef" for char in span_id)
    ):
        raise ValueError("span ID 必须是 16 位十六进制值")

    params = {"view": "service_map", "trace_id": trace_id}
    if span_id is not None:
        params["span_id"] = span_id
    return f"/?{urlencode(params)}#trace-detail"
