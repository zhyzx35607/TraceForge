import json
from pathlib import Path

from fastapi.testclient import TestClient

from traceforge.api import create_app
from traceforge.config import Settings
from traceforge.route_latency import query_route_latency

EXAMPLE = Path(__file__).parents[1] / "examples" / "route-latency" / "checkout-routes.json"
START = "2026-12-08T05:00:00Z"
END = "2026-12-08T05:02:00Z"


def test_route_aggregation_uses_nearest_rank_and_excludes_non_server_spans():
    common = {"service": "checkout", "kind": 2, "http_route": "/orders/{id}", "http_method": "GET"}
    spans = [
        {**common, "trace_id": "a", "span_id": "1", "start_time_unix_nano": 1,
         "end_time_unix_nano": 10_000_001, "error": False},
        {**common, "trace_id": "b", "span_id": "2", "start_time_unix_nano": 2,
         "end_time_unix_nano": 20_000_002, "error": True},
        {**common, "trace_id": "c", "span_id": "3", "start_time_unix_nano": 3,
         "end_time_unix_nano": 100_000_003, "error": False},
        {**common, "trace_id": "d", "span_id": "4", "start_time_unix_nano": 4,
         "end_time_unix_nano": 900_000_004, "kind": 1, "error": False},
        {"service": "worker", "trace_id": "e", "span_id": "5", "kind": 2,
         "start_time_unix_nano": 5, "end_time_unix_nano": 900_000_005, "error": False},
    ]

    result = query_route_latency(spans, sort="p95")
    route = result["routes"][0]
    assert result["percentile_method"] == "nearest_rank"
    assert (route["request_count"], route["error_count"], route["error_rate"]) == (3, 1, 1 / 3)
    assert (route["p50_ms"], route["p95_ms"]) == (20, 100)
    assert route["slowest_trace_id"] == "c"
    assert result["services"] == ["checkout"]


def test_imported_otlp_routes_filter_and_open_slowest_entry_and_error_groups(tmp_path, monkeypatch):
    monkeypatch.setattr("traceforge.api.docker_available", lambda: False)
    app = create_app(Settings(data_dir=tmp_path, allowed_roots=[tmp_path]), start_workers=False)
    with TestClient(app) as client:
        imported = client.post("/api/traces/import", json=json.loads(EXAMPLE.read_text(encoding="utf-8")))
        assert imported.status_code == 201
        assert imported.json()["accepted"] == 10

        response = client.get("/api/route-latency", params={
            "service": "checkout", "start": START, "end": END, "sort": "request_count",
        })
        assert response.status_code == 200
        body = response.json()
        assert body["services"] == ["catalog", "checkout"]
        orders = next(route for route in body["routes"] if route["route"] == "/v1/orders/{orderId}")
        assert (orders["request_count"], orders["error_count"], orders["error_rate"]) == (5, 1, 0.2)
        assert (orders["p50_ms"], orders["p95_ms"]) == (120, 1500)
        assert (orders["slowest_trace_id"], orders["slowest_span_id"]) == (
            "00000000000000000000000000000005", "0000000000000005",
        )
        missing = next(route for route in body["routes"] if route["route_status"] == "untemplated")
        assert missing["route"] == "未归一化 · GET /legacy/orders/8493"

        detail = client.get(f"/api/traces/{orders['slowest_trace_id']}")
        assert detail.status_code == 200
        entry_span = next(span for span in detail.json()["spans"] if span["span_id"] == orders["slowest_span_id"])
        assert entry_span["service"] == "checkout"
        assert entry_span["kind"] == 2
        assert entry_span["http_route"] == orders["route"]

        error_groups = client.get("/api/error-groups", params={"service": "checkout"})
        assert error_groups.status_code == 200
        assert error_groups.json()["total_failures"] == 2

        by_error = client.get("/api/route-latency", params={
            "service": "checkout", "start": START, "end": END, "sort": "error_rate",
        })
        assert by_error.status_code == 200
        assert by_error.json()["routes"][0]["route"] == "/v1/payments"

        later_window = client.get("/api/route-latency", params={
            "service": "checkout", "start": START, "end": "2026-12-08T05:04:00Z",
            "sort": "p95",
        })
        later_orders = next(route for route in later_window.json()["routes"]
                            if route["route"] == "/v1/orders/{orderId}")
        assert (later_orders["request_count"], later_orders["p95_ms"]) == (6, 5000)

