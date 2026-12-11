"""Command line interface for trace-to-trace latency comparisons."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from ..cli import ChineseArgumentParser
from . import compare_traces, render_html


def _percentiles(value: str) -> tuple[int, ...]:
    try:
        result = tuple(sorted({int(item.strip()) for item in value.split(",")}))
    except ValueError as exc:
        raise argparse.ArgumentTypeError("百分位必须使用逗号分隔的整数") from exc
    if not result or any(percentile < 0 or percentile > 100 for percentile in result):
        raise argparse.ArgumentTypeError("百分位必须在 0 到 100 之间")
    return result


def _format_ms(value: float | None) -> str:
    return "—" if value is None else f"{value:+.2f} ms"


def _format_pct(value: float | None) -> str:
    return "—" if value is None else f"{value:+.1f}%"


def _summary(report: dict) -> str:
    lines = [f"链路比较：{report['baseline']['trace_id']} → {report['current']['trace_id']}"]
    comparable = [span for span in report["span_deltas"] if span["delta_ms"] is not None]
    regressions = [span for span in comparable if span["delta_ms"] > 0]
    if regressions:
        largest = regressions[0]
        lines.append(
            f"最大耗时增加：{largest['service']} / {largest['name']} "
            f"({_format_ms(largest['delta_ms'])}, {_format_pct(largest['delta_pct'])})"
        )
    else:
        lines.append("最大耗时增加：无")
    lines.append(f"已比较 span：{len(comparable)}，耗时增加：{len(regressions)}")
    for span in report["span_deltas"]:
        if span["delta_ms"] is not None:
            lines.append(f"  {span['service']} / {span['name']}: {_format_ms(span['delta_ms'])}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = ChineseArgumentParser(
        prog="traceforge compare", description="比较两条兼容 JSONL 链路的耗时差异"
    )
    parser.add_argument("baseline", metavar="基线链路", help="作为基准的 JSONL 链路")
    parser.add_argument("current", metavar="当前链路", help="待比较的新 JSONL 链路")
    parser.add_argument("--html", metavar="文件路径", help="写入独立的 HTML 比较报告")
    parser.add_argument("--percentiles", metavar="百分位列表", type=_percentiles, default=(50, 95, 99),
                        help="服务耗时百分位，使用逗号分隔（默认：50,95,99）")
    args = parser.parse_args(argv)
    try:
        report = compare_traces(args.baseline, args.current, percentiles=args.percentiles)
        if args.html:
            Path(args.html).write_text(render_html(report), encoding="utf-8")
    except (OSError, ValueError) as exc:
        print(f"traceforge compare：{exc}", file=sys.stderr)
        return 2
    print(_summary(report))
    if args.html:
        print(f"HTML 报告：{args.html}")
    return 0
