"""Summaries for saved prompt evaluations and their manually reviewed scores."""

import csv
import io
from collections.abc import Mapping
from typing import Any


def build_scorecard(
    evaluation: dict[str, Any],
    ratings: list[dict[str, Any]] | tuple[dict[str, Any], ...] = (),
    variant_name: str | None = None,
    failure_limit: int = 3,
    error_categories: Mapping[Any, Any] | None = None,
) -> dict[str, Any]:
    """Summarize one saved prompt variant by its sample tags.

    Manual ratings replace the matching automatic check result. Samples with
    multiple tags contribute to each corresponding capability dimension.
    """
    if not isinstance(evaluation, dict) or not isinstance(evaluation.get("id"), str):
        raise ValueError("找不到有效的评测结果")
    variants = evaluation.get("variants")
    if not isinstance(variants, list) or not variants:
        raise ValueError("评测结果中没有提示词版本")
    if isinstance(failure_limit, bool) or not isinstance(failure_limit, int) or failure_limit < 0:
        raise ValueError("代表性失败样本数量无效")
    if not isinstance(ratings, (list, tuple)):
        raise TypeError("人工评分必须是列表")

    if variant_name is None:
        variant = next((item for item in variants if isinstance(item, dict)), None)
    else:
        variant = next((item for item in variants
                        if isinstance(item, dict) and item.get("name") == variant_name), None)
        if variant is None:
            raise ValueError("找不到指定的提示词版本")
    if variant is None:
        raise ValueError("评测结果中没有有效的提示词版本")

    selected_name = variant.get("name") or "未命名版本"
    rating_map = {
        (item.get("variant_name"), item.get("case_id"), item.get("check_index")): item["human_passed"]
        for item in ratings
        if isinstance(item, dict)
        and item.get("variant_name") == selected_name
        and isinstance(item.get("case_id"), str)
        and isinstance(item.get("check_index"), int)
        and not isinstance(item.get("check_index"), bool)
        and isinstance(item.get("human_passed"), bool)
    }

    samples = []
    for row in variant.get("rows", []):
        if not isinstance(row, dict) or not isinstance(row.get("case_id"), str):
            continue
        case = row.get("case") if isinstance(row.get("case"), dict) else {}
        raw_tags = row.get("tags")
        if not isinstance(raw_tags, list):
            raw_tags = case.get("tags", [])
        if not isinstance(raw_tags, list):
            raw_tags = []
        tags = list(dict.fromkeys(
            tag.strip() for tag in raw_tags
            if isinstance(tag, str) and tag.strip()
        ))
        if not tags:
            tags = ["未分类"]

        checks = row.get("checks") if isinstance(row.get("checks"), list) else []
        effective_checks = []
        failed_checks = []
        reviewed_check_count = 0
        definitions = case.get("checks") if isinstance(case.get("checks"), list) else []
        for index, check in enumerate(checks):
            if not isinstance(check, dict) or not isinstance(check.get("passed"), bool):
                continue
            human_passed = rating_map.get((selected_name, row["case_id"], index))
            if isinstance(human_passed, bool):
                reviewed_check_count += 1
                passed = human_passed
            else:
                passed = check["passed"]
            effective_checks.append(passed)
            if not passed:
                failed_checks.append({
                    "check_index": index,
                    "criterion": definitions[index] if index < len(definitions) else {},
                    "detail": check.get("detail", ""),
                    "auto_passed": check["passed"],
                    "human_passed": human_passed,
                })

        error = row.get("error") if isinstance(row.get("error"), str) else ""
        if error:
            score_rate = 0.0
            passed = False
        elif effective_checks:
            score_rate = sum(effective_checks) / len(effective_checks)
            passed = all(effective_checks)
        else:
            passed = row.get("passed") is True
            score_rate = 1.0 if passed else 0.0
        sample = {
            "case_id": row["case_id"],
            "tags": tags,
            "input": row.get("input"),
            "expected": row.get("expected", case.get("expected")),
            "response": row.get("response", ""),
            "score": round(score_rate * 100, 1),
            "score_rate": round(score_rate, 4),
            "has_valid_score": bool(effective_checks) and not error,
            "passed": passed,
            "reviewed_check_count": reviewed_check_count,
            "failed_checks": failed_checks,
            "error": error,
            "error_category": _error_category(error_categories, selected_name, row["case_id"]),
        }
        samples.append(sample)

    overall = _summarize(samples)
    dimensions = []
    for name in sorted({tag for sample in samples for tag in sample["tags"]}):
        dimension_samples = [sample for sample in samples if name in sample["tags"]]
        dimension = _summarize(dimension_samples)
        failures = sorted(
            (sample for sample in dimension_samples if not sample["passed"]),
            key=lambda sample: (sample["score_rate"], sample["case_id"]),
        )
        dimension.update({
            "name": name,
            "case_ids": [sample["case_id"] for sample in dimension_samples],
            "representative_failures": failures[:failure_limit],
        })
        dimensions.append(dimension)

    return {
        "evaluation_id": evaluation["id"],
        "variant_name": selected_name,
        "overall": overall,
        "dimensions": dimensions,
        "samples": samples,
    }


