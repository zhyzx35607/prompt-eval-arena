"""Command line entry point."""

import argparse
import json
import re
import sys
from itertools import product
from pathlib import Path

from .conversation import ConversationRunner, load_scenario
from .dataset import add_case, clone_result_case
from prompt_eval_arena.model_value_map import aggregate_evaluation, export_csv, filter_candidates
from prompt_eval_arena.prompt_sweeps import preview_sweep, run_sweep
from .regression_baselines import compare_evaluations, render_json, render_markdown
from .runner import EvaluationRunner, load_cases
from .server import load_config, serve
from .templates import load_templates


class ChineseArgumentParser(argparse.ArgumentParser):
    """将 argparse 的帮助标题显示为简体中文。"""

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

    def format_usage(self) -> str:
        return super().format_usage().replace("usage:", "用法：", 1)

    def error(self, message: str) -> None:
        """将 argparse 的常见参数错误转换为简体中文。"""
        translations = (
            (r"^unrecognized arguments: (.+)$", r"无法识别的参数：\1"),
            (r"^the following arguments are required: (.+)$", r"缺少必需参数：\1"),
            (r"^argument (.+): expected one argument$", r"参数 \1：缺少参数值"),
            (r"^argument (.+): not allowed with argument (.+)$", r"参数 \1：不能与参数 \2 同时使用"),
            (r"^argument (.+): invalid int value: (.+)$", r"参数 \1：整数值无效：\2"),
            (r"^argument (.+): invalid choice: (.+) \(choose from (.+)\)$", r"参数 \1：选项无效：\2（可选值：\3）"),
        )
        for pattern, replacement in translations:
            match = re.match(pattern, message)
            if match:
                message = re.sub(pattern, replacement, message)
                break
        else:
            message = message.replace("argument ", "参数 ", 1)
        self.print_usage(sys.stderr)
        self.exit(2, f"{self.prog}: 错误：{message}\n")


def _clone_result(args: argparse.Namespace) -> None:
    config, _ = load_config(args.config)
    if not args.evaluation_id or any(char not in "0123456789abcdef-" for char in args.evaluation_id.lower()):
            raise ValueError("请提供已保存评测的编号")
    result_path = config["storage_path"] / f"{args.evaluation_id}.json"
    if not result_path.is_file():
        raise ValueError(f"找不到已保存的评测：{args.evaluation_id}")
    evaluation = json.loads(result_path.read_text(encoding="utf-8"))
    variant = next((item for item in evaluation.get("variants", []) if item.get("name") == args.variant), None)
    if variant is None:
        raise ValueError(f"找不到提示词版本：{args.variant}")
    row = next((item for item in variant.get("rows", []) if item.get("case_id") == args.case_id), None)
    if row is None:
        raise ValueError(f"找不到题目答案：{args.case_id}")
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
            raise ValueError(f"找不到提示词模板：{', '.join(sorted(missing))}")
        templates = selected
    if not templates:
        raise ValueError("请至少添加一个提示词模板，或使用 --template 选择模板")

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
            raise ValueError("每个 --variant 的格式必须为 名称=系统提示词文件")
        prompts.append({"name": name.strip(), "system_prompt": Path(filename).read_text(encoding="utf-8")})
    if not prompts:
        prompts = [{"name": "场景提示词", "system_prompt": scenario["system_prompt"]}]
    models = args.model or [None]
    variants = []
    for prompt, model in product(prompts, models):
        name = prompt["name"]
        if model is not None:
            name = f"{name} · {model}" if len(prompts) * len(models) > 1 else name
        variants.append(prompt | {"name": name, "model": model})

    print(f"正在运行「{scenario['title']}」：{len(scenario['turns'])} 轮 × {len(variants)} 个提示词/模型版本…")

    def progress(event: dict[str, object]) -> None:
        if event["status"] == "started":
            print(f"  {event['variant']}：第 {event['turn_index']}/{event['turn_count']} 轮（{event['turn_id']}）", flush=True)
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
            raise ValueError("使用 --baseline 时必须同时提供 --evaluation-id")
        config, _ = load_config(args.config)
        runner = EvaluationRunner(config, [], config["storage_path"])
        summary = runner.compare_baseline(args.baseline, args.evaluation_id, args.variant)
    else:
        if not args.baseline_file or not args.candidate_file:
            raise ValueError("请提供两份评测 JSON 文件，或同时使用 --baseline 和 --evaluation-id")
        baseline = json.loads(args.baseline_file.read_text(encoding="utf-8"))
        candidate = json.loads(args.candidate_file.read_text(encoding="utf-8"))
        summary = compare_evaluations(baseline, candidate, args.variant, args.candidate_variant)

    if args.export:
        rendered = render_markdown(summary) if args.export.suffix.lower() in {".md", ".markdown"} else render_json(summary)
        args.export.write_text(rendered, encoding="utf-8")
    print(render_json(summary), end="")


def _model_value_map(args: argparse.Namespace) -> None:
    config, _ = load_config(args.config)
    if not args.evaluation_id or any(char not in "0123456789abcdef-" for char in args.evaluation_id.lower()):
        raise ValueError("请提供已保存评测的编号")
    result_path = config["storage_path"] / f"{args.evaluation_id}.json"
    if not result_path.is_file():
        raise ValueError(f"找不到已保存的评测：{args.evaluation_id}")
    evaluation = json.loads(result_path.read_text(encoding="utf-8"))
    prices = json.loads(args.prices.read_text(encoding="utf-8")) if args.prices else {}
    candidates = aggregate_evaluation(evaluation, prices)
    candidates = filter_candidates(
        candidates,
        min_score=args.min_score,
        max_latency_ms=args.max_latency_ms,
        max_cost=args.max_cost,
        exclude_failures=not args.include_failures,
    )
    if args.export:
        args.export.write_text(export_csv(candidates, exclude_failures=not args.include_failures), encoding="utf-8-sig")
    print(json.dumps({
        "evaluation_id": args.evaluation_id,
        "price_basis": "USD / 1,000,000 tokens",
        "exclude_failures": not args.include_failures,
        "candidates": candidates,
    }, ensure_ascii=False, indent=2))


