"""Functional projection checks for trace-detail waterfall data."""

from decimal import Decimal

import pytest

from traceforge.trace_waterfall import WaterfallInputError, build_waterfall_rows


def span(span_id, start, end, parent=None, name=None, **extra):
    return {
        "trace_id": "a" * 32,
        "span_id": span_id,
        "parent_span_id": parent,
        "name": name or span_id,
        "start_time_unix_nano": start,
        "end_time_unix_nano": end,
        **extra,
    }


def test_build_waterfall_keeps_tree_order_details_and_parallel_window():
    result = build_waterfall_rows([
        span("db", 20, 70, "root", "DB query", attributes={"db.statement": "select 1"}),
        span("root", 0, 100, name="request"),
        span("cache", 30, 80, "root", "cache lookup"),
        span("nested", 35, 40, "db", "row decode"),
    ], name_filter="CACHE")

    assert [(row["span_id"], row["depth"]) for row in result["rows"]] == [
        ("root", 0), ("db", 1), ("nested", 2), ("cache", 1),
    ]
    assert [(row["start_time_unix_nano"], row["end_time_unix_nano"], row["duration_ns"])
            for row in result["rows"]] == [
        (0, 100, 100), (20, 70, 50), (35, 40, 5), (30, 80, 50),
    ]
    assert result["rows"][1]["attributes"] == {"db.statement": "select 1"}
    assert [row["matches_filter"] for row in result["rows"]] == [False, False, False, True]
    assert result["rows"][0]["children"] == ["db", "cache"]
    assert result["parallel_intervals"] == [
        {
            "start_time_unix_nano": 30,
            "end_time_unix_nano": 35,
            "duration_ns": 5,
            "span_ids": ["cache", "db"],
        },
        {
            "start_time_unix_nano": 35,
            "end_time_unix_nano": 40,
            "duration_ns": 5,
            "span_ids": ["cache", "nested"],
        },
        {
            "start_time_unix_nano": 40,
            "end_time_unix_nano": 70,
            "duration_ns": 30,
            "span_ids": ["cache", "db"],
        },
    ]
    assert (result["start_time_unix_nano"], result["end_time_unix_nano"], result["duration_ns"]) == (0, 100, 100)


def test_waterfall_rejects_invalid_or_mixed_trace_records_and_keeps_cycles_visible():
    with pytest.raises(WaterfallInputError, match="多个 trace"):
        build_waterfall_rows([span("a", 0, 1), span("b", 1, 2) | {"trace_id": "b" * 32}])
    with pytest.raises(WaterfallInputError, match="结束时间早于"):
        build_waterfall_rows([span("a", 2, 1)])

    cyclic = build_waterfall_rows([span("a", 0, 5, "b"), span("b", 1, 4, "a")])
    assert len(cyclic["rows"]) == 2
    assert sum(row["parent_span_id"] is None for row in cyclic["rows"]) == 1
    assert {row["span_id"] for row in cyclic["rows"]} == {"a", "b"}


def test_waterfall_rejects_fractional_decimal_timestamps():
    with pytest.raises(WaterfallInputError, match="必须是整数"):
        build_waterfall_rows([span("fractional", Decimal("1.5"), 2)])


def test_waterfall_stops_consuming_iterables_at_the_span_limit():
    consumed = 0

    def spans():
        nonlocal consumed
        for index in range(10):
            consumed += 1
            yield span(str(index), index, index + 1)

    with pytest.raises(WaterfallInputError, match="最多支持 2 个 span"):
        build_waterfall_rows(spans(), max_spans=2)

    assert consumed == 3


def test_waterfall_handles_maximum_deeply_nested_trace():
    count = 10_000
    spans = [
        span(
            f"s{index:05}",
            index,
            2 * count - index,
            f"s{index - 1:05}" if index else None,
        )
        for index in range(count)
    ]

    result = build_waterfall_rows(spans)

    assert len(result["rows"]) == count
    assert result["rows"][-1]["depth"] == count - 1
    assert result["parallel_intervals"] == []
