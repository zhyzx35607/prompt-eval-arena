"""Pure helpers for reviewing score regressions between saved evaluations."""

from __future__ import annotations

import json
import re
from typing import Any

from prompt_eval_arena.experiment_compare import _text_diff


STATUSES = ("改进", "退步", "持平", "无法比较")
_ALL_STATUSES = {"all", "全部"}


def build_review(
    baseline_eval: dict[str, Any],
    candidate_eval: dict[str, Any],
    baseline_variant: str | None = None,
    candidate_variant: str | None = None,
) -> dict[str, Any]:
    """Build a case-id-aligned score review of two saved evaluation runs."""
    if not isinstance(baseline_eval, dict) or not isinstance(candidate_eval, dict):
        raise ValueError("请选择有效的两次实验")

    baseline = _select_variant(baseline_eval, baseline_variant, "基线")
    candidate = _select_variant(candidate_eval, candidate_variant, "候选")
    baseline_dataset = baseline_eval.get("dataset_id")
    candidate_dataset = candidate_eval.get("dataset_id")
    if baseline_dataset and candidate_dataset and baseline_dataset != candidate_dataset:
        raise ValueError("只能比较同一数据集上的两次实验")

    baseline_rows = _rows_by_id(baseline)
    candidate_rows = _rows_by_id(candidate)
    case_ids = list(baseline_rows)
    case_ids.extend(case_id for case_id in candidate_rows if case_id not in baseline_rows)
    samples = [
        _review_sample(
            case_id,
            baseline_rows.get(case_id),
            candidate_rows.get(case_id),
            baseline_eval,
            candidate_eval,
            baseline,
            candidate,
        )
        for case_id in case_ids
    ]
    samples.sort(key=_sample_sort_key)

    counts = {status: sum(sample["status"] == status for sample in samples) for status in STATUSES}
    total = len(samples)
    route_counts = {
        "regressions": counts["退步"],
        "improvements": counts["改进"],
        "unchanged": counts["持平"],
        "incomparable": counts["无法比较"],
    }
    return {
        "baseline": _run_info(baseline_eval, baseline),
        "candidate": _run_info(candidate_eval, candidate),
        "dataset_id": baseline_dataset or candidate_dataset,
        "total_cases": total,
        "counts": route_counts,
        "cases": samples,
        "summary": {
            "total_samples": total,
            "counts": {"total": total, **counts},
            "regressions": counts["退步"],
            "improvements": counts["改进"],
            "ties": counts["持平"],
            "incomparable": counts["无法比较"],
        },
        "samples": samples,
    }


def filter_review(review: dict[str, Any], status: str = "退步") -> dict[str, Any]:
    """Return a shallow review copy containing only the selected status."""
    if not isinstance(review, dict):
        raise ValueError("评审结果无效")
    if status not in STATUSES and status not in _ALL_STATUSES:
        raise ValueError("筛选状态必须是改进、退步、持平、无法比较或全部")

    samples = review.get("samples", [])
    if not isinstance(samples, list):
        samples = []
    selected = samples if status in _ALL_STATUSES else [
        sample for sample in samples if isinstance(sample, dict) and sample.get("status") == status
    ]
    result = dict(review)
    result["samples"] = selected
    result["filter"] = "全部" if status in _ALL_STATUSES else status
    result["filtered_samples"] = len(selected)
    return result


def export_markdown(
    review: dict[str, Any],
    status: str = "退步",
    review_notes: dict[tuple[str, str], dict[str, Any] | None] | None = None,
) -> str:
    """Export run metadata, context, scores, and both responses as Markdown."""
    filtered = filter_review(review, status)
    review_notes = review_notes or {}
    baseline = review.get("baseline") or {}
    candidate = review.get("candidate") or {}
    summary = review.get("summary") or {}
    counts = summary.get("counts") or {}
    lines = [
        "# 评测回归审查",
        "",
        _run_markdown("基线", baseline),
        _run_markdown("候选", candidate),
        f"数据集：{_markdown_value(review.get('dataset_id'))}",
        "",
        (
            "汇总："
            f"{summary.get('total_samples', 0)} 个样本；"
            f"退步 {counts.get('退步', 0)}，改进 {counts.get('改进', 0)}，"
            f"持平 {counts.get('持平', 0)}，无法比较 {counts.get('无法比较', 0)}。"
        ),
        f"当前筛选：{filtered['filter']}（{filtered['filtered_samples']} 个样本）",
        "",
    ]

    for sample in filtered["samples"]:
        lines.extend(_sample_markdown(sample, review_notes))
    return "\n".join(lines).rstrip() + "\n"


