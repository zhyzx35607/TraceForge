"""Command-line reporting for bounded JSONL span traces."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from contextlib import ExitStack
from pathlib import Path

from .core import analyze, ingest_jsonl


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", nargs="?", default="-", help="JSONL file, or - for stdin")
    parser.add_argument("--format", choices=("json", "text"), default="json")
    parser.add_argument("--max-spans", type=int, default=100_000)
    parser.add_argument("--max-bytes", type=int, default=64 * 1024 * 1024)
    parser.add_argument("--max-memory-bytes", type=int, default=128 * 1024 * 1024)
    parser.add_argument("--max-diagnostics", type=int, default=1_000)
    args = parser.parse_args(argv)
    try:
        if args.max_memory_bytes < 1:
            raise ValueError("max memory must be positive")
        effective_limit = args.max_spans
        with ExitStack() as stack:
            stream = sys.stdin if args.input == "-" else stack.enter_context(
                Path(args.input).open(encoding="utf-8")
            )
            spans, diagnostics = ingest_jsonl(
                stream, max_spans=effective_limit, max_bytes=args.max_bytes,
                max_memory_bytes=args.max_memory_bytes, max_diagnostics=args.max_diagnostics,
            )
        result = analyze(spans, diagnostics, max_spans=effective_limit)
    except (OSError, ValueError) as exc:
        print(json.dumps({"error": str(exc)}, sort_keys=True, separators=(",", ":")), file=sys.stderr)
        return 2
    if args.format == "json":
        print(json.dumps(result, ensure_ascii=False, sort_keys=True, separators=(",", ":")))
    else:
        print(f"Spans: {result['span_count']}")
        print(f"Critical path duration: {result['critical_path_duration']:g}")
        print("Critical path: " + (" -> ".join(result["critical_path"]) or "(none)"))
        print(f"Inclusive duration: {result['inclusive_duration_total']:g}")
        print(f"Self duration: {result['self_duration_total']:g}")
        for diagnostic in result["diagnostics"]:
            print("Diagnostic: " + json.dumps(diagnostic, ensure_ascii=False, sort_keys=True))
    return 0
