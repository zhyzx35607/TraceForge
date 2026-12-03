"""Command line interface for trace-to-trace latency comparisons."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import compare_traces, render_html


def _percentiles(value: str) -> tuple[int, ...]:
    try:
        result = tuple(sorted({int(item.strip()) for item in value.split(",")}))
    except ValueError as exc:
        raise argparse.ArgumentTypeError("percentiles must be comma-separated integers") from exc
    if not result or any(percentile < 0 or percentile > 100 for percentile in result):
        raise argparse.ArgumentTypeError("percentiles must be between 0 and 100")
    return result


def _format_ms(value: float | None) -> str:
    return "—" if value is None else f"{value:+.2f} ms"


def _format_pct(value: float | None) -> str:
    return "—" if value is None else f"{value:+.1f}%"


def _summary(report: dict) -> str:
    lines = [f"Trace comparison: {report['baseline']['trace_id']} → {report['current']['trace_id']}"]
    comparable = [span for span in report["span_deltas"] if span["delta_ms"] is not None]
    regressions = [span for span in comparable if span["delta_ms"] > 0]
    if regressions:
        largest = regressions[0]
        lines.append(
            f"Largest regression: {largest['service']} / {largest['name']} "
            f"({_format_ms(largest['delta_ms'])}, {_format_pct(largest['delta_pct'])})"
        )
    else:
        lines.append("Largest regression: none")
    lines.append(f"Compared spans: {len(comparable)}; regressions: {len(regressions)}")
    for span in report["span_deltas"]:
        if span["delta_ms"] is not None:
            lines.append(f"  {span['service']} / {span['name']}: {_format_ms(span['delta_ms'])}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="traceforge compare", description="Compare latency across two compatible JSONL traces"
    )
    parser.add_argument("baseline", help="known-good baseline JSONL trace")
    parser.add_argument("current", help="new JSONL trace to compare")
    parser.add_argument("--html", help="write a standalone HTML comparison report")
    parser.add_argument("--percentiles", type=_percentiles, default=(50, 95, 99),
                        help="comma-separated service latency percentiles (default: 50,95,99)")
    args = parser.parse_args(argv)
    try:
        report = compare_traces(args.baseline, args.current, percentiles=args.percentiles)
        if args.html:
            Path(args.html).write_text(render_html(report), encoding="utf-8")
    except (OSError, ValueError) as exc:
        print(f"traceforge compare: {exc}", file=sys.stderr)
        return 2
    print(_summary(report))
    if args.html:
        print(f"HTML report: {args.html}")
    return 0
