"""Streaming command-line reporting for bounded span aggregation."""

from __future__ import annotations

import argparse
import codecs
import json
import sys
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

from .core import AggregationLimits, SpanAggregationEngine, TraceInputError


class _JSONStream:
    """Read individual JSON values without materializing the full trace file."""

    def __init__(self, path: Path, *, max_input_bytes: int, chunk_bytes: int) -> None:
        self._stream = path.open("rb")
        self._decoder = codecs.getincrementaldecoder("utf-8")("strict")
        self._json_decoder = json.JSONDecoder()
        self._max_input_bytes = max_input_bytes
        self._chunk_bytes = max(1, chunk_bytes)
        self._bytes_read = 0
        self._buffer = ""
        self._position = 0
        self._eof = False
        self._value_in_progress = False

    def close(self) -> None:
        self._stream.close()

    def _fill(self) -> bool:
        if self._eof:
            return False
        if not self._value_in_progress and self._position:
            self._buffer = self._buffer[self._position :]
            self._position = 0
        remaining = self._max_input_bytes - self._bytes_read
        raw = self._stream.read(min(self._chunk_bytes, remaining + 1))
        if not raw:
            self._eof = True
            try:
                self._buffer += self._decoder.decode(b"", final=True)
            except UnicodeDecodeError as exc:
                raise TraceInputError("input is not valid UTF-8") from exc
            return False
        self._bytes_read += len(raw)
        if self._bytes_read > self._max_input_bytes:
            raise TraceInputError(f"input exceeds {self._max_input_bytes} bytes")
        try:
            self._buffer += self._decoder.decode(raw, final=False)
        except UnicodeDecodeError as exc:
            raise TraceInputError("input is not valid UTF-8") from exc
        return True

    def _ensure(self, position: int) -> bool:
        while position >= len(self._buffer) and not self._eof:
            self._fill()
        return position < len(self._buffer)

    def peek(self) -> str | None:
        return self._buffer[self._position] if self._ensure(self._position) else None

    def take(self, expected: str | None = None) -> str:
        value = self.peek()
        if value is None or (expected is not None and value != expected):
            wanted = f"{expected!r}" if expected is not None else "a character"
            raise TraceInputError(f"expected {wanted} in JSON input")
        self._position += 1
        return value

    def skip_whitespace(self) -> None:
        while (value := self.peek()) is not None and value in " \t\r\n":
            self._position += 1

    def read_value(self, *, max_value_bytes: int) -> Any:
        self.skip_whitespace()
        start = self._position
        self._value_in_progress = True
        try:
            while True:
                try:
                    value, end = self._json_decoder.raw_decode(self._buffer, start)
                except json.JSONDecodeError as exc:
                    if self._eof:
                        raise TraceInputError(f"invalid JSON input near byte {self._bytes_read}") from exc
                    if len(self._buffer) - start > max_value_bytes + self._chunk_bytes:
                        raise TraceInputError(f"JSON value exceeds {max_value_bytes} bytes") from exc
                    self._fill()
                    continue
                except RecursionError as exc:
                    raise TraceInputError("JSON value nesting exceeds the parser limit") from exc

                # A chunk can end in the middle of a JSON number or literal.
                # Read a delimiter or EOF before accepting that value.
                if end == len(self._buffer) and not self._eof:
                    self._fill()
                    continue
                encoded_size = len(self._buffer[start:end].encode("utf-8"))
                if encoded_size > max_value_bytes:
                    raise TraceInputError(f"JSON value exceeds {max_value_bytes} bytes")
                self._position = end
                return value
        finally:
            self._value_in_progress = False
            if self._position > self._chunk_bytes:
                self._buffer = self._buffer[self._position :]
                self._position = 0


def _array_rows(stream: _JSONStream, *, max_row_bytes: int) -> Iterator[Any]:
    stream.take("[")
    stream.skip_whitespace()
    if stream.peek() == "]":
        stream.take("]")
        return
    while True:
        yield stream.read_value(max_value_bytes=max_row_bytes)
        stream.skip_whitespace()
        delimiter = stream.take()
        if delimiter == "]":
            return
        if delimiter != ",":
            raise TraceInputError("expected ',' or ']' after a span row")


def _object_rows(stream: _JSONStream, *, max_row_bytes: int, max_field_bytes: int) -> Iterator[Any]:
    stream.take("{")
    stream.skip_whitespace()
    if stream.peek() == "}":
        raise TraceInputError("JSON object must contain a 'spans' array")

    found_spans = False
    while True:
        key = stream.read_value(max_value_bytes=min(max_field_bytes, 4096))
        if not isinstance(key, str):
            raise TraceInputError("JSON object keys must be strings")
        stream.skip_whitespace()
        stream.take(":")
        if key == "spans":
            if found_spans:
                raise TraceInputError("JSON object contains more than one 'spans' field")
            found_spans = True
            stream.skip_whitespace()
            if stream.peek() != "[":
                raise TraceInputError("'spans' must be a JSON array")
            yield from _array_rows(stream, max_row_bytes=max_row_bytes)
        else:
            # Metadata values are decoded one at a time and bounded by the
            # configured memory budget, so field order does not require a
            # whole-document read.
            stream.read_value(max_value_bytes=max_field_bytes)

        stream.skip_whitespace()
        delimiter = stream.take()
        if delimiter == "}":
            break
        if delimiter != ",":
            raise TraceInputError("expected ',' or '}' after a JSON object field")

    if not found_spans:
        raise TraceInputError("JSON object must contain a 'spans' array")


