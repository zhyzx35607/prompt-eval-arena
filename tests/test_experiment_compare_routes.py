import json
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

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
