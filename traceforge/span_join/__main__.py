"""跨服务因果 span 重建的 JSONL 命令行工具。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from ..cli import ChineseArgumentParser
from .core import JoinConfig, ingest_jsonl


def main(argv: list[str] | None = None) -> int:
    parser = ChineseArgumentParser(description=__doc__)
    parser.add_argument("input", nargs="?", default="-", help="JSONL span 文件，使用 - 从标准输入读取")
    parser.add_argument("--clock-skew-tolerance", type=float, default=0.050, help="允许的时钟偏差（秒）")
    parser.add_argument("--max-spans", type=int, default=1_000_000, help="最大 span 数")
    parser.add_argument("--max-line-bytes", type=int, default=1_048_576, help="单行最大字节数")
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
