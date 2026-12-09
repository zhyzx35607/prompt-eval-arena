from prompt_eval_arena.answer_variation import AnswerVariationStore, summarize_answers


def test_summarize_answers_reports_distributions_and_phrase_hits():
    answers = [
        {
            "status": "completed",
            "latency_ms": 12.0,
            "output_length": 5,
            "phrase_hit": True,
        },
        {
            "status": "completed",
            "latency_ms": 20.0,
            "output_length": 3,
            "phrase_hit": False,
        },
        {"status": "error", "latency_ms": None, "output_length": None},
        {"status": "queued", "latency_ms": None, "output_length": None},
    ]

    statistics = summarize_answers(answers, "上海")

    assert statistics == {
        "completed": 3,
        "successful": 2,
        "failed": 1,
        "latency_ms": {"min": 12.0, "median": 16.0, "max": 20.0, "average": 16.0},
        "output_length": {"min": 3, "median": 4.0, "max": 5, "average": 4.0},
        "phrase_hit_count": 1,
    }


def test_saved_answers_and_phrase_statistics_survive_reopening_store(tmp_path):
    store = AnswerVariationStore(tmp_path)
    experiment = store.create(
        "解释天气",
        [{"temperature": 0.2, "repetitions": 2}],
        model="示例模型",
        provider="openai-compatible",
        phrase="天气",
    )

    store.save_answer(experiment["id"], 0, 0, "上海天气晴", 12.4, None)
    store.save_answer(experiment["id"], 0, 1, "天气多云", 19.6, None)
    store.set_status(experiment["id"], "completed")
    store.set_phrase(experiment["id"], "上海")

    reopened = AnswerVariationStore(tmp_path).get(experiment["id"])

    assert reopened["phrase"] == "上海"
    assert [answer["response"] for answer in reopened["groups"][0]["answers"]] == [
        "上海天气晴", "天气多云",
    ]
    assert [answer["latency_ms"] for answer in reopened["groups"][0]["answers"]] == [12.4, 19.6]
    assert [answer["phrase_hit"] for answer in reopened["groups"][0]["answers"]] == [True, False]
    assert reopened["groups"][0]["statistics"] == {
        "completed": 2,
        "successful": 2,
        "failed": 0,
        "latency_ms": {"min": 12.4, "median": 16.0, "max": 19.6, "average": 16.0},
        "output_length": {"min": 4, "median": 4.5, "max": 5, "average": 4.5},
        "phrase_hit_count": 1,
    }
