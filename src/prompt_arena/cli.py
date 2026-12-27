"""Command line entry point."""

import argparse
import copy
import csv
import io
import json
import math
import re
import shlex
import sys
import uuid
from datetime import datetime, timezone
from itertools import product
from pathlib import Path
from urllib.parse import urlsplit

from .conversation import ConversationRunner, load_scenario
from .dataset import add_case, add_cases, clone_result_case, write_cases
from .json_utils import json_values_equal
from .providers import Provider
from .regression_suites import RegressionSuiteStore
from . import score_gate
from prompt_eval_arena.dataset_import import failures_csv, failures_jsonl, map_csv, map_jsonl
from prompt_eval_arena.error_buckets import ErrorBucketStore
from prompt_eval_arena.experiment_compare import (
    build_comparison,
    export_csv as export_experiment_comparison_csv,
    export_markdown as export_experiment_comparison_markdown,
    filter_comparison,
)
from prompt_eval_arena.experiment_scorecard import build_model_tag_aggregation
from prompt_eval_arena.judge_calibration import JudgeCalibrationStore
from prompt_eval_arena.model_value_map import aggregate_evaluation, export_csv, filter_candidates
from prompt_eval_arena.prompt_sweeps import preview_sweep, run_sweep
from .regression_baselines import _score, compare_evaluations, render_json, render_markdown
from .runner import EvaluationRunner, build_case_messages, load_cases
from .server import export_evaluation_csv, export_evaluation_jsonl, load_config, serve
from .templates import load_templates, render_template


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
            (r"^argument (.+): invalid float value: (.+)$", r"参数 \1：浮点数值无效：\2"),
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


