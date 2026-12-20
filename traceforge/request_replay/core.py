"""Build safe, runnable HTTP cases from imported spans."""

from __future__ import annotations

import json
import re
import shlex
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

_SECRET = re.compile(
    r"(?:authorization|authentication|authenticate|(?:^|[._-])auth(?:$|[._-])|cookie|credential|session(?:[_-]?id)?|jwt|password|passwd|secret|signature|token|api.?key|private.?key)",
    re.IGNORECASE,
)
_PLACEHOLDER = re.compile(r"\$\{([A-Z][A-Z0-9_]*)\}")
_HEADER = re.compile(r"^[!#$%&'*+.^_`|~0-9A-Za-z-]+$")
_METHOD = re.compile(r"^([A-Z]+)\s+(.+)$")
_BEARER = re.compile(
    r'''(?i)\bBearer\s+(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|[^\s,;]+)'''
)
_BODY_FIELD = re.compile(
    r"(?i)(?P<prefix>^|[&;,?\s{])(?P<name>[A-Za-z0-9_.-]+)"
    r"(?P<separator>\s*[=:]\s*)(?P<value>(?:\$\{[A-Z][A-Z0-9_]*\}|[^&,;\r\n}])+)"
)
_OBSERVABILITY_HEADERS = {"traceparent", "tracestate", "baggage"}
_MAX_BODY_BYTES = 16_384
_URL_ATTRIBUTES = {"url.full", "http.url", "http.target", "http.request.url", "http.request.target"}
_REQUEST_BODY_ATTRIBUTES = {"http.request.body", "http.request.body.content"}
_RESPONSE_BODY_ATTRIBUTES = {"http.response.body", "http.response.body.content"}


def _environment_name(name: str) -> str:
    normalized = re.sub(r"[^A-Za-z0-9]+", "_", name).strip("_").upper()
    if normalized in {"AUTHORIZATION", "BEARER", "ACCESS_TOKEN", "AUTH_TOKEN"}:
        return "API_TOKEN"
    if not normalized or normalized.isdigit():
        return "SECRET_VALUE"
    return normalized[:64]


def _placeholder(name: str) -> str:
    return "${" + _environment_name(name) + "}"


def _redact_value(name: str, value: object) -> str:
    if isinstance(value, list):
        text = ", ".join(str(item) for item in value)
    elif isinstance(value, (dict, bytes)):
        text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    else:
        text = str(value)
    if _SECRET.search(name):
        if name.lower() in {"authorization", "proxy-authorization"}:
            scheme = re.match(r"(?i)^(bearer|basic)\s+", text)
            if scheme:
                variable = "API_TOKEN" if scheme.group(1).lower() == "bearer" else "API_CREDENTIALS"
                return f"{scheme.group(1)} ${{{variable}}}"
        return _placeholder(name)
    text = _BEARER.sub("Bearer ${API_TOKEN}", text)
    return _redact_body_fields(text)


def _redact_body_fields(text: str) -> str:
    def redact(match: re.Match[str]) -> str:
        name = match.group("name")
        if not _SECRET.search(name):
            return match.group(0)
        return match.group("prefix") + name + match.group("separator") + _placeholder(name)

    return _BODY_FIELD.sub(redact, text)


def _attributes(span: dict) -> dict[str, object]:
    value = span.get("attributes", {})
    if isinstance(value, dict):
        return value
    if isinstance(value, list):
        return {item["key"]: item.get("value") for item in value
                if isinstance(item, dict) and isinstance(item.get("key"), str)}
    return {}


def _headers(attributes: dict[str, object], prefix: str) -> dict[str, str]:
    headers: dict[str, str] = {}
    direct = attributes.get(prefix[:-1] + "s")
    if isinstance(direct, dict):
        for name, value in direct.items():
            if isinstance(name, str):
                headers[name] = _redact_value(name, value)
    for key, value in attributes.items():
        if isinstance(key, str) and key.startswith(prefix):
            headers[key[len(prefix):]] = _redact_value(key[len(prefix):], value)
    result = {}
    for name, value in headers.items():
        clean_name = name.strip()
        clean_value = value.replace("\r", " ").replace("\n", " ")[:2_000]
        if (_HEADER.fullmatch(clean_name) and clean_name.lower() not in _OBSERVABILITY_HEADERS
                and clean_value):
            result[clean_name] = clean_value
    return result


