import json

from traceforge.request_bookmarks import RequestBookmarks
from traceforge.store import Store


def test_request_bookmark_survives_reopen_updates_and_audits(tmp_path):
    db_path = tmp_path / "traceforge.sqlite3"
    store = Store(db_path)
    trace_id = "b" * 32
    store.import_trace_spans([{
        "trace_id": trace_id, "span_id": "1" * 16, "kind": 2,
        "start_time_unix_nano": 1_700_000_000_000_000_000,
        "end_time_unix_nano": 1_700_000_000_080_000_000,
        "service": "结算服务", "name": "POST /订单", "status_code": 1,
    }], {"accepted": 1, "rejected": 0})

    bookmarks = RequestBookmarks(db_path)
    metadata = {
        "started_at": "2023-11-14T22:13:20Z", "entry_service": "结算服务",
        "http_status_code": 503, "duration_ms": 80, "path": "/订单", "span_count": 1,
    }
    first = bookmarks.save(trace_id, "持续关注支付失败", metadata=metadata)
    assert first["note"] == "持续关注支付失败"
    assert bookmarks.save(trace_id, "持续关注支付失败", metadata=metadata) == first
    assert bookmarks.save(trace_id, "持续关注支付重试", metadata=metadata)["note"] == "持续关注支付重试"

    reopened = RequestBookmarks(db_path)
    assert reopened.list() == [reopened.get(trace_id)]
    assert reopened.get(trace_id)["note"] == "持续关注支付重试"
    assert {key: reopened.get(trace_id)[key] for key in metadata} == metadata
    assert reopened.delete(trace_id)
    assert reopened.get(trace_id) is None
    with store.connect() as db:
        events = [row["kind"] for row in db.execute(
            "SELECT kind FROM request_bookmark_events WHERE trace_id=? ORDER BY id", (trace_id,)
        )]
        payloads = [json.loads(row["payload"]) for row in db.execute(
            "SELECT payload FROM request_bookmark_events WHERE trace_id=? ORDER BY id", (trace_id,)
        )]
    assert events == ["request_bookmark.created", "request_bookmark.updated", "request_bookmark.deleted"]
    assert payloads[1] == {"metadata_changed": False, "note_changed": True}

