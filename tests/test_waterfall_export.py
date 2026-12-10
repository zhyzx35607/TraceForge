from io import BytesIO

import pytest
from PIL import Image

from traceforge.waterfall_export import render_trace_waterfall_png


def span(span_id: str, start: int, end: int, parent: str | None = None, name: str | None = None) -> dict:
    return {
        "trace_id": "a" * 32,
        "span_id": span_id,
        "parent_span_id": parent,
        "service": "checkout",
        "name": name or span_id,
        "start_time_unix_nano": start,
        "end_time_unix_nano": end,
    }


def test_renders_openable_png_with_header_and_nested_rows():
    png = render_trace_waterfall_png("a" * 32, [span("root", 1_000_000, 8_000_000),
                                               span("child", 3_000_000, 5_000_000, "root")])

    image = Image.open(BytesIO(png))
    image.verify()
    assert image.format == "PNG"
    assert Image.open(BytesIO(png)).size == (1440, 176 + 26 + 2 * 36 + 30)


def test_png_height_scales_with_long_traces():
    spans = [span(f"span-{index}", index * 1_000_000, (index + 1) * 1_000_000,
                  f"span-{index - 1}" if index else None) for index in range(75)]

    image = Image.open(BytesIO(render_trace_waterfall_png("a" * 32, spans)))

    assert image.height > 2_800


def test_rejects_empty_or_mixed_trace_data():
    with pytest.raises(ValueError, match="没有可导出的 spans"):
        render_trace_waterfall_png("a" * 32, [])
    with pytest.raises(ValueError, match="其他 Trace"):
        render_trace_waterfall_png("a" * 32, [span("child", 1, 2) | {"trace_id": "b" * 32}])
