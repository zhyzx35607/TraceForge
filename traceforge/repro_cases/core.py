from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import parse_qsl, quote_plus, urlencode, urlsplit, urlunsplit

_SENSITIVE = re.compile(r"(?:auth|cookie|token|secret|password|passwd|credential|api[_-]?key|private[_-]?key|session|signature)", re.IGNORECASE)
_SENSITIVE_TEXT = re.compile(
    r"(?i)(\b(?:authorization|access[_-]?token|refresh[_-]?token|password|passwd|api[_-]?key|secret)\b\s*[:=]\s*)([^\s&,;]+)"
)
_HOP_BY_HOP = {"connection", "content-length", "host", "keep-alive", "proxy-authenticate",
               "proxy-authorization", "te", "trailer", "transfer-encoding", "upgrade"}


def _text(value: Any) -> str | None:
    if isinstance(value, str):
        return value.strip() or None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    return None


def _attributes(span: dict[str, Any]) -> dict[str, Any]:
    raw = span.get("http_attributes") or span.get("attributes") or {}
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, list):
        return {item["key"]: item.get("value") for item in raw
                if isinstance(item, dict) and isinstance(item.get("key"), str)}
    return {}


def _env_name(path: str) -> str:
    name = re.sub(r"[^A-Za-z0-9]+", "_", path).strip("_").upper()
    return name[:64] or "VALUE"


def _redact_value(value: Any, path: str) -> Any:
    if _SENSITIVE.search(path):
        return f"${{{_env_name(path)}}}"
    if isinstance(value, dict):
        return {str(key): _redact_value(item, f"{path}_{key}") for key, item in value.items()}
    if isinstance(value, list):
        return [_redact_value(item, path) for item in value]
    if isinstance(value, str):
        return _SENSITIVE_TEXT.sub(lambda match: match.group(1) + f"${{{_env_name(path)}}}", value)
    return value


def _header_name(attribute: str, prefix: str) -> str:
    return attribute[len(prefix):].replace("_", "-").strip().lower()


def _headers(attributes: dict[str, Any], prefix: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for key, value in attributes.items():
        if not isinstance(key, str) or not key.lower().startswith(prefix):
            continue
        name = _header_name(key, prefix)
        if not name or (prefix == "http.request.header." and name in _HOP_BY_HOP):
            continue
        if isinstance(value, list):
            value = ", ".join(str(item) for item in value)
        elif not isinstance(value, str):
            value = str(value)
        value = str(_redact_value(value, name)).replace("\r", " ").replace("\n", " ")
        result[name] = value
    return dict(sorted(result.items()))


def _query(value: str) -> str:
    pairs = parse_qsl(value, keep_blank_values=True)
    redacted = [(key, f"${{{_env_name(key)}}}" if _SENSITIVE.search(key) else val) for key, val in pairs]
    encoded = urlencode(redacted, doseq=True, quote_via=quote_plus)
    return encoded.replace("%24%7B", "${").replace("%7D", "}")


def _body(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (json.JSONDecodeError, RecursionError):
            return _SENSITIVE_TEXT.sub(lambda match: match.group(1) + "${REQUEST_BODY}", value)
        value = parsed
    redacted = _redact_value(value, "body")
    if isinstance(redacted, str):
        return redacted
    return json.dumps(redacted, ensure_ascii=False, separators=(",", ":"))


def _url(attributes: dict[str, Any], name: str) -> str:
    raw = next((_text(attributes.get(key)) for key in ("url.full", "http.url") if _text(attributes.get(key))), None)
    path = next((_text(attributes.get(key)) for key in ("url.path", "http.target", "http.route") if _text(attributes.get(key))), None)
    query = _text(attributes.get("url.query"))
    scheme = _text(attributes.get("url.scheme")) or _text(attributes.get("http.scheme"))

    if raw:
        # Older HTTP instrumentation commonly records the request target in http.url.
        parsed = urlsplit(raw if "://" in raw else "//" + raw if not raw.startswith("/") else raw)
        if parsed.scheme and parsed.netloc:
            scheme = parsed.scheme
        if parsed.netloc:
            netloc = parsed.netloc.rsplit("@", 1)[-1]
            request_path = parsed.path or "/"
            query = parsed.query or query
            path = request_path
            raw = f"{scheme or 'http'}://{netloc}{path}"
        elif raw.startswith("/"):
            path = parsed.path
            query = parsed.query or query
        elif not path:
            path = raw

    if path is None:
        match = re.match(r"^[A-Z]+\s+(\S+)", name)
        path = match.group(1) if match else "/"

    # A request target may itself contain a query string.
    target = urlsplit(path)
    path = target.path or "/"
    query = target.query or query

    if raw and "://" in raw:
        parsed = urlsplit(raw)
        base = urlunsplit((parsed.scheme or "http", parsed.netloc, path, _query(query) if query else "", ""))
    else:
        host = next((_text(attributes.get(key)) for key in
                      ("server.address", "net.peer.name", "net.peer.ip", "http.host")
                      if _text(attributes.get(key))), None)
        if host:
            if "://" in host:
                host_parts = urlsplit(host)
                host = host_parts.netloc or host_parts.path
                scheme = scheme or host_parts.scheme
            port = attributes.get("server.port") or attributes.get("net.peer.port")
            if port and ":" not in host.rsplit("]", 1)[-1]:
                host = f"[{host}]:{port}" if ":" in host and not host.startswith("[") else f"{host}:{port}"
            elif ":" in host and not host.startswith("["):
                host = f"[{host}]"
            scheme = scheme or ("https" if str(port) == "443" else "http")
            base = urlunsplit((scheme, host, path, _query(query) if query else "", ""))
        else:
            base = path + (f"?{_query(query)}" if query else "")
    return base


def build_repro_case(span: dict[str, Any]) -> dict[str, Any]:
    """Return a redacted, editable HTTP request case from one captured span.

    Sensitive values are replaced by `${ENV_NAME}` placeholders so generated
    snippets never copy credentials out of trace storage by default.
    """
    attributes = _attributes(span)
    trace_id = str(span.get("trace_id", ""))
    span_id = str(span.get("span_id", ""))
    name = _text(span.get("name")) or ""
    method = next((_text(attributes.get(key)) for key in
                   ("http.request.method", "http.method") if _text(attributes.get(key))), None)
    if method is None:
        match = re.match(r"^([A-Za-z]+)\s+", name)
        method = match.group(1).upper() if match else "GET"

    expected_status = attributes.get("http.response.status_code", attributes.get("http.status_code",
                              span.get("http_status_code")))
    if isinstance(expected_status, str) and expected_status.isdecimal():
        expected_status = int(expected_status)
    if isinstance(expected_status, bool) or not isinstance(expected_status, int):
        expected_status = None

    start, end = span.get("start_time_unix_nano"), span.get("end_time_unix_nano")
    try:
        duration_ms = max(0, int(end) - int(start)) / 1_000_000
    except (TypeError, ValueError, OverflowError):
        duration_ms = None

    body = next((attributes[key] for key in
                 ("http.request.body", "http.request.body.json", "http.request.body.text", "http.request.body.content")
                 if key in attributes), None)
    return {
        "trace_id": trace_id,
        "span_id": span_id,
        "trace_url": f"/api/traces/{trace_id}" if trace_id else "",
        "method": method.upper(),
        "url": _url(attributes, name),
        "headers": _headers(attributes, "http.request.header."),
        "body": _body(body),
        "expected_status": expected_status,
        "response_headers": _headers(attributes, "http.response.header."),
        "duration_ms": duration_ms,
        "service": str(span.get("service", "")),
        "name": name,
    }
