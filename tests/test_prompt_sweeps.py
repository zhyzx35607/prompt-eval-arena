from prompt_arena.runner import EvaluationRunner
from prompt_eval_arena.prompt_sweeps import expand_combinations, preview_sweep, promote_variant, run_sweep


def test_expansion_preview_and_call_count_share_exact_prompts():
    slots = [
        {"name": "tone", "candidates": [
            {"label": "direct", "value": "Be direct."},
            {"label": "warm", "value": "Be warm."},
        ]},
        {"name": "format", "candidates": [
            {"label": "bullets", "value": "Use bullets."},
            {"label": "sentences", "value": "Use sentences."},
        ]},
    ]
    cases = [
        {"id": "one", "input": {"text": "first input"}},
        {"id": "two", "input": {"text": "second input"}},
    ]
    template = "{{slot.tone}} {{slot.format}}\n{{text}}"

    combinations = expand_combinations(slots)
    preview = preview_sweep(template, slots, cases, [0, 3])

    assert [item["index"] for item in combinations] == [0, 1, 2, 3]
    assert combinations[0]["choices"] == {"tone": "direct", "format": "bullets"}
    assert preview["call_count"] == 4
    assert preview["combinations"][0]["prompts"] == [
        {"case_id": "one", "prompt": "Be direct. Use bullets.\nfirst input"},
        {"case_id": "two", "prompt": "Be direct. Use bullets.\nsecond input"},
    ]
    assert preview["combinations"][3]["template"] == "Be warm. Use sentences.\n{{text}}"


def test_selected_combinations_are_saved_and_promote_to_editor(tmp_path):
    class LocalProvider:
        kind = "test"
        model = "local-test"
        temperature = 0

        def __init__(self):
            self.prompts = []

        def generate_messages(self, messages):
            self.prompts.append(messages[0]["content"])
            return "ok", 1.0, {"prompt_tokens": 2, "completion_tokens": 1, "total_tokens": 3}

    cases = [
        {"id": "one", "input": {"text": "first input"}, "checks": [{"type": "contains", "expected": "ok"}]},
        {"id": "two", "input": {"text": "second input"}, "checks": [{"type": "contains", "expected": "ok"}]},
    ]
    slots = [{"name": "tone", "candidates": [
        {"label": "direct", "value": "Be direct."},
        {"label": "warm", "value": "Be warm."},
    ]}]
    runner = EvaluationRunner({"provider": {"type": "openai-compatible"}}, cases, tmp_path)
    provider = LocalProvider()
    runner.provider = provider

    evaluation = run_sweep(runner, "{{slot.tone}} {{text}}", slots, [1])
    reopened = runner.get_evaluation(evaluation["id"])

    assert len(provider.prompts) == 2
    assert [variant["name"] for variant in evaluation["variants"]] == ["tone=warm"]
    assert evaluation["variants"][0]["combination_index"] == 1
    assert evaluation["variants"][0]["choices"] == {"tone": "warm"}
    assert [row["prompt"] for row in evaluation["variants"][0]["rows"]] == [
        "Be warm. first input", "Be warm. second input",
    ]
    assert evaluation["prompt_sweep"]["selected_indices"] == [1]
    assert evaluation["prompt_sweep"]["selected_combinations"][0]["choices"] == {"tone": "warm"}
    assert evaluation["prompt_sweep"]["call_count"] == 2
    assert reopened["prompt_sweep"] == evaluation["prompt_sweep"]
    assert promote_variant(reopened, "tone=warm") == {
        "name": "tone=warm", "template": "Be warm. {{text}}",
    }
