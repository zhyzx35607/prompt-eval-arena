from prompt_arena.runner import ConversationRunner


class SequencedProvider:
    kind = "test"
    model = "test-model"
    temperature = 0

    def __init__(self):
        self.calls = []

    def generate_messages(self, messages, model=None):
        self.calls.append([message.copy() for message in messages])
        candidate = messages[0]["content"]
        turn = sum(1 for call in self.calls if call[0]["content"] == candidate)
        response = {
            ("Prompt A", 1): "remembered preference",
            ("Prompt A", 2): "followed correction",
            ("Prompt B", 1): "missed preference",
            ("Prompt B", 2): "followed correction",
        }[(candidate, turn)]
        return response, 1.0


def test_conversation_order_isolated_histories_and_per_turn_scoring(tmp_path):
    runner = ConversationRunner({"provider": {}}, tmp_path)
    provider = SequencedProvider()
    runner.provider = provider
    result = runner.run({
        "turns": [
            {"user": "Remember early mornings.", "checks": [{"type": "contains", "expected": "remembered"}]},
            {"user": "Correction: choose the afternoon.", "checks": [{"type": "contains", "expected": "correction"}]},
        ],
        "candidates": [
            {"name": "A", "system_prompt": "Prompt A"},
            {"name": "B", "system_prompt": "Prompt B"},
        ],
    })

    candidate_a, candidate_b = result["candidates"]
    assert [turn["user"] for turn in result["turns"]] == [
        "Remember early mornings.", "Correction: choose the afternoon."
    ]
    assert [turn["passed"] for turn in candidate_a["turns"]] == [True, True]
    assert [turn["passed"] for turn in candidate_b["turns"]] == [False, True]
    assert candidate_a["passed_turns"] == 2 and candidate_a["final_passed"] is True
    assert candidate_b["passed_turns"] == 1 and candidate_b["pass_rate"] == 0.5

    a_second_history = candidate_a["turns"][1]["history"]
    b_second_history = candidate_b["turns"][1]["history"]
    assert [message["role"] for message in a_second_history] == ["system", "user", "assistant", "user", "assistant"]
    assert a_second_history[0]["content"] == "Prompt A"
    assert a_second_history[2]["content"] == candidate_a["turns"][0]["response"]
    assert b_second_history[0]["content"] == "Prompt B"
    assert b_second_history[2]["content"] == candidate_b["turns"][0]["response"]
    assert b_second_history[2]["content"] != candidate_a["turns"][0]["response"]
    assert provider.calls[1] == a_second_history[:-1]
    assert provider.calls[3] == b_second_history[:-1]
    assert provider.calls[1][2]["content"] == candidate_a["turns"][0]["response"]
    assert provider.calls[3][2]["content"] == candidate_b["turns"][0]["response"]
