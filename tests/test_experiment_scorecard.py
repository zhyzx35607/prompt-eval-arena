from prompt_eval_arena.experiment_scorecard import build_model_tag_aggregation, build_scorecard
from prompt_eval_arena.judge_calibration import JudgeCalibrationStore


def test_multitag_scorecard_reflects_human_check_rating():
    evaluation = {
        "id": "123e4567-e89b-12d3-a456-426614174000",
        "variants": [{
            "name": "候选提示词",
            "rows": [
                {"case_id": "完整回答", "tags": ["完整性", "中文表达"], "input": "问题一",
                 "expected": "答案一", "response": "答案一", "checks": [{"passed": True}]},
                {"case_id": "事实错误", "tags": ["事实准确", "中文表达"], "input": "问题二",
                 "expected": "答案二", "response": "错误答案", "checks": [{"passed": False}]},
            ],
        }],
    }

    before = build_scorecard(
        evaluation,
        variant_name="候选提示词",
        error_categories={"事实错误": "事实错误", "完整回答": "遗漏要求"},
    )
    reviewed = build_scorecard(evaluation, [{
        "variant_name": "候选提示词", "case_id": "事实错误", "check_index": 0, "human_passed": True,
    }], variant_name="候选提示词")

    assert before["overall"]["score"] == 50
    assert before["overall"]["sample_count"] == 2
    assert before["overall"]["failed_samples"] == 1
    assert before["overall"]["reviewed_samples"] == 0
    dimensions = {item["name"]: item for item in before["dimensions"]}
    assert dimensions["中文表达"]["sample_count"] == 2
    assert dimensions["中文表达"]["case_ids"] == ["完整回答", "事实错误"]
    assert dimensions["中文表达"]["score"] == 50
    assert dimensions["事实准确"]["case_ids"] == ["事实错误"]
    assert dimensions["事实准确"]["representative_failures"][0]["case_id"] == "事实错误"
    assert next(item for item in before["samples"] if item["case_id"] == "事实错误")["error_category"] == "事实错误"

    assert reviewed["overall"]["score"] == 100
    assert reviewed["overall"]["passed_samples"] == 2
    assert reviewed["overall"]["reviewed_samples"] == 1
    reviewed_dimensions = {item["name"]: item for item in reviewed["dimensions"]}
    assert reviewed_dimensions["事实准确"]["score"] == 100
    assert reviewed_dimensions["事实准确"]["failed_samples"] == 0
    assert reviewed_dimensions["事实准确"]["representative_failures"] == []
    sample = next(item for item in reviewed["samples"] if item["case_id"] == "事实错误")
    assert sample["passed"] is True
    assert sample["reviewed_check_count"] == 1


def test_revising_human_rating_restores_all_tag_scores_and_keeps_other_failures(tmp_path):
    evaluation = {
        "id": "123e4567-e89b-12d3-a456-426614174000",
        "variants": [{
            "name": "候选提示词",
            "rows": [
                {"case_id": "译名", "tags": ["事实准确", "中文表达"],
                 "checks": [{"passed": True}, {"passed": True}]},
                {"case_id": "病句", "tags": ["中文表达"], "checks": [{"passed": False}]},
            ],
        }],
    }
    store = JudgeCalibrationStore(tmp_path)

    def rate(human_passed):
        store.save_rating(evaluation["id"], "候选提示词", "译名", 0, human_passed)
        return build_scorecard(evaluation, store.list_ratings(evaluation["id"]))

    def dimensions(card):
        return {
            item["name"]: (item["score"], [row["case_id"] for row in item["representative_failures"]])
            for item in card["dimensions"]
        }

    rejected = rate(False)
    restored = rate(True)

    assert rejected["overall"]["score"] == 25
    assert restored["overall"]["score"] == 50
    assert restored["overall"]["reviewed_samples"] == 1
    assert dimensions(rejected) == {"事实准确": (50, ["译名"]), "中文表达": (25, ["病句", "译名"])}
    assert dimensions(restored) == {"事实准确": (100, []), "中文表达": (50, ["病句"])}
    unrelated = next(row for row in rejected["samples"] if row["case_id"] == "病句")
    assert unrelated in restored["samples"]


