from copy import deepcopy

import pytest

from prompt_eval_arena.prompt_comparison import (
    build_prompt_comparison,
    select_regression_case_snapshots,
)


def _snapshot(case_id):
    return {
        "id": case_id,
        "input": {"text": f"question {case_id}"},
        "expected": f"answer {case_id}",
        "checks": [{"type": "exact", "value": f"answer {case_id}"}],
    }


def _row(case_id, outcomes, *, case=None, error=None):
    snapshot = case if case is not None else _snapshot(case_id)
    row = {
        "case_id": case_id,
        "case": deepcopy(snapshot),
        "input": snapshot["input"],
        "expected": snapshot["expected"],
        "checks": [{"passed": passed} for passed in outcomes],
    }
    if error is not None:
        row["error"] = error
    return row


def _evaluation(baseline_rows, candidate_rows):
    return {
        "variants": [
            {"name": "baseline", "rows": baseline_rows},
            {"name": "candidate", "rows": candidate_rows},
        ]
    }


def test_build_prompt_comparison_aligns_rows_scores_and_preserves_inputs():
    baseline_rows = [
        _row("regression", [True, True]),
        _row("improvement", [False, False]),
        _row("unchanged", [True, False]),
        _row("partial-improvement", [True, False]),
    ]
    candidate_rows = [
        _row("partial-improvement", [True, True, False, False]),
        _row("unchanged", [True, False]),
        _row("improvement", [True, False]),
        _row("regression", [True, False]),
    ]
    evaluation = _evaluation(baseline_rows, candidate_rows)
    original = deepcopy(evaluation)

    comparison = build_prompt_comparison(evaluation)

    assert comparison["baseline"] == "baseline"
    assert comparison["candidate"] == "candidate"
    assert [case["case_id"] for case in comparison["cases"]] == [
        "regression", "improvement", "unchanged", "partial-improvement",
    ]
    cases = {case["case_id"]: case for case in comparison["cases"]}
    assert cases["regression"]["baseline_score"] == 100
    assert cases["regression"]["candidate_score"] == 50
    assert cases["regression"]["change"] == -50
    assert cases["regression"]["status"] == "regression"
    assert cases["improvement"]["change"] == 50
    assert cases["improvement"]["status"] == "improvement"
    assert cases["unchanged"]["change"] == 0
    assert cases["unchanged"]["status"] == "unchanged"
    assert cases["partial-improvement"]["baseline_score"] == 50
    assert cases["partial-improvement"]["candidate_score"] == 50
    assert cases["partial-improvement"]["status"] == "unchanged"
    assert comparison["summary"] == {
        "regression": 1, "improvement": 1, "unchanged": 2, "unavailable": 0,
    }
    assert evaluation == original


def test_unavailable_cases_include_missing_error_empty_and_mismatched_snapshots():
    changed_snapshot = _snapshot("snapshot-mismatch")
    changed_snapshot["input"] = {"text": "a different question"}
    evaluation = _evaluation(
        [
            _row("missing-candidate", [True]),
            _row("error", [True], error="provider failed"),
            _row("empty-checks", []),
            _row("snapshot-mismatch", [True]),
            _row("missing-checks", [True]),
        ],
        [
            _row("snapshot-mismatch", [False], case=changed_snapshot),
            _row("empty-checks", [True]),
            _row("error", [False]),
            _row("missing-checks", [False]),
            _row("candidate-only", [True]),
        ],
    )
    evaluation["variants"][0]["rows"][-1].pop("checks")

    comparison = build_prompt_comparison(evaluation)

    cases = {case["case_id"]: case for case in comparison["cases"]}
    assert cases["missing-candidate"]["reason"] == "missing_candidate"
    assert cases["candidate-only"]["reason"] == "missing_baseline"
    assert cases["error"]["reason"] == "evaluation_error"
    assert cases["empty-checks"]["reason"] == "invalid_checks"
    assert cases["snapshot-mismatch"]["reason"] == "snapshot_mismatch"
    assert cases["missing-checks"]["reason"] == "invalid_checks"
    assert all(case["status"] == "unavailable" for case in cases.values())
    assert all(case["change"] is None for case in cases.values())
    assert comparison["summary"] == {
        "regression": 0, "improvement": 0, "unchanged": 0, "unavailable": 6,
    }


def test_build_prompt_comparison_selects_requested_variants():
    evaluation = _evaluation([_row("case", [True])], [_row("case", [False])])
    evaluation["variants"].append({"name": "third", "rows": [_row("case", [True])]})

    comparison = build_prompt_comparison(evaluation, "candidate", "third")

    assert comparison["baseline"] == "candidate"
    assert comparison["candidate"] == "third"
    assert comparison["cases"][0]["status"] == "improvement"


@pytest.mark.parametrize(
    ("evaluation", "baseline", "candidate"),
    [
        (None, None, None),
        ({"variants": []}, None, None),
        ({"variants": [{"name": "only", "rows": []}]}, None, None),
        (_evaluation([], []), "baseline", "baseline"),
        (_evaluation([], []), "missing", "candidate"),
        (_evaluation([], []), 1, "candidate"),
        ({"variants": [{"name": "base", "rows": []}, {"name": "candidate"}]}, None, None),
    ],
)
def test_build_prompt_comparison_rejects_invalid_input(evaluation, baseline, candidate):
    with pytest.raises(ValueError):
        build_prompt_comparison(evaluation, baseline, candidate)


def test_build_prompt_comparison_rejects_duplicate_case_ids():
    evaluation = _evaluation(
        [_row("duplicate", [True]), _row("duplicate", [False])],
        [_row("duplicate", [True])],
    )

    with pytest.raises(ValueError, match="样本编号重复"):
        build_prompt_comparison(evaluation)


def test_select_regression_case_snapshots_preserves_exact_candidate_cases_and_deduplicates_ids():
    baseline_row = _row("regression", [True, True])
    candidate_row = _row("regression", [True, False])
    candidate_row["case"]["custom"] = {"preserved": [1, 2]}
    evaluation = _evaluation([baseline_row], [candidate_row])

    cases = select_regression_case_snapshots(
        evaluation, "baseline", "candidate", ["regression", "regression"],
    )

    assert cases == [candidate_row["case"]]
    assert cases[0] is not candidate_row["case"]
    assert cases[0]["input"] is not candidate_row["case"]["input"]
    assert cases[0]["checks"] == candidate_row["case"]["checks"]
    assert cases[0]["custom"] == {"preserved": [1, 2]}


@pytest.mark.parametrize(
    ("case_ids", "message"),
    [
        ([], "请选择至少一个回归样本"),
        (["unknown"], "不属于本次提示词比较"),
        (["unchanged"], "只能选择比较结果中的回归样本"),
    ],
)
def test_select_regression_case_snapshots_rejects_invalid_selections(case_ids, message):
    evaluation = _evaluation(
        [_row("regression", [True, True]), _row("unchanged", [True])],
        [_row("regression", [True, False]), _row("unchanged", [True])],
    )

    with pytest.raises(ValueError, match=message):
        select_regression_case_snapshots(evaluation, "baseline", "candidate", case_ids)


def test_select_regression_case_snapshots_requires_original_candidate_snapshot():
    baseline_row = _row("regression", [True, True])
    candidate_row = _row("regression", [True, False])
    baseline_row.pop("case")
    candidate_row.pop("case")
    evaluation = _evaluation([baseline_row], [candidate_row])

    with pytest.raises(ValueError, match="缺少原始数据集快照"):
        select_regression_case_snapshots(evaluation, "baseline", "candidate", ["regression"])
