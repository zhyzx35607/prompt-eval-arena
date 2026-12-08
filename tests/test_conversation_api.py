import json
from http.server import ThreadingHTTPServer
from threading import Thread
from urllib.request import Request, urlopen

from prompt_arena.runner import EvaluationRunner
from prompt_arena.server import create_handler


def test_web_api_lists_and_reopens_a_saved_conversation_transcript(tmp_path):
    storage = tmp_path / "results"
    storage.mkdir()
    scenarios = tmp_path / "scenarios"
    scenarios.mkdir()
    config = {
        "provider": {"type": "openai-compatible", "base_url": "http://127.0.0.1:1/v1", "model": "unused"},
        "storage_path": storage,
        "conversation_scenarios_path": scenarios,
        "templates_path": tmp_path / "templates",
        "failure_workbench_path": tmp_path / "failure-workbench",
    }
    run_id = "123e4567-e89b-12d3-a456-426614174000"
    transcript = {
        "id": run_id, "type": "conversation_run", "created_at": "2026-12-04T00:00:00+00:00",
        "model": "test-model", "candidate_count": 1, "turn_count": 1,
        "dataset": {"id": "test", "title": "Test"}, "judge_model": None,
        "leaderboard": [{"name": "Memory", "passed_turns": 1, "turn_count": 1}],
        "turns": [{"user": "Where is my lab?", "checks": [{"type": "contains", "passed": True}]}],
        "candidates": [{"name": "Memory", "turns": [{"turn_number": 1, "response": "Harbor Station"}]}],
    }
    (storage / f"{run_id}.json").write_text(json.dumps(transcript), encoding="utf-8")
    runner = EvaluationRunner(config, [], storage)
    app = ThreadingHTTPServer(("127.0.0.1", 0), create_handler(config, runner))
    thread = Thread(target=app.serve_forever, daemon=True)
    thread.start()
    try:
        with urlopen(f"http://127.0.0.1:{app.server_port}/api/conversation-runs") as response:
            saved_runs = json.loads(response.read())
        with urlopen(f"http://127.0.0.1:{app.server_port}/api/conversation-runs/{run_id}") as response:
            reopened = json.loads(response.read())
        review_request = Request(
            f"http://127.0.0.1:{app.server_port}/api/conversation-runs/{run_id}/reviews",
            data=json.dumps({
                "candidate_index": 0,
                "turn_number": 1,
                "status": "pass",
                "note": "保留了前文地点信息",
            }).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(review_request) as response:
            saved_review = json.loads(response.read())
        with urlopen(f"http://127.0.0.1:{app.server_port}/api/conversation-runs/{run_id}") as response:
            reopened_after_review = json.loads(response.read())
        with urlopen(f"http://127.0.0.1:{app.server_port}/api/conversation-runs/{run_id}/export.json") as response:
            exported = json.loads(response.read())
            export_disposition = response.headers["Content-Disposition"]
    finally:
        app.shutdown()
        app.server_close()
        thread.join(timeout=2)

    assert [item["id"] for item in saved_runs] == [run_id]
    assert reopened["candidates"][0]["turns"][0]["response"] == "Harbor Station"
    assert saved_review["manual_reviews"]["0"]["1"] == {"status": "pass", "note": "保留了前文地点信息"}
    assert reopened_after_review["manual_reviews"]["0"]["1"]["status"] == "pass"
    assert exported["manual_reviews"]["0"]["1"]["note"] == "保留了前文地点信息"
    assert "attachment" in export_disposition
