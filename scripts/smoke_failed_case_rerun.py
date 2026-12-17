"""Verify one failed saved case can be rerun and retained independently."""

import json
import shutil
import sys
import tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from prompt_arena.runner import EvaluationRunner, load_cases
from prompt_arena.server import create_handler, load_config

EXAMPLE = ROOT / "examples/failure_workbench"
EVALUATION_ID = "11111111-2222-4333-8444-555555555555"
VARIANT_NAME = "Support prompt"
CASE_ID = "capital-answer"
EXPECTED_ANSWER = "Paris is the capital of France and the seat of government."
EXPECTED_PROMPT = "Answer the question: What is the capital of France?"
REVISED_PROMPT = "State the capital city only: What is the capital of France?"


class LocalProviderHandler(BaseHTTPRequestHandler):
    calls = []

    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
        self.calls.append(payload)
        response = json.dumps({
            "choices": [{"message": {"content": EXPECTED_ANSWER}}],
            "usage": {"prompt_tokens": 8, "completion_tokens": 12},
        }).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(response)))
        self.end_headers()
        self.wfile.write(response)

    def log_message(self, *_args):
        pass


def api_request(
    base_url: str, path: str, payload: dict | None = None
) -> tuple[int, bytes]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    request = Request(base_url + path, data=data, headers=headers)
    try:
        with urlopen(request, timeout=30) as response:
            return response.status, response.read()
    except HTTPError as error:
        return error.code, error.read()


def require_json(status: int, body: bytes, expected_status: int) -> dict:
    assert status == expected_status, body.decode("utf-8", errors="replace")
    return json.loads(body)


def has_trace_values(value, expected_values: set[str]) -> bool:
    if isinstance(value, dict):
        if expected_values.issubset({item for item in value.values() if isinstance(item, str)}):
            return True
        return any(has_trace_values(item, expected_values) for item in value.values())
    if isinstance(value, list):
        return any(has_trace_values(item, expected_values) for item in value)
    return False