def _safe_url(value: object) -> tuple[str, list[dict[str, str]]] | None:
    if not isinstance(value, str) or not value.strip() or len(value) > 4_096:
        return None
    if any(ord(char) <= 32 or ord(char) == 127 or char == "\\" for char in value):
        return None
    try:
        parts = urlsplit(value.strip())
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            return None
        host = parts.hostname
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        if parts.port:
            host = f"{host}:{parts.port}"
        base_url = urlunsplit((parts.scheme, host, parts.path or "/", "", ""))
        query = [{"name": key, "value": _redact_value(key, item)}
                 for key, item in parse_qsl(parts.query, keep_blank_values=True)]
        return base_url, query
    except ValueError:
        return None


def _body(attributes: dict[str, object], headers: dict[str, str]) -> str:
    value = attributes.get("http.request.body", attributes.get("http.request.body.content"))
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    else:
        text = str(value)
    if len(text.encode("utf-8")) > _MAX_BODY_BYTES:
        text = text.encode("utf-8")[:_MAX_BODY_BYTES].decode("utf-8", "ignore")
    content_type = next(
        (value for name, value in headers.items() if name.lower() == "content-type"), ""
    ).split(";", 1)[0].strip().lower()
    if content_type == "application/x-www-form-urlencoded":
        pairs = parse_qsl(text, keep_blank_values=True)
        redacted = [(name, _redact_value(name, item)) for name, item in pairs]
        return urlencode(redacted, safe="${}")
    try:
        parsed = json.loads(text)
    except (json.JSONDecodeError, RecursionError):
        return _redact_body_fields(_BEARER.sub("Bearer ${API_TOKEN}", text))

    def redact_json(item: object, depth: int = 0) -> object:
        if depth > 20:
            return "[truncated]"
        if isinstance(item, dict):
            return {key: _placeholder(key) if _SECRET.search(key) else redact_json(value, depth + 1)
                    for key, value in item.items()}
        if isinstance(item, list):
            return [redact_json(value, depth + 1) for value in item[:500]]
        if isinstance(item, str):
            return _redact_body_fields(_BEARER.sub("Bearer ${API_TOKEN}", item))
        return item

    return json.dumps(redact_json(parsed), ensure_ascii=False, separators=(",", ":"))


def _redact_trace_url(value: object) -> object:
    if not isinstance(value, str):
        return value
    try:
        parts = urlsplit(value)
        query = [(name, _redact_value(name, item))
                 for name, item in parse_qsl(parts.query, keep_blank_values=True)]
        netloc = parts.netloc.rsplit("@", 1)[-1]
        return urlunsplit((parts.scheme, netloc, parts.path, urlencode(query, safe="${}"), ""))
    except ValueError:
        return "[REDACTED URL]"


def _redact_trace_value(value: object, name: str, request_headers: dict[str, str],
                        response_headers: dict[str, str]) -> object:
    lowered = name.lower()
    if lowered.startswith(("http.request.header.", "http.response.header.")):
        # OTLP attribute names include the transport prefix, but redaction
        # rules (and auth scheme preservation) are defined on the header name.
        header_name = name.rsplit(".", 1)[-1]
        return _redact_value(header_name, value)
    if lowered in _URL_ATTRIBUTES:
        return _redact_trace_url(value)
    if lowered in _REQUEST_BODY_ATTRIBUTES:
        return _body({"http.request.body": value}, request_headers)
    if lowered in _RESPONSE_BODY_ATTRIBUTES:
        return _body({"http.request.body": value}, response_headers)
    if _SECRET.search(name):
        return _redact_value(name, value)
    if isinstance(value, dict):
        return {key: _redact_trace_value(item, str(key), request_headers, response_headers)
                for key, item in value.items()}
    if isinstance(value, list):
        return [_redact_trace_value(item, name, request_headers, response_headers) for item in value]
    if isinstance(value, str):
        return _redact_body_fields(_BEARER.sub("Bearer ${API_TOKEN}", value))
    return value