def _dataset_import(args: argparse.Namespace) -> None:
    config, _ = load_config(args.config)
    cases_path = config["cases_path"].resolve()
    source_path = args.source.resolve()
    if source_path == cases_path:
        raise ValueError("源文件不能是当前配置的数据集文件")
    if args.failures_output:
        failures_path = args.failures_output.resolve()
        if failures_path in {cases_path, source_path}:
            raise ValueError("失败行输出路径不能覆盖源文件或当前配置的数据集")

    source_format = args.format
    if source_format is None:
        suffix = args.source.suffix.lower()
        if suffix in {".jsonl", ".ndjson"}:
            source_format = "jsonl"
        elif suffix == ".csv":
            source_format = "csv"
        elif suffix == ".json":
            source_format = "json"
        else:
            raise ValueError("无法根据文件扩展名判断格式，请使用 --format 指定 json、jsonl 或 csv")

    if args.preview_limit < 0:
        raise ValueError("--preview-limit 必须是非负整数")
    dataset_name = args.name.strip() if args.name is not None else None
    if args.name is not None and not dataset_name:
        raise ValueError("命名数据集名称不能为空")

    existing_cases = load_cases(cases_path) if cases_path.is_file() else []
    existing_ids = {case["id"] for case in existing_cases}
    content = args.source.read_text(encoding="utf-8-sig")
    if source_format == "jsonl":
        if args.tags_field:
            raise ValueError("--tags-field 仅适用于 CSV 导入")
        result = map_jsonl(content, {
            "input": args.input_field,
            "expected": args.expected_field,
            "id": args.id_field,
        }, existing_ids)
        failures_text = failures_jsonl(result["failures"])
    elif source_format == "json":
        try:
            records = json.loads(content)
        except json.JSONDecodeError as error:
            raise ValueError(f"JSON 格式错误：{error.msg}") from None
        if not isinstance(records, list):
            raise ValueError("JSON 文件顶层必须是数组")
        if not records:
            raise ValueError("JSON 数组没有数据项")
        jsonl_content = "\n".join(json.dumps(record, ensure_ascii=False) for record in records)
        result = map_jsonl(jsonl_content, {
            "input": args.input_field,
            "expected": args.expected_field,
            "id": args.id_field,
        }, existing_ids)
        if not args.id_field:
            occupied = set(existing_ids)
            for case in result["cases"]:
                row_number = case["source"]["row_number"]
                sample_id = f"json-row-{row_number}"
                suffix = 2
                while sample_id in occupied:
                    sample_id = f"json-row-{row_number}-{suffix}"
                    suffix += 1
                case["id"] = sample_id
                occupied.add(sample_id)
        for case in result["cases"]:
            case["source"]["type"] = "json"
        failures_text = failures_jsonl(result["failures"])
    else:
        if args.tags_field and source_format != "csv":
            raise ValueError("--tags-field 仅适用于 CSV 导入")
        result = map_csv(content, {
            "question": args.input_field,
            "expected": args.expected_field,
            "id": args.id_field,
            "tags": args.tags_field,
        }, existing_ids)
        failures_text = failures_csv(result["failures"], result["headers"])

    preview_only = args.preview or args.dry_run
    dataset_id = None
    dataset_path = None
    metadata_path = None
    if dataset_name and not preview_only and result["cases"]:
        dataset_id = str(uuid.uuid4())
        dataset_dir = config["storage_path"] / "dataset-import"
        dataset_path = dataset_dir / f"{dataset_id}.jsonl"
        metadata_path = dataset_path.with_suffix(".meta.json")
    if args.failures_output:
        failure_path = args.failures_output.resolve()
        if failure_path == dataset_path or failure_path == metadata_path:
            raise ValueError("失败行输出路径不能覆盖导入数据集")
        args.failures_output.parent.mkdir(parents=True, exist_ok=True)
        args.failures_output.write_text(failures_text, encoding="utf-8-sig" if source_format == "csv" else "utf-8")
    if not preview_only and result["cases"]:
        if dataset_name:
            dataset_path.parent.mkdir(parents=True, exist_ok=True)
            write_cases(dataset_path, result["cases"])
            metadata = {
                "id": dataset_id,
                "name": dataset_name,
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
            pending_path = metadata_path.with_suffix(".tmp")
            pending_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
            pending_path.replace(metadata_path)
        else:
            add_cases(config["cases_path"], result["cases"])

    print(json.dumps({
        "format": source_format,
        "dry_run": preview_only,
        "dataset_id": dataset_id,
        "name": dataset_name,
        "imported_count": len(result["cases"]),
        "failed_count": len(result["failures"]),
        "imported_ids": [case["id"] for case in result["cases"]],
        "preview": [
            {"id": case["id"], "input": case["input"], "expected": case["expected"], "tags": case["tags"]}
            for case in result["cases"][:args.preview_limit]
        ],
        "failures": [
            {"row_number": failure["row_number"], "reason": failure["reason"]}
            for failure in result["failures"]
        ],
        "failures_output": str(args.failures_output) if args.failures_output else None,
    }, ensure_ascii=False, indent=2))


def _dataset_export(args: argparse.Namespace) -> None:
    config, _ = load_config(args.config)
    if args.dataset_id:
        try:
            dataset_id = str(uuid.UUID(args.dataset_id))
        except (ValueError, AttributeError):
            raise ValueError("导入数据集编号必须是 UUID") from None
        cases_path = config["storage_path"] / "dataset-import" / f"{dataset_id}.jsonl"
        if not cases_path.is_file():
            raise ValueError(f"找不到导入数据集：{dataset_id}")
    else:
        dataset_id = None
        cases_path = config["cases_path"]
    cases_path = cases_path.resolve()
    output_path = args.output.resolve()
    if output_path == cases_path:
        raise ValueError("导出路径不能覆盖源数据集")
    cases = load_cases(cases_path)
    write_cases(output_path, cases)
    print(json.dumps({
        "dataset_id": dataset_id,
        "exported_count": len(cases),
        "empty_dataset": not cases,
        "output": str(args.output),
        "message": "评测集为空，已创建空 JSONL 文件" if not cases else f"已导出 {len(cases)} 个评测样例",
    }, ensure_ascii=False))


def _normalize_imported_evaluation(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        raise ValueError("评测结果必须是 JSON 对象")
    evaluation = json.loads(json.dumps(value, ensure_ascii=False))
    evaluation_id = evaluation.get("id")
    try:
        normalized_id = str(uuid.UUID(evaluation_id))
    except (ValueError, TypeError, AttributeError):
        raise ValueError("评测编号必须是标准 UUID") from None
    if normalized_id != evaluation_id:
        raise ValueError("评测编号必须使用小写标准 UUID")
    if not isinstance(evaluation.get("created_at"), str) or not isinstance(evaluation.get("model"), str):
        raise ValueError("评测结果缺少创建时间或模型名称")
    variants = evaluation.get("variants")
    if not isinstance(variants, list) or not variants:
        raise ValueError("评测结果至少需要一个提示词版本")
    names = set()
    leaderboard = []
    selected_case_ids = []
    for variant in variants:
        if not isinstance(variant, dict):
            raise ValueError("提示词版本格式无效")
        name = variant.get("name")
        if not isinstance(name, str) or not name.strip() or name in names:
            raise ValueError("提示词版本名称不能为空且不能重复")
        names.add(name)
        if not isinstance(variant.get("template", ""), str):
            raise ValueError("提示词模板必须是文本")
        variant.setdefault("template", "")
        rows = variant.get("rows")
        if not isinstance(rows, list):
            raise ValueError("提示词版本缺少样本结果")
        seen_cases = set()
        passed_cases = 0
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError("样本结果格式无效")
            case_id = row.get("case_id")
            if not isinstance(case_id, str) or not case_id.strip() or case_id in seen_cases:
                raise ValueError("样本编号不能为空且不能重复")
            seen_cases.add(case_id)
            if not isinstance(row.get("passed"), bool):
                raise ValueError(f"样本 {case_id} 缺少通过状态")
            if not isinstance(row.get("response", ""), str):
                raise ValueError(f"样本 {case_id} 的回答必须是文本")
            row.setdefault("response", "")
            checks = row.get("checks", [])
            if not isinstance(checks, list):
                raise ValueError(f"样本 {case_id} 的评分项格式无效")
            row.setdefault("checks", [])
            for check in checks:
                if not isinstance(check, dict) or not isinstance(check.get("passed"), bool):
                    raise ValueError(f"样本 {case_id} 的评分项格式无效")
                check.setdefault("type", "评分项")
                check.setdefault("detail", "")
            case = row.get("case")
            if case is not None and not isinstance(case, dict):
                raise ValueError(f"样本 {case_id} 的原始案例格式无效")
            if case is None:
                case = {"id": case_id, "input": row.get("input"), "expected": row.get("expected")}
                row["case"] = case
            row.setdefault("input", case.get("input"))
            row.setdefault("expected", case.get("expected"))
            row.setdefault("latency_ms", None)
            passed_cases += int(row["passed"])
            if case_id not in selected_case_ids:
                selected_case_ids.append(case_id)
        row_count = len(rows)
        variant["case_count"] = row_count
        variant["passed_cases"] = passed_cases
        variant["pass_rate"] = passed_cases / row_count if row_count else 0
        variant.setdefault("model", evaluation["model"])
        variant.setdefault("avg_latency_ms", None)
        leaderboard.append({
            "name": name,
            "passed_cases": passed_cases,
            "case_count": row_count,
            "pass_rate": variant["pass_rate"],
            "avg_latency_ms": variant.get("avg_latency_ms"),
        })
    evaluation["case_count"] = max((len(variant["rows"]) for variant in variants), default=0)
    evaluation.setdefault("selected_case_ids", selected_case_ids)
    evaluation.setdefault("provider", "导入评测")
    evaluation["leaderboard"] = leaderboard
    return evaluation


def _evaluation_import(args: argparse.Namespace) -> None:
    config, _ = load_config(args.config)
    try:
        payload = json.loads(args.source.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as error:
        raise ValueError(f"评测 JSON 格式错误：{error.msg}") from None
    evaluation = _normalize_imported_evaluation(payload.get("evaluation", payload) if isinstance(payload, dict) else payload)
    evaluation_id = evaluation["id"]
    target_path = config["storage_path"] / f"{evaluation_id}.json"
    if args.source.resolve() == target_path.resolve():
        print(json.dumps({"evaluation_id": evaluation_id, "reused": True}, ensure_ascii=False))
        return
    if target_path.is_file():
        try:
            existing = _normalize_imported_evaluation(json.loads(target_path.read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            existing = None
        if existing is None or not json_values_equal(existing, evaluation):
            raise ValueError(f"评测编号已存在但内容不同：{evaluation_id}")
        reused = True
    else:
        config["storage_path"].mkdir(parents=True, exist_ok=True)
        pending_path = target_path.with_suffix(".tmp")
        pending_path.write_text(json.dumps(evaluation, ensure_ascii=False, indent=2), encoding="utf-8")
        pending_path.replace(target_path)
        reused = False
    print(json.dumps({
        "evaluation_id": evaluation_id,
        "reused": reused,
        "created_at": evaluation.get("created_at", ""),
        "dataset_id": evaluation.get("dataset_id"),
        "case_count": evaluation.get("case_count", 0),
        "variants": [{"name": variant["name"], "case_count": variant["case_count"],
                      "pass_rate": variant["pass_rate"]} for variant in evaluation["variants"]],
    }, ensure_ascii=False, indent=2))


def _evaluation_export(args: argparse.Namespace) -> None:
    config, _ = load_config(args.config)
    try:
        evaluation_id = str(uuid.UUID(args.evaluation_id))
    except (ValueError, AttributeError):
        raise ValueError("评测编号必须是 UUID") from None
    source_path = config["storage_path"] / f"{evaluation_id}.json"
    if not source_path.is_file():
        raise ValueError(f"找不到已保存的评测：{evaluation_id}")
    output_path = args.output.resolve()
    if output_path == source_path.resolve():
        raise ValueError("导出路径不能覆盖已保存评测")
    evaluation = json.loads(source_path.read_text(encoding="utf-8"))
    output_path.parent.mkdir(parents=True, exist_ok=True)
    export_format = args.format
    if export_format == "json":
        content = json.dumps(evaluation, ensure_ascii=False, indent=2) + "\n"
        encoding = "utf-8"
        exported_count = None
    elif export_format == "jsonl":
        content = export_evaluation_jsonl(evaluation)
        encoding = "utf-8"
        exported_count = sum(1 for line in content.splitlines() if line.strip())
    else:
        content = export_evaluation_csv(evaluation)
        encoding = "utf-8-sig"
        exported_count = sum(1 for _ in csv.DictReader(io.StringIO(content, newline="")))
    output_path.write_text(content, encoding=encoding)
    print(json.dumps({
        "evaluation_id": evaluation_id,
        "format": export_format,
        "exported_count": exported_count,
        "output": str(args.output),
    }, ensure_ascii=False))


def _evaluation_export_failed_cases(args: argparse.Namespace) -> None:
    config, _ = load_config(args.config)
    evaluation_id = str(uuid.UUID(args.evaluation_id))
    evaluation = _saved_evaluation(config, evaluation_id, "源")
    variants = evaluation.get("variants")
    if not isinstance(variants, list):
        raise ValueError("源评测缺少有效的提示词版本")

    selected_variants: list[dict] = []
    for variant in variants:
        if not isinstance(variant, dict):
            raise ValueError("源评测包含无效的提示词版本")
        variant_name = variant.get("name")
        if not isinstance(variant_name, str) or not variant_name.strip():
            raise ValueError("源评测包含缺少名称的提示词版本")
        if args.variant is None or variant_name == args.variant:
            selected_variants.append(variant)
    if args.variant is not None and not selected_variants:
        raise ValueError(f"源评测中找不到提示词版本：{args.variant}")

    source_cases_by_id = None
    source_dataset_path = None
    if args.source_dataset is not None:
        source_dataset_path = args.source_dataset.resolve()
        if not source_dataset_path.is_file():
            raise ValueError(f"找不到原始样例集：{args.source_dataset}")
        source_cases_by_id = {
            case["id"]: case for case in load_cases(source_dataset_path)
        }

    result_path = (config["storage_path"] / f"{evaluation_id}.json").resolve()
    cases_path = config["cases_path"].resolve()
    output_path = args.output.resolve()
    protected_paths = {result_path, cases_path}
    if source_dataset_path is not None:
        protected_paths.add(source_dataset_path)
    if output_path in protected_paths:
        raise ValueError("导出路径不能覆盖评测结果或源样例集")
    if output_path.exists():
        raise ValueError("导出文件已存在；请指定新的输出路径")

    cases_by_id: dict[str, dict] = {}
    provenance_by_id: dict[str, dict] = {}
    scoring_failure_ids: set[str] = set()
    execution_error_ids: set[str] = set()
    skipped_execution_errors = 0
    skipped_without_answer = 0
    for variant in selected_variants:
        variant_name = variant["name"]
        rows = variant.get("rows")
        if not isinstance(rows, list):
            raise ValueError(f"源评测的提示词版本“{variant_name}”缺少有效的样例结果")
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError("源评测包含无效的样例结果")
            case_id = row.get("case_id")
            if not isinstance(case_id, str) or not case_id.strip():
                raise ValueError("源评测包含缺少编号的样例结果")

            if row.get("error"):
                failure_type = "execution_error"
                if not args.include_errors:
                    skipped_execution_errors += 1
                    if not isinstance(row.get("response"), str):
                        skipped_without_answer += 1
                    continue
            else:
                checks = row.get("checks")
                completed_checks = isinstance(checks, list) and any(
                    isinstance(check, dict) and isinstance(check.get("passed"), bool)
                    for check in checks
                )
                score = row.get("score")
                completed_score = (
                    isinstance(score, int) and not isinstance(score, bool)
                ) or (
                    isinstance(score, float) and math.isfinite(score)
                )
                is_scoring_failure = (
                    row.get("passed") is False and (completed_checks or completed_score)
                )
                if not is_scoring_failure:
                    continue
                if not isinstance(row.get("response"), str):
                    skipped_without_answer += 1
                    continue
                failure_type = "scoring_failure"

            case = row.get("case")
            if isinstance(case, dict) and case.get("id") != case_id:
                raise ValueError(f"样例结果编号与案例快照不一致：{case_id}")
            complete_snapshot = (
                isinstance(case, dict)
                and case.get("case_type") != "multiturn"
                and "input" in case
                and "expected" in case
                and isinstance(case.get("checks"), list)
                and bool(case["checks"])
            )
            if not complete_snapshot:
                if source_cases_by_id is None:
                    raise ValueError(
                        f"评测结果中的样例“{case_id}”缺少完整输入或判分字段；"
                        "请使用 --source-dataset 指定原始 JSONL 样例集"
                    )
                case = source_cases_by_id.get(case_id)
                if case is None:
                    raise ValueError(
                        f"原始样例集中找不到编号为“{case_id}”的样例"
                    )
            case = copy.deepcopy(case)
            existing_case = cases_by_id.get(case_id)
            if existing_case is not None and existing_case != case:
                raise ValueError(f"不同评测版本中的样例“{case_id}”内容不一致")
            cases_by_id[case_id] = case
            if existing_case is None:
                provenance = {
                    "evaluation_id": evaluation_id,
                    "variant": variant_name,
                    "case_id": case_id,
                    "observed_answer": copy.deepcopy(row.get("response")),
                    "checks": copy.deepcopy(row.get("checks", [])),
                    "score": copy.deepcopy(row.get("score")),
                    "passed": row.get("passed"),
                    "failed": True,
                }
                if failure_type == "execution_error":
                    provenance["error"] = row.get("error")
                provenance_by_id[case_id] = provenance
            if failure_type == "execution_error":
                execution_error_ids.add(case_id)
            else:
                scoring_failure_ids.add(case_id)

    cases = []
    for case_id, source_case in cases_by_id.items():
        case = copy.deepcopy(source_case)
        case["provenance"] = provenance_by_id[case_id]
        cases.append(case)
    write_cases(output_path, cases)
    exported_ids = [case["id"] for case in cases]
    message = (
        f"已导出 {len(cases)} 个失败样例"
        if cases
        else "没有符合条件的失败样例，已创建空 JSONL 文件"
    )
    print(json.dumps({
        "evaluation_id": evaluation_id,
        "variant": args.variant,
        "exported_count": len(cases),
        "exported_ids": exported_ids,
        "scoring_failure_ids": sorted(scoring_failure_ids),
        "execution_error_ids": sorted(execution_error_ids),
        "skipped_execution_errors": skipped_execution_errors,
        "skipped_without_answer": skipped_without_answer,
        "skipped_without_result": skipped_without_answer,
        "empty_dataset": not cases,
        "output": str(args.output),
        "message": message,
    }, ensure_ascii=False))


def _evaluation_gate(args: argparse.Namespace) -> bool:
    config, _ = load_config(args.config)
    evaluation_id = args.evaluation_id
    if not evaluation_id or any(char not in "0123456789abcdef-" for char in evaluation_id.lower()):
        raise ValueError("请提供已保存评测的编号")
    evaluation_path = config["storage_path"] / f"{evaluation_id}.json"
    if not evaluation_path.is_file():
        raise ValueError(f"找不到已保存的评测：{evaluation_id}")
    try:
        evaluation = json.loads(evaluation_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise ValueError(f"已保存评测 JSON 格式错误：{error.msg}") from None
    if not isinstance(evaluation, dict):
        raise ValueError("已保存评测格式无效：JSON 顶层必须是对象")

    result = score_gate.evaluate_score_gate(
        evaluation,
        args.min_score,
        args.min_pass_rate,
    )
    print(f"评测编号：{evaluation_id}")
    print(f"总体得分：{result['score']:.1%}（最低要求：{args.min_score:.1%}）")
    print(f"通过率：{result['pass_rate']:.1%}（最低要求：{args.min_pass_rate:.1%}）")
    passed = result["passed"]
    print(f"门禁结果：{'达标' if passed else '未达标'}")
    return passed


def _evaluation_compare(args: argparse.Namespace) -> None:
    config, _ = load_config(args.config)
    evaluation_ids = []
    for label, value in (("基线", args.baseline_id), ("候选", args.candidate_id)):
        try:
            evaluation_id = str(uuid.UUID(value))
        except (ValueError, AttributeError):
            raise ValueError(f"{label}评测编号必须是 UUID") from None
        evaluation_ids.append(evaluation_id)

    evaluation_paths = [config["storage_path"] / f"{evaluation_id}.json" for evaluation_id in evaluation_ids]
    evaluations = []
    for label, evaluation_id, evaluation_path in zip(("基线", "候选"), evaluation_ids, evaluation_paths):
        if not evaluation_path.is_file():
            raise ValueError(f"找不到已保存的{label}评测：{evaluation_id}")
        try:
            evaluation = json.loads(evaluation_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as error:
            raise ValueError(
                f"已保存的{label}评测 JSON 格式错误：{error.msg}（编号：{evaluation_id}）"
            ) from None
        if not isinstance(evaluation, dict):
            raise ValueError(f"已保存的{label}评测格式无效：{evaluation_id}")
        evaluations.append(evaluation)

    try:
        comparison = build_comparison(
            evaluations[0], evaluations[1], args.baseline_variant, args.candidate_variant,
        )
    except ValueError as error:
        comparison = {"status": "not_comparable", "reason": str(error)}
    else:
        comparison.setdefault(
            "status",
            "no_shared_samples" if comparison.get("comparison_status") == "no_shared_samples" else "comparable",
        )
        comparison.setdefault("reason", None)

    status = comparison.get("status", "comparable")
    not_comparable = comparison.get("comparable") is False or status in {
        "not_comparable", "not-comparable", "incomparable", "无法比较",
    }
    if not_comparable:
        comparison.setdefault("status", "not_comparable")
        comparison.setdefault("reason", "两次评测无法比较")

    if args.output:
        output_path = args.output.resolve()
        if output_path in {path.resolve() for path in evaluation_paths}:
            raise ValueError("输出路径不能覆盖已保存评测")
    else:
        output_path = None

    if args.format == "json":
        content = json.dumps(comparison, ensure_ascii=False, indent=2) + "\n"
        encoding = "utf-8"
    elif args.format in {"markdown", "md"}:
        content = export_experiment_comparison_markdown(comparison, filter_by="all")
        encoding = "utf-8"
    elif not_comparable:
        output = io.StringIO(newline="")
        writer = csv.writer(output)
        writer.writerow(("状态", "原因"))
        writer.writerow(("无法比较", comparison["reason"]))
        content = output.getvalue()
        encoding = "utf-8-sig"
    else:
        content = export_experiment_comparison_csv(comparison)
        encoding = "utf-8-sig"

    if output_path is None:
        print(content, end="")
    else:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(content, encoding=encoding)
        print(json.dumps({
            "status": comparison.get("status", "comparable"),
            "reason": comparison.get("reason"),
            "output": str(args.output),
        }, ensure_ascii=False))


def _evaluation_compare_samples(args: argparse.Namespace) -> None:
    config, _ = load_config(args.config)
    evaluation_ids = []
    for label, value in (("基线", args.baseline_id), ("候选", args.candidate_id)):
        try:
            evaluation_id = str(uuid.UUID(value))
        except (ValueError, AttributeError):
            raise ValueError(f"{label}评测编号必须是 UUID") from None
        evaluation_ids.append(evaluation_id)

    baseline = _saved_evaluation(config, evaluation_ids[0], "基线")
    candidate = _saved_evaluation(config, evaluation_ids[1], "候选")
    comparison = build_comparison(
        baseline,
        candidate,
        args.baseline_variant,
        args.candidate_variant,
    )
    filtered_comparison = filter_comparison(comparison, args.filter)
    filtered_comparison["cases"] = filtered_comparison["samples"]

    if args.output:
        output_path = args.output.resolve()
        evaluation_paths = {
            (config["storage_path"] / f"{evaluation_id}.json").resolve()
            for evaluation_id in evaluation_ids
        }
        if output_path in evaluation_paths:
            raise ValueError("输出路径不能覆盖已保存评测")
    else:
        output_path = None

    if args.format == "markdown":
        content = export_experiment_comparison_markdown(comparison, args.filter)
    else:
        content = json.dumps(filtered_comparison, ensure_ascii=False, indent=2) + "\n"

    if output_path is None:
        print(content, end="")
    else:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(content, encoding="utf-8")
        summary = comparison["summary"]
        filter_label = "仅退步样本" if args.filter == "regressions-only" else "全部样本"
        format_label = "Markdown" if args.format == "markdown" else "JSON"
        print("逐样本对比摘要")
        print(f"基线评测 ID：{evaluation_ids[0]}")
        print(f"候选评测 ID：{evaluation_ids[1]}")
        print(f"样本总数：{summary['total_cases']}")
        print(
            f"评分趋势：改进 {summary['improved_cases']}、"
            f"退步 {summary['regressed_cases']}、持平 {summary['unchanged_cases']}"
        )
        print(
            f"通过状态：通过转失败 {summary['pass_to_fail_cases']}、"
            f"失败转通过 {summary['fail_to_pass_cases']}、"
            f"保持通过 {summary['still_passing_cases']}、"
            f"保持失败 {summary['still_failing_cases']}"
        )
        print(
            f"其他样本：不可比较 {summary['incomparable_cases']}、"
            f"仅基线 {summary['removed_cases']}、仅候选 {summary['added_cases']}"
        )
        print(f"明细筛选：{filter_label}（{filtered_comparison['filtered_cases']} 条）")
        print(f"报告格式：{format_label}")
        print(f"报告路径：{output_path}")


def _failed_rerun_selection(
    variant: dict[str, object], *, errors: bool, below_score: float | None,
) -> tuple[list[dict[str, object]], list[str]]:
    rows = variant.get("rows")
    if not isinstance(rows, list):
        raise ValueError("源评测缺少有效的样例结果")

    snapshots = []
    selected_case_ids = []
    seen_case_ids = set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("源评测包含无效的样例结果")
        case_id = row.get("case_id")
        if not isinstance(case_id, str) or not case_id.strip():
            raise ValueError("源评测包含缺少编号的样例结果")
        if case_id in seen_case_ids:
            raise ValueError(f"源评测中的样例编号重复：{case_id}")
        seen_case_ids.add(case_id)

        has_error = bool(row.get("error"))
        score, _ = _score(row)
        below_threshold = below_score is not None and score is not None and score < below_score
        if not ((errors and has_error) or below_threshold):
            continue

        case = row.get("case")
        if not isinstance(case, dict) or case.get("id") != case_id:
            raise ValueError(
                f"源评测未保存样例“{case_id}”的有效快照，无法安全重跑；"
                "请提供包含完整题目快照的来源运行"
            )
        if not isinstance(case.get("checks"), list) or not case["checks"]:
            raise ValueError(
                f"源评测未保存样例“{case_id}”的有效评分项，无法安全重跑；"
                "请提供包含完整题目与评分项的来源运行"
            )
        snapshots.append(case)
        selected_case_ids.append(case_id)

    return snapshots, selected_case_ids


def _evaluation_preview_failed(args: argparse.Namespace) -> None:
    config, _ = load_config(args.config)
    source_id = str(uuid.UUID(args.evaluation_id))
    evaluation = _saved_evaluation(config, source_id, "源")
    variants = evaluation.get("variants")
    if not isinstance(variants, list):
        raise ValueError("源评测缺少有效的提示词版本")
    variant = next(
        (item for item in variants if isinstance(item, dict) and item.get("name") == args.variant),
        None,
    )
    if variant is None:
        raise ValueError(f"源评测中找不到提示词版本：{args.variant}")

    snapshots, selected_case_ids = _failed_rerun_selection(
        variant, errors=True, below_score=None,
    )
    print(f"源评测 ID：{source_id}")
    print(f"提示词版本：{args.variant}")
    print(f"执行错误样例共 {len(snapshots)} 条")
    for case_id in selected_case_ids:
        print(f"- {case_id}")
    if not snapshots:
        print("无需重跑；本次预览未请求模型。")
        return
    command = shlex.join([
        "prompt-arena", "evaluation", "rerun-failed",
        "--config", str(args.config),
        "--evaluation-id", source_id,
        f"--variant={args.variant}",
        "--errors",
    ])
    print(f"确认后执行：{command}")


def _evaluation_rerun_failed(args: argparse.Namespace) -> None:
    if not args.errors and args.below_score is None:
        raise ValueError("请至少指定 --errors 或 --below-score 筛选条件")
    if args.below_score is not None:
        score_gate._validate_threshold(args.below_score, "最低得分")

    config, _ = load_config(args.config)
    source_id = str(uuid.UUID(args.evaluation_id))
    evaluation = _saved_evaluation(config, source_id, "源")
    variants = evaluation.get("variants")
    if not isinstance(variants, list):
        raise ValueError("源评测缺少有效的提示词版本")
    variant = next(
        (item for item in variants if isinstance(item, dict) and item.get("name") == args.variant),
        None,
    )
    if variant is None:
        raise ValueError(f"源评测中找不到提示词版本：{args.variant}")
    snapshots, selected_case_ids = _failed_rerun_selection(
        variant, errors=args.errors, below_score=args.below_score,
    )

    print(f"本次将重跑 {len(snapshots)} 条样例：{', '.join(selected_case_ids) or '无'}", flush=True)
    if not snapshots:
        print("没有符合条件的样例；本次未请求模型，也未创建新评测记录。")
        return
    template = variant.get("template")
    if args.prompt_file is None and (not isinstance(template, str) or not template.strip()):
        raise ValueError("源评测未保存提示词模板；请提供 --prompt-file 指定可用模板后再重跑")
    if args.prompt_file is not None:
        template = args.prompt_file.read_text(encoding="utf-8")
        if not template.strip():
            raise ValueError("新提示词文件不能为空")

    variant_settings = variant.get("generation_settings")
    if not isinstance(variant_settings, dict):
        variant_settings = {}
    evaluation_settings = evaluation.get("generation_settings")
    if not isinstance(evaluation_settings, dict):
        evaluation_settings = {}
    provider_settings = {
        key: value
        for key, value in {
            "type": variant_settings.get("provider", evaluation.get("provider")),
            "model": variant_settings.get("model", variant.get("model", evaluation.get("model"))),
            "temperature": variant_settings.get(
                "temperature",
                evaluation_settings.get("temperature", evaluation.get("temperature", 0)),
            ),
        }.items()
        if value is not None
    }

    provider_config = config.get("provider")
    if not isinstance(provider_config, dict):
        raise ValueError("模型配置不足，无法执行重跑；请通过 --config 补充 provider 配置")
    execution_settings = provider_config | provider_settings
    missing = []
    effective_provider = Provider(execution_settings)
    try:
        endpoint = urlsplit(effective_provider.base_url)
        endpoint_hostname = endpoint.hostname
    except ValueError:
        endpoint_hostname = None
    if endpoint_hostname is None or endpoint.scheme not in {"http", "https"}:
        missing.append("provider.base_url（有效的 HTTP(S) 地址）")
    model = effective_provider.model
    if not isinstance(model, str) or not model.strip():
        missing.append("provider.model")
    provider_kind = effective_provider.kind
    if provider_kind not in {"ollama", "openai-compatible", "openai", "openai-compat"}:
        missing.append("provider.type（ollama 或 openai-compatible）")
    api_key = provider_config.get("api_key")
    if (
        provider_kind != "ollama"
        and endpoint_hostname is not None
        and endpoint_hostname.rstrip(".").lower() == "api.openai.com"
        and (not isinstance(api_key, str) or not api_key.strip())
    ):
        missing.append(
            "provider.api_key（可在配置中设置为 ${OPENAI_API_KEY}，并设置该环境变量）"
        )
    if missing:
        raise ValueError(f"模型配置不足，无法执行重跑：{'、'.join(missing)}；请通过 --config 补充这些信息")

    runner = EvaluationRunner(config, [], config["storage_path"])
    result = runner.run(
        [{"name": variant["name"], "template": template}],
        case_snapshots=snapshots,
        dataset_id=evaluation.get("dataset_id"),
        provider_settings=provider_settings,
        rerun_source={
            "evaluation_id": source_id,
            "variant_name": variant["name"],
            "case_ids": selected_case_ids,
        },
    )
    print(json.dumps({
        "source_evaluation_id": source_id,
        "evaluation_id": result["id"],
        "variant": variant["name"],
        "case_count": result["case_count"],
        "selected_case_ids": result["selected_case_ids"],
        "leaderboard": result["leaderboard"],
        "provider_errors": [
            row["error"]
            for result_variant in result["variants"]
            for row in result_variant["rows"]
            if row.get("error")
        ],
    }, ensure_ascii=False, indent=2))


def _evaluation_tag_summary(args: argparse.Namespace) -> None:
    config, _ = load_config(args.config)
    requested_evaluations = [("当前", args.evaluation_id)]
    if args.baseline_id:
        requested_evaluations.append(("基线", args.baseline_id))

    evaluation_ids = []
    evaluation_paths = []
    evaluations = []
    for label, value in requested_evaluations:
        try:
            evaluation_id = str(uuid.UUID(value))
        except (ValueError, AttributeError):
            raise ValueError(f"{label}评测编号必须是 UUID") from None
        evaluation_path = config["storage_path"] / f"{evaluation_id}.json"
        if not evaluation_path.is_file():
            raise ValueError(f"找不到已保存的{label}评测：{evaluation_id}")
        evaluation = json.loads(evaluation_path.read_text(encoding="utf-8"))
        if not isinstance(evaluation, dict):
            raise ValueError(f"已保存的{label}评测格式无效：{evaluation_id}")
        evaluation_ids.append(evaluation_id)
        evaluation_paths.append(evaluation_path)
        evaluations.append(evaluation)

    calibration_store = JudgeCalibrationStore(config["storage_path"])
    error_bucket_store = ErrorBucketStore(config["storage_path"])
    ratings_by_evaluation = {}
    categories_by_evaluation = {}
    for evaluation_id, evaluation in zip(evaluation_ids, evaluations):
        ratings_by_evaluation[evaluation_id] = calibration_store.list_ratings(evaluation_id)
        assignments = error_bucket_store.get(evaluation_id).get("assignments", {})
        categories = {}
        for variant in evaluation.get("variants", []):
            if not isinstance(variant, dict) or not isinstance(variant.get("name"), str):
                continue
            variant_name = variant["name"]
            for row in variant.get("rows", []):
                if not isinstance(row, dict) or not isinstance(row.get("case_id"), str):
                    continue
                case_id = row["case_id"]
                assignment = assignments.get(ErrorBucketStore.assignment_key(case_id, variant_name))
                if isinstance(assignment, str):
                    categories[(variant_name, case_id)] = assignment
        categories_by_evaluation[evaluation_id] = categories

    summary = build_model_tag_aggregation(
        evaluations[0],
        evaluations[1] if len(evaluations) == 2 else None,
        tag=args.tag,
        model=args.model,
        current_ratings={evaluation_ids[0]: ratings_by_evaluation[evaluation_ids[0]]},
        baseline_ratings=(
            {evaluation_ids[1]: ratings_by_evaluation[evaluation_ids[1]]}
            if len(evaluation_ids) == 2 else {}
        ),
        current_categories={evaluation_ids[0]: categories_by_evaluation[evaluation_ids[0]]},
        baseline_categories=(
            {evaluation_ids[1]: categories_by_evaluation[evaluation_ids[1]]}
            if len(evaluation_ids) == 2 else {}
        ),
    )
    content = json.dumps(summary, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        output_path = args.output.resolve()
        if output_path in {path.resolve() for path in evaluation_paths}:
            raise ValueError("输出路径不能覆盖已保存评测")
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(content, encoding="utf-8")
        print(json.dumps({"output": str(args.output), "group_count": len(summary["groups"])}, ensure_ascii=False))
    else:
        print(content, end="")


def _run(args: argparse.Namespace) -> None:
    config, _ = load_config(args.config)
    dataset_id = None
    cases_path = config["cases_path"]
    if args.dataset_id:
        try:
            dataset_id = str(uuid.UUID(args.dataset_id))
        except (ValueError, AttributeError):
            raise ValueError("导入数据集编号必须是 UUID") from None
        cases_path = config["storage_path"] / "dataset-import" / f"{dataset_id}.jsonl"
        if not cases_path.is_file():
            raise ValueError(f"找不到导入数据集：{dataset_id}")
    elif args.cases_file:
        cases_path = args.cases_file
    cases = load_cases(cases_path)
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
        dataset_id=dataset_id,
    )
    print(json.dumps({
        "evaluation_id": result["id"],
        "dataset_id": dataset_id,
        "model": result["model"],
        "case_count": result["case_count"],
        "selected_case_ids": result["selected_case_ids"],
        "selected_tags": result["selected_tags"],
        "leaderboard": result["leaderboard"],
        "provider_errors": [row["error"] for variant in result["variants"] for row in variant["rows"] if row.get("error")],
    }, ensure_ascii=False, indent=2))


def _preview(args: argparse.Namespace) -> None:
    config, config_path = load_config(args.config)
    cases_path = config["cases_path"]
    cases = load_cases(cases_path)
    case = next((item for item in cases if item["id"] == args.case_id), None)
    if case is None:
        raise ValueError(f"找不到题目：{args.case_id}")
    if case.get("case_type") == "multiturn":
        raise ValueError(f"多轮对话样例“{case['id']}”需在多轮评测工作区运行，不能使用单轮模板预览。")

    templates = load_templates(config["templates_path"])
    selected = [item for item in templates if item["name"].casefold() == args.template.casefold()]
    if not selected:
        raise ValueError(f"找不到提示词模板：{args.template}")
    if len(selected) > 1:
        raise ValueError(f"提示词模板名称不唯一：{args.template}")
    template = selected[0]

    template_paths = [
        path.resolve()
        for path in sorted(config["templates_path"].iterdir())
        if path.is_file()
        and path.suffix.lower() in {".txt", ".md", ".prompt"}
        and path.stem.replace("_", " ").replace("-", " ").title().casefold() == template["name"].casefold()
    ]
    if len(template_paths) != 1:
        raise ValueError(f"无法唯一确定提示词模板文件：{args.template}")

    rendered_prompt = render_template(template["template"], case)
    messages = build_case_messages(config, case, rendered_prompt)
    print(json.dumps({
        "message": "以下为渲染后的请求消息预览；未调用模型，也未创建或保存评测记录。",
        "source": {
            "config": str(config_path),
            "template": str(template_paths[0]),
            "cases": str(cases_path),
        },
        "template_name": template["name"],
        "case_id": case["id"],
        "messages": [
            {"order": index, **item}
            for index, item in enumerate(messages, 1)
        ],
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
    named_baseline = False
    if args.baseline:
        if not args.evaluation_id:
            raise ValueError("使用 --baseline 时必须同时提供 --evaluation-id")
        config, _ = load_config(args.config)
        runner = EvaluationRunner(config, [], config["storage_path"])
        baseline = runner.get_baseline(args.baseline)
        if baseline is None:
            raise ValueError(f"Baseline not found: {args.baseline}")
        candidate = runner.get_evaluation(args.evaluation_id)
        if candidate is None:
            raise ValueError(f"Evaluation not found: {args.evaluation_id}")
        summary = build_comparison(
            baseline["evaluation"], candidate,
            baseline.get("source_variant_name"), args.candidate_variant,
        )
        summary["baseline"].update({"baseline_id": baseline["id"], "name": baseline["name"]})
        named_baseline = True
    else:
        if not args.baseline_file or not args.candidate_file:
            raise ValueError("请提供两份评测 JSON 文件，或同时使用 --baseline 和 --evaluation-id")
        baseline = json.loads(args.baseline_file.read_text(encoding="utf-8"))
        candidate = json.loads(args.candidate_file.read_text(encoding="utf-8"))
        summary = compare_evaluations(baseline, candidate, args.variant, args.candidate_variant)

    if args.export:
        is_markdown = args.export.suffix.lower() in {".md", ".markdown"}
        rendered = (
            export_experiment_comparison_markdown(summary)
            if named_baseline and is_markdown else
            render_markdown(summary) if is_markdown else render_json(summary)
        )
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


def _saved_evaluation(config: dict[str, object], evaluation_id: str, label: str) -> dict[str, object]:
    try:
        normalized_id = str(uuid.UUID(evaluation_id))
    except (ValueError, AttributeError):
        raise ValueError(f"{label}评测编号必须是 UUID") from None
    evaluation_path = config["storage_path"] / f"{normalized_id}.json"
    if not evaluation_path.is_file():
        raise ValueError(f"找不到已保存的{label}评测：{normalized_id}")
    try:
        evaluation = json.loads(evaluation_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise ValueError(
            f"已保存的{label}评测 JSON 格式错误：{error.msg}（编号：{normalized_id}）"
        ) from None
    if not isinstance(evaluation, dict):
        raise ValueError(f"已保存的{label}评测格式无效：{normalized_id}")
    return evaluation


def _regression_suite_create(args: argparse.Namespace) -> None:
    config, _ = load_config(args.config)
    baseline = _saved_evaluation(config, args.baseline_id, "基线")
    candidate = _saved_evaluation(config, args.candidate_id, "候选")
    suite = RegressionSuiteStore(config["storage_path"]).create(
        args.name,
        baseline,
        candidate,
        case_ids=args.case_id,
        baseline_variant=args.baseline_variant,
        candidate_variant=args.candidate_variant,
    )
    print(json.dumps(suite, ensure_ascii=False, indent=2))


def _regression_suite_list(args: argparse.Namespace) -> None:
    config, _ = load_config(args.config)
    suites = RegressionSuiteStore(config["storage_path"]).list()
    print(json.dumps(suites, ensure_ascii=False, indent=2))


def _regression_suite_show(args: argparse.Namespace) -> None:
    config, _ = load_config(args.config)
    suite = RegressionSuiteStore(config["storage_path"]).get(args.suite_id)
    if suite is None:
        raise ValueError(f"找不到回归套件：{args.suite_id}")
    print(json.dumps(suite, ensure_ascii=False, indent=2))


def _regression_suite_run(args: argparse.Namespace) -> None:
    config, _ = load_config(args.config)
    store = RegressionSuiteStore(config["storage_path"])
    suite = store.get(args.suite_id)
    if suite is None:
        raise ValueError(f"找不到回归套件：{args.suite_id}")

    templates = load_templates(config["templates_path"])
    template = next((item for item in templates if item["name"].casefold() == args.template.casefold()), None)
    if template is None:
        raise ValueError(f"找不到提示词模板：{args.template}")

    saved_cases = suite.get("cases")
    if not isinstance(saved_cases, list) or not saved_cases:
        raise ValueError("回归套件不包含题目快照")
    case_snapshots = [item.get("case") for item in saved_cases if isinstance(item, dict)]
    if len(case_snapshots) != len(saved_cases) or any(
        not isinstance(case, dict) or not isinstance(case.get("id"), str) or not case["id"].strip()
        for case in case_snapshots
    ):
        raise ValueError("回归套件题目快照格式无效")
    if any(not isinstance(case.get("checks"), list) or not case["checks"] for case in case_snapshots):
        raise ValueError("回归套件题目快照缺少有效评分项")

    runner = EvaluationRunner(config, [], config["storage_path"])
    evaluation = runner.run(
        [{"name": template["name"], "template": template["template"]}],
        case_snapshots=case_snapshots,
        dataset_id=suite.get("dataset_id"),
        model=args.model,
    )
    recorded = store.record_run(args.suite_id, evaluation, template["name"])
    latest_run = recorded.get("latest_run")
    if not isinstance(latest_run, dict):
        raise ValueError("无法保存回归套件运行结果")
    print(json.dumps({
        "suite_id": args.suite_id,
        "evaluation_id": evaluation.get("id"),
        "variant_name": latest_run.get("variant_name"),
        "model": latest_run.get("model"),
        "recorded_at": latest_run.get("recorded_at"),
        "cases": [
            {
                "case_id": case.get("case_id"),
                "input": case.get("input"),
                "baseline_response": case.get("baseline_response"),
                "candidate_response": case.get("candidate_response"),
                "baseline_score": case.get("baseline_score"),
                "candidate_score": case.get("candidate_score"),
                "score_delta": case.get("score_delta"),
                "status": case.get("status"),
            }
            for case in latest_run.get("cases", [])
        ],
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

    dataset_parser = commands.add_parser("dataset", help="导入或导出 JSONL/CSV 评测数据集")
    dataset_commands = dataset_parser.add_subparsers(dest="dataset_command", required=True)
    dataset_import_parser = dataset_commands.add_parser("import", help="映射并导入 JSON、JSONL 或 CSV 样本")
    dataset_import_parser.add_argument("source", type=Path, help="源 JSON 数组、JSONL、NDJSON 或 CSV 文件")
    dataset_import_parser.add_argument("--config", type=Path, default=Path("prompt-arena.yaml"), help="配置文件路径")
    dataset_import_parser.add_argument("--format", choices=("json", "jsonl", "csv"), help="源文件格式；默认根据扩展名判断")
    dataset_import_parser.add_argument("--input-field", required=True, help="源文件中对应题目输入的问题字段或列名")
    dataset_import_parser.add_argument("--expected-field", required=True, help="源文件中对应参考答案的字段或列名")
    dataset_import_parser.add_argument("--id-field", help="可选的样本编号字段或列名；不指定时按行号生成")
    dataset_import_parser.add_argument("--tags-field", help="可选的 CSV 标签列名")
    dataset_import_parser.add_argument("--name", help="保存为独立的命名数据集，而不是追加到配置数据集")
    dataset_import_parser.add_argument("--preview", action="store_true", help="只预览映射结果，不保存数据集")
    dataset_import_parser.add_argument("--preview-limit", type=int, default=8, help="终端结果最多显示的预览样本数（默认：8）")
    dataset_import_parser.add_argument("--dry-run", action="store_true", help="只预览映射结果，不修改配置数据集（--preview 的别名）")
    dataset_import_parser.add_argument("--failures-output", type=Path, help="可选的失败行 JSONL 或 CSV 输出路径")

    dataset_export_parser = dataset_commands.add_parser("export", help="导出配置数据集或导入的命名数据集")
    dataset_export_parser.add_argument("--config", type=Path, default=Path("prompt-arena.yaml"), help="配置文件路径")
    dataset_export_parser.add_argument("--dataset-id", help="要导出的命名导入数据集编号；默认导出配置数据集")
    dataset_export_parser.add_argument("--output", type=Path, required=True, help="目标 JSONL 文件路径")

    evaluation_parser = commands.add_parser("evaluation", help="导出、比较或汇总已保存评测")
    evaluation_commands = evaluation_parser.add_subparsers(dest="evaluation_command", required=True)
    evaluation_preview_failed_parser = evaluation_commands.add_parser(
        "preview-failed", help="预览源评测中需要重跑的执行错误样例，不请求模型",
    )
    evaluation_preview_failed_parser.add_argument("--config", type=Path, default=Path("prompt-arena.yaml"), help="配置文件路径")
    evaluation_preview_failed_parser.add_argument("--evaluation-id", required=True, help="源评测的编号")
    evaluation_preview_failed_parser.add_argument("--variant", required=True, help="源评测中的提示词版本名称")

    evaluation_rerun_failed_parser = evaluation_commands.add_parser(
        "rerun-failed", help="明确执行重跑；仅重跑指定的执行错误或低分样例",
    )
    evaluation_rerun_failed_parser.add_argument("--config", type=Path, default=Path("prompt-arena.yaml"), help="配置文件路径")
    evaluation_rerun_failed_parser.add_argument("--evaluation-id", required=True, help="源评测的编号")
    evaluation_rerun_failed_parser.add_argument("--variant", required=True, help="源评测中的提示词版本名称")
    evaluation_rerun_failed_parser.add_argument("--errors", action="store_true", help="重跑模型请求执行出错的样例（不含正常完成的低分回答）")
    evaluation_rerun_failed_parser.add_argument(
        "--prompt-file", type=Path, help="可选的新提示词模板文件；默认沿用源评测中的模板",
    )
    evaluation_rerun_failed_parser.add_argument(
        "--below-score", type=float, help="重跑得分严格低于此值的样例，范围为 0 到 1；可与 --errors 同时使用",
    )

    evaluation_export_parser = evaluation_commands.add_parser("export", help="导出已保存评测结果")
    evaluation_export_parser.add_argument("--config", type=Path, default=Path("prompt-arena.yaml"), help="配置文件路径")
    evaluation_export_parser.add_argument("--evaluation-id", required=True, help="已保存评测的编号")
    evaluation_export_parser.add_argument("--format", choices=("json", "jsonl", "csv"), default="json",
                                           help="JSON 为完整评测记录；JSONL/CSV 含逐题输入、预期答案、提示词、模型输出与评分说明（默认：json）")
    evaluation_export_parser.add_argument("--output", type=Path, required=True, help="目标文件路径")

    evaluation_export_failed_cases_parser = evaluation_commands.add_parser(
        "export-failed-cases", help="将已保存评测中的失败样例导出为 JSONL 数据集",
    )
    evaluation_export_failed_cases_parser.add_argument("--config", type=Path, default=Path("prompt-arena.yaml"), help="配置文件路径")
    evaluation_export_failed_cases_parser.add_argument("--evaluation-id", required=True, help="已保存评测的编号")
    evaluation_export_failed_cases_parser.add_argument("--variant", help="可选的提示词版本名称；默认导出所有版本中的失败样例")
    evaluation_export_failed_cases_parser.add_argument("--output", type=Path, required=True, help="目标 JSONL 数据集路径")
    evaluation_export_failed_cases_parser.add_argument(
        "--include-errors", action="store_true", help="同时导出请求执行错误的样例",
    )
    evaluation_export_failed_cases_parser.add_argument(
        "--source-dataset", type=Path,
        help="评测结果缺少完整案例快照时，按原样例编号补全的 JSONL 数据集",
    )

    evaluation_compare_parser = evaluation_commands.add_parser("compare", help="比较两次已保存评测，不重新运行")
    evaluation_compare_parser.add_argument("--config", type=Path, default=Path("prompt-arena.yaml"), help="配置文件路径")
    evaluation_compare_parser.add_argument("--baseline-id", required=True, help="已保存基线评测的编号")
    evaluation_compare_parser.add_argument("--candidate-id", required=True, help="已保存候选评测的编号")
    evaluation_compare_parser.add_argument("--baseline-variant", help="基线评测中的提示词版本名称")
    evaluation_compare_parser.add_argument("--candidate-variant", help="候选评测中的提示词版本名称")
    evaluation_compare_parser.add_argument("--format", choices=("json", "csv", "markdown", "md"), default="json",
                                           help="输出格式：json、csv 或 markdown（md）（默认：json）")
    evaluation_compare_parser.add_argument("--output", type=Path, help="可选的输出文件路径；默认输出到终端")

    evaluation_compare_samples_parser = evaluation_commands.add_parser(
        "compare-samples",
        aliases=("compare-runs",),
        help="逐样本对比两次已保存评测的评分，不重新运行模型",
    )
    evaluation_compare_samples_parser.add_argument(
        "--config", type=Path, default=Path("prompt-arena.yaml"), help="配置文件路径",
    )
    evaluation_compare_samples_parser.add_argument("--baseline-id", required=True, help="已保存基线评测的编号")
    evaluation_compare_samples_parser.add_argument("--candidate-id", required=True, help="已保存候选评测的编号")
    evaluation_compare_samples_parser.add_argument("--baseline-variant", help="基线评测中的提示词版本名称")
    evaluation_compare_samples_parser.add_argument("--candidate-variant", help="候选评测中的提示词版本名称")
    evaluation_compare_samples_parser.add_argument(
        "--filter", choices=("all", "regressions-only"), default="all",
        help="样本筛选：all 为全部样本；regressions-only 仅含可比较且评分下降的退步样本（默认：all）",
    )
    evaluation_compare_samples_parser.add_argument(
        "--format", choices=("json", "markdown"), default="json",
        help="报告格式：json 或 markdown（默认：json）",
    )
    evaluation_compare_samples_parser.add_argument(
        "--output", type=Path,
        help="报告文件路径；指定后终端显示中文摘要，未指定时输出完整报告",
    )

    evaluation_tag_summary_parser = evaluation_commands.add_parser(
        "tag-summary", help="按模型、提示词版本和标签汇总已保存评测，不重新运行模型",
    )
    evaluation_tag_summary_parser.add_argument("--config", type=Path, default=Path("prompt-arena.yaml"), help="配置文件路径")
    evaluation_tag_summary_parser.add_argument("--evaluation-id", required=True, help="当前已保存评测的编号")
    evaluation_tag_summary_parser.add_argument(
        "--baseline-id", "--baseline", dest="baseline_id", help="可选的基线评测编号，用于计算变化",
    )
    evaluation_tag_summary_parser.add_argument("--tag", help="只输出指定标签的汇总")
    evaluation_tag_summary_parser.add_argument("--model", help="只输出指定模型的汇总")
    evaluation_tag_summary_parser.add_argument("--output", type=Path, help="可选的 JSON 输出文件路径；默认输出到终端")

    evaluation_gate_parser = evaluation_commands.add_parser("gate", help="检查已保存评测是否达到评分门槛")
    evaluation_gate_parser.add_argument("--config", type=Path, default=Path("prompt-arena.yaml"), help="配置文件路径")
    evaluation_gate_parser.add_argument("--evaluation-id", required=True, help="已保存评测的编号")
    evaluation_gate_parser.add_argument("--min-score", type=float, required=True, help="最低总体得分，范围为 0 到 1")
    evaluation_gate_parser.add_argument("--min-pass-rate", type=float, required=True, help="最低通过率，范围为 0 到 1")

    run_parser = commands.add_parser("run", help="运行已保存的提示词模板，可筛选题目或标签")
    run_parser.add_argument("--config", type=Path, default=Path("prompt-arena.yaml"), help="配置文件路径")
    run_dataset = run_parser.add_mutually_exclusive_group()
    run_dataset.add_argument("--dataset-id", help="运行指定的命名导入数据集；默认使用配置数据集")
    run_dataset.add_argument("--cases-file", type=Path, help="直接运行指定 JSONL 案例文件，保留其中的判分规则")
    run_parser.add_argument("--template", action="append", help="要运行的模板名称；可重复指定（默认运行全部）")
    run_parser.add_argument("--case-id", action="append", help="要包含的题目编号；可重复指定")
    run_parser.add_argument("--tag", action="append", help="只运行带有指定标签的题目；可重复指定")
    run_parser.add_argument("--tag-match", choices=("any", "all"), default="any", help="多个标签的匹配方式：任一标签或全部标签")

    preview_parser = commands.add_parser("preview", help="预览单个题目的模型请求，不调用模型或保存评测")
    preview_parser.add_argument("--config", type=Path, default=Path("prompt-arena.yaml"), help="配置文件路径")
    preview_parser.add_argument("--template", required=True, help="提示词模板名称")
    preview_parser.add_argument("--case-id", required=True, help="要预览的题目编号（精确匹配）")

    regression_suite_parser = commands.add_parser("regression-suite", help="保存并重跑已确认的回归题目")
    regression_suite_commands = regression_suite_parser.add_subparsers(dest="regression_suite_command", required=True)

    regression_suite_create_parser = regression_suite_commands.add_parser("create", help="从两份已保存评测创建回归套件")
    regression_suite_create_parser.add_argument("--config", type=Path, default=Path("prompt-arena.yaml"), help="配置文件路径")
    regression_suite_create_parser.add_argument("--name", required=True, help="回归套件名称")
    regression_suite_create_parser.add_argument("--baseline-id", required=True, help="已保存基线评测的编号")
    regression_suite_create_parser.add_argument("--candidate-id", required=True, help="已保存候选评测的编号")
    regression_suite_create_parser.add_argument("--baseline-variant", help="基线评测中的提示词版本名称")
    regression_suite_create_parser.add_argument("--candidate-variant", help="候选评测中的提示词版本名称")
    regression_suite_create_parser.add_argument("--case-id", action="append", help="要包含的退步题目编号；可重复指定")

    regression_suite_list_parser = regression_suite_commands.add_parser("list", help="列出已保存的回归套件")
    regression_suite_list_parser.add_argument("--config", type=Path, default=Path("prompt-arena.yaml"), help="配置文件路径")

    regression_suite_show_parser = regression_suite_commands.add_parser("show", help="显示回归套件及最近运行结果")
    regression_suite_show_parser.add_argument("--config", type=Path, default=Path("prompt-arena.yaml"), help="配置文件路径")
    regression_suite_show_parser.add_argument("--suite-id", required=True, help="回归套件编号")

    regression_suite_run_parser = regression_suite_commands.add_parser("run", help="使用已保存题目快照重跑回归套件")
    regression_suite_run_parser.add_argument("--config", type=Path, default=Path("prompt-arena.yaml"), help="配置文件路径")
    regression_suite_run_parser.add_argument("--suite-id", required=True, help="回归套件编号")
    regression_suite_run_parser.add_argument("--template", required=True, help="要运行的提示词模板名称")
    regression_suite_run_parser.add_argument("--model", help="覆盖配置文件中的模型名称")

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
        elif args.command == "dataset" and args.dataset_command == "import":
            _dataset_import(args)
        elif args.command == "dataset" and args.dataset_command == "export":
            _dataset_export(args)
        elif args.command == "evaluation" and args.evaluation_command == "export":
            _evaluation_export(args)
        elif args.command == "evaluation" and args.evaluation_command == "export-failed-cases":
            _evaluation_export_failed_cases(args)
        elif args.command == "evaluation" and args.evaluation_command == "compare":
            _evaluation_compare(args)
        elif args.command == "evaluation" and args.evaluation_command in {"compare-samples", "compare-runs"}:
            _evaluation_compare_samples(args)
        elif args.command == "evaluation" and args.evaluation_command == "preview-failed":
            _evaluation_preview_failed(args)
        elif args.command == "evaluation" and args.evaluation_command == "rerun-failed":
            _evaluation_rerun_failed(args)
        elif args.command == "evaluation" and args.evaluation_command == "tag-summary":
            _evaluation_tag_summary(args)
        elif args.command == "evaluation" and args.evaluation_command == "gate":
            if not _evaluation_gate(args):
                raise SystemExit(1)
        elif args.command == "run":
            _run(args)
        elif args.command == "preview":
            _preview(args)
        elif args.command == "regression-suite" and args.regression_suite_command == "create":
            _regression_suite_create(args)
        elif args.command == "regression-suite" and args.regression_suite_command == "list":
            _regression_suite_list(args)
        elif args.command == "regression-suite" and args.regression_suite_command == "show":
            _regression_suite_show(args)
        elif args.command == "regression-suite" and args.regression_suite_command == "run":
            _regression_suite_run(args)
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
