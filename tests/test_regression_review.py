import pytest

from prompt_eval_arena.regression_review import build_review, export_markdown, filter_review


def _evaluation(identifier, name, rows):
    return {
        "id": identifier,
        "name": name,
        "dataset_id": "invoice-data",
        "model": "example-model",
        "variants": [{"name": f"{name} prompt", "rows": rows}],
    }


def _row(case_id, passed, response, *, input_value=None, expected=None, error=None, checks=None):
    return {
        "case_id": case_id,
        "input": input_value or f"question {case_id}",
        "expected": expected or f"reference {case_id}",
        "response": response,
        "checks": checks if checks is not None else [{"passed": result} for result in passed],
        **({"error": error} if error else {}),
    }


def test_build_review_scores_and_sorts_aligned_samples_and_exports_markdown():
    baseline = _evaluation("run-base-id", "Release baseline", [
        _row("decline-small", [True, True], "old small"),
        _row("improve", [False, False], "old fail"),
        _row("decline-large", [True, True], "old strong"),
        _row("tie", [True, False], "same"),
        _row("baseline-only", [True], "old only"),
        _row("missing-checks", [True], "missing baseline checks", checks=[]),
    ])
    candidate = _evaluation("run-candidate-id", "Release candidate", [
        _row("tie", [True, False], "same"),
        _row("decline-small", [True, False], "new small"),
        _row("decline-large", [False, False], "new weak"),
        _row("improve", [True, True], "new pass"),
        _row("candidate-only", [True], "new only"),
        _row("missing-checks", [False], "missing candidate checks", checks=[]),
    ])

    review = build_review(baseline, candidate)

    assert review["summary"]["total_samples"] == 7
    assert review["summary"]["counts"] == {
        "total": 7,
        "改进": 1,
        "退步": 2,
        "持平": 1,
        "无法比较": 3,
    }
    samples = {sample["case_id"]: sample for sample in review["samples"]}
    assert [sample["case_id"] for sample in review["samples"][:2]] == ["decline-large", "decline-small"]
    assert samples["decline-large"]["score_delta"] == -100
    assert samples["decline-small"]["score_delta"] == -50
    assert samples["improve"]["status"] == "改进"
    assert samples["tie"]["status"] == "持平"
    assert samples["tie"]["diff"] == [{"kind": "equal", "text": "same"}]
    assert samples["baseline-only"]["status"] == "无法比较"
    assert samples["candidate-only"]["status"] == "无法比较"
    assert samples["baseline-only"]["diff"] == []
    assert samples["candidate-only"]["diff"] == []
    assert samples["missing-checks"]["status"] == "无法比较"
    assert samples["missing-checks"]["baseline_score"] is None
    assert samples["missing-checks"]["candidate_score"] is None
    assert samples["decline-small"]["question"] == "question decline-small"
    assert samples["decline-small"]["reference"] == "reference decline-small"

    filtered = filter_review(review)
    assert {sample["case_id"] for sample in filtered["samples"]} == {"decline-large", "decline-small"}
    markdown = export_markdown(review)
    assert "Release baseline" in markdown
    assert "run-base-id" in markdown
    assert "run-candidate-id" in markdown
    assert "decline-large" in markdown
    assert "old strong" in markdown
    assert "new weak" in markdown
    assert "candidate-only" not in markdown


def test_errors_and_invalid_check_results_are_incomparable_not_zero_scores():
    baseline = _evaluation("base", "Base", [
        _row("run-error", [True], "old", error="provider error"),
        _row("non-boolean", [True], "old", checks=[{"passed": 1}]),
    ])
    candidate = _evaluation("candidate", "Candidate", [
        _row("run-error", [False], "new"),
        _row("non-boolean", [False], "new"),
    ])

    review = build_review(baseline, candidate)

    assert all(sample["status"] == "无法比较" for sample in review["samples"])
    assert all(sample["baseline_score"] is None for sample in review["samples"])
    assert all(sample["score_delta"] is None for sample in review["samples"])
    samples = {sample["case_id"]: sample for sample in review["samples"]}
    assert samples["run-error"]["diff"] == []


def test_build_review_diffs_chinese_responses_character_by_character():
    baseline = _evaluation("base", "Base", [_row("answer", [True], "答案是四十二")])
    candidate = _evaluation("candidate", "Candidate", [_row("answer", [True], "答案是四十三")])

    review = build_review(baseline, candidate)

    sample = review["samples"][0]
    assert sample["diff"] == [
        {"kind": "equal", "text": "答案是四十"},
        {"kind": "removed", "text": "二"},
        {"kind": "added", "text": "三"},
    ]


def test_build_review_rejects_different_datasets():
    baseline = _evaluation("base", "Base", [_row("case-1", [True], "old")])
    candidate = _evaluation("candidate", "Candidate", [_row("case-1", [True], "new")])
    candidate["dataset_id"] = "different-dataset"

    with pytest.raises(ValueError, match="同一数据集"):
        build_review(baseline, candidate)
