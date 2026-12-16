import json
from http.server import ThreadingHTTPServer
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from unittest.mock import patch

from prompt_arena.providers import ProviderError
from prompt_arena.runner import EvaluationRunner
from prompt_arena.server import create_handler
from prompt_eval_arena.prompt_trials import PromptTrialStore


def _request_json(url, method="GET", payload=None):
    request = Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None,
        headers={"Content-Type": "application/json"},
        method=method,
    )
    try:
        with urlopen(request) as response:
            return response.status, json.loads(response.read())
    except HTTPError as response:
        return response.code, json.loads(response.read())


def test_case_prompt_trial_runs_saved_case_and_persists_separately(tmp_path):
    storage = tmp_path / "results"
    storage.mkdir()
    evaluation_id = "77777777-7777-4777-8777-777777777777"
    selected_case = {
        "id": "saved-case",
        "input": {"text": "only-selected"},
        "checks": [
            {"type": "contains", "value": "answer"},
            {"type": "contains", "value": "response"},
        ],
    }
    other_case = {
        "id": "other-case",
        "input": {"text": "must-not-run"},
        "checks": [{"type": "contains", "value": "answer"}],
    }
    evaluation = {
        "id": evaluation_id,
        "created_at": "2026-12-16T00:00:00+00:00",
        "provider": "ollama",
        "model": "source-model",
        "temperature": 0.65,
        "generation_settings": {
            "provider": "ollama", "model": "source-model", "temperature": 0.65,
        },
        "variants": [{
            "name": "source-variant",
            "template": "Original {{text}}",
            "model": "source-model",
            "generation_settings": {
                "provider": "ollama", "model": "source-model", "temperature": 0.65,
            },
            "rows": [{
                "case_id": selected_case["id"],
                "case": selected_case,
                "prompt": "Original only-selected",
                "response": "original answer",
                "passed": True,
                "checks": [
                    {"type": "contains", "passed": True},
                    {"type": "contains", "passed": True},
                ],
            }, {
                "case_id": other_case["id"],
                "case": other_case,
                "prompt": "Original must-not-run",
                "response": "original answer",
                "passed": True,
                "checks": [
                    {"type": "contains", "passed": True},
                    {"type": "contains", "passed": True},
                ],
            }],
        }],
    }
    evaluation_path = storage / f"{evaluation_id}.json"
    original_bytes = json.dumps(evaluation, ensure_ascii=False, indent=2).encode("utf-8")
    evaluation_path.write_bytes(original_bytes)

    calls = []
    provider_configs = []

    class FakeProvider:
        fail_next = False

        def __init__(self, config):
            provider_configs.append(config.copy())
            self.kind = config["type"]
            self.model = config["model"]
            self.temperature = float(config["temperature"])

        def generate_messages(self, messages):
            calls.append(messages)
            if self.fail_next:
                FakeProvider.fail_next = False
                raise ProviderError("simulated generation failure")
            return "trial response", 10.0, {"prompt_tokens": 2, "completion_tokens": 3}

    config = {
        "provider": {"type": "openai-compatible", "model": "current-model", "temperature": 0.1},
        "storage_path": storage,
        "conversation_scenarios_path": tmp_path / "scenarios",
        "templates_path": tmp_path / "templates",
        "failure_workbench_path": tmp_path / "failure-workbench",
    }
    with patch("prompt_arena.runner.Provider", FakeProvider):
        runner = EvaluationRunner(config, [other_case], storage)
        server = ThreadingHTTPServer(("127.0.0.1", 0), create_handler(config, runner))
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        endpoint = (
            f"http://127.0.0.1:{server.server_port}/api/evaluations/{evaluation_id}"
            f"/cases/{selected_case['id']}/prompt-trials"
        )
        try:
            FakeProvider.fail_next = True
            status, failure = _request_json(
                endpoint, "POST", {"variant_name": "source-variant", "prompt": "Trial {{text}}"},
            )
            assert status == 502
            assert failure["error"] == "simulated generation failure"
            assert calls[0][0]["content"] == "Trial only-selected"
            assert provider_configs[-1] == {
                "type": "ollama", "model": "source-model", "temperature": 0.65,
            }
            trials_path = storage / "prompt-trials" / f"{evaluation_id}.json"
            assert not trials_path.exists()

            status, trial = _request_json(
                endpoint, "POST", {"variant_name": "source-variant", "prompt": "Trial {{text}}"},
            )
            assert status == 201
            assert calls[1][0]["content"] == "Trial only-selected"
            assert trial["source"]["case"] == selected_case
            assert trial["original"]["response"] == "original answer"
            assert trial["original"]["passed"] is True
            assert trial["original"]["score"] == 1.0
            assert trial["trial"]["response"] == "trial response"
            assert trial["trial"]["passed"] is False
            assert trial["trial"]["score"] == 0.5
            assert trials_path.is_file()

            status, collection = _request_json(endpoint)
            assert status == 200
            assert collection["evaluation_id"] == evaluation_id
            assert collection["case_id"] == selected_case["id"]
            assert [saved["trial_id"] for saved in collection["trials"]] == [trial["trial_id"]]
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    assert evaluation_path.read_bytes() == original_bytes


def test_case_prompt_trial_error_rows_have_no_score():
    error_row = {
        "checks": [],
        "passed": False,
        "error": "simulated generation failure",
    }

    answer = PromptTrialStore._answer(error_row, "Prompt")

    assert answer["passed"] is False
    assert answer["score"] is None
