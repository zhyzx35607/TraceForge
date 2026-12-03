"""Turn TraceForge's existing Chrome Trace Event input into a shareable report."""

from __future__ import annotations

import html
from collections import defaultdict
from pathlib import Path
from typing import Any

from ..profile import Span, ingest, iter_events

_MESSAGE_KEYS = {"message", "msg", "log", "text", "error", "detail", "description"}
_ERROR_WORDS = ("error", "exception", "failed", "failure")
_FAILED_VALUES = {"error", "failed", "failure", "false", "timeout", "timed_out"}


def _event_key(event: dict[str, Any], sequence: int) -> tuple[str, str]:
    args = event.get("args") if isinstance(event.get("args"), dict) else {}
    return (str(args.get("trace_id", event.get("trace_id", "default"))),
            str(args.get("span_id", event.get("id", f"event-{sequence}"))))


def _messages(value: Any, key: str = "") -> list[str]:
    found: list[str] = []
    if isinstance(value, dict):
        for name, item in value.items():
            if name.casefold() in _MESSAGE_KEYS and isinstance(item, (str, int, float)):
                text = str(item).strip()
                if text:
                    found.append(text)
            elif isinstance(item, (dict, list)):
                found.extend(_messages(item, name))
    elif isinstance(value, list):
        for item in value:
            found.extend(_messages(item, key))
    return list(dict.fromkeys(found))


def _locations(value: Any) -> list[str]:
    found: list[str] = []

    def visit(item: Any) -> None:
        if isinstance(item, dict):
            keys = {str(key).casefold(): val for key, val in item.items()}
            path = next((keys[key] for key in ("file", "filename", "path", "source", "url")
                         if isinstance(keys.get(key), str) and keys[key]), None)
            line = next((keys[key] for key in ("line", "lineno", "line_number")
                         if isinstance(keys.get(key), (int, str)) and str(keys[key]).isdigit()), None)
            column = next((keys[key] for key in ("column", "col", "column_number")
                           if isinstance(keys.get(key), (int, str)) and str(keys[key]).isdigit()), None)
            if path:
                location = str(path)
                if line is not None:
                    location += f":{line}"
                    if column is not None:
                        location += f":{column}"
                found.append(location)
            for child in item.values():
                if isinstance(child, (dict, list)):
                    visit(child)
        elif isinstance(item, list):
            for child in item:
                visit(child)

    visit(value)
    return list(dict.fromkeys(found))


def _explicit_outcome(event: dict[str, Any]) -> str | None:
    args = event.get("args") if isinstance(event.get("args"), dict) else {}
    for source in (event, args):
        for key in ("outcome", "status", "result"):
            value = source.get(key)
            if isinstance(value, (str, int, float)) and str(value).strip():
                return f"{key}: {value}"
    return None


def _is_error(event: dict[str, Any], messages: list[str]) -> bool:
    args = event.get("args") if isinstance(event.get("args"), dict) else {}
    label = " ".join((str(event.get("name", "")), str(event.get("cat", "")))).casefold()
    if any(word in label for word in _ERROR_WORDS):
        return True
    if any(key in args for key in ("error", "exception")):
        return True
    status = args.get("status", event.get("status"))
    if status is False or (isinstance(status, str) and status.casefold() in _FAILED_VALUES):
        return True
    return any("exception" in message.casefold() or message.casefold().startswith("error:")
               for message in messages)


def _error_details(event: dict[str, Any], messages: list[str]) -> list[str]:
    args = event.get("args") if isinstance(event.get("args"), dict) else {}
    details: list[str] = []
    for source in (event, args):
        for key in ("error", "exception"):
            value = source.get(key)
            if isinstance(value, str) and value.strip():
                details.append(value.strip())
            elif isinstance(value, (dict, list)):
                details.extend(_messages(value))
    return list(dict.fromkeys(details or messages))


def _format_duration(duration_us: float) -> str:
    if duration_us >= 1_000_000:
        return f"{duration_us / 1_000_000:.2f} s"
    if duration_us >= 1_000:
        return f"{duration_us / 1_000:.2f} ms"
    return f"{duration_us:g} µs"


