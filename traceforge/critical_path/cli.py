"""Command-line interface for critical-path analysis."""
from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence

from .core import TraceInputError, report


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Analyze causal critical paths in a bounded JSON trace")
    parser.add_argument("trace")
    parser.add_argument("--max-bytes", type=int, default=16 * 1024 * 1024)
    parser.add_argument("--max-spans", type=int, default=100_000)
    parser.add_argument("--ignore-links", action="store_true", help="use parent-child edges only")
    args = parser.parse_args(argv)
    try:
        result = report(args.trace, max_bytes=args.max_bytes, max_spans=args.max_spans,
                        include_links=not args.ignore_links)
    except (OSError, json.JSONDecodeError, TraceInputError) as exc:
        print(json.dumps({"error": str(exc)}, sort_keys=True), file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True, separators=(",", ":")))
    return 0
