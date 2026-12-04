import json
from pathlib import Path

from fastapi.testclient import TestClient

from traceforge.api import create_app
from traceforge.config import Settings

FIXTURE = Path(__file__).parent / "fixtures" / "live_tail" / "arrivals.json"


def test_live_tail_finds_new_error_trace_after_otlp_import(tmp_path):
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    groups = fixture["resourceSpans"]
    app = create_app(Settings(data_dir=tmp_path, allowed_roots=[tmp_path]), start_workers=False)

    with TestClient(app) as client:
        first_import = client.post("/api/traces/import", json={"resourceSpans": groups[:1]})
        assert first_import.status_code == 201
        assert first_import.json()["accepted"] == 1

        before_arrival = client.get("/api/traces/live-tail").json()
        assert [trace["trace_id"] for trace in before_arrival["traces"]] == ["a" * 32]

        second_import = client.post("/api/traces/import", json={"resourceSpans": groups[1:]})
        assert second_import.status_code == 201
        assert second_import.json()["accepted"] == 1

        live = client.get(
            "/api/traces/live-tail",
            params={
                "cursor": before_arrival["cursor"],
                "service": "checkout",
                "operation": "POST /checkout",
                "status": "error",
                "min_duration_ms": 400,
                "max_duration_ms": 500,
                "search": "POST",
                "newest_first": "true",
                "selected_trace_id": "b" * 32,
            },
        )
        assert live.status_code == 200
        body = live.json()
        assert body["cursor"] != before_arrival["cursor"]
        assert len(body["traces"]) == 1
        arrival = body["traces"][0]
        assert arrival["trace_id"] == "b" * 32
        assert body["selected_trace_id"] == arrival["trace_id"]
        assert body["selected_trace"]["trace_id"] == arrival["trace_id"]
        assert arrival["error"] is True
        assert arrival["is_new"] is True
        assert arrival["latency_ms"] == 450

        detail = client.get(f"/api/traces/{arrival['trace_id']}")
        assert detail.status_code == 200
        assert detail.json()["spans"][0]["name"] == "POST /checkout"
        assert detail.json()["spans"][0]["error"] is True

        workspace = client.post("/api/investigations", json={
            "title": "Checkout payment error",
            "owner": "on-call",
            "span_ids": [{"trace_id": arrival["trace_id"], "span_id": detail.json()["spans"][0]["span_id"]}],
        })
        assert workspace.status_code == 201
        linked = client.get("/api/traces/live-tail", params={"search": "payment authorization failed"}).json()
        saved_trace = next(trace for trace in linked["traces"] if trace["trace_id"] == arrival["trace_id"])
        assert saved_trace["investigation_id"] == workspace.json()["id"]
        assert saved_trace["investigation_url"] == f"/?view=service_map&investigation={workspace.json()['id']}"

        filtered_selection = client.get("/api/traces/live-tail", params={
            "cursor": live.json()["cursor"],
            "service": "missing-service",
            "selected_trace_id": arrival["trace_id"],
        })
        assert filtered_selection.status_code == 200
        assert filtered_selection.json()["traces"] == []
        assert filtered_selection.json()["selected_trace_id"] == arrival["trace_id"]
        assert filtered_selection.json()["selected_trace"]["trace_id"] == arrival["trace_id"]
