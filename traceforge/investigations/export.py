from __future__ import annotations

import math
from datetime import UTC, datetime
from html import escape
from urllib.parse import quote, urlsplit


def _text(value: object, fallback: str = "—") -> str:
    if value is None or value == "":
        return fallback
    if isinstance(value, (dict, list, tuple)):
        return ", ".join(map(str, value)) if isinstance(value, (list, tuple)) else str(value)
    return str(value)


def _timestamp(value: object) -> str:
    try:
        nanoseconds = int(value)
        return datetime.fromtimestamp(nanoseconds / 1_000_000_000, UTC).isoformat(timespec="milliseconds")
    except (TypeError, ValueError, OverflowError, OSError):
        return "—"


def _duration(value: object) -> str:
    try:
        nanoseconds = float(value)
        if not math.isfinite(nanoseconds) or nanoseconds < 0:
            return "—"
        return f"{nanoseconds / 1_000_000:.3f} ms"
    except (TypeError, ValueError, OverflowError):
        return "—"


def _source_url(span: dict) -> str:
    value = span.get("source_url")
    if not isinstance(value, str) or not value or "\\" in value:
        trace_id = span.get("trace_id")
        if isinstance(trace_id, str) and trace_id and all(char in "0123456789abcdefABCDEF" for char in trace_id):
            return f"/api/traces/{trace_id.lower()}"
        return ""
    try:
        parsed = urlsplit(value)
        if parsed.scheme in {"http", "https"} and parsed.netloc and parsed.username is None and parsed.password is None:
            return value
        if not parsed.scheme and value.startswith("/") and not value.startswith("//"):
            return value
    except ValueError:
        pass
    return ""


def _spans(investigation: dict) -> list[dict]:
    spans = investigation.get("spans", [])
    if not isinstance(spans, list):
        return []
    return [span for span in spans if isinstance(span, dict)]


def _error_text(span: dict) -> str:
    message = span.get("error_message")
    if not message and isinstance(span.get("error"), str):
        message = span["error"]
    if isinstance(message, str) and message.strip():
        result = message.strip()
    elif span.get("error"):
        result = "Error"
    else:
        result = "—"
    status = span.get("status_code")
    if status in (None, "", 0, "0"):
        status = span.get("status")
    if status not in (None, "", 0, "0"):
        result = f"{result} · status {status}" if result != "—" else f"status {status}"
    return result


