import json
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from threading import Thread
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


def request_json(base_url, method, path, payload=None):
    body = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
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


def test_case_pack_route_saves_and_exports_failed_source_cases(tmp_path):
    storage = tmp_path / "results"
    storage.mkdir()
    evaluation_id = "123e4567-e89b-12d3-a456-426614174000"
    source_case = {
        "id": "shipping-policy",
        "input": {"question": "When will this arrive?"},
        "expected": "Orders ship in 2 days.",
        "checks": [{"type": "contains", "expected": "2 days"}],
        "tags": ["support"],
        "custom_metadata": {"owner": "logistics"},
    }
    evaluation = {
        "id": evaluation_id,
        "variants": [{"name": "Concise", "rows": [{
            "case_id": source_case["id"],
            "case": source_case,
            "input": source_case["input"],
            "response": "It should arrive soon.",
            "checks": [{"type": "contains", "passed": False, "detail": "missing shipping window"}],
            "passed": False,
        }]}],
    }
    (storage / f"{evaluation_id}.json").write_text(json.dumps(evaluation), encoding="utf-8")
    config = {
        "provider": {"type": "openai-compatible", "base_url": "http://127.0.0.1:1/v1", "model": "unused"},
        "storage_path": storage,
        "conversation_scenarios_path": tmp_path / "scenarios",
        "templates_path": tmp_path / "templates",
        "failure_workbench_path": tmp_path / "failure-workbench",
    }

    with running_server(config, storage) as base_url:
        status, saved = request_json(base_url, "POST", "/api/failure-workbench/case-packs", {
            "evaluation_id": evaluation_id,
            "name": "Shipping failures",
            "selections": [{"variant_name": "Concise", "case_id": "shipping-policy"}],
        })
        _, datasets = request_json(base_url, "GET", "/api/failure-workbench/datasets")
        with urlopen(f"{base_url}{saved['download_url']}") as response:
            export_status = response.status
            exported = [
                json.loads(line)
                for line in response.read().decode("utf-8").splitlines()
                if line
            ]
        preview_status, preview = request_json(base_url, "POST", "/api/dataset-import/preview", {
            "jsonl_text": "\n".join(json.dumps(case, ensure_ascii=False) for case in exported),
            "mapping": {"id": "id", "input": "input", "expected": "expected"},
        })
        import_status, imported = request_json(base_url, "POST", "/api/dataset-import", {
            "name": "Re-imported failures",
            "jsonl_text": "\n".join(json.dumps(case, ensure_ascii=False) for case in exported),
            "mapping": {"id": "id", "input": "input", "expected": "expected"},
        })
        detail_status, imported_dataset = request_json(
            base_url, "GET", f"/api/dataset-import/datasets/{imported['dataset_id']}"
        )

    assert status == 201
    assert export_status == 200
    assert saved["name"] == "Shipping failures"
    assert saved["case_count"] == 1
    assert datasets[0]["processed_sources"] == [{
        "evaluation_id": evaluation_id,
        "variant": "Concise",
        "case_id": "shipping-policy",
    }]
    assert exported[0]["expected"] == source_case["expected"]
    assert exported[0]["checks"] == source_case["checks"]
    assert exported[0]["tags"] == source_case["tags"]
    assert exported[0]["custom_metadata"] == source_case["custom_metadata"]
    assert exported[0]["provenance"]["observed_answer"] == "It should arrive soon."
    assert preview_status == 200
    assert preview["valid_count"] == 1
    assert preview["failure_count"] == 0
    assert preview["cases"][0] == exported[0]
    assert import_status == 201
    assert imported["imported_count"] == 1
    assert detail_status == 200
    assert imported_dataset["cases"] == exported


def test_case_pack_import_rejects_invalid_native_cases_even_with_mapping(tmp_path):
    storage = tmp_path / "results"
    storage.mkdir()
    config = {
        "provider": {"type": "openai-compatible", "base_url": "http://127.0.0.1:1/v1", "model": "unused"},
        "storage_path": storage,
        "conversation_scenarios_path": tmp_path / "scenarios",
        "templates_path": tmp_path / "templates",
        "failure_workbench_path": tmp_path / "failure-workbench",
    }
    invalid_case = {
        "id": "invalid-native-case",
        "input": {"question": "When will this arrive?"},
        "expected": "Orders ship in 2 days.",
        "checks": [],
        "tags": ["support"],
    }

    with running_server(config, storage) as base_url:
        status, response = request_json(base_url, "POST", "/api/dataset-import", {
            "jsonl_text": json.dumps(invalid_case, ensure_ascii=False),
            "mapping": {"id": "id", "input": "input", "expected": "expected"},
        })

    assert status == 400
    assert "needs at least one check" in response["error"]


def test_case_pack_route_rejects_missing_saved_evaluations(tmp_path):
    storage = tmp_path / "results"
    storage.mkdir()
    config = {
        "provider": {"type": "openai-compatible", "base_url": "http://127.0.0.1:1/v1", "model": "unused"},
        "storage_path": storage,
        "conversation_scenarios_path": tmp_path / "scenarios",
        "templates_path": tmp_path / "templates",
        "failure_workbench_path": tmp_path / "failure-workbench",
    }

    with running_server(config, storage) as base_url:
        status, response = request_json(base_url, "POST", "/api/failure-workbench/case-packs", {
            "evaluation_id": "123e4567-e89b-12d3-a456-426614174000",
            "name": "Shipping failures",
            "selections": [{"variant_name": "Concise", "case_id": "shipping-policy"}],
        })

    assert status == 404
    assert response == {"error": "Evaluation not found"}
