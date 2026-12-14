"""Pure prompt-version comparisons for a saved evaluation."""

from __future__ import annotations

from copy import deepcopy
from typing import Any

from prompt_eval_arena.regression_review import _check_score


def build_prompt_comparison(
    evaluation: dict[str, Any],
    baseline_name: str | None = None,
    candidate_name: str | None = None,
) -> dict[str, Any]:
    """Compare saved automatic-check scores for two variants in one run."""
    if not isinstance(evaluation, dict):
        raise ValueError("评测结果无效")
    variants = evaluation.get("variants")
    if not isinstance(variants, list):
        raise ValueError("评测结果缺少提示词版本")
    variants = [variant for variant in variants if isinstance(variant, dict)]
    names = [variant.get("name") for variant in variants]
    if len(variants) < 2 or any(not isinstance(name, str) or not name for name in names):
        raise ValueError("该评测至少需要两个有效的提示词版本")
    if len(set(names)) != len(names):
        raise ValueError("提示词版本名称重复，无法比较")

    baseline, candidate = _select_variants(variants, baseline_name, candidate_name)
    baseline_rows = _rows_by_id(baseline)
    candidate_rows = _rows_by_id(candidate)
    case_ids = list(baseline_rows)
    case_ids.extend(case_id for case_id in candidate_rows if case_id not in baseline_rows)
    cases = [
        _compare_case(case_id, baseline_rows.get(case_id), candidate_rows.get(case_id))
        for case_id in case_ids
    ]
    summary = {
        status: sum(case["status"] == status for case in cases)
        for status in ("regression", "improvement", "unchanged", "unavailable")
    }
    return {
        "baseline": baseline["name"],
        "candidate": candidate["name"],
        "summary": summary,
        "cases": cases,
    }


def select_regression_case_snapshots(
    evaluation: dict[str, Any],
    baseline_name: str,
    candidate_name: str,
    case_ids: list[str],
) -> list[dict[str, Any]]:
    """Select original candidate snapshots for regressions in a saved comparison."""
    if not isinstance(case_ids, list) or not case_ids:
        raise ValueError("请选择至少一个回归样本")
    if any(not isinstance(case_id, str) or not case_id.strip() for case_id in case_ids):
        raise ValueError("所选样本编号无效")

    selected_ids = list(dict.fromkeys(case_ids))
    comparison = build_prompt_comparison(evaluation, baseline_name, candidate_name)
    comparison_cases = {case["case_id"]: case for case in comparison["cases"]}
    unknown_ids = [case_id for case_id in selected_ids if case_id not in comparison_cases]
    if unknown_ids:
        raise ValueError("所选样本不属于本次提示词比较")
    if any(comparison_cases[case_id]["status"] != "regression" for case_id in selected_ids):
        raise ValueError("只能选择比较结果中的回归样本")

    candidate = next(
        variant for variant in evaluation["variants"]
        if isinstance(variant, dict) and variant.get("name") == comparison["candidate"]
    )
    candidate_rows = _rows_by_id(candidate)
    snapshots = []
    for case_id in selected_ids:
        snapshot = candidate_rows[case_id].get("case")
        if not isinstance(snapshot, dict):
            raise ValueError("候选回归样本缺少原始数据集快照")
        snapshots.append(deepcopy(snapshot))
    return snapshots


def _select_variants(
    variants: list[dict[str, Any]], baseline_name: str | None, candidate_name: str | None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    if baseline_name is not None and not isinstance(baseline_name, str):
        raise ValueError("基线版本名称无效")
    if candidate_name is not None and not isinstance(candidate_name, str):
        raise ValueError("候选版本名称无效")

    by_name = {variant["name"]: variant for variant in variants}
    if baseline_name is None and candidate_name is None:
        baseline_name, candidate_name = variants[0]["name"], variants[1]["name"]
    elif baseline_name is None:
        if candidate_name not in by_name:
            raise ValueError("找不到指定的候选版本")
        baseline_name = next(name for name in by_name if name != candidate_name)
    elif candidate_name is None:
        if baseline_name not in by_name:
            raise ValueError("找不到指定的基线版本")
        candidate_name = next(name for name in by_name if name != baseline_name)

    if baseline_name not in by_name or candidate_name not in by_name:
        raise ValueError("找不到指定的提示词版本")
    if baseline_name == candidate_name:
        raise ValueError("请选择两个不同的提示词版本")
    return by_name[baseline_name], by_name[candidate_name]


def _rows_by_id(variant: dict[str, Any]) -> dict[str, dict[str, Any]]:
    rows = variant.get("rows")
    if not isinstance(rows, list):
        raise ValueError("提示词版本缺少样本结果")
    result: dict[str, dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("case_id"), str):
            continue
        case_id = row["case_id"]
        if case_id in result:
            raise ValueError(f"样本编号重复：{case_id}")
        result[case_id] = row
    return result


def _compare_case(
    case_id: str, baseline_row: dict[str, Any] | None, candidate_row: dict[str, Any] | None,
) -> dict[str, Any]:
    baseline_score = candidate_score = change = None
    status = "unavailable"
    reason = None
    if baseline_row is None:
        reason = "missing_baseline"
    elif candidate_row is None:
        reason = "missing_candidate"
    elif not _same_snapshot(baseline_row, candidate_row):
        reason = "snapshot_mismatch"
    elif baseline_row.get("error") or candidate_row.get("error"):
        reason = "evaluation_error"
    else:
        baseline_score = _check_score(baseline_row.get("checks"))
        candidate_score = _check_score(candidate_row.get("checks"))
        if baseline_score is None or candidate_score is None:
            reason = "invalid_checks"
        else:
            change = round(candidate_score - baseline_score, 1)
            status = "regression" if change < 0 else "improvement" if change > 0 else "unchanged"

    result = {
        "case_id": case_id,
        "baseline_score": baseline_score,
        "candidate_score": candidate_score,
        "change": change,
        "status": status,
    }
    if reason is not None:
        result["reason"] = reason
    return result


def _same_snapshot(baseline_row: dict[str, Any], candidate_row: dict[str, Any]) -> bool:
    baseline_case, candidate_case = baseline_row.get("case"), candidate_row.get("case")
    if baseline_case is not None or candidate_case is not None:
        if not isinstance(baseline_case, dict) or not isinstance(candidate_case, dict):
            return False
        fields = ("id", "input", "expected", "checks", "tags", "image", "case_type")
        return all(
            baseline_case.get(field) == candidate_case.get(field)
            for field in fields
            if field in baseline_case or field in candidate_case
        )

    required = ("input", "expected")
    if any(key not in baseline_row or key not in candidate_row for key in required):
        return False
    keys = (*required, "tags")
    return all(
        baseline_row.get(key) == candidate_row.get(key)
        for key in keys
        if key in baseline_row or key in candidate_row
    )

