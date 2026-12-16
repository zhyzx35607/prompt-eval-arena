"""Helpers for comparing two saved prompt evaluations in the browser."""

from __future__ import annotations

import csv
from io import StringIO
import json
from typing import Any

from prompt_eval_arena.regression_baselines import compare_evaluations


def build_report(
    baseline: dict[str, Any],
    candidate: dict[str, Any],
    baseline_variant: str | None = None,
    candidate_variant: str | None = None,
) -> dict[str, Any]:
    """Return overall deltas and aligned sample details for two saved runs."""
    report = compare_evaluations(baseline, candidate, baseline_variant, candidate_variant)
    base = _variant(baseline, baseline_variant)
    new = _variant(candidate, candidate_variant)
    base_rows = _rows_by_id(base)
    new_rows = _rows_by_id(new)
    shared_ids = base_rows.keys() & new_rows.keys()
    base_passed = sum(bool(row.get("passed")) for row in base_rows.values())
    new_passed = sum(bool(row.get("passed")) for row in new_rows.values())
    base_rate = base_passed / len(base_rows) if base_rows else 0.0
    new_rate = new_passed / len(new_rows) if new_rows else 0.0
    base_average = _average_score(base_rows.values())
    new_average = _average_score(new_rows.values())
    shared_base_average = _average_score(base_rows[case_id] for case_id in shared_ids)
    shared_new_average = _average_score(new_rows[case_id] for case_id in shared_ids)
    report.update({
        "sample_counts": {
            "baseline": len(base_rows),
            "candidate": len(new_rows),
            "shared": len(shared_ids),
            "baseline_only": len(base_rows) - len(shared_ids),
            "candidate_only": len(new_rows) - len(shared_ids),
        },
        "baseline_passed_cases": base_passed,
        "candidate_passed_cases": new_passed,
        "baseline_pass_rate": round(base_rate, 4),
        "candidate_pass_rate": round(new_rate, 4),
        "pass_rate_delta": round(new_rate - base_rate, 4),
        "baseline_average_score": round(base_average, 4),
        "candidate_average_score": round(new_average, 4),
        "shared_baseline_average_score": round(shared_base_average, 4),
        "shared_candidate_average_score": round(shared_new_average, 4),
        "average_score_delta": round(shared_new_average - shared_base_average, 4),
    })
    for case in report["cases"]:
        old_row = base_rows.get(case["case_id"], {})
        new_row = new_rows.get(case["case_id"], {})
        if old_row and not new_row:
            case["status"] = "missing_candidate"
        elif new_row and not old_row:
            case["status"] = "candidate_only"
        case["is_regression"] = case["status"] == "regression" or (
            case["status"] == "missing_candidate" and case.get("base_passed", False)
        )
        old_case = old_row.get("case") if isinstance(old_row.get("case"), dict) else old_row
        new_case = new_row.get("case") if isinstance(new_row.get("case"), dict) else new_row
        case.update({
            "base_input": old_case.get("input", ""),
            "candidate_input": new_case.get("input", ""),
            "base_expected": old_case.get("expected", ""),
            "candidate_expected": new_case.get("expected", ""),
        })
    report["counts"].update({
        "regressions": sum(case["is_regression"] for case in report["cases"]),
        "improvements": sum(case["status"] == "improvement" for case in report["cases"]),
        "unchanged": sum(case["status"] == "unchanged" for case in report["cases"]),
        "missing_candidates": sum(case["status"] == "missing_candidate" for case in report["cases"]),
        "candidate_only": sum(case["status"] == "candidate_only" for case in report["cases"]),
    })
    return report


def filter_cases(report: dict[str, Any], regressions_only: bool = False) -> list[dict[str, Any]]:
    """Return all samples, or regressions including passed samples absent from the candidate."""
    cases = report.get("cases", [])
    return [case for case in cases if not regressions_only or case.get("is_regression")]


def render_csv(report: dict[str, Any], regressions_only: bool = False) -> str:
    """Render sample-level comparison rows as Simplified Chinese CSV."""
    output = StringIO(newline="")
    columns = (
        ("案例 ID", "case_id"),
        ("变化", "status"),
        ("旧版评分", "base_score"),
        ("新版评分", "candidate_score"),
        ("评分变化", "score_delta"),
        ("旧版通过", "base_passed"),
        ("新版通过", "candidate_passed"),
        ("旧版回答", "base_response"),
        ("新版回答", "candidate_response"),
        ("基线输入", "base_input"),
        ("候选输入", "candidate_input"),
        ("基线期望", "base_expected"),
        ("候选期望", "candidate_expected"),
    )
    writer = csv.writer(output)
    writer.writerow([label for label, _ in columns])
    for case in filter_cases(report, regressions_only):
        row = []
        for _, key in columns:
            value = case.get(key, "")
            if key == "status":
                value = {
                    "regression": "退步", "improvement": "提升", "unchanged": "不变",
                    "missing_candidate": "新版缺失", "candidate_only": "新版新增",
                }.get(value, value)
            row.append(_csv_value(value))
        writer.writerow(row)
    return output.getvalue()


def _variant(evaluation: dict[str, Any], name: str | None) -> dict[str, Any]:
    variants = evaluation.get("variants", [])
    if name:
        return next(item for item in variants if item.get("name") == name)
    return variants[0]


def _rows_by_id(variant: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        row["case_id"]: row
        for row in variant.get("rows", [])
        if isinstance(row, dict) and isinstance(row.get("case_id"), str)
    }


def _average_score(rows: Any) -> float:
    scores = []
    for row in rows:
        checks = row.get("checks") or []
        scores.append(sum(bool(check.get("passed")) for check in checks) / len(checks) if checks else float(bool(row.get("passed"))))
    return sum(scores) / len(scores) if scores else 0.0


def _csv_value(value: Any) -> Any:
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, bool):
        return "是" if value else "否"
    return value


__all__ = ["build_report", "filter_cases", "render_csv"]
