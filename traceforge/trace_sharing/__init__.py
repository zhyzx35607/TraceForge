"""Render portable, self-contained HTML reports for imported traces."""

from __future__ import annotations

import html
import json
import re
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qsl, urlsplit, urlunsplit

SHARE_FIELD_OPTIONS = (
    {"key": "authorization", "label": "授权头"},
    {"key": "cookies", "label": "Cookie"},
    {"key": "query", "label": "查询参数"},
    {"key": "client_address", "label": "客户端地址"},
    {"key": "request_body", "label": "请求体"},
    {"key": "user_agent", "label": "User-Agent"},
)
DEFAULT_HIDDEN_FIELDS = ("authorization", "cookies", "client_address")
_FIELD_LABELS = {item["key"]: item["label"] for item in SHARE_FIELD_OPTIONS}
_AUTH_HEADERS = {
    "authorization", "proxy-authorization", "www-authenticate", "api-key",
    "x-api-key", "x-auth-token", "x-access-token",
}
_COOKIE_HEADERS = {"cookie", "cookie2", "set-cookie", "set-cookie2"}
_USER_AGENT_HEADERS = {"user-agent"}
_CLIENT_ADDRESS_KEYS = (
    "client.address", "client.ip", "client.socket.address", "http.client_ip",
    "net.peer.ip", "net.peer.address", "net.sock.peer.addr", "peer.address", "network.peer.address",
    "network.peer.ip",
)
_USER_AGENT_KEYS = ("user_agent.original", "http.user_agent", "user-agent")
_METHOD_PREFIX = re.compile(r"^([A-Z]{1,16})\s+(.+)$")
_URL_IN_TEXT = re.compile(r"\b[A-Za-z][A-Za-z0-9+.-]*://[^\s<>\"']+", re.IGNORECASE)
_MAX_VALUE_CHARS = 16_384
_ERROR_FIELD_KEYS = tuple(dict.fromkeys((
    *_AUTH_HEADERS,
    *_COOKIE_HEADERS,
    *_USER_AGENT_HEADERS,
    *_CLIENT_ADDRESS_KEYS,
    "client_address",
)))


def normalize_hidden_fields(hidden_fields: str | Iterable[str] | None) -> tuple[str, ...]:
    """Validate selected field keys and return them in stable UI order.

    ``None`` selects the safe defaults. An explicitly empty value means the
    user chose to show every category.
    """
    if hidden_fields is None:
        selected = set(DEFAULT_HIDDEN_FIELDS)
    elif isinstance(hidden_fields, str):
        selected = {part.strip() for part in hidden_fields.split(",") if part.strip()}
    else:
        try:
            selected = {str(part).strip() for part in hidden_fields if str(part).strip()}
        except TypeError as exc:
            raise ValueError("隐藏字段必须是逗号分隔的字段名") from exc

    unknown = selected - _FIELD_LABELS.keys()
    if unknown:
        names = "、".join(sorted(unknown))
        raise ValueError(f"不支持的隐藏字段：{names}")
    return tuple(key for key in _FIELD_LABELS if key in selected)


def _escape(value: Any) -> str:
    if isinstance(value, (dict, list)):
        try:
            value = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        except (TypeError, ValueError):
            value = str(value)
    text = str(value)
    if len(text) > _MAX_VALUE_CHARS:
        text = text[:_MAX_VALUE_CHARS] + "…（内容已截断）"
    return html.escape(text, quote=True)


def _attributes(span: dict[str, Any]) -> dict[str, Any]:
    value = span.get("attributes", {})
    if isinstance(value, dict):
        return value
    if isinstance(value, list):
        return {
            item["key"]: item.get("value")
            for item in value
            if isinstance(item, dict) and isinstance(item.get("key"), str)
        }
    return {}


def _as_headers(value: Any) -> dict[str, str]:
    if not isinstance(value, dict):
        return {}
    return {str(name): str(content) for name, content in value.items() if content is not None}