def _redact_trace_attributes(value: object, request_headers: dict[str, str],
                             response_headers: dict[str, str]) -> object:
    if isinstance(value, dict):
        return {key: _redact_trace_value(item, str(key), request_headers, response_headers)
                for key, item in value.items()}
    if isinstance(value, list):
        redacted = []
        for item in value:
            if not isinstance(item, dict) or not isinstance(item.get("key"), str) or "value" not in item:
                redacted.append(_redact_trace_value(item, "attributes", request_headers, response_headers))
                continue
            attribute_name = item["key"]
            attribute_value = item["value"]
            if isinstance(attribute_value, dict) and len(attribute_value) == 1:
                value_type, wrapped = next(iter(attribute_value.items()))
                if value_type in {"stringValue", "boolValue", "intValue", "doubleValue", "arrayValue", "kvlistValue", "bytesValue"}:
                    item_value = _redact_trace_value(wrapped, attribute_name, request_headers, response_headers)
                    attribute_value = {value_type: item_value}
                else:
                    attribute_value = _redact_trace_value(attribute_value, attribute_name, request_headers, response_headers)
            else:
                attribute_value = _redact_trace_value(attribute_value, attribute_name, request_headers, response_headers)
            redacted.append({**item, "value": attribute_value})
        return redacted
    return _redact_trace_value(value, "attributes", request_headers, response_headers)


def _redact_request_details(value: object) -> object:
    if not isinstance(value, dict):
        return value
    headers = value.get("headers") if isinstance(value.get("headers"), dict) else {}
    safe_headers = {str(name): _redact_value(str(name), item) for name, item in headers.items()}
    query = value.get("query")
    safe_query = ([{**item, "value": _redact_value(item["name"], item["value"])}
                   for item in query if isinstance(item, dict)
                   and isinstance(item.get("name"), str) and isinstance(item.get("value"), str)]
                  if isinstance(query, list) else query)
    safe = dict(value)
    safe["headers"] = safe_headers
    safe["query"] = safe_query
    if "url" in safe:
        safe["url"] = _redact_trace_url(safe["url"])
    if "body" in safe:
        safe["body"] = _body({"http.request.body": safe["body"]}, safe_headers)
    return safe


def sanitize_trace_span(span: dict) -> dict:
    """Redact sensitive imported attributes before they enter durable storage."""
    attributes = _attributes(span)
    request_headers = _headers(attributes, "http.request.header.")
    response_headers = _headers(attributes, "http.response.header.")
    result = dict(span)
    if "name" in result:
        result["name"] = _redact_trace_value(result["name"], "name", request_headers, response_headers)
    for key in ("attributes", "resource_attributes"):
        if key in result:
            result[key] = _redact_trace_attributes(result[key], request_headers, response_headers)
    if isinstance(result.get("events"), list):
        safe_events = []
        for event in result["events"]:
            if not isinstance(event, dict):
                safe_events.append(_redact_trace_value(event, "events", request_headers, response_headers))
                continue
            safe_event = dict(event)
            if "name" in safe_event:
                safe_event["name"] = _redact_trace_value(
                    safe_event["name"], "name", request_headers, response_headers
                )
            if "attributes" in safe_event:
                safe_event["attributes"] = _redact_trace_attributes(
                    safe_event["attributes"], request_headers, response_headers
                )
            safe_events.append(safe_event)
        result["events"] = safe_events
    for key in ("scope", "status"):
        if key in result:
            result[key] = _redact_trace_value(result[key], key, request_headers, response_headers)
    if "http_request" in result:
        result["http_request"] = _redact_request_details(result["http_request"])
    if "http_response" in result and isinstance(result["http_response"], dict):
        response = dict(result["http_response"])
        if isinstance(response.get("headers"), dict):
            response["headers"] = {str(name): _redact_value(str(name), value)
                                    for name, value in response["headers"].items()}
        result["http_response"] = response
    return result


