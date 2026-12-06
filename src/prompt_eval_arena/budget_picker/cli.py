"""已保存评测结果预算选择器的命令行入口。"""

import argparse
from pathlib import Path

from .core import build_configurations, load_runs
from .report import render_report


class ChineseArgumentParser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        kwargs["add_help"] = False
        super().__init__(*args, **kwargs)
        self._positionals.title = "位置参数"
        self._optionals.title = "选项"
        self.add_argument("-h", "--help", action="help", help="显示此帮助信息并退出")


    def format_usage(self) -> str:
        return super().format_usage().replace("usage: ", "用法：", 1)

    def format_help(self) -> str:
        return (super().format_help().replace("usage: ", "用法：", 1)
                .replace("位置参数:", "位置参数：").replace("选项:", "选项："))


def build_parser() -> ChineseArgumentParser:
    parser = ChineseArgumentParser(
        prog="python -m prompt_eval_arena.budget_picker",
        description="按样例通过率、预估费用和实测延迟比较已保存的评测结果。",
    )
    parser.add_argument("--runs", required=True, type=Path, help="评测结果 JSON 文件，或包含多个 JSON 文件的目录")
    parser.add_argument("--min-score", type=float, default=0.0, help="最低样例通过率，范围为 0 到 1")
    parser.add_argument("--input-price-per-million", "--input-price", dest="input_price", type=float,
                        help="每 1,000,000 个输入 token 的价格（美元）")
    parser.add_argument("--output-price-per-million", "--output-price", dest="output_price", type=float,
                        help="每 1,000,000 个输出 token 的价格（美元）")
    parser.add_argument("--request-budget", type=float,
                        help="1,000 次代表性请求的最高预估费用（美元）")
    parser.add_argument("--tag", action="append", help="按标签筛选样例；可重复传入多个标签")
    parser.add_argument("--tag-match", choices=("any", "all"), default="any",
                        help="筛选样例需要匹配任意一个标签，还是全部标签")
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
