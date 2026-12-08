import json
from http.server import ThreadingHTTPServer
from threading import Thread
from urllib.request import Request, urlopen

from prompt_arena.runner import EvaluationRunner, load_cases
from prompt_arena.server import create_handler
from prompt_eval_arena.multiturn_cases import list_cases, save_case


def test_multiturn_cases_share_jsonl_without_entering_single_turn_runs(tmp_path):
    case_path = tmp_path / "cases.jsonl"
    case_path.write_text(
        '{"id":"single","input":{"text":"hi"},"expected":"hello",'
        '"checks":[{"type":"exact","expected":"hello"}]}\n',
        encoding="utf-8",
    )
    case = {
        "id": "memory",
        "case_type": "multiturn",
        "title": "记住偏好",
        "system_prompt": "记住用户的更正。",
        "turns": [{"id": "start", "user": "我喜欢安静的地方。"}],
    }

    save_case(case_path, case)
    assert list_cases(case_path) == [case]
    assert [item["id"] for item in load_cases(case_path)] == ["single", "memory"]
    runner = EvaluationRunner(
        {"provider": {}, "cases_path": case_path}, load_cases(case_path), tmp_path / "results"
    )
    assert [item["id"] for item in runner.select_cases()] == ["single"]


def test_multiturn_runner_sends_each_models_own_previous_answer(tmp_path):
    from prompt_arena.runner import ConversationRunner

    class DistinctProvider:
        model = "default"
        kind = "test"
        temperature = 0

        def __init__(self):
            self.calls = []

        def generate_messages(self, messages, model=None):
            self.calls.append((model, [dict(message) for message in messages]))
            return f"{model} answer {len([m for m in messages if m['role'] == 'user'])}", 1.0, {
                "prompt_tokens": 4, "completion_tokens": 2, "total_tokens": 6,
            }

    runner = ConversationRunner({"provider": {}}, tmp_path)
    provider = DistinctProvider()
    runner.provider = provider
    spec = {
        "id": "follow-up",
        "title": "连续追问",
        "system_prompt": "记住前文。",
        "turns": [{"user": "记住我的偏好。"}, {"user": "我刚才说了什么？"}],
        "candidates": [
            {"name": "模型甲", "model": "model-a"},
            {"name": "模型乙", "model": "model-b"},
        ],
    }
    result = runner.run(spec)

    assert provider.calls[1][1][2] == {"role": "assistant", "content": "model-a answer 1"}
    assert provider.calls[3][1][2] == {"role": "assistant", "content": "model-b answer 1"}
    assert provider.calls[3][1][2]["content"] != provider.calls[1][1][2]["content"]
    assert result["candidates"][0]["turns"][1]["token_usage"]["total_tokens"] == 6
    assert result["candidates"][0]["turns"][0]["passed"] is None
    assert result["candidates"][0]["passed"] is None
    assert result["leaderboard"][0]["pass_rate"] is None
    assert all("system_prompt" not in candidate for candidate in spec["candidates"])
    assert runner.get_run(result["id"])["candidates"][1]["turns"][1]["response"] == "model-b answer 2"


def test_multiturn_browser_api_saves_samples_and_hides_them_from_single_turn_picker(tmp_path):
    case_path = tmp_path / "cases.jsonl"
    case_path.write_text(
        '{"id":"single","input":{"text":"hi"},"expected":"hello",'
        '"checks":[{"type":"exact","expected":"hello"}]}\n',
        encoding="utf-8",
    )
    templates = tmp_path / "templates"
    templates.mkdir()
    (templates / "basic.txt").write_text("Respond to {{input.text}}", encoding="utf-8")
    config = {
        "provider": {"model": "local-test"},
        "cases_path": case_path,
        "templates_path": templates,
        "storage_path": tmp_path / "results",
        "failure_workbench_path": tmp_path / "failure-workbench",
        "conversation_scenarios_path": tmp_path / "scenarios",
    }
    runner = EvaluationRunner(config, load_cases(case_path), config["storage_path"])
    app = ThreadingHTTPServer(("127.0.0.1", 0), create_handler(config, runner))
    thread = Thread(target=app.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{app.server_port}"
    case = {
        "id": "follow-up", "name": "保留最新要求", "case_type": "multiturn",
        "system_prompt": "记住更正。", "turns": [{"user": "数量改为五件。"}],
    }
    try:
        with urlopen(f"{base_url}/api/multiturn-cases/examples") as response:
            examples = json.loads(response.read())
        request = Request(
            f"{base_url}/api/multiturn-cases",
            data=json.dumps(case, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(request) as response:
            saved = json.loads(response.read())
        with urlopen(f"{base_url}/api/multiturn-cases") as response:
            reopened = json.loads(response.read())
        with urlopen(f"{base_url}/api/cases") as response:
            single_turn_cases = json.loads(response.read())
    finally:
        app.shutdown()
        app.server_close()

    assert len(examples) == 3
    assert saved == case and reopened == [case]
    assert [item["id"] for item in single_turn_cases] == ["single"]
    assert [item["id"] for item in load_cases(case_path)] == ["single", "follow-up"]
