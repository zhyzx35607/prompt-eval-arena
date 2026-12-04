import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from typing import ClassVar

from prompt_arena.conversation import ConversationRunner, load_scenario


def test_bundled_conversation_scenarios_are_valid_and_have_scored_turns():
    examples = Path(__file__).resolve().parents[1] / "examples/conversation_scenarios"
    scenarios = [load_scenario(path) for path in sorted(examples.glob("*.yaml"))]
    assert {scenario["id"] for scenario in scenarios} == {"support-correction", "writing-correction"}
    assert all(turn["checks"] for scenario in scenarios for turn in scenario["turns"])


class ChatHandler(BaseHTTPRequestHandler):
    requests: ClassVar[list[dict]] = []

    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        type(self).requests.append(payload)
        messages = payload["messages"]
        system = messages[0]["content"]
        content = "Ready" if len(messages) == 2 else ("Use bullets" if system == "Better prompt" else "I forgot")
        body = json.dumps({
            "choices": [{"message": {"content": content}}],
            "usage": {"prompt_tokens": len(messages), "completion_tokens": 1, "total_tokens": len(messages) + 1},
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


def test_scenario_turns_keep_ordered_private_histories_and_aggregate_scores(tmp_path):
    ChatHandler.requests = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), ChatHandler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    scenario_path = tmp_path / "support.yaml"
    scenario_path.write_text(
        """id: support
title: Support follow-up
system_prompt: Default prompt
turns:
  - id: preference
    user: Remember to use bullets.
    checks:
      - type: contains
        value: Ready
  - id: followup
    user: Summarize the resolution.
    checks:
      - type: exact
        value: Use bullets
""",
        encoding="utf-8",
    )
    try:
        scenario = load_scenario(scenario_path)
        runner = ConversationRunner(
            {"provider": {"type": "openai-compatible", "base_url": f"http://127.0.0.1:{server.server_port}/v1", "model": "test-model"}},
            tmp_path / "results",
        )
        result = runner.run(scenario, [
            {"name": "Baseline", "system_prompt": "Baseline prompt"},
            {"name": "Better", "system_prompt": "Better prompt", "model": "other-model"},
        ])
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    assert [request["messages"][-1]["content"] for request in ChatHandler.requests] == [
        "Remember to use bullets.", "Summarize the resolution.",
        "Remember to use bullets.", "Summarize the resolution.",
    ]
    baseline_second, better_first, better_second = [request["messages"] for request in ChatHandler.requests][1:]
    assert [message["role"] for message in baseline_second] == ["system", "user", "assistant", "user"]
    assert baseline_second[2]["content"] == "Ready"
    assert better_first == [{"role": "system", "content": "Better prompt"}, {"role": "user", "content": "Remember to use bullets."}]
    assert better_second[0]["content"] == "Better prompt"
    assert better_second[2]["content"] == "Ready"
    assert result["variants"][0]["pass_rate"] == 0.5
    assert result["variants"][0]["passed_turns"] == 1
    assert result["variants"][1]["pass_rate"] == 1.0
    assert result["variants"][1]["turns"][1]["response"] == "Use bullets"
    assert result["variants"][1]["token_usage"] == {
        "prompt_tokens": 6, "completion_tokens": 2, "total_tokens": 8, "measured_turns": 2,
    }
    assert result["variants"][1]["turns"][1]["messages"] == better_second
    assert runner.get_conversation(result["id"])["variants"][1]["turns"][1]["response"] == "Use bullets"
    assert runner.list_conversations()[0]["variant_names"] == ["Baseline", "Better"]

