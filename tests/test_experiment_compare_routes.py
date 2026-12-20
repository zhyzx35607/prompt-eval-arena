import csv
import io
import json
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from urllib.parse import urlencode

from prompt_eval_arena.experiment_compare import build_comparison, export_markdown
from prompt_arena.runner import EvaluationRunner
from prompt_arena.server import create_handler


def test_saved_evaluation_import_is_reusable_and_does_not_overwrite_results(tmp_path):
    storage = tmp_path / "results"
    config = {
        "provider": {"type": "openai-compatible", "model": "无需模型服务"},
        "storage_path": storage,
        "conversation_scenarios_path": tmp_path / "scenarios",
        "templates_path": tmp_path / "templates",
        "failure_workbench_path": tmp_path / "failure-workbench",
    }
    runner = EvaluationRunner(config, [], storage)
    server = ThreadingHTTPServer(("127.0.0.1", 0), create_handler(config, runner))
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}/api/experiment-compare"
    source = Path(__file__).resolve().parents[1] / "examples/regression_baselines/base.json"
    evaluation = json.loads(source.read_text(encoding="utf-8"))
    evaluation["metadata"] = {"enabled": True}
    evaluation["variants"][0]["avg_latency_ms"] = 0.0

    def import_result(value):
        request = Request(
            base_url + "/import", json.dumps({"evaluation": value}).encode("utf-8"),
            {"Content-Type": "application/json"}, method="POST",
        )
        try:
            with urlopen(request) as response:
                return response.status, json.loads(response.read())
        except HTTPError as response:
            return response.code, json.loads(response.read())

    try:
        status, imported = import_result(evaluation)
        assert status == 201 and imported["id"] == evaluation["id"]
        assert imported["case_count"] == 3 and not imported["reused"]
        status, imported = import_result(evaluation)
        assert status == 200 and imported["reused"]
        equivalent_evaluation = json.loads(json.dumps(evaluation))
        equivalent_evaluation["variants"][0]["avg_latency_ms"] = 0
        status, imported = import_result(equivalent_evaluation)
        assert status == 200 and imported["reused"]
        boolean_changed = json.loads(json.dumps(evaluation))
        boolean_changed["metadata"]["enabled"] = 1
        status, conflict = import_result(boolean_changed)
        assert status == 409 and "内容不同" in conflict["error"]
        with urlopen(base_url + "/evaluations") as response:
            assert [item["id"] for item in json.loads(response.read())] == [evaluation["id"]]
        original_response = evaluation["variants"][0]["rows"][0]["response"]
        evaluation["variants"][0]["rows"][0]["response"] = "不应覆盖原始结果"
        status, conflict = import_result(evaluation)
        assert status == 409 and "内容不同" in conflict["error"]
        assert runner.get_evaluation(evaluation["id"])["variants"][0]["rows"][0]["response"] == original_response
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_experiment_compare_markdown_export_route(tmp_path):
    storage = tmp_path / "results"
    config = {
        "provider": {"type": "openai-compatible", "model": "无需模型服务"},
        "storage_path": storage,
        "conversation_scenarios_path": tmp_path / "scenarios",
        "templates_path": tmp_path / "templates",
        "failure_workbench_path": tmp_path / "failure-workbench",
    }
    examples = Path(__file__).resolve().parents[1] / "examples/regression_baselines"
    baseline = json.loads((examples / "base.json").read_text(encoding="utf-8"))
    candidate = json.loads((examples / "candidate.json").read_text(encoding="utf-8"))
    storage.mkdir(parents=True)
    for evaluation in (baseline, candidate):
        (storage / f"{evaluation['id']}.json").write_text(
            json.dumps(evaluation, ensure_ascii=False), encoding="utf-8",
        )

    runner = EvaluationRunner(config, [], storage)
    server = ThreadingHTTPServer(("127.0.0.1", 0), create_handler(config, runner))
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = (
        f"http://127.0.0.1:{server.server_port}/api/experiment-compare/export.md"
        f"?baseline_id={baseline['id']}&candidate_id={candidate['id']}&filter=answer"
    )
    try:
        with urlopen(url) as response:
            body = response.read().decode("utf-8")
            assert response.status == 200
            assert response.headers["Content-Type"] == "text/markdown; charset=utf-8"
            assert response.headers["Content-Disposition"] == (
                f"attachment; filename=\"experiment-differences-{baseline['id']}-{candidate['id']}.md\""
            )
        assert body == export_markdown(build_comparison(baseline, candidate), "answer")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_experiment_compare_new_regressions_jsonl_export_route(tmp_path):
    storage = tmp_path / "results"
    storage.mkdir()
    config = {
        "provider": {"type": "openai-compatible", "model": "无需模型服务"},
        "storage_path": storage,
        "conversation_scenarios_path": tmp_path / "scenarios",
        "templates_path": tmp_path / "templates",
        "failure_workbench_path": tmp_path / "failure-workbench",
    }

    def row(case_id, passed, response):
        case = {
            "id": case_id,
            "input": {"text": f"input for {case_id}"},
            "expected": "expected",
            "checks": [{"type": "exact", "value": "expected"}],
        }
        return {
            "case_id": case_id,
            "case": case,
            "input": case["input"],
            "expected": case["expected"],
            "response": response,
            "passed": passed,
            "checks": [{"type": "exact", "passed": passed}],
        }

    baseline_id = "11111111-1111-4111-8111-111111111111"
    candidate_id = "22222222-2222-4222-8222-222222222222"
    baseline_rows = [
        row("new-regression", True, "expected"),
        row("already-failing", False, "wrong"),
        row("improved", False, "wrong"),
        row("baseline-duplicate", True, "expected"),
        row("baseline-duplicate", True, "expected again"),
        row("candidate-duplicate", True, "expected"),
    ]
    no_score_case = {"id": "new-execution-error", "input": {"text": "new execution error"}, "checks": []}
    baseline_rows.append({
        "case_id": no_score_case["id"],
        "case": no_score_case,
        "input": no_score_case["input"],
        "response": "previous response",
        "passed": True,
        "checks": [],
    })
    candidate_rows = [
        row("new-regression", False, "wrong"),
        row("already-failing", False, "still wrong"),
        row("improved", True, "expected"),
        row("baseline-duplicate", False, "wrong"),
        row("candidate-duplicate", False, "wrong"),
        row("candidate-duplicate", True, "expected"),
        row("", False, "malformed id"),
        row(None, False, "missing id"),
        row(7, False, "non-string id"),
        row(["not", "a string"], False, "unhashable id"),
        {"response": "missing case id", "passed": False, "checks": [{"passed": False}]},
        {
            "case_id": no_score_case["id"],
            "case": no_score_case,
            "input": no_score_case["input"],
            "response": "",
            "passed": False,
            "checks": [],
            "error": "provider unavailable",
        },
    ]
    baseline = {
        "id": baseline_id,
        "dataset_id": "same-dataset",
        "variants": [{"name": "Baseline release", "rows": baseline_rows}],
    }
    candidate = {
        "id": candidate_id,
        "dataset_id": "same-dataset",
        "variants": [{"name": "Candidate release", "rows": candidate_rows}],
    }
    for evaluation in (baseline, candidate):
        (storage / f"{evaluation['id']}.json").write_text(
            json.dumps(evaluation, ensure_ascii=False), encoding="utf-8",
        )

    runner = EvaluationRunner(config, [], storage)
    server = ThreadingHTTPServer(("127.0.0.1", 0), create_handler(config, runner))
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    query = urlencode({
        "baseline_id": baseline_id,
        "candidate_id": candidate_id,
        "baseline_variant": "Baseline release",
        "candidate_variant": "Candidate release",
    })
    url = f"http://127.0.0.1:{server.server_port}/api/experiment-compare/export-new-regressions.jsonl?{query}"
    try:
        with urlopen(url) as response:
            body = response.read().decode("utf-8")
            assert response.status == 200
            assert response.headers["Content-Type"] == "application/x-ndjson; charset=utf-8"
            assert response.headers["Content-Disposition"] == (
                f'attachment; filename="experiment-new-regressions-{baseline_id}-{candidate_id}.jsonl"'
            )
        exported_cases = [json.loads(line) for line in body.splitlines() if line]
        assert [case["id"] for case in exported_cases] == ["new-regression", "new-execution-error"]
        assert exported_cases == [candidate_rows[0]["case"], no_score_case]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_experiment_compare_filters_saved_tag_snapshots_and_exports(tmp_path):
    storage = tmp_path / "results"
    storage.mkdir()
    config = {
        "provider": {"type": "openai-compatible", "model": "无需模型服务"},
        "storage_path": storage,
        "conversation_scenarios_path": tmp_path / "scenarios",
        "templates_path": tmp_path / "templates",
        "failure_workbench_path": tmp_path / "failure-workbench",
    }

    def evaluation(identifier, variant_name, tags_by_case, responses):
        rows = []
        for case_id, tags in tags_by_case.items():
            case = {
                "id": case_id,
                "input": {"text": f"input for {case_id}"},
                "expected": "expected",
                "checks": [{"type": "exact", "expected": "expected"}],
                "tags": tags,
            }
            rows.append({
                "case_id": case_id,
                "case": case,
                "input": case["input"],
                "expected": case["expected"],
                "tags": tags,
                "response": responses[case_id],
                "passed": True,
                "checks": [{"type": "exact", "passed": True}],
            })
        return {
            "id": identifier,
            "created_at": "2026-12-17T00:00:00+00:00",
            "dataset_id": "tagged-cases",
            "model": "test-model",
            "case_count": len(rows),
            "variants": [{"name": variant_name, "model": "test-model", "rows": rows}],
        }

    case_ids = ("both-tags", "regression-only", "security-only", "archive-only", "split-tags")
    baseline = evaluation(
        "11111111-1111-4111-8111-111111111112",
        "Baseline",
        {
            "both-tags": ["regression", "security"],
            "regression-only": ["regression"],
            "security-only": ["security"],
            "archive-only": ["archive"],
            "split-tags": ["regression"],
        },
        {case_id: f"before {case_id}" for case_id in case_ids},
    )
    candidate = evaluation(
        "22222222-2222-4222-8222-222222222223",
        "Candidate",
        {
            "both-tags": ["regression", "security"],
            "regression-only": ["archive"],
            "security-only": ["security"],
            "archive-only": ["archive"],
            "split-tags": ["security"],
        },
        {
            "both-tags": "after both-tags",
            "regression-only": "after regression-only",
            "security-only": "before security-only",
            "archive-only": "after archive-only",
            "split-tags": "after split-tags",
        },
    )
    for saved_evaluation in (baseline, candidate):
        (storage / f"{saved_evaluation['id']}.json").write_text(
            json.dumps(saved_evaluation, ensure_ascii=False), encoding="utf-8",
        )

    runner = EvaluationRunner(config, [], storage)
    server = ThreadingHTTPServer(("127.0.0.1", 0), create_handler(config, runner))
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}/api/experiment-compare"

    def compare_url(path, tag_match):
        query = urlencode([
            ("baseline_id", baseline["id"]),
            ("candidate_id", candidate["id"]),
            ("tags", "regression"),
            ("tags", "security"),
            ("tag_match", tag_match),
            ("filter", "answer"),
        ])
        return f"{base_url}{path}?{query}"

    try:
        with urlopen(compare_url("", "any")) as response:
            any_result = json.loads(response.read())
        with urlopen(compare_url("", "all")) as response:
            all_result = json.loads(response.read())
        with urlopen(compare_url("/export.csv", "any")) as response:
            csv_result = list(csv.DictReader(io.StringIO(response.read().decode("utf-8-sig"))))
        with urlopen(compare_url("/export.md", "any")) as response:
            markdown_result = response.read().decode("utf-8")
        with urlopen(compare_url("/export.csv", "all")) as response:
            all_csv_result = list(csv.DictReader(io.StringIO(response.read().decode("utf-8-sig"))))
        with urlopen(compare_url("/export.md", "all")) as response:
            all_markdown_result = response.read().decode("utf-8")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    assert {sample["case_id"] for sample in any_result["samples"]} == {
        "both-tags", "regression-only", "split-tags",
    }
    assert {sample["case_id"] for sample in all_result["samples"]} == {"both-tags", "split-tags"}
    assert any_result["filter_tags"] == ["regression", "security"]
    assert all_result["tag_match"] == "all"
    assert {row["样本编号"] for row in csv_result} == {"both-tags", "regression-only", "split-tags"}
    split_tags_csv = next(row for row in csv_result if row["样本编号"] == "split-tags")
    assert split_tags_csv["标签"] == "regression、security"
    assert "| both-tags |" in markdown_result
    assert "| regression-only |" in markdown_result
    assert "| split-tags | regression、security |" in markdown_result
    assert "| security-only |" not in markdown_result
    assert {row["样本编号"] for row in all_csv_result} == {"both-tags", "split-tags"}
    assert "| both-tags |" in all_markdown_result
    assert "| split-tags | regression、security |" in all_markdown_result
    assert "| regression-only |" not in all_markdown_result
