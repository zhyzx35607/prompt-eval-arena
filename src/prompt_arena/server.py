"""HTTP interface and browser app for Prompt Arena."""

import html
import csv
import io
import json
import math
import tempfile
import threading
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from prompt_eval_arena.answer_variation import (
    AnswerVariationStore,
    AnswerVariationWorker,
)
from prompt_eval_arena.answer_variation import (
    export_csv as export_answer_variation_csv,
)
from prompt_eval_arena.answer_variation import (
    export_json as export_answer_variation_json,
)
from prompt_eval_arena.blind_judging import BlindJudgingStore, render_blind_report
from prompt_eval_arena.blind_review import BlindReviewStore, render_report
from prompt_eval_arena.blind_preference import BlindPreferenceStore, list_evaluation_sources
from prompt_eval_arena.dataset_import import (
    failures_csv as export_dataset_import_failures,
    failures_jsonl as export_dataset_import_failures_jsonl,
)
from prompt_eval_arena.dataset_import import inspect_csv, inspect_jsonl, map_csv, map_jsonl
from prompt_eval_arena.error_buckets import DEFAULT_CATEGORIES, ErrorBucketStore
from prompt_eval_arena.failure_workbench import (
    build_failure_case_pack,
    build_repair_cases,
    list_datasets,
    load_dataset,
    save_dataset,
)
from prompt_eval_arena.failure_clusters import build_failure_clusters
from prompt_eval_arena.cost_report import aggregate_evaluation, validate_prices
from prompt_eval_arena.dataset_sampling import preview_sample, save_sampled_dataset
from prompt_eval_arena.experiment_compare import build_comparison as build_experiment_comparison
from prompt_eval_arena.experiment_compare import export_csv as export_experiment_comparison_csv
from prompt_eval_arena.experiment_compare import export_markdown as export_experiment_comparison_markdown
from prompt_eval_arena.experiment_compare import filter_comparison as filter_experiment_comparison
from prompt_eval_arena.experiment_scorecard import (
    build_model_tag_aggregation,
    build_scorecard,
    export_model_tag_aggregation_csv,
)
from prompt_eval_arena.model_value_map import export_csv, filter_candidates
from prompt_eval_arena.multiturn_cases import (
    list_cases as list_multiturn_cases,
)
from prompt_eval_arena.multiturn_cases import (
    load_examples as load_multiturn_examples,
)
from prompt_eval_arena.multiturn_cases import (
    save_case as save_multiturn_case,
)
from prompt_eval_arena.prompt_comparison import build_prompt_comparison
from prompt_eval_arena.prompt_revision import PromptRevisionStore
from prompt_eval_arena.prompt_trials import PromptTrialStore
from prompt_eval_arena.regression_report import build_report as build_regression_report
from prompt_eval_arena.regression_report import render_csv as render_regression_csv
from prompt_eval_arena.regression_review import build_review, export_markdown, filter_review
from prompt_eval_arena.review_queue import ReviewQueueStore
from prompt_eval_arena.review_notes import ReviewNotesStore
from prompt_eval_arena.review_board import ReviewBoardStore
from prompt_eval_arena.review_board import export_csv as export_review_board_csv
from prompt_eval_arena.judge_calibration import (
    JudgeCalibrationStore,
    build_calibration,
    export_csv as export_judge_calibration_csv,
)
from prompt_eval_arena.shareable_report import render_report as render_shareable_report
from prompt_eval_arena.side_by_side_review import SideBySideReviewStore
from prompt_eval_arena.vision_cases import resolve_vision_models

from .conversation import ConversationRunner as ScenarioConversationRunner
from .conversation import load_scenario
from .conversation_reviews import ConversationReviewStore
from .dataset import clone_result_case
from .json_utils import json_values_equal
from .runner import ConversationRunner as LegacyConversationRunner
from .runner import EvaluationRunner, load_cases
from .templates import load_templates


def _expand(value: Any) -> Any:
    if isinstance(value, str):
        import os
        import re
        return re.sub(
            r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}",
            lambda match: os.environ.get(match.group(1)) or match.group(2) or "",
            value,
        )
    if isinstance(value, list):
        return [_expand(item) for item in value]
    if isinstance(value, dict):
        return {key: _expand(item) for key, item in value.items()}
    return value


def load_config(config_path: Path) -> tuple[dict[str, Any], Path]:
    import yaml
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    config = _expand(raw)
    root = Path.cwd()

    def resolve(setting: str, default: str) -> Path:
        path = Path(config.get(setting, default)).expanduser()
        return path.resolve() if path.is_absolute() else (root / path).resolve()

    config["cases_path"] = resolve("cases", "examples/cases/extraction.jsonl")
    config["templates_path"] = resolve("templates_dir", "examples/templates")
    config["conversation_scenarios_path"] = resolve("conversation_scenarios_dir", "examples/conversation_scenarios")
    config["storage_path"] = resolve("storage_dir", ".prompt-arena/results")
    config["failure_workbench_path"] = resolve("failure_workbench_dir", ".prompt-arena/failure-workbench")
    config.setdefault("provider", {})
    return config, config_path.resolve()


def export_report(evaluation: dict[str, Any]) -> str:
    if evaluation.get("type") == "conversation":
        return export_conversation_report(evaluation)
    escape = html.escape

    def latency(value: float | None) -> str:
        return f"{value} 毫秒" if value is not None else "未测量"

    leaderboard = "".join(
        f"<tr><td>{escape(item['name'])}</td><td>{item['passed_cases']}/{item['case_count']} ({item['pass_rate']:.0%})</td>"
        f"<td>{latency(item.get('avg_latency_ms'))}</td></tr>"
        for item in evaluation["leaderboard"]
    )
    templates = "".join(
        f"<details><summary>{escape(variant['name'])} — 提示词模板</summary><pre>{escape(variant['template'])}</pre></details>"
        for variant in evaluation["variants"]
    )
    rows_by_variant = [{row["case_id"]: row for row in variant["rows"]} for variant in evaluation["variants"]]
    sections = []
    for case in evaluation["variants"][0]["rows"]:
        answers = []
        case_definition = case.get("case", {})
        image = case_definition.get("image") if isinstance(case_definition, dict) else None
        image_preview = (
            f"<figure><img class='case-image' src='{escape(image['data_url'], quote=True)}' "
            f"alt='{escape(image.get('name', '评测题原图'), quote=True)}'><figcaption>原题图片</figcaption></figure>"
            if isinstance(image, dict) and isinstance(image.get("data_url"), str) else ""
        )
        case_input = case.get("input")
        question = case_input.get("text") if isinstance(case_input, dict) else case_input
        question_block = (
            f"<p class='question'><strong>问题</strong><br>{escape(question)}</p>"
            if image_preview and isinstance(question, str) else ""
        )
        for variant, indexed in zip(evaluation["variants"], rows_by_variant):
            row = indexed[case["case_id"]]
            checks = "".join(
                f"<li class={'pass' if check.get('passed') else 'fail'}>{'通过' if check.get('passed') else '未通过'} · "
                f"{escape(str(check.get('type', '评分项')))}: {escape(str(check.get('detail', '')))}</li>" for check in row.get("checks", [])
            )
            error = f"<p class='fail'>{escape(row['error'])}</p>" if row.get("error") else ""
            prompt = f"<details><summary>渲染后的提示词</summary><pre>{escape(row['prompt'])}</pre></details>" if "prompt" in row else ""
            answer_model = row.get("model") or variant.get("model") or evaluation.get("model", "")
            answers.append(f"<article><h3>{escape(variant['name'])} — {'通过' if row['passed'] else '未通过'}</h3>"
                           f"<p>模型：{escape(answer_model)} · 响应时间：{latency(row.get('latency_ms'))}</p>{error}"
                           f"<h4>实际回答</h4><pre>{escape(str(row.get('response', '')))}</pre><ul>{checks}</ul>{prompt}</article>")
        sections.append(f"<section><h2>{escape(case['case_id'])}</h2>{image_preview}{question_block}<div class='comparison'>"
                        f"<div><h4>输入</h4><pre>{escape(json.dumps(case.get('input'), ensure_ascii=False, indent=2))}</pre></div>"
                        f"<div><h4>参考答案</h4><pre>{escape(json.dumps(case.get('expected'), ensure_ascii=False, indent=2))}</pre></div></div>"
                        f"<div class='comparison'>{''.join(answers)}</div></section>")
    return ("<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width'>"
            "<title>Prompt Arena 评测结果</title><style>body{font:16px/1.5 system-ui;max-width:1200px;margin:2rem auto;padding:0 1rem;color:#182230}"
            "table{border-collapse:collapse;width:100%}td,th{border:1px solid #ccd3dc;padding:.6rem;text-align:left}"
            "article{border:1px solid #d8dee7;border-radius:8px;padding:1rem;min-width:0}section{margin:2rem 0}"
            "pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#f3f5f8;padding:.8rem;border-radius:6px}"
            ".case-image{display:block;max-width:min(100%,760px);max-height:70vh;object-fit:contain;border:1px solid #d8dee7;border-radius:8px}"
            "figure{margin:1rem 0}figcaption{color:#687167;font-size:.85rem}.question{white-space:pre-wrap;overflow-wrap:anywhere}"
            ".comparison{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,320px),1fr));gap:1rem}"
            ".comparison>div{min-width:0}.pass{color:#087443}.fail{color:#b42318}li{margin:.3rem 0}summary{cursor:pointer}"
            "@media print{body{font-size:11px}article{break-inside:avoid}}</style></head>"
            f"<body><h1>Prompt Arena 评测结果</h1><p>模型：{escape(evaluation['model'])} · {escape(evaluation['created_at'])}</p>"
            "<p>案例的所有检查项均通过时，该案例才算通过。响应时间为每次已完成模型请求的实测耗时。</p>"
            f"<h2>排行榜</h2><table><thead><tr><th>提示词</th><th>通过率</th><th>平均响应时间</th></tr></thead><tbody>{leaderboard}</tbody></table>"
            f"<h2>提示词模板</h2>{templates}{''.join(sections)}</body></html>")


def evaluation_export_rows(evaluation: dict[str, Any]):
    for variant in evaluation.get("variants", []):
        if not isinstance(variant, dict):
            continue
        for row in variant.get("rows", []):
            if not isinstance(row, dict):
                continue
            case = row.get("case") if isinstance(row.get("case"), dict) else {}
            case_id = row.get("case_id", case.get("id", ""))
            yield variant, row, case_id, case


def filter_evaluation_by_tags(
    evaluation: dict[str, Any], tags: list[str], tag_match: str = "any",
) -> dict[str, Any]:
    if tag_match not in {"any", "all"}:
        raise ValueError("tag_match must be 'any' or 'all'")
    wanted_tags = {tag.strip() for tag in tags if tag.strip()}
    if not wanted_tags:
        return evaluation

    filtered = dict(evaluation)
    variants = []
    for variant in evaluation.get("variants", []):
        if not isinstance(variant, dict):
            variants.append(variant)
            continue
        filtered_variant = dict(variant)
        rows = []
        for row in variant.get("rows", []):
            if not isinstance(row, dict):
                continue
            row_tags = row.get("tags")
            if not isinstance(row_tags, list):
                case = row.get("case")
                row_tags = case.get("tags", []) if isinstance(case, dict) else []
            saved_tags = {tag for tag in row_tags if isinstance(tag, str)}
            matches = wanted_tags.intersection(saved_tags) if tag_match == "any" else wanted_tags
            if matches and (tag_match == "any" or wanted_tags.issubset(saved_tags)):
                rows.append(row)
        filtered_variant["rows"] = rows
        variants.append(filtered_variant)
    filtered["variants"] = variants
    return filtered


def export_evaluation_jsonl(evaluation: dict[str, Any]) -> str:
    cases: dict[Any, dict[str, Any]] = {}
    for variant, row, case_id, case in evaluation_export_rows(evaluation):
        try:
            record = cases.get(case_id)
        except TypeError:
            case_id = json.dumps(case_id, ensure_ascii=False, sort_keys=True)
            record = cases.get(case_id)
        if record is None:
            record = dict(case)
            record.update({
                "id": case_id,
                "input": row.get("input", case.get("input")),
                "expected": row.get("expected", case.get("expected")),
                "evaluation_results": [],
            })
            cases[case_id] = record
        result = {
            "variant": variant.get("name", ""),
            "model": row.get("model") or variant.get("model") or evaluation.get("model", ""),
            "template": variant.get("template", ""),
            "prompt": row.get("prompt", ""),
            "response": row.get("response", ""),
            "checks": row.get("checks", []),
            "passed": row.get("passed", False),
        }
        for field in ("error", "latency_ms", "input_tokens", "output_tokens"):
            if field in row:
                result[field] = row[field]
        record["evaluation_results"].append(result)
    return "".join(json.dumps(case, ensure_ascii=False) + "\n" for case in cases.values())


def _has_completed_scoring_evidence(row: dict[str, Any]) -> bool:
    checks = row.get("checks")
    if isinstance(checks, list) and any(
        isinstance(check, dict) and isinstance(check.get("passed"), bool)
        for check in checks
    ):
        return True
    score = row.get("score")
    if isinstance(score, int) and not isinstance(score, bool):
        return True
    return isinstance(score, float) and math.isfinite(score)


def export_failed_cases_jsonl(
    evaluation: dict[str, Any], variant_name: str | None = None,
    failure_mode: str = "scoring_failures",
) -> str:
    if failure_mode not in {"scoring_failures", "execution_errors", "all"}:
        raise ValueError("failure_mode 只能是 scoring_failures、execution_errors 或 all")

    variants = evaluation.get("variants", [])
    if not isinstance(variants, list):
        raise ValueError("评测结果的版本列表格式无效")
    if variant_name is not None:
        variants = [
            variant for variant in variants
            if isinstance(variant, dict) and variant.get("name") == variant_name
        ]
        if not variants:
            raise ValueError("找不到所选版本")

    cases: dict[str, dict[str, Any]] = {}
    for variant in variants:
        if not isinstance(variant, dict):
            continue
        rows = variant.get("rows", [])
        if not isinstance(rows, list):
            raise ValueError("评测结果的样例列表格式无效")
        for row in rows:
            if not isinstance(row, dict):
                continue
            has_error = bool(row.get("error"))
            is_scoring_failure = (
                row.get("passed") is False
                and not has_error
                and _has_completed_scoring_evidence(row)
            )
            matches_mode = (
                is_scoring_failure if failure_mode == "scoring_failures"
                else has_error if failure_mode == "execution_errors"
                else is_scoring_failure or has_error
            )
            if not matches_mode:
                continue

            case = row.get("case")
            if not isinstance(case, dict) or not isinstance(case.get("id"), str) or not case["id"].strip():
                raise ValueError("失败样例缺少有效的原始案例快照")
            case_id = case["id"]
            row_case_id = row.get("case_id")
            if row_case_id is not None and row_case_id != case_id:
                raise ValueError("失败样例的编号与原始案例快照不一致")
            previous = cases.get(case_id)
            if previous is not None:
                if previous != case:
                    raise ValueError("重复的案例编号对应不同的原始案例快照")
                continue
            cases[case_id] = case

    return "".join(json.dumps(case, ensure_ascii=False) + "\n" for case in cases.values())


def select_low_score_cases(
    evaluation: dict[str, Any], threshold: float, variant_name: str | None = None,
) -> list[dict[str, Any]]:
    if isinstance(threshold, bool) or not isinstance(threshold, (int, float)) or not math.isfinite(threshold) or not 0 <= threshold <= 100:
        raise ValueError("低分阈值必须是 0 到 100 之间的有效数字")

    variants = evaluation.get("variants", [])
    if not isinstance(variants, list):
        raise ValueError("评测结果的版本列表格式无效")
    if variant_name is not None:
        variants = [
            variant for variant in variants
            if isinstance(variant, dict) and variant.get("name") == variant_name
        ]
        if not variants:
            raise ValueError("找不到所选版本")

    cases: dict[str, dict[str, Any]] = {}
    snapshots: dict[str, dict[str, Any]] = {}
    for variant in variants:
        if not isinstance(variant, dict):
            continue
        rows = variant.get("rows", [])
        if not isinstance(rows, list):
            raise ValueError("评测结果的样例列表格式无效")
        for row in rows:
            if not isinstance(row, dict) or row.get("error"):
                continue
            checks = row.get("checks")
            scored_checks = [
                check for check in checks
                if isinstance(check, dict) and isinstance(check.get("passed"), bool)
            ] if isinstance(checks, list) else []
            if not scored_checks:
                continue
            score = sum(check["passed"] for check in scored_checks) / len(scored_checks) * 100
            if score > threshold:
                continue

            case_id = row.get("case_id")
            case = row.get("case")
            if not isinstance(case_id, str) or not case_id.strip() or not isinstance(case, dict) or case.get("id") != case_id:
                raise ValueError("低分样例缺少有效且匹配的原始案例快照")
            previous = snapshots.get(case_id)
            if previous is not None and previous != case:
                raise ValueError("重复的案例编号对应不同的原始案例快照")
            snapshots[case_id] = case

            record = cases.get(case_id)
            if record is None:
                record = {"id": case_id, "score": score, "variant_names": []}
                cases[case_id] = record
            else:
                record["score"] = min(record["score"], score)
            row_variant_name = row.get("variant_name", variant.get("name"))
            if isinstance(row_variant_name, str) and row_variant_name not in record["variant_names"]:
                record["variant_names"].append(row_variant_name)

    for case_id, record in cases.items():
        record["case"] = snapshots[case_id]
    return list(cases.values())


