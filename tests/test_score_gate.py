import pytest

from prompt_arena.score_gate import evaluate_score_gate


def _row(case_id, expected_check_count, check_outcomes, passed, error=None):
    row = {
        "case_id": case_id,
        "case": {
            "id": case_id,
            "input": f"Input for {case_id}",
            "checks": [
                {"type": "contains", "expected": "answer"}
                for _ in range(expected_check_count)
            ],
        },
        "checks": [
            {"type": "contains", "passed": outcome}
            for outcome in check_outcomes
        ],
        "passed": passed,
    }
    if error is not None:
        row["error"] = error
    return row


def _evaluation():
    return {
        "variants": [
            {
                "name": "Concise",
                "rows": [
                    _row("case-1", 3, [True, True, False], False),
                    _row("case-2", 1, [False], False),
                ],
            },
            {
                "name": "Detailed",
                "rows": [
                    _row("case-1", 1, [True], True),
                    _row("case-2", 1, [], False, error="provider unavailable"),
                ],
            },
        ],
    }


def test_score_gate_averages_sample_scores_and_row_pass_rate_across_variants():
    result = evaluate_score_gate(_evaluation(), minimum_score=0.4, minimum_pass_rate=0.2)

    assert result["score"] == pytest.approx(5 / 12)
    assert result["pass_rate"] == 0.25
    assert result["variant_count"] == 2
    assert result["row_count"] == 4
    assert result["check_count"] == 6
    assert result["passed"] is True


def test_score_gate_does_not_weight_samples_by_their_check_count():
    evaluation = {
        "variants": [{
            "rows": [
                _row("many-checks", 3, [True, True, True], True),
                _row("one-check", 1, [False], False),
            ],
        }],
    }

    result = evaluate_score_gate(evaluation, minimum_score=0.5, minimum_pass_rate=0.5)

    assert result["score"] == 0.5
    assert result["passed"] is True


def test_score_gate_passes_when_both_metrics_equal_their_thresholds():
    result = evaluate_score_gate(_evaluation(), minimum_score=5 / 12, minimum_pass_rate=0.25)

    assert result["score"] == pytest.approx(5 / 12)
    assert result["pass_rate"] == 0.25
    assert result["passed"] is True


@pytest.mark.parametrize(
    ("minimum_score", "minimum_pass_rate"),
    [(0.51, 0.25), (0.5, 0.26)],
)
def test_score_gate_fails_when_either_metric_is_below_its_threshold(
    minimum_score, minimum_pass_rate,
):
    result = evaluate_score_gate(
        _evaluation(),
        minimum_score=minimum_score,
        minimum_pass_rate=minimum_pass_rate,
    )

    assert result["passed"] is False


@pytest.mark.parametrize(
    ("evaluation", "minimum_score", "minimum_pass_rate"),
    [
        ({}, 0.5, 0.5),
        ({"variants": []}, 0.5, 0.5),
        (
            {"variants": [{"rows": [{"case": {"checks": []}, "checks": []}]}]},
            0.5,
            0.5,
        ),
        (
            {"variants": [{"rows": [{"case": {}, "checks": [], "passed": False}]}]},
            0.5,
            0.5,
        ),
        (_evaluation(), None, 0.5),
        (_evaluation(), 0.5, 1.1),
    ],
)
def test_score_gate_rejects_invalid_or_missing_metric_inputs_in_chinese(
    evaluation, minimum_score, minimum_pass_rate,
):
    with pytest.raises(ValueError) as error:
        evaluate_score_gate(evaluation, minimum_score, minimum_pass_rate)

    assert any("\u4e00" <= character <= "\u9fff" for character in str(error.value))