def _summarize(samples: list[dict[str, Any]]) -> dict[str, Any]:
    sample_count = len(samples)
    valid_score_count = sum(sample.get("has_valid_score") is True for sample in samples)
    missing_score_count = sample_count - valid_score_count
    passed_samples = sum(sample["passed"] for sample in samples)
    execution_error_samples = sum(bool(sample.get("error")) for sample in samples)
    judging_failure_samples = sum(
        not sample["passed"] and not sample.get("error") for sample in samples
    )
    reviewed_samples = sum(sample["reviewed_check_count"] > 0 for sample in samples)
    score_rate = (
        sum(sample["score_rate"] for sample in samples if sample.get("has_valid_score") is True)
        / valid_score_count
        if valid_score_count else None
    )
    pass_rate = passed_samples / sample_count if sample_count else 0.0
    return {
        "score": round(score_rate * 100, 1) if score_rate is not None else None,
        "score_rate": round(score_rate, 4) if score_rate is not None else None,
        "pass_rate": round(pass_rate, 4),
        "sample_count": sample_count,
        "question_count": sample_count,
        "valid_score_count": valid_score_count,
        "missing_score_count": missing_score_count,
        "passed_samples": passed_samples,
        "failed_samples": sample_count - passed_samples,
        "judging_failure_samples": judging_failure_samples,
        "execution_error_samples": execution_error_samples,
        "reviewed_samples": reviewed_samples,
    }


def build_model_tag_aggregation(
    current_evaluation: dict[str, Any] | list[dict[str, Any]] | tuple[dict[str, Any], ...],
    baseline_evaluation: dict[str, Any] | list[dict[str, Any]] | tuple[dict[str, Any], ...] | None = None,
    tag: str | None = None,
    model: str | None = None,
    *,
    current_ratings: Mapping[str, Any] | list[dict[str, Any]] | tuple[dict[str, Any], ...] | None = None,
    baseline_ratings: Mapping[str, Any] | list[dict[str, Any]] | tuple[dict[str, Any], ...] | None = None,
    current_categories: Mapping[Any, Any] | None = None,
    baseline_categories: Mapping[Any, Any] | None = None,
) -> dict[str, Any]:
    """Aggregate scorecards into comparable model, variant, and tag groups.

    Evaluation inputs may be a single saved evaluation or a sequence. Ratings
    and categories may be passed directly for a single evaluation or keyed by
    evaluation id for a sequence. Tags with no labels are grouped as 未分类.
    """
    current_groups = _collect_variant_tag_samples(
        _as_evaluations(current_evaluation), current_ratings, current_categories,
    )
    baseline_groups = _collect_variant_tag_samples(
        _as_evaluations(baseline_evaluation, allow_none=True), baseline_ratings, baseline_categories,
    )

    groups = []
    group_keys = current_groups.keys() | baseline_groups.keys()
    for group_model, variant_name, group_tag in sorted(group_keys):
        if model is not None and group_model != model:
            continue
        if tag is not None and group_tag != tag:
            continue
        current_samples = current_groups.get((group_model, variant_name, group_tag), [])
        baseline_samples = baseline_groups.get((group_model, variant_name, group_tag), [])
        current = _group_summary(current_samples)
        baseline = _group_summary(baseline_samples)
        groups.append({
            "model": group_model,
            "variant_name": variant_name,
            "tag": group_tag,
            "current": current,
            "baseline": baseline,
            "change": _scorecard_changes(current, baseline),
        })

    return {"groups": groups}


