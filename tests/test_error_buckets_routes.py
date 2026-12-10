import json
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from threading import Thread
from urllib.parse import quote
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from prompt_arena.runner import EvaluationRunner
from prompt_arena.server import create_handler


@contextmanager
def running_server(config, storage):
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
    with urlopen(url) as response:
        return json.loads(response.read())


def request_json(base_url, method, path, payload):
    request = Request(
        f"{base_url}{path}",
        data=json.dumps(payload, ensure_ascii=False).encode(),
        headers={"Content-Type": "application/json"},
        method=method,
    )
    try:
        with urlopen(request) as response:
            return response.status, json.loads(response.read())
    except HTTPError as response:
        return response.code, json.loads(response.read())


def assign_category(base_url, evaluation_id, case_id, category):
    return request_json(
        base_url,
        "PUT",
        f"/api/error-buckets/evaluations/{evaluation_id}/cases/{quote(case_id, safe='')}",
        {"variant_name": "候选提示词", "category": category},
    )


def test_error_buckets_save_failure_categories_and_restore_them_after_restart(tmp_path):
    storage = tmp_path / "results"
    storage.mkdir()
    evaluation_id = "44444444-4444-4444-8444-444444444444"
    evaluation = {
        "id": evaluation_id,
        "created_at": "2026-12-10T12:00:00+00:00",
        "model": "integration-model",
        "variants": [
            {
                "name": "候选提示词",
                "model": "integration-model",
                "rows": [
                    {
                        "case_id": "遗漏样本",
                        "input": "列出三项要求",
                        "expected": "甲、乙、丙",
                        "response": "甲、乙",
                        "passed": False,
                        "checks": [{"type": "contains", "detail": "缺少丙", "passed": False}],
                    },
                    {
                        "case_id": "事实样本",
                        "input": "首都是什么？",
                        "expected": "巴黎",
                        "response": "里昂",
                        "passed": False,
                        "checks": [{"type": "exact", "detail": "答案不匹配", "passed": False}],
                    },
                    {
                        "case_id": "通过样本",
                        "input": "首都是什么？",
                        "expected": "巴黎",
                        "response": "巴黎",
                        "passed": True,
                        "checks": [{"type": "exact", "detail": "完全匹配", "passed": True}],
                    },
                ],
            },
            {
                "name": "基线提示词",
                "model": "integration-model",
                "rows": [
                    {
                        "case_id": "遗漏样本", "input": "列出三项要求", "expected": "甲、乙、丙",
                        "response": "甲", "passed": False,
                        "checks": [{"type": "contains", "detail": "缺少要求", "passed": False}],
                    },
                    {
                        "case_id": "事实样本", "input": "首都是什么？", "expected": "巴黎",
                        "response": "马赛", "passed": False,
                        "checks": [{"type": "exact", "detail": "答案不匹配", "passed": False}],
                    },
                ],
            },
            {
                "name": "未入选提示词",
                "model": "integration-model",
                "rows": [{
                    "case_id": "遗漏样本", "input": "列出三项要求", "expected": "甲、乙、丙",
                    "response": "乙", "passed": False,
                    "checks": [{"type": "contains", "detail": "缺少要求", "passed": False}],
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

    with running_server(config, storage) as base_url:
        assert assign_category(base_url, evaluation_id, "遗漏样本", "遗漏要求")[0] == 200
        assert assign_category(base_url, evaluation_id, "遗漏样本", "格式错误")[0] == 200
        assert assign_category(base_url, evaluation_id, "事实样本", "事实错误")[0] == 200
        status, error = assign_category(base_url, evaluation_id, "事实样本", "未分类")
        assert status == 400
        assert error["error"] == "“未分类”是系统保留的问题类型"
        queue_path = f"/api/review-queue/evaluations/{evaluation_id}/cases/{quote('遗漏样本', safe='')}"
        status, _ = request_json(
            base_url, "POST", queue_path,
            {"variant_names": ["候选提示词", "基线提示词"], "note": "比较是否完整"},
        )
        assert status == 201
        status, review = request_json(
            base_url, "PUT", queue_path,
            {"winner": "候选提示词", "note": "候选回答更完整"},
        )
        assert status == 200
        assert review["status"] == "done"
        assert review["winner"] == "候选提示词"

        summary = get_json(f"{base_url}/api/error-buckets/evaluations/{evaluation_id}")
        assert summary["failure_count"] == 5
        category_counts = {
            item["name"]: (item["count"], item["ratio"])
            for item in summary["categories"]
            if item["name"] in {"格式错误", "事实错误", "未分类"}
        }
        assert category_counts == {
            "格式错误": (1, 0.2), "事实错误": (1, 0.2), "未分类": (3, 0.6),
        }

    with running_server(config, storage) as base_url:
        detail = get_json(f"{base_url}/api/error-buckets/evaluations/{evaluation_id}?category={quote('格式错误')}")
        assert detail["evaluation_id"] == evaluation_id
        assert detail["failure_count"] == 5
        assert len(detail["items"]) == 1
        item = detail["items"][0]
        assert item["case_id"] == "遗漏样本"
        assert item["variant_name"] == "候选提示词"
        assert item["category"] == "格式错误"
        assert item["score"] == 0
        assert item["response"] == "甲、乙"
        assert item["queue_review"] == {
            "status": "done",
            "winner": "候选提示词",
            "note": "候选回答更完整",
            "variant_names": ["候选提示词", "基线提示词"],
        }

        unclassified = get_json(
            f"{base_url}/api/error-buckets/evaluations/{evaluation_id}?category={quote('未分类')}"
        )
        unrelated_variant = next(
            item for item in unclassified["items"] if item["variant_name"] == "未入选提示词"
        )
        assert unrelated_variant["case_id"] == "遗漏样本"
        assert unrelated_variant["queue_review"] is None
