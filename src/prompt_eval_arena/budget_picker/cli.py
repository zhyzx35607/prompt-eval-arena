"""已保存评测结果预算选择器的命令行入口。"""

import argparse
from pathlib import Path

from .core import build_configurations, load_runs
from .report import render_report


class ChineseArgumentParser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        kwargs["add_help"] = False
        super().__init__(*args, **kwargs)
        self.add_argument("-h", "--help", action="help", help="显示此帮助信息并退出")

    def format_help(self) -> str:
        help_text = super().format_help()
        return (help_text.replace("usage:", "用法：", 1)
                .replace("positional arguments:", "位置参数：")
                .replace("optional arguments:", "选项：")
                .replace("options:", "选项："))


def build_parser() -> argparse.ArgumentParser:
    parser = ChineseArgumentParser(
        prog="python -m prompt_eval_arena.budget_picker",
        description=(
            "按案例通过率、实测响应时间和费用比较已保存的评测结果。"
            "费用根据完整的真实令牌用量和输入、输出单价估算。任一项缺失时显示为未知。"
        ),
    )
    parser.add_argument("--runs", required=True, type=Path, help="评测结果 JSON 文件，或包含多个 JSON 文件的目录")
    parser.add_argument("--min-score", type=float, default=0.0, help="最低案例通过率，范围为 0 到 1")
    parser.add_argument("--input-price-per-million", "--input-price", dest="input_price", type=float,
                        help="已确认的输入价格，单位为每 1,000,000 个 token 的美元价格")
    parser.add_argument("--output-price-per-million", "--output-price", dest="output_price", type=float,
                        help="已确认的输出价格，单位为每 1,000,000 个 token 的美元价格")
    parser.add_argument("--request-budget", type=float,
                        help="每 1,000 次代表性请求的最高预估费用（美元），费用未知的配置不符合预算")
    parser.add_argument("--tag", action="append", help="按标签筛选案例；可重复传入多个标签")
    parser.add_argument("--tag-match", choices=("any", "all"), default="any",
                        help="筛选案例需要匹配任意一个标签，还是全部标签")
    parser.add_argument("--output", required=True, type=Path, help="HTML 报告的输出路径")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        configurations = build_configurations(
            load_runs(args.runs), input_price_per_million=args.input_price,
            output_price_per_million=args.output_price, min_score=args.min_score,
            request_budget=args.request_budget, tags=args.tag, tag_match=args.tag_match,
        )
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(render_report(configurations), encoding="utf-8")
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(f"预算评估报告已写入：{args.output}")
    return 0
