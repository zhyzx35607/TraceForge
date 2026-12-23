import json
from pathlib import Path

from fastapi.testclient import TestClient

from traceforge.api import create_app
from traceforge.config import Settings

TRACE = "a" * 32


def test_bookmark_persist_reopen_filter_and_export_bundled_trace(tmp_path):
    payload = json.loads((Path(__file__).parents[1] / "examples/traces/investigation-sample.json").read_text(encoding="utf-8"))
    settings = Settings(data_dir=tmp_path / "data", allowed_roots=[tmp_path])
    with TestClient(create_app(settings, start_workers=False)) as client:
        imported = client.post("/api/traces/import", json=payload)
        assert imported.status_code == 201 and imported.json()["accepted"] == 3
        trace = client.get(f"/api/traces/{TRACE}").json()
        selected = trace["spans"][1:]
        assert client.post("/api/investigations", json={
            "title": "   ", "owner": "on-call",
            "span_ids": [{"trace_id": TRACE, "span_id": selected[0]["span_id"]}],
        }).status_code == 422
        annotation = client.put(f"/api/traces/{TRACE}/spans/{selected[0]['span_id']}/annotation", json={
            "bookmarked": True, "labels": ["checkout", "latency"], "note": "Check the pool timeout",
            "severity": "critical",
        })
        assert annotation.status_code == 200 and annotation.json()["bookmarked"] is True
        created = client.post("/api/investigations", json={
            "title": "Checkout database timeout", "owner": "on-call",
            "span_ids": [{"trace_id": TRACE, "span_id": span["span_id"]} for span in selected],
        })
        assert created.status_code == 201
        investigation_id = created.json()["id"]
        assert client.get("/api/investigations").json()[0]["span_count"] == 2
        assert len(client.get(f"/api/investigations/{investigation_id}?errors_only=true").json()["spans"]) == 2

    # Recreate the real app over the same on-disk database to verify reopen behavior.
    with TestClient(create_app(settings, start_workers=False)) as reopened:
        restored = reopened.get(f"/api/investigations/{investigation_id}").json()
        assert restored["owner"] == "on-call" and len(restored["spans"]) == 2
        assert restored["spans"][0]["note"] == "Check the pool timeout"
        assert restored["spans"][0]["duration_ns"] > 0
        assert restored["spans"][0]["error_message"] == "database timeout"
        assert reopened.get(f"/api/traces/{TRACE}").json()["spans"][1]["bookmarked"] is True
        html = reopened.get(f"/api/investigations/{investigation_id}/export?format=html")
        markdown = reopened.get(f"/api/investigations/{investigation_id}/export?format=markdown")
        assert html.status_code == markdown.status_code == 200
        assert "database timeout" in html.text and "Check the pool timeout" in html.text
        assert "database timeout" in markdown.text and "critical" in markdown.text
        assert f"/api/traces/{TRACE}" in html.text
        with reopened.app.state.store.connect() as db:
            audit = [row["kind"] for row in db.execute("SELECT kind FROM investigation_events ORDER BY id")]
        assert audit == ["span.annotation.updated", "investigation.created"]
        cleared = reopened.put(f"/api/investigations/{investigation_id}", json={
            "title": restored["title"], "owner": restored["owner"], "span_ids": [],
        })
        assert cleared.status_code == 200 and cleared.json()["spans"] == []
