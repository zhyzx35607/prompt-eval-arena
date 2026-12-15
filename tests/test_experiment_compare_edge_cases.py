import csv
from copy import deepcopy
from io import StringIO

import pytest

from prompt_eval_arena.experiment_compare import build_comparison, export_csv, filter_comparison


def _evaluation(identifier, rows, *, variant_name="Prompt", dataset_id="dataset"):
    return {
        "id": identifier,
        "dataset_id": dataset_id,
        "model": "test-model",
        "variants": [{"name": variant_name, "rows": rows}],
    }


def _row(case_id, *, response="answer", passed=False, checks=None, **extra):
    row = {
        "case_id": case_id,
        "input": f"input-{case_id}",
        "expected": f"expected-{case_id}",
        "response": response,
        "passed": passed,
        "checks": checks if checks is not None else [{"passed": passed}],
    }
    row.update(extra)
    return row


def test_added_and_removed_samples_are_aligned_and_export_with_empty_sides():
    baseline = _evaluation("before", [
        _row("shared", response="same", passed=True),
        _row("removed", response="gone", passed=True),
    ])
    candidate = _evaluation("after", [
        _row("shared", response="same", passed=True),
        _row("added", response="bad", checks=[{"passed": False}]),
    ])

    comparison = build_comparison(baseline, candidate, candidate_categories={"added": "格式错误"})
    samples = {sample["case_id"]: sample for sample in comparison["samples"]}
    summary = comparison["summary"]

    assert summary["total_cases"] == 3
    assert summary["matched_cases"] == 1
    assert summary["added_cases"] == 1
    assert summary["removed_cases"] == 1
    assert summary["new_failures"] == 1
    assert samples["added"]["status"] == "新增样本"
    assert samples["added"]["new_failure"]
    assert samples["added"]["baseline"] is None
    assert samples["removed"]["status"] == "移除样本"
    assert not samples["removed"]["new_failure"]
    assert samples["removed"]["candidate"] is None

    answer_rows = filter_comparison(comparison, "answer")["samples"]
    assert {sample["case_id"] for sample in answer_rows} == {"added", "removed"}
    category_rows = filter_comparison(comparison, "failure_category")["samples"]
    assert [sample["case_id"] for sample in category_rows] == ["added"]

    exported = list(csv.DictReader(StringIO(export_csv(comparison))))
    added = next(row for row in exported if row["样本编号"] == "added")
    removed = next(row for row in exported if row["样本编号"] == "removed")
    assert added["基线评分"] == ""
    assert added["候选评分"] == "0.0"
    assert added["候选失败类别"] == "格式错误"
    assert removed["候选评分"] == ""
    assert removed["基线回答"] == "gone"


def test_failure_categories_use_assignments_row_metadata_and_check_definitions():
    baseline_rows = [
        _row(
            "criterion",
            checks=[{"passed": False}, {"passed": False}],
            case={
                "id": "criterion",
                "input": "input-criterion",
                "expected": "expected-criterion",
                "checks": [{"title": "格式"}, {"name": "事实"}],
            },
        ),
        _row(
            "row-label",
            checks=[{"passed": False}],
            failure_categories=["人工分类", "人工分类"],
            case={"category": "人工分类"},
        ),
        _row("error", checks=[], error="request timed out"),
        _row("unknown", checks=[{"passed": False}]),
    ]
    candidate_rows = deepcopy(baseline_rows)
    candidate_rows[1]["failure_categories"] = []
    candidate_rows[1]["failure_category"] = "系统分类"

    comparison = build_comparison(
        _evaluation("before", baseline_rows),
        _evaluation("after", candidate_rows),
        baseline_categories={"criterion": "人工复核"},
    )
    samples = {sample["case_id"]: sample for sample in comparison["samples"]}

    assert samples["criterion"]["baseline"]["failure_categories"] == ["人工复核"]
    assert samples["criterion"]["candidate"]["failure_categories"] == ["格式", "事实"]
    assert samples["row-label"]["baseline"]["failure_categories"] == ["人工分类"]
    assert samples["row-label"]["candidate"]["failure_categories"] == ["系统分类"]
    assert samples["error"]["baseline"]["failure_categories"] == ["运行错误"]
    assert samples["unknown"]["baseline"]["failure_categories"] == ["未分类"]
    assert comparison["summary"]["failure_category_changes"] == 2
    assert [sample["case_id"] for sample in filter_comparison(comparison, "failure_category")["samples"]] == [
        "criterion", "row-label"
    ]


