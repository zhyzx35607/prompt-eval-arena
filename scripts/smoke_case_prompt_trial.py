"""Exercise a saved-case prompt trial end to end in Chromium."""

import hashlib
import json
import shutil
import sys
import tempfile
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock, Thread

import yaml
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from prompt_arena.runner import EvaluationRunner, load_cases
from prompt_arena.server import create_handler, load_config

EXAMPLE = ROOT / "examples/failure_workbench"
EVALUATION_ID = "11111111-2222-4333-8444-555555555555"
CASE_ID = "capital-answer"
OTHER_CASE_ID = "status-json"
TRIAL_PROMPT = (
    "Return the exact complete answer. Marker: CASE-PROMPT-TRIAL-SMOKE. "
    "Question: {{input.question}}"
)
TRIAL_ANSWER = "Paris is the capital of France and the seat of government."
ARTIFACTS = ROOT / "artifacts/case-prompt-trial-smoke"


class LocalProviderHandler(BaseHTTPRequestHandler):
    calls = []
    calls_lock = Lock()

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
        with self.calls_lock:
            self.calls.append(body)
            attempt = len(self.calls)
        if attempt == 1:
            self.send_response(400)
            response = json.dumps({"error": {"message": "smoke retry requested"}}).encode("utf-8")
        elif attempt == 2:
            self.send_response(200)
            response = json.dumps({
                "choices": [{"message": {"content": TRIAL_ANSWER}}],
                "usage": {"prompt_tokens": 12, "completion_tokens": 13},
            }).encode("utf-8")
        else:
            self.send_response(500)
            response = json.dumps({"error": {"message": "unexpected extra model call"}}).encode("utf-8")
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(response)))
        self.end_headers()
        self.wfile.write(response)

    def log_message(self, *_args):
        pass


