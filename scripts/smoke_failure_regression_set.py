"""Verify a saved failure case can be rerun as an isolated regression set."""

import json
import sys
import tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from prompt_arena.runner import EvaluationRunner, load_cases
from prompt_arena.server import create_handler, load_config


MODEL = "failure-regression-smoke"
FAILURE_CASE_ID = "failing-case"
PASSING_CASE_ID = "passing-case"
FAILURE_QUESTION = "What is the answer for the failing regression case?"
PASSING_QUESTION = "What is the answer for the passing regression case?"
FAILURE_EXPECTED = "saved failure answer"
FAILURE_OBSERVED = "incorrect initial answer"
PASSING_EXPECTED = "passing answer"
ORIGINAL_TEMPLATE = "ORIGINAL CASE: {{id}}\nQUESTION: {{question}}"
FIXED_TEMPLATE = (
    "RUN: fixed\n"
    "REGRESSION_CASE: {{provenance.case_id}}\n"
    "QUESTION: {{question}}"
)


class LocalProviderHandler(BaseHTTPRequestHandler):
    """Return deterministic answers while recording every generation request."""

    calls: list[dict] = []

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", 0))
        payload = json.loads(self.rfile.read(length))
        self.calls.append(payload)
        prompt = payload["messages"][-1]["content"]
        if "RUN: fixed" in prompt:
            answer = FAILURE_EXPECTED
        elif f"ORIGINAL CASE: {FAILURE_CASE_ID}" in prompt:
            answer = FAILURE_OBSERVED
        elif f"ORIGINAL CASE: {PASSING_CASE_ID}" in prompt:
            answer = PASSING_EXPECTED
        else:
            self.send_error(400, "Unexpected smoke prompt")
            return
        response = json.dumps({
            "choices": [{"message": {"content": answer}}],
            "usage": {"prompt_tokens": 7, "completion_tokens": 3},
        }).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(response)))
        self.end_headers()
        self.wfile.write(response)

    def log_message(self, *_args: object) -> None:
        pass


def api_request(base_url: str, path: str, payload: dict | None = None) -> tuple[int, bytes]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    request = Request(base_url + path, data=data, headers=headers)
    try:
        with urlopen(request, timeout=30) as response:
            return response.status, response.read()
    except HTTPError as error:
        return error.code, error.read()


def require_json(status: int, body: bytes, expected_status: int) -> object:
    assert status == expected_status, body.decode("utf-8", errors="replace")
    return json.loads(body)


def write_cases(path: Path, cases: list[dict]) -> None:
    path.write_text(
        "".join(json.dumps(case, ensure_ascii=False) + "\n" for case in cases),
        encoding="utf-8",
    )


