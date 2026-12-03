"""Self-contained HTML rendering for trace comparison reports."""

from __future__ import annotations

import html
import math
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit


def _text(value: Any) -> str:
    return html.escape(str(value if value is not None else "—"), quote=True)


def _number(value: Any, default: float = 0.0) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    value = float(value)
    return value if math.isfinite(value) else default


def _duration(value: Any) -> str:
    if value is None:
        return "—"
    return f"{_number(value):.2f} ms"


def _delta(value: Any) -> str:
    if value is None:
        return "new span"
    value = _number(value)
    return f"{'+' if value > 0 else ''}{value:.2f} ms"


def _change_label(value: Any, before: dict[str, Any] | None, after: dict[str, Any] | None) -> str:
    if value is not None:
        return _delta(value)
    return "new span" if before is None and after is not None else "removed span"


def _source_link(span: dict[str, Any] | None) -> str:
    if not span:
        return ""
    uri = span.get("source_uri")
    line = span.get("line")
    if not isinstance(uri, str) or not uri:
        return ""
    location = f"{Path(unquote(urlsplit(uri).path)).name}:{line}" if line is not None else Path(
        unquote(urlsplit(uri).path)
    ).name
    return f'<a class="source-link" href="{_text(uri)}" target="_blank" rel="noopener">{_text(location)} ↗</a>'


def _percentile_summary(values: Any) -> str:
    if not isinstance(values, dict) or not values:
        return "—"
    return " · ".join(f"{_text(key.removesuffix('_ms'))} {_duration(value)}"
                       for key, value in values.items())


def _trace_start(spans: list[dict[str, Any]]) -> float:
    return min((_number(span.get("start_ms")) for span in spans), default=0.0)


def _trace_end(spans: list[dict[str, Any]], start: float) -> float:
    return max((_number(span.get("end_ms"), _number(span.get("start_ms")) +
                        _number(span.get("duration_ms"))) - start for span in spans), default=0.0)


def _span_depth(spans: list[dict[str, Any]]) -> dict[str, int]:
    by_id = {str(span.get("span_id")): span for span in spans}
    depths: dict[str, int] = {}

    def depth(span_id: str, visiting: set[str]) -> int:
        if span_id in depths:
            return depths[span_id]
        if span_id in visiting:
            return 0
        span = by_id.get(span_id, {})
        parent = span.get("parent_span_id")
        if parent is None or str(parent) not in by_id:
            result = 0
        else:
            result = min(6, depth(str(parent), visiting | {span_id}) + 1)
        depths[span_id] = result
        return result

    for span_id in by_id:
        depth(span_id, set())
    return depths


def _bar(span: dict[str, Any] | None, *, start: float, scale: float, changed: bool,
         critical: bool, current: bool) -> str:
    if span is None:
        return '<span class="absent">not present</span>'
    span_start = _number(span.get("start_ms")) - start
    duration = max(0.0, _number(span.get("duration_ms")))
    left = max(0.0, min(100.0, span_start / scale * 100)) if scale > 0 else 0.0
    width = max(0.7, min(100.0 - left, duration / scale * 100)) if scale > 0 else 0.7
    classes = "bar " + ("current" if current else "baseline")
    if changed and current:
        classes += " regressed"
    if critical:
        classes += " critical"
    label = f"{span.get('name', 'span')} · {_duration(span.get('duration_ms'))}"
    return (f'<a class="{classes}" href="{_text(span.get("source_uri", ""))}" '
            f'title="{_text(label)}" style="left:{left:.3f}%;width:{width:.3f}%">'
            f'<span>{_text(label)}</span></a>')


