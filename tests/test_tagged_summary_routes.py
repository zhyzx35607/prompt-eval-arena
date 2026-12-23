import csv
import io
import json
from http.server import ThreadingHTTPServer
from threading import Thread
from urllib.error import HTTPError
from urllib.request import urlopen

import pytest

from prompt_arena.runner import EvaluationRunner
from prompt_arena.server import create_handler
from prompt_eval_arena.error_buckets import ErrorBucketStore
from prompt_eval_arena.judge_calibration import JudgeCalibrationStore


CURRENT_ID = "11111111-1111-4111-8111-111111111111"
BASELINE_ID = "22222222-2222-4222-8222-222222222222"


def _evaluation(evaluation_id, created_at, passed):
    return {
        "id": evaluation_id,
        "created_at": created_at,
        "model": "fallback-model",
        "variants": [
            {
                "name": "Prompt A",
                "model": "model-a",
                "rows": [
                    {
                        "case_id": "case-1",
                        "tags": ["reasoning", "中文"],
                        "input": {"question": "问题"},
                        "expected": "答案",
                        "response": "模型回复",
                        "passed": passed,
                        "checks": [{"passed": passed, "detail": "自动评分"}],
                        "case": {"checks": [{"type": "contains", "expected": "答案"}]},
                    }
                ],
            },
            {
                "name": "Prompt B",
                "model": "model-b",
                "rows": [
                    {
                        "case_id": "case-2",
                        "tags": ["reasoning", "中文"],
                        "input": {"question": "另一个问题"},
                        "expected": "答案",
                        "response": "另一个模型回复",
                        "passed": passed,
                        "checks": [{"passed": passed, "detail": "自动评分"}],
                        "case": {"checks": [{"type": "contains", "expected": "答案"}]},
                    }
                ],
            },
        ],
    }


def _get(url):
    with urlopen(url, timeout=5) as response:
        assert response.status == 200
        return json.load(response)


def test_tagged_summary_joins_current_baseline_and_review_evidence(tmp_path):
    storage = tmp_path / "results"
    storage.mkdir()
    current = _evaluation(CURRENT_ID, "2026-12-01T00:00:00Z", False)
    baseline = _evaluation(BASELINE_ID, "2026-11-01T00:00:00Z", False)
    for evaluation in (current, baseline):
        (storage / f"{evaluation['id']}.json").write_text(
            json.dumps(evaluation, ensure_ascii=False), encoding="utf-8",
        )

    JudgeCalibrationStore(storage).save_rating(CURRENT_ID, "Prompt A", "case-1", 0, True)
    ErrorBucketStore(storage).assign(CURRENT_ID, "case-1", "Prompt A", "内容错误")
    config = {
        "provider": {"type": "openai-compatible", "model": "unused"},
        "storage_path": storage,
        "conversation_scenarios_path": tmp_path / "scenarios",
        "templates_path": tmp_path / "templates",
        "failure_workbench_path": tmp_path / "failure-workbench",
    }
    runner = EvaluationRunner(config, [], storage)

    with ThreadingHTTPServer(("127.0.0.1", 0), create_handler(config, runner)) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        endpoint = f"http://127.0.0.1:{server.server_port}/api/tagged-summary/evaluations/{CURRENT_ID}"
        try:
            result = _get(endpoint + f"?baseline_id={BASELINE_ID}")
            assert set(result) == {"groups"}
            reasoning = next(
                group for group in result["groups"]
                if (group["model"], group["variant_name"], group["tag"])
                == ("model-a", "Prompt A", "reasoning")
            )
            assert reasoning["current"]["sample_count"] == 1
            assert reasoning["current"]["score"] == 100.0
            assert reasoning["baseline"]["score"] == 0.0
            assert reasoning["change"]["score_delta"] == 100.0
            assert reasoning["current"]["case_ids"] == ["case-1"]
            case = reasoning["current"]["cases"][0]
            assert case["evaluation_id"] == CURRENT_ID
            assert case["created_at"] == current["created_at"]
            assert case["variant_name"] == "Prompt A"
            assert case["model"] == "model-a"
            assert case["error_category"] == "内容错误"

            without_baseline = _get(endpoint)
            current_only = next(
                group for group in without_baseline["groups"]
                if (group["model"], group["variant_name"], group["tag"])
                == ("model-a", "Prompt A", "reasoning")
            )
            assert current_only["baseline"]["sample_count"] == 0
            assert current_only["change"]["score_delta"] is None

            tag_filtered = _get(endpoint + f"?baseline_id={BASELINE_ID}&tag=reasoning")
            assert {group["tag"] for group in tag_filtered["groups"]} == {"reasoning"}
            assert {group["model"] for group in tag_filtered["groups"]} == {"model-a", "model-b"}

            model_filtered = _get(endpoint + "?baseline_id=" + BASELINE_ID + "&model=model-b")
            assert {group["model"] for group in model_filtered["groups"]} == {"model-b"}
            assert {group["tag"] for group in model_filtered["groups"]} == {"reasoning", "中文"}
            assert len(model_filtered["groups"]) == 2

            tag_and_model_filtered = _get(
                endpoint + f"?baseline_id={BASELINE_ID}&tag=reasoning&model=model-a"
            )
            assert len(tag_and_model_filtered["groups"]) == 1
            assert tag_and_model_filtered["groups"][0]["model"] == "model-a"
            assert tag_and_model_filtered["groups"][0]["tag"] == "reasoning"

            for url, status in (
                (f"http://127.0.0.1:{server.server_port}/api/tagged-summary/evaluations/00000000-0000-4000-8000-000000000000", 404),
                (endpoint + "?baseline_id=00000000-0000-4000-8000-000000000000", 404),
            ):
                with pytest.raises(HTTPError) as error:
                    _get(url)
                assert error.value.code == status
                assert json.load(error.value)["error"]
        finally:
            server.shutdown()
            thread.join(timeout=2)