def main() -> None:
    fixture_path = EXAMPLE / "saved-results" / f"{EVALUATION_ID}.json"
    fixture_bytes = fixture_path.read_bytes()
    LocalProviderHandler.calls = []

    with tempfile.TemporaryDirectory(prefix="failed-case-rerun-smoke-") as scratch:
        root = Path(scratch)
        cases_path = root / "cases.jsonl"
        shutil.copyfile(EXAMPLE / "cases.jsonl", cases_path)
        storage_path = root / "results"
        storage_path.mkdir()
        saved_result_path = storage_path / f"{EVALUATION_ID}.json"
        shutil.copyfile(fixture_path, saved_result_path)
        saved_result_bytes = saved_result_path.read_bytes()

        provider = ThreadingHTTPServer(("127.0.0.1", 0), LocalProviderHandler)
        provider_thread = Thread(target=provider.serve_forever, daemon=True)
        provider_thread.start()
        config_path = root / "prompt-arena.yaml"
        config_path.write_text(yaml.safe_dump({
            "cases": str(cases_path),
            "templates_dir": str(EXAMPLE),
            "conversation_scenarios_dir": str(root / "no-scenarios"),
            "failure_workbench_dir": str(root / "failure-workbench"),
            "storage_dir": str(storage_path),
            "provider": {
                "type": "openai-compatible",
                "base_url": f"http://127.0.0.1:{provider.server_port}/v1",
                "model": "live-config-model-must-not-win",
                "temperature": 0.7,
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

            status, body = api_request(base_url, f"/api/evaluations/{EVALUATION_ID}")
            saved_run = require_json(status, body, 200)
            variant = next(item for item in saved_run["variants"] if item["name"] == VARIANT_NAME)
            original_row = next(row for row in variant["rows"] if row["case_id"] == CASE_ID)
            assert original_row["passed"] is False
            failure_details = [
                check["detail"] for check in original_row["checks"]
                if check.get("passed") is False and check.get("detail")
            ]
            assert failure_details, original_row["checks"]

            cases_path.write_text(json.dumps({
                "id": CASE_ID,
                "input": {"question": "LIVE DATA MUST NOT BE USED"},
                "expected": "not the saved expected answer",
                "checks": [{"type": "exact", "expected": "not the saved expected answer"}],
            }) + "\n", encoding="utf-8")

            status, body = api_request(
                base_url,
                f"/api/evaluations/{EVALUATION_ID}/cases/{quote(CASE_ID, safe='')}/rerun",
                {"variant_name": VARIANT_NAME},
            )
            rerun_response = require_json(status, body, 201)
            rerun_record = rerun_response.get("rerun", rerun_response.get("record", rerun_response))
            rerun_id = rerun_record.get("id") or rerun_record.get("evaluation_id")
            assert isinstance(rerun_id, str) and rerun_id != EVALUATION_ID, rerun_response

            calls = LocalProviderHandler.calls
            assert len(calls) == 1, f"Expected one provider request for one failed case, got {len(calls)}"
            assert calls[0]["model"] == saved_run["model"], calls[0]
            assert calls[0]["temperature"] == saved_run["temperature"], calls[0]
            assert calls[0]["messages"] == [{"role": "user", "content": EXPECTED_PROMPT}], calls[0]

            status, body = api_request(base_url, f"/api/evaluations/{rerun_id}")
            persisted_rerun = require_json(status, body, 200)
            rerun_variants = persisted_rerun["variants"]
            rerun_rows = [row for item in rerun_variants for row in item["rows"]]
            assert len(rerun_rows) == 1, rerun_rows
            rerun_row = rerun_rows[0]
            assert rerun_row["case_id"] == CASE_ID
            assert rerun_row["case"] == original_row["case"]
            assert rerun_row["response"] == EXPECTED_ANSWER and rerun_row["passed"] is True
            assert has_trace_values(
                persisted_rerun,
                {EVALUATION_ID, VARIANT_NAME, CASE_ID},
            ), persisted_rerun

            status, body = api_request(
                base_url,
                f"/api/evaluations/{EVALUATION_ID}/cases/{quote(CASE_ID, safe='')}/rerun",
                {"variant_name": VARIANT_NAME, "prompt": REVISED_PROMPT},
            )
            revised_response = require_json(status, body, 201)
            revised_id = revised_response.get("id")
            assert isinstance(revised_id, str) and revised_id not in {EVALUATION_ID, rerun_id}, revised_response
            assert len(LocalProviderHandler.calls) == 2, LocalProviderHandler.calls
            assert LocalProviderHandler.calls[1]["model"] == saved_run["model"]
            assert LocalProviderHandler.calls[1]["temperature"] == saved_run["temperature"]
            assert LocalProviderHandler.calls[1]["messages"] == [{"role": "user", "content": REVISED_PROMPT}]

            status, body = api_request(base_url, f"/api/evaluations/{revised_id}")
            persisted_revised = require_json(status, body, 200)
            revised_variant = next(item for item in persisted_revised["variants"] if item["name"] == VARIANT_NAME)
            revised_row = next(row for row in revised_variant["rows"] if row["case_id"] == CASE_ID)
            assert revised_variant["template"] == REVISED_PROMPT
            assert revised_row["case"] == original_row["case"]
            assert revised_row["response"] == EXPECTED_ANSWER and revised_row["passed"] is True
            assert has_trace_values(
                persisted_revised,
                {EVALUATION_ID, VARIANT_NAME, CASE_ID},
            ), persisted_revised

            status, body = api_request(base_url, "/api/evaluations")
            listed = require_json(status, body, 200)
            listed_ids = {item["id"] for item in listed}
            assert {EVALUATION_ID, rerun_id, revised_id}.issubset(listed_ids), listed

            assert saved_result_path.read_bytes() == saved_result_bytes
            assert fixture_path.read_bytes() == fixture_bytes
            print(json.dumps({
                "result": "PASS",
                "source_evaluation": EVALUATION_ID,
                "variant": VARIANT_NAME,
                "rerun_case": CASE_ID,
                "source_failure_reason_verified": failure_details[0],
                "saved_case_snapshot_and_generation_settings_reused": True,
                "provider_requests": len(calls),
                "rerun_evaluation": rerun_id,
                "revised_prompt": REVISED_PROMPT,
                "revised_prompt_evaluation": revised_id,
                "source_trace_verified": True,
                "all_evaluations_listed": True,
                "original_saved_result_unchanged": True,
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
