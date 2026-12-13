import json
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import urlencode
from urllib.request import urlopen

from prompt_arena.runner import EvaluationRunner
from prompt_arena.server import create_handler


def _start_server(config, storage):
    runner = EvaluationRunner(config, [], storage)
    server = ThreadingHTTPServer(("127.0.0.1", 0), create_handler(config, runner))
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def _stop_server(server, thread):
    server.shutdown()
    server.server_close()
    thread.join(timeout=2)


def test_regression_review_routes_use_saved_evaluations_and_export_filtered_markdown(tmp_path):
    storage = tmp_path / "results"
    storage.mkdir()
    examples = Path(__file__).resolve().parents[1] / "examples" / "regression_baselines"
    baseline = json.loads((examples / "base.json").read_text(encoding="utf-8"))
    candidate = json.loads((examples / "candidate.json").read_text(encoding="utf-8"))
    for evaluation in (baseline, candidate):
        (storage / f"{evaluation['id']}.json").write_text(
            json.dumps(evaluation, ensure_ascii=False), encoding="utf-8"
        )

    config = {
        "provider": {"type": "openai-compatible", "base_url": "http://127.0.0.1:1/v1", "model": "unused"},
        "storage_path": storage,
        "conversation_scenarios_path": tmp_path / "scenarios",
        "templates_path": tmp_path / "templates",
        "failure_workbench_path": tmp_path / "failure-workbench",
    }
    server, thread = _start_server(config, storage)
    base_url = f"http://127.0.0.1:{server.server_port}"
    compare_query = urlencode({
        "baseline_id": baseline["id"],
        "candidate_id": candidate["id"],
        "baseline_variant": "Release baseline",
        "candidate_variant": "Release candidate",
    })
    try:
        with urlopen(f"{base_url}/api/regression-review/evaluations") as response:
            assert response.status == 200
            assert response.headers.get_content_type() == "application/json"
            evaluations = json.loads(response.read())
        assert [evaluation["id"] for evaluation in evaluations] == [candidate["id"], baseline["id"]]

        with urlopen(f"{base_url}/api/regression-review?{compare_query}") as response:
            assert response.status == 200
            assert response.headers.get_content_type() == "application/json"
            review = json.loads(response.read())
        assert review["counts"]["regressions"] == 1
        assert {case["case_id"] for case in review["cases"]} == {"invoice-number", "total-due", "currency"}
        regression = next(case for case in review["cases"] if case["case_id"] == "invoice-number")
        assert regression["status"] in {"regression", "退步"}
        assert regression["diff"] == [
            {"kind": "added", "text": "Invoice number "},
            {"kind": "equal", "text": "A-17"},
        ]
        currency = next(case for case in review["cases"] if case["case_id"] == "currency")
        assert currency["diff"] == [{"kind": "equal", "text": "USD"}]

        _stop_server(server, thread)
        server, thread = _start_server(config, storage)
        base_url = f"http://127.0.0.1:{server.server_port}"
        with urlopen(f"{base_url}/api/regression-review?{compare_query}") as response:
            assert response.status == 200
            assert json.loads(response.read())["counts"]["regressions"] == 1

        with urlopen(f"{base_url}/api/regression-review/export.md?{compare_query}&status=%E9%80%80%E6%AD%A5") as response:
            assert response.status == 200
            assert response.headers.get_content_type() == "text/markdown"
            assert response.headers.get_content_charset() == "utf-8"
            assert response.headers.get_filename()
            markdown = response.read().decode("utf-8")
        assert "invoice-number" in markdown
        assert "退步" in markdown
        assert "total-due" not in markdown
        assert "currency" not in markdown
    finally:
        _stop_server(server, thread)
