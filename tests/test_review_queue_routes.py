import json
from http.server import ThreadingHTTPServer
from threading import Thread
from urllib.parse import quote
from urllib.request import Request, urlopen

from prompt_arena.runner import EvaluationRunner
from prompt_arena.server import create_handler


def test_review_queue_routes_return_answers_and_write_conclusions_to_results(tmp_path):
    storage = tmp_path / "results"
    storage.mkdir()
    evaluation_id = "33333333-3333-4333-8333-333333333333"
    evaluation = {
        "id": evaluation_id,
        "created_at": "2026-12-09T12:00:00+00:00",
        "model": "test-model",
        "variants": [
            {
                "name": "候选甲",
                "model": "model-alpha",
                "rows": [{
                    "case_id": "case/1", "input": "原始问题", "expected": "参考答案",
                    "response": "回答甲", "passed": True,
                    "checks": [{"type": "exact", "detail": "匹配", "passed": True}],
                }],
            },
            {
                "name": "候选乙",
                "model": "model-beta",
                "rows": [{
                    "case_id": "case/1", "input": "原始问题", "expected": "参考答案",
                    "response": "回答乙", "passed": False,
                    "checks": [{"type": "exact", "detail": "不匹配", "passed": False}],
                }],
            },
        ],
    }
    (storage / f"{evaluation_id}.json").write_text(json.dumps(evaluation, ensure_ascii=False), encoding="utf-8")
    config = {
        "provider": {"type": "openai-compatible", "base_url": "http://127.0.0.1:1/v1", "model": "unused"},
        "storage_path": storage,
        "conversation_scenarios_path": tmp_path / "scenarios",
        "templates_path": tmp_path / "templates",
        "failure_workbench_path": tmp_path / "failure-workbench",
    }
    server = ThreadingHTTPServer(("127.0.0.1", 0), create_handler(config, EvaluationRunner(config, [], storage)))
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    case_path = quote("case/1", safe="")
    try:
        add_request = Request(
            f"{base_url}/api/review-queue/evaluations/{evaluation_id}/cases/{case_path}",
            data=json.dumps({"variant_names": ["候选甲", "候选乙"], "note": "请复核"}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(add_request) as response:
            added = json.loads(response.read())
            assert response.status == 201
        assert added["status"] == "pending"
        assert added["input"] == "原始问题"
        assert [variant["row"]["response"] for variant in added["variants"]] == ["回答甲", "回答乙"]
        assert [variant["model"] for variant in added["variants"]] == ["model-alpha", "model-beta"]

        decision_request = Request(
            f"{base_url}/api/review-queue/evaluations/{evaluation_id}/cases/{case_path}",
            data=json.dumps({"winner": "候选乙", "note": "回答乙更完整"}).encode(),
            headers={"Content-Type": "application/json"},
            method="PUT",
        )
        with urlopen(decision_request) as response:
            decided = json.loads(response.read())
            assert response.status == 200
        assert decided["status"] == "done"
        assert decided["winner"] == "候选乙"

        with urlopen(f"{base_url}/api/review-queue") as response:
            queue = json.loads(response.read())
        assert [item["case_id"] for item in queue["items"] if item["status"] == "pending"] == []

        with urlopen(f"{base_url}/api/evaluations/{evaluation_id}") as response:
            result = json.loads(response.read())
        assert result["manual_reviews"][0]["winner"] == "候选乙"
        assert result["manual_reviews"][0]["note"] == "回答乙更完整"

        with urlopen(f"{base_url}/api/evaluations/{evaluation_id}/report.html") as response:
            report = response.read().decode("utf-8")
        assert "人工复核结论" in report
        assert "回答乙更完整" in report
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
