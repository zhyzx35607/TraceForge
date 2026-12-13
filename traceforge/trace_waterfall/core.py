"""Prepare trace spans for an interactive timeline waterfall.

The frontend can keep the original span payload for its detail drawer while using
this deterministic projection for ordering, hierarchy, and parallel-stage hints.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from itertools import islice
from typing import Any

MAX_WATERFALL_SPANS = 10_000


class WaterfallInputError(ValueError):
    """Raised when spans cannot form a bounded, time-ordered waterfall."""


class _AncestorIndex:
    """Find the deepest active ancestor of a preorder position in O(log n)."""

    def __init__(self, size: int) -> None:
        capacity = 1
        while capacity < size:
            capacity <<= 1
        self.capacity = capacity
        self.max_end = [-1] * (capacity * 2)

    def update(self, position: int, end: int) -> None:
        node = self.capacity + position
        self.max_end[node] = end
        node //= 2
        while node:
            left, right = self.max_end[node * 2], self.max_end[node * 2 + 1]
            self.max_end[node] = max(left, right)
            node //= 2

    def deepest_containing(self, position: int) -> int | None:
        """Return the rightmost active interval containing position."""
        query_right = position + 1

        def search(node: int, left: int, right: int) -> int | None:
            if left >= query_right or self.max_end[node] <= position:
                return None
            if right - left == 1:
                return left
            middle = (left + right) // 2
            found = search(node * 2 + 1, middle, right)
            if found is not None:
                return found
            return search(node * 2, left, middle)

        return search(1, 0, self.capacity)


class _Fenwick:
    """Point updates and subtree activity counts over preorder positions."""

    def __init__(self, size: int) -> None:
        self.values = [0] * (size + 1)

    def update(self, position: int, delta: int) -> None:
        index = position + 1
        while index < len(self.values):
            self.values[index] += delta
            index += index & -index

    def prefix(self, end: int) -> int:
        total = 0
        index = end
        while index:
            total += self.values[index]
            index -= index & -index
        return total

    def range_sum(self, start: int, end: int) -> int:
        return self.prefix(end) - self.prefix(start)


def _integer(value: object, field: str, span_id: str) -> int:
    if isinstance(value, bool):
        raise WaterfallInputError(f"span {span_id!r} 的 {field} 必须是整数")
    try:
        result = int(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise WaterfallInputError(f"span {span_id!r} 的 {field} 必须是整数") from exc
    # int(1.5) silently truncates and would make the visual misleading.
    if not isinstance(value, str) and value != result:
        raise WaterfallInputError(f"span {span_id!r} 的 {field} 必须是整数")
    return result


def _parallel_intervals(rows: list[dict[str, Any]], parent_by_id: dict[str, str | None]) -> list[dict[str, Any]]:
    """Return coalesced intervals where at least two non-ancestor spans run.

    Parent/child overlap is expected in a trace and is not parallel work. During
    each sweep segment only active leaves are retained, so sibling branches (and
    overlapping roots) are the stages exposed to the UI.
    """
    events: dict[int, list[tuple[int, str]]] = {}
    for row in rows:
        start, end, span_id = row["start_time_unix_nano"], row["end_time_unix_nano"], row["span_id"]
        if end <= start:
            continue
        events.setdefault(start, []).append((1, span_id))
        events.setdefault(end, []).append((-1, span_id))
    if len(events) < 2:
        return []

    # A preorder number maps every subtree to a contiguous range. Two segment
    # indexes find the nearest active/leaf ancestor, while a Fenwick tree tells
    # whether a span has active descendants. This avoids comparing every active
    # pair at every timestamp (quadratic or worse for large nested traces).
    children: dict[str | None, list[str]] = {}
    for span_id, parent in parent_by_id.items():
        children.setdefault(parent, []).append(span_id)
    for siblings in children.values():
        siblings.sort()
    entry: dict[str, int] = {}
    exit_: dict[str, int] = {}
    preorder: list[str] = []
    stack = [(root, False) for root in reversed(children.get(None, []))]
    while stack:
        span_id, exiting = stack.pop()
        if exiting:
            exit_[span_id] = len(preorder)
            continue
        entry[span_id] = len(preorder)
        preorder.append(span_id)
        stack.append((span_id, True))
        stack.extend((child, False) for child in reversed(children.get(span_id, [])))

    active_index = _AncestorIndex(len(preorder))
    leaf_index = _AncestorIndex(len(preorder))
    active_count = _Fenwick(len(preorder))
    leaf_ids: set[str] = set()
    leaf_revision = 0

    def add_leaf(span_id: str) -> None:
        nonlocal leaf_revision
        if span_id not in leaf_ids:
            leaf_ids.add(span_id)
            leaf_index.update(entry[span_id], exit_[span_id])
            leaf_revision += 1

    def remove_leaf(span_id: str) -> None:
        nonlocal leaf_revision
        if span_id in leaf_ids:
            leaf_ids.remove(span_id)
            leaf_index.update(entry[span_id], -1)
            leaf_revision += 1

    def activate(span_id: str) -> None:
        # An active leaf ancestor stops being a leaf when this span starts.
        ancestor_position = leaf_index.deepest_containing(entry[span_id])
        if ancestor_position is not None:
            remove_leaf(preorder[ancestor_position])
        position = entry[span_id]
        active_count.update(position, 1)
        active_index.update(position, exit_[span_id])
        if active_count.range_sum(position, exit_[span_id]) == 1:
            add_leaf(span_id)

    def deactivate(span_id: str) -> None:
        was_leaf = span_id in leaf_ids
        if was_leaf:
            remove_leaf(span_id)
        position = entry[span_id]
        active_count.update(position, -1)
        active_index.update(position, -1)
        if was_leaf:
            ancestor_position = active_index.deepest_containing(position)
            if ancestor_position is not None:
                ancestor = preorder[ancestor_position]
                if active_count.range_sum(entry[ancestor], exit_[ancestor]) == 1:
                    add_leaf(ancestor)

    intervals: list[dict[str, Any]] = []
    points = sorted(events)
    cached_revision = -1
    cached_leaves: tuple[str, ...] = ()
    for index, point in enumerate(points[:-1]):
        # End events are applied before starts at the same timestamp, but the
        # active set is only observed after all events for this point.
        for kind, span_id in sorted(events[point], key=lambda item: item[0]):
            if kind < 0:
                deactivate(span_id)
            else:
                activate(span_id)
        next_point = points[index + 1]
        if next_point <= point:
            continue
        if len(leaf_ids) < 2:
            continue
        if cached_revision != leaf_revision:
            cached_leaves = tuple(sorted(leaf_ids))
            cached_revision = leaf_revision
        leaves = list(cached_leaves)
        if intervals and intervals[-1]["end_time_unix_nano"] == point and intervals[-1]["span_ids"] == leaves:
            intervals[-1]["end_time_unix_nano"] = next_point
            intervals[-1]["duration_ns"] += next_point - point
        else:
            intervals.append({
                "start_time_unix_nano": point,
                "end_time_unix_nano": next_point,
                "duration_ns": next_point - point,
                "span_ids": leaves,
            })
    return intervals


def build_waterfall_rows(
    spans: Iterable[Mapping[str, Any]],
    *,
    name_filter: str | None = None,
    max_spans: int = MAX_WATERFALL_SPANS,
) -> dict[str, Any]:
    """Return a deterministic tree/timeline projection for one trace.

    Roots and siblings are ordered by start time, then span ID; each subtree is
    emitted depth-first so parents always precede their children.
    Each row retains the source fields (including attributes used by the detail
    drawer) and adds ``depth``, ``children`` and ``duration_ns``. ``name_filter``
    is a case-insensitive substring marker; it does not remove ancestors, so a
    caller can filter labels without losing the path needed to locate a span.
    """
    if isinstance(max_spans, bool) or not isinstance(max_spans, int) or max_spans < 1:
        raise ValueError("max_spans 必须是正整数")
    if isinstance(spans, (str, bytes)):
        raise WaterfallInputError("spans 必须是 span 对象序列")

    source = list(islice(spans, max_spans + 1))
    if not source:
        return {
            "trace_id": None,
            "start_time_unix_nano": None,
            "end_time_unix_nano": None,
            "duration_ns": 0,
            "rows": [],
            "parallel_intervals": [],
        }
    if len(source) > max_spans:
        raise WaterfallInputError(f"瀑布图最多支持 {max_spans} 个 span")

    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    trace_ids: set[str] = set()
    for raw in source:
        if not isinstance(raw, Mapping):
            raise WaterfallInputError("每个 span 必须是对象")
        span_id = raw.get("span_id", raw.get("id"))
        if not isinstance(span_id, str) or not span_id.strip():
            raise WaterfallInputError("span 缺少有效的 span_id")
        span_id = span_id.strip()
        if span_id in seen:
            raise WaterfallInputError(f"span_id 重复：{span_id}")
        seen.add(span_id)
        trace_id = raw.get("trace_id")
        if trace_id is not None:
            if not isinstance(trace_id, str) or not trace_id.strip():
                raise WaterfallInputError(f"span {span_id!r} 的 trace_id 无效")
            trace_ids.add(trace_id.strip().lower())
        start = _integer(raw.get("start_time_unix_nano"), "start_time_unix_nano", span_id)
        end = _integer(raw.get("end_time_unix_nano"), "end_time_unix_nano", span_id)
        if end < start:
            raise WaterfallInputError(f"span {span_id!r} 的结束时间早于开始时间")
        parent = raw.get("parent_span_id") or None
        if parent is not None and not isinstance(parent, str):
            raise WaterfallInputError(f"span {span_id!r} 的 parent_span_id 无效")
        row = dict(raw)
        row.update({
            "span_id": span_id,
            "parent_span_id": parent,
            "start_time_unix_nano": start,
            "end_time_unix_nano": end,
            "duration_ns": end - start,
        })
        rows.append(row)

    if len(trace_ids) > 1:
        raise WaterfallInputError("瀑布图不能混入多个 trace")
    by_id = {row["span_id"]: row for row in rows}
    parent_by_id = {
        row["span_id"]: row["parent_span_id"]
        if row["parent_span_id"] in by_id and row["parent_span_id"] != row["span_id"] else None
        for row in rows
    }
    # Break malformed cycles deterministically so every span remains reachable.
    finished: set[str] = set()
    for initial in sorted(parent_by_id):
        path: list[str] = []
        position: dict[str, int] = {}
        current: str | None = initial
        while current is not None and current not in finished:
            if current in position:
                cycle = path[position[current]:]
                parent_by_id[min(cycle)] = None
                break
            position[current] = len(path)
            path.append(current)
            current = parent_by_id[current]
        finished.update(path)

    children: dict[str | None, list[dict[str, Any]]] = {}
    for row in rows:
        # Missing parents, self-links and the one broken cycle edge are roots;
        # malformed input remains visible instead of disappearing.
        parent = parent_by_id[row["span_id"]]
        row["parent_span_id"] = parent
        children.setdefault(parent, []).append(row)
    for siblings in children.values():
        siblings.sort(key=lambda item: (item["start_time_unix_nano"], item["span_id"]))

    query = name_filter.strip().casefold() if isinstance(name_filter, str) and name_filter.strip() else None
    ordered: list[dict[str, Any]] = []
    visited: set[str] = set()
    stack = [(row, 0) for row in reversed(children.get(None, []))]
    while stack:
        row, depth = stack.pop()
        span_id = row["span_id"]
        if span_id in visited:
            continue
        visited.add(span_id)
        child_rows = children.get(span_id, [])
        result = dict(row)
        result["depth"] = depth
        result["children"] = [child["span_id"] for child in child_rows]
        result["matches_filter"] = query is None or query in str(result.get("name") or "").casefold()
        ordered.append(result)
        stack.extend((child, depth + 1) for child in reversed(child_rows))
    # Cycles are disconnected above; append any remaining spans by time.
    for row in sorted(rows, key=lambda item: (item["start_time_unix_nano"], item["span_id"])):
        if row["span_id"] not in visited:
            result = dict(row)
            result["depth"] = 0
            result["children"] = []
            result["matches_filter"] = query is None or query in str(result.get("name") or "").casefold()
            ordered.append(result)

    first = min(row["start_time_unix_nano"] for row in rows)
    last = max(row["end_time_unix_nano"] for row in rows)
    return {
        "trace_id": next(iter(trace_ids), None),
        "start_time_unix_nano": first,
        "end_time_unix_nano": last,
        "duration_ns": last - first,
        "rows": ordered,
        "parallel_intervals": _parallel_intervals(rows, parent_by_id),
    }