def export_low_score_cases_jsonl(cases: list[dict[str, Any]]) -> str:
    snapshots = []
    for record in cases:
        case = record.get("case")
        if not isinstance(case, dict) or not isinstance(case.get("id"), str) or not case["id"].strip():
            raise ValueError("低分样例缺少有效的原始案例快照")
        snapshots.append(case)
    return "".join(json.dumps(case, ensure_ascii=False) + "\n" for case in snapshots)


def export_experiment_new_regressions_jsonl(
    comparison: dict[str, Any],
    baseline_evaluation: dict[str, Any],
    candidate_evaluation: dict[str, Any],
) -> str:
    baseline_name = comparison.get("baseline", {}).get("variant")
    candidate_name = comparison.get("candidate", {}).get("variant")
    baseline_variants = baseline_evaluation.get("variants", [])
    candidate_variants = candidate_evaluation.get("variants", [])
    baseline_variant = next(
        (item for item in baseline_variants
         if isinstance(item, dict) and item.get("name") == baseline_name),
        None,
    )
    candidate_variant = next(
        (item for item in candidate_variants
         if isinstance(item, dict) and item.get("name") == candidate_name),
        None,
    )
    if baseline_variant is None or candidate_variant is None:
        raise ValueError("找不到对比所选的提示词版本")

    baseline_rows = baseline_variant.get("rows", [])
    candidate_rows = candidate_variant.get("rows", [])
    if not isinstance(baseline_rows, list) or not isinstance(candidate_rows, list):
        raise ValueError("评测结果的样例列表格式无效")
    baseline_rows_by_id = {
        row.get("case_id"): row
        for row in baseline_rows
        if isinstance(row, dict) and isinstance(row.get("case_id"), str)
    }
    candidate_rows_by_id = {
        row.get("case_id"): row
        for row in candidate_rows
        if isinstance(row, dict) and isinstance(row.get("case_id"), str)
    }

    selected_samples: dict[str, dict[str, Any]] = {}
    for sample in comparison.get("samples", []):
        if not isinstance(sample, dict):
            continue
        case_id = sample.get("case_id")
        baseline = sample.get("baseline")
        candidate = sample.get("candidate")
        if not isinstance(case_id, str) or not isinstance(baseline, dict) or not isinstance(candidate, dict):
            continue
        if baseline.get("error") or baseline.get("passed") is not True:
            continue
        baseline_row = baseline_rows_by_id.get(case_id)
        candidate_row = candidate_rows_by_id.get(case_id)
        if not isinstance(baseline_row, dict) or not isinstance(candidate_row, dict):
            continue

        is_new_scoring_failure = (
            not candidate.get("error")
            and candidate.get("passed") is False
            and sample.get("status") == "退化"
            and sample.get("pass_transition") == "通过转失败"
            and sample.get("score_comparable") is True
        )
        is_new_execution_error = bool(candidate.get("error"))
        if is_new_scoring_failure and not _has_completed_scoring_evidence(baseline_row):
            continue
        if is_new_scoring_failure or is_new_execution_error:
            selected_samples[case_id] = sample

    selected_rows = []
    for row in candidate_rows:
        if not isinstance(row, dict):
            continue
        case_id = row.get("case_id")
        sample = selected_samples.get(case_id) if isinstance(case_id, str) else None
        if sample is None:
            continue
        candidate = sample["candidate"]
        selected_rows.append({
            **row,
            "passed": candidate.get("passed") is True,
            "checks": candidate.get("checks", []),
        })

    candidate_for_export = {
        **candidate_evaluation,
        "variants": [{**candidate_variant, "rows": selected_rows}],
    }
    return export_failed_cases_jsonl(candidate_for_export, failure_mode="all")


def export_evaluation_csv(evaluation: dict[str, Any]) -> str:
    output = io.StringIO(newline="")
    fieldnames = (
        "case_id", "variant", "model", "input", "expected", "prompt", "response",
        "checks", "passed", "error", "latency_ms", "input_tokens", "output_tokens",
        "score", "explanation",
    )
    writer = csv.DictWriter(output, fieldnames=fieldnames)
    writer.writeheader()

    def csv_value(value: Any) -> str:
        if value is None:
            return ""
        return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)

    def check_explanation(checks: Any) -> str:
        if not isinstance(checks, list):
            return ""
        details = [
            csv_value(check["detail"])
            for check in checks
            if isinstance(check, dict) and check.get("detail") is not None
        ]
        return "\n".join(details)

    for variant, row, case_id, case in evaluation_export_rows(evaluation):
        checks = row.get("checks", [])
        writer.writerow({
            "case_id": case_id,
            "variant": variant.get("name", ""),
            "model": row.get("model") or variant.get("model") or evaluation.get("model", ""),
            "input": csv_value(row.get("input", case.get("input"))),
            "expected": csv_value(row.get("expected", case.get("expected"))),
            "prompt": row.get("prompt", ""),
            "response": row.get("response", ""),
            "checks": json.dumps(checks, ensure_ascii=False),
            "passed": row.get("passed", ""),
            "error": row.get("error", ""),
            "latency_ms": row.get("latency_ms", ""),
            "input_tokens": row.get("input_tokens", ""),
            "output_tokens": row.get("output_tokens", ""),
            "score": csv_value(row.get("score")),
            "explanation": csv_value(row["explanation"]) if "explanation" in row else check_explanation(checks),
        })
    return output.getvalue()


def export_conversation_report(evaluation: dict[str, Any]) -> str:
    escape = html.escape
    variants = evaluation.get("variants", [])

    def token_counts(usage: dict[str, Any] | None) -> str:
        if not usage or usage.get("total_tokens") is None:
            return "未报告令牌用量"
        prompt = usage.get("prompt_tokens")
        completion = usage.get("completion_tokens")
        total = usage["total_tokens"]
        if prompt is None or completion is None:
            return f"共 {total} 个令牌"
        return f"输入 {prompt} 个令牌 + 输出 {completion} 个令牌 = 共 {total} 个令牌"

    leaderboard = "".join(
        f"<tr><td>{escape(item['name'])}</td><td>{item['passed_turns']}/{item['turn_count']} ({item['pass_rate']:.0%})</td>"
        f"<td>{item.get('check_pass_rate', 0):.0%}</td>"
        f"<td>{escape(str(item.get('avg_latency_ms')) + ' 毫秒' if item.get('avg_latency_ms') is not None else '未测量')}</td>"
        f"<td>{escape(token_counts(item.get('token_usage')))}</td>"
        f"<td>{escape(str(item.get('model') or evaluation.get('model') or '已配置模型'))}</td></tr>"
        for item in evaluation.get("leaderboard", [])
    )
    turns = []
    scenario_turns = evaluation.get("scenario", {}).get("turns", [])
    for index, source in enumerate(scenario_turns):
        cards = []
        for variant in variants:
            turn = variant.get("turns", [])[index]
            checks = "".join(
                f"<li class={'pass' if check['passed'] else 'fail'}>{'通过' if check['passed'] else '未通过'} · "
                f"{escape(check['type'])}: {escape(check['detail'])}</li>" for check in turn.get("checks", [])
            )
            tokens = token_counts(turn.get("token_usage"))
            latency = f"{turn['latency_ms']} 毫秒" if turn.get("latency_ms") is not None else "未测量"
            response = turn.get("response") or turn.get("error") or "（空回答）"
            cards.append(
                f"<article><h3>{escape(variant['name'])} — {'通过' if turn.get('passed') else '未通过'}</h3>"
                f"<p>{escape(latency)} · {escape(tokens)} · {escape(str(variant.get('model') or evaluation.get('model') or '已配置模型'))}</p>"
                f"<h4>助手回答</h4><pre>{escape(response)}</pre><ul>{checks}</ul></article>"
            )
        turns.append(
            f"<section><h2>第 {index + 1} 轮 · {escape(source['id'])}</h2><h3>用户消息</h3><pre>{escape(source['user'])}</pre>"
            f"<div class='comparison'>{''.join(cards)}</div></section>"
        )
    title = evaluation.get("scenario", {}).get("title", "多轮对话场景")
    return (
        "<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width'>"
        "<title>Prompt Arena 多轮对话评测结果</title><style>body{font:16px/1.5 system-ui;max-width:1200px;margin:2rem auto;padding:0 1rem;color:#182230}"
        "table{border-collapse:collapse;width:100%}td,th{border:1px solid #ccd3dc;padding:.6rem;text-align:left}"
        "article{border:1px solid #d8dee7;border-radius:8px;padding:1rem;min-width:0}section{margin:2rem 0}"
        "pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#f3f5f8;padding:.8rem;border-radius:6px}"
        ".comparison{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,320px),1fr));gap:1rem}"
        ".pass{color:#087443}.fail{color:#b42318}</style></head><body>"
        f"<h1>{escape(title)}</h1><p>模型：{escape(evaluation.get('model', '已配置模型'))} · {escape(evaluation.get('created_at', ''))}</p>"
        f"<h2>整体结果</h2><table><thead><tr><th>提示词</th><th>通过轮次</th><th>通过检查项</th><th>平均响应时间</th><th>令牌用量</th><th>模型</th></tr></thead><tbody>{leaderboard}</tbody></table>"
        f"{''.join(turns)}</body></html>"
    )


def load_conversation_scenarios(directory: Path) -> list[dict[str, Any]]:
    scenarios = []
    seen = set()
    if not directory.is_dir():
        return scenarios
    for path in sorted(directory.iterdir()):
        if path.is_file() and path.suffix.lower() in {".yaml", ".yml"}:
            scenario = load_scenario(path)
            if scenario["id"] in seen:
                raise ValueError(f"Duplicate conversation scenario id: {scenario['id']}")
            seen.add(scenario["id"])
            scenarios.append(scenario)
    return scenarios