def _node(span: Span, records: list[dict[str, Any]], slow_us: float) -> dict[str, Any]:
    messages: list[str] = []
    locations: list[str] = []
    errors: list[str] = []
    outcomes: list[str] = []
    for event in records:
        event_messages = _messages(event)
        messages.extend(event_messages)
        locations.extend(_locations(event))
        outcome = _explicit_outcome(event)
        if outcome:
            outcomes.append(outcome)
        if _is_error(event, event_messages):
            errors.extend(_error_details(event, event_messages))
    messages = list(dict.fromkeys(messages))
    locations = list(dict.fromkeys(locations))
    errors = list(dict.fromkeys(errors))
    return {
        "trace_id": span.trace_id,
        "span_id": span.span_id,
        "parent_id": span.parent_id,
        "name": span.name,
        "component": span.component,
        "start_us": span.start_us,
        "duration_us": span.duration_us,
        "end_us": span.start_us + span.duration_us,
        "duration": _format_duration(span.duration_us),
        "slow": span.duration_us >= slow_us,
        "messages": messages,
        "error": bool(errors) or any(_is_error(event, _messages(event)) for event in records),
        "error_messages": errors,
        "locations": locations,
        "recorded_outcomes": outcomes,
        "children": [],
    }


def build_report(trace: str | Path, *, slow_ms: float = 500.0) -> dict[str, Any]:
    """Load a Chrome Trace Event file through TraceForge's existing profile reader."""
    if slow_ms < 0:
        raise ValueError("slow_ms must be non-negative")
    source = Path(trace)
    events = list(iter_events(source))
    spans, diagnostics = ingest(source)
    by_span: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    outcome_events: list[tuple[float, int, str]] = []
    for sequence, event in enumerate(events):
        key = _event_key(event, sequence)
        by_span[key].append(event)
        outcome = _explicit_outcome(event)
        if outcome:
            timestamp = event.get("ts", sequence)
            if isinstance(timestamp, (int, float)) and not isinstance(timestamp, bool):
                if event.get("ph") == "X":
                    timestamp += event["dur"]
                outcome_events.append((float(timestamp), sequence, outcome))

    threshold_us = slow_ms * 1_000
    nodes = {_key(span): _node(span, by_span.get(_key(span), []), threshold_us) for span in spans}
    roots: list[dict[str, Any]] = []
    for node in nodes.values():
        parent_key = (node["trace_id"], node["parent_id"]) if node["parent_id"] else None
        parent = nodes.get(parent_key) if parent_key else None
        if parent is None or parent is node:
            roots.append(node)
        else:
            parent["children"].append(node)

    def sort_tree(items: list[dict[str, Any]]) -> None:
        items.sort(key=lambda item: (item["start_us"], item["name"], item["span_id"]))
        for item in items:
            sort_tree(item["children"])

    sort_tree(roots)
    reachable: set[tuple[str, str]] = set()

    def mark_reachable(items: list[dict[str, Any]]) -> None:
        for item in items:
            key = (item["trace_id"], item["span_id"])
            if key not in reachable:
                reachable.add(key)
                mark_reachable(item["children"])

    mark_reachable(roots)
    # Broken parent cycles have no natural root; retain them as visibly separate entries.
    for key, node in nodes.items():
        if key not in reachable:
            node["children"] = []
            roots.append(node)
            reachable.add(key)
    sort_tree(roots)

    errors = [node for node in nodes.values() if node["error"]]
    explicit = max(outcome_events, default=None)
    if explicit:
        outcome = explicit[2]
    elif errors:
        outcome = "error event recorded"
    else:
        outcome = "not recorded"
    return {
        "source": source.name,
        "trace_ids": sorted({span.trace_id for span in spans}),
        "outcome": outcome,
        "outcome_recorded": bool(explicit or errors),
        "span_count": len(spans),
        "error_count": len(errors),
        "slow_count": sum(node["slow"] for node in nodes.values()),
        "slow_ms": slow_ms,
        "timeline": roots,
        "diagnostics": diagnostics,
        "summary": render_text({
            "source": source.name,
            "trace_ids": sorted({span.trace_id for span in spans}),
            "outcome": outcome,
            "span_count": len(spans),
            "error_count": len(errors),
            "slow_count": sum(node["slow"] for node in nodes.values()),
            "slow_ms": slow_ms,
            "timeline": roots,
            "diagnostics": diagnostics,
        }),
    }


def _key(span: Span) -> tuple[str, str]:
    return span.trace_id, span.span_id


def _walk(items: list[dict[str, Any]], depth: int = 0):
    for item in sorted(items, key=lambda value: (value["start_us"], value["name"], value["span_id"])):
        yield item, depth
        yield from _walk(item["children"], depth + 1)


