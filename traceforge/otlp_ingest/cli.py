"""有界 OTLP JSON 数据导入命令行工具。"""

import json
import sys

from ..cli import ChineseArgumentParser
from .core import IngestLimits, read_otlp_json


def main(argv=None):
    parser = ChineseArgumentParser(prog="traceforge otlp-ingest", description="将 OTLP JSON 转换为标准 JSONL")
    parser.add_argument("input", help="OTLP JSON 文件")
    parser.add_argument("--output", default="-", help="标准化 JSONL 输出路径（默认：标准输出）")
    parser.add_argument("--max-payload-bytes", type=int, default=16_000_000, help="载荷最大字节数")
    parser.add_argument("--max-resources", type=int, default=10_000, help="最大资源数")
    parser.add_argument("--max-scopes", type=int, default=50_000, help="最大作用域数")
    parser.add_argument("--max-spans", type=int, default=100_000, help="最大 span 数")
    parser.add_argument("--max-attributes", type=int, default=256, help="每个记录的最大属性数")
    parser.add_argument("--max-nesting-depth", type=int, default=32, help="最大嵌套深度")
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
        parser.error("所有限制值都必须为正数")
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