def _as_evaluations(value: Any, allow_none: bool = False) -> list[dict[str, Any]]:
    if allow_none and value is None:
        return []
    if isinstance(value, dict):
        return [value]
    if isinstance(value, (list, tuple)) and all(isinstance(item, dict) for item in value):
        return list(value)
    raise TypeError("评测结果必须是对象或评测结果列表")


def _evidence_for_evaluation(value: Any, evaluation_id: str, *, ratings: bool) -> Any:
    if value is None:
        return () if ratings else {}
    if ratings:
        selected = value.get(evaluation_id, ()) if isinstance(value, Mapping) else value
        if not isinstance(selected, (list, tuple)):
            raise TypeError("人工评分必须是列表")
        return selected
    if not isinstance(value, Mapping):
        raise TypeError("错误分类必须是映射")
    selected = value.get(evaluation_id, value)
    if not isinstance(selected, Mapping):
        raise TypeError("错误分类必须是映射")
    return selected


def _collect_variant_tag_samples(
    evaluations: list[dict[str, Any]],
    ratings: Any,
    categories: Any,
) -> dict[tuple[str, str, str], list[dict[str, Any]]]:
    grouped: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for evaluation in evaluations:
        evaluation_id = evaluation.get("id")
        if not isinstance(evaluation_id, str):
            raise ValueError("找不到有效的评测结果")
        variants = evaluation.get("variants")
        if not isinstance(variants, list) or not any(isinstance(item, dict) for item in variants):
            raise ValueError("评测结果中没有提示词版本")
        evaluation_ratings = _evidence_for_evaluation(ratings, evaluation_id, ratings=True)
        evaluation_categories = _evidence_for_evaluation(categories, evaluation_id, ratings=False)

        for variant in variants:
            if not isinstance(variant, dict):
                continue
            selected_evaluation = dict(evaluation)
            selected_evaluation["variants"] = [variant]
            variant_name = variant.get("name")
            scorecard = build_scorecard(
                selected_evaluation,
                evaluation_ratings,
                variant_name=variant_name if isinstance(variant_name, str) else None,
                error_categories=evaluation_categories,
            )
            raw_model = variant.get("model") or evaluation.get("model")
            selected_model = raw_model.strip() if isinstance(raw_model, str) and raw_model.strip() else "未知模型"
            for sample in scorecard["samples"]:
                for sample_tag in sample["tags"]:
                    grouped.setdefault((selected_model, scorecard["variant_name"], sample_tag), []).append({
                        **sample,
                        "evaluation_id": evaluation_id,
                        "created_at": evaluation.get("created_at"),
                        "variant_name": scorecard["variant_name"],
                        "model": selected_model,
                    })
    return grouped


def _group_summary(samples: list[dict[str, Any]]) -> dict[str, Any]:
    summary = _summarize(samples)
    return {
        **{
            key: summary[key]
            for key in (
                "score", "pass_rate", "sample_count", "question_count", "valid_score_count",
                "missing_score_count", "passed_samples", "failed_samples",
                "judging_failure_samples", "execution_error_samples",
            )
        },
        "case_ids": [sample["case_id"] for sample in samples],
        "cases": samples,
    }


