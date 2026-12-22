import csv
import io

import pytest

from prompt_eval_arena.blind_review import BlindReviewStore, render_report


@pytest.mark.parametrize(
    ("random_value", "choice", "expected_left_model", "expected_right_model"),
    [
        (0, "right", "模型甲", "模型乙"),
        (1, "left", "模型乙", "模型甲"),
    ],
)
def test_blind_review_same_answers_keep_vote_winner_mapped_to_revealed_model(
    tmp_path, random_value, choice, expected_left_model, expected_right_model
):
    class FixedRandom:
        def randrange(self, stop):
            assert stop == 2
            return random_value

    store = BlindReviewStore(tmp_path)
    store._random = FixedRandom()
    session = store.create(
        "相同答案盲评",
        [{
            "question": "问题",
            "answer_a": "相同答案",
            "model_a": "模型甲",
            "answer_b": "相同答案",
            "model_b": "模型乙",
        }],
    )

    store.vote(session["id"], session["questions"][0]["id"], choice)
    revealed = store.reveal(session["id"])
    question = revealed["questions"][0]
    assert (question["left_model"], question["right_model"]) == (expected_left_model, expected_right_model)

    expected_winner = expected_left_model if choice == "left" else expected_right_model
    expected_loser = expected_right_model if choice == "left" else expected_left_model
    stats = {item["model"]: item for item in revealed["results"]}
    assert stats[expected_winner]["wins"] == 1
    assert stats[expected_loser]["losses"] == 1

    csv_rows = list(csv.DictReader(io.StringIO(store.export_csv(session["id"]))))
    assert csv_rows[0]["获胜模型"] == expected_winner


def test_blind_review_resumes_votes_reveals_early_and_exports_consistent_results(tmp_path):
    store = BlindReviewStore(tmp_path)
    pairs = [
        {"question": "如何节约用水？", "answer_a": "修复漏水并缩短淋浴。", "model_a": "模型甲", "answer_b": "<script>不喝水</script>", "model_b": "模型乙"},
        {"question": "如何节约用电？", "answer_a": "关闭闲置电器。", "model_a": "模型甲", "answer_b": "购买更多电器。", "model_b": "模型乙"},
        {"question": "如何节约燃气？", "answer_a": "使用合适锅具。", "model_a": "模型甲", "answer_b": "始终开最大火。", "model_b": "模型乙"},
        {"question": "如何节约纸张？", "answer_a": "双面打印。", "model_a": "模型甲", "answer_b": "每页只打一行。", "model_b": "模型乙"},
    ]
    session = store.create("中文盲评", pairs)
    assert session["progress"] == {"voted": 0, "total": 4}
    assert "模型甲" not in str(session) and "模型乙" not in str(session)
    questions = session["questions"]
    choice = "left" if questions[0]["left"]["answer"].startswith("修复") else "right"
    saved = store.vote(session["id"], questions[0]["id"], choice, "更具体、可执行。")
    store.vote(session["id"], questions[1]["id"], "tie", "两者都可行。")
    store.vote(session["id"], questions[2]["id"], "both_bad", "都没有解决问题。")
    resumed = BlindReviewStore(tmp_path).get(session["id"])
    assert [item["left"]["answer"] for item in resumed["questions"]] == [item["left"]["answer"] for item in questions]
    assert resumed["questions"][0]["vote"] == choice
    assert saved["questions"][0]["comment"] == "更具体、可执行。"

    revealed = store.reveal(session["id"])
    stats = {item["model"]: item for item in revealed["results"]}
    assert stats["模型甲"]["wins"] == 1
    assert stats["模型乙"]["losses"] == 1
    assert stats["模型甲"]["ties"] == stats["模型乙"]["ties"] == 1
    assert stats["模型甲"]["both_bad"] == stats["模型乙"]["both_bad"] == 1
    assert stats["模型甲"]["votes"] == stats["模型乙"]["votes"] == 3
    assert revealed["questions"][3]["revealed"] and revealed["questions"][3]["vote"] is None

    csv_rows = list(csv.DictReader(io.StringIO(store.export_csv(session["id"]))))
    assert len(csv_rows) == 4
    assert csv_rows[0]["选择"] == ("左侧更好" if choice == "left" else "右侧更好")
    assert csv_rows[1]["选择"] == "平局"
    assert csv_rows[2]["选择"] == "都不好"
    assert csv_rows[3]["选择"] == "未评审" and csv_rows[3]["是否已评审"] == "否"
    assert sum(row["获胜模型"] == "模型甲" for row in csv_rows) == stats["模型甲"]["wins"]
    assert sum(row["获胜模型"] == "模型乙" for row in csv_rows) == stats["模型乙"]["wins"]
    assert sum(row["选择"] == "平局" for row in csv_rows) == stats["模型甲"]["ties"]
    assert sum(row["选择"] == "都不好" for row in csv_rows) == stats["模型甲"]["both_bad"]
    assert csv_rows[0]["左侧模型"] in {"模型甲", "模型乙"} and csv_rows[0]["评语"] == "更具体、可执行。"

    report = render_report(revealed)
    assert "&lt;script&gt;不喝水&lt;/script&gt;" in report
    assert "不代表模型的普遍能力排名" in report
    assert "都不好" in report


