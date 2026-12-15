import json

from prompt_eval_arena.dataset_import import failures_jsonl, inspect_jsonl, map_jsonl


def test_json_array_is_inspected_mapped_and_failed_rows_are_exportable():
    content = json.dumps([
        {"sample_id": "original-1", "question": "问题一", "answer": "答案一"},
        {"sample_id": "original-2", "question": "  ", "answer": "答案二"},
        "not an object",
    ], ensure_ascii=False, indent=2)

    inspected = inspect_jsonl(content)
    mapped = map_jsonl(content, {
        "id": "sample_id",
        "input": "question",
        "expected": "answer",
    })

    assert inspected["headers"] == ["sample_id", "question", "answer"]
    assert inspected["row_count"] == 3
    assert len(mapped["cases"]) == 1
    assert mapped["cases"][0]["id"] == "original-1"
    assert mapped["cases"][0]["source"] == {
        "type": "json", "row_number": 1, "original_id": "original-1",
    }
    assert [failure["row_number"] for failure in mapped["failures"]] == [2, 3]
    assert "输入为空" in mapped["failures"][0]["reason"]
    assert "每个元素都必须是对象" in mapped["failures"][1]["reason"]
    failed_rows = [json.loads(line) for line in failures_jsonl(mapped["failures"]).splitlines()]
    assert failed_rows[0]["sample_id"] == "original-2"
    assert failed_rows[0]["_import_error"] == mapped["failures"][0]["reason"]


def test_jsonl_preserves_unicode_line_separators_inside_fields():
    input_value = "before\u2028middle\u0085after"
    content = json.dumps({
        "question": input_value,
        "answer": "reference",
    }, ensure_ascii=False) + "\n"

    inspected = inspect_jsonl(content)
    mapped = map_jsonl(content, {"input": "question", "expected": "answer"})

    assert inspected["row_count"] == 1
    assert inspected["preview"][0]["values"]["question"] == input_value
    assert len(mapped["cases"]) == 1
    assert mapped["cases"][0]["input"]["text"] == input_value
    assert mapped["failures"] == []
