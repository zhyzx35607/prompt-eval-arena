import json
from http.server import ThreadingHTTPServer
from threading import Thread
from urllib.request import urlopen

import pytest

from prompt_arena.runner import EvaluationRunner
from prompt_arena.server import create_handler


@pytest.fixture
def model_value_url(tmp_path):
    storage = tmp_path / "results"
    storage.mkdir()
    config = {
        "provider": {"type": "openai-compatible", "base_url": "http://127.0.0.1:1/v1", "model": "unused"},
        "storage_path": storage,
        "conversation_scenarios_path": tmp_path / "scenarios",
        "templates_path": tmp_path / "templates",
        "failure_workbench_path": tmp_path / "failure-workbench",
    }
    evaluation_id = "33333333-3333-4333-8333-333333333333"
    evaluation = {
        "id": evaluation_id,
        "model_value_map": {"prices": {
            "完整用量模型": {"input_price_per_million": 2, "output_price_per_million": 10},
            "缺少用量模型": {"input_price_per_million": 2, "output_price_per_million": 10},
        }},
        "variants": [
            {"name": "完整记录", "model": "完整用量模型", "rows": [
                {"case_id": "题一", "passed": True, "latency_ms": 100,
                 "input_tokens": 1000, "output_tokens": 1000},
            ]},
            {"name": "用量缺失", "model": "缺少用量模型", "rows": [
                {"case_id": "题一", "passed": True, "latency_ms": 50,
                 "input_tokens": 1000, "output_tokens": None},
            ]},
        ],
    }
    (storage / f"{evaluation_id}.json").write_text(json.dumps(evaluation), encoding="utf-8")
    runner = EvaluationRunner(config, [], storage)
    app = ThreadingHTTPServer(("127.0.0.1", 0), create_handler(config, runner))
    thread = Thread(target=app.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{app.server_port}/api/evaluations/{evaluation_id}/model-value-map.csv"
    finally:
        app.shutdown()
        app.server_close()
        thread.join(timeout=2)


def test_csv_export_applies_page_thresholds_and_keeps_unknown_cost_unfiltered_only(model_value_url):
    with urlopen(model_value_url) as response:
        all_rows = response.read().decode("utf-8-sig")
    assert "完整用量模型" in all_rows
    assert "缺少用量模型" in all_rows
    assert "未知" in all_rows

    with urlopen(model_value_url + "?min_score=1&max_latency_ms=100&max_cost=0.02") as response:
        filtered_rows = response.read().decode("utf-8-sig")
    assert "完整用量模型" in filtered_rows
    assert "0.012" in filtered_rows
    assert "缺少用量模型" not in filtered_rows
