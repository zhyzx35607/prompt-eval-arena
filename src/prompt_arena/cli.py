"""Command line entry point."""

import argparse
import json
from itertools import product
from pathlib import Path

from .conversation import ConversationRunner, load_scenario
from .dataset import add_case, clone_result_case
from prompt_eval_arena.prompt_sweeps import preview_sweep, run_sweep
from .regression_baselines import compare_evaluations, render_json, render_markdown
from .runner import EvaluationRunner, load_cases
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


def _load_sweep_spec(path: Path) -> dict[str, object]:
    spec = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(spec, dict):
        raise ValueError("A prompt sweep file must contain a JSON object")
    if not isinstance(spec.get("template"), str) or not isinstance(spec.get("slots"), list):
        raise ValueError("A prompt sweep file needs a template string and a slots list")
    return spec


def _sweep_preview(args: argparse.Namespace) -> None:
    config, _ = load_config(args.config)
    cases = load_cases(config["cases_path"])
    runner = EvaluationRunner(config, cases, config["storage_path"])
    selected_cases = runner.select_cases(args.case_id, args.tag, args.tag_match)
    spec = _load_sweep_spec(args.file)
    preview = preview_sweep(spec["template"], spec["slots"], selected_cases)
    print(json.dumps(preview, ensure_ascii=False, indent=2))


def _sweep_run(args: argparse.Namespace) -> None:
    if not args.combination:
        raise ValueError("Select at least one combination with --combination after reviewing `sweep preview`")
    config, _ = load_config(args.config)
    cases = load_cases(config["cases_path"])
    runner = EvaluationRunner(config, cases, config["storage_path"])
    selected_cases = runner.select_cases(args.case_id, args.tag, args.tag_match)
    spec = _load_sweep_spec(args.file)
    preview = preview_sweep(spec["template"], spec["slots"], selected_cases)
    combination_count = len(preview["combinations"])
    if len(set(args.combination)) != len(args.combination):
        raise ValueError("Choose each combination only once")
    if any(number < 1 or number > combination_count for number in args.combination):
        raise ValueError(f"Combination numbers must be between 1 and {combination_count}")
    result = run_sweep(
        runner,
        spec["template"],
        spec["slots"],
        [number - 1 for number in args.combination],
        case_ids=args.case_id,
        tags=args.tag,
        tag_match=args.tag_match,
    )
    print(json.dumps({
        "evaluation_id": result["id"],
        "model": result["model"],
        "case_count": result["case_count"],
        "prompt_sweep": result.get("prompt_sweep"),
        "leaderboard": result["leaderboard"],
        "provider_errors": [row["error"] for variant in result["variants"] for row in variant["rows"] if row.get("error")],
    }, ensure_ascii=False, indent=2))


def _run_conversation(args: argparse.Namespace) -> None:
    config, _ = load_config(args.config)
    scenario = load_scenario(args.scenario)
    prompts = []
    for value in args.variant or []:
        name, separator, filename = value.partition("=")
        if not separator or not name.strip() or not filename.strip():
            raise ValueError("Each --variant must be NAME=SYSTEM_PROMPT_FILE")
        prompts.append({"name": name.strip(), "system_prompt": Path(filename).read_text(encoding="utf-8")})
    if not prompts:
        prompts = [{"name": "Scenario prompt", "system_prompt": scenario["system_prompt"]}]
    models = args.model or [None]
    variants = []
    for prompt, model in product(prompts, models):
        name = prompt["name"]
        if model is not None:
            name = f"{name} · {model}" if len(prompts) * len(models) > 1 else name
        variants.append(prompt | {"name": name, "model": model})

    print(f"Running {scenario['title']}: {len(scenario['turns'])} turns × {len(variants)} prompt/model variants…")

    def progress(event: dict[str, object]) -> None:
        if event["status"] == "started":
            print(f"  {event['variant']}: turn {event['turn_index']}/{event['turn_count']} ({event['turn_id']})", flush=True)
        elif event["status"] == "error":
            print(f"  {event['variant']}: {event['error']}", flush=True)

    result = ConversationRunner(config, config["storage_path"]).run(scenario, variants, progress=progress)
    print(json.dumps({
        "conversation_id": result["id"],
        "scenario": result["scenario"]["title"],
        "model": result["model"],
        "turn_count": len(scenario["turns"]),
        "leaderboard": result["leaderboard"],
        "provider_errors": [turn["error"] for variant in result["variants"] for turn in variant["turns"] if turn.get("error")],
    }, ensure_ascii=False, indent=2))


