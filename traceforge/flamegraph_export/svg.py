"""Portable SVG rendering for the time-aligned span flamegraph."""

from __future__ import annotations

import html
import json
from typing import Any

_WIDTH = 1280
_LEFT = 24
_TOP = 154
_ROW_HEIGHT = 32
_COLORS = ("#46b8a9", "#78acd6", "#a292d5", "#e5ad68", "#d887a7", "#8abf75")


def _text(value: Any) -> str:
    text = str(value if value is not None else "")
    # XML 1.0 disallows most C0 controls, surrogates, and U+FFFE/U+FFFF. Replace
    # them before escaping markup so span data cannot make the report malformed.
    safe = "".join(char if _valid_xml_character(ord(char)) else "\uFFFD" for char in text)
    return html.escape(safe, quote=True)


def _valid_xml_character(codepoint: int) -> bool:
    return (
        codepoint in (0x9, 0xA, 0xD) or 0x20 <= codepoint <= 0xD7FF
        or 0xE000 <= codepoint <= 0xFFFD or 0x10000 <= codepoint <= 0x10FFFF
    )


def _color(service: str) -> str:
    return _COLORS[sum(ord(char) for char in service) % len(_COLORS)]


def render_flamegraph_svg(data: dict[str, Any]) -> str:
    """Return a self-contained SVG with search, selection and time zoom controls."""
    rows = data["rows"]
    row_count = data["row_count"]
    chart_height = max(64, row_count * _ROW_HEIGHT)
    details_top = _TOP + chart_height + 24
    height = details_top + 290
    duration = data["total_duration_ms"]
    scale = max(float(duration), 0.000001)
    chart_width = _WIDTH - _LEFT * 2
    blocks = []
    for index, row in enumerate(rows):
        x = _LEFT + row["start_offset_ms"] / scale * chart_width
        width = max(1.5, row["duration_ms"] / scale * chart_width)
        y = _TOP + row["row"] * _ROW_HEIGHT
        label = f'{row["name"]} · {row["duration_ms"]:.3f} ms'
        title = (
            f'{row["service"]} · {row["name"]}\n总耗时 {row["duration_ms"]:.3f} ms'
            f' · 独占耗时 {row["exclusive_ms"]:.3f} ms · {row["call_count"]} 次调用'
        )
        blocks.append(
            f'<g class="fg-block" tabindex="0" role="button" data-index="{index}" '
            f'data-span-id="{_text(row["span_id"])}" data-parent-span-id="{_text(row["parent_span_id"])}" '
            f'data-depth="{row["depth"]}" data-row="{row["row"]}" '
            f'aria-label="{_text(title)}" transform="translate({x:.4f},{y})">'
            f'<title>{_text(title)}</title>'
            f'<clipPath id="fg-clip-{index}"><rect width="{width:.4f}" height="28" rx="3"/></clipPath>'
            f'<rect class="fg-rect" width="{width:.4f}" height="28" rx="3" '
            f'fill="{_color(row["service"])}"/>'
            f'<text class="fg-label" x="7" y="18" clip-path="url(#fg-clip-{index})">{_text(label)}</text>'
            '</g>'
        )
    if not rows:
        blocks.append(f'<text x="{_LEFT}" y="{_TOP + 32}" fill="#93a9b5">这条链路暂无跨度。</text>')
    # Keep raw span data intact in JSON while ensuring its text is valid XML,
    # including when a string contains XML-forbidden characters such as U+FFFE.
    metadata = json.dumps(data, ensure_ascii=True, separators=(",", ":"), allow_nan=False)
    metadata = metadata.replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")
    return f'''<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink"
  id="traceforge-flamegraph" width="{_WIDTH}" height="{height}" viewBox="0 0 {_WIDTH} {height}"
  role="group" aria-labelledby="fg-title fg-description" lang="zh-CN">
<title id="fg-title">TraceForge 链路火焰图 · {_text(data['trace_id'])}</title>
<desc id="fg-description">横轴为相对链路起点的时间，纵向按父子关系排列，并行跨度分行。搜索跨度或服务，点击图块查看总耗时、独占耗时与原始详情，双击图块缩放。</desc>
<style>
#traceforge-flamegraph {{ background:#101923; color:#e4edf4; font-family:Inter,"Noto Sans SC",sans-serif; }}
#traceforge-flamegraph text {{ font-family:inherit; }}
.fg-label {{ fill:#07131c; font-size:12px; pointer-events:none; }}
.fg-block {{ cursor:pointer; outline:none; }}
.fg-block:focus .fg-rect,.fg-block.fg-selected .fg-rect {{ stroke:#ffffff; stroke-width:2; }}
.fg-block.fg-dimmed {{ opacity:.22; }}
.fg-block.fg-match .fg-rect {{ stroke:#f7d67c; stroke-width:2; }}
.fg-controls {{ display:flex; flex-wrap:wrap; gap:8px; align-items:center; font:13px Inter,sans-serif; }}
.fg-controls label {{ display:flex; align-items:center; gap:7px; }}
.fg-controls input {{ width:218px; }}
.fg-controls button,.fg-controls input {{ font:inherit; border:1px solid #415464; border-radius:5px;
  color:#e4edf4; background:#172a38; padding:7px 10px; }}
.fg-controls button {{ cursor:pointer; }}
.fg-controls button:focus-visible,.fg-controls input:focus {{ outline:2px solid #7ae0d0; }}
.fg-controls button:disabled {{ opacity:.45; cursor:default; }}
.fg-details {{ font:13px Inter,sans-serif; color:#d5e4ed; padding:16px; height:254px;
  box-sizing:border-box; border:1px solid #304554; border-radius:8px; background:#14232e; overflow:auto; }}
.fg-details h2 {{ margin:0 0 8px; font-size:17px; overflow-wrap:anywhere; }}
.fg-details p {{ margin:7px 0; overflow-wrap:anywhere; }}
.fg-details a {{ color:#82ded0; }}
.fg-details pre {{ white-space:pre-wrap; overflow-wrap:anywhere; font-size:11px; margin:10px 0 0; }}
.fg-details summary {{ cursor:pointer; margin-top:10px; }}
</style>
<rect width="{_WIDTH}" height="{height}" fill="#101923"/>
<text x="24" y="31" font-size="21" font-weight="600" fill="#e4edf4">链路火焰图</text>
<text x="24" y="56" font-size="12" fill="#93a9b5">Trace {_text(data['trace_id'])} · {data['span_count']} 个跨度 · 总耗时 {duration:.3f} ms</text>
<foreignObject x="24" y="69" width="1232" height="71">
<div xmlns="http://www.w3.org/1999/xhtml" class="fg-controls">
<label for="fg-search">搜索跨度<input id="fg-search" type="search" placeholder="跨度名称或服务" autocomplete="off"/></label>
<button id="fg-next" type="button">下一个匹配</button><span id="fg-search-status" role="status" aria-live="polite"></span>
<button id="fg-focus" type="button" disabled="disabled">聚焦选中</button>
<button id="fg-zoom-in" type="button" aria-label="放大时间范围">放大</button>
<button id="fg-zoom-out" type="button" aria-label="缩小时间范围">缩小</button>
<button id="fg-pan-left" type="button" aria-label="向前平移时间范围">←</button>
<button id="fg-pan-right" type="button" aria-label="向后平移时间范围">→</button>
<button id="fg-reset" type="button">重置视图</button><button id="fg-export" type="button">导出 SVG</button>
</div>
</foreignObject>
<g id="fg-ruler" fill="#93a9b5" font-size="11"></g>
<g id="fg-blocks">{''.join(blocks)}</g>
<foreignObject x="24" y="{details_top}" width="1232" height="260">
<section xmlns="http://www.w3.org/1999/xhtml" class="fg-details" aria-live="polite">
<h2 id="fg-detail-name">选择一个跨度</h2>
<p id="fg-detail-timing">点击图块查看耗时与调用详情，双击图块缩放到该时间范围。</p>
<p id="fg-detail-service"></p><p id="fg-detail-group"></p><a id="fg-detail-link" target="_blank" rel="noopener" hidden="hidden">打开原始跨度详情</a>
<details id="fg-raw-details"><summary>原始跨度 JSON</summary><pre id="fg-detail-raw"></pre></details>
</section>
</foreignObject>
<script type="application/json" id="fg-data">{metadata}</script>
<script><![CDATA[
{_SCRIPT}
]]></script>
</svg>'''


