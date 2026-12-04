"""Command-line entry point for scripted conversation evaluations."""

import argparse
import json
from collections.abc import Sequence
from itertools import product
from pathlib import Path

from prompt_arena.runner import ConversationRunner
from prompt_arena.server import load_config

from .dataset import load_dataset

DEFAULT_DATASET = Path("examples/conversation_eval/instruction_following.json")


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
    parser = argparse.ArgumentParser(prog="prompt-eval", description="Evaluate scripted conversations with configured models")
    commands = parser.add_subparsers(dest="command", required=True)
    conversations = commands.add_parser("conversations", help="run scripted multi-turn evaluations")
    conversation_commands = conversations.add_subparsers(dest="conversation_command", required=True)
    run = conversation_commands.add_parser("run", help="run a conversation dataset and save its transcript")
    run.add_argument("--config", type=Path, default=Path("prompt-arena.yaml"), help="provider and result-storage configuration")
    run.add_argument("--dataset", type=Path, default=DEFAULT_DATASET, help="editable JSON or YAML conversation dataset")
    run.add_argument("--model", action="append", help="provider model to evaluate; repeat to compare models")
    run.add_argument("--judge", action="store_true", help="also score each answer against its rubric using the configured model")
    run.add_argument("--judge-model", help="model for rubric judging; implies --judge")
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
