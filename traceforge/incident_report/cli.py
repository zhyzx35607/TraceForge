"""Command-line entry point for portable incident reports."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import build_report, render_html, render_text


def add_parser(commands) -> argparse.ArgumentParser:
    parser = commands.add_parser("incident-report", help="Build a shareable report from a recorded trace")
    parser.add_argument("trace", help="Path to a Chrome Trace Event or OTLP JSON file")
    parser.add_argument("--out", default="incident.html", help="HTML report path (default: incident.html)")
    parser.add_argument("--slow-ms", type=float, default=500.0,
                        help="Highlight spans at or above this duration in milliseconds")
    return parser


def write_report(trace: str | Path, output: str | Path, slow_ms: float = 500.0) -> int:
    try:
        report = build_report(trace, slow_ms=slow_ms)
        Path(output).write_text(render_html(report), encoding="utf-8")
    except (OSError, ValueError) as exc:
        print(f"traceforge incident-report: {exc}", file=sys.stderr)
        return 2
    print(render_text(report))
    print(f"HTML report: {output}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m traceforge.incident_report",
                                     description="Build a self-contained report from a Chrome Trace Event or OTLP JSON file")
    parser.add_argument("trace", help="Path to a Chrome Trace Event or OTLP JSON file")
    parser.add_argument("--out", default="incident.html", help="HTML report path (default: incident.html)")
    parser.add_argument("--slow-ms", type=float, default=500.0,
                        help="Highlight spans at or above this duration in milliseconds")
    args = parser.parse_args(argv)
    return write_report(args.trace, args.out, args.slow_ms)