def create_handler(config: dict[str, Any], runner: EvaluationRunner, conversation_runner: ScenarioConversationRunner | None = None):
    conversation_runner = conversation_runner or ScenarioConversationRunner(config, config["storage_path"])
    conversations = LegacyConversationRunner(config, config["storage_path"])
    conversation_reviews = ConversationReviewStore(config["storage_path"])
    review_queue = ReviewQueueStore(config["storage_path"])
    review_notes = ReviewNotesStore(config["storage_path"])
    error_bucket_store = ErrorBucketStore(config["storage_path"])
    blind_judging = BlindJudgingStore(config["storage_path"])
    blind_review = BlindReviewStore(config["storage_path"])
    blind_preference = BlindPreferenceStore(config["storage_path"])
    prompt_revisions = PromptRevisionStore(config["storage_path"])
    prompt_trials = PromptTrialStore(config["storage_path"])
    review_board = ReviewBoardStore(config["storage_path"])
    side_by_side_review = SideBySideReviewStore(config["storage_path"])
    judge_calibration = JudgeCalibrationStore(config["storage_path"])
    answer_variation_store = AnswerVariationStore(config["storage_path"])
    answer_variation_worker = AnswerVariationWorker(answer_variation_store, config["provider"])
    dataset_import_dir = config["storage_path"] / "dataset-import"
    scenarios = load_conversation_scenarios(config["conversation_scenarios_path"])
    scenarios_by_id = {scenario["id"]: scenario for scenario in scenarios}
    model_value_map_lock = threading.Lock()
    experiment_compare_import_lock = threading.Lock()

    def experiment_categories(evaluation: dict[str, Any], variant_name: str | None) -> dict[str, str]:
        variants = evaluation.get("variants", [])
        if not variant_name and len(variants) == 1 and isinstance(variants[0], dict):
            variant_name = variants[0].get("name")
        if not isinstance(variant_name, str) or not variant_name:
            return {}
        assignments = error_bucket_store.get(evaluation["id"]).get("assignments", {})
        return {
            row["case_id"]: assignments[key]
            for row in next((item.get("rows", []) for item in variants
                             if isinstance(item, dict) and item.get("name") == variant_name), [])
            if isinstance(row, dict) and isinstance(row.get("case_id"), str)
            and (key := ErrorBucketStore.assignment_key(row["case_id"], variant_name)) in assignments
        }

    def aggregation_categories(evaluation: dict[str, Any]) -> dict[tuple[str, str], str]:
        assignments = error_bucket_store.get(evaluation["id"]).get("assignments", {})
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
        return categories

    def normalize_imported_evaluation(value: Any) -> dict[str, Any]:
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
        names: set[str] = set()
        rows_by_variant: list[list[dict[str, Any]]] = []
        leaderboard = []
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
            seen_cases: set[str] = set()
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
                if not isinstance(row.get("checks", []), list):
                    raise ValueError(f"样本 {case_id} 的评分项格式无效")
                row.setdefault("checks", [])
                for check in row["checks"]:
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
                passed_cases += int(row["passed"])
            row_count = len(rows)
            variant["case_count"] = row_count
            variant["passed_cases"] = passed_cases
            variant["pass_rate"] = passed_cases / row_count if row_count else 0
            variant.setdefault("model", evaluation["model"])
            variant.setdefault("avg_latency_ms", None)
            for row in rows:
                row.setdefault("latency_ms", None)
            rows_by_variant.append(rows)
            leaderboard.append({
                "name": name,
                "passed_cases": passed_cases,
                "case_count": row_count,
                "pass_rate": variant["pass_rate"],
                "avg_latency_ms": variant.get("avg_latency_ms"),
            })
        evaluation["case_count"] = max((len(rows) for rows in rows_by_variant), default=0)
        evaluation.setdefault("selected_case_ids", list(dict.fromkeys(
            row["case_id"] for rows in rows_by_variant for row in rows
        )))
        evaluation.setdefault("provider", "导入评测")
        evaluation["leaderboard"] = leaderboard
        return evaluation

    def model_value_map_data(evaluation: dict[str, Any]) -> dict[str, Any]:
        saved = evaluation.get("model_value_map")
        prices = saved.get("prices", {}) if isinstance(saved, dict) else {}
        return {
            "evaluation_id": evaluation["id"],
            "prices": prices,
            "candidates": aggregate_evaluation(evaluation, prices),
        }

    def evaluation_case_ids(evaluation: dict[str, Any]) -> list[str]:
        case_ids = []
        seen = set()
        for variant in evaluation.get("variants", []):
            if not isinstance(variant, dict):
                continue
            for row in variant.get("rows", []):
                case_id = row.get("case_id") if isinstance(row, dict) else None
                if isinstance(case_id, str) and case_id not in seen:
                    seen.add(case_id)
                    case_ids.append(case_id)
        return case_ids

    def parse_review_note_path(raw_path: str) -> tuple[str, str | None] | None:
        prefix = "/api/review-notes/evaluations/"
        if not raw_path.startswith(prefix):
            return None
        parts = raw_path.removeprefix(prefix).strip("/").split("/")
        if len(parts) == 1 and parts[0]:
            return unquote(parts[0]), None
        if len(parts) == 3 and parts[0] and parts[1] == "cases" and parts[2]:
            return unquote(parts[0]), unquote(parts[2])
        return "", ""

    def parse_prompt_trial_path(raw_path: str) -> tuple[str, str] | None:
        prefix = "/api/evaluations/"
        suffix = "/prompt-trials"
        if not raw_path.startswith(prefix) or not raw_path.endswith(suffix):
            return None
        parts = raw_path.removeprefix(prefix).removesuffix(suffix).strip("/").split("/cases/")
        if len(parts) != 2 or not parts[0] or not parts[1] or "/" in parts[1]:
            return None
        return unquote(parts[0]), unquote(parts[1])

    def parse_failed_case_rerun_path(raw_path: str) -> tuple[str, str] | None:
        prefix = "/api/evaluations/"
        suffix = "/rerun"
        if not raw_path.startswith(prefix) or not raw_path.endswith(suffix):
            return None
        parts = raw_path.removeprefix(prefix).removesuffix(suffix).strip("/").split("/cases/")
        if len(parts) != 2 or not parts[0] or not parts[1] or "/" in parts[1]:
            return None
        return unquote(parts[0]), unquote(parts[1])

    def side_by_side_summaries(evaluation: dict[str, Any]) -> list[dict[str, Any]]:
        variants = [
            item for item in evaluation.get("variants", [])
            if isinstance(item, dict) and isinstance(item.get("name"), str)
        ]
        summaries = []
        for index, first in enumerate(variants):
            for second in variants[index + 1:]:
                try:
                    review = side_by_side_review.get_review(evaluation, first["name"], second["name"])
                except ValueError:
                    # A pair without shared samples must not hide other pairs' votes.
                    continue
                summaries.append({
                    "variant_a": first["name"], "variant_b": second["name"],
                    "summary": review["summary"],
                })
        return summaries

    def evaluation_with_cost_report(evaluation: dict[str, Any]) -> dict[str, Any]:
        result = dict(evaluation)
        result["side_by_side_reviews"] = side_by_side_summaries(evaluation)
        result["manual_reviews"] = [
            item for item in review_queue.list_for_evaluation(evaluation["id"])
            if item.get("status") == "done"
        ]
        if isinstance(evaluation.get("variants"), list):
            result["cost_report"] = model_value_map_data(evaluation)
        return result

    def error_bucket_data(evaluation: dict[str, Any], category_filter: str | None = None) -> dict[str, Any]:
        evaluation_id = evaluation["id"]
        saved = error_bucket_store.get(evaluation_id)
        assignments = saved["assignments"]
        reviews = {item["case_id"]: item for item in review_board.list_reviews(evaluation_id)}
        preferences = {item["case_id"]: item for item in review_board.list_preferences(evaluation_id)}
        queue_reviews = {item["case_id"]: item for item in review_queue.list_for_evaluation(evaluation_id)}
        category_names = list(dict.fromkeys([*DEFAULT_CATEGORIES, *saved["categories"]]))
        all_items = []
        variants = evaluation.get("variants", [])
        if isinstance(variants, list):
            for variant in variants:
                if not isinstance(variant, dict):
                    continue
                variant_name = variant.get("name")
                rows = variant.get("rows", [])
                if not isinstance(variant_name, str) or not isinstance(rows, list):
                    continue
                for row in rows:
                    if not isinstance(row, dict) or row.get("passed") is not False:
                        continue
                    case_id = row.get("case_id")
                    if not isinstance(case_id, str):
                        continue
                    key = ErrorBucketStore.assignment_key(case_id, variant_name)
                    category = assignments.get(key)
                    checks = row.get("checks")
                    scored_checks = [
                        check for check in checks
                        if isinstance(check, dict) and isinstance(check.get("passed"), bool)
                    ] if isinstance(checks, list) else []
                    score = (
                        round(sum(check["passed"] for check in scored_checks) / len(scored_checks), 4)
                        if scored_checks else None
                    )
                    queue_review = queue_reviews.get(case_id)
                    queue_variant_names = (
                        queue_review.get("variant_names")
                        if isinstance(queue_review, dict) else None
                    )
                    if not isinstance(queue_variant_names, list) or variant_name not in queue_variant_names:
                        queue_review = None
                    all_items.append({
                        "case_id": case_id,
                        "variant_name": variant_name,
                        "model": row.get("model") or variant.get("model") or evaluation.get("model", ""),
                        "score": score,
                        "passed": False,
                        "response": row.get("response", ""),
                        "input": row.get("input"),
                        "expected": row.get("expected"),
                        "checks": row.get("checks", []),
                        "error": row.get("error"),
                        "category": category,
                        "review": reviews.get(case_id),
                        "preference": preferences.get(case_id),
                        "queue_review": ({
                            "status": queue_review.get("status"),
                            "winner": queue_review.get("winner"),
                            "note": queue_review.get("note", ""),
                            "variant_names": queue_review.get("variant_names", []),
                        } if queue_review else None),
                    })

        failure_count = len(all_items)
        category_counts = {name: 0 for name in category_names}
        unclassified_count = 0
        for item in all_items:
            if item["category"] in category_counts:
                category_counts[item["category"]] += 1
            else:
                unclassified_count += 1
        categories = [
            {"name": name, "count": count, "ratio": count / failure_count if failure_count else 0}
            for name, count in category_counts.items()
        ]
        categories.append({
            "name": "未分类",
            "count": unclassified_count,
            "ratio": unclassified_count / failure_count if failure_count else 0,
        })
        assignment_items = [
            {"case_id": item["case_id"], "variant_name": item["variant_name"], "category": item["category"]}
            for item in all_items if item["category"] is not None
        ]
        if category_filter is None:
            items = all_items
        elif category_filter == "未分类":
            items = [item for item in all_items if item["category"] is None]
        else:
            items = [item for item in all_items if item["category"] == category_filter]
        return {
            "evaluation_id": evaluation_id,
            "failure_count": failure_count,
            "denominator": failure_count,
            "categories": categories,
            "category_names": category_names,
            "assignments": assignment_items,
            "items": items,
        }

    def dataset_sampling_cases(
        evaluation: dict[str, Any], evaluation_id: str, variant: dict[str, Any]
    ) -> list[dict[str, Any]]:
        variant_name = variant["name"]
        assignments = error_bucket_store.get(evaluation_id)["assignments"]
        cases = []
        for row in variant.get("rows", []):
            if not isinstance(row, dict):
                continue
            sample = dict(row)
            sample["evaluation_id"] = evaluation_id
            sample["variant"] = variant_name
            case_id = row.get("case_id")
            category = (
                assignments.get(ErrorBucketStore.assignment_key(case_id, variant_name))
                if isinstance(case_id, str) else None
            )
            if category:
                sample["failure_category"] = category
            cases.append(sample)
        return cases

    def review_queue_item_data(item: dict[str, Any]) -> dict[str, Any]:
        """Attach the saved case and selected real answers to a queue record."""
        result = dict(item)
        evaluation = runner.get_evaluation(item["evaluation_id"])
        if evaluation is None:
            result.update({"available": False, "error": "找不到这份评测结果"})
            return result

        variants = evaluation.get("variants", [])
        if not isinstance(variants, list):
            result.update({"available": False, "error": "评测结果中没有可复核的答案版本"})
            return result
        answer_rows = []
        for variant_name in item["variant_names"]:
            variant = next((
                value for value in variants
                if isinstance(value, dict) and value.get("name") == variant_name
            ), None)
            if variant is None:
                result.update({"available": False, "error": "找不到复核所需的答案版本"})
                return result
            rows = variant.get("rows", [])
            row = next((
                value for value in rows
                if isinstance(value, dict) and value.get("case_id") == item["case_id"]
            ), None) if isinstance(rows, list) else None
            if row is None:
                result.update({"available": False, "error": "找不到复核所需的样本回答"})
                return result
            answer_rows.append((variant, row))

        first_row = answer_rows[0][1]
        result.update({
            "available": True,
            "evaluation": {
                "id": evaluation["id"],
                "created_at": evaluation.get("created_at", ""),
                "model": evaluation.get("model", ""),
            },
            "input": first_row.get("input"),
            "expected": first_row.get("expected"),
            "variants": [
                {
                    "name": variant_name,
                    "model": row.get("model") or variant.get("model") or evaluation.get("model", ""),
                    "row": {
                        "input": row.get("input"),
                        "expected": row.get("expected"),
                        "response": row.get("response", ""),
                        "passed": row.get("passed"),
                        "checks": row.get("checks", []),
                        "error": row.get("error"),
                        "latency_ms": row.get("latency_ms"),
                    },
                }
                for variant_name, (variant, row) in zip(item["variant_names"], answer_rows)
            ],
        })
        return result

    def append_manual_reviews(report: str, evaluation: dict[str, Any]) -> str:
        reviews = [
            item for item in review_queue.list_for_evaluation(evaluation["id"])
            if item.get("status") == "done"
        ]
        if not reviews:
            return report
        rows = "".join(
            "<tr>"
            f"<td>{html.escape(item['case_id'])}</td>"
            f"<td>{html.escape('平局' if item['winner'] == 'tie' else item['winner'])}</td>"
            f"<td>{html.escape('、'.join(item['variant_names']))}</td>"
            f"<td><pre>{html.escape(item.get('note', ''))}</pre></td>"
            "</tr>"
            for item in reviews
        )
        section = (
            "<section><h2>人工复核结论</h2><table><thead><tr>"
            "<th>样本</th><th>最终选择</th><th>比较版本</th><th>备注</th>"
            f"</tr></thead><tbody>{rows}</tbody></table></section>"
        )
        return report.replace("</body>", f"{section}</body>")

    def save_model_value_prices(evaluation: dict[str, Any], prices: dict[str, Any]) -> None:
        evaluation["model_value_map"] = {"prices": prices}
        result_path = config["storage_path"] / f"{evaluation['id']}.json"
        pending_path = result_path.with_suffix(".tmp")
        pending_path.write_text(json.dumps(evaluation, ensure_ascii=False, indent=2), encoding="utf-8")
        pending_path.replace(result_path)

    def evaluation_models(evaluation: dict[str, Any]) -> set[str]:
        return {
            variant.get("model") or evaluation.get("model")
            for variant in evaluation.get("variants", [])
            if isinstance(variant, dict) and isinstance(variant.get("model") or evaluation.get("model"), str)
        }

    def sweep_cases(payload: dict[str, Any]) -> tuple[list[dict[str, Any]], str | None]:
        dataset_id = payload.get("dataset_id")
        if dataset_id is None:
            cases = runner.select_cases(payload.get("case_ids"), payload.get("tags"), payload.get("tag_match", "any"))
        else:
            if not isinstance(dataset_id, str) or not dataset_id:
                raise ValueError("Choose a saved repair dataset")
            if payload.get("tags"):
                raise ValueError("Choose cases from the repair dataset")
            cases = load_dataset(config["failure_workbench_path"], dataset_id)["cases"]
            case_ids = payload.get("case_ids")
            if case_ids is not None:
                if not isinstance(case_ids, list) or any(not isinstance(case_id, str) for case_id in case_ids):
                    raise ValueError("case_ids must be a list of case ids")
                wanted = set(case_ids)
                unknown = wanted - {case["id"] for case in cases}
                if unknown:
                    raise ValueError(f"Unknown case ids: {', '.join(sorted(unknown))}")
                cases = [case for case in cases if case["id"] in wanted]
        if not cases:
            raise ValueError("Select at least one case")
        return cases, dataset_id

    def dataset_mapping(payload: dict[str, Any]) -> dict[str, str]:
        mapping = payload.get("mapping")
        if not isinstance(mapping, dict):
            raise TypeError("请提供字段映射")
        selected = dict(mapping)
        if "expected" not in selected and isinstance(selected.get("answer"), str):
            selected["expected"] = selected["answer"]
        return selected

    def load_native_jsonl(content: str) -> list[dict[str, Any]] | None:
        summary = inspect_jsonl(content, preview_limit=0)
        rows = inspect_jsonl(content, preview_limit=summary["row_count"])["preview"]
        native_fields = {"id", "input", "checks"}
        if not any(
            isinstance(row.get("values"), dict) and native_fields.issubset(row["values"])
            for row in rows
        ):
            return None

        source = content.removeprefix("\ufeff")
        if source.lstrip().startswith("["):
            if any(row.get("error") for row in rows):
                raise ValueError("JSON 数组中的每个元素都必须是对象")
            source = "".join(json.dumps(row["values"], ensure_ascii=False) + "\n" for row in rows)
        with tempfile.TemporaryDirectory(prefix="prompt-arena-jsonl-") as directory:
            cases_path = Path(directory) / "cases.jsonl"
            cases_path.write_text(source, encoding="utf-8")
            return load_cases(cases_path)

    def save_import_artifacts(dataset_id: str, cases: list[dict[str, Any]], failures: list[dict[str, Any]],
                              headers: list[str], format: str = "csv") -> str | None:
        dataset_import_dir.mkdir(parents=True, exist_ok=True)
        dataset_path = import_dataset_path(dataset_id)
        if cases:
            pending_path = dataset_path.with_suffix(".tmp")
            pending_path.write_text("".join(json.dumps(case, ensure_ascii=False) + "\n" for case in cases), encoding="utf-8")
            pending_path.replace(dataset_path)
        if not failures:
            return None
        if format == "jsonl":
            failure_path = dataset_import_dir / f"{dataset_id}-failed.jsonl"
            failure_content = export_dataset_import_failures_jsonl(failures)
            download_url = f"/api/dataset-import/failed/{dataset_id}.jsonl"
        else:
            failure_path = dataset_import_dir / f"{dataset_id}-failed.csv"
            failure_content = export_dataset_import_failures(failures, headers)
            download_url = f"/api/dataset-import/failed/{dataset_id}.csv"
        failure_pending_path = failure_path.with_suffix(".tmp")
        failure_pending_path.write_text(failure_content, encoding="utf-8-sig" if format == "csv" else "utf-8")
        failure_pending_path.replace(failure_path)
        return download_url

    def import_dataset_path(dataset_id: str) -> Path:
        """Resolve a UUID-named imported dataset while keeping it inside storage."""
        try:
            normalized_id = str(uuid.UUID(dataset_id))
        except (ValueError, TypeError, AttributeError):
            raise ValueError("导入数据集标识无效") from None
        base = dataset_import_dir.resolve()
        path = (base / f"{normalized_id}.jsonl").resolve()
        if path.parent != base:
            raise ValueError("导入数据集路径无效")
        return path

    def import_dataset_metadata_path(dataset_id: str) -> Path:
        return import_dataset_path(dataset_id).with_suffix(".meta.json")

    def load_import_dataset_metadata(dataset_id: str) -> dict[str, str]:
        normalized_id = str(uuid.UUID(dataset_id))
        metadata_path = import_dataset_metadata_path(normalized_id)
        try:
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            metadata = None
        if not isinstance(metadata, dict) or metadata.get("id") != normalized_id:
            metadata = {}
        name = metadata.get("name")
        if not isinstance(name, str) or not name.strip():
            name = "未命名数据集"
        created_at = metadata.get("created_at")
        if not isinstance(created_at, str):
            created_at = ""
        return {"name": name.strip(), "created_at": created_at}

    def save_import_dataset_metadata(dataset_id: str, name: str, created_at: str) -> None:
        metadata_path = import_dataset_metadata_path(dataset_id)
        metadata = {"id": str(uuid.UUID(dataset_id)), "name": name, "created_at": created_at}
        pending_path = metadata_path.with_suffix(".tmp")
        pending_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
        pending_path.replace(metadata_path)

    def load_import_dataset(dataset_id: str) -> list[dict[str, Any]]:
        path = import_dataset_path(dataset_id)
        if not path.is_file():
            raise FileNotFoundError("找不到导入数据集")
        return load_cases(path)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            print(f"{self.log_date_time_string()} {format % args}")

        def _send(self, status: int, body: bytes, content_type: str = "application/json; charset=utf-8", download: str | None = None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            if download:
                self.send_header("Content-Disposition", f'attachment; filename="{download}"')
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, value: Any) -> None:
            self._send(status, json.dumps(value, ensure_ascii=False).encode("utf-8"))

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = unquote(parsed.path)
            raw_path = parsed.path
            error_bucket_prefix = "/api/error-buckets/evaluations/"
            prompt_trial_route = parse_prompt_trial_path(raw_path)
            if prompt_trial_route is not None:
                evaluation_id, case_id = prompt_trial_route
                evaluation = runner.get_evaluation(evaluation_id)
                if evaluation is None:
                    self._json(404, {"error": "找不到这份评测结果"})
                elif case_id not in evaluation_case_ids(evaluation):
                    self._json(404, {"error": "找不到这份评测结果中的样本"})
                else:
                    try:
                        self._json(200, prompt_trials.get_for_case(evaluation_id, case_id))
                    except ValueError as error:
                        self._json(400, {"error": str(error)})
            elif raw_path.startswith(error_bucket_prefix):
                evaluation_id = unquote(raw_path.removeprefix(error_bucket_prefix).strip("/"))
                evaluation = runner.get_evaluation(evaluation_id)
                if evaluation is None:
                    self._json(404, {"error": "找不到这份评测结果"})
                    return
                query = parse_qs(parsed.query, keep_blank_values=True)
                category_filter = query.get("category", [None])[-1] or None
                try:
                    self._json(200, error_bucket_data(evaluation, category_filter))
                except ValueError as error:
                    self._json(400, {"error": str(error)})
            elif raw_path.startswith("/api/review-notes/evaluations/"):
                route = parse_review_note_path(raw_path)
                if route is None or route == ("", ""):
                    self._json(404, {"error": "找不到审阅备注接口"})
                    return
                evaluation_id, case_id = route
                evaluation = runner.get_evaluation(evaluation_id)
                if evaluation is None:
                    self._json(404, {"error": "找不到这份评测结果"})
                    return
                if case_id is None:
                    query = parse_qs(parsed.query, keep_blank_values=True)
                    has_note_value = query.get("has_note", [None])[-1]
                    if has_note_value in {"true", "1"}:
                        has_note = True
                    elif has_note_value in {"false", "0"}:
                        has_note = False
                    elif has_note_value is None or has_note_value == "":
                        has_note = None
                    else:
                        self._json(400, {"error": "有备注筛选值必须是 true 或 false"})
                        return
                    keyword = query.get("q", [""])[-1]
                    try:
                        items = review_notes.filter_samples(
                            evaluation_id,
                            evaluation_case_ids(evaluation),
                            has_note=has_note,
                            keyword=keyword,
                        )
                    except ValueError as error:
                        self._json(400, {"error": str(error)})
                        return
                    self._json(200, {
                        "evaluation_id": evaluation_id,
                        "items": items,
                        "case_ids": [item["case_id"] for item in items],
                        "total": len(items),
                    })
                elif case_id not in evaluation_case_ids(evaluation):
                    self._json(404, {"error": "找不到这份评测结果中的样本"})
                else:
                    item = review_notes.get(evaluation_id, case_id) or {
                        "evaluation_id": evaluation_id,
                        "case_id": case_id,
                        "note": "",
                        "failure_reason": "",
                        "handling_note": "",
                        "created_at": None,
                        "updated_at": None,
                    }
                    self._json(200, item)
            elif raw_path == "/api/review-queue":
                items = [review_queue_item_data(item) for item in review_queue.list_all()]
                self._json(200, {"items": items})
            elif raw_path.startswith("/api/review-queue/evaluations/"):
                evaluation_id = unquote(raw_path.removeprefix("/api/review-queue/evaluations/").strip("/"))
                if runner.get_evaluation(evaluation_id) is None:
                    self._json(404, {"error": "找不到这份评测结果"})
                else:
                    items = [
                        review_queue_item_data(item)
                        for item in review_queue.list_for_evaluation(evaluation_id)
                    ]
                    self._json(200, {"items": items})
            elif path == "/api/answer-variation/models":
                from .providers import Provider

                provider = config["provider"]
                self._json(200, {"models": [{"id": Provider(provider).model,
                                             "provider": provider.get("type", "openai-compatible")}]})
            elif path == "/api/answer-variation/experiments":
                experiments = answer_variation_store.list()
                self._json(200, [
                    {key: experiment.get(key) for key in (
                        "id", "created_at", "status", "model", "provider", "question", "groups"
                    )}
                    for experiment in experiments
                ])
            elif path.startswith("/api/answer-variation/experiments/"):
                route = path.removeprefix("/api/answer-variation/experiments/")
                suffix = ".csv" if route.endswith(".csv") else ".json" if route.endswith(".json") else ""
                experiment_id = route[:-len(suffix)] if suffix else route
                try:
                    experiment = answer_variation_store.get(experiment_id)
                except ValueError as error:
                    self._json(400, {"error": str(error)})
                    return
                if experiment is None:
                    self._json(404, {"error": "找不到回答变化实验"})
                elif suffix == ".csv":
                    body = export_answer_variation_csv(experiment).encode("utf-8-sig")
                    self._send(200, body, "text/csv; charset=utf-8", f"answer-variation-{experiment_id}.csv")
                elif suffix == ".json":
                    body = export_answer_variation_json(experiment).encode("utf-8")
                    self._send(200, body, "application/json; charset=utf-8", f"answer-variation-{experiment_id}.json")
                else:
                    self._json(200, experiment)
            elif path == "/api/config":
                provider = config["provider"]
                single_turn_count = sum(case.get("case_type") != "multiturn" for case in runner.cases)
                self._json(200, {"model": provider.get("model", ""), "provider": provider.get("type", "openai-compatible"),
                                 "case_count": single_turn_count, "vision_models": resolve_vision_models(provider),
                                 "templates": prompt_revisions.templates_with_default(load_templates(config["templates_path"]))})
            elif path == "/api/dataset-import/config":
                provider = config["provider"]
                self._json(200, {
                    "model": provider.get("model", ""),
                    "templates": prompt_revisions.templates_with_default(load_templates(config["templates_path"])),
                })
            elif path == "/api/dataset-import/datasets":
                datasets = []
                if dataset_import_dir.is_dir():
                    base = dataset_import_dir.resolve()
                    for dataset_path in dataset_import_dir.glob("*.jsonl"):
                        try:
                            dataset_id = str(uuid.UUID(dataset_path.stem))
                            if dataset_path.resolve().parent != base:
                                continue
                            cases = load_cases(dataset_path)
                            metadata = load_import_dataset_metadata(dataset_id)
                            created_at = metadata["created_at"] or datetime.fromtimestamp(
                                dataset_path.stat().st_mtime, timezone.utc
                            ).isoformat()
                        except (ValueError, OSError, TypeError):
                            continue
                        datasets.append({
                            "id": dataset_id,
                            "name": metadata["name"],
                            "imported_count": len(cases),
                            "created_at": created_at,
                        })
                datasets.sort(key=lambda item: item["created_at"], reverse=True)
                self._json(200, datasets)
            elif path.startswith("/api/dataset-import/datasets/") and path.endswith(".jsonl"):
                dataset_id = path.removeprefix("/api/dataset-import/datasets/").removesuffix(".jsonl")
                try:
                    dataset_path = import_dataset_path(dataset_id)
                except ValueError:
                    self._json(404, {"error": "找不到导入数据集"})
                    return
                if not dataset_path.is_file():
                    self._json(404, {"error": "找不到导入数据集"})
                else:
                    self._send(200, dataset_path.read_bytes(), "application/x-ndjson; charset=utf-8",
                               f"dataset-import-{str(uuid.UUID(dataset_id))}.jsonl")
            elif path.startswith("/api/dataset-import/datasets/"):
                dataset_id = path.removeprefix("/api/dataset-import/datasets/").strip("/")
                try:
                    cases = load_import_dataset(dataset_id)
                except (ValueError, FileNotFoundError, OSError):
                    self._json(404, {"error": "找不到导入数据集"})
                else:
                    normalized_id = str(uuid.UUID(dataset_id))
                    metadata = load_import_dataset_metadata(normalized_id)
                    self._json(200, {"id": normalized_id, "name": metadata["name"], "cases": cases})
            elif path.startswith("/api/dataset-import/failed/") and path.endswith((".csv", ".jsonl")):
                extension = ".jsonl" if path.endswith(".jsonl") else ".csv"
                dataset_id = path.removeprefix("/api/dataset-import/failed/").removesuffix(extension)
                try:
                    dataset_id = str(uuid.UUID(dataset_id))
                except ValueError:
                    self._json(404, {"error": "找不到导入失败清单"})
                    return
                failure_path = dataset_import_dir / f"{dataset_id}-failed{extension}"
                if not failure_path.is_file():
                    self._json(404, {"error": "找不到导入失败清单"})
                else:
                    content_type = "application/x-ndjson; charset=utf-8" if extension == ".jsonl" else "text/csv; charset=utf-8"
                    self._send(200, failure_path.read_bytes(), content_type,
                               f"dataset-import-{dataset_id}-failed{extension}")
            elif path == "/api/cases":
                self._json(200, [case for case in runner.cases if case.get("case_type") != "multiturn"])
            elif path == "/api/multiturn-cases":
                self._json(200, list_multiturn_cases(config["cases_path"]))
            elif path == "/api/multiturn-cases/examples":
                self._json(200, load_multiturn_examples())
            elif path == "/api/templates":
                self._json(200, prompt_revisions.templates_with_default(load_templates(config["templates_path"])))
            elif path.startswith("/api/prompt-revisions/"):
                route = path.removeprefix("/api/prompt-revisions/").strip("/").split("/")
                if len(route) == 3 and route[2] == "report.md":
                    evaluation_id, revision_id = route[:2]
                    try:
                        report = prompt_revisions.report(evaluation_id, revision_id)
                        self._send(200, report.encode("utf-8"), "text/markdown; charset=utf-8",
                                   f"prompt-revision-{revision_id}.md")
                    except ValueError as error:
                        self._json(404, {"error": str(error)})
                elif len(route) == 1:
                    evaluation_id = route[0]
                    if runner.get_evaluation(evaluation_id) is None:
                        self._json(404, {"error": "找不到这份评测结果"})
                    else:
                        self._json(200, prompt_revisions.get_for_evaluation(evaluation_id))
                else:
                    self._json(404, {"error": "找不到提示词改写结果"})
            elif path == "/api/evaluations":
                summaries = runner.list_evaluations()
                for summary in summaries:
                    evaluation = runner.get_evaluation(summary["id"])
                    summary["side_by_side_reviews"] = side_by_side_summaries(evaluation) if evaluation else []
                self._json(200, summaries)
            elif path.startswith("/api/evaluations/") and path.endswith("/failure-clusters"):
                evaluation_id = path[len("/api/evaluations/"):-len("/failure-clusters")].strip("/")
                if not evaluation_id or "/" in evaluation_id:
                    self._json(404, {"error": "找不到这份评测结果"})
                    return
                evaluation = runner.get_evaluation(evaluation_id)
                if evaluation is None:
                    self._json(404, {"error": "找不到这份评测结果"})
                    return
                query = parse_qs(parsed.query, keep_blank_values=True)
                variant_name = query.get("variant_name", [None])[-1] or None
                all_examples = query.get("all_examples", ["false"])[-1].lower() in {"1", "true", "yes"}
                try:
                    result = build_failure_clusters(
                        evaluation, variant_name=variant_name, include_all_examples=all_examples,
                    )
                except ValueError as error:
                    self._json(400, {"error": str(error)})
                else:
                    response = dict(result)
                    response["evaluation_id"] = evaluation_id
                    self._json(200, response)
            elif path.startswith("/api/tagged-summary/evaluations/"):
                route = path.removeprefix("/api/tagged-summary/evaluations/").strip("/")
                is_export = route.endswith("/export.csv")
                evaluation_id = route.removesuffix("/export.csv").strip("/") if is_export else route
                if not evaluation_id or "/" in evaluation_id:
                    self._json(404, {"error": "找不到这份评测结果"})
                    return
                evaluation = runner.get_evaluation(evaluation_id)
                if evaluation is None:
                    self._json(404, {"error": "找不到这份评测结果"})
                    return
                query = parse_qs(parsed.query, keep_blank_values=True)
                baseline_id = query.get("baseline_id", [None])[-1]
                tag = query.get("tag", [None])[-1] or None
                model = query.get("model", [None])[-1] or None
                baseline = runner.get_evaluation(baseline_id) if baseline_id else None
                if baseline_id and baseline is None:
                    self._json(404, {"error": "找不到基线评测"})
                    return
                try:
                    aggregation = build_model_tag_aggregation(
                        evaluation,
                        baseline,
                        tag=tag,
                        model=model,
                        current_ratings={
                            evaluation_id: judge_calibration.list_ratings(evaluation_id),
                        },
                        baseline_ratings=(
                            {baseline_id: judge_calibration.list_ratings(baseline_id)}
                            if baseline_id else {}
                        ),
                        current_categories={evaluation_id: aggregation_categories(evaluation)},
                        baseline_categories=(
                            {baseline_id: aggregation_categories(baseline)}
                            if baseline_id and baseline is not None else {}
                        ),
                    )
                    if is_export:
                        body = export_model_tag_aggregation_csv(aggregation).encode("utf-8-sig")
                        self._send(200, body, "text/csv; charset=utf-8",
                                   f"tagged-summary-{evaluation_id}.csv")
                    else:
                        self._json(200, aggregation)
                except (ValueError, KeyError, TypeError) as error:
                    self._json(400, {"error": str(error)})
            elif path.startswith("/api/experiment-scorecards/evaluations/"):
                evaluation_id = path.removeprefix("/api/experiment-scorecards/evaluations/").strip("/")
                evaluation = runner.get_evaluation(evaluation_id)
                if evaluation is None:
                    self._json(404, {"error": "找不到这份评测结果"})
                    return
                query = parse_qs(parsed.query, keep_blank_values=True)
                variant_name = query.get("variant_name", [None])[-1] or None
                selected_variant = variant_name
                if selected_variant is None:
                    selected_variant = next(
                        (item.get("name") for item in evaluation.get("variants", [])
                         if isinstance(item, dict) and isinstance(item.get("name"), str)),
                        None,
                    )
                try:
                    scorecard = build_scorecard(
                        evaluation,
                        judge_calibration.list_ratings(evaluation_id),
                        variant_name=variant_name,
                        error_categories=experiment_categories(evaluation, selected_variant),
                    )
                    self._json(200, scorecard)
                except ValueError as error:
                    self._json(400, {"error": str(error)})
            elif path == "/api/judge-calibration/evaluations":
                summaries = []
                for evaluation in runner.list_saved_evaluations():
                    variants = evaluation.get("variants", [])
                    if not isinstance(variants, list):
                        continue
                    summaries.append({
                        "id": evaluation.get("id"),
                        "created_at": evaluation.get("created_at", ""),
                        "model": evaluation.get("model", ""),
                        "case_count": evaluation.get("case_count", 0),
                        "variants": [
                            {
                                "name": variant.get("name", ""),
                                "case_count": variant.get("case_count", len(variant.get("rows", []))),
                            }
                            for variant in variants if isinstance(variant, dict)
                        ],
                    })
                self._json(200, {"evaluations": summaries})
            elif path.startswith("/api/judge-calibration/evaluations/"):
                route = path.removeprefix("/api/judge-calibration/evaluations/").strip("/")
                is_export = route.endswith("/export.csv")
                evaluation_id = route.removesuffix("/export.csv") if is_export else route
                evaluation = runner.get_evaluation(evaluation_id)
                if evaluation is None:
                    self._json(404, {"error": "找不到这份评测结果"})
                    return
                query = parse_qs(parsed.query, keep_blank_values=True)
                variant_name = query.get("variant_name", [None])[-1] or None
                filter_by = query.get("filter", ["all"])[-1]
                try:
                    calibration = build_calibration(
                        evaluation,
                        judge_calibration.list_ratings(evaluation_id),
                        variant_name=variant_name,
                        filter_by=filter_by,
                    )
                    if is_export:
                        body = export_judge_calibration_csv(calibration).encode("utf-8-sig")
                        self._send(200, body, "text/csv; charset=utf-8",
                                   f"judge-calibration-{evaluation_id}.csv")
                    else:
                        self._json(200, calibration)
                except ValueError as error:
                    self._json(400, {"error": str(error)})
            elif path == "/api/experiment-compare/evaluations":
                summaries = []
                for evaluation in runner.list_saved_evaluations():
                    variants = evaluation.get("variants", [])
                    if not isinstance(variants, list) or not variants:
                        continue
                    summaries.append({
                        "id": evaluation.get("id"),
                        "created_at": evaluation.get("created_at", ""),
                        "model": evaluation.get("model", ""),
                        "dataset_id": evaluation.get("dataset_id"),
                        "case_count": evaluation.get("case_count", 0),
                        "variants": [
                            {
                                "name": variant.get("name", ""),
                                "model": variant.get("model", evaluation.get("model", "")),
                                "case_count": variant.get("case_count", len(variant.get("rows", []))),
                                "pass_rate": variant.get("pass_rate", 0),
                            }
                            for variant in variants if isinstance(variant, dict)
                        ],
                    })
                self._json(200, summaries)
            elif path in {
                "/api/experiment-compare",
                "/api/experiment-compare/export.csv",
                "/api/experiment-compare/export.md",
                "/api/experiment-compare/new-regressions.jsonl",
                "/api/experiment-compare/export-new-regressions.jsonl",
            }:
                query = parse_qs(parsed.query, keep_blank_values=True)
                baseline_id = query.get("baseline_id", [""])[-1]
                candidate_id = query.get("candidate_id", [""])[-1]
                baseline = runner.get_evaluation(baseline_id)
                candidate = runner.get_evaluation(candidate_id)
                if baseline is None or candidate is None:
                    self._json(404, {"error": "找不到基线或候选评测"})
                    return
                baseline_variant = query.get("baseline_variant", [None])[-1] or None
                candidate_variant = query.get("candidate_variant", [None])[-1] or None
                filter_by = query.get("filter", ["all"])[-1]
                tags = query.get("tags", [])
                tag_match = query.get("tag_match", ["any"])[-1]
                try:
                    comparison = build_experiment_comparison(
                        baseline,
                        candidate,
                        baseline_variant,
                        candidate_variant,
                        baseline_categories=experiment_categories(baseline, baseline_variant),
                        candidate_categories=experiment_categories(candidate, candidate_variant),
                        baseline_ratings=judge_calibration.list_ratings(baseline_id),
                        candidate_ratings=judge_calibration.list_ratings(candidate_id),
                    )
                    if path.endswith(".jsonl"):
                        body = export_experiment_new_regressions_jsonl(
                            comparison, baseline, candidate,
                        ).encode("utf-8")
                        self._send(
                            200, body, "application/x-ndjson; charset=utf-8",
                            f"experiment-new-regressions-{baseline_id}-{candidate_id}.jsonl",
                        )
                    elif path.endswith(".csv"):
                        body = export_experiment_comparison_csv(
                            comparison, filter_by, tags, tag_match,
                        ).encode("utf-8-sig")
                        self._send(200, body, "text/csv; charset=utf-8",
                                   f"experiment-differences-{baseline_id}-{candidate_id}.csv")
                    elif path.endswith(".md"):
                        body = export_experiment_comparison_markdown(
                            comparison, filter_by, tags, tag_match,
                        ).encode("utf-8")
                        self._send(200, body, "text/markdown; charset=utf-8",
                                   f"experiment-differences-{baseline_id}-{candidate_id}.md")
                    else:
                        self._json(200, filter_experiment_comparison(
                            comparison, filter_by, tags, tag_match,
                        ))
                except (ValueError, KeyError, TypeError) as error:
                    self._json(400, {"error": str(error)})
            elif path == "/api/regression-review/evaluations":
                summaries = []
                for evaluation in runner.list_saved_evaluations():
                    variants = evaluation.get("variants", [])
                    if not isinstance(variants, list) or not variants:
                        continue
                    summaries.append({
                        "id": evaluation.get("id"),
                        "name": evaluation.get("name") or evaluation.get("model") or evaluation.get("id", ""),
                        "created_at": evaluation.get("created_at", ""),
                        "dataset_id": evaluation.get("dataset_id"),
                        "case_count": evaluation.get("case_count", 0),
                        "variants": [
                            {
                                "name": variant.get("name", ""),
                                "model": variant.get("model", evaluation.get("model", "")),
                            }
                            for variant in variants if isinstance(variant, dict)
                        ],
                    })
                self._json(200, summaries)
            elif path in {"/api/regression-review", "/api/regression-review/export.md"}:
                query = parse_qs(parsed.query, keep_blank_values=True)
                baseline_id = query.get("baseline_id", [""])[-1]
                candidate_id = query.get("candidate_id", [""])[-1]
                if not baseline_id or not candidate_id:
                    self._json(400, {"error": "请提供基线和候选评测编号"})
                    return
                baseline = runner.get_evaluation(baseline_id)
                candidate = runner.get_evaluation(candidate_id)
                if baseline is None or candidate is None:
                    self._json(404, {"error": "找不到基线或候选评测"})
                    return
                baseline_variant = query.get("baseline_variant", [None])[-1] or None
                candidate_variant = query.get("candidate_variant", [None])[-1] or None
                try:
                    review = build_review(baseline, candidate, baseline_variant, candidate_variant)
                    if path.endswith("/export.md"):
                        status_filter = query.get("status", ["退步"])[-1]
                        export_samples = filter_review(review, status_filter)["samples"]
                        saved_notes = {}
                        for sample in export_samples:
                            for side_name in ("baseline", "candidate"):
                                side = sample.get(side_name)
                                if not isinstance(side, dict):
                                    continue
                                evaluation_id = side.get("evaluation_id")
                                case_id = side.get("sample_id")
                                if not isinstance(evaluation_id, str) or not isinstance(case_id, str):
                                    continue
                                note_key = (evaluation_id, case_id)
                                if note_key not in saved_notes:
                                    saved_notes[note_key] = review_notes.get(evaluation_id, case_id)
                        markdown = export_markdown(review, status_filter, saved_notes)
                        filename = f"regression-review-{baseline_id}-{candidate_id}.md"
                        self._send(200, markdown.encode("utf-8"), "text/markdown; charset=utf-8", filename)
                    else:
                        counts = review["summary"]["counts"]
                        status_aliases = {
                            "改进": "improvement",
                            "退步": "regression",
                            "持平": "unchanged",
                            "无法比较": "incomparable",
                        }
                        review["counts"] = {
                            "regressions": counts["退步"],
                            "improvements": counts["改进"],
                            "unchanged": counts["持平"],
                            "incomparable": counts["无法比较"],
                        }
                        review["cases"] = [
                            {
                                **sample,
                                "status": status_aliases[sample["status"]],
                                "is_regression": sample["status"] == "退步",
                            }
                            for sample in review["samples"]
                        ]
                        self._json(200, review)
                except (ValueError, KeyError, TypeError, StopIteration) as error:
                    self._json(400, {"error": str(error) or "请选择有效的提示词版本"})
            elif path == "/api/regression-report/evaluations":
                summaries = []
                for evaluation in runner.list_saved_evaluations():
                    variants = evaluation.get("variants", [])
                    if not isinstance(variants, list) or not variants:
                        continue
                    summaries.append({
                        "id": evaluation.get("id"),
                        "created_at": evaluation.get("created_at", ""),
                        "model": evaluation.get("model", ""),
                        "case_count": evaluation.get("case_count", 0),
                        "variants": [
                            {
                                "name": variant.get("name", ""),
                                "model": variant.get("model", evaluation.get("model", "")),
                                "case_count": variant.get("case_count", len(variant.get("rows", []))),
                                "pass_rate": variant.get("pass_rate", 0),
                            }
                            for variant in variants if isinstance(variant, dict)
                        ],
                    })
                self._json(200, summaries)
            elif path.startswith("/api/regression-report/"):
                route = path.removeprefix("/api/regression-report/").strip("/")
                is_export = route.endswith("/export.csv")
                if is_export:
                    route = route.removesuffix("/export.csv").strip("/")
                evaluation_ids = route.split("/")
                if len(evaluation_ids) != 2 or any(not item for item in evaluation_ids):
                    self._json(404, {"error": "请提供基线和候选评测编号"})
                    return
                baseline = runner.get_evaluation(evaluation_ids[0])
                candidate = runner.get_evaluation(evaluation_ids[1])
                if baseline is None or candidate is None:
                    self._json(404, {"error": "找不到基线或候选评测"})
                    return
                query = parse_qs(parsed.query, keep_blank_values=True)
                baseline_variant = query.get("baseline_variant", [None])[-1] or None
                candidate_variant = query.get("candidate_variant", [None])[-1] or None
                try:
                    report = build_regression_report(baseline, candidate, baseline_variant, candidate_variant)
                    if is_export:
                        regressions_value = query.get("regressions_only", ["false"])[-1]
                        if regressions_value not in {"true", "false"}:
                            raise ValueError("退步样本筛选参数无效")
                        body = render_regression_csv(report, regressions_only=regressions_value == "true").encode("utf-8-sig")
                        filename = f"regression-report-{evaluation_ids[0]}-{evaluation_ids[1]}.csv"
                        self._send(200, body, "text/csv; charset=utf-8", filename)
                    else:
                        self._json(200, report)
                except (ValueError, StopIteration) as error:
                    self._json(400, {"error": str(error) or "请选择有效的提示词版本"})
            elif path.startswith("/api/review-board/evaluations/"):
                route = path.removeprefix("/api/review-board/evaluations/").strip("/")
                is_export = route.endswith("/export.csv")
                evaluation_id = route.removesuffix("/export.csv") if is_export else route
                evaluation = runner.get_evaluation(evaluation_id)
                if evaluation is None:
                    self._json(404, {"error": "找不到这份评测结果"})
                elif is_export:
                    try:
                        body = export_review_board_csv(evaluation, review_board.list_reviews(evaluation_id)).encode("utf-8-sig")
                        self._send(200, body, "text/csv; charset=utf-8",
                                   f"review-board-{evaluation_id}.csv")
                    except ValueError as error:
                        self._json(400, {"error": str(error)})
                else:
                    try:
                        reviews = review_board.list_reviews(evaluation_id)
                        preferences = review_board.list_preferences(evaluation_id)
                        preference_summary = review_board.preference_summary(evaluation_id)
                    except ValueError as error:
                        self._json(400, {"error": str(error)})
                    else:
                        self._json(200, {
                            "evaluation": evaluation,
                            "reviews": reviews,
                            "preferences": preferences,
                            "preference_summary": preference_summary,
                        })
            elif path == "/api/prompt-sweeps":
                summaries = []
                for evaluation in runner.list_saved_evaluations():
                    if "prompt_sweep" not in evaluation:
                        continue
                    summaries.append({key: evaluation.get(key) for key in (
                        "id", "created_at", "model", "provider", "case_count", "leaderboard", "prompt_sweep"
                    )})
                self._json(200, summaries)
            elif path.startswith("/api/prompt-sweeps/"):
                evaluation_id = path.removeprefix("/api/prompt-sweeps/").strip("/")
                evaluation = runner.get_evaluation(evaluation_id)
                if evaluation is None or "prompt_sweep" not in evaluation:
                    self._json(404, {"error": "Prompt sweep not found"})
                else:
                    self._json(200, evaluation)
            elif path == "/api/budget-picker":
                cases = [case for case in runner.cases if case.get("case_type") != "multiturn"]
                self._json(200, {"cases": cases, "evaluations": runner.list_saved_evaluations()})
            elif path == "/api/failure-workbench/datasets":
                datasets = list_datasets(config["failure_workbench_path"])
                for dataset in datasets:
                    try:
                        saved = load_dataset(config["failure_workbench_path"], dataset["id"])
                    except ValueError:
                        dataset["processed_sources"] = []
                        continue
                    dataset["processed_sources"] = saved["processed_sources"]
                self._json(200, datasets)
            elif path.startswith("/api/failure-workbench/datasets/"):
                dataset_route = path.removeprefix("/api/failure-workbench/datasets/")
                try:
                    if dataset_route.endswith(".jsonl"):
                        dataset_id = dataset_route.removesuffix(".jsonl")
                        dataset = load_dataset(config["failure_workbench_path"], dataset_id)
                        body = "".join(json.dumps(case, ensure_ascii=False) + "\n" for case in dataset["cases"])
                        self._send(200, body.encode("utf-8"), "application/x-ndjson; charset=utf-8",
                                   f"{dataset_id}.jsonl")
                    else:
                        self._json(200, load_dataset(config["failure_workbench_path"], dataset_route))
                except ValueError as error:
                    self._json(404, {"error": str(error)})
            elif path == "/api/conversation-scenarios":
                self._json(200, scenarios)
            elif path == "/api/conversation-runs":
                self._json(200, conversations.list_runs())
            elif path.startswith("/api/conversation-runs/"):
                route = path.removeprefix("/api/conversation-runs/")
                is_export = route.endswith("/export.json")
                run_id = route.removesuffix("/export.json") if is_export else route
                result = conversations.get_run(run_id)
                if result:
                    result["manual_reviews"] = conversation_reviews.get(run_id)
                    if is_export:
                        self._send(200, json.dumps(result, ensure_ascii=False, indent=2).encode("utf-8"),
                                   "application/json; charset=utf-8", f"conversation-run-{run_id}.json")
                    else:
                        self._json(200, result)
                else:
                    self._json(404, {"error": "找不到这份多轮评测"})
            elif path == "/api/conversations":
                self._json(200, conversation_runner.list_conversations())
            elif path == "/api/blind-preference/evaluations":
                self._json(200, {
                    "evaluations": list_evaluation_sources(runner.list_saved_evaluations()),
                })
            elif path == "/api/blind-preference/sessions":
                self._json(200, {"sessions": blind_preference.list_sessions()})
            elif path.startswith("/api/blind-preference/sessions/"):
                session_id = path.removeprefix("/api/blind-preference/sessions/").strip("/")
                session = blind_preference.get(session_id)
                if session is None:
                    self._json(404, {"error": "找不到盲评会话"})
                else:
                    self._json(200, session)
            elif path == "/api/blind-review/example":
                example_path = Path.cwd() / "examples" / "blind_review" / "pairs.json"
                if not example_path.is_file():
                    example_path = Path(__file__).resolve().parents[2] / "examples" / "blind_review" / "pairs.json"
                if example_path.is_file():
                    self._send(200, example_path.read_bytes(), "application/json; charset=utf-8")
                else:
                    self._json(404, {"error": "找不到内置盲评示例"})
            elif path == "/api/blind-review/evaluations":
                # The blind-review page only needs run metadata. Keep model names and
                # leaderboard details on the server until the reviewer reveals results.
                self._json(200, [
                    {key: evaluation[key] for key in ("id", "created_at", "case_count")}
                    for evaluation in runner.list_evaluations()
                ])
            elif path == "/api/blind-review/sessions":
                self._json(200, blind_review.list_sessions())
            elif path.startswith("/api/blind-review/sessions/"):
                route = path.removeprefix("/api/blind-review/sessions/")
                if route.endswith("/export.csv"):
                    session_id = route.removesuffix("/export.csv").strip("/")
                    try:
                        body = blind_review.export_csv(session_id).encode("utf-8-sig")
                        self._send(200, body, "text/csv; charset=utf-8", f"blind-review-{session_id}.csv")
                    except ValueError as error:
                        self._json(400, {"error": str(error)})
                elif route.endswith("/report.html"):
                    session_id = route.removesuffix("/report.html").strip("/")
                    session = blind_review.get(session_id)
                    if session is None:
                        self._json(404, {"error": "找不到盲评会话"})
                    else:
                        try:
                            body = render_report(session).encode("utf-8")
                            self._send(200, body, "text/html; charset=utf-8", f"blind-review-{session_id}.html")
                        except ValueError as error:
                            self._json(400, {"error": str(error)})
                else:
                    session = blind_review.get(route.strip("/"))
                    self._json(200, session) if session else self._json(404, {"error": "找不到盲评会话"})
            elif path.startswith("/api/conversations/") and path.endswith("/report.html"):
                conversation_id = path[len("/api/conversations/"):-len("/report.html")].strip("/")
                evaluation = conversation_runner.get_conversation(conversation_id)
                if evaluation is None:
                    self._json(404, {"error": "Conversation result not found"})
                else:
                    self._send(200, export_conversation_report(evaluation).encode("utf-8"), "text/html; charset=utf-8",
                               f"prompt-arena-conversation-{conversation_id}.html")
            elif path.startswith("/api/conversations/"):
                evaluation = conversation_runner.get_conversation(path.rsplit("/", 1)[-1])
                self._json(200, evaluation) if evaluation else self._json(404, {"error": "Conversation result not found"})
            elif path.startswith("/api/blind-judging/") and path.endswith("/votes.json"):
                session_id = path[len("/api/blind-judging/"):-len("/votes.json")].strip("/")
                try:
                    votes = blind_judging.export_votes(session_id)
                    self._send(200, json.dumps(votes, ensure_ascii=False, indent=2).encode("utf-8"),
                               "application/json; charset=utf-8", f"blind-judging-{session_id}-votes.json")
                except ValueError as error:
                    self._json(404, {"error": str(error)})
            elif path.startswith("/api/blind-judging/") and path.endswith("/report.html"):
                session_id = path[len("/api/blind-judging/"):-len("/report.html")].strip("/")
                session = blind_judging.get(session_id)
                if session is None:
                    self._json(404, {"error": "Judging session not found"})
                else:
                    try:
                        report = render_blind_report(session)
                        self._send(200, report.encode("utf-8"), "text/html; charset=utf-8",
                                   f"blind-judging-{session_id}-report.html")
                    except ValueError as error:
                        self._json(400, {"error": str(error)})
            elif path.startswith("/api/evaluations/") and path.endswith("/blind-judging"):
                evaluation_id = path[len("/api/evaluations/"):-len("/blind-judging")].strip("/")
                evaluation = runner.get_evaluation(evaluation_id)
                if evaluation is None:
                    self._json(404, {"error": "Evaluation not found"})
                else:
                    session = blind_judging.get_for_evaluation(evaluation_id)
                    variants = evaluation.get("variants", [])
                    variant_count = len(variants) if isinstance(variants, list) else 0
                    rows_by_variant = [
                        {row.get("case_id"): row for row in variant.get("rows", [])
                         if isinstance(row, dict) and isinstance(row.get("case_id"), str)
                         and not row.get("error") and isinstance(row.get("response"), str)}
                        for variant in variants if isinstance(variant, dict)
                    ] if isinstance(variants, list) else []
                    case_ids = set().union(*(rows.keys() for rows in rows_by_variant)) if rows_by_variant else set()
                    has_pair = any(sum(case_id in rows for rows in rows_by_variant) >= 2 for case_id in case_ids)
                    self._json(200, {"available": bool(session or (variant_count >= 2 and has_pair)), "session": session})
            elif path.startswith("/api/evaluations/") and path.endswith("/model-value-map.csv"):
                evaluation_id = path[len("/api/evaluations/"):-len("/model-value-map.csv")].strip("/")
                evaluation = runner.get_evaluation(evaluation_id)
                if evaluation is None:
                    self._json(404, {"error": "找不到这份评测结果"})
                else:
                    data = model_value_map_data(evaluation)
                    query = parse_qs(parsed.query, keep_blank_values=True)
                    try:
                        thresholds = {
                            key: float(query[key][-1]) if key in query else None
                            for key in ("min_score", "max_latency_ms", "max_cost")
                        }
                        exclude_values = query.get("exclude_failures", ["true"])
                        if exclude_values[-1] not in {"true", "false"}:
                            raise ValueError("exclude_failures must be true or false")
                        exclude_failures = exclude_values[-1] == "true"
                        candidates = filter_candidates(
                            data["candidates"], **thresholds, exclude_failures=exclude_failures,
                        )
                    except ValueError:
                        self._json(400, {"error": "CSV 筛选条件无效，请检查最低得分、最高耗时、预算上限和失败回答排除选项"})
                    else:
                        body = export_csv(candidates, exclude_failures=exclude_failures).encode("utf-8-sig")
                        self._send(200, body, "text/csv; charset=utf-8",
                                   f"model-value-map-{evaluation_id}.csv")
            elif path.startswith("/api/evaluations/") and path.endswith("/model-value-map"):
                evaluation_id = path[len("/api/evaluations/"):-len("/model-value-map")].strip("/")
                evaluation = runner.get_evaluation(evaluation_id)
                if evaluation is None:
                    self._json(404, {"error": "找不到这份评测结果"})
                else:
                    self._json(200, model_value_map_data(evaluation))
            elif path.startswith("/api/side-by-side-review/"):
                evaluation_id = path.removeprefix("/api/side-by-side-review/").strip("/")
                evaluation = runner.get_evaluation(evaluation_id)
                if evaluation is None:
                    self._json(404, {"error": "找不到这份评测结果"})
                else:
                    query = parse_qs(parsed.query, keep_blank_values=True)
                    variant_a = query.get("variant_a", [None])[-1] or None
                    variant_b = query.get("variant_b", [None])[-1] or None
                    try:
                        self._json(200, side_by_side_review.get_review(evaluation, variant_a, variant_b))
                    except ValueError as error:
                        self._json(400, {"error": str(error)})
            elif path.startswith("/api/evaluations/") and path.endswith("/prompt-comparison"):
                evaluation_id = path.removeprefix("/api/evaluations/").removesuffix("/prompt-comparison")
                evaluation = runner.get_evaluation(evaluation_id)
                if evaluation is None:
                    self._json(404, {"error": "找不到这份评测结果"})
                    return
                query = parse_qs(parsed.query, keep_blank_values=True)
                try:
                    comparison = build_prompt_comparison(
                        evaluation, query.get("baseline", [None])[-1], query.get("candidate", [None])[-1],
                    )
                except ValueError as error:
                    self._json(400, {"error": str(error)})
                else:
                    self._json(200, comparison)
            elif path.startswith("/api/evaluations/") and path.endswith("/low-score-cases.jsonl"):
                evaluation_id = path[len("/api/evaluations/"):-len("/low-score-cases.jsonl")].strip("/")
                evaluation = runner.get_evaluation(evaluation_id)
                if evaluation is None:
                    self._json(404, {"error": "找不到这份评测结果"})
                    return
                query = parse_qs(parsed.query, keep_blank_values=True)
                threshold_values = query.get("threshold")
                variant_values = query.get("variant")
                if threshold_values is None or not threshold_values[-1].strip():
                    self._json(400, {"error": "threshold 必须是 0 到 100 之间的有效数字"})
                    return
                variant_name = variant_values[-1] if variant_values is not None else None
                if variant_name == "":
                    self._json(400, {"error": "variant 不能为空"})
                    return
                try:
                    threshold = float(threshold_values[-1])
                    cases = select_low_score_cases(evaluation, threshold, variant_name)
                    body = export_low_score_cases_jsonl(cases).encode("utf-8")
                except ValueError as error:
                    self._json(400, {"error": str(error)})
                else:
                    if not body:
                        self.send_response(204)
                        self.send_header("X-Content-Type-Options", "nosniff")
                        self.end_headers()
                    else:
                        self._send(
                            200, body, "application/x-ndjson; charset=utf-8",
                            f"prompt-arena-{evaluation_id}-low-score-cases-le-{threshold:g}.jsonl",
                        )
            elif path.startswith("/api/evaluations/") and path.endswith("/failed-cases.jsonl"):
                evaluation_id = path[len("/api/evaluations/"):-len("/failed-cases.jsonl")].strip("/")
                evaluation = runner.get_evaluation(evaluation_id)
                if evaluation is None:
                    self._json(404, {"error": "找不到这份评测结果"})
                    return
                query = parse_qs(parsed.query, keep_blank_values=True)
                failure_mode_values = query.get("failure_mode")
                include_errors_values = query.get("include_errors")
                variant_values = query.get("variant")
                variant_name = variant_values[-1] if variant_values is not None else None
                if failure_mode_values is not None and include_errors_values is not None:
                    self._json(400, {"error": "failure_mode 不能与 include_errors 同时使用"})
                    return
                if failure_mode_values is not None:
                    failure_mode = failure_mode_values[-1]
                elif include_errors_values is not None:
                    include_errors_value = include_errors_values[-1]
                    if include_errors_value not in {"0", "1"}:
                        self._json(400, {"error": "include_errors 只能是 0 或 1"})
                        return
                    failure_mode = "all" if include_errors_value == "1" else "scoring_failures"
                else:
                    failure_mode = "scoring_failures"
                if failure_mode not in {"scoring_failures", "execution_errors", "all"}:
                    self._json(400, {"error": "failure_mode 只能是 scoring_failures、execution_errors 或 all"})
                    return
                if variant_name == "":
                    self._json(400, {"error": "variant 不能为空"})
                    return
                try:
                    body = export_failed_cases_jsonl(
                        evaluation, variant_name, failure_mode=failure_mode,
                    ).encode("utf-8")
                except ValueError as error:
                    self._json(400, {"error": str(error)})
                else:
                    if not body:
                        self.send_response(204)
                        self.send_header("X-Content-Type-Options", "nosniff")
                        self.end_headers()
                    else:
                        self._send(
                            200, body, "application/x-ndjson; charset=utf-8",
                            f"prompt-arena-{evaluation_id}-failed-cases.jsonl",
                        )
            elif path.startswith("/api/evaluations/") and path.endswith("/report.html"):
                evaluation_id = path[len("/api/evaluations/"):-len("/report.html")].strip("/")
                evaluation = runner.get_evaluation(evaluation_id)
                if evaluation is None:
                    self._json(404, {"error": "找不到这份评测结果"})
                else:
                    query = parse_qs(parsed.query)
                    variants = query.get("variant")
                    try:
                        report = render_shareable_report(evaluation_with_cost_report(evaluation), variants)
                        report = append_manual_reviews(report, evaluation)
                    except ValueError as error:
                        self._json(400, {"error": str(error)})
                    else:
                        download = query.get("download", ["0"])[-1] == "1"
                        filename = f"prompt-arena-{evaluation_id}-report.html" if download else None
                        self._send(200, report.encode("utf-8"), "text/html; charset=utf-8", filename)
            elif path.startswith("/api/evaluations/") and path.endswith(("/export.jsonl", "/export.csv")):
                extension = ".jsonl" if path.endswith("/export.jsonl") else ".csv"
                evaluation_id = path[len("/api/evaluations/"):-len(f"/export{extension}")].strip("/")
                evaluation = runner.get_evaluation(evaluation_id)
                if evaluation is None:
                    self._json(404, {"error": "找不到这份评测结果"})
                else:
                    query = parse_qs(parsed.query, keep_blank_values=True)
                    try:
                        evaluation = filter_evaluation_by_tags(
                            evaluation, query.get("tags", []), query.get("tag_match", ["any"])[-1],
                        )
                    except ValueError as error:
                        self._json(400, {"error": str(error)})
                    else:
                        if extension == ".jsonl":
                            body = export_evaluation_jsonl(evaluation).encode("utf-8")
                            self._send(200, body, "application/x-ndjson; charset=utf-8",
                                       f"prompt-arena-{evaluation_id}.jsonl")
                        else:
                            body = export_evaluation_csv(evaluation).encode("utf-8-sig")
                            self._send(200, body, "text/csv; charset=utf-8",
                                       f"prompt-arena-{evaluation_id}.csv")
            elif path.startswith("/api/evaluations/"):
                evaluation = runner.get_evaluation(path.rsplit("/", 1)[-1])
                if evaluation:
                    query = parse_qs(parsed.query, keep_blank_values=True)
                    try:
                        evaluation = filter_evaluation_by_tags(
                            evaluation, query.get("tags", []), query.get("tag_match", ["any"])[-1],
                        )
                    except ValueError as error:
                        self._json(400, {"error": str(error)})
                    else:
                        self._json(200, evaluation_with_cost_report(evaluation))
                else:
                    self._json(404, {"error": "Evaluation not found"})
            elif path == "/" or path.startswith("/"):
                asset = path.lstrip("/")
                if path in {"/blind-review", "/blind-review/"}:
                    asset = "blind-review.html"
                elif path in {"/blind-preference", "/blind-preference/"}:
                    asset = "blind-preference.html"
                elif path in {"/side-by-side-review", "/side-by-side-review/", "/side-by-side-review.html"}:
                    asset = "side-by-side-review.html"
                if not asset:
                    asset = "index.html"
                static = Path(__file__).parent / "static"
                target = (static / asset).resolve()
                if static.resolve() not in target.parents and target != static.resolve():
                    self._json(404, {"error": "Not found"})
                elif target.is_file():
                    kind = "text/html; charset=utf-8" if target.suffix == ".html" else "text/plain; charset=utf-8"
                    if target.suffix == ".css":
                        kind = "text/css; charset=utf-8"
                    if target.suffix == ".js":
                        kind = "text/javascript; charset=utf-8"
                    self._send(200, target.read_bytes(), kind)
                else:
                    self._json(404, {"error": "Not found"})
            else:
                self._json(404, {"error": "Not found"})

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            path = unquote(parsed.path)
            raw_path = parsed.path
            failed_case_rerun_route = parse_failed_case_rerun_path(raw_path)
            if failed_case_rerun_route is not None:
                evaluation_id, case_id = failed_case_rerun_route
                evaluation = runner.get_evaluation(evaluation_id)
                if evaluation is None:
                    self._json(404, {"error": "找不到这份评测结果"})
                    return
                try:
                    payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                    if not isinstance(payload, dict):
                        raise ValueError("重跑请求必须是 JSON 对象")
                    variant_name = payload.get("variant_name")
                    if not isinstance(variant_name, str) or not variant_name.strip():
                        raise ValueError("请选择原评测中的提示词版本")
                    source = next(
                        (item for item in evaluation.get("variants", [])
                         if isinstance(item, dict) and item.get("name") == variant_name),
                        None,
                    )
                    if source is None:
                        raise ValueError("找不到原提示词版本")
                    source_row = next(
                        (row for row in source.get("rows", [])
                         if isinstance(row, dict) and row.get("case_id") == case_id),
                        None,
                    )
                    if source_row is None:
                        self._json(404, {"error": "原评测中找不到这道样例"})
                        return
                    if source_row.get("passed") is not False:
                        raise ValueError("只能重新评测未通过的样例")
                    case = source_row.get("case")
                    if not isinstance(case, dict) or case.get("id") != case_id:
                        raise ValueError("原评测未保存完整样例快照，无法安全重跑")
                    if not isinstance(source.get("template"), str) or not source["template"].strip():
                        raise ValueError("原评测未保存提示词模板，无法安全重跑")
                    if case.get("case_type") == "multiturn":
                        raise ValueError("多轮对话样例必须在多轮评测工作区重跑")
                    prompt = payload.get("prompt", source["template"])
                    if not isinstance(prompt, str) or not prompt.strip():
                        raise ValueError("新提示词不能为空")

                    evaluation_settings = evaluation.get("generation_settings")
                    if not isinstance(evaluation_settings, dict):
                        evaluation_settings = {}
                    source_settings = source.get("generation_settings")
                    if not isinstance(source_settings, dict):
                        source_settings = {}
                    provider_settings = {
                        key: value
                        for key, value in {
                            "type": source_settings.get("provider", evaluation.get("provider")),
                            "model": source_settings.get("model", source.get("model", evaluation.get("model"))),
                            "temperature": source_settings.get(
                                "temperature",
                                evaluation_settings.get("temperature", evaluation.get("temperature", 0)),
                            ),
                        }.items()
                        if value is not None
                    }
                    result = runner.run(
                        [{"name": source["name"], "template": prompt}],
                        case_snapshots=[case],
                        provider_settings=provider_settings,
                        rerun_source={
                            "evaluation_id": evaluation_id,
                            "variant_name": source["name"],
                            "case_id": case_id,
                        },
                    )
                    result["side_by_side_reviews"] = side_by_side_summaries(result)
                    self._json(201, result)
                except json.JSONDecodeError:
                    self._json(400, {"error": "JSON 格式有误，请检查请求内容"})
                except (ValueError, KeyError, TypeError) as error:
                    self._json(400, {"error": str(error)})
                except OSError:
                    self._json(500, {"error": "单样例重跑结果保存失败，请重试"})
                return
            prompt_trial_route = parse_prompt_trial_path(raw_path)
            if prompt_trial_route is not None:
                evaluation_id, case_id = prompt_trial_route
                evaluation = runner.get_evaluation(evaluation_id)
                if evaluation is None:
                    self._json(404, {"error": "找不到这份评测结果"})
                    return
                if case_id not in evaluation_case_ids(evaluation):
                    self._json(404, {"error": "找不到这份评测结果中的样本"})
                    return
                try:
                    payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                    if not isinstance(payload, dict):
                        raise ValueError("试跑请求必须是 JSON 对象")
                    trial = prompt_trials.create(
                        runner,
                        evaluation,
                        case_id,
                        payload.get("variant_name"),
                        payload.get("prompt"),
                    )
                    self._json(201, trial)
                except json.JSONDecodeError:
                    self._json(400, {"error": "JSON 格式有误，请检查请求内容"})
                except (ValueError, KeyError, TypeError) as error:
                    self._json(400, {"error": str(error)})
                except RuntimeError as error:
                    self._json(502, {"error": str(error)})
                except OSError:
                    self._json(500, {"error": "提示词试跑结果保存失败，请重试"})
                return
            if path == "/api/blind-preference/sessions":
                try:
                    payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                    if not isinstance(payload, dict):
                        raise ValueError("盲评请求必须是 JSON 对象")
                    source_values = (
                        payload.get("left_evaluation_id"),
                        payload.get("left_variant_name"),
                        payload.get("right_evaluation_id"),
                        payload.get("right_variant_name"),
                    )
                    if not all(isinstance(value, str) and value.strip() for value in source_values):
                        raise ValueError("请选择两组实验结果及对应的提示词版本")
                    left_evaluation_id, left_variant_name, right_evaluation_id, right_variant_name = source_values
                    if left_evaluation_id == right_evaluation_id and left_variant_name == right_variant_name:
                        raise ValueError("请选择两个不同的回答来源")
                    evaluation_a = runner.get_evaluation(left_evaluation_id)
                    evaluation_b = runner.get_evaluation(right_evaluation_id)
                    if evaluation_a is None or evaluation_b is None:
                        self._json(404, {"error": "找不到所选实验结果"})
                        return
                    session = blind_preference.create_from_evaluations(
                        evaluation_a,
                        evaluation_b,
                        left_variant_name,
                        right_variant_name,
                    )
                    self._json(201, session)
                except json.JSONDecodeError:
                    self._json(400, {"error": "JSON 格式有误，请检查请求内容"})
                except (ValueError, KeyError, TypeError) as error:
                    self._json(400, {"error": str(error)})
                except OSError:
                    self._json(500, {"error": "盲评会话保存失败，请重试"})
                return
            if path.startswith("/api/blind-preference/sessions/") and path.endswith("/votes"):
                session_id = path.removeprefix("/api/blind-preference/sessions/").removesuffix("/votes").strip("/")
                try:
                    payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                    if not isinstance(payload, dict):
                        raise ValueError("选择内容必须是 JSON 对象")
                    self._json(200, blind_preference.vote(
                        session_id,
                        payload.get("question_id"),
                        payload.get("choice"),
                    ))
                except json.JSONDecodeError:
                    self._json(400, {"error": "JSON 格式有误，请检查请求内容"})
                except (ValueError, KeyError, TypeError) as error:
                    self._json(400, {"error": str(error)})
                except OSError:
                    self._json(500, {"error": "盲评选择保存失败，请重试"})
                return
            if path.startswith("/api/blind-preference/sessions/") and path.endswith("/reveal"):
                session_id = path.removeprefix("/api/blind-preference/sessions/").removesuffix("/reveal").strip("/")
                try:
                    self._json(200, blind_preference.reveal(session_id))
                except ValueError as error:
                    self._json(400, {"error": str(error)})
                except OSError:
                    self._json(500, {"error": "盲评结果读取失败，请重试"})
                return
            if path == "/api/experiment-compare/import":
                try:
                    payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                    if not isinstance(payload, dict):
                        raise ValueError("导入内容必须是 JSON 对象")
                    evaluation = normalize_imported_evaluation(payload.get("evaluation", payload))
                    evaluation_id = evaluation["id"]
                    evaluation_path = runner.storage_dir / f"{evaluation_id}.json"
                    content = json.dumps(evaluation, ensure_ascii=False, indent=2)
                    with experiment_compare_import_lock:
                        if evaluation_path.exists():
                            try:
                                existing = normalize_imported_evaluation(
                                    json.loads(evaluation_path.read_text(encoding="utf-8"))
                                )
                            except (OSError, ValueError, TypeError, json.JSONDecodeError):
                                existing = None
                            if existing is None or not json_values_equal(existing, evaluation):
                                self._json(409, {"error": "该评测编号已存在，但内容不同"})
                                return
                            reused = True
                        else:
                            pending_path = evaluation_path.with_suffix(".tmp")
                            pending_path.write_text(content, encoding="utf-8")
                            pending_path.replace(evaluation_path)
                            reused = False
                    self._json(200 if reused else 201, {
                        "id": evaluation_id,
                        "reused": reused,
                        "created_at": evaluation.get("created_at", ""),
                        "dataset_id": evaluation.get("dataset_id"),
                        "case_count": evaluation.get("case_count", 0),
                        "variants": [{
                            "name": variant["name"],
                            "model": variant.get("model", evaluation.get("model", "")),
                            "case_count": variant.get("case_count", len(variant.get("rows", []))),
                            "pass_rate": variant.get("pass_rate", 0),
                        } for variant in evaluation["variants"]],
                    })
                except (ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
                    self._json(400, {"error": str(error)})
                except OSError:
                    self._json(500, {"error": "评测结果保存失败，请重试"})
                return
            if path in {"/api/dataset-sampling/preview", "/api/dataset-sampling/datasets"}:
                try:
                    payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                    if not isinstance(payload, dict):
                        raise ValueError("抽样请求必须是 JSON 对象")
                    evaluation_id = payload.get("evaluation_id")
                    variant_name = payload.get("variant_name")
                    if not isinstance(evaluation_id, str) or not evaluation_id.strip():
                        raise ValueError("请选择已保存的评测结果")
                    if not isinstance(variant_name, str) or not variant_name.strip():
                        raise ValueError("请选择提示词版本")
                    filters = payload.get("filters", {})
                    if not isinstance(filters, dict):
                        raise ValueError("筛选条件必须是对象")
                    evaluation = runner.get_evaluation(evaluation_id)
                    if evaluation is None:
                        self._json(404, {"error": "找不到这份评测结果"})
                        return
                    variant = next(
                        (item for item in evaluation.get("variants", [])
                         if isinstance(item, dict) and item.get("name") == variant_name),
                        None,
                    )
                    if variant is None:
                        self._json(404, {"error": "找不到所选提示词版本"})
                        return
                    cases = dataset_sampling_cases(evaluation, evaluation_id, variant)
                    result = preview_sample(
                        cases,
                        filters=filters,
                        count=payload.get("count"),
                        stratify_by=payload.get("stratify_by"),
                    )
                    if path.endswith("/preview"):
                        self._json(200, result)
                        return
                    if not isinstance(payload.get("name"), str):
                        raise ValueError("请输入新数据集名称")
                    sampled_cases = payload.get("sampled_cases")
                    if sampled_cases != result["cases"]:
                        raise ValueError("抽样结果已变化，请重新预览后保存")
                    dataset = save_sampled_dataset(
                        config["failure_workbench_path"], payload["name"], result["cases"]
                    )
                    self._json(201, dataset)
                except json.JSONDecodeError:
                    self._json(400, {"error": "JSON 格式有误，请检查请求内容"})
                except (ValueError, KeyError, TypeError) as error:
                    self._json(400, {"error": str(error)})
                except OSError:
                    self._json(500, {"error": "抽样数据集保存失败，请重试"})
                return
            if path == "/api/side-by-side-review/preferences":
                evaluation_id = None
                try:
                    payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                    if not isinstance(payload, dict):
                        raise ValueError("人工偏好内容必须是 JSON 对象")
                    evaluation_id = payload.get("evaluation_id")
                    variant_a = payload.get("variant_a")
                    variant_b = payload.get("variant_b")
                    case_id = payload.get("case_id")
                    choice = payload.get("choice")
                    if not isinstance(evaluation_id, str) or not evaluation_id.strip():
                        raise ValueError("请指定已保存的评测结果")
                except json.JSONDecodeError:
                    self._json(400, {"error": "JSON 格式有误，请检查请求内容"})
                    return
                except (ValueError, TypeError) as error:
                    self._json(400, {"error": str(error)})
                    return
                evaluation = runner.get_evaluation(evaluation_id)
                if evaluation is None:
                    self._json(404, {"error": "找不到这份评测结果"})
                    return
                try:
                    result = side_by_side_review.save_preference(
                        evaluation, variant_a, variant_b, case_id, choice,
                    )
                    self._json(200, result)
                except (ValueError, KeyError, TypeError) as error:
                    self._json(400, {"error": str(error)})
                except OSError:
                    self._json(500, {"error": "人工偏好保存失败，请重试"})
                return
            review_queue_prefix = "/api/review-queue/evaluations/"
            if raw_path.startswith(review_queue_prefix):
                route = raw_path.removeprefix(review_queue_prefix)
                evaluation_part, separator, encoded_case_id = route.partition("/cases/")
                if not separator or not evaluation_part or not encoded_case_id or "/" in encoded_case_id:
                    self._json(404, {"error": "找不到复核队列接口"})
                    return
                evaluation_id = unquote(evaluation_part)
                case_id = unquote(encoded_case_id)
                if runner.get_evaluation(evaluation_id) is None:
                    self._json(404, {"error": "找不到这份评测结果"})
                    return
                try:
                    payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                    if not isinstance(payload, dict):
                        raise ValueError("复核队列内容必须是 JSON 对象")
                    names = payload.get("variant_names")
                    if (not isinstance(names, list) or len(names) != 2
                            or any(not isinstance(name, str) for name in names)):
                        raise ValueError("请指定两个答案版本")
                    names = [name.strip() for name in names]
                    candidate = review_queue_item_data({
                        "evaluation_id": evaluation_id,
                        "case_id": case_id,
                        "variant_names": names,
                    })
                    if not candidate.get("available"):
                        raise ValueError(candidate.get("error", "找不到要复核的样本"))
                    item = review_queue.add(evaluation_id, case_id, names, payload.get("note", ""))
                    self._json(201, review_queue_item_data(item))
                except json.JSONDecodeError:
                    self._json(400, {"error": "JSON 格式有误，请检查请求内容"})
                except (ValueError, KeyError, TypeError) as error:
                    self._json(400, {"error": str(error)})
                except OSError:
                    self._json(500, {"error": "复核队列保存失败，请重试"})
                return
            calibration_prefix = "/api/judge-calibration/evaluations/"
            if path.startswith(calibration_prefix):
                evaluation_id = path.removeprefix(calibration_prefix).strip("/")
                evaluation = runner.get_evaluation(evaluation_id)
                if evaluation is None:
                    self._json(404, {"error": "找不到这份评测结果"})
                    return
                try:
                    payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                    if not isinstance(payload, dict):
                        raise ValueError("评分内容必须是 JSON 对象")
                    variant_name = payload.get("variant_name")
                    case_id = payload.get("case_id")
                    check_index = payload.get("check_index")
                    variants = evaluation.get("variants", [])
                    variant = next((item for item in variants if isinstance(item, dict)
                                    and item.get("name") == variant_name), None) if isinstance(variants, list) else None
                    if variant is None:
                        raise ValueError("找不到这份评测中的提示词版本")
                    rows = variant.get("rows", [])
                    result = next((item for item in rows if isinstance(item, dict)
                                   and item.get("case_id") == case_id), None) if isinstance(rows, list) else None
                    if result is None:
                        raise ValueError("找不到这份评测中的样本")
                    checks = result.get("checks", [])
                    if (isinstance(check_index, bool) or not isinstance(check_index, int)
                            or not isinstance(checks, list) or check_index < 0 or check_index >= len(checks)
                            or not isinstance(checks[check_index], dict)
                            or not isinstance(checks[check_index].get("passed"), bool)):
                        raise ValueError("找不到这份样本中的评分标准")
                    rating = judge_calibration.save_rating(
                        evaluation_id, variant_name, case_id, check_index,
                        payload.get("human_passed"), payload.get("notes", ""),
                    )
                    self._json(200, rating)
                except json.JSONDecodeError:
                    self._json(400, {"error": "JSON 格式有误，请检查请求内容"})
                except (ValueError, KeyError, TypeError) as error:
                    self._json(400, {"error": str(error)})
                except OSError:
                    self._json(500, {"error": "人工评分保存失败，请重试"})
                return
            if path == "/api/dataset-import/preview":
                try:
                    payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                    if not isinstance(payload, dict):
                        raise TypeError("请求内容必须是 JSON 对象")
                    mapping = payload.get("mapping")
                    json_key = "json_text" if "json_text" in payload else "jsonl_text"
                    if json_key in payload:
                        content = payload.get(json_key)
                        inspected = inspect_jsonl(content)
                        native_cases = load_native_jsonl(content)
                        if native_cases is not None:
                            inspected.update({
                                "valid_count": len(native_cases),
                                "failure_count": 0,
                                "cases": native_cases[:8],
                                "failures": [],
                            })
                        elif mapping is not None:
                            mapped = map_jsonl(content, dataset_mapping(payload))
                            case_rows = [
                                {"id": case["id"], "input": case["input"],
                                 "expected": case["expected"],
                                 "source_row_number": case["source"]["row_number"]}
                                for case in mapped["cases"][:8]
                            ]
                            inspected.update({
                                "valid_count": len(mapped["cases"]),
                                "failure_count": len(mapped["failures"]),
                                "cases": case_rows,
                                "failures": mapped["failures"][:8],
                            })
                    else:
                        content = payload.get("csv_text")
                        inspected = inspect_csv(content)
                        if mapping is not None:
                            mapped = map_csv(content, dataset_mapping(payload))
                            case_rows = [
                                {"id": case["id"], "question": case["input"]["text"],
                                 "expected": case["expected"], "tags": case["tags"],
                                 "row_number": case["source"]["row_number"]}
                                for case in mapped["cases"][:8]
                            ]
                            inspected.update({
                                "valid_count": len(mapped["cases"]),
                                "failure_count": len(mapped["failures"]),
                                "cases": case_rows,
                                "failures": mapped["failures"][:8],
                            })
                    self._json(200, inspected)
                except (ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
                    self._json(400, {"error": str(error)})
                return
            if path == "/api/dataset-import":
                try:
                    payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                    if not isinstance(payload, dict):
                        raise TypeError("请求内容必须是 JSON 对象")
                    name = payload.get("name", "未命名数据集")
                    if not isinstance(name, str):
                        raise TypeError("数据集名称必须是文本")
                    name = name.strip() or "未命名数据集"
                    json_key = "json_text" if "json_text" in payload else "jsonl_text"
                    is_jsonl = json_key in payload
                    content = payload.get(json_key if is_jsonl else "csv_text")
                    native_cases = load_native_jsonl(content) if is_jsonl else None
                    mapped = ({"cases": native_cases, "failures": [],
                               "headers": inspect_jsonl(content)["headers"]}
                              if native_cases is not None else
                              map_jsonl(content, dataset_mapping(payload)) if is_jsonl else
                              map_csv(content, dataset_mapping(payload)))
                    cases, failures = mapped["cases"], mapped["failures"]
                    failed_url_key = "failed_jsonl_url" if is_jsonl else "failed_csv_url"
                    dataset_id = str(uuid.uuid4())
                    created_at = datetime.now(timezone.utc).isoformat()
                    failed_url = save_import_artifacts(dataset_id, cases, failures,
                                                      mapped["headers"], "jsonl" if is_jsonl else "csv")
                    if not cases:
                        result = {
                            "error": "没有可导入的有效样本",
                            "dataset_id": dataset_id,
                            "imported_count": 0,
                            "failed_count": len(failures),
                            "failed_rows": failures,
                        }
                        result[failed_url_key] = failed_url
                        self._json(422, result)
                        return
                    save_import_dataset_metadata(dataset_id, name, created_at)
                    result = {
                        "dataset_id": dataset_id,
                        "name": name,
                        "imported_count": len(cases),
                        "failed_count": len(failures),
                        "failed_rows": failures,
                    }
                    result[failed_url_key] = failed_url
                    self._json(201, result)
                except (ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
                    self._json(400, {"error": str(error)})
                return
            if path == "/api/answer-variation/experiments":
                try:
                    payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                    if not isinstance(payload, dict):
                        raise TypeError("请求内容必须是 JSON 对象")
                    experiment = answer_variation_worker.start(
                        question=payload.get("question"),
                        groups=payload.get("groups"),
                        model=payload.get("model"),
                        phrase=payload.get("phrase", ""),
                    )
                    self._json(201, experiment)
                except (ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
                    self._json(400, {"error": str(error)})
                return
            if path.startswith("/api/answer-variation/experiments/") and path.endswith("/phrase"):
                experiment_id = path.removeprefix("/api/answer-variation/experiments/").removesuffix("/phrase").strip("/")
                try:
                    payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                    if not isinstance(payload, dict):
                        raise TypeError("请求内容必须是 JSON 对象")
                    if answer_variation_store.get(experiment_id) is None:
                        self._json(404, {"error": "找不到回答变化实验"})
                        return
                    experiment = answer_variation_store.set_phrase(experiment_id, payload.get("phrase"))
                    self._json(200, experiment)
                except (ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
                    self._json(400, {"error": str(error)})
                return
            if path == "/api/prompt-revisions":
                try:
                    payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                    if not isinstance(payload, dict):
                        raise TypeError("请求内容必须是 JSON 对象")
                    evaluation_id = payload.get("evaluation_id")
                    if not isinstance(evaluation_id, str) or not evaluation_id:
                        raise ValueError("请选择一份已有评测结果")
                    evaluation = runner.get_evaluation(evaluation_id)
                    if evaluation is None:
                        self._json(404, {"error": "找不到这份评测结果"})
                        return
                    revision = prompt_revisions.create(
                        runner, evaluation, payload.get("name"), payload.get("prompt"),
                        payload.get("case_ids"), payload.get("variant_name"),
                    )
                    self._json(201, revision)
                except (ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
                    self._json(400, {"error": str(error)})
                return
            if path.startswith("/api/prompt-revisions/") and path.endswith("/default"):
                evaluation_id = path.removeprefix("/api/prompt-revisions/").removesuffix("/default").strip("/")
                try:
                    payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                    if not isinstance(payload, dict) or not isinstance(payload.get("revision_id"), str):
                        raise TypeError("请选择一个提示词版本")
                    self._json(200, prompt_revisions.set_default(evaluation_id, payload["revision_id"]))
                except ValueError as error:
                    self._json(400, {"error": str(error)})
                except (KeyError, TypeError, json.JSONDecodeError) as error:
                    self._json(400, {"error": str(error)})
                return
            if path == "/api/blind-review/sessions":
                try:
                    payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                    if not isinstance(payload, dict):
                        raise TypeError("请求内容必须是 JSON 对象")
                    session = blind_review.create(payload.get("title", "盲评会话"), payload.get("pairs"))
                    self._json(201, session)
                except json.JSONDecodeError:
                    self._json(400, {"error": "JSON 格式有误，请检查请求内容"})
                except (ValueError, KeyError, TypeError) as error:
                    self._json(400, {"error": str(error)})
                return
            if path == "/api/blind-review/sessions/from-evaluation":
                try:
                    payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                    evaluation_id = payload.get("evaluation_id") if isinstance(payload, dict) else None
                    if not isinstance(evaluation_id, str) or not evaluation_id:
                        raise ValueError("请选择一份已有评测结果")
                    evaluation = runner.get_evaluation(evaluation_id)
                    if evaluation is None:
                        self._json(404, {"error": "找不到这份评测结果"})
                        return
                    self._json(201, blind_review.create_from_evaluation(evaluation))
                except json.JSONDecodeError:
                    self._json(400, {"error": "JSON 格式有误，请检查请求内容"})
                except (ValueError, KeyError, TypeError) as error:
                    self._json(400, {"error": str(error)})
                return
            if path.startswith("/api/blind-review/sessions/") and path.endswith("/votes"):
                session_id = path[len("/api/blind-review/sessions/"):-len("/votes")].strip("/")
                try:
                    payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                    if not isinstance(payload, dict):
                        raise TypeError("投票内容必须是 JSON 对象")
                    self._json(200, blind_review.vote(session_id, payload.get("question_id"),
                                                     payload.get("choice"), payload.get("comment", "")))
                except json.JSONDecodeError:
                    self._json(400, {"error": "JSON 格式有误，请检查请求内容"})
                except (ValueError, KeyError, TypeError) as error:
                    self._json(400, {"error": str(error)})
                return
            if path.startswith("/api/blind-review/sessions/") and path.endswith("/reveal"):
                session_id = path[len("/api/blind-review/sessions/"):-len("/reveal")].strip("/")
                try:
                    self._json(200, blind_review.reveal(session_id))
                except ValueError as error:
                    self._json(400, {"error": str(error)})
                return
            if path == "/api/conversation-runs":
                try:
                    payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                    self._json(201, conversations.run(payload))
                except (ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
                    self._json(400, {"error": str(error)})
                return
            if path == "/api/multiturn-cases":
                try:
                    payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                    saved = save_multiturn_case(config["cases_path"], payload)
                    runner.cases = load_cases(config["cases_path"])
                    self._json(201, saved)
                except (ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
                    self._json(400, {"error": str(error)})
                return
            if path.startswith("/api/conversation-runs/") and path.endswith("/reviews"):
                run_id = path.removeprefix("/api/conversation-runs/").removesuffix("/reviews").strip("/")
                result = conversations.get_run(run_id)
                if result is None:
                    self._json(404, {"error": "找不到这份多轮评测"})
                    return
                try:
                    payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                    if not isinstance(payload, dict):
                        raise TypeError("人工标记内容必须是 JSON 对象")
                    reviews = conversation_reviews.save(
                        run_id,
                        payload.get("candidate_index"),
                        payload.get("turn_number"),
                        payload.get("status", ""),
                        payload.get("note", ""),
                        result.get("candidate_count", len(result.get("candidates", []))),
                        result.get("turn_count", len(result.get("turns", []))),
                    )
                    self._json(200, {"manual_reviews": reviews})
                except (ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
                    self._json(400, {"error": str(error)})
                return
            if path == "/api/blind-judging":
                try:
                    payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                    evaluation_id = payload.get("evaluation_id") if isinstance(payload, dict) else None
                    if not isinstance(evaluation_id, str) or not evaluation_id:
                        raise ValueError("Choose a saved evaluation")
                    evaluation = runner.get_evaluation(evaluation_id)
                    if evaluation is None:
                        self._json(404, {"error": "Evaluation not found"})
                        return
                    self._json(200, blind_judging.get_or_create(evaluation))
                except (ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
                    self._json(400, {"error": str(error)})
                return
            if path.startswith("/api/blind-judging/") and path.endswith("/votes"):
                session_id = path[len("/api/blind-judging/"):-len("/votes")].strip("/")
                try:
                    payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                    if not isinstance(payload, dict):
                        raise TypeError("Vote must be a JSON object")
                    session = blind_judging.vote(session_id, payload.get("comparison_id"),
                                                 payload.get("criterion"), payload.get("choice"))
                    self._json(200, session)
                except (ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
                    self._json(400, {"error": str(error)})
                return
            if path.startswith("/api/blind-judging/") and path.endswith("/reveal"):
                session_id = path[len("/api/blind-judging/"):-len("/reveal")].strip("/")
                try:
                    self._json(200, blind_judging.reveal(session_id))
                except ValueError as error:
                    self._json(404, {"error": str(error)})
                return
            if path == "/api/cases":
                try:
                    payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                    if not isinstance(payload, dict):
                        raise TypeError("Case must be a JSON object")
                    self._json(201, runner.add_case(payload))
                except (ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
                    self._json(400, {"error": str(error)})
                return
            if path == "/api/cases/from-result":
                try:
                    payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                    if not isinstance(payload, dict):
                        raise TypeError("Request body must be a JSON object")
                    evaluation_id = payload.get("evaluation_id")
                    variant_name = payload.get("variant_name")
                    case_id = payload.get("case_id")
                    if not all(isinstance(value, str) and value for value in (evaluation_id, variant_name, case_id)):
                        raise ValueError("Choose a saved evaluation, prompt variant, and case")
                    evaluation = runner.get_evaluation(evaluation_id)
                    if evaluation is None:
                        self._json(404, {"error": "Evaluation not found"})
                        return
                    variant = next((item for item in evaluation.get("variants", []) if item.get("name") == variant_name), None)
                    row = next((item for item in (variant or {}).get("rows", []) if item.get("case_id") == case_id), None)
                    if row is None:
                        self._json(404, {"error": "Saved answer not found"})
                        return
                    case = clone_result_case(evaluation, evaluation_id, variant_name, row, payload.get("tags"))
                    self._json(201, case)
                except (ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
                    self._json(400, {"error": str(error)})
                return
            if path == "/api/failure-workbench/datasets":
                try:
                    payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                    if not isinstance(payload, dict):
                        raise TypeError("Request body must be a JSON object")
                    evaluation_id = payload.get("evaluation_id")
                    if not isinstance(evaluation_id, str) or not evaluation_id:
                        raise ValueError("Choose a saved evaluation")
                    evaluation = runner.get_evaluation(evaluation_id)
                    if evaluation is None:
                        self._json(404, {"error": "Evaluation not found"})
                        return
                    cases = build_repair_cases(evaluation, payload.get("reviews"))
                    dataset = save_dataset(config["failure_workbench_path"], payload.get("name", "Failure repairs"), cases)
                    self._json(201, load_dataset(config["failure_workbench_path"], dataset["id"]))
                except (ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
                    self._json(400, {"error": str(error)})
                return
            if path == "/api/failure-workbench/case-packs":
                try:
                    payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                    if not isinstance(payload, dict):
                        raise TypeError("Request body must be a JSON object")
                    evaluation_id = payload.get("evaluation_id")
                    if not isinstance(evaluation_id, str) or not evaluation_id:
                        raise ValueError("Choose a saved evaluation")
                    selections = payload.get("selections")
                    if not isinstance(selections, list) or not selections:
                        raise ValueError("Select at least one failure case")
                    evaluation = runner.get_evaluation(evaluation_id)
                    if evaluation is None:
                        self._json(404, {"error": "Evaluation not found"})
                        return
                    cases = build_failure_case_pack(evaluation, selections)
                    dataset = save_dataset(
                        config["failure_workbench_path"], payload.get("name"), cases
                    )
                    saved = load_dataset(config["failure_workbench_path"], dataset["id"])
                    saved["download_url"] = f"/api/failure-workbench/datasets/{dataset['id']}.jsonl"
                    self._json(201, saved)
                except (ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
                    self._json(400, {"error": str(error)})
                return
            if path == "/api/conversations":
                try:
                    payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                    if not isinstance(payload, dict):
                        raise TypeError("Request body must be a JSON object")
                    scenario_id = payload.get("scenario_id")
                    scenario = scenarios_by_id.get(scenario_id) if isinstance(scenario_id, str) else None
                    if scenario is None:
                        raise ValueError("Choose a known conversation scenario")
                    variants = payload.get("variants", [])
                    result = conversation_runner.run(scenario, variants)
                    self._json(201, result)
                except (ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
                    self._json(400, {"error": str(error)})
                return
            if path != "/api/evaluations":
                self._json(404, {"error": "Not found"})
                return
            try:
                payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                if not isinstance(payload, dict):
                    raise TypeError("Request body must be a JSON object")
                variants = payload.get("variants", payload.get("prompt_variants", []))
                dataset_id = payload.get("dataset_id")
                dataset_source = payload.get("dataset_source")
                if dataset_source is None and dataset_id is not None:
                    dataset_source = "failure_workbench"
                if dataset_source is not None:
                    if not isinstance(dataset_source, str) or dataset_source not in {"dataset_import", "failure_workbench"}:
                        raise ValueError("Unknown dataset source")
                    if not isinstance(dataset_id, str) or not dataset_id:
                        raise ValueError("Choose a saved dataset")
                    if payload.get("tags"):
                        raise ValueError("Choose cases from the saved dataset")
                    if dataset_source == "dataset_import":
                        try:
                            cases = load_import_dataset(dataset_id)
                        except FileNotFoundError:
                            self._json(404, {"error": "找不到导入数据集"})
                            return
                    else:
                        dataset = load_dataset(config["failure_workbench_path"], dataset_id)
                        cases = dataset["cases"]
                    case_ids = payload.get("case_ids")
                    if case_ids is not None:
                        if not isinstance(case_ids, list) or any(not isinstance(case_id, str) for case_id in case_ids):
                            raise ValueError("case_ids must be a list of case ids")
                        wanted = set(case_ids)
                        known = {case["id"] for case in cases}
                        unknown = wanted - known
                        if unknown:
                            raise ValueError(f"Unknown case ids: {', '.join(sorted(unknown))}")
                        cases = [case for case in cases if case["id"] in wanted]
                    result = runner.run(variants, case_snapshots=cases, dataset_id=dataset_id)
                else:
                    result = runner.run(variants, payload.get("case_ids"), payload.get("tags"), payload.get("tag_match", "any"))
                result["side_by_side_reviews"] = side_by_side_summaries(result)
                self._json(201, result)
            except (ValueError, KeyError, json.JSONDecodeError) as error:
                self._json(400, {"error": str(error)})

        def do_PUT(self) -> None:
            parsed = urlparse(self.path)
            path = unquote(parsed.path)
            raw_path = parsed.path
            if raw_path.startswith("/api/review-notes/evaluations/"):
                route = parse_review_note_path(raw_path)
                if route is None or route == ("", "") or route[1] is None:
                    self._json(404, {"error": "找不到审阅备注接口"})
                    return
                evaluation_id, case_id = route
                evaluation = runner.get_evaluation(evaluation_id)
                if evaluation is None:
                    self._json(404, {"error": "找不到这份评测结果"})
                    return
                if case_id not in evaluation_case_ids(evaluation):
                    self._json(404, {"error": "找不到这份评测结果中的样本"})
                    return
                try:
                    payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                    if not isinstance(payload, dict):
                        raise ValueError("审阅备注内容必须是 JSON 对象")
                    if "failure_reason" in payload or "handling_note" in payload:
                        item = review_notes.save(
                            evaluation_id,
                            case_id,
                            failure_reason=payload.get("failure_reason"),
                            handling_note=payload.get("handling_note"),
                        )
                    else:
                        item = review_notes.save(evaluation_id, case_id, payload.get("note"))
                    self._json(200, item)
                except json.JSONDecodeError:
                    self._json(400, {"error": "JSON 格式有误，请检查请求内容"})
                except (ValueError, KeyError, TypeError) as error:
                    self._json(400, {"error": str(error)})
                except OSError:
                    self._json(500, {"error": "审阅备注保存失败，请重试"})
                return
            error_bucket_prefix = "/api/error-buckets/evaluations/"
            if raw_path.startswith(error_bucket_prefix):
                route = raw_path.removeprefix(error_bucket_prefix)
                evaluation_part, separator, encoded_case_id = route.partition("/cases/")
                if not separator or not evaluation_part or not encoded_case_id or "/" in encoded_case_id:
                    self._json(404, {"error": "找不到问题分类接口"})
                    return
                evaluation_id = unquote(evaluation_part)
                case_id = unquote(encoded_case_id)
                evaluation = runner.get_evaluation(evaluation_id)
                if evaluation is None:
                    self._json(404, {"error": "找不到这份评测结果"})
                    return
                try:
                    payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                    if not isinstance(payload, dict):
                        raise ValueError("问题分类内容必须是 JSON 对象")
                    variant_name = payload.get("variant_name")
                    variants = evaluation.get("variants", [])
                    variant = next((
                        value for value in variants
                        if isinstance(value, dict) and value.get("name") == variant_name
                    ), None) if isinstance(variants, list) else None
                    rows = variant.get("rows", []) if isinstance(variant, dict) else []
                    row = next((
                        value for value in rows
                        if isinstance(value, dict) and value.get("case_id") == case_id
                    ), None) if isinstance(rows, list) else None
                    if row is None or row.get("passed") is not False:
                        raise ValueError("只能为本次评测中的失败答案添加问题类型")
                    error_bucket_store.assign(
                        evaluation_id, case_id, variant_name, payload.get("category"),
                    )
                    self._json(200, error_bucket_data(evaluation))
                except json.JSONDecodeError:
                    self._json(400, {"error": "JSON 格式有误，请检查请求内容"})
                except (ValueError, KeyError, TypeError) as error:
                    self._json(400, {"error": str(error)})
                except OSError:
                    self._json(500, {"error": "问题类型保存失败，请重试"})
                return
            review_queue_prefix = "/api/review-queue/evaluations/"
            if raw_path.startswith(review_queue_prefix):
                route = raw_path.removeprefix(review_queue_prefix)
                evaluation_part, separator, encoded_case_id = route.partition("/cases/")
                if not separator or not evaluation_part or not encoded_case_id or "/" in encoded_case_id:
                    self._json(404, {"error": "找不到复核队列接口"})
                    return
                evaluation_id = unquote(evaluation_part)
                case_id = unquote(encoded_case_id)
                if runner.get_evaluation(evaluation_id) is None:
                    self._json(404, {"error": "找不到这份评测结果"})
                    return
                try:
                    payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                    if not isinstance(payload, dict):
                        raise ValueError("复核结论必须是 JSON 对象")
                    item = review_queue.complete(
                        evaluation_id, case_id, payload.get("winner"), payload.get("note"),
                    )
                    self._json(200, review_queue_item_data(item))
                except json.JSONDecodeError:
                    self._json(400, {"error": "JSON 格式有误，请检查请求内容"})
                except (ValueError, KeyError, TypeError) as error:
                    self._json(400, {"error": str(error)})
                except OSError:
                    self._json(500, {"error": "复核结论保存失败，请重试"})
                return
            price_suffix = "/model-value-map/prices"
            if path.startswith("/api/evaluations/") and path.endswith(price_suffix):
                evaluation_id = path[len("/api/evaluations/"):-len(price_suffix)].strip("/")
                try:
                    payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                    if not isinstance(payload, dict) or not isinstance(payload.get("prices"), dict):
                        raise ValueError("请提供按模型填写的输入和输出单价")
                    prices = validate_prices(payload["prices"])
                    with model_value_map_lock:
                        evaluation = runner.get_evaluation(evaluation_id)
                        if evaluation is None:
                            self._json(404, {"error": "找不到这份评测结果"})
                            return
                        unknown_models = set(prices) - evaluation_models(evaluation)
                        if unknown_models:
                            raise ValueError("单价只能填写给本次评测中的模型")
                        save_model_value_prices(evaluation, prices)
                    self._json(200, model_value_map_data(evaluation))
                except (ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
                    self._json(400, {"error": str(error)})
                except OSError:
                    self._json(500, {"error": "单价保存失败，请重试"})
                return
            review_prefix = "/api/review-board/evaluations/"
            preference_marker = "/preferences/"
            if path.startswith(review_prefix) and preference_marker in path:
                evaluation_id, case_id = path.removeprefix(review_prefix).split(preference_marker, 1)
                evaluation = runner.get_evaluation(evaluation_id)
                if evaluation is None:
                    self._json(404, {"error": "找不到这份评测结果"})
                    return
                try:
                    payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                    if not isinstance(payload, dict):
                        raise ValueError("人工偏好内容必须是 JSON 对象")
                    variants = evaluation.get("variants", [])
                    if not isinstance(variants, list) or len(variants) < 2:
                        raise ValueError("这份评测至少需要两个提示词版本才能进行并排审阅")
                    case_sets = [
                        {row.get("case_id") for row in variant.get("rows", [])
                         if isinstance(row, dict) and isinstance(row.get("case_id"), str)}
                        for variant in variants[:2] if isinstance(variant, dict)
                    ]
                    known_case_ids = set.intersection(*case_sets) if len(case_sets) == 2 else set()
                    if case_id not in known_case_ids:
                        raise ValueError("找不到这两个提示词版本共有的样本")
                    preference = review_board.save_preference(
                        evaluation_id, case_id, payload.get("choice"),
                    )
                    self._json(200, preference)
                except json.JSONDecodeError:
                    self._json(400, {"error": "JSON 格式有误，请检查请求内容"})
                except (ValueError, KeyError, TypeError) as error:
                    self._json(400, {"error": str(error)})
                except OSError:
                    self._json(500, {"error": "人工偏好保存失败，请重试"})
                return
            review_marker = "/reviews/"
            if path.startswith(review_prefix) and review_marker in path:
                evaluation_id, case_id = path.removeprefix(review_prefix).split(review_marker, 1)
                evaluation = runner.get_evaluation(evaluation_id)
                if evaluation is None:
                    self._json(404, {"error": "找不到这份评测结果"})
                    return
                try:
                    payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                    if not isinstance(payload, dict):
                        raise ValueError("复核内容必须是 JSON 对象")
                    variants = evaluation.get("variants", [])
                    known_case_ids = {
                        row.get("case_id")
                        for variant in variants if isinstance(variant, dict)
                        for row in variant.get("rows", [])
                        if isinstance(row, dict) and isinstance(row.get("case_id"), str)
                    } if isinstance(variants, list) else set()
                    if case_id not in known_case_ids:
                        raise ValueError("找不到这份评测中的样本")
                    review = review_board.save_review(
                        evaluation_id, case_id, payload.get("status"), payload.get("notes", ""),
                    )
                    self._json(200, review)
                except json.JSONDecodeError:
                    self._json(400, {"error": "JSON 格式有误，请检查请求内容"})
                except (ValueError, KeyError, TypeError) as error:
                    self._json(400, {"error": str(error)})
                except OSError:
                    self._json(500, {"error": "复核结果保存失败，请重试"})
                return
            if not path.startswith("/api/cases/"):
                self._json(404, {"error": "Not found"})
                return
            case_id = path.removeprefix("/api/cases/")
            try:
                payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                if not isinstance(payload, dict) or payload.get("id") != case_id:
                    raise ValueError("Case id in the URL and body must match")
                self._json(200, runner.save_case(payload))
            except (ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
                self._json(400, {"error": str(error)})

        def do_DELETE(self) -> None:
            parsed = urlparse(self.path)
            raw_path = parsed.path
            if raw_path.startswith("/api/review-notes/evaluations/"):
                route = parse_review_note_path(raw_path)
                if route is None or route == ("", "") or route[1] is None:
                    self._json(404, {"error": "找不到审阅备注接口"})
                    return
                evaluation_id, case_id = route
                evaluation = runner.get_evaluation(evaluation_id)
                if evaluation is None:
                    self._json(404, {"error": "找不到这份评测结果"})
                    return
                if case_id not in evaluation_case_ids(evaluation):
                    self._json(404, {"error": "找不到这份评测结果中的样本"})
                    return
                try:
                    deleted = review_notes.delete(evaluation_id, case_id)
                except ValueError as error:
                    self._json(400, {"error": str(error)})
                except OSError:
                    self._json(500, {"error": "审阅备注删除失败，请重试"})
                else:
                    self._json(200, {"deleted": deleted, "evaluation_id": evaluation_id, "case_id": case_id})
                return

            path = unquote(parsed.path)
            route = path.removeprefix("/api/evaluations/")
            marker = "/model-value-map/prices/"
            if not path.startswith("/api/evaluations/") or marker not in route:
                self._json(404, {"error": "找不到请求的接口"})
                return
            evaluation_id, model = route.split(marker, 1)
            if not evaluation_id or not model:
                self._json(400, {"error": "请指定评测编号和模型名称"})
                return
            with model_value_map_lock:
                evaluation = runner.get_evaluation(evaluation_id)
                if evaluation is None:
                    self._json(404, {"error": "找不到这份评测结果"})
                    return
                saved = evaluation.get("model_value_map")
                prices = dict(saved.get("prices", {})) if isinstance(saved, dict) else {}
                prices.pop(model, None)
                try:
                    save_model_value_prices(evaluation, validate_prices(prices))
                except (ValueError, OSError) as error:
                    self._json(500, {"error": f"单价更新失败：{error}"})
                    return
            self._json(200, model_value_map_data(evaluation))

        def do_PATCH(self) -> None:
            path = unquote(urlparse(self.path).path)
            price_suffix = "/model-value-map/prices"
            if path.startswith("/api/evaluations/") and path.endswith(price_suffix):
                evaluation_id = path[len("/api/evaluations/"):-len(price_suffix)].strip("/")
                try:
                    payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                    if (not isinstance(payload, dict)
                            or not isinstance(payload.get("model"), str)
                            or not payload["model"].strip()
                            or "price" not in payload):
                        raise ValueError("请提供模型名称和输入、输出单价")
                    model = payload["model"]
                    updated_price = validate_prices({model: payload["price"]})
                    with model_value_map_lock:
                        evaluation = runner.get_evaluation(evaluation_id)
                        if evaluation is None:
                            self._json(404, {"error": "找不到这份评测结果"})
                            return
                        if model not in evaluation_models(evaluation):
                            raise ValueError("单价只能填写给本次评测中的模型")
                        saved = evaluation.get("model_value_map")
                        saved_prices = saved.get("prices", {}) if isinstance(saved, dict) else {}
                        prices = dict(saved_prices) if isinstance(saved_prices, dict) else {}
                        prices.update(updated_price)
                        save_model_value_prices(evaluation, validate_prices(prices))
                    self._json(200, model_value_map_data(evaluation))
                except (ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
                    self._json(400, {"error": str(error)})
                except OSError:
                    self._json(500, {"error": "单价保存失败，请重试"})
                return
            if not path.startswith("/api/baselines/"):
                self._json(404, {"error": "Not found"})
                return
            baseline_id = path.removeprefix("/api/baselines/").strip("/")
            try:
                payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
                if not isinstance(payload, dict) or payload.get("archived") is not True:
                    raise ValueError("Set archived to true to archive a baseline")
                baseline = runner.archive_baseline(baseline_id)
                self._json(200, baseline) if baseline else self._json(404, {"error": "Baseline not found"})
            except (ValueError, KeyError, TypeError, json.JSONDecodeError) as error:
                self._json(400, {"error": str(error)})

    return Handler


def serve(config_path: Path) -> None:
    config, _ = load_config(config_path)
    cases = load_cases(config["cases_path"])
    runner = EvaluationRunner(config, cases, config["storage_path"])
    conversation_runner = ScenarioConversationRunner(config, config["storage_path"])
    host = config.get("server", {}).get("host", "127.0.0.1")
    port = int(config.get("server", {}).get("port", 8000))
    server = ThreadingHTTPServer((host, port), create_handler(config, runner, conversation_runner))
    print(f"Prompt Arena 已连接 {runner.provider.kind}/{runner.provider.model}，已加载 {len(cases)} 个案例")
    print(f"打开网页工作台：http://{host}:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("正在停止 Prompt Arena")
    finally:
        server.server_close()