def capture_http_fields(span: dict) -> dict:
    """Extract request and response fields while redacting values before storage."""
    attributes = _attributes(span)
    method = attributes.get("http.request.method", attributes.get("http.method"))
    name_match = _METHOD.match(str(span.get("name", "")))
    if not isinstance(method, str) or not method.strip():
        method = name_match.group(1) if name_match else ""
    method = method.strip().upper()[:16]
    if not _HEADER.fullmatch(method):
        method = ""

    route = attributes.get("http.route")
    if not isinstance(route, str) or not route.strip() or len(route) > 512:
        route = None
    else:
        route = route.strip()

    raw_url = attributes.get("url.full", attributes.get("http.url", attributes.get("http.target")))
    if not raw_url and name_match:
        raw_url = name_match.group(2)
    if isinstance(raw_url, str) and raw_url.startswith("/"):
        host = attributes.get("server.address", attributes.get("http.host"))
        scheme = attributes.get("url.scheme", attributes.get("http.scheme", "http"))
        if isinstance(host, str) and host:
            raw_url = f"{scheme}://{host}{raw_url}"

    parsed_url = _safe_url(raw_url)
    request = None
    if method and parsed_url:
        url, query = parsed_url
        headers = _headers(attributes, "http.request.header.")
        request = {"method": method, "url": url, "query": query, "headers": headers,
                   "body": _body(attributes, headers)}
    response_headers = _headers(attributes, "http.response.header.")
    status = span.get("http_status_code")
    if status is None:
        status = attributes.get("http.response.status_code", attributes.get("http.status_code"))
    try:
        status = int(status) if status is not None else None
    except (TypeError, ValueError):
        status = None
    return {
        "http_route": route,
        "http_method": method or None,
        "http_request": request,
        "http_response": {"status": status, "headers": response_headers},
        "http_repro_available": request is not None,
    }


def _query_items(value: object) -> list[dict[str, str]]:
    if not isinstance(value, list):
        return []
    return [{"name": item["name"], "value": item["value"]}
            for item in value if isinstance(item, dict)
            and isinstance(item.get("name"), str) and isinstance(item.get("value"), str)]


def _python_expression(value: str) -> str:
    pieces = []
    offset = 0
    for match in _PLACEHOLDER.finditer(value):
        if match.start() > offset:
            pieces.append(repr(value[offset:match.start()]))
        pieces.append(f"os.environ[{match.group(1)!r}]")
        offset = match.end()
    if offset < len(value) or not pieces:
        pieces.append(repr(value[offset:]))
    return " + ".join(pieces)


def _curl_expression(value: str) -> str:
    pieces = []
    offset = 0
    for match in _PLACEHOLDER.finditer(value):
        if match.start() > offset:
            pieces.append(shlex.quote(value[offset:match.start()]))
        pieces.append("\"${" + match.group(1) + "}\"")
        offset = match.end()
    if offset < len(value) or not pieces:
        pieces.append(shlex.quote(value[offset:]))
    return "".join(pieces)


def _safe_render_case(case: dict) -> dict:
    """Redact edited case values again before they enter copyable artifacts."""
    parsed_url = _safe_url(case.get("url"))
    if parsed_url is None:
        url = ""
        url_query = []
    else:
        url, url_query = parsed_url

    headers = case.get("headers") if isinstance(case.get("headers"), dict) else {}
    safe_headers = {
        str(name): _redact_value(str(name), value)
        for name, value in headers.items()
        if isinstance(name, str) and _HEADER.fullmatch(name)
    }
    query = url_query + _query_items(case.get("query"))
    safe_query = [
        {"name": item["name"], "value": _redact_value(item["name"], item["value"])}
        for item in query
    ]

    body = case.get("body") if isinstance(case.get("body"), str) else ""
    safe_body = _body({"http.request.body": body}, safe_headers)

    response_headers = case.get("response_headers")
    safe_response_headers = {}
    if isinstance(response_headers, dict):
        safe_response_headers = {
            name: _redact_value(name, value)
            for name, value in response_headers.items()
            if isinstance(name, str) and _HEADER.fullmatch(name)
        }

    method = str(case.get("method", "GET")).upper()
    if len(method) > 16 or not _HEADER.fullmatch(method):
        method = "GET"
    expected_status = case.get("expected_status")
    if (isinstance(expected_status, bool) or not isinstance(expected_status, int)
            or not 100 <= expected_status <= 599):
        expected_status = None
    return {
        "method": method,
        "url": url,
        "query": safe_query,
        "headers": safe_headers,
        "body": safe_body,
        "expected_status": expected_status,
        "response_headers": safe_response_headers,
    }