def _select_variant(evaluation: dict[str, Any], name: str | None, side: str) -> dict[str, Any]:
    variants = evaluation.get("variants")
    if not isinstance(variants, list):
        raise ValueError(f"{side}实验没有可比较的提示词版本")
    variants = [variant for variant in variants if isinstance(variant, dict)]
    if not variants:
        raise ValueError(f"{side}实验没有可比较的提示词版本")
    if name:
        variant = next((variant for variant in variants if variant.get("name") == name), None)
        if variant is None:
            raise ValueError(f"找不到{side}实验的提示词版本")
        return variant
    if len(variants) != 1:
        raise ValueError(f"{side}实验包含多个提示词版本，请先选择版本")
    return variants[0]


def _rows_by_id(variant: dict[str, Any]) -> dict[str, dict[str, Any]]:
    rows = variant.get("rows")
    if not isinstance(rows, list):
        raise ValueError("实验结果缺少样本数据")
    result: dict[str, dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("case_id"), str):
            continue
        case_id = row["case_id"]
        if case_id in result:
            raise ValueError(f"样本编号重复：{case_id}")
        result[case_id] = row
    return result


def _run_info(evaluation: dict[str, Any], variant: dict[str, Any]) -> dict[str, Any]:
    run_name = evaluation.get("name") or evaluation.get("run_name") or evaluation.get("label")
    return {
        "id": evaluation.get("id"),
        "name": run_name or evaluation.get("id") or "未命名运行",
        "run_name": run_name or evaluation.get("id") or "未命名运行",
        "variant_name": variant.get("name", ""),
        "model": variant.get("model") or evaluation.get("model", ""),
    }


def _review_sample(
    case_id: str,
    baseline_row: dict[str, Any] | None,
    candidate_row: dict[str, Any] | None,
    baseline_eval: dict[str, Any],
    candidate_eval: dict[str, Any],
    baseline_variant: dict[str, Any],
    candidate_variant: dict[str, Any],
) -> dict[str, Any]:
    baseline = _sample_side(baseline_row, case_id, baseline_eval, baseline_variant)
    candidate = _sample_side(candidate_row, case_id, candidate_eval, candidate_variant)
    baseline_score = baseline["score"] if baseline else None
    candidate_score = candidate["score"] if candidate else None
    score_delta = None
    if baseline_score is not None and candidate_score is not None:
        score_delta = round(candidate_score - baseline_score, 1)
        status = "改进" if score_delta > 0 else "退步" if score_delta < 0 else "持平"
    else:
        status = "无法比较"

    question = _first_value(
        baseline.get("question") if baseline else None,
        candidate.get("question") if candidate else None,
    )
    reference = _first_value(
        baseline.get("reference") if baseline else None,
        candidate.get("reference") if candidate else None,
    )
    diff = []
    if baseline is not None and candidate is not None and not baseline["error"] and not candidate["error"]:
        baseline_response = baseline["response"] if isinstance(baseline["response"], str) else str(baseline["response"])
        candidate_response = candidate["response"] if isinstance(candidate["response"], str) else str(candidate["response"])
        diff = _text_diff(baseline_response, candidate_response)
    return {
        "case_id": case_id,
        "sample_id": case_id,
        "status": status,
        "score_delta": score_delta,
        "baseline_score": baseline_score,
        "candidate_score": candidate_score,
        "question": question,
        "input": question,
        "reference": reference,
        "expected": reference,
        "baseline": baseline,
        "candidate": candidate,
        "diff": diff,
    }


