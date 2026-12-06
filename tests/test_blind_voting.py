from prompt_eval_arena.blind_voting import BlindVotingStore, render_report


def test_votes_resume_reveal_and_exclude_skips(tmp_path):
    store = BlindVotingStore(tmp_path)
    session = store.create("评测盲评", [
        {"question": "问题一", "answer_a": "甲答案", "model_a": "模型甲", "answer_b": "乙答案", "model_b": "模型乙", "question_type": "写作"},
        {"question": "问题二", "answer_a": "甲答案二", "model_a": "模型甲", "answer_b": "乙答案二", "model_b": "模型乙", "tags": ["推理"]},
        {"question": "问题三", "answer_a": "甲答案三", "model_a": "模型甲", "answer_b": "乙答案三", "model_b": "模型乙", "question_type": "写作"},
        {"question": "问题四", "answer_a": "甲答案四", "model_a": "模型甲", "answer_b": "乙答案四", "model_b": "模型乙", "question_type": "其他"},
    ])
    assert "模型甲" not in str(session) and "模型乙" not in str(session)
    assert session["progress"]["voted"] == 0

    first, second, third, fourth = session["questions"]
    left_choice = "left" if first["left"]["answer"] == "甲答案" else "right"
    store.vote(session["id"], first["id"], left_choice, "更合适")
    right_choice = "right" if second["right"]["answer"] == "甲答案二" else "left"
    store.vote(session["id"], second["id"], right_choice)
    store.vote(session["id"], third["id"], "tie")
    store.vote(session["id"], fourth["id"], "skip")
    resumed = BlindVotingStore(tmp_path).get(session["id"])
    assert resumed["progress"] == {"voted": 4, "total": 4}
    assert "模型甲" not in str(resumed)

    result = store.reveal(session["id"])
    stats = {row["model"]: row for row in result["results"]}
    expected = {"模型甲": {"wins": 0, "ties": 0, "losses": 0, "sample_count": 0, "skipped": 0},
                "模型乙": {"wins": 0, "ties": 0, "losses": 0, "sample_count": 0, "skipped": 0}}
    for question, choice in zip(result["questions"], [left_choice, right_choice, "tie", "skip"]):
        left, right = question["left_model"], question["right_model"]
        if choice == "skip":
            expected[left]["skipped"] += 1
            expected[right]["skipped"] += 1
        else:
            expected[left]["sample_count"] += 1
            expected[right]["sample_count"] += 1
            if choice == "tie":
                expected[left]["ties"] += 1
                expected[right]["ties"] += 1
            else:
                winner, loser = (left, right) if choice == "left" else (right, left)
                expected[winner]["wins"] += 1
                expected[loser]["losses"] += 1
    for model, counts in expected.items():
        assert all(stats[model][field] == count for field, count in counts.items())
    by_type = {item["question_type"]: item["results"] for item in result["type_preferences"]}
    assert "推理" in by_type and all(row["sample_count"] == 1 for row in by_type["推理"])
    assert result["questions"][0]["question"] == "问题一"
    assert result["questions"][0]["left"]["answer"] == first["left"]["answer"]
    assert "不代表模型的普遍能力排名" in render_report(result)


def test_evaluation_tags_and_skip_csv(tmp_path):
    store = BlindVotingStore(tmp_path)
    session = store.create_from_evaluation({
        "id": "evaluation-1",
        "variants": [
            {"name": "模型甲", "rows": [{"case_id": "case-1", "input": {"问题": "如何整理知识？"}, "response": "分主题记录。", "tags": ["中文", "建议"]}]},
            {"name": "模型乙", "rows": [{"case_id": "case-1", "input": {"问题": "如何整理知识？"}, "response": "建立索引。", "tags": ["中文", "建议"]}]},
        ],
    })
    assert session["source"] == {"type": "evaluation", "evaluation_id": "evaluation-1"}
    question = session["questions"][0]
    try:
        store.export_csv(session["id"])
    except ValueError as error:
        assert "揭晓" in str(error)
    else:
        raise AssertionError("揭晓前不应导出 CSV")
    store.vote(session["id"], question["id"], "skip")
    revealed = store.reveal(session["id"])
    assert all(row["sample_count"] == 0 for row in revealed["results"])
    csv_text = store.export_csv(session["id"])
    assert "如何整理知识" in csv_text and "跳过" in csv_text and "中文" in csv_text
    assert "未分类" not in csv_text
