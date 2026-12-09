from datetime import UTC, datetime

import pytest

from traceforge.saved_queries import SavedQueryConflict, SavedQueryNotFound, SavedQueryStore, filter_spans


def test_saved_query_lifecycle_is_owner_scoped_and_audited(tmp_path):
    store = SavedQueryStore(tmp_path / "traceforge.db")
    saved = store.create("user-a", "Checkout errors", {"search": "checkout", "from": "2026-01-01T00:00"})

    assert store.list("user-b") == []
    assert store.list("user-a")[0]["filters"] == {"from": "2026-01-01T00:00", "search": "checkout"}
    with pytest.raises(SavedQueryConflict):
        store.create("user-a", "checkout errors", {})

    renamed = store.rename("user-a", saved["id"], "Checkout failures")
    assert renamed["name"] == "Checkout failures"
    with pytest.raises(SavedQueryNotFound):
        store.delete("user-b", saved["id"])
    store.delete("user-a", saved["id"])
    assert store.list("user-a") == []
    assert [event["kind"] for event in store.events("user-a", saved["id"])] == [
        "saved_query.created", "saved_query.renamed", "saved_query.deleted",
    ]


def test_filter_spans_matches_service_status_and_inclusive_utc_window():
    start = int(datetime(2026, 1, 1, tzinfo=UTC).timestamp() * 1_000_000_000)
    spans = [
        {"trace_id": "a", "service": "Checkout", "start_time_unix_nano": start, "error": True},
        {"trace_id": "b", "service": "checkout-worker", "start_time_unix_nano": start + 1, "error": False},
        {"trace_id": "c", "service": "Billing", "start_time_unix_nano": start, "error": True},
    ]
    matching = filter_spans(spans, {
        "search": "CHECKOUT", "from": "2026-01-01T00:00:00Z", "until": "2026-01-01T00:00:00Z", "status": "error",
    })
    assert matching == [spans[0]]

    with pytest.raises(ValueError):
        filter_spans(spans, {"from": "later", "until": "earlier"})


def test_filter_spans_preserves_fractional_timestamp_boundaries():
    base = int(datetime(2026, 1, 1, tzinfo=UTC).timestamp()) * 1_000_000_000
    spans = [
        {"trace_id": "before", "service": "checkout", "start_time_unix_nano": base + 123_455_000},
        {"trace_id": "at", "service": "checkout", "start_time_unix_nano": base + 123_456_000},
        {"trace_id": "after", "service": "checkout", "start_time_unix_nano": base + 123_457_000},
    ]

    assert filter_spans(spans, {"from": "2026-01-01T00:00:00.123456Z"}) == [spans[1], spans[2]]
    assert filter_spans(spans, {"until": "2026-01-01T00:00:00.123456Z"}) == [spans[0], spans[1]]


def test_filter_spans_supports_exact_service_and_trace_search():
    spans = [
        {"trace_id": "checkout-123", "service": "checkout", "name": "GET /orders"},
        {"trace_id": "other-123", "service": "checkout-worker", "name": "GET /orders"},
        {"trace_id": "other-456", "service": "billing", "name": "GET /checkout"},
    ]

    assert filter_spans(spans, {"service": "CHECKOUT"}) == [spans[0]]
    assert filter_spans(spans, {"search": "checkout-123"}) == [spans[0]]

    with pytest.raises(ValueError):
        filter_spans(spans, {"service": "x" * 257})