def iter_json_spans(
    source: str | Path,
    *,
    max_input_bytes: int = 16 * 1024 * 1024,
    max_memory_bytes: int = 64 * 1024 * 1024,
) -> Iterator[Any]:
    """Yield rows from a JSON array or an object containing a ``spans`` array.

    The reader holds only a bounded input chunk and one decoded JSON value at a
    time. Unknown object fields are permitted before or after ``spans`` and
    individually bounded by ``max_memory_bytes``.
    """
    if isinstance(max_input_bytes, bool) or max_input_bytes < 1:
        raise TraceInputError("max_input_bytes must be positive")
    if isinstance(max_memory_bytes, bool) or max_memory_bytes < 1:
        raise TraceInputError("max_memory_bytes must be positive")

    path = Path(source)
    if path.stat().st_size > max_input_bytes:
        raise TraceInputError(f"input exceeds {max_input_bytes} bytes")
    reader = _JSONStream(
        path,
        max_input_bytes=max_input_bytes,
        chunk_bytes=min(8192, max_memory_bytes),
    )
    try:
        reader.skip_whitespace()
        first = reader.peek()
        max_row_bytes = max_memory_bytes
        if first == "[":
            yield from _array_rows(reader, max_row_bytes=max_row_bytes)
        elif first == "{":
            yield from _object_rows(
                reader,
                max_row_bytes=max_row_bytes,
                max_field_bytes=max_memory_bytes,
            )
        else:
            raise TraceInputError("JSON input must be a span array or an object containing 'spans'")
        reader.skip_whitespace()
        if reader.peek() is not None:
            raise TraceInputError("unexpected content after the JSON document")
    finally:
        reader.close()


def _text_report(result: dict[str, Any]) -> str:
    path = result.get("critical_path", [])
    timing = result.get("timing", {})
    critical_timing = result.get("critical_path_timing", {})
    diagnostics = result.get("diagnostics", [])
    lines = [
        f"Spans analyzed: {result.get('span_count', 0)}",
        f"Critical-path elapsed time: {result.get('critical_path_duration', 0)}",
        "Critical path: " + (" -> ".join(json.dumps(item, ensure_ascii=True) for item in path) or "(none)"),
        f"Critical-path covered time: {critical_timing.get('covered_duration', 0)}",
        f"Unresolved gaps: {critical_timing.get('unresolved_gaps', 0)}",
        f"Off-path overlap: {critical_timing.get('off_path_overlap_duration', 0)}",
        f"Disconnected components: {critical_timing.get('disconnected_components', 0)}",
        f"Inclusive time total: {timing.get('inclusive_time_total', 0)}",
        f"Self time total: {timing.get('self_time_total', 0)}",
        f"Diagnostics: {len(diagnostics)}",
    ]
    for field, label in (("per_service", "Services"), ("per_operation", "Operations")):
        rows = result.get(field, [])
        lines.append(f"{label} by critical-path time:")
        if not rows:
            lines.append("  (none)")
            continue
        name_field = "service" if field == "per_service" else "operation"
        for row in rows[:10]:
            name = json.dumps(row.get(name_field, "unknown"), ensure_ascii=True)
            lines.append(
                f"  {name}: inclusive={row.get('inclusive_time', 0)}, "
                f"self={row.get('self_time', 0)}, critical_path={row.get('critical_path_time', 0)}"
            )
    for diagnostic in diagnostics[:20]:
        lines.append("  " + json.dumps(diagnostic, ensure_ascii=True, sort_keys=True))
    if len(diagnostics) > 20:
        lines.append(f"  ... {len(diagnostics) - 20} more diagnostics")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Analyze bounded span graphs and latency attribution",
        epilog="--max-memory-bytes caps the retained graph estimate and an individual parser value.",
    )
    parser.add_argument("trace", help="JSON trace file with a top-level spans array")
    parser.add_argument("--max-input-bytes", type=int, default=16 * 1024 * 1024)
    parser.add_argument("--max-spans", type=int, default=100_000)
    parser.add_argument("--max-links", type=int, default=200_000)
    parser.add_argument(
        "--max-memory-bytes",
        type=int,
        default=64 * 1024 * 1024,
        help="maximum retained-state estimate and individual JSON value size",
    )
    parser.add_argument("--format", choices=("json", "text"), default="json")
    parser.add_argument("--ignore-links", action="store_true", help="build parent-child edges only")
    args = parser.parse_args(argv)

    try:
        limits = AggregationLimits(
            max_spans=args.max_spans,
            max_links=args.max_links,
            max_memory_bytes=args.max_memory_bytes,
        )
        engine = SpanAggregationEngine(limits=limits, include_links=not args.ignore_links)
        for row in iter_json_spans(
            args.trace,
            max_input_bytes=args.max_input_bytes,
            max_memory_bytes=args.max_memory_bytes,
        ):
            engine.add(row)
        result = engine.finish()
        if args.format == "json":
            output = json.dumps(
                result,
                ensure_ascii=True,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            )
        else:
            output = _text_report(result)
    except (OSError, TraceInputError, ValueError, TypeError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=True, sort_keys=True), file=sys.stderr)
        return 2

    print(output)
    return 0
