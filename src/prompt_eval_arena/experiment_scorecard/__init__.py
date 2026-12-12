"""Summaries for a saved prompt evaluation and its manually reviewed scores."""

from typing import Any


def build_scorecard(
    evaluation: dict[str, Any],
    ratings: list[dict[str, Any]] | tuple[dict[str, Any], ...] = (),
    variant_name: str | None = None,
    failure_limit: int = 3,
    error_categories: dict[str, str] | None = None,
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
            "passed": passed,
            "reviewed_check_count": reviewed_check_count,
            "failed_checks": failed_checks,
            "error": error,
            "error_category": (error_categories or {}).get(row["case_id"]),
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
    passed_samples = sum(sample["passed"] for sample in samples)
    reviewed_samples = sum(sample["reviewed_check_count"] > 0 for sample in samples)
    score_rate = sum(sample["score_rate"] for sample in samples) / sample_count if sample_count else 0.0
    pass_rate = passed_samples / sample_count if sample_count else 0.0
    return {
        "score": round(score_rate * 100, 1),
        "score_rate": round(score_rate, 4),
        "pass_rate": round(pass_rate, 4),
        "sample_count": sample_count,
        "passed_samples": passed_samples,
        "failed_samples": sample_count - passed_samples,
        "reviewed_samples": reviewed_samples,
    }


__all__ = ["build_scorecard"]
