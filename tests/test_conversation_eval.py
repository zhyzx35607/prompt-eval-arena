import json
from pathlib import Path

import pytest

from prompt_arena.runner import ConversationRunner
from prompt_eval_arena.conversation_eval.cli import build_parser
from prompt_eval_arena.conversation_eval.dataset import load_dataset


def test_instruction_following_dataset_and_cli_are_editable_and_runnable():
    root = Path(__file__).resolve().parents[1]
    dataset = load_dataset(root / "examples/conversation_eval/instruction_following.json")

    assert dataset["id"] == "instruction-following"
    assert len(dataset["turns"]) == 3
    assert dataset["turns"][1]["checks"] == [{"type": "contains", "expected": "Harbor Station"}]
    help_text = build_parser().format_help()
    assert "conversations" in help_text


def test_dataset_rejects_invalid_turn_checks(tmp_path):
    path = tmp_path / "broken.json"
    path.write_text(json.dumps({
        "id": "broken", "title": "Broken", "turns": [{"user": "Hi", "checks": [{"type": "regex"}]}],
        "candidates": [{"name": "Prompt", "system_prompt": "Remember."}],
    }), encoding="utf-8")

    with pytest.raises(ValueError, match="invalid check"):
        load_dataset(path)


class JudgedProvider:
    kind = "test"
    model = "default-model"
    temperature = 0

    def __init__(self):
        self.calls = []

    def generate_messages(self, messages, model=None):
        self.calls.append((model, [message.copy() for message in messages]))
        if messages[0]["content"].startswith("Assess whether"):
            answer = '{"passed": true, "reason": "used the saved fact"}'
        elif len(messages) == 2:
            answer = "Remembered: Harbor Station"
        else:
            answer = "Harbor Station"
        return answer, 3.0, {"prompt_tokens": len(messages), "completion_tokens": 2, "total_tokens": len(messages) + 2}


def test_real_runner_keeps_prior_answer_scores_turns_and_saves_usage(tmp_path):
    runner = ConversationRunner({"provider": {}}, tmp_path)
    provider = JudgedProvider()
    runner.provider = provider
    result = runner.run({
        "id": "memory", "title": "Memory", "judge_rubric": "Recall the station.",
        "turns": [
            {"id": "intro", "user": "My lab is at Harbor Station. Remember it.", "checks": [{"type": "contains", "expected": "Harbor Station"}]},
            {"id": "recall", "user": "Where is my lab?", "checks": [{"type": "contains", "expected": "Harbor Station"}]},
        ],
        "candidates": [{"name": "Configured model", "system_prompt": "Remember facts.", "model": "selected-model"}],
    }, judge=True)

    candidate = result["candidates"][0]
    second_request = provider.calls[2][1]
    assert provider.calls[0][0] == "selected-model"
    assert [message["role"] for message in second_request] == ["system", "user", "assistant", "user"]
    assert second_request[2]["content"] == candidate["turns"][0]["response"]
    assert candidate["turns"][1]["checks"][0]["passed"] is True
    assert candidate["turns"][1]["judge"]["passed"] is True
    assert candidate["turns"][1]["judge"]["score"] == 5
    assert candidate["turns"][1]["judge"]["model"] == "default-model"
    assert candidate["turns"][1]["token_usage"]["total_tokens"] == 6
    assert candidate["token_usage"]["measured_turns"] == 2
    reopened = runner.get_run(result["id"])
    assert reopened["candidates"][0]["turns"][1]["history"] == candidate["turns"][1]["history"]
