import json
from pathlib import Path

from fastapi.testclient import TestClient

from traceforge.api import create_app
from traceforge.config import Settings

FIXTURE = Path(__file__).parents[1] / "examples" / "traces" / "investigation-sample.json"


def test_imported_trace_previews_and_downloads_incident_report(tmp_path):
    payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
    trace_id = payload["resourceSpans"][0]["scopeSpans"][0]["spans"][0]["traceId"]
    app = create_app(Settings(data_dir=tmp_path, allowed_roots=[tmp_path]), start_workers=False)

    with TestClient(app) as client:
        imported = client.post("/api/traces/import", json=payload)
        assert imported.status_code == 201
        detail = client.get(f"/api/traces/{trace_id}")
        assert detail.status_code == 200 and len(detail.json()["spans"]) == 3

        preview = client.get(f"/api/traces/{trace_id}/incident-report", params={"format": "json"})
        download = client.get(f"/api/traces/{trace_id}/incident-report", params={"format": "markdown"})

    assert preview.status_code == download.status_code == 200
    assert preview.headers["cache-control"] == download.headers["cache-control"] == "no-store"
    report = preview.json()
    assert report["trace_ids"] == [trace_id]
    assert report["span_count"] == 3 and report["error_count"] == 2

    spans = [report["timeline"][0], *report["timeline"][0]["children"]]
    assert spans[0]["name"] == "POST /checkout" and spans[0]["duration"] == "250.00 ms"
    database_call = next(span for span in spans if span["name"] == "SELECT orders")
    assert database_call["duration"] == "190.00 ms"
    assert database_call["error"] and "database timeout" in database_call["error_messages"]

    markdown = download.text
    assert download.headers["content-type"].startswith("text/markdown")
    assert "attachment;" in download.headers["content-disposition"]
    assert trace_id in markdown and "POST /checkout" in markdown
    assert "SELECT orders" in markdown and "database timeout" in markdown
    assert "250.00 ms" in markdown and "190.00 ms" in markdown
