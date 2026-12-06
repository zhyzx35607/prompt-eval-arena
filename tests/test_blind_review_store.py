from prompt_eval_arena.blind_review import BlindReviewStore, render_report


def test_blind_review_hides_identities_saves_votes_and_exports(tmp_path):
    store = BlindReviewStore(tmp_path)
    session = store.create("中文盲评", [{
        "question": "如何节约用水？",
        "answer_a": "修复漏水并缩短淋浴。",
        "model_a": "模型甲",
        "answer_b": "<script>不喝水</script>",
        "model_b": "模型乙",
    }])
    assert session["progress"] == {"voted": 0, "total": 1}
    assert "模型甲" not in str(session) and "模型乙" not in str(session)
    question = session["questions"][0]
    try:
        store.reveal(session["id"])
    except ValueError as error:
        assert "完成全部" in str(error)
    else:
        raise AssertionError("未完成投票时不应揭晓")

    choice = "left" if question["left"]["answer"].startswith("修复") else "right"
    saved = store.vote(session["id"], question["id"], choice, "更具体、可执行。")
    resumed = BlindReviewStore(tmp_path).get(session["id"])
    assert resumed["questions"][0]["vote"] == choice
    assert saved["questions"][0]["comment"] == "更具体、可执行。"

    revealed = store.reveal(session["id"])
    stats = {item["model"]: item for item in revealed["results"]}
    assert stats["模型甲"]["wins"] == 1
    assert stats["模型乙"]["losses"] == 1
    assert stats["模型甲"]["win_rate"] == 1
    csv_text = store.export_csv(session["id"])
    assert "模型甲" in csv_text and "更具体、可执行。" in csv_text
    report = render_report(revealed)
    assert "&lt;script&gt;不喝水&lt;/script&gt;" in report
    assert "不代表模型的普遍能力排名" in report


def test_evaluation_import_pairs_successful_answers(tmp_path):
    store = BlindReviewStore(tmp_path)
    session = store.create_from_evaluation({
        "id": "evaluation-1",
        "variants": [
            {"name": "模型甲", "rows": [{"case_id": "case-1", "input": {"question": "你好"}, "response": "你好！"}]},
            {"name": "模型乙", "rows": [{"case_id": "case-1", "input": {"question": "你好"}, "response": "您好。"}]},
            {"name": "模型丙", "rows": [{"case_id": "case-1", "input": {}, "response": "", "error": "失败"}]},
        ],
    })
    assert session["source"] == {"type": "evaluation", "evaluation_id": "evaluation-1"}
    assert len(session["questions"]) == 1
    assert '"question": "你好"' in session["questions"][0]["question"]