def test_model_tag_aggregation_combines_evaluations_and_compares_baseline():
    current = {
        "id": "current-1",
        "created_at": "2026-12-15T10:00:00+00:00",
        "variants": [
            {
                "name": "候选提示词",
                "model": "model-a",
                "rows": [
                    {"case_id": "current-1", "tags": ["检索", "引用"], "input": "问一",
                     "response": "答一", "checks": [{"passed": True}]},
                    {"case_id": "current-2", "tags": ["检索"], "input": "问二",
                     "response": "答二", "checks": [{"passed": False}]},
                ],
            },
            {
                "name": "另一提示词",
                "model": "model-b",
                "rows": [
                    {"case_id": "unclassified", "input": "问三", "response": "答三",
                     "checks": [{"passed": True}]},
                ],
            },
        ],
    }
    current_second = {
        "id": "current-2",
        "created_at": "2026-12-16T10:00:00+00:00",
        "variants": [{
            "name": "候选提示词",
            "model": "model-a",
            "rows": [{"case_id": "current-3", "tags": ["检索"], "checks": [{"passed": True}]}],
        }],
    }
    baseline = {
        "id": "baseline-1",
        "created_at": "2026-12-01T10:00:00+00:00",
        "variants": [{
            "name": "候选提示词",
            "model": "model-a",
            "rows": [{"case_id": "old-failure", "tags": ["检索"], "checks": [{"passed": False}]}],
        }],
    }

    result = build_model_tag_aggregation(
        [current, current_second],
        baseline,
        current_ratings={"current-1": [{
            "variant_name": "候选提示词", "case_id": "current-2", "check_index": 0,
            "human_passed": True,
        }]},
        current_categories={"current-1": {("候选提示词", "current-2"): "人工归类"}},
    )
    groups = {(item["model"], item["variant_name"], item["tag"]): item for item in result["groups"]}

    retrieval = groups[("model-a", "候选提示词", "检索")]
    assert retrieval["current"]["sample_count"] == 3
    assert retrieval["current"]["score"] == 100
    assert retrieval["current"]["pass_rate"] == 1
    assert retrieval["current"]["case_ids"] == ["current-1", "current-2", "current-3"]
    assert retrieval["baseline"]["case_ids"] == ["old-failure"]
    assert retrieval["change"] == {
        "score_delta": 100,
        "pass_rate_delta": 1,
        "failed_samples_delta": -1,
    }
    reviewed_case = next(row for row in retrieval["current"]["cases"] if row["case_id"] == "current-2")
    assert reviewed_case["reviewed_check_count"] == 1
    assert reviewed_case["error_category"] == "人工归类"
    assert reviewed_case["evaluation_id"] == "current-1"
    assert reviewed_case["variant_name"] == "候选提示词"
    assert reviewed_case["model"] == "model-a"

    reference = groups[("model-a", "候选提示词", "引用")]
    assert reference["current"]["case_ids"] == ["current-1"]
    assert reference["baseline"]["sample_count"] == 0
    assert reference["change"]["score_delta"] is None

    unclassified = groups[("model-b", "另一提示词", "未分类")]
    assert unclassified["current"]["case_ids"] == ["unclassified"]
    assert unclassified["current"]["cases"][0]["tags"] == ["未分类"]


def test_model_tag_aggregation_applies_model_and_tag_filters():
    evaluation = {
        "id": "filter-test",
        "variants": [{
            "name": "v1",
            "model": "model-a",
            "rows": [{"case_id": "case-1", "tags": ["tag-a", "tag-b"], "passed": True}],
        }],
    }

    result = build_model_tag_aggregation(evaluation, tag="tag-a", model="model-a")

    assert len(result["groups"]) == 1
    assert result["groups"][0]["tag"] == "tag-a"
    assert result["groups"][0]["model"] == "model-a"


def test_scorecard_distinguishes_judging_failures_from_execution_errors_without_dropping_errors():
    evaluation = {
        "id": "scenario-counts",
        "variants": [{
            "name": "候选提示词",
            "model": "model-a",
            "rows": [
                {"case_id": "passed", "tags": ["中文表达"], "checks": [{"passed": True}]},
                {"case_id": "judge-failed", "tags": ["中文表达"], "checks": [{"passed": False}]},
                {"case_id": "execution-error", "tags": ["中文表达"], "error": "请求超时"},
                {"case_id": "missing-checks", "tags": ["中文表达"], "checks": [], "passed": True},
                {"case_id": "invalid-checks", "tags": ["中文表达"], "checks": [{"passed": "false"}]},
            ],
        }],
    }

    scorecard = build_scorecard(evaluation)
    overall = scorecard["overall"]
    dimension = scorecard["dimensions"][0]

    assert overall["sample_count"] == 5
    assert overall["question_count"] == 5
    assert overall["valid_score_count"] == 2
    assert overall["missing_score_count"] == 3
    assert overall["score"] == 50
    assert overall["passed_samples"] == 2
    assert overall["failed_samples"] == 3
    assert overall["judging_failure_samples"] == 2
    assert overall["execution_error_samples"] == 1
    assert dimension["sample_count"] == 5
    assert dimension["question_count"] == 5
    assert dimension["valid_score_count"] == 2
    assert dimension["missing_score_count"] == 3
    assert dimension["score"] == 50
    assert dimension["judging_failure_samples"] == 2
    assert dimension["execution_error_samples"] == 1

    fallback_sample = next(row for row in scorecard["samples"] if row["case_id"] == "missing-checks")
    assert fallback_sample["passed"] is True
    assert fallback_sample["has_valid_score"] is False

    aggregation = build_model_tag_aggregation(evaluation)
    summary = aggregation["groups"][0]["current"]
    assert summary["sample_count"] == 5
    assert summary["question_count"] == 5
    assert summary["valid_score_count"] == 2
    assert summary["missing_score_count"] == 3
    assert summary["score"] == 50
    assert summary["failed_samples"] == 3
    assert summary["judging_failure_samples"] == 2
    assert summary["execution_error_samples"] == 1


def test_scorecard_leaves_score_unavailable_when_no_sample_has_valid_checks():
    evaluation = {
        "id": "no-valid-scores",
        "variants": [{
            "name": "提示词甲",
            "model": "model-a",
            "rows": [
                {"case_id": "missing-checks", "tags": ["写作"], "checks": []},
                {"case_id": "execution-error", "tags": ["写作"], "error": "请求超时"},
            ],
        }],
    }

    scorecard = build_scorecard(evaluation)
    dimension = scorecard["dimensions"][0]

    assert scorecard["overall"]["valid_score_count"] == 0
    assert scorecard["overall"]["missing_score_count"] == 2
    assert scorecard["overall"]["score"] is None
    assert scorecard["overall"]["score_rate"] is None
    assert dimension["score"] is None
    assert all(not sample["has_valid_score"] for sample in scorecard["samples"])

    aggregation = build_model_tag_aggregation(evaluation)
    current = aggregation["groups"][0]["current"]
    assert current["score"] is None
    assert current["valid_score_count"] == 0
