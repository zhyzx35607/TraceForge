"""增量 span 拼接器的 JSONL 命令行工具。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from ..cli import ChineseArgumentParser
from .core import StitchLimits, ingest_jsonl


def main(argv: list[str] | None = None) -> int:
    parser = ChineseArgumentParser(description=__doc__)
    parser.add_argument("input", nargs="?", default="-", help="JSONL 输入路径，使用 - 从标准输入读取")
    parser.add_argument("--expiry-seconds", type=float, default=300.0, help="trace 状态保留时长（秒）")
    parser.add_argument("--max-traces", type=int, default=10_000, help="最多同时保留的 trace 数")
    parser.add_argument("--max-spans-per-trace", type=int, default=10_000, help="每条 trace 的最大 span 数")
    parser.add_argument("--max-line-bytes", type=int, default=1_048_576, help="单行最大字节数")
    args = parser.parse_args(argv)
    try:
        limits = StitchLimits(args.expiry_seconds, args.max_traces,
                              args.max_spans_per_trace, args.max_line_bytes)
        if args.input == "-":
            result = ingest_jsonl(sys.stdin, limits=limits)
        else:
            with Path(args.input).open(encoding="utf-8") as stream:
                result = ingest_jsonl(stream, limits=limits)
    except (OSError, ValueError) as exc:
        sys.stderr.write(json.dumps({"type": "error", "code": "stitch_failed", "detail": str(exc)},
                                    ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n")
        return 2
    for trace in result["traces"]:
        sys.stdout.write(json.dumps(trace, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n")
    for summary in result["evictions"]:
        sys.stdout.write(json.dumps(summary, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n")
    for diagnostic in result["diagnostics"]:
        sys.stdout.write(json.dumps({"type": "diagnostic", **diagnostic}, ensure_ascii=False,
                                    sort_keys=True, separators=(",", ":")) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
