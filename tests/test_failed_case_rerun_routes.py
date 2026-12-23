import json
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from prompt_arena.runner import EvaluationRunner
from prompt_arena.server import create_handler


@contextmanager
def running_server(config, runner):
    server = ThreadingHTTPServer(("127.0.0.1", 0), create_handler(config, runner))
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def request_json(base_url, method, path, payload=None, *, raw_body=None):
    body = raw_body
    if body is None and payload is not None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = Request(
        f"{base_url}{path}",
        data=body,
        headers={"Content-Type": "application/json"},
        method=method,
    )
    try:
        with urlopen(request) as response:
            return response.status, json.loads(response.read())
    except HTTPError as response:
        return response.code, json.loads(response.read())


def _config(tmp_path, storage):
    return {
        "provider": {
            "type": "openai-compatible",
            "base_url": "http://127.0.0.1:1/v1",
            "model": "unused",
        },
        "storage_path": storage,
        "conversation_scenarios_path": tmp_path / "scenarios",
        "templates_path": tmp_path / "templates",
        "failure_workbench_path": tmp_path / "failure-workbench",
    }


def _case(case_id="failed-case", *, case_type=None):
    case = {
        "id": case_id,
        "input": {"question": "What is the shipping window?"},
        "expected": "Two business days.",
        "checks": [{"type": "contains", "value": "business days"}],
        "tags": ["shipping"],
    }
    if case_type is not None:
        case["case_type"] = case_type
    return case


def _evaluation(
    evaluation_id,
    case,
    *,
    row_passed=False,
    template="Saved {{input.question}}",
    dataset_id="aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
):
    return {
        "id": evaluation_id,
        "created_at": "2026-12-23T00:00:00+00:00",
        "dataset_id": dataset_id,
        "provider": "ollama",
        "model": "evaluation-model",
        "generation_settings": {
            "provider": "evaluation-provider",
            "model": "evaluation-model",
            "temperature": 0.65,
        },
        "variants": [{
            "name": "Original prompt",
            "template": template,
            "model": "variant-model",
            "generation_settings": {
                "provider": "variant-provider",
                "model": "variant-model",
                "temperature": 0.35,
            },
            "rows": [{
                "case_id": case["id"],
                "case": case,
                "input": case["input"],
                "expected": case["expected"],
                "response": "The answer was unclear.",
                "checks": [{"type": "contains", "passed": False}],
                "passed": row_passed,
            }],
        }],
    }


