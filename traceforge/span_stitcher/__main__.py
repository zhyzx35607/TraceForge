"""JSONL command-line interface for the incremental span stitcher."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .core import StitchLimits, ingest_jsonl


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", nargs="?", default="-", help="JSONL input path, or - for stdin")
    parser.add_argument("--expiry-seconds", type=float, default=300.0)
    parser.add_argument("--max-traces", type=int, default=10_000)
    parser.add_argument("--max-spans-per-trace", type=int, default=10_000)
    parser.add_argument("--max-line-bytes", type=int, default=1_048_576)
    args = parser.parse_args(argv)
    try:
        limits = StitchLimits(args.expiry_seconds, args.max_traces,
                              args.max_spans_per_trace, args.max_line_bytes)
        if args.input == "-":
            result = ingest_jsonl(sys.stdin, limits=limits)
        else:
            with Path(args.input).open(encoding="utf-8") as stream:
                result = ingest_jsonl(stream, limits=limits)
    except (OSError, ValueError) as exc:
        sys.stderr.write(json.dumps({"type": "error", "code": "stitch_failed", "detail": str(exc)},
                                    ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n")
        return 2
    for trace in result["traces"]:
        sys.stdout.write(json.dumps(trace, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n")
    for summary in result["evictions"]:
        sys.stdout.write(json.dumps(summary, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n")
    for diagnostic in result["diagnostics"]:
        sys.stdout.write(json.dumps({"type": "diagnostic", **diagnostic}, ensure_ascii=False,
                                    sort_keys=True, separators=(",", ":")) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
