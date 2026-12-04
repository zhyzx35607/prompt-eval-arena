"""Command line entry point."""

import argparse
import json
from pathlib import Path

from .dataset import add_case, clone_result_case
from .runner import ConversationRunner, EvaluationRunner, load_cases
from prompt_eval_arena.regression_baselines import compare_evaluations, render_json, render_markdown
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


def _write_comparison(summary: dict, export: Path | None) -> None:
    if export:
        export.parent.mkdir(parents=True, exist_ok=True)
        content = render_json(summary) if export.suffix.lower() == ".json" else render_markdown(summary)
        export.write_text(content, encoding="utf-8")
    print(render_json(summary), end="")


def _baseline(args: argparse.Namespace) -> None:
    if args.baseline_command == "compare":
        if args.baseline:
            if not args.evaluation_id:
                raise ValueError("--evaluation-id is required when comparing a named baseline")
            config, _ = load_config(args.config)
            runner = EvaluationRunner(config, [], config["storage_path"])
            summary = runner.compare_baseline(args.baseline, args.evaluation_id, args.candidate_variant)
        else:
            if not args.base or not args.candidate:
                raise ValueError("Provide BASE and CANDIDATE evaluation JSON files, or use --baseline and --evaluation-id")
            base = json.loads(args.base.read_text(encoding="utf-8"))
            candidate = json.loads(args.candidate.read_text(encoding="utf-8"))
            summary = compare_evaluations(base, candidate, args.base_variant, args.candidate_variant)
        _write_comparison(summary, args.export)
        return

    config, _ = load_config(args.config)
    cases = load_cases(config["cases_path"]) if args.baseline_command == "create" else []
    runner = EvaluationRunner(config, cases, config["storage_path"])
    if args.baseline_command == "list":
        print(json.dumps(runner.list_baselines(), ensure_ascii=False, indent=2))
    elif args.baseline_command == "create":
        baseline = runner.create_baseline(args.name, args.evaluation_id, args.variant)
        print(json.dumps({key: baseline[key] for key in (
            "id", "name", "created_at", "source_evaluation_id", "source_variant_name", "model", "case_count",
        )}, ensure_ascii=False, indent=2))
    elif args.baseline_command == "archive":
        baseline = runner.archive_baseline(args.baseline_id)
        print(json.dumps({key: baseline[key] for key in ("id", "name", "archived", "archived_at")}, ensure_ascii=False, indent=2))
    elif args.baseline_command == "run":
        baseline = runner.get_baseline(args.baseline_id)
        if baseline is None:
            raise ValueError(f"Baseline not found: {args.baseline_id}")
        if args.template and args.template_text:
            raise ValueError("Choose either --template or --template-text")
        if args.template:
            templates = load_templates(config["templates_path"])
            selected = next((item for item in templates if item["name"].casefold() == args.template.casefold()), None)
            if selected is None:
                raise ValueError(f"Template not found: {args.template}")
            variant = {"name": args.prompt_name or selected["name"], "template": selected["template"]}
        elif args.template_text:
            variant = {"name": args.prompt_name or "Candidate", "template": args.template_text}
        else:
            raise ValueError("Provide --template or --template-text")
        evaluation = runner.rerun_baseline(args.baseline_id, variant, args.model)
        summary = runner.compare_baseline(args.baseline_id, evaluation["id"], variant["name"])
        output = {"evaluation_id": evaluation["id"], "model": evaluation["model"], "case_count": evaluation["case_count"],
                  "selected_case_ids": evaluation["selected_case_ids"], "comparison": summary}
        if args.export:
            args.export.parent.mkdir(parents=True, exist_ok=True)
            args.export.write_text(render_json(summary) if args.export.suffix.lower() == ".json" else render_markdown(summary), encoding="utf-8")
        print(json.dumps(output, ensure_ascii=False, indent=2))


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

    baseline_parser = commands.add_parser("baseline", help="save, rerun, and compare named regression baselines")
    baseline_commands = baseline_parser.add_subparsers(dest="baseline_command", required=True)
    baseline_create = baseline_commands.add_parser("create", help="name a completed evaluation as a baseline")
    baseline_create.add_argument("name")
    baseline_create.add_argument("--config", type=Path, default=Path("prompt-arena.yaml"))
    baseline_create.add_argument("--evaluation-id", required=True)
    baseline_create.add_argument("--variant", required=True, help="prompt variant to save as the baseline")
    baseline_list = baseline_commands.add_parser("list", help="list saved baselines")
    baseline_list.add_argument("--config", type=Path, default=Path("prompt-arena.yaml"))
    baseline_archive = baseline_commands.add_parser("archive", help="archive a saved baseline")
    baseline_archive.add_argument("baseline_id")
    baseline_archive.add_argument("--config", type=Path, default=Path("prompt-arena.yaml"))
    baseline_run = baseline_commands.add_parser("run", help="rerun a baseline case set with a prompt or model")
    baseline_run.add_argument("baseline_id")
    baseline_run.add_argument("--config", type=Path, default=Path("prompt-arena.yaml"))
    baseline_run.add_argument("--template", help="named template from the configured templates directory")
    baseline_run.add_argument("--template-text", help="candidate prompt template text")
    baseline_run.add_argument("--prompt-name", help="name for the candidate prompt")
    baseline_run.add_argument("--model", help="model override for this rerun")
    baseline_run.add_argument("--export", type=Path, help="write the comparison release summary (Markdown by default; .json for JSON)")
    baseline_compare = baseline_commands.add_parser("compare", help="compare saved runs or a named baseline to a saved candidate")
    baseline_compare.add_argument("base", nargs="?", type=Path, help="baseline evaluation JSON file")
    baseline_compare.add_argument("candidate", nargs="?", type=Path, help="candidate evaluation JSON file")
    baseline_compare.add_argument("--config", type=Path, default=Path("prompt-arena.yaml"))
    baseline_compare.add_argument("--baseline", help="named baseline ID or name")
    baseline_compare.add_argument("--evaluation-id", help="saved candidate evaluation ID")
    baseline_compare.add_argument("--base-variant", help="baseline variant name for file comparison")
    baseline_compare.add_argument("--candidate-variant", "--variant", dest="candidate_variant", help="candidate variant name")
    baseline_compare.add_argument("--export", type=Path, help="write a Markdown summary, or JSON when the path ends in .json")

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
        elif args.command == "baseline":
            _baseline(args)
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