def test_evaluation_import_pairs_successful_answers(tmp_path):
    store = BlindReviewStore(tmp_path)
    session = store.create_from_evaluation({
        "id": "evaluation-1",
        "variants": [
            {"name": "候选甲", "model": "实际模型甲", "rows": [
                {"case_id": "case-1", "input": {"question": "你好"}, "response": "你好！"},
                {"case_id": "case-2", "input": {"question": "再见"}, "response": "再见。"},
            ]},
            {"name": "候选乙", "model": "实际模型乙", "rows": [
                {"case_id": "case-1", "input": {"question": "你好"}, "response": "您好。"},
                {"case_id": "case-2", "input": {"question": "再见"}, "response": "", "error": "失败"},
            ]},
        ],
    })
    assert session["source"] == {"type": "evaluation", "evaluation_id": "evaluation-1"}
    assert len(session["questions"]) == 1
    assert '"question": "你好"' in session["questions"][0]["question"]
    assert "实际模型甲" not in str(session) and "实际模型乙" not in str(session)
    revealed = store.reveal(session["id"])
    assert {revealed["questions"][0]["left_model"], revealed["questions"][0]["right_model"]} == {"实际模型甲", "实际模型乙"}


def test_evaluation_import_requires_exactly_two_variants_and_a_shared_successful_case(tmp_path):
    store = BlindReviewStore(tmp_path)
    base = {
        "id": "evaluation-1",
        "variants": [
            {"name": "候选甲", "rows": [{"case_id": "case-1", "input": "你好", "response": "你好"}]},
            {"name": "候选乙", "rows": [{"case_id": "case-1", "input": "你好", "response": "您好"}]},
        ],
    }
    with pytest.raises(ValueError, match="^评测结果必须恰好包含两个答案版本$"):
        store.create_from_evaluation(base | {"variants": base["variants"] + [{"name": "候选丙", "rows": []}]})
    with pytest.raises(ValueError, match="^评测结果没有两版都成功的共同题目$"):
        store.create_from_evaluation(base | {"variants": [base["variants"][0], {"name": "候选乙", "rows": []}]})


@pytest.mark.parametrize("choice", [{}, []])
def test_vote_rejects_structured_choice_with_chinese_message(tmp_path, choice):
    store = BlindReviewStore(tmp_path)
    with pytest.raises(ValueError, match="^请选择左侧更好、右侧更好、平局或都不好$"):
        store.vote("不存在的会话", "不存在的题目", choice)


@pytest.mark.parametrize("evaluation, message", [
    ([], "评测结果必须是 JSON 对象"),
    ({"id": "评测", "variants": [{"name": "甲", "rows": None}, {"name": "乙", "rows": []}]}, "评测结果的答案列表格式无效"),
])
def test_evaluation_import_rejects_malformed_records_with_chinese_message(tmp_path, evaluation, message):
    with pytest.raises(ValueError, match=f"^{message}$"):
        BlindReviewStore(tmp_path).create_from_evaluation(evaluation)