def _request_headers(span: dict[str, Any], attributes: dict[str, Any], request: dict[str, Any]) -> dict[str, str]:
    headers = _as_headers(request.get("headers"))
    nested = attributes.get("http.request.headers", attributes.get("http.request.header"))
    headers.update(_as_headers(nested))
    for key, value in attributes.items():
        if isinstance(key, str) and key.startswith("http.request.header."):
            headers[key.removeprefix("http.request.header.")] = str(value)
    return headers


def _response_headers(attributes: dict[str, Any], response: dict[str, Any]) -> dict[str, str]:
    headers = _as_headers(response.get("headers"))
    headers.update(_as_headers(attributes.get("http.response.headers", attributes.get("http.response.header"))))
    for key, value in attributes.items():
        if isinstance(key, str) and key.startswith("http.response.header."):
            headers[key.removeprefix("http.response.header.")] = str(value)
    return headers


def _mask_header(name: str, hidden: set[str]) -> str | None:
    normalized = name.strip().casefold()
    if "authorization" in hidden and (normalized in _AUTH_HEADERS or "api-key" in normalized):
        return "授权头已隐藏"
    if "cookies" in hidden and normalized in _COOKIE_HEADERS:
        return "Cookie 已隐藏"
    if "user_agent" in hidden and normalized in _USER_AGENT_HEADERS:
        return "User-Agent 已隐藏"
    return None


def _redact_authorization(value: str) -> str:
    """Keep a familiar auth scheme while never showing its credential."""
    match = re.match(r"(?i)^\s*(Bearer|Basic)\s+", value)
    return f"{match.group(1)} [REDACTED]" if match else "[REDACTED]"


def _header_rows(headers: dict[str, str], hidden: set[str]) -> str:
    if not headers:
        return '<p class="empty">未采集到请求头</p>'
    rows = []
    for name, value in sorted(headers.items(), key=lambda item: item[0].casefold()):
        masked = _mask_header(name, hidden)
        normalized = name.strip().casefold()
        if masked is not None:
            shown_value = masked
        elif normalized in _COOKIE_HEADERS:
            shown_value = "${COOKIE}"
        elif normalized in _AUTH_HEADERS or "api-key" in normalized:
            shown_value = _redact_authorization(value)
        else:
            shown_value = value
        rows.append(f"<dt>{_escape(name)}</dt><dd>{_escape(shown_value)}</dd>")
    return '<dl class="fields header-fields">' + "".join(rows) + "</dl>"


