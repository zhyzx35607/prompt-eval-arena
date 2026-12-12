from prompt_eval_arena.experiment_scorecard import build_scorecard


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
