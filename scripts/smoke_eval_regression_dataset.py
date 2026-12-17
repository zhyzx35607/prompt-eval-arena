"""Verify saved low-score and failed results become a reloadable regression dataset."""

import json
import sys
import tempfile
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from prompt_arena.runner import EvaluationRunner, load_cases
from prompt_arena.server import create_handler, load_config
from prompt_eval_arena.failure_workbench import dataset_path

EVALUATION_ID = "22222222-3333-4444-8555-666666666666"
VARIANT_NAME = "Offline regression smoke"


def api_request(
    base_url: str, path: str, payload: dict | None = None
) -> tuple[int, bytes]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    request = Request(base_url + path, data=data, headers=headers)
    try:
        with urlopen(request, timeout=15) as response:
            return response.status, response.read()
    except HTTPError as error:
        return error.code, error.read()


def require_json(status: int, body: bytes, expected_status: int) -> dict:
    assert status == expected_status, body.decode("utf-8", errors="replace")
    return json.loads(body)


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="eval-regression-dataset-smoke-") as scratch:
        root = Path(scratch)
        cases_path = root / "cases.jsonl"
        source_cases = [
            {
                "id": "low-score-case",
                "input": {"prompt": "A lower-scoring response"},
                "expected": "A lower-scoring response",
                "checks": [{"type": "exact", "expected": "A lower-scoring response"}],
                "tags": ["regression", "low-score"],
            },
            {
                "id": "failed-case",
                "input": {"prompt": "A failed response"},
                "expected": "Expected failed response",
                "checks": [{"type": "exact", "expected": "Expected failed response"}],
                "tags": ["regression", "failed"],
            },
            {
                "id": "successful-case",
                "input": {"prompt": "A successful response"},
                "expected": "Successful response",
                "checks": [{"type": "exact", "expected": "Successful response"}],
                "tags": ["regression", "success"],
            },
        ]
        cases_path.write_text(
            "".join(json.dumps(case, ensure_ascii=False) + "\n" for case in source_cases),
            encoding="utf-8",
        )
        source_cases_bytes = cases_path.read_bytes()
        source_cases_by_id = {case["id"]: case for case in load_cases(cases_path)}

        rows = [
            {
                "case_id": "low-score-case",
                "case": source_cases_by_id["low-score-case"],
                "input": source_cases_by_id["low-score-case"]["input"],
                "expected": source_cases_by_id["low-score-case"]["expected"],
                "response": "A lower-scoring response",
                "checks": [{"type": "exact", "passed": True, "detail": "matched"}],
                "score": 0.6,
                "passed": True,
            },
            {
                "case_id": "failed-case",
                "case": source_cases_by_id["failed-case"],
                "input": source_cases_by_id["failed-case"]["input"],
                "expected": source_cases_by_id["failed-case"]["expected"],
                "response": "Unexpected answer",
                "checks": [{"type": "exact", "passed": False, "detail": "did not match"}],
                "score": 0.0,
                "passed": False,
            },
            {
                "case_id": "successful-case",
                "case": source_cases_by_id["successful-case"],
                "input": source_cases_by_id["successful-case"]["input"],
                "expected": source_cases_by_id["successful-case"]["expected"],
                "response": "Successful response",
                "checks": [{"type": "exact", "passed": True, "detail": "matched"}],
                "score": 1.0,
                "passed": True,
            },
        ]
        evaluation = {
            "id": EVALUATION_ID,
            "created_at": "2026-01-01T00:00:00+00:00",
            "model": "offline-fixture",
            "provider": "offline",
            "variants": [{"name": VARIANT_NAME, "model": "offline-fixture", "rows": rows}],
        }

        storage_path = root / "results"
        storage_path.mkdir()
        evaluation_path = storage_path / f"{EVALUATION_ID}.json"
        evaluation_path.write_text(
            json.dumps(evaluation, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        evaluation_bytes = evaluation_path.read_bytes()

        templates_path = root / "templates"
        templates_path.mkdir()
        scenarios_path = root / "no-scenarios"
        scenarios_path.mkdir()
        config_path = root / "prompt-arena.yaml"
        config_path.write_text(yaml.safe_dump({
            "cases": str(cases_path),
            "templates_dir": str(templates_path),
            "conversation_scenarios_dir": str(scenarios_path),
            "failure_workbench_dir": str(root / "failure-workbench"),
            "storage_dir": str(storage_path),
            "provider": {
                "type": "openai-compatible",
                "base_url": "http://127.0.0.1:1/v1",
                "model": "offline-fixture",
                "temperature": 0,
                "timeout": 1,
            },
        }), encoding="utf-8")

        config, _ = load_config(config_path)
        runner = EvaluationRunner(config, load_cases(cases_path), config["storage_path"])
        app = ThreadingHTTPServer(("127.0.0.1", 0), create_handler(config, runner))
        app_thread = Thread(target=app.serve_forever, daemon=True)
        app_thread.start()
        try:
            base_url = f"http://127.0.0.1:{app.server_port}"
            preview_request = {
                "evaluation_id": EVALUATION_ID,
                "variant_name": VARIANT_NAME,
                "filters": {"max_score": 0.8},
                "count": 10,
                "stratify_by": "none",
            }
            status, body = api_request(
                base_url,
                "/api/dataset-sampling/preview",
                preview_request,
            )
            preview = require_json(status, body, 200)
            assert preview["candidate_count"] == 3, preview
            assert preview["eligible_count"] == 2, preview
            assert preview["sampled_count"] == 2, preview
            assert {case["id"] for case in preview["cases"]} == {
                "low-score-case", "failed-case",
            }, preview

            empty_request = preview_request | {
                "filters": {"labels": ["不存在的标签"]},
            }
            status, body = api_request(
                base_url,
                "/api/dataset-sampling/preview",
                empty_request,
            )
            empty_preview = require_json(status, body, 200)
            assert empty_preview["eligible_count"] == 0, empty_preview
            assert empty_preview["sampled_count"] == 0, empty_preview
            assert empty_preview["cases"] == [], empty_preview
            assert not (root / "failure-workbench").exists()

            status, body = api_request(
                base_url,
                "/api/dataset-sampling/datasets",
                preview_request | {
                    "name": "Regression dataset smoke",
                    "sampled_cases": preview["cases"],
                },
            )
            saved = require_json(status, body, 201)
            assert saved["case_count"] == 2, saved
            cases_by_id = {case["id"]: case for case in saved["cases"]}
            assert set(cases_by_id) == {"low-score-case", "failed-case"}, cases_by_id

            expected_rows = {row["case_id"]: row for row in rows}
            for source_case_id, case in cases_by_id.items():
                source_case = source_cases_by_id[source_case_id]
                row = expected_rows[source_case_id]
                assert case["input"] == source_case["input"]
                assert case["expected"] == source_case["expected"]
                assert case["checks"] == source_case["checks"]
                assert case["tags"] == source_case["tags"]
                assert case["sampling_source"] == {
                    "case_id": source_case_id,
                    "evaluation_id": EVALUATION_ID,
                    "variant": VARIANT_NAME,
                    "score": row["score"],
                    "passed": row["passed"],
                }

            status, body = api_request(
                base_url, f"/api/failure-workbench/datasets/{saved['dataset_id']}"
            )
            reloaded = require_json(status, body, 200)
            assert reloaded["id"] == saved["dataset_id"]
            assert reloaded["case_count"] == 2
            assert reloaded["cases"] == saved["cases"]
            assert load_cases(dataset_path(root / "failure-workbench", saved["dataset_id"])) == reloaded["cases"]
            assert evaluation_path.read_bytes() == evaluation_bytes, "Source evaluation was modified"
            assert cases_path.read_bytes() == source_cases_bytes, "Source cases were modified"

            summary = {
                "evaluation_id": EVALUATION_ID,
                "dataset_id": saved["dataset_id"],
                "candidate_count": preview["candidate_count"],
                "eligible_count": preview["eligible_count"],
                "saved_case_count": reloaded["case_count"],
                "saved_case_ids": sorted(cases_by_id),
                "successful_case_excluded": "successful-case" not in cases_by_id,
                "empty_filter_returned_no_cases": empty_preview["cases"] == [],
                "dataset_reloaded": True,
                "source_evaluation_unchanged": True,
                "source_cases_unchanged": True,
            }
        finally:
            app.shutdown()
            app.server_close()
            app_thread.join(timeout=5)

    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