def test_empty_invalid_and_error_checks_have_deterministic_scores():
    rows = [
        _row("empty-pass", passed=True, checks=[]),
        _row("empty-fail", passed=False, checks=[]),
        _row("invalid-check", passed=True, checks=[{"passed": "yes"}]),
        _row("non-dict-check", passed=True, checks=["not a check"]),
        _row("error", passed=True, checks=[{"passed": True}], error="provider unavailable"),
    ]
    comparison = build_comparison(_evaluation("before", rows), _evaluation("after", deepcopy(rows)))
    sides = {
        sample["case_id"]: sample["baseline"] for sample in comparison["samples"]
    }

    assert sides["empty-pass"]["passed"] and sides["empty-pass"]["score"] == 100.0
    assert not sides["empty-fail"]["passed"] and sides["empty-fail"]["score"] == 0.0
    assert not sides["invalid-check"]["passed"] and sides["invalid-check"]["score"] == 0.0
    assert sides["non-dict-check"]["passed"] and sides["non-dict-check"]["score"] == 100.0
    assert not sides["error"]["passed"] and sides["error"]["score"] == 0.0
    assert sides["error"]["failure_categories"] == ["运行错误"]


def test_human_ratings_override_checks_without_mutating_evaluations():
    baseline_row = _row("case", response="same", checks=[{"passed": False}])
    candidate_row = _row("case", response="same", checks=[{"passed": False}])
    baseline = _evaluation("before", [baseline_row])
    candidate = _evaluation("after", [candidate_row])
    rated = build_comparison(
        baseline,
        candidate,
        baseline_ratings=[{"variant_name": "Prompt", "case_id": "case", "check_index": 0}],
        candidate_ratings=[
            {"variant_name": "Prompt", "case_id": "case", "check_index": 0, "human_passed": True},
            {"variant_name": "Other", "case_id": "case", "check_index": 0, "human_passed": False},
            {"variant_name": "Prompt", "case_id": "case", "check_index": 1},
        ],
    )
    sample = rated["samples"][0]

    assert sample["baseline"]["passed"] is False
    assert sample["candidate"]["passed"] is True
    assert sample["candidate"]["score"] == 100.0
    assert sample["score_delta"] == 100.0
    assert sample["new_failure"] is False
    assert baseline_row["checks"][0]["passed"] is False
    assert candidate_row["checks"][0]["passed"] is False


def test_comparison_rejects_ambiguous_or_invalid_inputs():
    baseline = _evaluation("before", [_row("case", passed=True)])
    candidate = _evaluation("after", [_row("case", passed=True)])

    with pytest.raises(ValueError, match="多个提示词版本"):
        build_comparison(
            {
                **baseline,
                "variants": [baseline["variants"][0], {"name": "Other", "rows": [_row("case", passed=True)]}],
            },
            candidate,
        )
    with pytest.raises(ValueError, match="找不到基线实验"):
        build_comparison(baseline, candidate, baseline_variant="Missing")
    with pytest.raises(ValueError, match="样本编号重复"):
        build_comparison(
            _evaluation("duplicate", [_row("case", passed=True), _row("case", passed=False)]),
            candidate,
        )
    with pytest.raises(ValueError, match="没有可对齐"):
        build_comparison(baseline, _evaluation("other", [_row("different", passed=True)]))
    with pytest.raises(ValueError, match="筛选类型"):
        filter_comparison(build_comparison(baseline, candidate), "invalid")

