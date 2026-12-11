import pytest

from prompt_arena.runner import load_cases
from prompt_eval_arena.failure_workbench import (
    build_repair_cases,
    dataset_path,
    list_datasets,
    load_dataset,
    processed_lookup,
    save_dataset,
)


def saved_evaluation():
    original_case = {
        "id": "shipping-policy",
        "input": {"question": "When will this arrive?"},
        "expected": "Orders ship in 2 days.",
        "checks": [{"type": "contains", "expected": "2 days"}],
        "tags": ["support"],
    }
    return {
        "id": "123e4567-e89b-12d3-a456-426614174000",
        "variants": [{"name": "Concise", "rows": [{
            "case_id": original_case["id"],
            "input": original_case["input"],
            "case": original_case,
            "response": "It should arrive soon.",
            "passed": False,
        }]}],
    }


def test_build_repair_case_keeps_the_edited_reference_and_original_answer_link():
    cases = build_repair_cases(saved_evaluation(), [{
        "case_id": "shipping-policy",
        "variant_name": "Concise",
        "input": {"question": "How soon will it arrive?"},
        "expected": "Orders ship within two business days.",
        "tags": ["shipping-window"],
        "categories": ["Missing detail", "unsupported claim"],
        "source_category": "遗漏要求",
        "notes": "Mention the shipping window precisely.",
    }])

    case = cases[0]
    assert case["expected"] == "Orders ship within two business days."
    assert case["checks"] == [{"type": "exact", "expected": case["expected"]}]
    assert case["input"] == {"question": "How soon will it arrive?"}
    assert case["failure_categories"] == ["Missing detail", "unsupported claim"]
    assert case["notes"] == "Mention the shipping window precisely."
    assert case["source"] == {
        "evaluation_id": "123e4567-e89b-12d3-a456-426614174000",
        "variant": "Concise",
        "case_id": "shipping-policy",
        "observed_answer": "It should arrive soon.",
        "error_category": "遗漏要求",
    }
    assert {"support", "failure:missing-detail", "failure:unsupported-claim", "shipping-window"} <= set(case["tags"])


def test_build_repair_cases_rejects_passed_answers():
    evaluation = saved_evaluation()
    evaluation["variants"][0]["rows"][0]["passed"] = True

    with pytest.raises(ValueError, match="passed"):
        build_repair_cases(evaluation, [{
            "case_id": "shipping-policy",
            "variant_name": "Concise",
            "expected": "Orders ship within two business days.",
            "categories": ["missing detail"],
        }])


def test_chinese_failure_categories_remain_distinct_dataset_tags():
    cases = build_repair_cases(saved_evaluation(), [{
        "case_id": "shipping-policy",
        "variant_name": "Concise",
        "expected": "Orders ship within two business days.",
        "categories": ["缺少细节"],
        "notes": "Add the delivery window.",
    }])

    assert cases[0]["failure_categories"] == ["缺少细节"]
    assert "failure:缺少细节" in cases[0]["tags"]


def test_repair_dataset_round_trips_as_a_normal_runner_jsonl_dataset(tmp_path):
    cases = build_repair_cases(saved_evaluation(), [{
        "case_id": "shipping-policy",
        "variant_name": "Concise",
        "expected": "Orders ship within two business days.",
        "categories": ["wrong format"],
        "notes": "Use a complete sentence.",
    }])

    summary = save_dataset(tmp_path, "Shipping policy repairs", cases)
    loaded = load_dataset(tmp_path, summary["id"])

    assert loaded["name"] == "Shipping policy repairs"
    assert loaded["case_count"] == 1
    assert loaded["cases"] == load_cases(dataset_path(tmp_path, summary["id"]))
    assert loaded["cases"][0]["expected"] == cases[0]["expected"]
    assert loaded["cases"][0]["source"]["case_id"] == "shipping-policy"
    assert list_datasets(tmp_path) == [summary]
    assert processed_lookup(tmp_path, "123e4567-e89b-12d3-a456-426614174000") == {
        ("Concise", "shipping-policy"): [{"dataset_id": summary["id"], "dataset_name": summary["name"]}],
    }
