import json
from pathlib import Path

from fastapi.testclient import TestClient

from traceforge.api import create_app
from traceforge.config import Settings

ROUTE_FIXTURE = Path(__file__).parents[1] / "examples" / "route-latency" / "checkout-routes.json"
DEPENDENCY_FIXTURE = Path(__file__).parents[1] / "examples" / "traces" / "investigation-sample.json"
ROUTE_TRACE_ID = "00000000000000000000000000000005"
SECOND_ROUTE_TRACE_ID = "00000000000000000000000000000007"
DEPENDENCY_TRACE_ID = "a" * 32


def test_bookmarked_requests_survive_app_restart_and_reopen_trace_context(tmp_path, monkeypatch):
    monkeypatch.setattr("traceforge.api.docker_available", lambda: False)
    data_dir = tmp_path / "data"
    settings = Settings(data_dir=data_dir, allowed_roots=[tmp_path])
    app = create_app(settings, start_workers=False)

    with TestClient(app) as client:
        assert client.post("/api/traces/import", json=json.loads(ROUTE_FIXTURE.read_text(encoding="utf-8"))).status_code == 201
        assert client.post("/api/traces/import", json=json.loads(DEPENDENCY_FIXTURE.read_text(encoding="utf-8"))).status_code == 201

        search = client.get("/api/traces/search", params={"search": "checkout", "status_code": "5xx"}).json()
        found = {item["trace_id"] for item in search["results"]}
        assert {ROUTE_TRACE_ID, SECOND_ROUTE_TRACE_ID} <= found

        for trace_id, note in ((ROUTE_TRACE_ID, "关注订单请求超时"),
                               (SECOND_ROUTE_TRACE_ID, "排查支付失败")):
            saved = client.put(f"/api/traces/{trace_id}/bookmark", json={"note": note})
            assert saved.status_code == 200, saved.text
            assert saved.json()["note"] == note

        bookmarks = client.get("/api/request-bookmarks").json()["bookmarks"]
        assert {item["trace_id"] for item in bookmarks} == {ROUTE_TRACE_ID, SECOND_ROUTE_TRACE_ID}
        assert client.get(f"/api/traces/{ROUTE_TRACE_ID}").json()["bookmark"]["note"] == "关注订单请求超时"

        # A real multi-service trace keeps the existing dependency graph entry usable.
        service_map = client.get("/api/service-map", params={"trace_id": DEPENDENCY_TRACE_ID}).json()
        assert service_map["edges"]

    # A fresh application object against the same data directory represents a process restart.
    restarted = create_app(settings, start_workers=False)
    with TestClient(restarted) as client:
        restored = client.get("/api/request-bookmarks").json()
        assert {item["trace_id"] for item in restored["bookmarks"]} == {ROUTE_TRACE_ID, SECOND_ROUTE_TRACE_ID}
        assert client.get(f"/api/traces/{SECOND_ROUTE_TRACE_ID}").json()["bookmark"]["note"] == "排查支付失败"
        search = client.get("/api/traces/search", params={"search": "checkout", "status_code": "5xx"}).json()
        by_id = {item["trace_id"]: item for item in search["results"]}
        assert by_id[ROUTE_TRACE_ID]["bookmarked"] is True
        assert by_id[ROUTE_TRACE_ID]["bookmark_note"] == "关注订单请求超时"
