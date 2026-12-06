"""脚本化多轮对话评测的命令行入口。"""

import argparse
import json
from collections.abc import Sequence
from itertools import product
from pathlib import Path

from prompt_arena.runner import ConversationRunner
from prompt_arena.server import load_config

from .dataset import load_dataset

DEFAULT_DATASET = Path("examples/conversation_eval/instruction_following.json")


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


def _run(args: argparse.Namespace) -> None:
    config, _ = load_config(args.config)
    dataset = load_dataset(args.dataset)
    selected_models = args.model or [None]
    candidates = []
    for candidate, model in product(dataset["candidates"], selected_models):
        selected = model or candidate.get("model")
        name = candidate["name"]
        if model is not None and len(selected_models) > 1:
            name = f"{name} · {model}"
        candidates.append(candidate | {"name": name, "model": selected})
    spec = dataset | {"candidates": candidates}
    judging = args.judge or args.judge_model is not None
    result = ConversationRunner(config, config["storage_path"]).run(
        spec, judge=judging, judge_model=args.judge_model
    )
    print(json.dumps({
        "run_id": result["id"],
        "dataset": dataset["title"],
        "model": result["model"],
        "judge_model": result["judge_model"],
        "turn_count": result["turn_count"],
        "candidate_count": result["candidate_count"],
        "transcript": str(config["storage_path"] / f"{result['id']}.json"),
        "leaderboard": result["leaderboard"],
        "provider_errors": [
            turn["error"] for candidate in result["candidates"]
            for turn in candidate["turns"] if turn.get("error")
        ],
    }, ensure_ascii=False, indent=2))


def build_parser() -> argparse.ArgumentParser:
    parser = ChineseArgumentParser(prog="prompt-eval", description="使用已配置的模型评测脚本化多轮对话")
    commands = parser.add_subparsers(dest="command", required=True)
    conversations = commands.add_parser("conversations", help="运行脚本化多轮对话评测")
    conversation_commands = conversations.add_subparsers(dest="conversation_command", required=True)
    run = conversation_commands.add_parser("run", help="运行对话数据集并保存对话记录")
    run.add_argument("--config", type=Path, default=Path("prompt-arena.yaml"), help="模型服务与结果存储配置文件")
    run.add_argument("--dataset", type=Path, default=DEFAULT_DATASET, help="可编辑的 JSON 或 YAML 对话数据集")
    run.add_argument("--model", action="append", help="要评测的模型；可重复传入以比较多个模型")
    run.add_argument("--judge", action="store_true", help="同时使用已配置的模型，依据评分标准评估每条回答")
    run.add_argument("--judge-model", help="用于评分的模型；指定后会自动启用 --judge")
    return parser


def main(argv: Sequence[str] | None = None) -> None:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "conversations" and args.conversation_command == "run":
            _run(args)
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
