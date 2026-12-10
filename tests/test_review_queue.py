from prompt_eval_arena.review_queue import ReviewQueueStore


def test_review_queue_persists_notes_and_completed_decisions(tmp_path):
    evaluation_id = "3f91b27a-6d2f-47ce-82f8-1b8dbcc3a641"
    store = ReviewQueueStore(tmp_path)
    first = store.add(evaluation_id, "case-1", ["候选甲", "候选乙"], "评分接近")
    store.add(evaluation_id, "case-2", ["候选甲", "候选乙"], "需要团队判断")

    completed = store.complete(evaluation_id, "case-1", "候选乙", "事实更完整")
    assert completed["status"] == "done"
    assert completed["winner"] == "候选乙"
    assert completed["note"] == "事实更完整"
    assert [item["case_id"] for item in store.list_pending()] == ["case-2"]

    store.complete(evaluation_id, "case-2", "tie")
    reloaded = ReviewQueueStore(tmp_path)

    assert reloaded.list_pending() == []
    decisions = {item["case_id"]: item for item in reloaded.list_for_evaluation(evaluation_id)}
    assert decisions["case-1"]["status"] == "done"
    assert decisions["case-1"]["winner"] == "候选乙"
    assert decisions["case-1"]["note"] == "事实更完整"
    assert decisions["case-1"]["created_at"] == first["created_at"]
    assert decisions["case-2"]["winner"] == "tie"
    assert decisions["case-2"]["note"] == "需要团队判断"
