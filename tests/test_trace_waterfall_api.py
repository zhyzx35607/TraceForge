import json

from fastapi.testclient import TestClient

from traceforge.api import create_app
from traceforge.config import Settings

TRACE_ID = "a" * 32


def _span(span_id: str, start: int, end: int, parent: str | None, name: str) -> dict:
    return {
        "traceId": TRACE_ID,
        "spanId": span_id,
        "parentSpanId": parent or "",
        "name": name,
        "kind": 1,
        "startTimeUnixNano": str(start),
        "endTimeUnixNano": str(end),
        "attributes": [{"key": "custom.input", "value": {"stringValue": name}}],
    }


def test_trace_details_returns_compact_waterfall_with_nested_parallel_spans(tmp_path):
    app = create_app(Settings(data_dir=tmp_path, allowed_roots=[tmp_path]), start_workers=False)
    spans = [
        _span("0000000000000001", 1_000_000, 20_000_000, None, "request"),
        _span("0000000000000002", 2_000_000, 12_000_000, "0000000000000001", "fetch left"),
        _span("0000000000000003", 4_000_000, 6_000_000, "0000000000000002", "decode"),
        _span("0000000000000004", 8_000_000, 17_000_000, "0000000000000001", "fetch right"),
    ]
    payload = {"resourceSpans": [{
        "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "gateway"}}]},
        "scopeSpans": [{"spans": spans}],
    }]}

    with TestClient(app) as client:
        imported = client.post("/api/traces/import", json=payload)
        assert imported.status_code == 201

        # The endpoint has historically hidden this internal field; keep that
        # behavior covered while testing a real imported trace shape.
        with app.state.store.connect() as db:
            row = db.execute("SELECT data FROM trace_spans WHERE trace_id=? AND span_id=?",
                             (TRACE_ID, "0000000000000001")).fetchone()
            data = json.loads(row["data"])
            data["http_attributes"] = {"authorization": "private"}
            db.execute("UPDATE trace_spans SET data=? WHERE trace_id=? AND span_id=?",
                       (json.dumps(data), TRACE_ID, "0000000000000001"))

        response = client.get(f"/api/traces/{TRACE_ID}")

    assert response.status_code == 200
    detail = response.json()
    assert detail["trace_id"] == TRACE_ID
    assert "http_attributes" not in detail["spans"][0]
    assert detail["spans"][0]["attributes"]

    waterfall = detail["waterfall"]
    assert (waterfall["start_time_unix_nano"], waterfall["end_time_unix_nano"],
            waterfall["duration_ns"]) == (1_000_000, 20_000_000, 19_000_000)
    rows = waterfall["rows"]
    assert [(row["span_id"], row["parent_span_id"], row["depth"], row["duration_ns"])
            for row in rows] == [
        ("0000000000000001", None, 0, 19_000_000),
        ("0000000000000002", "0000000000000001", 1, 10_000_000),
        ("0000000000000003", "0000000000000002", 2, 2_000_000),
        ("0000000000000004", "0000000000000001", 1, 9_000_000),
    ]
    assert all("attributes" not in row for row in rows)
    assert waterfall["parallel_intervals"] == [{
        "start_time_unix_nano": 8_000_000,
        "end_time_unix_nano": 12_000_000,
        "duration_ns": 4_000_000,
        "span_ids": ["0000000000000002", "0000000000000004"],
    }]


def test_trace_events_are_stored_and_redacted_in_detail_api(tmp_path):
    app = create_app(Settings(data_dir=tmp_path, allowed_roots=[tmp_path]), start_workers=False)
    span = _span("0000000000000001", 1_000_000, 2_000_000, None, "request")
    span["events"] = [{
        "name": "exception",
        "timeUnixNano": "1500000",
        "attributes": [{"key": "db.password", "value": {"stringValue": "private-event-secret"}}],
    }]
    payload = {"resourceSpans": [{"scopeSpans": [{"spans": [span]}]}]}

    with TestClient(app) as client:
        imported = client.post("/api/traces/import", json=payload)
        detail_response = client.get(f"/api/traces/{TRACE_ID}")

    assert imported.status_code == 201
    assert imported.json()["summary"]["accepted_events"] == 1
    assert detail_response.status_code == 200
    stored_event = detail_response.json()["spans"][0]["events"][0]
    assert stored_event == {
        "name": "exception",
        "time_unix_nano": 1_500_000,
        "attributes": [{"key": "db.password", "value": "${DB_PASSWORD}"}],
    }
    assert "private-event-secret" not in detail_response.text
