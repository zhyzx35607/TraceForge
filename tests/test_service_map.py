from fastapi.testclient import TestClient

from traceforge.api import create_app
from traceforge.config import Settings


def attribute(key, value):
    kind = "intValue" if isinstance(value, int) else "stringValue"
    return {"key": key, "value": {kind: str(value) if isinstance(value, int) else value}}


def span(trace, ident, parent, name, kind, start, status=1, http_status=200, peer=None):
    attrs = [attribute("http.status_code", http_status)]
    if peer:
        attrs.append(attribute("peer.service", peer))
    return {"traceId": trace, "spanId": ident, "parentSpanId": parent or "", "name": name,
            "kind": kind, "startTimeUnixNano": str(start), "endTimeUnixNano": str(start + 3_000_000),
            "status": {"code": status}, "attributes": attrs}


def otlp_payload():
    successful = "a" * 32
    failed = "b" * 32
    unrelated = "c" * 32
    orphaned = "d" * 32
    grouped = {
        "catalog": [span("e" * 32, "0000000000000014", None, "catalog warmup", 1, 8_000_000_000)],
        "gateway": [
            span(successful, "0000000000000001", None, "GET /checkout", 2, 1_000_000_000),
            span(successful, "0000000000000002", "0000000000000001", "GET billing/charge", 3, 2_000_000_000, peer="billing"),
            span(failed, "0000000000000003", None, "GET /checkout", 2, 3_000_000_000),
            span(failed, "0000000000000004", "0000000000000003", "GET billing/charge", 3, 4_000_000_000,
                 status=2, http_status=500, peer="billing"),
            span(unrelated, "0000000000000005", None, "GET /search", 2, 5_000_000_000),
            span(unrelated, "0000000000000006", "0000000000000005", "GET search", 3, 6_000_000_000, peer="search"),
        ],
        "billing": [
            span(successful, "0000000000000011", "0000000000000002", "/charge", 2, 2_100_000_000),
            span(failed, "0000000000000012", "0000000000000004", "/charge", 2, 4_100_000_000,
                 status=2, http_status=500),
            span(orphaned, "0000000000000013", "ffffffffffffffff", "/orphan", 2, 7_000_000_000),
        ],
    }
    return {"resourceSpans": [
        {"resource": {"attributes": [attribute("service.name", service)]},
         "scopeSpans": [{"spans": service_spans}]}
        for service, service_spans in grouped.items()
    ]}


def test_imported_client_server_pairs_are_counted_once_and_details_are_exact(tmp_path):
    app = create_app(Settings(data_dir=tmp_path, allowed_roots=[tmp_path]), start_workers=False)
    with TestClient(app) as client:
        imported = client.post("/api/traces/import", json=otlp_payload())
        assert imported.status_code == 201
        assert imported.json()["accepted"] == 10

        graph = client.get("/api/service-map").json()
        assert next(node for node in graph["nodes"] if node["service"] == "catalog")["spans"] == 1
        edge = next(item for item in graph["edges"] if item["source"] == "gateway" and item["target"] == "billing")
        assert (edge["calls"], edge["errors"], edge["client_duration_ms"]["count"]) == (2, 1, 2)
        assert edge["client_duration_ms"]["total"] == 6.0
        details = client.get(f"/api/service-map/edges/{edge['id']}").json()
        assert set(details["trace_ids"]) == {"a" * 32, "b" * 32}
        assert {span_id for call in details["calls"] for span_id in call["span_ids"]} == {
            "0000000000000002", "0000000000000011", "0000000000000004", "0000000000000012"
        }
        assert {call["error"] for call in details["calls"]} == {False, True}
        assert len(details["calls"]) == 2

        timing = client.get(f"/api/traces/{'a' * 32}/service-timing").json()
        assert timing["services"] == [
            {"service": "gateway", "calls": 2, "total_duration_ns": 6_000_000,
             "average_duration_ns": 3_000_000},
            {"service": "billing", "calls": 1, "total_duration_ns": 3_000_000,
             "average_duration_ns": 3_000_000},
        ]
        billing = client.get(f"/api/traces/{'a' * 32}/service-timing?service=billing").json()
        assert billing["selected_service"] == "billing"
        assert {span["service"] for span in billing["requests"]} == {"billing"}
        assert {span["span_id"] for span in billing["requests"]} == {"0000000000000011"}

        missing = next(item for item in graph["edges"] if item["relation"] == "missing_parent")
        missing_details = client.get(f"/api/service-map/edges/{missing['id']}").json()
        assert missing_details["trace_ids"] == ["d" * 32]
        assert client.get(f"/api/traces/{'a' * 32}").json()["spans"]
        with app.state.store.connect() as db:
            event = db.execute("SELECT kind FROM trace_imports WHERE id=?", (imported.json()["import_id"],)).fetchone()
        assert event[0] == "trace.imported"


def test_service_map_time_window_filters_calls_and_detail_links(tmp_path):
    app = create_app(Settings(data_dir=tmp_path, allowed_roots=[tmp_path]), start_workers=False)
    with TestClient(app) as client:
        client.post("/api/traces/import", json=otlp_payload())

        graph = client.get("/api/service-map", params={"after": 4, "before": 4}).json()
        edge = next(item for item in graph["edges"] if item["source"] == "gateway" and item["target"] == "billing")
        assert (edge["calls"], edge["errors"], edge["client_duration_ms"]["average"]) == (1, 1, 3.0)
        assert edge["client_duration_ms"]["total"] == 3.0

        details = client.get(f"/api/service-map/edges/{edge['id']}", params={"after": 4, "before": 4}).json()
        assert details["trace_ids"] == ["b" * 32]
        assert len(details["calls"]) == 1
        assert details["calls"][0]["error"] is True

        for params in ({"after": 4, "before": 3}, {"after": 1e308}, {"before": 1e308}):
            assert client.get("/api/service-map", params=params).status_code == 422