def _timestamp(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        result = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if result >= 0 else None


def _utc_time(value: int | None) -> str:
    if value is None:
        return "时间未知"
    try:
        return datetime.fromtimestamp(value / 1_000_000_000, UTC).isoformat(timespec="milliseconds")
    except (OverflowError, OSError, ValueError):
        return f"{value} ns"


def _duration_ms(start: int | None, end: int | None) -> float | None:
    if start is None or end is None or end < start:
        return None
    return (end - start) / 1_000_000


def _http_data(span: dict[str, Any], attributes: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    request = span.get("http_request")
    response = span.get("http_response")
    if not isinstance(request, dict):
        request = {}
    if not isinstance(response, dict):
        response = {}
    if not request:
        method = attributes.get("http.request.method", attributes.get("http.method", span.get("http_method", "")))
        raw_url = attributes.get("url.full", attributes.get("http.url", attributes.get("http.target", "")))
        if isinstance(raw_url, str):
            try:
                parts = urlsplit(raw_url)
                # URL userinfo is credential material even when query strings
                # are omitted from the report. Keep the destination authority
                # while dropping any ``user:password@`` prefix.
                netloc = parts.netloc.rsplit("@", 1)[-1]
                request = {"method": method, "url": urlunsplit((parts.scheme, netloc, parts.path, "", "")),
                           "query": [{"name": key, "value": value}
                                     for key, value in parse_qsl(parts.query, keep_blank_values=True)]}
            except ValueError:
                request = {"method": method}
        else:
            request = {"method": method}
        body = attributes.get("http.request.body", attributes.get("http.request.body.content"))
        if body is not None:
            request["body"] = body
    if not response:
        response = {"status": span.get("http_status_code", attributes.get(
            "http.response.status_code", attributes.get("http.status_code")))}
    return request, response


def _route(span: dict[str, Any], method: str, request: dict[str, Any]) -> str:
    route = span.get("http_route")
    if isinstance(route, str) and route.strip():
        candidate = route.strip()
    else:
        name = span.get("name")
        match = _METHOD_PREFIX.match(name) if isinstance(name, str) else None
        if match:
            candidate = match.group(2)
        else:
            url = request.get("url")
            if isinstance(url, str) and url:
                candidate = url
            else:
                candidate = str(name or "")

    # Span names often contain a whole request target such as
    # ``GET /orders?token=...``. The query is rendered separately where the
    # selected redaction option applies, so keep only the path in the summary.
    try:
        parts = urlsplit(candidate)
        if parts.scheme or parts.netloc:
            return parts.path or "/"
        return parts.path or candidate.split("?", 1)[0].split("#", 1)[0]
    except ValueError:
        return candidate.split("?", 1)[0].split("#", 1)[0]


def _redact_url(value: str, hidden: set[str]) -> str:
    try:
        parts = urlsplit(value)
        if parts.scheme or parts.netloc:
            netloc = parts.netloc.rsplit("@", 1)[-1]
            query = "" if "query" in hidden else parts.query
            return urlunsplit((parts.scheme, netloc, parts.path, query, ""))
    except ValueError:
        value = value.split("#", 1)[0]
        if "query" in hidden:
            value = value.split("?", 1)[0]
        return re.sub(r"(?<=://)[^/?#@]*@", "", value, count=1)

    value = value.split("#", 1)[0]
    if "query" in hidden:
        value = value.split("?", 1)[0]
    return value


def _redact_embedded_urls(value: str, hidden: set[str]) -> str:
    def redact(match: re.Match[str]) -> str:
        token = match.group()
        trailing = token[len(token.rstrip(".,;:!?")):]
        token = token.rstrip(".,;:!?")
        for opening, closing in (("(", ")"), ("[", "]"), ("{", "}")):
            while token.endswith(closing) and token.count(closing) > token.count(opening):
                token = token[:-1]
                trailing = closing + trailing
        return _redact_url(token, hidden) + trailing

    return _URL_IN_TEXT.sub(redact, value)


def _redact_error_fields(value: str, hidden: set[str]) -> str:
    selected_keys = []
    if "authorization" in hidden:
        selected_keys.extend(_AUTH_HEADERS)
    if "cookies" in hidden:
        selected_keys.extend(_COOKIE_HEADERS)
    if "user_agent" in hidden:
        selected_keys.extend(_USER_AGENT_HEADERS)
    if "client_address" in hidden:
        selected_keys.extend(_CLIENT_ADDRESS_KEYS)
        selected_keys.append("client_address")
    if not selected_keys:
        return value

    all_keys = "|".join(re.escape(key) for key in sorted(_ERROR_FIELD_KEYS, key=len, reverse=True))
    delimiters = rf"(?=(?:[,;]\s*(?:{all_keys})\b\s*[:=])|[\r\n}}\]]|$)"
    for key in selected_keys:
        pattern = re.compile(
            rf"(?i)(\b{re.escape(key)}\b\s*[:=]\s*)(\"[^\"]*\"|'[^']*'|.*?){delimiters}"
        )

        def replace(match: re.Match[str]) -> str:
            original = match.group(2)
            if original.startswith('"') and original.endswith('"'):
                replacement = '"[已隐藏]"'
            elif original.startswith("'") and original.endswith("'"):
                replacement = "'[已隐藏]'"
            else:
                replacement = "[已隐藏]"
            return match.group(1) + replacement

        value = pattern.sub(replace, value)
    return value


def _redact_error_message(message: str, hidden: set[str]) -> str:
    return _redact_embedded_urls(_redact_error_fields(message, hidden), hidden)


def _display_span_name(name: Any, hidden: set[str]) -> str:
    """Remove URL credentials and optionally query data from visible span names."""
    if not isinstance(name, str):
        return str(name or "未命名 Span")
    match = _METHOD_PREFIX.match(name)
    method_prefix, target = (match.group(1) + " ", match.group(2)) if match else ("", name)
    return method_prefix + _redact_url(target, hidden)


def _query_rows(query: Any, hidden: set[str]) -> str:
    if "query" in hidden:
        return '<p class="redacted">查询参数已隐藏</p>'
    if not isinstance(query, list) or not query:
        return '<p class="empty">未采集到查询参数</p>'
    rows = []
    for item in query:
        if isinstance(item, dict):
            name, value = item.get("name", ""), item.get("value", "")
            rows.append(f"<dt>{_escape(name)}</dt><dd>{_escape(value)}</dd>")
    return '<dl class="fields">' + "".join(rows) + "</dl>" if rows else '<p class="empty">未采集到查询参数</p>'


def _client_address(span: dict[str, Any], attributes: dict[str, Any]) -> Any:
    for key in _CLIENT_ADDRESS_KEYS:
        if key in attributes:
            return attributes[key]
        if key in span:
            return span[key]
    resource = span.get("resource_attributes", span.get("resource", {}))
    if isinstance(resource, dict):
        for key in _CLIENT_ADDRESS_KEYS:
            if key in resource:
                return resource[key]
    return None


def _user_agent(span: dict[str, Any], attributes: dict[str, Any], headers: dict[str, str]) -> Any:
    for name, value in headers.items():
        if name.casefold() == "user-agent":
            return value
    for key in _USER_AGENT_KEYS:
        if key in attributes:
            return attributes[key]
        if key in span:
            return span[key]
    return None


def _request_section(span: dict[str, Any], attributes: dict[str, Any], hidden: set[str]) -> str:
    request, response = _http_data(span, attributes)
    method = request.get("method", span.get("http_method", ""))
    method = str(method).strip().upper() if method else ""
    route = _route(span, method, request)
    summary = " ".join(part for part in (method, route) if part).strip() or "未采集到请求信息"

    url = request.get("url")
    clean_url = ""
    if isinstance(url, str) and url:
        try:
            parts = urlsplit(url)
            netloc = parts.netloc.rsplit("@", 1)[-1]
            clean_url = urlunsplit((parts.scheme, netloc, parts.path, "", ""))
        except ValueError:
            clean_url = url.split("?", 1)[0]

    request_headers = _request_headers(span, attributes, request)
    response_headers = _response_headers(attributes, response)
    body = request.get("body", "")
    if "request_body" in hidden:
        body_content = "<p class=\"redacted\">请求体已隐藏</p>" if body not in (None, "") else '<p class="empty">未采集到请求体</p>'
    elif body not in (None, ""):
        body_content = f'<pre class="body">{_escape(body)}</pre>'
    else:
        body_content = '<p class="empty">未采集到请求体</p>'

    address = _client_address(span, attributes)
    if address is None:
        address_content = '<p class="empty">未采集到客户端地址</p>'
    elif "client_address" in hidden:
        address_content = '<p class="redacted">客户端地址已隐藏</p>'
    else:
        address_content = f'<p>{_escape(address)}</p>'

    user_agent = _user_agent(span, attributes, request_headers)
    if user_agent is None:
        user_agent_content = '<p class="empty">未采集到 User-Agent</p>'
    elif "user_agent" in hidden:
        user_agent_content = '<p class="redacted">User-Agent 已隐藏</p>'
    else:
        user_agent_content = f'<p>{_escape(user_agent)}</p>'

    status = response.get("status", span.get("http_status_code", attributes.get(
        "http.response.status_code", attributes.get("http.status_code"))))
    status_text = f"HTTP {status}" if status not in (None, "") else "未采集到响应状态"
    url_content = f'<p class="request-url">{_escape(clean_url)}</p>' if clean_url else '<p class="empty">未采集到目标 URL</p>'
    return (
        '<section class="request-info"><h4>请求信息</h4>'
        f'<p class="request-summary">{_escape(summary)}</p>{url_content}'
        f'<p class="response-status">{_escape(status_text)}</p>'
        + '<h5>请求头</h5>' + _header_rows(request_headers, hidden)
        + '<h5>查询参数</h5>' + _query_rows(request.get("query", []), hidden)
        + '<h5>请求体</h5>' + body_content
        + '<h5>客户端地址</h5>' + address_content
        + '<h5>User-Agent</h5>' + user_agent_content
        + '<h5>响应头</h5>' + _header_rows(response_headers, hidden)
        + '</section>'
    )


def _span_error(span: dict[str, Any], attributes: dict[str, Any], hidden: set[str]) -> str | None:
    message = span.get("error_message")
    status = span.get("status")
    if not isinstance(status, dict):
        status = {}
    if not message:
        message = status.get("message", attributes.get("exception.message", attributes.get("error.message")))
    status_code = span.get("status_code", status.get("code"))
    http_status = span.get("http_status_code", attributes.get("http.response.status_code", attributes.get("http.status_code")))
    try:
        is_http_error = int(http_status) >= 500
    except (TypeError, ValueError):
        is_http_error = False
    try:
        is_status_error = int(status_code) == 2
    except (TypeError, ValueError):
        is_status_error = False
    if not span.get("error") and not is_http_error and not is_status_error and not message:
        return None
    if message:
        return _redact_error_message(str(message), hidden)
    error_type = span.get("exception_type", span.get("error_type", attributes.get("exception.type", attributes.get("error.type"))))
    if error_type:
        return str(error_type)
    if is_http_error:
        return f"HTTP {http_status} 响应错误"
    return "此 Span 标记为错误"


def _span_level(span: dict[str, Any], by_id: dict[str, dict[str, Any]]) -> int:
    level = 0
    parent_id = span.get("parent_span_id")
    seen = {str(span.get("span_id", ""))}
    while parent_id and parent_id in by_id and parent_id not in seen and level < 12:
        seen.add(parent_id)
        level += 1
        parent_id = by_id[parent_id].get("parent_span_id")
    return level


def _timeline_item(span: dict[str, Any], by_id: dict[str, dict[str, Any]], origin: int | None,
                   hidden: set[str]) -> str:
    attributes = _attributes(span)
    start = _timestamp(span.get("start_time_unix_nano"))
    end = _timestamp(span.get("end_time_unix_nano"))
    duration = _duration_ms(start, end)
    relative = f"+{(start - origin) / 1_000_000:.2f} ms" if start is not None and origin is not None else "时间未知"
    duration_text = f"{duration:.2f} ms" if duration is not None else "耗时未知"
    name = _display_span_name(span.get("name"), hidden)
    span_id = str(span.get("span_id", ""))
    parent_id = span.get("parent_span_id")
    level = _span_level(span, by_id)
    error = _span_error(span, attributes, hidden)
    error_class = " has-error" if error else ""
    parent_text = f'父 Span <code>{_escape(parent_id)}</code>' if parent_id else "根 Span"
    request = _request_section(span, attributes, hidden)
    error_content = (f'<section class="error-summary"><h4>错误摘要</h4><p>{_escape(error)}</p></section>'
                     if error else "")
    note_items = []
    span_notes = span.get("span_notes")
    if isinstance(span_notes, list):
        for note in span_notes:
            if not isinstance(note, dict) or not isinstance(note.get("body"), str) or not note["body"].strip():
                continue
            created_at = _escape(note.get("created_at") or "时间未知")
            updated_at = _escape(note.get("updated_at") or "时间未知")
            note_items.append(
                f'<li><p class="span-note-body">{_escape(_redact_error_message(note["body"], hidden))}</p>'
                f'<p class="span-note-meta">创建于 {created_at} · 更新于 {updated_at}</p></li>'
            )
    note_content = ('<section class="span-note-section"><h4>排查注释</h4>'
                    f'<ul class="span-notes">{"".join(note_items)}</ul></section>' if note_items else "")
    return (
        f'<article class="timeline-item{error_class}" data-span-id="{_escape(span_id)}" '
        f'data-parent-span-id="{_escape(parent_id or "")}" style="--level:{level}">'
        '<div class="timeline-marker" aria-hidden="true"></div>'
        '<div class="span-card"><div class="span-heading">'
        f'<h3>{_escape(name)}</h3><span class="span-duration">{_escape(duration_text)}</span></div>'
        f'<p class="span-meta">{_escape(span.get("service", "Unknown service"))} · '
        f'{_escape(relative)} · {_escape(_utc_time(start))}</p>'
        f'<p class="span-link">{parent_text} · Span ID <code>{_escape(span_id)}</code></p>'
        f'{error_content}{note_content}{request}</div></article>'
    )


def render_trace_report(trace_id: str, spans: list[dict[str, Any]], hidden_fields: Iterable[str] | None = None) -> str:
    """Return a script-free HTML document containing the selected trace spans."""
    hidden = set(normalize_hidden_fields(hidden_fields))
    ordered = sorted(spans, key=lambda span: (
        _timestamp(span.get("start_time_unix_nano")) is None,
        _timestamp(span.get("start_time_unix_nano")) or 0,
        str(span.get("span_id", "")),
    ))
    starts = [_timestamp(span.get("start_time_unix_nano")) for span in ordered]
    valid_starts = [value for value in starts if value is not None]
    origin = min(valid_starts) if valid_starts else None
    by_id = {str(span.get("span_id", "")): span for span in ordered if span.get("span_id")}
    errors = [(span, _span_error(span, _attributes(span), hidden)) for span in ordered]
    errors = [(span, message) for span, message in errors if message]
    first = _utc_time(min(valid_starts)) if valid_starts else "时间未知"
    last_end_values = [_timestamp(span.get("end_time_unix_nano")) for span in ordered]
    valid_ends = [value for value in last_end_values if value is not None]
    total_duration = (max(valid_ends) - min(valid_starts)) / 1_000_000 if valid_ends and valid_starts else None
    total_text = f"{total_duration:.2f} ms" if total_duration is not None else "耗时未知"
    hidden_text = "、".join(_FIELD_LABELS[key] for key in _FIELD_LABELS if key in hidden) or "无"
    timeline = "".join(_timeline_item(span, by_id, origin, hidden) for span in ordered)
    if not timeline:
        timeline = '<p class="empty">此链路没有可展示的 Span。</p>'
    error_rows = "".join(
        f'<li><strong>{_escape(_display_span_name(span.get("name") or span.get("span_id", "未知 Span"), hidden))}</strong>'
        f'<span>{_escape(message)}</span></li>' for span, message in errors
    ) or '<li class="empty">未发现已标记的错误 Span。</li>'
    trace_identifier = _escape(trace_id)
    return f'''<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>链路排查报告 · {trace_identifier}</title>
<style>
:root {{ color-scheme: light; font-family: Inter, "Microsoft YaHei", sans-serif; color: #1e2932; background: #f4f7f8; }}
* {{ box-sizing: border-box; }}
body {{ max-width: 1120px; margin: 0 auto; padding: 32px 22px 56px; }}
header {{ padding: 24px; border: 1px solid #d8e2e6; border-radius: 12px; background: #fff; }}
h1 {{ margin: 0 0 8px; font-size: 25px; }}
h2 {{ margin: 0 0 16px; font-size: 18px; }}
h3 {{ margin: 0; font-size: 15px; overflow-wrap: anywhere; }}
h4 {{ margin: 16px 0 8px; font-size: 13px; }}
h5 {{ margin: 12px 0 5px; font-size: 11px; color: #536873; }}
p {{ margin: 5px 0; overflow-wrap: anywhere; }}
.trace-id {{ color: #526773; font: 12px ui-monospace, monospace; overflow-wrap: anywhere; }}
.overview {{ display: flex; flex-wrap: wrap; gap: 8px 22px; margin-top: 16px; color: #415762; font-size: 13px; }}
.hidden-fields {{ margin-top: 12px; color: #687d86; font-size: 12px; }}
.error-overview {{ margin: 22px 0; padding: 18px 20px; border: 1px solid #f0cccc; border-radius: 10px; background: #fffafa; }}
.error-overview ul {{ display: grid; gap: 8px; margin: 0; padding-left: 20px; }}
.error-overview li {{ display: flex; flex-wrap: wrap; gap: 6px 12px; font-size: 13px; }}
.error-overview li strong {{ color: #8d3131; }}
.timeline {{ position: relative; display: grid; gap: 12px; }}
.timeline-item {{ position: relative; display: grid; grid-template-columns: 18px minmax(0, 1fr); gap: 10px; margin-left: calc(var(--level) * 20px); }}
.timeline-item::before {{ position: absolute; top: 16px; bottom: -14px; left: 8px; width: 1px; background: #cfdbdf; content: ""; }}
.timeline-item:last-child::before {{ display: none; }}
.timeline-marker {{ position: relative; z-index: 1; width: 11px; height: 11px; margin: 15px auto 0; border: 2px solid #398d86; border-radius: 50%; background: #f4f7f8; }}
.has-error .timeline-marker {{ border-color: #bf4b4b; background: #fff; }}
.span-card {{ min-width: 0; padding: 14px 16px; border: 1px solid #d8e2e6; border-radius: 9px; background: #fff; }}
.has-error .span-card {{ border-left: 3px solid #bf4b4b; }}
.span-heading {{ display: flex; flex-wrap: wrap; align-items: baseline; justify-content: space-between; gap: 6px 14px; }}
.span-duration, .span-meta, .span-link {{ color: #617680; font-size: 11px; }}
.span-link code, code {{ color: #46616d; font: 11px ui-monospace, monospace; overflow-wrap: anywhere; }}
.request-summary {{ margin-top: 10px; font-weight: 650; }}
.request-url {{ color: #516874; font: 12px ui-monospace, monospace; }}
.response-status {{ color: #516874; font-size: 11px; }}
.fields {{ display: grid; grid-template-columns: minmax(100px, 180px) minmax(0, 1fr); gap: 5px 12px; margin: 0; font-size: 12px; }}
.fields dt {{ color: #687d86; overflow-wrap: anywhere; }}
.fields dd {{ margin: 0; white-space: pre-wrap; overflow-wrap: anywhere; font-family: ui-monospace, monospace; }}
.header-fields {{ max-width: 880px; }}
.body {{ max-height: 320px; overflow: auto; margin: 0; padding: 10px; border-radius: 5px; background: #f2f5f6; white-space: pre-wrap; overflow-wrap: anywhere; font-size: 12px; }}
.error-summary {{ margin-top: 12px; padding: 10px 12px; border-radius: 6px; background: #fff0f0; color: #812f2f; font-size: 12px; }}
.error-summary h4 {{ margin: 0 0 5px; }}
.span-note-section {{ margin-top: 12px; padding: 10px 12px; border-radius: 6px; background: #f0f7f6; color: #294b49; font-size: 12px; }}
.span-note-section h4 {{ margin: 0 0 7px; }}
.span-notes {{ display: grid; gap: 8px; margin: 0; padding-left: 18px; }}
.span-note-body {{ white-space: pre-wrap; }}
.span-note-meta {{ color: #617680; font-size: 11px; }}
.redacted {{ color: #72858c; font-style: italic; font-size: 12px; }}
.empty {{ color: #82939a; font-size: 12px; }}
@media (max-width: 620px) {{ body {{ padding: 16px 10px 32px; }} .fields {{ grid-template-columns: 1fr; gap: 2px; }} .fields dd {{ margin-bottom: 6px; }} }}
@media print {{ :root {{ background: #fff; }} body {{ max-width: none; padding: 0; }} .span-card, header, .error-overview {{ break-inside: avoid; }} }}
</style>
</head>
<body>
<header>
  <h1>链路排查报告</h1>
  <p class="trace-id">Trace ID：{trace_identifier}</p>
  <div class="overview"><span>Span 数：{len(ordered)}</span><span>错误数：{len(errors)}</span><span>开始时间：{_escape(first)}</span><span>链路耗时：{_escape(total_text)}</span></div>
  <p class="hidden-fields">已隐藏字段：{_escape(hidden_text)}</p>
</header>
<section class="error-overview"><h2>错误摘要</h2><ul>{error_rows}</ul></section>
<main><h2>时间线</h2><div class="timeline">{timeline}</div></main>
</body>
</html>'''


__all__ = ["DEFAULT_HIDDEN_FIELDS", "SHARE_FIELD_OPTIONS", "normalize_hidden_fields", "render_trace_report"]
