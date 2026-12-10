import json
from io import BytesIO
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from traceforge.api import create_app
from traceforge.config import Settings
from traceforge.waterfall_export import WaterfallTooLarge, render_trace_waterfall_png
from traceforge.waterfall_export.core import _visible_rows

FIXTURE = Path(__file__).parents[1] / "examples" / "traces" / "investigation-sample.json"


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


def test_parent_cycles_terminate_and_deep_traces_hit_export_budget():
    cyclic = [span("one", 1, 3, "two"), span("two", 2, 4, "one"), span("root", 0, 5)]
    rows = _visible_rows(cyclic, set())
    assert len(rows) == 3
    assert [(item[0]["span_id"], item[1]) for item in rows] == [("root", 0), ("one", 0), ("two", 1)]

    deep = [span(str(index), index, index + 2, str(index - 1) if index else None) for index in range(1_100)]
    with pytest.raises(WaterfallTooLarge, match="最多导出 500"):
        render_trace_waterfall_png("a" * 32, deep)


def test_real_otlp_trace_import_exports_expanded_and_collapsed_png(tmp_path):
    payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
    fixture_spans = payload["resourceSpans"][0]["scopeSpans"][0]["spans"]
    trace_id, root_id = fixture_spans[0]["traceId"], fixture_spans[0]["spanId"]
    app = create_app(Settings(data_dir=tmp_path, allowed_roots=[tmp_path]), start_workers=False)

    with TestClient(app) as client:
        imported = client.post("/api/traces/import", json=payload)
        assert imported.status_code == 201
        assert imported.json()["accepted"] == 3
        assert len(client.get(f"/api/traces/{trace_id}").json()["spans"]) == 3

        expanded = client.get(f"/api/traces/{trace_id}/waterfall.png")
        collapsed = client.get(
            f"/api/traces/{trace_id}/waterfall.png", params=[("collapsed", root_id)]
        )
        invalid_collapse = client.get(f"/api/traces/{trace_id}/waterfall.png", params={"collapsed": "bad"})

    assert expanded.status_code == collapsed.status_code == 200
    assert invalid_collapse.status_code == 422
    assert expanded.headers["content-type"] == collapsed.headers["content-type"] == "image/png"
    assert expanded.headers["cache-control"] == "no-store"
    full_image = Image.open(BytesIO(expanded.content))
    full_image.load()
    full = json.loads(full_image.info["TraceForge-Waterfall"])
    assert full_image.size == (1440, 340)
    ruler_ink = [
        x for y in range(176, 202) for x in range(1440)
        if full_image.getpixel((x, y)) == (117, 149, 160)
    ]
    assert ruler_ink and max(ruler_ink) <= 1412
    assert full["trace_id"] == trace_id
    assert full["time_ticks_ms"] == [0, 62.5, 125, 187.5, 250]
    assert [(row["name"], row["duration_ms"], row["parent_span_id"], row["depth"]) for row in full["rows"]] == [
        ("POST /checkout", 250.0, None, 0),
        ("SELECT orders", 190.0, root_id, 1),
        ("orders query", 170.0, "2222222222222222", 2),
    ]

    collapsed_image = Image.open(BytesIO(collapsed.content))
    collapsed_image.load()
    visible = json.loads(collapsed_image.info["TraceForge-Waterfall"])
    assert collapsed_image.size == (1440, 268)
    assert visible["visible_span_count"] == 1
    assert [row["name"] for row in visible["rows"]] == ["POST /checkout"]
