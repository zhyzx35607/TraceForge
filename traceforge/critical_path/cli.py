"""关键路径分析命令行工具。"""

from __future__ import annotations

import json
import sys
from collections.abc import Sequence

from ..cli import ChineseArgumentParser
from .core import TraceInputError, aggregate_reports, report


def main(argv: Sequence[str] | None = None) -> int:
    parser = ChineseArgumentParser(description="分析有界 JSON trace 中的因果关键路径")
    parser.add_argument("trace", nargs="+", help="一个或多个 trace JSON 文件")
    parser.add_argument("--max-bytes", type=int, default=16 * 1024 * 1024, help="单个输入文件的最大字节数")
    parser.add_argument("--max-spans", type=int, default=100_000, help="每个 trace 的最大 span 数")
    parser.add_argument("--ignore-links", action="store_true", help="仅使用父子关系边")
    parser.add_argument("--aggregate", action="store_true", help="汇总多个 trace 文件的尾延迟归因")
    parser.add_argument("--tail-quantile", type=float, default=0.95, help="汇总时使用的尾延迟分位数")
    parser.add_argument(
        "--max-slack",
        type=float,
        default=0.0,
        help="包含耗时不超过此测量值或推断值的备选路径",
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
