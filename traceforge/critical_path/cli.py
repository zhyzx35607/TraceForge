"""Command-line interface for critical-path analysis."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence

from .core import TraceInputError, aggregate_reports, report


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Analyze causal critical paths in a bounded JSON trace")
    parser.add_argument("trace", nargs="+")
    parser.add_argument("--max-bytes", type=int, default=16 * 1024 * 1024)
    parser.add_argument("--max-spans", type=int, default=100_000)
    parser.add_argument("--ignore-links", action="store_true", help="use parent-child edges only")
    parser.add_argument("--aggregate", action="store_true", help="aggregate tail attribution across trace files")
    parser.add_argument("--tail-quantile", type=float, default=0.95)
    parser.add_argument(
        "--max-slack",
        type=float,
        default=0.0,
        help="include alternative paths no slower than this measured/inferred time",
    )
    args = parser.parse_args(argv)
    try:
        results = [
            report(
                source,
                max_bytes=args.max_bytes,
                max_spans=args.max_spans,
                include_links=not args.ignore_links,
                max_slack=args.max_slack,
            )
            for source in args.trace
        ]
        if args.aggregate:
            result = aggregate_reports(results, tail_quantile=args.tail_quantile)
        elif len(results) == 1:
            result = results[0]
        else:
            raise TraceInputError("multiple trace files require --aggregate")
    except (OSError, json.JSONDecodeError, TraceInputError) as exc:
        print(json.dumps({"error": str(exc)}, sort_keys=True), file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True, separators=(",", ":")))
    return 1 if result.get("status") == "invalid" else 0
