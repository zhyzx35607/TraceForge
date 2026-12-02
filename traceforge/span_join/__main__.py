"""JSONL CLI for cross-service causal span reconstruction."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .core import JoinConfig, ingest_jsonl


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", nargs="?", default="-", help="JSONL span file, or - for stdin")
    parser.add_argument("--clock-skew-tolerance", type=float, default=0.050)
    parser.add_argument("--max-spans", type=int, default=1_000_000)
    parser.add_argument("--max-line-bytes", type=int, default=1_048_576)
    args = parser.parse_args(argv)
    try:
        config = JoinConfig(args.clock_skew_tolerance, args.max_spans, args.max_line_bytes)
        if args.input == "-":
            result = ingest_jsonl(sys.stdin, config=config)
        else:
            with Path(args.input).open(encoding="utf-8") as stream:
                result = ingest_jsonl(stream, config=config)
    except (OSError, ValueError) as exc:
        sys.stderr.write(json.dumps({"type": "error", "code": "span_join_failed", "detail": str(exc)},
                                    ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n")
        return 2
    sys.stdout.write(json.dumps(result, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