def _sample_side(
    row: dict[str, Any] | None,
    case_id: str,
    evaluation: dict[str, Any],
    variant: dict[str, Any],
) -> dict[str, Any] | None:
    if row is None:
        return None
    case = row.get("case") if isinstance(row.get("case"), dict) else {}
    raw_question = row.get("question", row.get("input", case.get("question", case.get("input"))))
    reference = row.get("reference", row.get("expected", case.get("reference", case.get("expected"))))
    checks = row.get("checks")
    error = row.get("error")
    score = _check_score(checks) if not error else None
    return {
        "evaluation_id": evaluation.get("id"),
        "run_name": _run_info(evaluation, variant)["run_name"],
        "variant_name": variant.get("name", ""),
        "sample_id": case_id,
        "score": score,
        "question": raw_question,
        "input": raw_question,
        "reference": reference,
        "expected": reference,
        "response": row.get("response", ""),
        "checks": checks if isinstance(checks, list) else [],
        "error": error,
    }


def _check_score(checks: Any) -> float | None:
    if not isinstance(checks, list) or not checks:
        return None
    passed = [check.get("passed") for check in checks if isinstance(check, dict)]
    if len(passed) != len(checks) or any(type(result) is not bool for result in passed):
        return None
    return round(100 * sum(passed) / len(passed), 1)


def _sample_sort_key(sample: dict[str, Any]) -> tuple[int, float, str]:
    if sample["status"] == "退步":
        return (0, sample["score_delta"], sample["case_id"])
    return (1, 0, sample["case_id"])


def _first_value(*values: Any) -> Any:
    return next((value for value in values if value is not None), None)


def _run_markdown(label: str, run: dict[str, Any]) -> str:
    name = _markdown_value(run.get("run_name", run.get("name")))
    identifier = _markdown_value(run.get("id"))
    variant = _markdown_value(run.get("variant_name"))
    model = _markdown_value(run.get("model"))
    return f"{label}：**{name}**（运行 ID：`{identifier}`；版本：{variant}；模型：{model}）"


def _sample_markdown(
    sample: dict[str, Any],
    review_notes: dict[tuple[str, str], dict[str, Any] | None],
) -> list[str]:
    lines = [
        f"## {sample.get('status', '无法比较')} · {_markdown_value(sample.get('sample_id', sample.get('case_id')))}",
        "",
        f"- 分数变化：{_markdown_value(sample.get('score_delta'))}",
        f"- 问题 / 输入：{_markdown_value(sample.get('question', sample.get('input')))}",
        f"- 参考 / 期望：{_markdown_value(sample.get('reference', sample.get('expected')))}",
        "",
    ]
    lines.extend(_side_markdown("基线", sample.get("baseline"), review_notes))
    lines.extend(_side_markdown("候选", sample.get("candidate"), review_notes))
    lines.append("")
    return lines


def _side_markdown(
    label: str,
    side: dict[str, Any] | None,
    review_notes: dict[tuple[str, str], dict[str, Any] | None],
) -> list[str]:
    if side is None:
        return [f"### {label}", "", "（此运行中缺少该样本）", ""]
    heading = (
        f"### {label}：{_markdown_value(side.get('run_name'))} "
        f"（运行 ID：`{_markdown_value(side.get('evaluation_id'))}`；"
        f"版本：{_markdown_value(side.get('variant_name'))}）"
    )
    lines = [
        heading,
        "",
        f"分数：{_markdown_value(side.get('score'))}",
        "回答：",
        _code_block(_markdown_value(side.get("response"))),
        *([f"运行错误：{_markdown_value(side.get('error'))}"] if side.get("error") else []),
    ]
    evaluation_id = side.get("evaluation_id")
    sample_id = side.get("sample_id")
    note = review_notes.get((evaluation_id, sample_id)) if isinstance(evaluation_id, str) and isinstance(sample_id, str) else None
    if isinstance(note, dict):
        failure_reason = note.get("failure_reason", "")
        handling_note = note.get("handling_note", note.get("note", ""))
        if failure_reason or handling_note:
            lines.extend([
                "",
                "审阅备注：",
                f"失败原因：{_markdown_value(failure_reason) if failure_reason else '（无）'}",
                f"处理备注：{_markdown_value(handling_note) if handling_note else '（无）'}",
            ])
    lines.append("")
    return lines


def _markdown_value(value: Any) -> str:
    if value is None:
        return "（无）"
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, indent=2)
    return str(value)


def _code_block(value: str) -> str:
    longest_fence = max((len(match.group(0)) for match in re.finditer(r"`+", value)), default=0)
    fence = "`" * max(3, longest_fence + 1)
    return f"{fence}\n{value}\n{fence}"