def test_tagged_summary_grouped_csv_export_preserves_chinese_tags_and_evaluation_bytes(tmp_path):
    storage = tmp_path / "results"
    storage.mkdir()
    evaluation_id = "33333333-3333-4333-8333-333333333333"
    evaluation = {
        "id": evaluation_id,
        "created_at": "2026-12-18T00:00:00Z",
        "variants": [
            {
                "name": "提示词甲",
                "model": "model-a",
                "rows": [
                    {"case_id": "judge-failed", "tags": ["推理", "中文表达"],
                     "checks": [{"passed": False}]},
                    {"case_id": "execution-error", "tags": ["推理", "中文表达"],
                     "error": "请求超时"},
                ],
            },
            {
                "name": "提示词乙",
                "model": "model-b",
                "rows": [
                    {"case_id": "passed", "tags": ["推理"], "checks": [{"passed": True}]},
                ],
            },
        ],
    }
    evaluation_path = storage / f"{evaluation_id}.json"
    original_bytes = json.dumps(evaluation, ensure_ascii=False).encode("utf-8")
    evaluation_path.write_bytes(original_bytes)
    config = {
        "provider": {"type": "openai-compatible", "model": "unused"},
        "storage_path": storage,
        "conversation_scenarios_path": tmp_path / "scenarios",
        "templates_path": tmp_path / "templates",
        "failure_workbench_path": tmp_path / "failure-workbench",
    }
    runner = EvaluationRunner(config, [], storage)

    with ThreadingHTTPServer(("127.0.0.1", 0), create_handler(config, runner)) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        endpoint = f"http://127.0.0.1:{server.server_port}/api/tagged-summary/evaluations/{evaluation_id}"
        try:
            summary = _get(endpoint)
            reasoning = next(
                group for group in summary["groups"]
                if (group["model"], group["variant_name"], group["tag"])
                == ("model-a", "提示词甲", "推理")
            )
            assert reasoning["current"]["sample_count"] == 2
            assert reasoning["current"]["question_count"] == 2
            assert reasoning["current"]["valid_score_count"] == 1
            assert reasoning["current"]["missing_score_count"] == 1
            assert reasoning["current"]["failed_samples"] == 2
            assert reasoning["current"]["judging_failure_samples"] == 1
            assert reasoning["current"]["execution_error_samples"] == 1

            with urlopen(endpoint + "/export.csv", timeout=5) as response:
                assert response.status == 200
                assert response.headers.get_content_type() == "text/csv"
                assert response.headers["Content-Disposition"] == (
                    f'attachment; filename="tagged-summary-{evaluation_id}.csv"'
                )
                exported = response.read().decode("utf-8-sig")
            rows = list(csv.reader(io.StringIO(exported, newline="")))
            assert len(rows) == 4
            group_rows = rows[1:]
            assert any("提示词甲" in row and "推理" in row for row in group_rows)
            assert any("提示词甲" in row and "中文表达" in row for row in group_rows)
            assert any("提示词乙" in row and "推理" in row for row in group_rows)
            assert evaluation_path.read_bytes() == original_bytes
        finally:
            server.shutdown()
            thread.join(timeout=2)