def render_html(investigation: dict) -> str:
    """Render a standalone, script-free HTML snapshot of a saved investigation."""
    title = escape(_text(investigation.get("title"), "Trace investigation"))
    spans = _spans(investigation)
    rows = []
    for span in spans:
        trace_id = escape(_text(span.get("trace_id")))
        span_id = escape(_text(span.get("span_id")))
        service = escape(_text(span.get("service")))
        name = escape(_text(span.get("name")))
        started = escape(_timestamp(span.get("start_time_unix_nano")))
        duration = escape(_duration(span.get("duration_ns")))
        severity = escape(_text(span.get("severity"), "low"))
        labels = escape(_text(span.get("labels")))
        note = escape(_text(span.get("note")))
        error_text = escape(_error_text(span))
        source = _source_url(span)
        source_cell = (f'<a href="{escape(source, quote=True)}">Open trace</a>' if source
                       else '<span class="muted">Unavailable</span>')
        bookmarked = "Bookmarked" if span.get("bookmarked") else "—"
        rows.append(
            "<tr>"
            f"<td><code>{trace_id}</code><br><small>span <code>{span_id}</code></small></td>"
            f"<td><strong>{service}</strong><br>{name}</td>"
            f"<td>{started}<br><small>{duration}</small></td>"
            f"<td>{escape(bookmarked)}<br><small>{severity}</small></td>"
            f"<td>{labels}</td><td class=\"note\">{note}</td><td>{error_text}</td><td>{source_cell}</td>"
            "</tr>"
        )
    if not rows:
        rows.append('<tr><td colspan="8" class="muted">No spans selected.</td></tr>')
    owner = escape(_text(investigation.get("owner")))
    created = escape(_text(investigation.get("created_at")))
    updated = escape(_text(investigation.get("updated_at")))
    identifier = escape(_text(investigation.get("id")))
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title><style>
:root{{color-scheme:light dark;font:14px/1.5 system-ui,sans-serif;background:#111820;color:#e7edf3}}
body{{max-width:1280px;margin:32px auto;padding:0 20px}}h1{{font-size:24px;margin:0 0 8px}}.meta{{color:#aab7c4;margin-bottom:24px}}
.meta span{{margin-right:18px}}table{{border-collapse:collapse;width:100%;font-size:12px}}th,td{{border:1px solid #35414d;padding:9px;text-align:left;vertical-align:top}}
th{{background:#1b2732;color:#a9c5d4}}tr:nth-child(even){{background:#151f28}}small,.muted{{color:#9aabba}}code{{overflow-wrap:anywhere}}.note{{white-space:pre-wrap;min-width:150px}}
a{{color:#63d4c8}}@media(max-width:800px){{body{{margin:16px auto}}table{{display:block;overflow-x:auto;white-space:nowrap}}.note{{white-space:pre-wrap}}}}
</style></head><body><header><h1>{title}</h1><div class="meta">
<span>Owner: {owner}</span><span>Investigation: <code>{identifier}</code></span><span>Created: {created}</span><span>Updated: {updated}</span>
</div></header><main><table><thead><tr><th>Trace / span</th><th>Service / operation</th><th>Start / duration</th><th>Bookmark / severity</th><th>Labels</th><th>Note</th><th>Error / status</th><th>Source</th></tr></thead>
<tbody>{''.join(rows)}</tbody></table></main></body></html>"""


def _markdown_text(value: object, fallback: str = "—") -> str:
    text = _text(value, fallback).replace("\r\n", "\n").replace("\r", "\n")
    text = text.replace("\\", "\\\\")
    for char in "`*_{}[]()#+!|>":
        text = text.replace(char, "\\" + char)
    return text.replace("<", "&lt;").replace("\n", "<br>")


def _markdown_url(value: str) -> str:
    # Keep only web and app-relative URLs; encoding protects Markdown link syntax.
    return quote(value, safe="/:?=&%#-._~")


def render_markdown(investigation: dict) -> str:
    """Render a portable Markdown snapshot, escaping user-controlled text and URLs."""
    title = _markdown_text(investigation.get("title"), "Trace investigation")
    lines = [
        f"# {title}",
        "",
        f"- **Owner:** {_markdown_text(investigation.get('owner'))}",
        f"- **Investigation:** `{_markdown_text(investigation.get('id'))}`",
        f"- **Created:** {_markdown_text(investigation.get('created_at'))}",
        f"- **Updated:** {_markdown_text(investigation.get('updated_at'))}",
        "",
        "| Trace / span | Service / operation | Start | Duration | Severity | Bookmark | Labels | Error / status | Note | Source |",
        "| --- | --- | --- | ---: | --- | --- | --- | --- | --- | --- |",
    ]
    spans = _spans(investigation)
    if not spans:
        lines.append("| — | — | — | — | — | — | — | — | No spans selected | — |")
    for span in spans:
        error_text = _error_text(span)
        source = _source_url(span)
        source_cell = f"[Open trace]({_markdown_url(source)})" if source else "—"
        trace_id = _markdown_text(span.get("trace_id"))
        span_id = _markdown_text(span.get("span_id"))
        bookmark = "Yes" if span.get("bookmarked") else "No"
        cells = [
            f"`{trace_id}` / `{span_id}`",
            f"{_markdown_text(span.get('service'))} / {_markdown_text(span.get('name'))}",
            _markdown_text(_timestamp(span.get("start_time_unix_nano"))),
            _markdown_text(_duration(span.get("duration_ns"))),
            _markdown_text(span.get("severity"), "low"),
            bookmark,
            _markdown_text(span.get("labels")),
            _markdown_text(error_text),
            _markdown_text(span.get("note")),
            source_cell,
        ]
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"
