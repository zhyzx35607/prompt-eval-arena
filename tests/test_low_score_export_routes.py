import json
from http.server import ThreadingHTTPServer
from threading import Thread
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from prompt_arena.runner import EvaluationRunner
from prompt_arena.server import create_handler


def _start_server(storage):
    config = {
        "provider": {"type": "openai-compatible", "base_url": "http://127.0.0.1:1/v1", "model": "unused"},
        "storage_path": storage,
        "conversation_scenarios_path": storage / "scenarios",
        "templates_path": storage / "templates",
        "failure_workbench_path": storage / "failure-workbench",
    }
    runner = EvaluationRunner(config, [], storage)
    server = ThreadingHTTPServer(("127.0.0.1", 0), create_handler(config, runner))
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def _read_jsonl(url):
    with urlopen(url, timeout=5) as response:
        assert response.status == 200
        assert response.headers["Content-Type"] == "application/x-ndjson; charset=utf-8"
        body = response.read().decode("utf-8")
        return body, [json.loads(line) for line in body.splitlines()]


def test_low_score_export_includes_boundary_deduplicates_and_preserves_snapshots(tmp_path):
    storage = tmp_path / "results"
    storage.mkdir()
    boundary_case = {
        "id": "case-é",
        "input": {"text": "原始问题"},
        "expected": "原始答案",
        "checks": [{"type": "contains", "value": "原始答案"}],
        "tags": ["回归", "发票"],
        "provenance": {"source": "original.jsonl", "row_number": 7},
    }
    shared_case = {
        "id": "shared-case",
        "input": {"text": "共享原始问题"},
        "expected": "共享原始答案",
        "checks": [{"type": "exact", "expected": "共享原始答案"}],
        "tags": ["共享"],
        "provenance": {"source": "original.jsonl", "row_number": 8},
    }
    other_case = {
        "id": "other-case",
        "input": {"text": "另一个原始问题"},
        "expected": "另一个答案",
        "checks": [{"type": "contains", "value": "另一个答案"}],
        "tags": ["低分"],
        "provenance": {"source": "original.jsonl", "row_number": 9},
    }
    high_case = {"id": "high-case", "input": "高分案例", "expected": "答案"}
    error_case = {"id": "error-case", "input": "发生错误的案例", "expected": "答案"}
    unscored_case = {"id": "unscored-case", "input": "未评分案例", "expected": "答案"}
    evaluation_id = "abababab-abab-4bab-8bab-abababababab"
    evaluation = {
        "id": evaluation_id,
        "generation_settings": {"api_key": "CREDENTIAL_FROM_EVALUATION"},
        "variants": [
            {
                "name": "版本甲",
                "rows": [
                    {
                        "case_id": boundary_case["id"],
                        "case": boundary_case,
                        "checks": [
                            {"passed": False}, {"passed": True}, {"passed": None}, {"type": "unscored"},
                        ],
                        "response": "HISTORICAL_ANSWER_SECRET",
                    },
                    {
                        "case_id": shared_case["id"],
                        "case": shared_case,
                        "checks": [{"passed": False}, {"passed": True}],
                    },
                    {
                        "case_id": high_case["id"],
                        "case": high_case,
                        "checks": [{"passed": True}, {"passed": True}],
                    },
                    {
                        "case_id": error_case["id"],
                        "case": error_case,
                        "checks": [{"passed": False}],
                        "error": "HISTORICAL_ERROR_SECRET",
                    },
                    {
                        "case_id": unscored_case["id"],
                        "case": unscored_case,
                        "checks": [{"passed": None}, {"type": "unscored"}],
                    },
                ],
            },
            {
                "name": "版本乙",
                "rows": [
                    {
                        "case_id": shared_case["id"],
                        "case": shared_case,
                        "checks": [{"passed": False}, {"passed": False}],
                    },
                    {
                        "case_id": other_case["id"],
                        "case": other_case,
                        "checks": [{"passed": False}],
                    },
                ],
            },
        ],
    }
    (storage / f"{evaluation_id}.json").write_text(json.dumps(evaluation, ensure_ascii=False), encoding="utf-8")
    server, thread = _start_server(storage)
    try:
        base = f"http://127.0.0.1:{server.server_port}/api/evaluations/{evaluation_id}/low-score-cases.jsonl"
        url = f"{base}?{urlencode({'threshold': '50'})}"
        body, exported = _read_jsonl(url)
        with urlopen(url, timeout=5) as response:
            assert response.headers["Content-Disposition"] == (
                f'attachment; filename="prompt-arena-{evaluation_id}-low-score-cases-le-50.jsonl"'
            )

        variant_a = _read_jsonl(f"{url}&{urlencode({'variant': '版本甲'})}")[1]
        variant_b = _read_jsonl(f"{url}&{urlencode({'variant': '版本乙'})}")[1]

        import_request = Request(
            f"http://127.0.0.1:{server.server_port}/api/dataset-import",
            data=json.dumps({"name": "低分回归用例", "jsonl_text": body}, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(import_request, timeout=5) as response:
            imported = json.load(response)
        with urlopen(
            f"http://127.0.0.1:{server.server_port}/api/dataset-import/datasets/{imported['dataset_id']}",
            timeout=5,
        ) as response:
            imported_dataset = json.load(response)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    assert exported == [boundary_case, shared_case, other_case]
    assert variant_a == [boundary_case, shared_case]
    assert variant_b == [shared_case, other_case]
    assert len(exported) == 3
    assert all(snapshot in exported for snapshot in (boundary_case, shared_case, other_case))
    assert "HISTORICAL_ANSWER_SECRET" not in body
    assert "HISTORICAL_ERROR_SECRET" not in body
    assert "CREDENTIAL_FROM_EVALUATION" not in body
    assert imported["imported_count"] == 3
    assert imported_dataset["cases"] == exported


def test_low_score_export_returns_204_when_no_cases_match(tmp_path):
    storage = tmp_path / "results"
    storage.mkdir()
    evaluation_id = "cdcdcdcd-cdcd-4dcd-8dcd-cdcdcdcdcdcd"
    evaluation = {
        "id": evaluation_id,
        "variants": [{
            "name": "版本甲",
            "rows": [{
                "case_id": "passing-case",
                "case": {"id": "passing-case", "input": "高分", "checks": [{"type": "exact", "value": "答案"}]},
                "checks": [{"passed": True}],
            }],
        }],
    }
    (storage / f"{evaluation_id}.json").write_text(json.dumps(evaluation, ensure_ascii=False), encoding="utf-8")
    server, thread = _start_server(storage)
    try:
        url = (
            f"http://127.0.0.1:{server.server_port}/api/evaluations/{evaluation_id}/low-score-cases.jsonl"
            "?threshold=0"
        )
        with urlopen(url, timeout=5) as response:
            assert response.status == 204
            assert response.read() == b""
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