def render_flamegraph_html(data: dict[str, Any]) -> str:
    """Wrap the interactive SVG in a standalone browser report."""
    return f'''<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>TraceForge 火焰图 · {_text(data['trace_id'])}</title>
<style>body{{margin:0;padding:20px;background:#0b131b}}main{{max-width:1600px;margin:auto}}
svg{{display:block;width:100%;height:auto}}</style></head>
<body><main>{render_flamegraph_svg(data)}</main></body></html>'''


_SCRIPT = r'''(function () {
  "use strict";
  const svg = document.getElementById("traceforge-flamegraph");
  const data = JSON.parse(document.getElementById("fg-data").textContent);
  const nodes = Array.from(svg.querySelectorAll(".fg-block"));
  const search = document.getElementById("fg-search");
  const status = document.getElementById("fg-search-status");
  const total = Math.max(data.total_duration_ms, 0.000001);
  const left = 24, width = 1232, top = 154, rowHeight = 32;
  let start = Number(svg.getAttribute("data-view-start-ms") || 0);
  let end = Number(svg.getAttribute("data-view-end-ms") || total);
  let selected = -1, matches = [], matchIndex = -1;

  function isXmlCharacter(codepoint) {
    return codepoint === 0x9 || codepoint === 0xA || codepoint === 0xD ||
      (codepoint >= 0x20 && codepoint <= 0xD7FF) ||
      (codepoint >= 0xE000 && codepoint <= 0xFFFD) ||
      (codepoint >= 0x10000 && codepoint <= 0x10FFFF);
  }

  function xmlSafe(value) {
    return Array.from(String(value), function (character) {
      const codepoint = character.codePointAt(0);
      return isXmlCharacter(codepoint) ? character : "\uFFFD";
    }).join("");
  }

  function jsonForXml(value) {
    return Array.from(JSON.stringify(value, null, 2), function (character) {
      const codepoint = character.codePointAt(0);
      return isXmlCharacter(codepoint) ? character : "\\u" + codepoint.toString(16).padStart(4, "0");
    }).join("");
  }

  function updateView() {
    const duration = end - start;
    svg.setAttribute("data-view-start-ms", start);
    svg.setAttribute("data-view-end-ms", end);
    nodes.forEach(function (node, index) {
      const row = data.rows[index];
      const clippedStart = Math.max(start, row.start_offset_ms);
      const clippedEnd = Math.min(end, row.start_offset_ms + row.duration_ms);
      const visible = clippedEnd >= clippedStart;
      node.style.display = visible ? "" : "none";
      const x = left + (clippedStart - start) / duration * width;
      const blockWidth = Math.max(1.5, (clippedEnd - clippedStart) / duration * width);
      node.setAttribute("transform", "translate(" + x + "," + (top + row.row * rowHeight) + ")");
      node.querySelectorAll("rect").forEach(function (rect) { rect.setAttribute("width", blockWidth); });
    });
    const ruler = document.getElementById("fg-ruler");
    ruler.replaceChildren();
    for (let tick = 0; tick <= 4; tick += 1) {
      const label = document.createElementNS("http://www.w3.org/2000/svg", "text");
      label.setAttribute("x", left + width * tick / 4);
      label.setAttribute("y", top - 8);
      label.setAttribute("text-anchor", tick === 4 ? "end" : "start");
      label.textContent = "+" + (start + duration * tick / 4).toFixed(3) + " ms";
      ruler.appendChild(label);
    }
  }

  function setView(nextStart, nextEnd) {
    const duration = Math.min(total, Math.max(total / 1000000, nextEnd - nextStart));
    start = Math.max(0, Math.min(total - duration, nextStart));
    end = start + duration;
    updateView();
  }

  function focusSpan(index) {
    const row = data.rows[index];
    const duration = Math.max(row.duration_ms, total / 1000);
    setView(row.start_offset_ms - duration * 0.03, row.start_offset_ms + duration * 1.03);
  }

  function select(index) {
    selected = index;
    const row = data.rows[index];
    nodes.forEach(function (node, item) { node.classList.toggle("fg-selected", item === index); });
    document.getElementById("fg-detail-name").textContent = xmlSafe(row.name);
    document.getElementById("fg-detail-timing").textContent = xmlSafe("总耗时 " + row.duration_ms.toFixed(3) +
      " ms · 独占耗时 " + row.exclusive_ms.toFixed(3) + " ms · 调用次数 " + row.call_count);
    const group = data.groups.find(function (item) { return item.name === row.name && item.service === row.service; });
    document.getElementById("fg-detail-service").textContent = xmlSafe("服务 " + row.service +
      " · Span " + row.span_id + " · 父跨度 " + (row.parent_span_id || "根跨度"));
    document.getElementById("fg-detail-group").textContent = xmlSafe(group ?
      "同名跨度汇总 · 总耗时 " + group.total_duration_ms.toFixed(3) + " ms · 独占耗时 " +
      group.exclusive_ms.toFixed(3) + " ms · 调用次数 " + group.call_count : "");
    document.getElementById("fg-detail-raw").textContent = jsonForXml(row.raw);
    const link = document.getElementById("fg-detail-link");
    link.setAttribute("href", row.detail_url);
    link.removeAttribute("hidden");
    document.getElementById("fg-focus").disabled = false;
    svg.setAttribute("data-selected-span-id", row.span_id);
  }

  function nextMatch() {
    if (!matches.length) return;
    matchIndex = (matchIndex + 1) % matches.length;
    const index = matches[matchIndex];
    select(index);
    focusSpan(index);
    status.textContent = (matchIndex + 1) + " / " + matches.length + " 个匹配";
    nodes[index].focus({preventScroll:true});
  }

  search.addEventListener("input", function () {
    const query = search.value.trim().toLocaleLowerCase();
    search.setAttribute("value", xmlSafe(search.value));
    matches = [];
    matchIndex = -1;
    nodes.forEach(function (node, index) {
      const row = data.rows[index];
      const match = !!query && (row.name + " " + row.service + " " + row.span_id).toLocaleLowerCase().includes(query);
      node.classList.toggle("fg-match", match);
      node.classList.toggle("fg-dimmed", !!query && !match);
      if (match) matches.push(index);
    });
    status.textContent = query ? matches.length + " 个匹配" : "";
    document.getElementById("fg-next").disabled = matches.length === 0;
  });
  search.addEventListener("keydown", function (event) {
    if (event.key === "Enter") { event.preventDefault(); nextMatch(); }
  });
  nodes.forEach(function (node, index) {
    node.addEventListener("click", function () { select(index); });
    node.addEventListener("dblclick", function () { select(index); focusSpan(index); });
    node.addEventListener("keydown", function (event) {
      if (event.key === "Enter" || event.key === " ") { event.preventDefault(); select(index); }
    });
  });
  document.getElementById("fg-next").addEventListener("click", nextMatch);
  document.getElementById("fg-focus").addEventListener("click", function () { if (selected >= 0) focusSpan(selected); });
  document.getElementById("fg-zoom-in").addEventListener("click", function () {
    const middle = (start + end) / 2, quarter = (end - start) / 4;
    setView(middle - quarter, middle + quarter);
  });
  document.getElementById("fg-zoom-out").addEventListener("click", function () {
    const middle = (start + end) / 2, duration = end - start;
    setView(middle - duration, middle + duration);
  });
  document.getElementById("fg-pan-left").addEventListener("click", function () {
    const offset = (end - start) / 4; setView(start - offset, end - offset);
  });
  document.getElementById("fg-pan-right").addEventListener("click", function () {
    const offset = (end - start) / 4; setView(start + offset, end + offset);
  });
  document.getElementById("fg-reset").addEventListener("click", function () { setView(0, total); });
  document.getElementById("fg-export").addEventListener("click", function () {
    const source = '<?xml version="1.0" encoding="UTF-8"?>\n' + new XMLSerializer().serializeToString(svg);
    const url = URL.createObjectURL(new Blob([source], {type:"image/svg+xml;charset=utf-8"}));
    const link = document.createElementNS("http://www.w3.org/1999/xhtml", "a");
    link.href = url;
    link.download = "traceforge-flamegraph-" + data.trace_id + ".svg";
    link.click();
    window.setTimeout(function () { URL.revokeObjectURL(url); }, 1000);
  });
  search.dispatchEvent(new Event("input"));
  const restored = data.rows.findIndex(function (row) {
    return row.span_id === svg.getAttribute("data-selected-span-id");
  });
  if (restored >= 0) select(restored);
  updateView();
}());'''