def main() -> None:
    source_cases = [
        {
            "id": FAILURE_CASE_ID,
            "input": {"question": FAILURE_QUESTION},
            "expected": FAILURE_EXPECTED,
            "checks": [{"type": "exact", "expected": FAILURE_EXPECTED}],
            "tags": ["smoke", "failure"],
        },
        {
            "id": PASSING_CASE_ID,
            "input": {"question": PASSING_QUESTION},
            "expected": PASSING_EXPECTED,
            "checks": [{"type": "exact", "expected": PASSING_EXPECTED}],
            "tags": ["smoke", "passing"],
        },
    ]
    LocalProviderHandler.calls = []

    with tempfile.TemporaryDirectory(prefix="failure-regression-set-smoke-") as scratch:
        root = Path(scratch)
        cases_path = root / "cases.jsonl"
        write_cases(cases_path, source_cases)
        storage_path = root / "results"
        storage_path.mkdir()
        failure_workbench_path = root / "failure-workbench"
        templates_path = root / "templates"
        templates_path.mkdir()
        config_path = root / "prompt-arena.yaml"

        provider = ThreadingHTTPServer(("127.0.0.1", 0), LocalProviderHandler)
        provider_thread = Thread(target=provider.serve_forever, daemon=True)
        provider_thread.start()
        config_path.write_text(yaml.safe_dump({
            "cases": str(cases_path),
            "templates_dir": str(templates_path),
            "conversation_scenarios_dir": str(root / "no-scenarios"),
            "failure_workbench_dir": str(failure_workbench_path),
            "storage_dir": str(storage_path),
            "provider": {
                "type": "openai-compatible",
                "base_url": f"http://127.0.0.1:{provider.server_port}/v1",
                "model": MODEL,
                "temperature": 0,
                "timeout": 10,
            },
        }), encoding="utf-8")

        app = None
        app_thread = None
        try:
            config, _ = load_config(config_path)
            runner = EvaluationRunner(config, load_cases(cases_path), config["storage_path"])
            app = ThreadingHTTPServer(("127.0.0.1", 0), create_handler(config, runner))
            app_thread = Thread(target=app.serve_forever, daemon=True)
            app_thread.start()
            base_url = f"http://127.0.0.1:{app.server_port}"

            status, body = api_request(base_url, "/api/evaluations", {
                "variants": [{
                    "name": "Original",
                    "template": ORIGINAL_TEMPLATE,
                    "model": MODEL,
                }],
            })
            initial = require_json(status, body, 201)
            initial_id = initial["id"]
            assert isinstance(initial_id, str) and initial_id
            assert initial["case_count"] == 2
            assert initial["selected_case_ids"] == [FAILURE_CASE_ID, PASSING_CASE_ID]
            initial_variant = next(item for item in initial["variants"] if item["name"] == "Original")
            initial_rows = {row["case_id"]: row for row in initial_variant["rows"]}
            assert initial_rows[FAILURE_CASE_ID]["passed"] is False
            assert initial_rows[FAILURE_CASE_ID]["response"] == FAILURE_OBSERVED
            assert initial_rows[PASSING_CASE_ID]["passed"] is True
            assert initial_rows[PASSING_CASE_ID]["response"] == PASSING_EXPECTED
            assert initial["leaderboard"][0]["passed_cases"] == 1

            initial_result_path = storage_path / f"{initial_id}.json"
            initial_result_bytes = initial_result_path.read_bytes()

            status, body = api_request(base_url, "/api/failure-workbench/case-packs", {
                "evaluation_id": initial_id,
                "name": "Failure regression smoke",
                "selections": [{"variant_name": "Original", "case_id": FAILURE_CASE_ID}],
            })
            case_pack = require_json(status, body, 201)
            assert case_pack["case_count"] == 1
            assert isinstance(case_pack["id"], str) and case_pack["id"]
            saved_case = case_pack["cases"][0]
            assert isinstance(saved_case["id"], str) and saved_case["id"].startswith("failure-")
            assert saved_case["input"] == source_cases[0]["input"]
            assert saved_case["expected"] == source_cases[0]["expected"]
            assert saved_case["checks"] == source_cases[0]["checks"]
            assert saved_case["tags"] == source_cases[0]["tags"]
            provenance = saved_case["provenance"]
            assert provenance["evaluation_id"] == initial_id
            assert provenance["variant"] == "Original"
            assert provenance["case_id"] == FAILURE_CASE_ID
            assert provenance["observed_answer"] == FAILURE_OBSERVED
            assert provenance["checks"] == initial_rows[FAILURE_CASE_ID]["checks"]
            assert "score" in provenance
            assert provenance["passed"] is False
            assert provenance["failed"] is True

            status, body = api_request(
                base_url, f"/api/failure-workbench/datasets/{case_pack['id']}"
            )
            saved_dataset = require_json(status, body, 200)
            assert saved_dataset["cases"] == [saved_case]
            dataset_path = failure_workbench_path / f"{case_pack['id']}.jsonl"
            dataset_bytes = dataset_path.read_bytes()

            status, body = api_request(base_url, "/api/failure-workbench/datasets")
            datasets = require_json(status, body, 200)
            assert isinstance(datasets, list), datasets
            listed_dataset = next(item for item in datasets if item["id"] == case_pack["id"])
            assert listed_dataset["case_count"] == 1
            assert listed_dataset["processed_sources"] == [{
                "evaluation_id": initial_id,
                "variant": "Original",
                "case_id": FAILURE_CASE_ID,
            }]

            mutated_cases = [
                {
                    "id": FAILURE_CASE_ID,
                    "input": {"question": "LIVE SOURCE DATA MUST NOT BE USED"},
                    "expected": "live source answer",
                    "checks": [{"type": "exact", "expected": "live source answer"}],
                    "tags": ["mutated"],
                },
                {
                    "id": PASSING_CASE_ID,
                    "input": {"question": "LIVE PASSING DATA MUST NOT BE USED"},
                    "expected": "live passing answer",
                    "checks": [{"type": "exact", "expected": "live passing answer"}],
                    "tags": ["mutated"],
                },
            ]
            write_cases(cases_path, mutated_cases)
            runner.cases = load_cases(cases_path)
            assert runner.cases[0]["input"] != saved_case["input"]
            assert runner.cases[0]["expected"] != saved_case["expected"]

            status, body = api_request(base_url, "/api/evaluations", {
                "dataset_id": case_pack["id"],
                "dataset_source": "failure_workbench",
                "variants": [{
                    "name": "Fixed",
                    "template": FIXED_TEMPLATE,
                    "model": MODEL,
                }],
            })
            rerun = require_json(status, body, 201)
            rerun_id = rerun["id"]
            assert rerun["dataset_id"] == case_pack["id"]
            assert rerun["case_count"] == 1
            assert rerun["selected_case_ids"] == [saved_case["id"]]
            assert rerun["leaderboard"][0]["name"] == "Fixed"
            assert rerun["leaderboard"][0]["passed_cases"] == 1
            assert rerun["leaderboard"][0]["case_count"] == 1
            assert rerun["leaderboard"][0]["pass_rate"] == 1.0

            assert len(LocalProviderHandler.calls) == 3
            rerun_call = LocalProviderHandler.calls[-1]
            rerun_prompt = rerun_call["messages"][-1]["content"]
            expected_rerun_prompt = (
                f"RUN: fixed\nREGRESSION_CASE: {FAILURE_CASE_ID}\n"
                f"QUESTION: {FAILURE_QUESTION}"
            )
            assert rerun_prompt == expected_rerun_prompt, repr(rerun_prompt)
            assert PASSING_CASE_ID not in rerun_prompt
            assert "LIVE SOURCE DATA MUST NOT BE USED" not in rerun_prompt
            assert rerun_call["model"] == MODEL

            status, body = api_request(base_url, f"/api/evaluations/{rerun_id}")
            persisted_rerun = require_json(status, body, 200)
            assert persisted_rerun["leaderboard"] == rerun["leaderboard"]
            fixed_variant = next(item for item in persisted_rerun["variants"] if item["name"] == "Fixed")
            assert fixed_variant["template"] == FIXED_TEMPLATE
            assert fixed_variant["case_count"] == 1
            assert fixed_variant["passed_cases"] == 1
            rerun_row = fixed_variant["rows"][0]
            assert rerun_row["case_id"] == saved_case["id"]
            assert rerun_row["case"] == saved_case
            assert rerun_row["input"] == source_cases[0]["input"]
            assert rerun_row["expected"] == FAILURE_EXPECTED
            assert rerun_row["prompt"] == expected_rerun_prompt
            assert rerun_row["response"] == FAILURE_EXPECTED
            assert rerun_row["passed"] is True
            assert all(check["passed"] for check in rerun_row["checks"])

            assert initial_result_path.read_bytes() == initial_result_bytes
            assert dataset_path.read_bytes() == dataset_bytes

            print(json.dumps({
                "result": "PASS",
                "initial_evaluation_id": initial_id,
                "failure_dataset_id": case_pack["id"],
                "saved_failure_case_id": saved_case["id"],
                "rerun_evaluation_id": rerun_id,
                "provider_requests": len(LocalProviderHandler.calls),
            }, ensure_ascii=False, indent=2))
        finally:
            if app is not None:
                app.shutdown()
                app.server_close()
            if app_thread is not None:
                app_thread.join(timeout=2)
            provider.shutdown()
            provider.server_close()
            provider_thread.join(timeout=2)


if __name__ == "__main__":
    main()