def _compare_baseline(args: argparse.Namespace) -> None:
    if args.baseline:
        if not args.evaluation_id:
            raise ValueError("Provide --evaluation-id with --baseline")
        config, _ = load_config(args.config)
        runner = EvaluationRunner(config, [], config["storage_path"])
        summary = runner.compare_baseline(args.baseline, args.evaluation_id, args.variant)
    else:
        if not args.baseline_file or not args.candidate_file:
            raise ValueError("Provide two evaluation JSON files or --baseline and --evaluation-id")
        baseline = json.loads(args.baseline_file.read_text(encoding="utf-8"))
        candidate = json.loads(args.candidate_file.read_text(encoding="utf-8"))
        summary = compare_evaluations(baseline, candidate, args.variant, args.candidate_variant)

    if args.export:
        rendered = render_markdown(summary) if args.export.suffix.lower() in {".md", ".markdown"} else render_json(summary)
        args.export.write_text(rendered, encoding="utf-8")
    print(render_json(summary), end="")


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

    sweep_parser = commands.add_parser("sweep", help="preview and run selected named-slot prompt combinations")
    sweep_commands = sweep_parser.add_subparsers(dest="sweep_command", required=True)
    for name, help_text in (("preview", "show rendered prompts and model-call count"), ("run", "run selected combinations and save answers")):
        command = sweep_commands.add_parser(name, help=help_text)
        command.add_argument("--config", type=Path, default=Path("prompt-arena.yaml"))
        command.add_argument("--file", type=Path, required=True, help="JSON prompt sweep specification")
        command.add_argument("--case-id", action="append", help="case id to include; repeat to select several")
        command.add_argument("--tag", action="append", help="include cases with this tag; repeat to filter by several tags")
        command.add_argument("--tag-match", choices=("any", "all"), default="any")
        if name == "run":
            command.add_argument("--combination", action="append", type=int,
                                 help="one-based number from sweep preview; repeat to choose combinations")

    baseline_parser = commands.add_parser("baseline", help="compare saved evaluations for release regressions")
    baseline_commands = baseline_parser.add_subparsers(dest="baseline_command", required=True)
    compare_parser = baseline_commands.add_parser("compare", help="compare two saved evaluations or a named baseline")
    compare_parser.add_argument("baseline_file", nargs="?", type=Path, help="baseline evaluation JSON file")
    compare_parser.add_argument("candidate_file", nargs="?", type=Path, help="candidate evaluation JSON file")
    compare_parser.add_argument("--config", type=Path, default=Path("prompt-arena.yaml"))
    compare_parser.add_argument("--baseline", help="saved baseline name or id")
    compare_parser.add_argument("--evaluation-id", help="candidate evaluation id")
    compare_parser.add_argument("--variant", help="baseline prompt variant name")
    compare_parser.add_argument("--candidate-variant", help="candidate prompt variant name")
    compare_parser.add_argument("--export", type=Path, help="write JSON or Markdown summary based on file extension")

    conversation_parser = commands.add_parser("run-conversation", help="compare prompts or models across ordered conversation turns")
    conversation_parser.add_argument("--config", type=Path, default=Path("prompt-arena.yaml"))
    conversation_parser.add_argument("--scenario", type=Path, required=True, help="YAML conversation scenario")
    conversation_parser.add_argument("--variant", action="append", metavar="NAME=FILE",
                                     help="system prompt text file; repeat to compare prompt versions (default: scenario prompt)")
    conversation_parser.add_argument("--model", action="append", help="provider model override; repeat to compare models")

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
        elif args.command == "sweep" and args.sweep_command == "preview":
            _sweep_preview(args)
        elif args.command == "sweep" and args.sweep_command == "run":
            _sweep_run(args)
        elif args.command == "run-conversation":
            _run_conversation(args)
        elif args.command == "baseline" and args.baseline_command == "compare":
            _compare_baseline(args)
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