def render_formats(case: dict) -> dict[str, str]:
    """Render the editable case shape into shell, Python, and JSON artifacts."""
    case = _safe_render_case(case)
    query = _query_items(case.get("query"))
    headers = case["headers"]
    body = case["body"]
    url = case["url"]
    method = str(case.get("method", "GET")).upper()
    curl_parts = ["curl", "--request", shlex.quote(method), "--url", shlex.quote(url)]
    for item in query:
        curl_parts.extend(("--url-query", _curl_expression(item["name"] + "=" + item["value"])))
    for name, value in headers.items():
        curl_parts.extend(("--header", _curl_expression(f"{name}: {value}")))
    if body:
        curl_parts.extend(("--data-raw", _curl_expression(body)))
    curl_parts.extend(("--write-out", shlex.quote("\\nHTTP %{http_code}\\n")))
    curl = "# Expected HTTP status: " + str(case.get("expected_status") or "unknown") + "\n" + " ".join(curl_parts)

    query_lines = ",\n    ".join(
        f"({item['name']!r}, {_python_expression(item['value'])})" for item in query
    )
    header_lines = ",\n    ".join(
        f"{name!r}: {_python_expression(str(value))}" for name, value in headers.items()
    )
    data_expression = _python_expression(body) if body else "None"
    expected_status = case.get("expected_status")
    python = f'''import os
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

url = {url!r}
query = [{query_lines}]
if query:
    url += ("&" if "?" in url else "?") + urlencode(query)
headers = {{
    {header_lines}
}}
body = {data_expression}
request = Request(url, data=body.encode("utf-8") if body else None, headers=headers, method={method!r})
try:
    response = urlopen(request, timeout=10)
except HTTPError as http_error:
    response = http_error
try:
    status = response.status
    response_body = response.read().decode("utf-8", errors="replace")
finally:
    response.close()
print("HTTP", status)
print(response_body)
expected_status = {expected_status!r}
if expected_status is not None and status != expected_status:
    raise SystemExit(f"expected HTTP {{expected_status}}, got {{status}}")
'''
    return {"curl": curl, "python": python,
            "json": json.dumps(case, ensure_ascii=False, indent=2)}


def build_repro_case(trace_id: str, span_id: str, spans: list[dict]) -> dict:
    """Create a case from the selected span and its direct HTTP peer spans."""
    by_id = {span.get("span_id"): span for span in spans}
    selected = by_id.get(span_id)
    if selected is None:
        raise KeyError(span_id)
    parent = by_id.get(selected.get("parent_span_id"))
    children = [span for span in spans if span.get("parent_span_id") == span_id]
    request_candidates = [selected]
    response_candidates = [selected]
    if selected.get("kind") == 3:
        request_candidates.extend(children)
        response_candidates.extend(children)
    elif parent and parent.get("kind") == 3:
        request_candidates.append(parent)
        response_candidates.append(parent)
    request_source = next(
        (span for span in request_candidates if isinstance(span.get("http_request"), dict)), None
    )
    if request_source is None:
        raise ValueError("所选 span 没有可复现的 HTTP 请求方法和完整 URL")
    request = request_source["http_request"]
    response_status = next(
        (span["http_response"]["status"] for span in response_candidates
         if isinstance(span.get("http_response"), dict)
         and span["http_response"].get("status") is not None),
        None,
    )
    response_headers = next(
        (span["http_response"]["headers"] for span in response_candidates
         if isinstance(span.get("http_response"), dict)
         and span["http_response"].get("headers")),
        {},
    )
    started = int(request_source.get("start_time_unix_nano", 0) or 0)
    ended = int(request_source.get("end_time_unix_nano", started) or started)
    case = {
        "trace_id": trace_id,
        "span_id": span_id,
        "method": request["method"],
        "url": request["url"],
        "query": _query_items(request.get("query")),
        "headers": dict(request.get("headers", {})),
        "body": request.get("body", ""),
        "expected_status": response_status,
        "response_headers": dict(response_headers),
        "request_duration_ms": max(0, ended - started) / 1_000_000,
        "trace_url": f"/api/traces/{trace_id}",
    }
    case["formats"] = render_formats(case)
    return case
