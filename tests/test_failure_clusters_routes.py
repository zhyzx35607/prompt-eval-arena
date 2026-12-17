import json
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from threading import Thread
from urllib.error import HTTPError
from urllib.request import urlopen

import pytest

from prompt_arena.runner import EvaluationRunner
from prompt_arena.server import create_handler


EVALUATION_ID = "11111111-1111-4111-8111-111111111111"


@contextmanager
def running_server(tmp_path, extra_variants=()):
    storage = tmp_path / "results"
    storage.mkdir()
    evaluation = {
        "id": EVALUATION_ID,
        "variants": [
            {
                "name": "提示词 A",
                "rows": [
                    {
                        "case_id": "缺少内容",
                        "response": "回答不完整",
                        "passed": False,
                        "checks": [{"type": "contains", "passed": False, "detail": "缺少条件"}],
                    },
                    {
                        "case_id": "调用失败",
                        "error": "provider unavailable",
                        "checks": None,
                    },
                ],
            },
            {
                "name": "提示词 B",
                "rows": [{
                    "case_id": "格式错误",
                    "response": "not json",
                    "passed": False,
                    "checks": [{"type": "json", "passed": False, "detail": "JSON 无效"}],
                }],
            },
        ] + list(extra_variants),
    }
    (storage / f"{EVALUATION_ID}.json").write_text(
        json.dumps(evaluation, ensure_ascii=False), encoding="utf-8",
    )
    config = {
        "provider": {"type": "openai-compatible", "model": "unused"},
        "storage_path": storage,
        "conversation_scenarios_path": tmp_path / "scenarios",
        "templates_path": tmp_path / "templates",
        "failure_workbench_path": tmp_path / "failure-workbench",
    }
    server = ThreadingHTTPServer(
        ("127.0.0.1", 0),
        create_handler(config, EvaluationRunner(config, [], storage)),
    )
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def get_json(url):
    with urlopen(url, timeout=5) as response:
        assert response.status == 200
        return json.loads(response.read())


def test_failure_clusters_route_returns_representatives_and_raw_scores(tmp_path):
    with running_server(tmp_path) as base_url:
        result = get_json(f"{base_url}/api/evaluations/{EVALUATION_ID}/failure-clusters")

    assert result["evaluation_id"] == EVALUATION_ID
    assert result["failure_count"] == 3
    assert {group["reason"]: group["count"] for group in result["groups"]} == {
        "contains": 1,
        "json": 1,
        "provider_error": 1,
    }
    contains = next(group for group in result["groups"] if group["reason"] == "contains")
    example = contains["examples"][0]
    assert example["row"]["case_id"] == "缺少内容"
    assert example["row"]["response"] == "回答不完整"
    assert example["checks"][example["check_index"]] == example["check"]
    assert example["check"]["detail"] == "缺少条件"


def test_failure_clusters_route_filters_variant_and_returns_empty_state(tmp_path):
    with running_server(tmp_path) as base_url:
        result = get_json(
            f"{base_url}/api/evaluations/{EVALUATION_ID}/failure-clusters?variant_name=%E6%8F%90%E7%A4%BA%E8%AF%8D%20B"
        )

    assert result["variant_name"] == "提示词 B"
    assert result["failure_count"] == 1
    assert result["groups"][0]["examples"][0]["variant_name"] == "提示词 B"


def test_failure_clusters_route_can_return_all_examples_when_requested(tmp_path):
    rows = [
        {"case_id": f"失败案例 {index}", "checks": [{"type": "contains", "passed": False}]}
        for index in range(5)
    ]
    extra_variants = [{"name": "重复失败", "rows": rows}]
    with running_server(tmp_path, extra_variants) as base_url:
        default_result = get_json(
            f"{base_url}/api/evaluations/{EVALUATION_ID}/failure-clusters?variant_name=%E9%87%8D%E5%A4%8D%E5%A4%B1%E8%B4%A5"
        )
        full_result = get_json(
            f"{base_url}/api/evaluations/{EVALUATION_ID}/failure-clusters?variant_name=%E9%87%8D%E5%A4%8D%E5%A4%B1%E8%B4%A5&all_examples=true"
        )

    assert len(default_result["groups"][0]["examples"]) == 3
    assert len(full_result["groups"][0]["examples"]) == 5


def test_failure_clusters_route_returns_404_for_unknown_evaluation(tmp_path):
    with running_server(tmp_path) as base_url:
        with pytest.raises(HTTPError) as error:
            urlopen(f"{base_url}/api/evaluations/22222222-2222-4222-8222-222222222222/failure-clusters")

    assert error.value.code == 404
    assert "找不到" in json.loads(error.value.read())["error"]
