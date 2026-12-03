"""Command line entry point."""

import argparse
import json
from pathlib import Path

from .dataset import add_case, clone_result_case
from .runner import ConversationRunner, EvaluationRunner, load_cases
from .server import load_config, serve
from .templates import load_templates


def _clone_result(args: argparse.Namespace) -> None:
    config, _ = load_config(args.config)
    if not args.evaluation_id or any(char not in "0123456789abcdef-" for char in args.evaluation_id.lower()):
        raise ValueError("Provide a saved evaluation id")
    result_path = config["storage_path"] / f"{args.evaluation_id}.json"
    if not result_path.is_file():
        raise ValueError(f"Saved evaluation not found: {args.evaluation_id}")
    evaluation = json.loads(result_path.read_text(encoding="utf-8"))
    variant = next((item for item in evaluation.get("variants", []) if item.get("name") == args.variant), None)
    if variant is None:
        raise ValueError(f"Prompt variant not found: {args.variant}")
    row = next((item for item in variant.get("rows", []) if item.get("case_id") == args.case_id), None)
    if row is None:
        raise ValueError(f"Case response not found: {args.case_id}")
    case = clone_result_case(evaluation, args.evaluation_id, args.variant, row, args.tag)
    saved = add_case(config["cases_path"], case)
    print(json.dumps({"case_id": saved["id"], "tags": saved["tags"], "source": saved["source"]}, ensure_ascii=False))


def _run(args: argparse.Namespace) -> None:
    config, _ = load_config(args.config)
    cases = load_cases(config["cases_path"])
    templates = load_templates(config["templates_path"])
    if args.template:
        wanted = {name.casefold() for name in args.template}
        selected = [template for template in templates if template["name"].casefold() in wanted]
        missing = wanted - {template["name"].casefold() for template in selected}
        if missing:
            raise ValueError(f"Template not found: {', '.join(sorted(missing))}")
        templates = selected
    if not templates:
        raise ValueError("Add at least one prompt template or use --template to select one")

    runner = EvaluationRunner(config, cases, config["storage_path"])
    result = runner.run(
        [{"name": template["name"], "template": template["template"]} for template in templates],
        case_ids=args.case_id,
        tags=args.tag,
        tag_match=args.tag_match,
    )
    print(json.dumps({
        "evaluation_id": result["id"],
        "model": result["model"],
        "case_count": result["case_count"],
        "selected_case_ids": result["selected_case_ids"],
        "selected_tags": result["selected_tags"],
        "leaderboard": result["leaderboard"],
        "provider_errors": [row["error"] for variant in result["variants"] for row in variant["rows"] if row.get("error")],
    }, ensure_ascii=False, indent=2))


def _conversation_run(args: argparse.Namespace) -> None:
    config, _ = load_config(args.config)
    spec = json.loads(args.file.read_text(encoding="utf-8"))
    if args.model:
        config.setdefault("provider", {})["model"] = args.model
    runner = ConversationRunner(config, config["storage_path"] / "conversation_runs")
    result = runner.run(spec)
    if args.export_transcript:
        args.export_transcript.parent.mkdir(parents=True, exist_ok=True)
        args.export_transcript.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({
        "conversation_run_id": result["id"],
        "model": result["model"],
        "turn_count": result["turn_count"],
        "leaderboard": result["leaderboard"],
        "transcript": str(args.export_transcript) if args.export_transcript else None,
    }, ensure_ascii=False, indent=2))


def main() -> None:
    parser = argparse.ArgumentParser(prog="prompt-arena", description="Compare prompt variants against your own cases")
    commands = parser.add_subparsers(dest="command", required=True)

    serve_parser = commands.add_parser("serve", help="start the browser workbench")
    serve_parser.add_argument("--config", type=Path, default=Path("prompt-arena.yaml"))

    case_parser = commands.add_parser("cases", help="edit the JSONL evaluation dataset")
    case_commands = case_parser.add_subparsers(dest="case_command", required=True)
    clone_parser = case_commands.add_parser("clone-result", help="save one answer from a previous evaluation as a new case")
    clone_parser.add_argument("--config", type=Path, default=Path("prompt-arena.yaml"))
    clone_parser.add_argument("--evaluation-id", required=True)
    clone_parser.add_argument("--variant", required=True, help="saved prompt variant name")
    clone_parser.add_argument("--case-id", required=True, help="source case id in that evaluation")
    clone_parser.add_argument("--tag", action="append", default=[], help="tag to apply; repeat for multiple tags")

    run_parser = commands.add_parser("run", help="run saved templates against the full set or a tagged subset")
    run_parser.add_argument("--config", type=Path, default=Path("prompt-arena.yaml"))
    run_parser.add_argument("--template", action="append", help="template name; repeat to compare selected templates (default: all)")
    run_parser.add_argument("--case-id", action="append", help="case id to include; repeat to select several")
    run_parser.add_argument("--tag", action="append", help="include cases with this tag; repeat to filter by several tags")
    run_parser.add_argument("--tag-match", choices=("any", "all"), default="any", help="whether a case must match any or all selected tags")

    conversation_parser = commands.add_parser("conversation-run", help="compare prompt candidates over ordered user turns")
    conversation_parser.add_argument("--config", type=Path, default=Path("prompt-arena.yaml"))
    conversation_parser.add_argument("--file", type=Path, required=True, help="JSON file with turns and candidate system prompts")
    conversation_parser.add_argument("--model", help="override the configured model for this run")
    conversation_parser.add_argument("--export-transcript", type=Path, help="write the full saved conversation transcript to this path")

    args = parser.parse_args()
    try:
        if args.command == "serve":
            if not args.config.is_file():
                parser.error(f"Config file not found: {args.config}")
            serve(args.config)
        elif args.command == "cases" and args.case_command == "clone-result":
            _clone_result(args)
        elif args.command == "run":
            _run(args)
        elif args.command == "conversation-run":
            _conversation_run(args)
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
