import json
from pathlib import Path

from fastapi.testclient import TestClient

from traceforge.api import create_app
from traceforge.config import Settings

TRACE = "b" * 32
DATABASE_SPAN = "2121212121212121"
INVENTORY_SPAN = "2415151515151515"


def test_bookmark_list_filter_reopen_and_unbookmark_real_trace(tmp_path):
    fixture = Path(__file__).parents[1] / "examples/traces/slow-fast-db-comparison.json"
    payload = json.loads(fixture.read_text(encoding="utf-8"))
    settings = Settings(data_dir=tmp_path / "data", allowed_roots=[tmp_path])
    with TestClient(create_app(settings, start_workers=False)) as client:
        imported = client.post("/api/traces/import", json=payload)
        assert imported.status_code == 201
        for span_id, note in ((DATABASE_SPAN, "检查数据库查询耗时"), (INVENTORY_SPAN, "核对库存接口耗时")):
            service_labels = ["database"] if span_id == DATABASE_SPAN else ["inventory"]
            severity = "high" if span_id == DATABASE_SPAN else "medium"
            response = client.put(f"/api/traces/{TRACE}/spans/{span_id}/annotation", json={
                "bookmarked": True, "labels": service_labels, "note": note, "severity": severity,
            })
            assert response.status_code == 200

        result = client.get("/api/span-bookmarks").json()
        assert result["services"] == ["库存服务", "订单数据库"]
        bookmarks = {item["span_id"]: item for item in result["bookmarks"]}
        assert set(bookmarks) == {DATABASE_SPAN, INVENTORY_SPAN}
        assert bookmarks[DATABASE_SPAN]["duration_ms"] == 70
        assert bookmarks[DATABASE_SPAN]["trace_time"] == "2023-11-14T22:13:21.01Z"
        assert bookmarks[DATABASE_SPAN]["note"] == "检查数据库查询耗时"
        assert bookmarks[DATABASE_SPAN]["labels"] == ["database"]
        assert bookmarks[DATABASE_SPAN]["severity"] == "high"
        assert bookmarks[INVENTORY_SPAN]["duration_ms"] == 15
        assert bookmarks[INVENTORY_SPAN]["note"] == "核对库存接口耗时"
        filtered = client.get("/api/span-bookmarks", params={"service": "订单数据库"}).json()
        assert [item["span_id"] for item in filtered["bookmarks"]] == [DATABASE_SPAN]
        assert filtered["services"] == result["services"]

    # Reopen the app over the same database and verify bookmarks still resolve to their exact spans.
    with TestClient(create_app(settings, start_workers=False)) as reopened:
        restored = reopened.get("/api/span-bookmarks").json()["bookmarks"]
        assert {(item["trace_id"], item["span_id"]) for item in restored} == {
            (TRACE, DATABASE_SPAN), (TRACE, INVENTORY_SPAN),
        }
        details = reopened.get(f"/api/traces/{TRACE}").json()["spans"]
        assert all(next(span for span in details if span["span_id"] == item["span_id"])["bookmarked"]
                   for item in restored)
        removed = reopened.put(f"/api/traces/{TRACE}/spans/{DATABASE_SPAN}/annotation", json={
            "bookmarked": False, "labels": ["database"], "note": "检查数据库查询耗时", "severity": "high",
        })
        assert removed.status_code == 200
        remaining = reopened.get("/api/span-bookmarks").json()["bookmarks"]
        assert [item["span_id"] for item in remaining] == [INVENTORY_SPAN]
        stored_database_span = next(
            span for span in reopened.get(f"/api/traces/{TRACE}").json()["spans"]
            if span["span_id"] == DATABASE_SPAN
        )
        assert stored_database_span["labels"] == ["database"]
        assert stored_database_span["severity"] == "high"
        with reopened.app.state.store.connect() as db:
            events = [json.loads(row["payload"]) for row in db.execute(
                "SELECT payload FROM investigation_events WHERE kind='span.annotation.updated' ORDER BY id")]
        assert len(events) == 3
        assert events[-1]["after"]["bookmarked"] is False
