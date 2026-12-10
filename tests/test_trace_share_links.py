from fastapi.testclient import TestClient

from traceforge.api import create_app
from traceforge.config import Settings


def test_share_links_open_trace_and_existing_span(tmp_path):
    trace_id = "a" * 32
    span_id = "1" * 16
    app = create_app(Settings(data_dir=tmp_path, allowed_roots=[tmp_path]), start_workers=False)
    payload = {
        "resourceSpans": [{
            "resource": {"attributes": [{"key": "service.name", "value": {"stringValue": "checkout"}}]},
            "scopeSpans": [{"spans": [{
                "traceId": trace_id,
                "spanId": span_id,
                "name": "GET /checkout",
                "kind": 2,
                "startTimeUnixNano": "1000000000",
                "endTimeUnixNano": "1010000000",
            }]}],
        }],
    }

    with TestClient(app) as client:
        assert client.post("/api/traces/import", json=payload).status_code == 201
        trace_link = client.get(f"/api/traces/{trace_id}/share-link")
        span_link = client.get(f"/api/traces/{trace_id}/share-link", params={"span_id": span_id})

        assert trace_link.json() == {"url": f"/?view=service_map&trace_id={trace_id}#trace-detail"}
        assert span_link.json() == {
            "url": f"/?view=service_map&trace_id={trace_id}&span_id={span_id}#trace-detail"
        }
        assert client.get(f"/api/traces/{trace_id}/share-link", params={"span_id": "2" * 16}).status_code == 404
        assert client.get(f"/api/traces/{trace_id}/share-link", params={"span_id": "bad"}).status_code == 422