def render_text(report: dict[str, Any]) -> str:
    """Render a compact plain-text summary of the recorded timeline."""
    trace_ids = ", ".join(report.get("trace_ids", [])) or "unknown"
    lines = [
        f"Incident report: {report.get('source', 'trace')}",
        f"Trace ID(s): {trace_ids}",
        f"Recorded outcome: {report.get('outcome', 'not recorded')}",
        (f"Spans: {report.get('span_count', 0)} · Errors: {report.get('error_count', 0)} · "
         f"Slow spans: {report.get('slow_count', 0)} (threshold {report.get('slow_ms', 500):g} ms)"),
        "",
        "Timeline:",
    ]
    for node, depth in _walk(report.get("timeline", [])):
        flags = " [ERROR]" if node["error"] else ""
        flags += " [SLOW]" if node["slow"] else ""
        lines.append(f"{'  ' * depth}- {node['name']} ({node['duration']}){flags} [{node['span_id']}]")
        for location in node["locations"]:
            lines.append(f"{'  ' * (depth + 1)}at {location}")
        for message in node["messages"]:
            lines.append(f"{'  ' * (depth + 1)}{message}")
    if report.get("diagnostics"):
        lines.extend(("", "Trace diagnostics:"))
        lines.extend(f"- {message}" for message in report["diagnostics"])
    return "\n".join(lines)


def _render_item(node: dict[str, Any], counter: list[int]) -> str:
    counter[0] += 1
    token = f"span-{counter[0]}"
    classes = ["timeline-item"]
    if node["slow"]:
        classes.append("slow")
    if node["error"]:
        classes.append("error")
    search = " ".join((node["name"], node["component"], node["span_id"], *node["messages"],
                       *node["error_messages"], *node["locations"])).casefold()
    content = [
        f'<li id="{token}" class="{" ".join(classes)}" data-search="{html.escape(search, quote=True)}">',
        '<div class="span-line">',
        f'<input class="excerpt-select" type="checkbox" aria-label="Select {html.escape(node["name"], quote=True)}">',
        f'<span class="span-name">{html.escape(node["name"])}</span>',
        f'<span class="component">{html.escape(node["component"])}</span>',
        f'<span class="span-duration">{html.escape(node["duration"])}</span>',
        f'<code>{html.escape(node["span_id"])}</code>',
        '</div>',
    ]
    for location in node["locations"]:
        content.append(f'<div class="location">Location: {html.escape(location)}</div>')
    for message in node["messages"]:
        content.append(f'<div class="message">{html.escape(message)}</div>')
    if node["error"]:
        labels = node["error_messages"] or ["Error recorded in this span"]
        content.extend(f'<div class="error-message">{html.escape(label)}</div>' for label in labels)
    if node["recorded_outcomes"]:
        content.append(f'<div class="message">Recorded: {html.escape(node["recorded_outcomes"][-1])}</div>')
    if node["children"]:
        content.append('<ul class="timeline">')
        content.extend(_render_item(child, counter) for child in node["children"])
        content.append('</ul>')
    content.append('</li>')
    return "".join(content)


