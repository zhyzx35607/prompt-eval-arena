"""Compute score-gate metrics from a persisted evaluation."""

from __future__ import annotations

import math
from fractions import Fraction
from typing import Any


def _validate_threshold(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name}必须是 0 到 1 之间的数字")
    try:
        threshold = float(value)
    except (OverflowError, ValueError):
        raise ValueError(f"{name}必须是 0 到 1 之间的数字") from None
    if not math.isfinite(threshold) or not 0 <= threshold <= 1:
        raise ValueError(f"{name}必须是 0 到 1 之间的数字")
    return threshold


def evaluate_score_gate(
    evaluation: object,
    minimum_score: float,
    minimum_pass_rate: float,
) -> dict[str, Any]:
    minimum_score = _validate_threshold(minimum_score, "最低得分")
    minimum_pass_rate = _validate_threshold(minimum_pass_rate, "最低通过率")

    if not isinstance(evaluation, dict):
        raise ValueError("评测结果格式无效")
    variants = evaluation.get("variants")
    if not isinstance(variants, list) or not variants:
        raise ValueError("评测结果没有提示词版本")

    variant_count = 0
    row_count = 0
    check_count = 0
    observed_check_count = 0
    passed_rows = 0
    passed_checks = 0
    row_score_total = Fraction(0)

    for variant in variants:
        if not isinstance(variant, dict):
            raise ValueError("提示词版本格式无效")
        rows = variant.get("rows")
        if not isinstance(rows, list):
            raise ValueError("提示词版本缺少样本结果")
        if not rows:
            raise ValueError("评测结果没有样本行")
        variant_count += 1

        for row in rows:
            if not isinstance(row, dict):
                raise ValueError("样本结果格式无效")
            if type(row.get("passed")) is not bool:
                raise ValueError("样本结果缺少有效的通过状态")
            case = row.get("case")
            if not isinstance(case, dict):
                raise ValueError("样本结果缺少原始案例")
            expected_checks = case.get("checks")
            if (
                not isinstance(expected_checks, list)
                or not expected_checks
                or any(not isinstance(check, dict) for check in expected_checks)
            ):
                raise ValueError("原始案例缺少有效的评分项")
            checks = row.get("checks")
            if not isinstance(checks, list):
                raise ValueError("样本结果的评分项格式无效")
            if not checks:
                error = row.get("error")
                if row["passed"] or not isinstance(error, str) or not error.strip():
                    raise ValueError("样本结果缺少评分项")
            elif len(checks) != len(expected_checks):
                raise ValueError("样本结果的评分项数量与原始案例不符")

            row_count += 1
            passed_rows += row["passed"]
            check_count += len(expected_checks)
            row_passed_checks = 0
            for check in checks:
                if not isinstance(check, dict) or type(check.get("passed")) is not bool:
                    raise ValueError("评分项缺少有效的通过状态")
                observed_check_count += 1
                passed_checks += check["passed"]
                row_passed_checks += check["passed"]
            row_score_total += Fraction(row_passed_checks, len(expected_checks))

    score = float(row_score_total / row_count)
    pass_rate = passed_rows / row_count
    return {
        "score": score,
        "pass_rate": pass_rate,
        "variant_count": variant_count,
        "row_count": row_count,
        "passed_row_count": passed_rows,
        "check_count": check_count,
        "observed_check_count": observed_check_count,
        "passed_check_count": passed_checks,
        "minimum_score": minimum_score,
        "minimum_pass_rate": minimum_pass_rate,
        "passed": score >= minimum_score and pass_rate >= minimum_pass_rate,
    }
