import json
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer
from threading import Thread
from urllib.parse import quote
from urllib.request import Request, urlopen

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
        "variants": [
            {"name": "完整记录", "model": "完整用量模型", "rows": [
                {"case_id": "题一", "passed": True, "latency_ms": 100,
                 "input_tokens": 1000, "output_tokens": 1000},
            ]},
            {"name": "用量缺失", "model": "缺少用量模型", "rows": [
                {"case_id": "题一", "passed": True, "latency_ms": 50,
                 "input_tokens": 1000, "output_tokens": None},
            ]},
            {"name": "待清除价格", "model": "待清除单价模型", "rows": [
                {"case_id": "题一", "passed": True, "latency_ms": 75,
                 "input_tokens": 1000, "output_tokens": 1000},
            ]},
            {"name": "含失败回答", "model": "含失败回答模型", "rows": [
                {"case_id": "题一", "passed": True, "latency_ms": 80,
                 "input_tokens": 1000, "output_tokens": 1000},
                {"case_id": "题二", "passed": False, "latency_ms": None,
                 "input_tokens": 100, "output_tokens": 20, "error": "请求失败"},
            ]},
        ],
    }
    (storage / f"{evaluation_id}.json").write_text(json.dumps(evaluation), encoding="utf-8")
    runner = EvaluationRunner(config, [], storage)
    app = ThreadingHTTPServer(("127.0.0.1", 0), create_handler(config, runner))
    thread = Thread(target=app.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{app.server_port}"
    finally:
        app.shutdown()
        app.server_close()
        thread.join(timeout=2)


def test_model_selection_flow_uses_confirmed_prices_and_exports_filtered_costs(model_value_url):
    base_url = model_value_url
    evaluation_id = "33333333-3333-4333-8333-333333333333"

    with urlopen(base_url) as response:
        evaluation_page = response.read().decode("utf-8")
    assert 'href="/model-value-map.html"' in evaluation_page
    assert 'id="model-value-map-link"' in evaluation_page

    with urlopen(f"{base_url}/app.js") as response:
        app_script = response.read().decode("utf-8")
    assert "/model-value-map.html?evaluation_id=${encodeURIComponent(result.id)}" in app_script

    with urlopen(f"{base_url}/model-value-map.html?evaluation_id={evaluation_id}") as response:
        model_map_page = response.read().decode("utf-8")
    assert response.status == 200
    assert 'id="evaluation-select"' in model_map_page
    assert 'id="candidate-rows"' in model_map_page
    assert 'id="csv-export"' in model_map_page

    with urlopen(f"{base_url}/model-value-map.js") as response:
        model_map_script = response.read().decode("utf-8")
    assert "new URLSearchParams(location.search).get('evaluation_id')" in model_map_script

    with urlopen(f"{base_url}/api/evaluations/{evaluation_id}/model-value-map") as response:
        unpriced_data = json.loads(response.read())
    assert all(candidate["estimated_cost_usd"] is None for candidate in unpriced_data["candidates"])
    assert all(candidate["cost_unknown_reasons"] for candidate in unpriced_data["candidates"])

    updated_prices = {
        "prices": {
            "完整用量模型": {"input_price_per_million": 3, "output_price_per_million": 10},
            "缺少用量模型": {"input_price_per_million": 3, "output_price_per_million": 10},
            "待清除单价模型": {"input_price_per_million": 3, "output_price_per_million": 10},
            "含失败回答模型": {"input_price_per_million": 3, "output_price_per_million": 10},
        },
    }
    request = Request(
        f"{base_url}/api/evaluations/{evaluation_id}/model-value-map/prices",
        data=json.dumps(updated_prices).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="PUT",
    )
    with urlopen(request) as response:
        saved = json.loads(response.read())
    assert saved["prices"]["完整用量模型"]["input_price_per_million"] == 3

    with urlopen(f"{base_url}/api/evaluations/{evaluation_id}/model-value-map") as response:
        data = json.loads(response.read())
    complete, incomplete, to_clear, with_failure = data["candidates"]
    assert complete["total_input_tokens"] == 1000
    assert complete["total_output_tokens"] == 1000
    assert complete["input_price_per_million"] == 3
    assert complete["output_price_per_million"] == 10
    assert complete["estimated_cost_usd"] == 0.013
    assert incomplete["estimated_cost_usd"] is None
    assert incomplete["cost_unknown_reasons"]
    assert to_clear["estimated_cost_usd"] == 0.013
    assert with_failure["failure_count"] == 1

    csv_url = f"{base_url}/api/evaluations/{evaluation_id}/model-value-map.csv"
    with urlopen(csv_url) as response:
        all_rows = response.read().decode("utf-8-sig")
    assert "0.013" in all_rows
    assert "缺少用量模型" in all_rows
    assert "未知" in all_rows
    assert "费用估算口径" in all_rows
    assert "含失败回答模型" not in all_rows

    with urlopen(csv_url + "?exclude_failures=false") as response:
        failures_included_csv = response.read().decode("utf-8-sig")
    assert "完整用量模型" in failures_included_csv
    assert "含失败回答模型" in failures_included_csv
    assert "未启用" in failures_included_csv

    with urlopen(csv_url + "?min_score=1&max_latency_ms=100&max_cost=0.013") as response:
        filtered_rows = response.read().decode("utf-8-sig")
    assert "完整用量模型" in filtered_rows
    assert "0.013" in filtered_rows
    assert "缺少用量模型" not in filtered_rows

    clear_price = Request(
        f"{base_url}/api/evaluations/{evaluation_id}/model-value-map/prices/{quote('待清除单价模型', safe='')}",
        method="DELETE",
    )
    with urlopen(clear_price) as response:
        after_clear = json.loads(response.read())
    cleared = next(candidate for candidate in after_clear["candidates"]
                   if candidate["model"] == "待清除单价模型")
    assert cleared["estimated_cost_usd"] is None
    assert cleared["cost_status"] == "未知"
    assert "未填写输入单价" in cleared["cost_unknown_reasons"]

    with urlopen(csv_url + "?max_cost=1") as response:
        budget_rows = response.read().decode("utf-8-sig")
    assert "待清除单价模型" not in budget_rows


def test_concurrent_model_price_updates_merge_without_overwriting_each_other(model_value_url):
    evaluation_id = "33333333-3333-4333-8333-333333333333"
    url = f"{model_value_url}/api/evaluations/{evaluation_id}/model-value-map/prices"
    updates = [
        {"model": "完整用量模型", "price": {
            "input_price_per_million": 3, "output_price_per_million": 10,
        }},
        {"model": "缺少用量模型", "price": {
            "input_price_per_million": 5, "output_price_per_million": 12,
        }},
    ]

    def update_price(update):
        request = Request(
            url,
            data=json.dumps(update).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="PATCH",
        )
        with urlopen(request) as response:
            return json.loads(response.read())

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(update_price, updates))

    assert len(results) == 2
    with urlopen(url.replace("/prices", "")) as response:
        saved = json.loads(response.read())
    assert saved["prices"]["完整用量模型"] == updates[0]["price"]
    assert saved["prices"]["缺少用量模型"] == updates[1]["price"]