def render_html(report: dict[str, Any]) -> str:
    """Render a self-contained, searchable HTML report with selectable excerpts."""
    counter = [0]
    timeline = "".join(_render_item(node, counter) for node in report.get("timeline", []))
    summary = html.escape(report.get("summary") or render_text(report))
    trace_ids = ", ".join(report.get("trace_ids", [])) or "unknown"
    outcome = html.escape(str(report.get("outcome", "not recorded")))
    source = html.escape(str(report.get("source", "trace")))
    return f'''<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Incident report · {source}</title>
<style>
:root{{color-scheme:dark;--bg:#10151b;--panel:#171f28;--line:#2b3742;--text:#e7edf2;--muted:#9aa9b5;--cyan:#62d6e5;--red:#ff8585;--amber:#f2c56c}}
*{{box-sizing:border-box}}body{{margin:0;background:var(--bg);color:var(--text);font:15px/1.5 system-ui,sans-serif}}
main{{max-width:1120px;margin:32px auto;padding:0 22px}}h1{{margin:0 0 6px;font-size:28px}}h2{{font-size:18px;margin:26px 0 10px}}
.subtitle,.meta,.component,code{{color:var(--muted)}}.summary,.toolbar,.report-text{{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:16px}}
.summary{{display:flex;gap:24px;flex-wrap:wrap;margin:20px 0}}.summary strong{{display:block;color:var(--muted);font-size:12px;text-transform:uppercase;letter-spacing:.08em}}.summary span{{font-weight:650}}
.outcome{{color:var(--red)}}.toolbar{{display:flex;gap:10px;align-items:center;flex-wrap:wrap}}input[type=search]{{flex:1;min-width:220px;background:#0d1217;color:var(--text);border:1px solid var(--line);border-radius:6px;padding:10px}}
button{{background:#163942;color:var(--cyan);border:1px solid #28606b;border-radius:6px;padding:9px 13px;cursor:pointer}}button:hover{{filter:brightness(1.2)}}
ul.timeline{{list-style:none;margin:10px 0 0;padding:0 0 0 22px;border-left:1px solid var(--line)}}li.timeline-item{{list-style:none;margin:8px 0;padding:10px 12px;border:1px solid var(--line);border-radius:7px;background:#131a21}}li.timeline-item[hidden]{{display:none}}
.span-line{{display:flex;gap:12px;align-items:center;flex-wrap:wrap}}.span-name{{font-weight:650}}.component{{font-size:12px}}.span-duration{{font-variant-numeric:tabular-nums;margin-left:auto}}
li.slow{{border-left:3px solid var(--amber)}}li.error{{border-left:3px solid var(--red)}}.error-message{{color:var(--red);margin:5px 0 0 25px}}.location,.message{{color:var(--muted);margin:5px 0 0 25px;overflow-wrap:anywhere}}.location{{color:var(--cyan)}}
.report-text{{white-space:pre-wrap;overflow:auto;color:#c4d1d9}}.help{{color:var(--muted);font-size:13px}}
</style>
<main>
<h1>Incident report</h1><div class="subtitle">{source} · Trace ID(s): {html.escape(trace_ids)}</div>
<section class="summary" aria-label="Trace summary">
<div><strong>Recorded outcome</strong><span class="outcome">{outcome}</span></div>
<div><strong>Spans</strong><span>{report.get('span_count', 0)}</span></div>
<div><strong>Error spans</strong><span>{report.get('error_count', 0)}</span></div>
<div><strong>Slow spans</strong><span>{report.get('slow_count', 0)} · &gt;= {report.get('slow_ms', 500):g} ms</span></div>
</section>
<h2>Timeline</h2><div class="toolbar"><input id="search" type="search" placeholder="Search spans and messages" aria-label="Search spans and messages"><button id="copy">Copy selected excerpt</button><button id="select-errors">Select errors</button></div>
<p class="help">Select spans to share a focused excerpt. Slow spans are highlighted from their measured trace duration.</p>
<ul class="timeline">{timeline}</ul>
<h2>Selected excerpt</h2><textarea id="excerpt" class="report-text" rows="5" style="width:100%" aria-label="Selected excerpt"></textarea>
<h2>Plain-text summary</h2><pre class="report-text">{summary}</pre>
</main>
<script>
const search=document.querySelector('#search');
search.addEventListener('input',()=>{{const q=search.value.trim().toLocaleLowerCase();const items=[...document.querySelectorAll('.timeline-item')];items.forEach(item=>item.hidden=!!q&&!item.dataset.search.includes(q));if(q)items.filter(item=>!item.hidden).forEach(item=>{{let parent=item.parentElement.closest('.timeline-item');while(parent){{parent.hidden=false;parent=parent.parentElement.closest('.timeline-item')}}}})}});
const selectedText=()=>[...document.querySelectorAll('.excerpt-select:checked')].map(box=>{{const item=box.closest('.timeline-item');return [item.querySelector('.span-name').textContent+' ('+item.querySelector('.span-duration').textContent+')',...item.querySelectorAll(':scope > .location,:scope > .message,:scope > .error-message')].map(line=>line.textContent).join('\\n  ')}}).join('\\n');
document.querySelectorAll('.excerpt-select').forEach(box=>box.addEventListener('change',()=>document.querySelector('#excerpt').value=selectedText()));
document.querySelector('#select-errors').addEventListener('click',()=>{{document.querySelectorAll('.timeline-item.error .excerpt-select').forEach(box=>box.checked=true);document.querySelector('#excerpt').value=selectedText()}});
document.querySelector('#copy').addEventListener('click',async()=>{{const text=selectedText();document.querySelector('#excerpt').value=text;if(!text)return;try{{await navigator.clipboard.writeText(text)}}catch{{document.querySelector('#excerpt').select();document.execCommand('copy')}}}});
</script></html>'''
