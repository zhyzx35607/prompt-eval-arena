import json
from http.server import ThreadingHTTPServer
from threading import Thread
from unittest.mock import patch
from urllib.request import Request, urlopen

from prompt_arena.runner import EvaluationRunner
from prompt_arena.server import create_handler


def test_selected_prompt_revision_is_saved_compared_and_promoted(tmp_path):
    calls = []
    provider_configs = []

    class Provider:
        def __init__(self, config):
            provider_configs.append(config.copy())
            self.kind = config.get("type", "openai-compatible")
            self.model = config.get("model", "model-a")
            self.temperature = float(config.get("temperature", 0))

        def generate_messages(self, messages):
            calls.append(messages[0]["content"])
            return f"answer {len(calls)}", 12.0, {"prompt_tokens": 1, "completion_tokens": 2}

    storage = tmp_path / "results"
    templates = tmp_path / "templates"
    templates.mkdir()
    (templates / "原提示词.txt").write_text("旧模板 {{input}}", encoding="utf-8")
    cases = [{"id": str(index), "input": f"input {index}", "checks": [{"type": "contains", "value": "answer"}]}
             for index in range(1, 4)]
    config = {
        "provider": {"type": "openai-compatible", "model": "model-a", "temperature": 0.2},
        "storage_path": storage,
        "templates_path": templates,
        "conversation_scenarios_path": tmp_path / "scenarios",
        "failure_workbench_path": tmp_path / "repairs",
        "cases_path": tmp_path / "cases.jsonl",
    }
    config["conversation_scenarios_path"].mkdir()
    with patch("prompt_arena.runner.Provider", Provider):
        runner = EvaluationRunner(config, cases, storage)
        original = runner.run([{"name": "原提示词", "template": "旧模板 {{input}}"}])
        original_path = storage / f"{original['id']}.json"
        original_bytes = original_path.read_bytes()
        app = ThreadingHTTPServer(("127.0.0.1", 0), create_handler(config, runner))
        thread = Thread(target=app.serve_forever, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{app.server_port}"
        try:
            request = Request(
                f"{base}/api/prompt-revisions",
                data=json.dumps({"evaluation_id": original["id"], "name": "修订版一", "prompt": "新模板 {{input}}",
                                 "variant_name": "原提示词", "case_ids": ["1", "3"]}).encode(),
                headers={"Content-Type": "application/json"}, method="POST",
            )
            with urlopen(request) as response:
                created = json.loads(response.read())
            assert len(calls) == 5
            assert provider_configs[-1]["model"] == "model-a"
            assert provider_configs[-1]["temperature"] == 0.2

            with urlopen(f"{base}/api/prompt-revisions/{original['id']}") as response:
                collection = json.loads(response.read())
            revision = collection["revisions"][0]
            assert [row["case_id"] for row in revision["results"]] == ["1", "3"]
            assert revision["original_prompt"] == "旧模板 {{input}}"
            assert revision["generation_settings"] == {
                "provider": "openai-compatible", "model": "model-a", "temperature": 0.2,
            }
            assert revision["results"][0]["original_response"] == "answer 1"
            assert revision["results"][0]["response"] == "answer 4"
            assert revision["results"][0]["original_latency_ms"] == 12.0
            assert revision["results"][0]["original_input_tokens"] == 1

            promote = Request(
                f"{base}/api/prompt-revisions/{original['id']}/default",
                data=json.dumps({"revision_id": created["id"]}).encode(),
                headers={"Content-Type": "application/json"}, method="POST",
            )
            with urlopen(promote) as response:
                assert json.loads(response.read())["revision_id"] == created["id"]
            with urlopen(f"{base}/api/templates") as response:
                assert json.loads(response.read()) == [
                    {"name": "修订版一", "template": "新模板 {{input}}"},
                    {"name": "原提示词", "template": "旧模板 {{input}}"},
                ]
            with urlopen(f"{base}/api/prompt-revisions/{original['id']}/{created['id']}/report.md") as response:
                report = response.read().decode()
                assert "旧模板 {{input}}" in report
                assert "新模板 {{input}}" in report
                assert "answer 1" in report
                assert "answer 4" in report
        finally:
            app.shutdown()
            app.server_close()
            thread.join(timeout=2)

    assert original_path.read_bytes() == original_bytes
