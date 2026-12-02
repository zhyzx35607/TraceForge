"""Command line interface for bounded OTLP JSON ingestion."""

import argparse
import json
import sys

from .core import IngestLimits, read_otlp_json


def main(argv=None):
    parser = argparse.ArgumentParser(prog="traceforge otlp-ingest")
    parser.add_argument("input", help="OTLP JSON file")
    parser.add_argument("--output", default="-", help="canonical JSONL output path (default: stdout)")
    parser.add_argument("--max-payload-bytes", type=int, default=16_000_000)
    parser.add_argument("--max-resources", type=int, default=10_000)
    parser.add_argument("--max-scopes", type=int, default=50_000)
    parser.add_argument("--max-spans", type=int, default=100_000)
    parser.add_argument("--max-attributes", type=int, default=256)
    parser.add_argument("--max-nesting-depth", type=int, default=32)
    args = parser.parse_args(argv)
    if (
        min(
            args.max_payload_bytes,
            args.max_resources,
            args.max_scopes,
            args.max_spans,
            args.max_attributes,
            args.max_nesting_depth,
        )
        < 1
    ):
        parser.error("limits must be positive")
    limits = IngestLimits(
        max_payload_bytes=args.max_payload_bytes,
        max_resources=args.max_resources,
        max_scopes=args.max_scopes,
        max_spans=args.max_spans,
        max_attributes_per_record=args.max_attributes,
        max_nesting_depth=args.max_nesting_depth,
    )
    result = read_otlp_json(args.input, limits)
    if args.output == "-":
        for span in result.spans:
            sys.stdout.write(json.dumps(span, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n")
    else:
        with open(args.output, "w", encoding="utf-8", newline="\n") as stream:
            for span in result.spans:
                stream.write(json.dumps(span, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n")
    print(
        json.dumps({**result.summary, "diagnostics": result.diagnostics}, ensure_ascii=False, sort_keys=True),
        file=sys.stderr,
    )
    return 0 if result.summary["rejected"] == 0 else 2