def build_parser() -> argparse.ArgumentParser:
    parser = ChineseArgumentParser(prog="prompt-eval-arena", description="使用自己的评测样本比较提示词版本")
    commands = parser.add_subparsers(dest="command", required=True)

    serve_parser = commands.add_parser("serve", help="启动浏览器工作台（包含答案盲评和模型选型）")
    serve_parser.add_argument("--config", type=Path, default=Path("prompt-arena.yaml"), help="配置文件路径")

    case_parser = commands.add_parser("cases", help="编辑 JSONL 评测数据集")
    case_commands = case_parser.add_subparsers(dest="case_command", required=True)
    clone_parser = case_commands.add_parser("clone-result", help="将历史评测中的一条答案保存为新题目")
    clone_parser.add_argument("--config", type=Path, default=Path("prompt-arena.yaml"), help="配置文件路径")
    clone_parser.add_argument("--evaluation-id", required=True, help="已保存评测的编号")
    clone_parser.add_argument("--variant", required=True, help="评测中的提示词版本名称")
    clone_parser.add_argument("--case-id", required=True, help="评测中的源题目编号")
    clone_parser.add_argument("--tag", action="append", default=[], help="要添加的标签；可重复指定")

    run_parser = commands.add_parser("run", help="运行已保存的提示词模板，可筛选题目或标签")
    run_parser.add_argument("--config", type=Path, default=Path("prompt-arena.yaml"), help="配置文件路径")
    run_parser.add_argument("--template", action="append", help="要运行的模板名称；可重复指定（默认运行全部）")
    run_parser.add_argument("--case-id", action="append", help="要包含的题目编号；可重复指定")
    run_parser.add_argument("--tag", action="append", help="只运行带有指定标签的题目；可重复指定")
    run_parser.add_argument("--tag-match", choices=("any", "all"), default="any", help="多个标签的匹配方式：任一标签或全部标签")

    baseline_parser = commands.add_parser("baseline", help="比较已保存评测并检查版本回归")
    baseline_commands = baseline_parser.add_subparsers(dest="baseline_command", required=True)
    compare_parser = baseline_commands.add_parser("compare", help="比较两份评测 JSON，或比较已命名的基准")
    compare_parser.add_argument("baseline_file", nargs="?", type=Path, help="基准评测 JSON 文件")
    compare_parser.add_argument("candidate_file", nargs="?", type=Path, help="候选评测 JSON 文件")
    compare_parser.add_argument("--config", type=Path, default=Path("prompt-arena.yaml"), help="配置文件路径")
    compare_parser.add_argument("--baseline", help="已保存基准的名称或编号")
    compare_parser.add_argument("--evaluation-id", help="候选评测编号")
    compare_parser.add_argument("--variant", help="基准提示词版本名称")
    compare_parser.add_argument("--candidate-variant", help="候选提示词版本名称")
    compare_parser.add_argument("--export", type=Path, help="根据扩展名导出 JSON 或 Markdown 摘要")

    value_map_parser = commands.add_parser(
        "value-map",
        help="按质量、耗时和已确认单价比较已保存评测",
        description="根据已保存评测中的真实耗时和 token 用量比较模型，并按已确认单价估算费用",
    )
    value_map_parser.add_argument("--config", type=Path, default=Path("prompt-arena.yaml"), help="配置文件路径")
    value_map_parser.add_argument("--evaluation-id", required=True, help="已保存评测的编号")
    value_map_parser.add_argument(
        "--prices", type=Path,
        help='模型单价 JSON 文件，格式为 {"模型名":{"input_price_per_million":2,"output_price_per_million":10}}；单位为美元/百万 token，省略时费用显示未知',
    )
    value_map_parser.add_argument("--min-score", type=float, help="最低平均得分，范围为 0 到 1")
    value_map_parser.add_argument("--max-latency-ms", type=float, help="最高成功调用平均耗时，单位为毫秒")
    value_map_parser.add_argument("--max-cost", type=float, help="最高模型汇总估算费用，单位为美元；未知费用不符合预算")
    value_map_parser.add_argument(
        "--include-failures", action="store_true",
        help="将含未通过或缺失评分、或报错调用的配置加入筛选；得分分母仍为全部题数",
    )
    value_map_parser.add_argument("--export", type=Path, help="导出筛选后的 CSV 文件")

    conversation_parser = commands.add_parser("run-conversation", help="在多轮对话中比较提示词或模型")
    conversation_parser.add_argument("--config", type=Path, default=Path("prompt-arena.yaml"), help="配置文件路径")
    conversation_parser.add_argument("--scenario", type=Path, required=True, help="YAML 对话场景文件")
    conversation_parser.add_argument("--variant", action="append", metavar="NAME=FILE",
                                     help="系统提示词文本文件；可重复指定以比较不同版本（默认使用场景提示词）")
    conversation_parser.add_argument("--model", action="append", help="指定模型覆盖配置；可重复指定以比较多个模型")

    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    try:
        if args.command == "serve":
            if not args.config.is_file():
                parser.error(f"找不到配置文件：{args.config}")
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
        elif args.command == "value-map":
            _model_value_map(args)
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