def _timeline_rows(report: dict[str, Any]) -> tuple[str, float, float, int]:
    baseline = report.get("baseline", {})
    current = report.get("current", {})
    baseline_spans = baseline.get("spans", []) if isinstance(baseline, dict) else []
    current_spans = current.get("spans", []) if isinstance(current, dict) else []
    baseline_by_key = {span.get("match_key"): span for span in baseline_spans}
    current_by_key = {span.get("match_key"): span for span in current_spans}
    deltas = report.get("span_deltas", [])
    baseline_start, current_start = _trace_start(baseline_spans), _trace_start(current_spans)
    scale = max(_trace_end(baseline_spans, baseline_start), _trace_end(current_spans, current_start), 1.0)
    depths = {
        **_span_depth(baseline_spans),
        **_span_depth(current_spans),
    }
    baseline_critical = set(report.get("critical_path", {}).get("baseline", []))
    current_critical = set(report.get("critical_path", {}).get("current", []))
    rows = []
    for index, item in enumerate(deltas):
        key = item.get("match_key")
        before = item.get("baseline_span") or baseline_by_key.get(key)
        after = item.get("current_span") or current_by_key.get(key)
        delta_value = item.get("delta_ms")
        regressed = delta_value is not None and _number(delta_value) > 0
        critical = key in baseline_critical or key in current_critical
        anchor_span = after or before or {}
        depth = 0
        if before:
            depth = depths.get(str(before.get("span_id")), 0)
        elif after:
            depth = depths.get(str(after.get("span_id")), 0)
        name = item.get("name", anchor_span.get("name", key))
        service = item.get("service", anchor_span.get("service", "unknown"))
        baseline_id = before.get("span_id", "—") if before else "—"
        current_id = after.get("span_id", "—") if after else "—"
        badge = '<span class="critical-tag">critical path</span>' if critical else ""
        row_class = "timeline-row" + (" row-critical" if critical else "")
        rows.append(
            f'<div class="{row_class}" data-match="{_text(key)}">'
            f'<div class="span-label" style="--depth:{depth}"><strong>{_text(name)}</strong>'
            f'<small>{_text(service)} · IDs: {_text(baseline_id)} → {_text(current_id)}</small>{badge}'
            f'<span class="row-source">{_source_link(after) or _source_link(before)}</span></div>'
            f'<div class="track"><div class="track-inner">'
            f'{_bar(before, start=baseline_start, scale=scale, changed=regressed, critical=critical, current=False)}'
            f'</div></div>'
            f'<div class="track"><div class="track-inner">'
            f'{_bar(after, start=current_start, scale=scale, changed=regressed, critical=critical, current=True)}'
            f'</div></div>'
            f'<div class="row-delta {"positive" if regressed else ""}">'
            f'{_text(_change_label(delta_value, before, after))}</div>'
            f'</div>'
        )
    return "\n".join(rows), baseline_start, current_start, len(deltas)


def _regression_rows(report: dict[str, Any]) -> str:
    rows = []
    for index, item in enumerate(report.get("span_deltas", [])):
        delta = item.get("delta_ms")
        if delta is None:
            continue
        positive = _number(delta) > 0
        before = item.get("baseline_span") or {}
        after = item.get("current_span") or {}
        critical = item.get("critical_path")
        if critical is None:
            path = report.get("critical_path", {})
            key = item.get("match_key")
            critical = key in set(path.get("baseline", [])) | set(path.get("current", []))
        pct = item.get("delta_pct")
        pct_label = "—" if pct is None else f"{_number(pct):+.1f}%"
        critical_badge = '<span class="critical-tag">critical</span>' if critical else ""
        rows.append(
            f'<tr class="{"largest" if index == 0 and positive else ""}">'
            f'<td class="rank">{index + 1:02d}</td>'
            f'<td><strong>{_text(item.get("name", "span"))}</strong>'
            f'<small>{_text(item.get("service", "unknown"))}</small></td>'
            f'<td>{_duration(item.get("baseline_duration_ms"))}<small>{_source_link(before)}</small></td>'
            f'<td>{_duration(item.get("current_duration_ms"))}<small>{_source_link(after)}</small></td>'
            f'<td class="{"delta-up" if positive else "delta-down"}">{_text(_delta(delta))}'
            f'<small>{_text(pct_label)}</small></td>'
            f'<td>{critical_badge}</td>'
            f'</tr>'
        )
    return "\n".join(rows) or '<tr><td colspan="6" class="empty">No paired spans to compare.</td></tr>'


