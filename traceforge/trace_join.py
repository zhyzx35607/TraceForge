"""Bounded, deterministic joins over JSONL span streams."""

from __future__ import annotations

import argparse
import json
import sys
from collections import OrderedDict
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO


@dataclass(frozen=True)
class JoinLimits:
    max_inputs: int = 32
    max_records: int = 1_000_000
    max_line_bytes: int = 1_048_576
    max_buffered: int = 100_000


def normalize(value: object) -> str | None:
    """Normalize scalar correlation IDs consistently across JSON types."""
    if value is None or isinstance(value, (dict, list, bool)):
        return None
    result = str(value).strip().casefold()
    return result or None


def _get_path(record: dict, path: str) -> object:
    value: object = record
    for part in path.split("."):
        if not isinstance(value, dict) or part not in value:
            return None
        value = value[part]
    return value


def _json_line(value: dict) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def join_streams(inputs: list[tuple[str, TextIO]], keys: list[str], *, limits: JoinLimits = JoinLimits()):
    """Yield output objects; input records are held only while waiting for peers.

    Inputs form ordered source roles. A complete group emits as soon as each role
    has a record. Duplicate keys within a source are queued FIFO and pair by
    occurrence index, making output independent of hash iteration order.
    """
    if len(inputs) < 2:
        raise ValueError("at least two input streams are required")
    if len(inputs) > limits.max_inputs:
        raise ValueError(f"input limit exceeded: {len(inputs)} > {limits.max_inputs}")
    if len(keys) < 1 or any(not key.strip() for key in keys):
        raise ValueError("at least one non-empty correlation key is required")
    if limits.max_records < 1 or limits.max_line_bytes < 1 or limits.max_buffered < 1:
        raise ValueError("record, line-byte, and buffer limits must be positive")

    # key -> source index -> FIFO spans. All retained records contribute to buffer count.
    pending: OrderedDict[tuple[str, ...], dict[int, list[dict]]] = OrderedDict()
    buffered = 0
    read_count = 0
    diagnostics: list[dict] = []

    for source_index, (source_name, stream) in enumerate(inputs):
        for line_number, raw in enumerate(stream, 1):
            read_count += 1
            if read_count > limits.max_records:
                raise ValueError(f"record limit exceeded: more than {limits.max_records}")
            # TextIO has already decoded; measure encoded bytes to enforce a portable bound.
            if len(raw.encode("utf-8")) > limits.max_line_bytes:
                diagnostics.append({"code": "line_too_large", "source": source_name, "line": line_number})
                continue
            try:
                record = json.loads(raw)
                if not isinstance(record, dict):
                    raise TypeError("record must be a JSON object")
            except (json.JSONDecodeError, TypeError) as exc:
                diagnostics.append({"code": "malformed_jsonl", "source": source_name, "line": line_number,
                                    "detail": str(exc)[:160]})
                continue

            normalized = tuple(normalize(_get_path(record, key)) or "" for key in keys)
            if not any(normalized):
                diagnostics.append({"code": "missing_correlation_key", "source": source_name, "line": line_number})
                continue
            group = pending.setdefault(normalized, {})
            slot = group.setdefault(source_index, [])
            # Pair duplicates FIFO; if other sources have corresponding records, complete the group.
            slot.append({"record": record, "line": line_number, "source": source_name})
            buffered += 1
            while all(group.get(index) for index in range(len(inputs))):
                spans = [group[index].pop(0) for index in range(len(inputs))]
                buffered -= len(inputs)
                ambiguity = any(len(group.get(index, [])) > 0 for index in range(len(inputs)))
                yield {"type": "joined", "correlation": list(normalized),
                       "spans": spans, "quality": {"status": "ambiguous" if ambiguity else "matched",
                       "duplicate_group": ambiguity}}
                if not any(group.values()):
                    pending.pop(normalized, None)
                    break
            if buffered > limits.max_buffered:
                raise ValueError(f"buffer limit exceeded: {buffered} > {limits.max_buffered}")

    for normalized, group in pending.items():
        counts = {inputs[index][0]: len(group.get(index, [])) for index in range(len(inputs))}
        for index in range(len(inputs)):
            for span in group.get(index, []):
                yield {"type": "unmatched", "correlation": list(normalized), "span": span,
                       "quality": {"status": "unmatched", "missing_sources": [
                           inputs[other][0] for other in range(len(inputs)) if not group.get(other)]}}
        if sum(counts.values()) > 1:
            yield {"type": "diagnostic", "code": "duplicate_unmatched_key", "correlation": list(normalized),
                   "counts": counts}
    for diagnostic in diagnostics:
        yield {"type": "diagnostic", **diagnostic}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="traceforge join", description="Bounded JSONL span join")
    parser.add_argument("--input", action="append", required=True, metavar="NAME=PATH",
                        help="input source; repeat at least twice (PATH - reads stdin)")
    parser.add_argument("--key", action="append", required=True, help="correlation key path (dot notation); repeatable")
    parser.add_argument("--max-inputs", type=int, default=32)
    parser.add_argument("--max-records", type=int, default=1_000_000)
    parser.add_argument("--max-line-bytes", type=int, default=1_048_576)
    parser.add_argument("--max-buffered", type=int, default=100_000)
    args = parser.parse_args(argv)
    streams: list[tuple[str, TextIO]] = []
    try:
        with ExitStack() as stack:
            for spec in args.input:
                if "=" not in spec:
                    parser.error(f"input must be NAME=PATH: {spec}")
                name, path = spec.split("=", 1)
                if not name or any(name == old for old, _ in streams):
                    parser.error(f"input names must be non-empty and unique: {name}")
                stream = sys.stdin if path == "-" else stack.enter_context(Path(path).open(encoding="utf-8"))
                streams.append((name, stream))
            limits = JoinLimits(args.max_inputs, args.max_records, args.max_line_bytes, args.max_buffered)
            for output in join_streams(streams, args.key, limits=limits):
                sys.stdout.write(_json_line(output) + "\n")
            return 0
    except (OSError, ValueError) as exc:
        sys.stderr.write(_json_line({"type": "error", "code": "join_failed", "detail": str(exc)}) + "\n")
        return 2