def _save_evaluation(storage, evaluation):
    path = storage / f"{evaluation['id']}.json"
    path.write_text(json.dumps(evaluation, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def test_failed_case_rerun_route_runs_one_saved_failure_without_mutating_source(tmp_path, monkeypatch):
    storage = tmp_path / "results"
    storage.mkdir()
    evaluation_id = "123e4567-e89b-12d3-a456-426614174000"
    case = _case()
    evaluation = _evaluation(evaluation_id, case)
    evaluation_path = _save_evaluation(storage, evaluation)
    original_bytes = evaluation_path.read_bytes()
    config = _config(tmp_path, storage)
    runner = EvaluationRunner(config, [], storage)
    calls = []
    rerun_result = {
        "id": "abcdefab-cdef-4abc-8def-abcdefabcdef",
        "selected_case_ids": [case["id"]],
        "variants": [{
            "name": "Original prompt",
            "model": "variant-model",
            "template": "Replacement {{input.question}}",
            "rows": [{"case_id": case["id"], "input": case["input"]}],
        }, {
            "name": "Comparison prompt",
            "model": "comparison-model",
            "template": "Comparison",
            "rows": [{"case_id": case["id"], "input": case["input"]}],
        }],
        "marker": "deterministic rerun",
    }

    def fake_run(variants, **options):
        calls.append((variants, options))
        return json.loads(json.dumps(rerun_result))

    monkeypatch.setattr(runner, "run", fake_run)
    endpoint = f"/api/evaluations/{evaluation_id}/cases/{case['id']}/rerun"

    with running_server(config, runner) as base_url:
        status, result = request_json(base_url, "POST", endpoint, {
            "variant_name": "Original prompt",
            "prompt": "Replacement {{input.question}}",
        })

    assert status == 201
    assert result["marker"] == "deterministic rerun"
    assert result["side_by_side_reviews"] == [{
        "variant_a": "Original prompt",
        "variant_b": "Comparison prompt",
        "summary": {
            "a": 0,
            "b": 0,
            "tie": 0,
            "reviewed": 0,
            "total": 1,
            "remaining": 1,
            "a_name": "Original prompt",
            "b_name": "Comparison prompt",
        },
    }]
    assert calls == [(
        [{"name": "Original prompt", "template": "Replacement {{input.question}}"}],
        {
            "case_snapshots": [case],
            "dataset_id": evaluation["dataset_id"],
            "provider_settings": {
                "type": "variant-provider",
                "model": "variant-model",
                "temperature": 0.35,
            },
            "rerun_source": {
                "evaluation_id": evaluation_id,
                "variant_name": "Original prompt",
                "case_id": case["id"],
            },
        },
    )]
    assert evaluation_path.read_bytes() == original_bytes


def test_failed_case_rerun_route_accepts_error_row_without_passed_flag(tmp_path, monkeypatch):
    storage = tmp_path / "results"
    storage.mkdir()
    evaluation_id = "123e4567-e89b-12d3-a456-426614174000"
    case = _case()
    evaluation = _evaluation(evaluation_id, case)
    row = evaluation["variants"][0]["rows"][0]
    row.pop("passed")
    row["error"] = "provider unavailable"
    _save_evaluation(storage, evaluation)
    config = _config(tmp_path, storage)
    runner = EvaluationRunner(config, [], storage)
    calls = []

    def fake_run(variants, **options):
        calls.append((variants, options))
        return {
            "id": "abcdefab-cdef-4abc-8def-abcdefabcdef",
            "variants": [{
                "name": "Original prompt",
                "template": "Saved {{input.question}}",
                "rows": [{"case_id": case["id"]}],
            }],
        }

    monkeypatch.setattr(runner, "run", fake_run)
    endpoint = f"/api/evaluations/{evaluation_id}/cases/{case['id']}/rerun"

    with running_server(config, runner) as base_url:
        status, response = request_json(base_url, "POST", endpoint, {
            "variant_name": "Original prompt",
        })

    assert status == 201
    assert response["id"] == "abcdefab-cdef-4abc-8def-abcdefabcdef"
    assert calls and calls[0][1]["case_snapshots"] == [case]


@pytest.mark.parametrize(
    ("scenario", "payload", "case_id", "expected_status", "expected_error"),
    [
        ("passed", {"variant_name": "Original prompt"}, "failed-case", 400, "只能重新评测未通过的样例"),
        ("unknown-case", {"variant_name": "Original prompt"}, "missing-case", 404, "原评测中找不到这道样例"),
        ("missing-snapshot", {"variant_name": "Original prompt"}, "failed-case", 400, "原评测未保存完整样例快照，无法安全重跑"),
        ("mismatched-snapshot", {"variant_name": "Original prompt"}, "failed-case", 400, "原评测未保存完整样例快照，无法安全重跑"),
        ("missing-checks", {"variant_name": "Original prompt"}, "failed-case", 400, "原评测未保存有效评分项，无法安全重跑"),
        ("empty-checks", {"variant_name": "Original prompt"}, "failed-case", 400, "原评测未保存有效评分项，无法安全重跑"),
        ("missing-template", {"variant_name": "Original prompt"}, "failed-case", 400, "原评测未保存提示词模板，无法安全重跑"),
        ("empty-prompt", {"variant_name": "Original prompt", "prompt": "   "}, "failed-case", 400, "新提示词不能为空"),
        ("multiturn", {"variant_name": "Original prompt"}, "failed-case", 400, "多轮对话样例必须在多轮评测工作区重跑"),
    ],
)
def test_failed_case_rerun_route_rejects_invalid_sources(
    tmp_path, monkeypatch, scenario, payload, case_id, expected_status, expected_error,
):
    storage = tmp_path / "results"
    storage.mkdir()
    evaluation_id = "123e4567-e89b-12d3-a456-426614174000"
    case = _case(case_id="failed-case", case_type="multiturn" if scenario == "multiturn" else None)
    evaluation = _evaluation(
        evaluation_id,
        case,
        row_passed=scenario == "passed",
        template="   " if scenario == "missing-template" else "Saved {{input.question}}",
    )
    if scenario == "missing-snapshot":
        evaluation["variants"][0]["rows"][0].pop("case")
    elif scenario == "mismatched-snapshot":
        evaluation["variants"][0]["rows"][0]["case"] = _case("different-case")
    elif scenario == "missing-checks":
        evaluation["variants"][0]["rows"][0]["case"].pop("checks")
    elif scenario == "empty-checks":
        evaluation["variants"][0]["rows"][0]["case"]["checks"] = []
    _save_evaluation(storage, evaluation)
    config = _config(tmp_path, storage)
    runner = EvaluationRunner(config, [], storage)
    run_called = False

    def unexpected_run(*args, **kwargs):
        nonlocal run_called
        run_called = True

    monkeypatch.setattr(runner, "run", unexpected_run)
    endpoint = f"/api/evaluations/{evaluation_id}/cases/{case_id}/rerun"

    with running_server(config, runner) as base_url:
        status, response = request_json(base_url, "POST", endpoint, payload)

    assert status == expected_status
    assert response["error"] == expected_error
    assert run_called is False


def test_failed_case_rerun_route_rejects_malformed_json(tmp_path, monkeypatch):
    storage = tmp_path / "results"
    storage.mkdir()
    evaluation_id = "123e4567-e89b-12d3-a456-426614174000"
    case = _case()
    _save_evaluation(storage, _evaluation(evaluation_id, case))
    config = _config(tmp_path, storage)
    runner = EvaluationRunner(config, [], storage)
    monkeypatch.setattr(runner, "run", lambda *args, **kwargs: pytest.fail("run must not be called"))
    endpoint = f"/api/evaluations/{evaluation_id}/cases/{case['id']}/rerun"

    with running_server(config, runner) as base_url:
        status, response = request_json(base_url, "POST", endpoint, raw_body=b"not-json")

    assert status == 400
    assert response["error"] == "JSON 格式有误，请检查请求内容"


def test_failed_case_rerun_route_rejects_unknown_evaluation(tmp_path, monkeypatch):
    storage = tmp_path / "results"
    storage.mkdir()
    config = _config(tmp_path, storage)
    runner = EvaluationRunner(config, [], storage)
    monkeypatch.setattr(runner, "run", lambda *args, **kwargs: pytest.fail("run must not be called"))

    with running_server(config, runner) as base_url:
        status, response = request_json(
            base_url,
            "POST",
            "/api/evaluations/123e4567-e89b-12d3-a456-426614174000/cases/failed-case/rerun",
            {"variant_name": "Original prompt"},
        )

    assert status == 404
    assert response == {"error": "找不到这份评测结果"}
