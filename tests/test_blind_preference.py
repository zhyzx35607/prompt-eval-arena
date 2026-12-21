import json

import pytest

from prompt_eval_arena.blind_preference import BlindPreferenceStore


def _evaluation(identifier, model, variant, rows, dataset="dataset-1"):
    return {
        "id": identifier,
        "created_at": "2026-12-11T00:00:00+00:00",
        "dataset_id": dataset,
        "variants": [{"name": variant, "model": model, "rows": rows}],
    }


def _row(case_id, answer, error=None):
    return {
        "case_id": case_id,
        "input": {"question": f"问题 {case_id}"},
        "response": answer,
        "error": error,
    }


def test_blind_session_resumes_without_sources_and_reveals_correct_mapping(tmp_path):
    first = _evaluation("evaluation-a", "secret-model-alpha", "提示词甲", [
        _row("case-1", "甲一"), _row("case-2", "甲二"), _row("case-failed", "", "请求失败"),
    ])
    second = _evaluation("evaluation-b", "secret-model-beta", "提示词乙", [
        _row("case-2", "乙二"), _row("case-1", "乙一"), _row("case-only", "乙独有"),
    ])
    store = BlindPreferenceStore(tmp_path)
    positions = iter([0, 1])
    store._random.randrange = lambda stop: next(positions)

    created = store.create_from_evaluations(first, second)
    serialized = json.dumps(created, ensure_ascii=False)
    assert "secret-model" not in serialized
    assert "提示词甲" not in serialized and "evaluation-a" not in serialized
    assert [item["case_id"] for item in created["questions"]] == ["case-1", "case-2"]
    assert (created["questions"][0]["left_answer"], created["questions"][0]["right_answer"]) == ("甲一", "乙一")
    assert (created["questions"][1]["left_answer"], created["questions"][1]["right_answer"]) == ("乙二", "甲二")

    store.vote(created["id"], created["questions"][0]["id"], "left")
    resumed = BlindPreferenceStore(tmp_path).get(created["id"])
    assert resumed["progress"] == {"total": 2, "completed": 1, "remaining": 1}
    assert "left_source" not in resumed["questions"][0]
    assert "summary" not in BlindPreferenceStore(tmp_path).list_sessions()[0]
    with pytest.raises(ValueError, match="请完成所有题目"):
        store.reveal(created["id"])

    store.vote(created["id"], created["questions"][1]["id"], "left")
    revealed = store.reveal(created["id"])
    assert revealed["sources"]["A"]["model"] == "secret-model-alpha"
    assert revealed["summary"] == {
        "source_a_wins": 1,
        "source_b_wins": 1,
        "source_a_win_rate": 0.5,
        "source_b_win_rate": 0.5,
        "decisive_votes": 2,
        "ties": 0,
        "neither": 0,
        "skipped": 0,
        "total": 2,
        "completed": 2,
        "remaining": 0,
    }
    assert [item["selected_source"] for item in revealed["questions"]] == ["A", "B"]
    assert [item["left_source"] for item in revealed["questions"]] == ["A", "B"]


def test_ties_and_skips_are_not_included_in_decisive_win_rate(tmp_path):
    first = _evaluation("evaluation-a", "模型甲", "版本甲", [_row("case-1", "甲一"), _row("case-2", "甲二")])
    second = _evaluation("evaluation-b", "模型乙", "版本乙", [_row("case-1", "乙一"), _row("case-2", "乙二")])
    session = BlindPreferenceStore(tmp_path).create_from_evaluations(first, second)

    store = BlindPreferenceStore(tmp_path)
    store.vote(session["id"], session["questions"][0]["id"], "tie")
    store.vote(session["id"], session["questions"][1]["id"], "skip")
    revealed = store.reveal(session["id"])
    assert revealed["summary"]["ties"] == 1
    assert revealed["summary"]["skipped"] == 1
    assert revealed["summary"]["decisive_votes"] == 0
    assert revealed["summary"]["source_a_win_rate"] == 0
    assert revealed["questions"][0]["selected_source"] == "平局"
    assert revealed["questions"][1]["selected_source"] == "已跳过"


def test_neither_is_saved_revealed_and_excluded_from_decisive_win_rate(tmp_path):
    first = _evaluation("evaluation-a", "模型甲", "版本甲", [_row(f"case-{index}", f"甲{index}") for index in range(4)])
    second = _evaluation("evaluation-b", "模型乙", "版本乙", [_row(f"case-{index}", f"乙{index}") for index in range(4)])
    store = BlindPreferenceStore(tmp_path)
    session = store.create_from_evaluations(first, second)

    store.vote(session["id"], session["questions"][0]["id"], "left")
    store.vote(session["id"], session["questions"][1]["id"], "tie")
    store.vote(session["id"], session["questions"][2]["id"], "skip")
    store.vote(session["id"], session["questions"][3]["id"], "neither")

    resumed = BlindPreferenceStore(tmp_path).get(session["id"])
    assert resumed["progress"] == {"total": 4, "completed": 4, "remaining": 0}
    assert resumed["questions"][3]["vote"] == "neither"
    revealed = store.reveal(session["id"])

    assert revealed["summary"]["ties"] == 1
    assert revealed["summary"]["skipped"] == 1
    assert revealed["summary"]["neither"] == 1
    assert revealed["summary"]["decisive_votes"] == 1
    assert revealed["summary"]["source_a_win_rate"] + revealed["summary"]["source_b_win_rate"] == 1
    assert revealed["questions"][1]["selected_source"] == "平局"
    assert revealed["questions"][2]["selected_source"] == "已跳过"
    assert revealed["questions"][3]["selected_source"] == "都不满意"


def test_blind_preference_aligns_shared_ids_across_datasets(tmp_path):
    first = _evaluation("evaluation-a", "模型甲", "版本甲", [_row("case-1", "甲")])
    second = _evaluation("evaluation-b", "模型乙", "版本乙", [_row("case-1", "乙")], dataset="dataset-2")
    store = BlindPreferenceStore(tmp_path)
    session = store.create_from_evaluations(first, second)
    store.vote(session["id"], session["questions"][0]["id"], "tie")
    revealed = store.reveal(session["id"])

    assert len(revealed["questions"]) == 1
    assert revealed["sources"]["A"]["dataset_id"] == "dataset-1"
    assert revealed["sources"]["B"]["dataset_id"] == "dataset-2"
