"""Render an imported trace as a portable, self-describing PNG waterfall."""

from __future__ import annotations

import json
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, PngImagePlugin

from ..retrieval import redact

WIDTH = 1440
HEADER_HEIGHT = 176
RULER_HEIGHT = 26
ROW_HEIGHT = 36
FOOTER_HEIGHT = 30
LABEL_WIDTH = 500
MAX_TRACE_SPANS = 10_000
MAX_VISIBLE_ROWS = 500
_TICKS = (0, 0.25, 0.5, 0.75, 1)


class WaterfallTooLarge(ValueError):
    """The requested trace exceeds the bounded PNG export budget."""


def _font(size: int, *, bold: bool = False):
    candidates = (
        ("/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc" if bold else
         "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "C:/Windows/Fonts/msyh.ttc",
        "/System/Library/Fonts/PingFang.ttc",
    )
    for candidate in candidates:
        try:
            return ImageFont.truetype(candidate, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _display(value: object, limit: int = 140) -> str:
    return redact(str(value or "")).replace("\n", " ").replace("\r", " ")[:limit]


def _visible_rows(spans: list[dict], collapsed: set[str]) -> list[tuple[dict, int]]:
    ids = {str(span["span_id"]) for span in spans}
    children: dict[str | None, list[dict]] = {}
    for span in spans:
        parent = span.get("parent_span_id")
        parent = str(parent) if parent and str(parent) in ids and str(parent) != str(span["span_id"]) else None
        children.setdefault(parent, []).append(span)
    for siblings in children.values():
        siblings.sort(key=lambda span: (int(span["start_time_unix_nano"]), str(span["span_id"])))

    rows: list[tuple[dict, int]] = []
    visited: set[str] = set()
    suppressed: set[str] = set()

    def suppress_subtree(span_id: str) -> None:
        pending = list(children.get(span_id, []))
        while pending:
            child = pending.pop()
            child_id = str(child["span_id"])
            if child_id not in suppressed and child_id not in visited:
                suppressed.add(child_id)
                pending.extend(children.get(child_id, []))

    def visit(start: dict, depth: int) -> None:
        pending = [(start, depth)]
        while pending:
            span, current_depth = pending.pop()
            span_id = str(span["span_id"])
            if span_id in visited or span_id in suppressed:
                continue
            visited.add(span_id)
            rows.append((span, current_depth))
            if len(rows) > MAX_VISIBLE_ROWS:
                raise WaterfallTooLarge(f"瀑布图最多导出 {MAX_VISIBLE_ROWS} 个可见 span")
            if span_id in collapsed:
                suppress_subtree(span_id)
            else:
                pending.extend((child, current_depth + 1) for child in reversed(children.get(span_id, [])))

    for root in children.get(None, []):
        visit(root, 0)
    # Malformed cyclic input should remain visible instead of disappearing.
    for span in sorted(spans, key=lambda item: (int(item["start_time_unix_nano"]), str(item["span_id"]))):
        if str(span["span_id"]) not in visited and str(span["span_id"]) not in suppressed:
            visit(span, 0)
    return rows


def render_trace_waterfall_png(trace_id: str, spans: list[dict], *, collapsed_span_ids=()) -> bytes:
    """Render the trace's visible tree rows, redacting credential-like text."""
    if not spans:
        raise ValueError("没有可导出的 spans")
    if len(spans) > MAX_TRACE_SPANS:
        raise WaterfallTooLarge(f"单条 Trace 最多导出 {MAX_TRACE_SPANS} 个 span")
    normalized_trace_id = str(trace_id).lower()
    if any(str(span.get("trace_id", "")).lower() != normalized_trace_id for span in spans):
        raise ValueError("不能混入其他 Trace 的 spans")
    for span in spans:
        try:
            start, end = int(span["start_time_unix_nano"]), int(span["end_time_unix_nano"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("span 缺少有效的纳秒级起止时间") from exc
        if end < start:
            raise ValueError("span 结束时间早于开始时间")
        if not span.get("span_id"):
            raise ValueError("span 缺少 ID")

    ordered = sorted(spans, key=lambda span: (int(span["start_time_unix_nano"]), str(span["span_id"])))
    first = min(int(span["start_time_unix_nano"]) for span in ordered)
    last = max(int(span["end_time_unix_nano"]) for span in ordered)
    total = max(1, last - first)
    collapsed = {str(span_id) for span_id in collapsed_span_ids}
    rows = _visible_rows(ordered, collapsed)
    height = HEADER_HEIGHT + RULER_HEIGHT + len(rows) * ROW_HEIGHT + FOOTER_HEIGHT
    image = Image.new("RGB", (WIDTH, height), "#0d151d")
    draw = ImageDraw.Draw(image)
    title_font, body_font = _font(22, bold=True), _font(15)
    small_font, tiny_font = _font(12), _font(11)
    draw.rectangle((0, 0, WIDTH, HEADER_HEIGHT), fill="#172630")
    draw.text((24, 22), "TraceForge 链路瀑布图", font=title_font, fill="#8ee2d4")
    draw.text((24, 57), f"Trace {normalized_trace_id}", font=body_font, fill="#d8e7ec")
    duration_ms = (last - first) / 1_000_000
    draw.text((24, 85), f"{len(spans)} 个 span · 总耗时 {duration_ms:.2f} ms", font=small_font, fill="#8da8b3")
    draw.text((24, 111), f"显示 {len(rows)}/{len(spans)} 个 span · 以当前折叠状态导出", font=small_font, fill="#8da8b3")

    timeline_left, timeline_right = LABEL_WIDTH, WIDTH - 24
    timeline_width = timeline_right - timeline_left
    ruler_top = HEADER_HEIGHT
    rows_top = HEADER_HEIGHT + RULER_HEIGHT
    for tick in _TICKS:
        x = int(timeline_left + timeline_width * tick)
        draw.line((x, ruler_top, x, height - FOOTER_HEIGHT), fill="#2a414d", width=1)
        if tick == 1:
            label = f"+{duration_ms * tick:.2f} ms"
            label_right = timeline_right - 4
            label_box = draw.textbbox((0, 0), label, font=tiny_font)
            draw.text((label_right - label_box[2], ruler_top + 3), label, font=tiny_font, fill="#7595a0")
        else:
            draw.text((x + 4, ruler_top + 3), f"+{duration_ms * tick:.2f} ms", font=tiny_font, fill="#7595a0")

    by_id = {str(span["span_id"]): span for span in ordered}
    metadata_rows = []
    for index, (span, depth) in enumerate(rows):
        y = rows_top + index * ROW_HEIGHT
        if index % 2 == 0:
            draw.rectangle((0, y, WIDTH, y + ROW_HEIGHT), fill="#101d26")
        span_id = str(span["span_id"])
        parent_id = str(span.get("parent_span_id") or "")
        valid_parent = parent_id if parent_id in by_id else ""
        start, end = int(span["start_time_unix_nano"]), int(span["end_time_unix_nano"])
        span_ms = max(0, end - start) / 1_000_000
        indent = 18 + depth * 20
        service, name = _display(span.get("service", "unknown"), 80), _display(span.get("name") or span_id, 120)
        parent_label = valid_parent[:8] if valid_parent else "根"
        draw.text((indent, y + 3), f"{service} · {name}", font=small_font, fill="#d8e7ec")
        draw.text((indent, y + 19), f"span {span_id[:8]} · 父 {parent_label} · {span_ms:.2f} ms",
                  font=tiny_font, fill="#7895a1")
        if valid_parent:
            draw.line((indent - 8, y + 2, indent - 8, y + ROW_HEIGHT - 2), fill="#42636f", width=1)
        x = int(timeline_left + ((start - first) / total) * timeline_width)
        right = max(x + 4, int(timeline_left + ((end - first) / total) * timeline_width))
        color = "#d87579" if span.get("error") else "#55b9af"
        draw.rounded_rectangle((x, y + 10, min(timeline_right, right), y + 26), radius=3, fill=color)
        metadata_rows.append({
            "span_id": span_id, "service": service, "name": name, "parent_span_id": valid_parent or None,
            "depth": depth, "duration_ms": round(span_ms, 4), "start_offset_ms": round((start - first) / 1_000_000, 4),
            "visible": True,
        })

    draw.text((24, height - FOOTER_HEIGHT + 7), "时间刻度相对 Trace 起始时间 · 耗时单位为毫秒", font=tiny_font, fill="#66828f")
    metadata = PngImagePlugin.PngInfo()
    metadata.add_text("TraceForge-Waterfall", json.dumps({
        "trace_id": normalized_trace_id, "span_count": len(spans), "visible_span_count": len(rows),
        "time_ticks_ms": [round(duration_ms * tick, 4) for tick in _TICKS], "rows": metadata_rows,
    }, ensure_ascii=False, separators=(",", ":")))
    output = BytesIO()
    image.save(output, format="PNG", pnginfo=metadata, optimize=True)
    return output.getvalue()
