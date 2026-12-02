"""Validate JSONL spans and causal links, emitting a normalized graph."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .core import IntegrityLimits, ingest_jsonl


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", nargs="?", default="-", help="JSONL input path, or - for stdin")
    parser.add_argument("--clock-skew-tolerance", type=float, default=0.0)
    parser.add_argument("--max-line-bytes", type=int, default=1_048_576)
    parser.add_argument("--max-spans", type=int, default=100_000)
    parser.add_argument("--max-links", type=int, default=200_000)
    args = parser.parse_args(argv)
    try:
        limits = IntegrityLimits(args.max_line_bytes, args.max_spans, args.max_links,
                                 args.clock_skew_tolerance)
        if args.input == "-":
            result = ingest_jsonl(sys.stdin, limits=limits)
        else:
            with Path(args.input).open(encoding="utf-8") as stream:
                result = ingest_jsonl(stream, limits=limits)
    except (OSError, ValueError) as exc:
        print(json.dumps({"type": "error", "code": "integrity_failed", "detail": str(exc)},
                         sort_keys=True, separators=(",", ":")), file=sys.stderr)
        return 2
    print(json.dumps({"type": "integrity_report", "diagnostic_count": len(result["diagnostics"]),
                      "normalized": result["normalized"]}, ensure_ascii=False, sort_keys=True,
                     separators=(",", ":")))
    for diagnostic in result["diagnostics"]:
        print(json.dumps({"type": "diagnostic", **diagnostic}, ensure_ascii=False,
                         sort_keys=True, separators=(",", ":")))
    return 1 if result["diagnostics"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