def export_model_tag_aggregation_csv(aggregation: dict[str, Any]) -> str:
    """Export grouped model/tag summaries with simplified-Chinese headers."""
    if not isinstance(aggregation, dict) or not isinstance(aggregation.get("groups"), list):
        raise TypeError("标签汇总必须包含分组列表")

    fieldnames = [
        "模型",
        "提示词版本",
        "业务场景",
        "当前样本数",
        "当前评分",
        "当前通过率",
        "当前通过样本数",
        "当前失败样本数",
        "当前判分失败样本数",
        "当前执行错误样本数",
        "基线样本数",
        "基线评分",
        "基线通过率",
        "基线通过样本数",
        "基线失败样本数",
        "基线判分失败样本数",
        "基线执行错误样本数",
        "评分变化",
        "通过率变化（百分点）",
        "失败样本变化",
    ]
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=fieldnames, extrasaction="ignore")
    writer.writeheader()

    def number(value: Any) -> int | float:
        return value if isinstance(value, (int, float)) and not isinstance(value, bool) else 0

    for group in aggregation["groups"]:
        if not isinstance(group, dict):
            continue
        current = group.get("current") if isinstance(group.get("current"), dict) else {}
        baseline = group.get("baseline") if isinstance(group.get("baseline"), dict) else {}
        change = group.get("change") if isinstance(group.get("change"), dict) else {}
        writer.writerow({
            "模型": group.get("model", ""),
            "提示词版本": group.get("variant_name", ""),
            "业务场景": group.get("tag", ""),
            "当前样本数": number(current.get("sample_count")),
            "当前评分": current.get("score") if current.get("score") is not None else "",
            "当前通过率": f"{number(current.get('pass_rate')) * 100:.1f}%",
            "当前通过样本数": number(current.get("passed_samples")),
            "当前失败样本数": number(current.get("failed_samples")),
            "当前判分失败样本数": number(current.get("judging_failure_samples")),
            "当前执行错误样本数": number(current.get("execution_error_samples")),
            "基线样本数": number(baseline.get("sample_count")),
            "基线评分": baseline.get("score") if baseline.get("score") is not None else "",
            "基线通过率": f"{number(baseline.get('pass_rate')) * 100:.1f}%",
            "基线通过样本数": number(baseline.get("passed_samples")),
            "基线失败样本数": number(baseline.get("failed_samples")),
            "基线判分失败样本数": number(baseline.get("judging_failure_samples")),
            "基线执行错误样本数": number(baseline.get("execution_error_samples")),
            "评分变化": change.get("score_delta") if change.get("score_delta") is not None else "",
            "通过率变化（百分点）": (
                f"{number(change.get('pass_rate_delta')) * 100:.1f}"
                if change.get("pass_rate_delta") is not None else ""
            ),
            "失败样本变化": change.get("failed_samples_delta") if change.get("failed_samples_delta") is not None else "",
        })
    return output.getvalue()


def _scorecard_changes(current: dict[str, Any], baseline: dict[str, Any]) -> dict[str, Any]:
    if current["sample_count"] == 0 or baseline["sample_count"] == 0:
        return {"score_delta": None, "pass_rate_delta": None, "failed_samples_delta": None}
    return {
        "score_delta": (
            round(current["score"] - baseline["score"], 1)
            if current["score"] is not None and baseline["score"] is not None else None
        ),
        "pass_rate_delta": round(current["pass_rate"] - baseline["pass_rate"], 4),
        "failed_samples_delta": current["failed_samples"] - baseline["failed_samples"],
    }


def _error_category(categories: Mapping[Any, Any] | None, variant_name: str, case_id: str) -> str | None:
    if not isinstance(categories, Mapping):
        return None
    variant_categories = categories.get(variant_name)
    if isinstance(variant_categories, Mapping):
        category = variant_categories.get(case_id)
        if isinstance(category, str):
            return category
    category = categories.get((variant_name, case_id), categories.get(case_id))
    return category if isinstance(category, str) else None


__all__ = [
    "build_model_tag_aggregation",
    "build_scorecard",
    "export_model_tag_aggregation_csv",
]