def _service_rows(report: dict[str, Any]) -> str:
    rows = []
    for service in report.get("services", []):
        deltas = service.get("delta_ms", {})
        percentages = service.get("delta_pct", {})
        percentile_cells = []
        for key, value in deltas.items():
            pct = percentages.get(key)
            suffix = "" if pct is None else f" ({_number(pct):+.1f}%)"
            percentile_cells.append(
                f'<span><b>{_text(key.removesuffix("_ms"))}</b> {_text(_delta(value))}{_text(suffix)}</span>'
            )
        rows.append(
            f'<tr><td><strong>{_text(service.get("service", "unknown"))}</strong></td>'
            f'<td>{_text(service.get("baseline_count", 0))} → {_text(service.get("current_count", 0))}</td>'
            f'<td><small>{_percentile_summary(service.get("baseline_percentiles"))}</small></td>'
            f'<td><small>{_percentile_summary(service.get("current_percentiles"))}</small></td>'
            f'<td class="percentile-deltas">{"".join(percentile_cells) or "—"}</td></tr>'
        )
    return "\n".join(rows) or '<tr><td colspan="5" class="empty">No service data.</td></tr>'


def render_html(report: dict[str, Any]) -> str:
    """Render a self-contained comparison report without external assets."""
    baseline = report.get("baseline", {})
    current = report.get("current", {})
    rows, baseline_start, current_start, span_count = _timeline_rows(report)
    service_rows = _service_rows(report)
    regression_rows = _regression_rows(report)
    critical = report.get("critical_path", {})
    changed = critical.get("changed_segments", [])
    segment_labels = {}
    for source in (baseline, current):
        for span in source.get("spans", []):
            key = span.get("match_key")
            if key is not None:
                segment_labels.setdefault(key, f"{span.get('service', 'unknown')} / {span.get('name', 'span')}")
    for item in report.get("span_deltas", []):
        key = item.get("match_key")
        if key is not None:
            segment_labels[key] = f"{item.get('service', 'unknown')} / {item.get('name', 'span')}"
    changed_label = (
        ", ".join(str(segment_labels.get(key, key)) for key in changed)
        if changed else "No changed critical-path segments"
    )
    percentiles = ", ".join(f"p{_text(value)}" for value in report.get("percentiles", [])) or "configured"
    scale = max(
        _trace_end(baseline.get("spans", []), baseline_start),
        _trace_end(current.get("spans", []), current_start),
        1.0,
    )
    return f'''<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Trace regression report</title>
<style>
:root{{--bg:#0b1220;--panel:#111c2d;--panel2:#152237;--line:#263750;--text:#e8f0fa;--muted:#91a4bd;--cyan:#4fd1e8;--green:#36d399;--red:#fb7185;--amber:#f6c76d;--zoom:1}}
*{{box-sizing:border-box}}body{{margin:0;background:radial-gradient(ellipse at 85% -10%,#19304a 0,transparent 38%),var(--bg);color:var(--text);font:14px/1.45 ui-sans-serif,system-ui,-apple-system,"Segoe UI",sans-serif}}
main{{max-width:1480px;margin:auto;padding:34px 28px 56px}}h1,h2,p{{margin-top:0}}h1{{font-size:clamp(26px,3vw,40px);letter-spacing:-.04em;margin-bottom:8px}}h2{{font-size:18px;margin:0}}.eyebrow{{color:var(--cyan);text-transform:uppercase;font-weight:700;letter-spacing:.14em;font-size:11px}}.lede{{color:var(--muted);max-width:860px;margin:0}}
.hero{{display:flex;justify-content:space-between;align-items:end;gap:20px;margin-bottom:24px}}.chips{{display:flex;gap:8px;flex-wrap:wrap;margin-top:17px}}.chip,.critical-tag{{display:inline-flex;align-items:center;border:1px solid #31516b;border-radius:99px;padding:3px 9px;color:#b8dced;background:#10263a;font-size:11px;font-weight:700}}.critical-tag{{border-color:#735d2d;background:#332a18;color:#f7d786;margin-left:6px}}
.summary{{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px;margin-bottom:20px}}.summary article,.panel{{border:1px solid var(--line);background:linear-gradient(155deg,#142238,#101a2a 70%);border-radius:14px;box-shadow:0 12px 40px #0002}}.summary article{{padding:16px 18px}}.summary label,.summary small{{display:block;color:var(--muted)}}.summary strong{{display:block;font-size:19px;margin:5px 0;overflow-wrap:anywhere}}.summary .changed{{color:var(--amber);font-size:14px}}
.panel{{padding:20px;margin-top:16px}}.panel-head{{display:flex;justify-content:space-between;align-items:center;gap:16px;margin-bottom:15px}}.panel-head p{{color:var(--muted);margin:4px 0 0}}.zoom-control{{display:flex;align-items:center;gap:9px;color:var(--muted);white-space:nowrap}}input[type=range]{{accent-color:var(--cyan);width:125px}}.table-wrap{{overflow-x:auto}}table{{border-collapse:collapse;width:100%;min-width:780px}}th{{text-transform:uppercase;letter-spacing:.1em;color:var(--muted);font-size:10px;text-align:left;padding:10px 12px;border-bottom:1px solid var(--line)}}td{{padding:11px 12px;border-bottom:1px solid #203047;vertical-align:top}}tbody tr:last-child td{{border-bottom:0}}td small{{display:block;color:var(--muted);font-size:11px;margin-top:3px}}.empty{{text-align:center;color:var(--muted);padding:24px}}.largest{{background:linear-gradient(90deg,#4822327a,#30243b55);box-shadow:inset 3px 0 var(--red)}}.rank{{font:12px ui-monospace,monospace;color:var(--muted)}}.delta-up{{color:var(--red);font-weight:750}}.delta-down{{color:var(--green);font-weight:700}}.source-link{{color:var(--cyan);font-size:11px;text-decoration:none;border-bottom:1px dotted #4fd1e880}}.source-link:hover{{color:#c5f5ff}}
.timeline-scroll{{overflow:auto;border:1px solid #22324a;border-radius:10px;background:#0d1726}}.timeline-grid{{min-width:910px;width:100%}}.timeline-head,.timeline-row{{display:grid;grid-template-columns:minmax(180px,1.1fr) minmax(210px,1fr) minmax(210px,1fr) 105px;align-items:center}}.timeline-head{{position:sticky;top:0;z-index:2;background:#16243a;color:var(--muted);text-transform:uppercase;font-size:10px;letter-spacing:.12em;font-weight:700}}.timeline-head>div{{padding:10px 12px;border-bottom:1px solid var(--line)}}.timeline-row{{min-height:62px;border-bottom:1px solid #1b2a3f}}.timeline-row:last-child{{border-bottom:0}}.timeline-row.row-critical{{background:#ffc85709}}.span-label{{padding:9px 10px 9px calc(12px + var(--depth)*13px);min-width:0}}.span-label strong{{display:block;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;font-size:12px}}.span-label small{{display:block;color:var(--muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;font:10px ui-monospace,monospace}}.row-source{{display:block;line-height:1;margin-top:3px}}.track{{padding:0 12px;height:44px;overflow:hidden;border-left:1px solid #1e2d42}}.track-inner{{height:100%;width:100%;position:relative;background-image:linear-gradient(90deg,transparent calc(25% - 1px),#23334b 25%,transparent calc(25% + 1px),transparent calc(50% - 1px),#23334b 50%,transparent calc(50% + 1px),transparent calc(75% - 1px),#23334b 75%,transparent calc(75% + 1px));background-size:100% 100%}}.bar{{position:absolute;top:11px;height:21px;border-radius:5px;min-width:4px;display:flex;align-items:center;overflow:hidden;text-decoration:none;box-shadow:0 0 0 1px #ffffff24 inset}}.bar span{{padding:0 7px;color:#051522;font-size:10px;font-weight:750;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}}.bar.baseline{{background:#65a9d9}}.bar.current{{background:var(--green)}}.bar.regressed{{background:linear-gradient(90deg,#fb7185,#f4a261)}}.bar.critical{{box-shadow:0 0 0 2px var(--amber),0 0 13px #f6c76d45}}.absent{{display:inline-block;color:#61758e;font-size:10px;padding-top:13px}}.row-delta{{padding:10px;color:var(--muted);font:11px ui-monospace,monospace;text-align:right}}.row-delta.positive{{color:var(--red);font-weight:700}}.legend{{display:flex;gap:14px;color:var(--muted);font-size:11px;margin:10px 0 0}}.dot{{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:5px;background:#65a9d9}}.dot.now{{background:var(--green)}}.dot.regressed{{background:var(--red)}}.dot.path{{background:var(--amber)}}.service-summary{{display:flex;gap:12px;flex-wrap:wrap}}.percentile-deltas span{{display:inline-block;margin:2px 12px 2px 0;white-space:nowrap}}.service-table td{{font-size:12px}}
footer{{color:var(--muted);font-size:11px;margin:18px 4px}}@media(max-width:780px){{main{{padding:23px 14px 40px}}.hero{{display:block}}.summary{{grid-template-columns:1fr}}.panel{{padding:14px}}.panel-head{{align-items:flex-start;flex-direction:column}}}}
</style>
</head>
<body>
<main>
 <header class="hero"><div><div class="eyebrow">TraceForge · performance comparison</div><h1>Trace-to-trace latency report</h1><p class="lede">Compare matched operations and service latency distributions. Timeline bars share a scale; source links open the original JSONL event.</p><div class="chips"><span class="chip">{span_count} matched or changed spans</span><span class="chip">Summaries: {_text(percentiles)}</span><span class="chip">Units: milliseconds</span></div></div></header>
 <section class="summary">
  <article><label>Baseline</label><strong>{_text(baseline.get("label", "baseline"))}</strong><small>{_text(baseline.get("path", ""))}</small></article>
  <article><label>Current</label><strong>{_text(current.get("label", "current"))}</strong><small>{_text(current.get("path", ""))}</small></article>
  <article><label>Critical-path changes</label><strong class="changed">{len(changed)} changed segment{'s' if len(changed) != 1 else ''}</strong><small>{_text(changed_label)}</small></article>
 </section>
 <section class="panel">
  <div class="panel-head"><div><h2>Aligned span timelines</h2><p>Rows use stable operation paths; missing spans remain visible for comparison.</p></div><label class="zoom-control">Synchronized zoom <input id="zoom" type="range" min="100" max="400" step="25" value="100"><output id="zoom-value">100%</output></label></div>
  <div class="timeline-scroll"><div class="timeline-grid" style="--zoom:1">
   <div class="timeline-head"><div>Span / service</div><div>Baseline · {_text(baseline.get("label", "baseline"))}</div><div>Current · {_text(current.get("label", "current"))}</div><div>Δ latency</div></div>
   {rows or '<div class="empty">No spans found.</div>'}
  </div></div>
  <div class="legend"><span><i class="dot"></i>baseline</span><span><i class="dot now"></i>current</span><span><i class="dot regressed"></i>regression</span><span><i class="dot path"></i>critical path</span></div>
 </section>
 <section class="panel"><div class="panel-head"><div><h2>Ranked span regressions</h2><p>Largest positive latency change is emphasized first.</p></div></div><div class="table-wrap"><table><thead><tr><th>#</th><th>Span</th><th>Baseline</th><th>Current</th><th>Change</th><th>Path</th></tr></thead><tbody>{regression_rows}</tbody></table></div></section>
 <section class="panel"><div class="panel-head"><div><h2>Service latency summaries</h2><p>Percentiles are calculated over each service's span durations.</p></div></div><div class="table-wrap"><table class="service-table"><thead><tr><th>Service</th><th>Span count</th><th>Baseline percentiles</th><th>Current percentiles</th><th>Percentile change</th></tr></thead><tbody>{service_rows}</tbody></table></div></section>
 <footer>All calculations use the supplied trace spans. Timeline scale maximum: {_text(f'{scale:.2f} ms')} · baseline origin {_text(f'{baseline_start:.2f} ms')} · current origin {_text(f'{current_start:.2f} ms')}.</footer>
</main>
<script>
const zoom = document.getElementById('zoom');
const zoomValue = document.getElementById('zoom-value');
const timelines = document.querySelectorAll('.timeline-grid');
function syncZoom() {{
  const scale = Number(zoom.value) / 100;
  timelines.forEach((timeline) => {{
    const baseWidth = Math.max(timeline.parentElement.clientWidth, 910);
    timeline.style.width = `${{baseWidth * scale}}px`;
    timeline.style.minWidth = `${{baseWidth * scale}}px`;
  }});
  zoomValue.value = `${{zoom.value}}%`;
}}
zoom.addEventListener('input', syncZoom);
window.addEventListener('resize', syncZoom);
syncZoom();
</script>
</body>
</html>'''
