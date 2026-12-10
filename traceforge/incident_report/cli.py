"""Command-line entry point for portable incident reports."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from ..cli import ChineseArgumentParser
from . import build_report, render_html, render_text


def add_parser(commands) -> argparse.ArgumentParser:
    parser = commands.add_parser("incident-report", help="根据已记录的 trace 生成可分享报告")
    parser.add_argument("trace", help="Chrome Trace Event 或 OTLP JSON 文件路径")
    parser.add_argument("--out", default="incident.html", help="HTML 报告路径（默认：incident.html）")
    parser.add_argument("--slow-ms", type=float, default=500.0,
                        help="突出显示耗时达到此毫秒数的 span")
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
    parser = ChineseArgumentParser(prog="python -m traceforge.incident_report",
                                     description="根据 Chrome Trace Event 或 OTLP JSON 文件生成独立报告")
    parser.add_argument("trace", help="Chrome Trace Event 或 OTLP JSON 文件路径")
    parser.add_argument("--out", default="incident.html", help="HTML 报告路径（默认：incident.html）")
    parser.add_argument("--slow-ms", type=float, default=500.0,
                        help="突出显示耗时达到此毫秒数的 span")
    args = parser.parse_args(argv)
    return write_report(args.trace, args.out, args.slow_ms)
