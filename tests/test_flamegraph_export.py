import json
import xml.etree.ElementTree as ET
from urllib.parse import parse_qs, urlsplit

from fastapi.testclient import TestClient

from traceforge.api import create_app
from traceforge.config import Settings
from traceforge.flamegraph_export import build_flamegraph
from traceforge.flamegraph_export.svg import render_flamegraph_svg

TRACE_ID = "a" * 32
ROOT_ID, CHILD_A, CHILD_B = "1" * 16, "2" * 16, "3" * 16
SVG_NS = {"svg": "http://www.w3.org/2000/svg"}


def trace_payload(child_name="并行工具调用"):
    origin = 1_700_000_000_000_000_000
    spans = []
    for ident, parent, name, start_ms, end_ms in (
        (ROOT_ID, "", "请求处理", 0, 100),
        (CHILD_A, ROOT_ID, child_name, 10, 70),
        (CHILD_B, ROOT_ID, child_name, 30, 90),
    ):
        spans.append({
            "traceId": TRACE_ID, "spanId": ident, "parentSpanId": parent, "name": name,
            "startTimeUnixNano": str(origin + start_ms * 1_000_000),
            "endTimeUnixNano": str(origin + end_ms * 1_000_000),
            "status": {"code": 1}, "attributes": [],
        })
    return {"resourceSpans": [{
        "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "任务服务"}}]},
        "scopeSpans": [{"spans": spans}],
    }]}


def test_empty_flamegraph_and_missing_trace(tmp_path):
    data = build_flamegraph(TRACE_ID, [])
    assert data == {
        "trace_id": TRACE_ID, "total_duration_ms": 0, "span_count": 0,
        "row_count": 0, "rows": [], "groups": [],
    }
    empty_svg = ET.fromstring(render_flamegraph_svg(data))
    assert "暂无跨度" in "".join(empty_svg.itertext())
    app = create_app(Settings(data_dir=tmp_path, allowed_roots=[tmp_path]), start_workers=False)
    with TestClient(app) as client:
        for suffix in ("flamegraph", "flamegraph.svg", "flamegraph.html"):
            assert client.get(f"/api/traces/{TRACE_ID}/{suffix}").status_code == 404
        assert client.get("/api/traces/invalid/flamegraph").status_code == 422


def test_imported_parallel_spans_keep_hierarchy_exclusive_time_and_raw_targets(tmp_path):
    settings = Settings(data_dir=tmp_path, allowed_roots=[tmp_path])
    with TestClient(create_app(settings, start_workers=False)) as client:
        imported = client.post("/api/traces/import", json=trace_payload())
        assert imported.status_code == 201 and imported.json()["accepted"] == 3

    # A fresh app reads the imported spans from SQLite, including original details.
    with TestClient(create_app(settings, start_workers=False)) as client:
        response = client.get(f"/api/traces/{TRACE_ID.upper()}/flamegraph")
        assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        graph = response.json()
        assert (graph["trace_id"], graph["span_count"], graph["total_duration_ms"]) == (TRACE_ID, 3, 100)
        spans = {row["span_id"]: row for row in graph["rows"]}
        root, left, right = (spans[ident] for ident in (ROOT_ID, CHILD_A, CHILD_B))
        assert (root["depth"], root["duration_ms"], root["exclusive_ms"]) == (0, 100, 20)
        assert left["parent_span_id"] == right["parent_span_id"] == ROOT_ID
        assert left["depth"] == right["depth"] == 1
        assert left["row"] != right["row"] and min(left["row"], right["row"]) > root["row"]
        assert (left["start_offset_ms"], right["start_offset_ms"]) == (10, 30)
        tools = next(group for group in graph["groups"] if group["name"] == "并行工具调用")
        assert (tools["call_count"], tools["total_duration_ms"], tools["exclusive_ms"]) == (2, 120, 120)
        original = {row["span_id"]: row for row in client.get(f"/api/traces/{TRACE_ID}").json()["spans"]}
        for row in graph["rows"]:
            assert row["call_count"] == 1 and row["raw"] == original[row["span_id"]]
            target = parse_qs(urlsplit(row["detail_url"]).query)
            assert target["trace_id"] == [TRACE_ID] and target["span_id"] == [row["span_id"]]


def test_svg_download_preserves_long_names_and_escapes_span_content(tmp_path):
    long_name = "工具调用" * 80 + '<script>alert("span")</script>&]]>'
    app = create_app(Settings(data_dir=tmp_path, allowed_roots=[tmp_path]), start_workers=False)
    with TestClient(app) as client:
        assert client.post("/api/traces/import", json=trace_payload(long_name)).status_code == 201
        exported = client.get(f"/api/traces/{TRACE_ID}/flamegraph.svg")
        page = client.get(f"/api/traces/{TRACE_ID}/flamegraph.html")
    assert exported.status_code == page.status_code == 200
    assert exported.headers["content-type"].startswith("image/svg+xml")
    assert exported.headers["content-disposition"] == f'attachment; filename="traceforge-{TRACE_ID}-flamegraph.svg"'
    assert exported.headers["cache-control"] == page.headers["cache-control"] == "no-store"
    svg = ET.fromstring(exported.content)
    blocks = [node for node in svg.findall(".//svg:g", SVG_NS) if node.get("data-span-id")]
    assert {node.get("data-span-id") for node in blocks} == {ROOT_ID, CHILD_A, CHILD_B}
    assert any(long_name in node.find("svg:title", SVG_NS).text for node in blocks)
    assert long_name not in exported.text and '<script>alert("span")</script>' not in page.text
    assert all(text in exported.text for text in ("独占耗时", "调用次数", "fg-detail-raw", "导出"))


def test_svg_download_replaces_xml_forbidden_characters_and_keeps_raw_json(tmp_path):
    name = "控制\x00\x01 字符 \ufffe \uffff 🙂"
    payload = trace_payload(name)
    payload["resourceSpans"][0]["scopeSpans"][0]["spans"][1]["attributes"] = [{
        "key": "custom.value", "value": {"stringValue": "raw\x02\ufffe"},
    }]
    app = create_app(Settings(data_dir=tmp_path, allowed_roots=[tmp_path]), start_workers=False)
    with TestClient(app) as client:
        assert client.post("/api/traces/import", json=payload).status_code == 201
        exported = client.get(f"/api/traces/{TRACE_ID}/flamegraph.svg")

    assert exported.status_code == 200
    svg = ET.fromstring(exported.content)
    metadata = json.loads(svg.find("svg:script[@id='fg-data']", SVG_NS).text)
    row = next(item for item in metadata["rows"] if item["span_id"] == CHILD_A)
    assert row["name"] == name
    assert row["raw"]["attributes"][0]["value"] == "raw\x02\ufffe"
    script = next(item.text for item in svg.findall("svg:script", SVG_NS)
                  if item.get("type") != "application/json")
    assert 'document.getElementById("fg-detail-raw").textContent = jsonForXml(row.raw);' in script
    assert r'return isXmlCharacter(codepoint) ? character : "\\u" + codepoint.toString(16).padStart(4, "0");' in script
    title = next(node.find("svg:title", SVG_NS).text for node in svg.findall(".//svg:g", SVG_NS)
                 if node.get("data-span-id") == CHILD_A)
    assert "\ufffd" in title and "🙂" in title and "\x00" not in exported.text