def main() -> None:
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    LocalProviderHandler.calls = []
    with tempfile.TemporaryDirectory(prefix="case-prompt-trial-smoke-", dir=ROOT) as scratch:
        scratch_path = Path(scratch)
        cases_path = scratch_path / "cases.jsonl"
        shutil.copyfile(EXAMPLE / "cases.jsonl", cases_path)
        storage_path = scratch_path / "results"
        storage_path.mkdir()
        original_result_path = storage_path / f"{EVALUATION_ID}.json"
        shutil.copyfile(EXAMPLE / "saved-results" / original_result_path.name, original_result_path)
        original_result = original_result_path.read_bytes()
        original_digest = hashlib.sha256(original_result).hexdigest()

        provider = ThreadingHTTPServer(("127.0.0.1", 0), LocalProviderHandler)
        provider_thread = Thread(target=provider.serve_forever, daemon=True)
        provider_thread.start()
        config_path = scratch_path / "prompt-arena.yaml"
        config_path.write_text(yaml.safe_dump({
            "cases": str(cases_path),
            "templates_dir": str(EXAMPLE),
            "conversation_scenarios_dir": str(scratch_path / "no-scenarios"),
            "failure_workbench_dir": str(scratch_path / "repair-datasets"),
            "storage_dir": str(storage_path),
            "provider": {
                "type": "openai-compatible",
                "base_url": f"http://127.0.0.1:{provider.server_port}/v1",
                "model": "smoke-default-model",
                "temperature": 0.25,
                "timeout": 10,
            },
        }), encoding="utf-8")

        app = None
        try:
            config, _ = load_config(config_path)
            runner = EvaluationRunner(config, load_cases(cases_path), config["storage_path"])
            app = ThreadingHTTPServer(("127.0.0.1", 0), create_handler(config, runner))
            app_thread = Thread(target=app.serve_forever, daemon=True)
            app_thread.start()
            base_url = f"http://127.0.0.1:{app.server_port}"
            browser_errors = []
            page_url = f"{base_url}/#evaluation={EVALUATION_ID}&case_id={CASE_ID}"

            with sync_playwright() as playwright, ExitStack() as cleanup:
                browser = playwright.chromium.launch()
                cleanup.callback(browser.close)
                page = browser.new_page(viewport={"width": 1440, "height": 1100}, device_scale_factor=1)
                page.on("pageerror", lambda error: browser_errors.append(str(error)))
                page.goto(page_url, wait_until="networkidle")
                expect(page.locator("#results-section")).to_be_visible()
                expect(page.locator("#inspect-case")).to_have_value(CASE_ID)
                expect(page.locator("#case-prompt-trial")).to_be_visible()
                expect(page.locator("#case-prompt-trial-source")).to_have_value("Support prompt")

                prompt_editor = page.locator("#case-prompt-trial-prompt")
                prompt_editor.fill(TRIAL_PROMPT)
                expect(page.locator("#case-prompt-trial-run")).to_be_enabled()
                with page.expect_response(
                    lambda response: response.request.method == "POST"
                    and response.url.endswith(f"/cases/{CASE_ID}/prompt-trials")
                ) as failed_trial:
                    page.locator("#case-prompt-trial-run").click()
                failure_response = failed_trial.value
                assert failure_response.status == 502, failure_response.text()
                expect(page.locator("#case-prompt-trial-status")).to_contain_text("试跑失败")
                expect(page.locator("#case-prompt-trial-status")).to_contain_text("已保留编辑内容，可修改后重试")
                expect(prompt_editor).to_have_value(TRIAL_PROMPT)
                expect(page.locator("#case-prompt-trial-run")).to_be_enabled()
                expect(page.locator(".case-prompt-trial-record")).to_have_count(0)
                trial_store_path = storage_path / "prompt-trials" / f"{EVALUATION_ID}.json"
                assert not trial_store_path.exists(), "Failed generation must not create a saved trial"

                with page.expect_response(
                    lambda response: response.request.method == "POST"
                    and response.url.endswith(f"/cases/{CASE_ID}/prompt-trials")
                ) as retried_trial:
                    page.locator("#case-prompt-trial-run").click()
                success_response = retried_trial.value
                assert success_response.status == 201, success_response.text()
                success_payload = success_response.json()
                expect(page.locator("#case-prompt-trial-status")).to_contain_text("试跑已保存")
                records = page.locator(".case-prompt-trial-record")
                expect(records).to_have_count(1)
                comparison = records.locator(".case-prompt-trial-comparison")
                expect(comparison.locator(".case-prompt-trial-side")).to_have_count(2)
                expect(comparison).to_contain_text("来源提示词")
                expect(comparison).to_contain_text("修改后提示词")
                scores = comparison.locator(".case-prompt-trial-score")
                expect(scores).to_have_count(2)
                expect(scores.nth(0)).to_contain_text("0.0%")
                expect(scores.nth(1)).to_contain_text("100.0%")
                expect(comparison.locator(".case-prompt-trial-side").nth(0)).to_contain_text("Paris.")
                expect(comparison.locator(".case-prompt-trial-side").nth(1)).to_contain_text(TRIAL_ANSWER)

                page.reload(wait_until="networkidle")
                expect(page.locator("#inspect-case")).to_have_value(CASE_ID)
                expect(page.locator(".case-prompt-trial-record")).to_have_count(1)
                persisted_comparison = page.locator(".case-prompt-trial-comparison")
                expect(persisted_comparison).to_contain_text("来源提示词")
                expect(persisted_comparison).to_contain_text("修改后提示词")
                expect(persisted_comparison.locator(".case-prompt-trial-score").nth(0)).to_contain_text("0.0%")
                expect(persisted_comparison.locator(".case-prompt-trial-score").nth(1)).to_contain_text("100.0%")
                expect(prompt_editor).to_have_value(TRIAL_PROMPT)
                screenshot_path = ARTIFACTS / "case-prompt-trial.png"
                page.locator("#case-prompt-trial").screenshot(path=str(screenshot_path))

                calls = LocalProviderHandler.calls
                assert len(calls) == 2, f"Expected only two attempts for one selected case, got {len(calls)}"
                for call in calls:
                    assert call["model"] == "example-model", call
                    assert call["temperature"] == 0, call
                    messages = call["messages"]
                    assert len(messages) == 1 and messages[0]["role"] == "user", messages
                    assert messages[0]["content"] == (
                        "Return the exact complete answer. Marker: CASE-PROMPT-TRIAL-SMOKE. "
                        "Question: What is the capital of France?"
                    ), messages
                    assert OTHER_CASE_ID not in messages[0]["content"], messages
                assert success_payload["original"]["score"] == 0.0
                assert success_payload["trial"]["score"] == 1.0
                assert success_payload["source"]["case"]["checks"] == [{
                    "type": "exact",
                    "expected": TRIAL_ANSWER,
                }]
                stored_trials = json.loads(trial_store_path.read_text(encoding="utf-8"))
                assert len(stored_trials["trials"]) == 1
                assert stored_trials["trials"][0]["case_id"] == CASE_ID
                assert stored_trials["trials"][0]["source"]["case"]["input"] == {
                    "question": "What is the capital of France?",
                }
                assert stored_trials["trials"][0]["model"] == "example-model"
                assert stored_trials["trials"][0]["temperature"] == 0
                assert original_result_path.read_bytes() == original_result
                assert hashlib.sha256(original_result_path.read_bytes()).hexdigest() == original_digest
                assert not browser_errors, browser_errors

                summary = {
                    "result": "PASS",
                    "browser": "Chromium",
                    "evaluation_id": EVALUATION_ID,
                    "selected_case_id": CASE_ID,
                    "unselected_case_id": OTHER_CASE_ID,
                    "provider_attempts": len(calls),
                    "failure_preserved_prompt_and_enabled_retry": True,
                    "source_input_model_temperature_and_exact_check_reused": True,
                    "side_by_side_scores": {"original": 0.0, "trial": 1.0},
                    "history_visible_after_refresh": True,
                    "saved_record_count": len(stored_trials["trials"]),
                    "original_evaluation_sha256_unchanged": original_digest,
                    "screenshot": "artifacts/case-prompt-trial-smoke/case-prompt-trial.png",
                }
                output_path = ARTIFACTS / "test-output.json"
                output_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                print(json.dumps(summary, ensure_ascii=False, indent=2))
        finally:
            if app is not None:
                app.shutdown()
                app.server_close()
            provider.shutdown()
            provider.server_close()


if __name__ == "__main__":
    main()
