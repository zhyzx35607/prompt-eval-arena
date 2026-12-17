"""Exercise failure-dataset review and the next evaluation through Chromium."""

import json
import shutil
import sys
import tempfile
import uuid
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import yaml
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from prompt_arena.runner import EvaluationRunner, load_cases
from prompt_arena.server import create_handler, load_config

EXAMPLE = ROOT / "examples/failure_workbench"
EVALUATION_ID = "11111111-2222-4333-8444-555555555555"


class LocalProviderHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
        prompt = body["messages"][-1]["content"]
        if "PARIS-OK" in prompt:
            answer = "Paris is the capital of France and the seat of government. [PARIS-OK]"
        elif "STATUS-OK" in prompt:
            answer = '{"ok":true,"marker":"STATUS-OK"}'
        else:
            self.send_error(400, "Unexpected browser smoke prompt")
            return
        response = json.dumps({
            "choices": [{"message": {"content": answer}}],
            "usage": {"prompt_tokens": 8, "completion_tokens": 8},
        }).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(response)))
        self.end_headers()
        self.wfile.write(response)

    def log_message(self, *_args):
        pass


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="failure-dataset-ui-smoke-", dir=ROOT.parent) as scratch:
        scratch_path = Path(scratch)
        cases_path = scratch_path / "cases.jsonl"
        shutil.copyfile(EXAMPLE / "cases.jsonl", cases_path)
        storage_path = scratch_path / "results"
        storage_path.mkdir()
        original_result_path = storage_path / f"{EVALUATION_ID}.json"
        shutil.copyfile(EXAMPLE / "saved-results" / original_result_path.name, original_result_path)
        original_result = original_result_path.read_bytes()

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
                "model": "failure-dataset-ui-smoke",
                "temperature": 0,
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
            tag = f"ui-smoke-{uuid.uuid4().hex[:8]}"
            expected_answers = [
                "Paris is the capital of France and the seat of government. [PARIS-OK]",
                '{"ok":true,"marker":"STATUS-OK"}',
            ]
            edited_inputs = [
                {"question": "What is the capital of France? Include marker PARIS-OK"},
                {"question": "Return service status JSON with marker STATUS-OK"},
            ]

            with sync_playwright() as playwright, ExitStack() as cleanup:
                browser = playwright.chromium.launch()
                cleanup.callback(browser.close)
                page = browser.new_page(viewport={"width": 1440, "height": 1000})
                page.on("pageerror", lambda error: browser_errors.append(str(error)))
                page.goto(f"{base_url}/#evaluation={EVALUATION_ID}")
                expect(page.locator("#results-section")).to_be_visible()
                expect(page.locator("#error-buckets-summary")).to_contain_text("未分类 2 条")
                page.locator("#error-buckets-unassigned-link").click()
                expect(page.locator("#failure-run")).to_have_value(EVALUATION_ID)
                expect(page.locator("#filter-category")).to_have_value("bucket:__unassigned")
                answers = page.locator(".failure-answer")
                expect(answers).to_have_count(2)
                for index in range(2):
                    card = answers.nth(index)
                    expect(card.locator('[data-field="selected"]')).to_be_checked()
                    expect(card.locator(".failure-processed")).to_have_text("尚未纳入数据集")
                    card.locator('[data-field="input"]').fill(json.dumps(edited_inputs[index], ensure_ascii=False))
                    card.locator('[data-field="expected"]').fill(expected_answers[index])
                    card.locator('[data-field="tags"]').fill(f"{tag}\n人工复核")
                    card.locator('[data-field="notes"]').fill("由浏览器烟测整理的修复说明。")

                # Selecting a category re-renders the list, so resolve each row again.
                page.locator(".failure-answer").nth(0).locator('[data-field="category"][value="missing_detail"]').check()
                page.locator(".failure-answer").nth(1).locator('[data-field="category"][value="wrong_format"]').check()
                page.locator("#dataset-name").fill("浏览器烟测修复数据集")
                with page.expect_response(lambda response: response.request.method == "POST"
                                         and response.url.endswith("/api/failure-workbench/datasets")) as saved:
                    page.locator("#save-failure-dataset").click()
                saved_response = saved.value
                assert saved_response.status == 201, saved_response.text()
                dataset_summary = saved_response.json()
                dataset_id = dataset_summary["id"]
                assert dataset_summary["case_count"] == 2, dataset_summary

                dataset_row = page.locator(".saved-dataset-row")
                expect(dataset_row).to_have_count(1)
                expect(dataset_row).to_contain_text(EVALUATION_ID)
                expect(page.locator(".failure-processed.is-processed")).to_have_count(2)
                expect(page.locator(".failure-answer").nth(0).locator(".failure-processed")).to_contain_text("已纳入 1 个数据集")

                dataset_detail = page.request.get(
                    f"{base_url}/api/failure-workbench/datasets/{dataset_id}"
                )
                assert dataset_detail.status == 200, dataset_detail.text()
                dataset = dataset_detail.json()
                cases_by_source = {case["source"]["case_id"]: case for case in dataset["cases"]}
                assert cases_by_source["capital-answer"]["input"] == edited_inputs[0]
                assert cases_by_source["capital-answer"]["expected"] == expected_answers[0]
                assert {tag, "人工复核", "geography", "failure:缺少细节"} <= set(cases_by_source["capital-answer"]["tags"])
                assert cases_by_source["capital-answer"]["source"]["evaluation_id"] == EVALUATION_ID
                assert cases_by_source["capital-answer"]["source"]["error_category"] == "未分类"
                assert cases_by_source["capital-answer"]["notes"] == "由浏览器烟测整理的修复说明。"
                assert cases_by_source["status-json"]["expected"] == expected_answers[1]
                assert cases_by_source["status-json"]["source"]["observed_answer"] == 'The service is running. {"ok":true}'
                assert cases_by_source["status-json"]["notes"] == "由浏览器烟测整理的修复说明。"

                page.locator(f'.saved-dataset-row a[href="/?dataset={dataset_id}"]').click()
                expect(page.locator("#config-summary")).to_contain_text("已载入复盘数据集")
                expect(page.locator("#case-count")).to_have_text("2")
                expect(page.locator("#case-list input[type=checkbox]")).to_have_count(2)
                variant_cards = page.locator(".variant-card")
                expect(variant_cards).to_have_count(2)
                for index in range(2):
                    variant_cards.nth(index).locator(".variant-name").fill(f"修复版本 {index + 1}")
                    variant_cards.nth(index).locator(".variant-prompt").fill("{{input.question}}")

                with page.expect_response(lambda response: response.request.method == "POST"
                                         and response.url.endswith("/api/evaluations"), timeout=30000) as evaluated:
                    page.locator("#run-button").click()
                evaluation_response = evaluated.value
                assert evaluation_response.status == 201, evaluation_response.text()
                evaluation = evaluation_response.json()
                assert evaluation["dataset_id"] == dataset_id
                assert evaluation["case_count"] == 2
                assert all(row["passed"] and not row.get("error")
                           for variant in evaluation["variants"] for row in variant["rows"]), evaluation
                assert {row["response"] for variant in evaluation["variants"] for row in variant["rows"]} == set(expected_answers)
                expect(page.locator("#results-section")).to_be_visible()

                assert original_result_path.read_bytes() == original_result, "The source experiment was modified"
                assert not browser_errors, browser_errors
                summary = {
                    "source_evaluation_opened": EVALUATION_ID,
                    "dataset_id": dataset_id,
                    "dataset_cases": len(dataset["cases"]),
                    "edited_inputs_and_answers": True,
                    "edited_tags": True,
                    "source_and_notes_preserved": True,
                    "processed_status_visible": True,
                    "dataset_opened_from_list": True,
                    "next_evaluation_id": evaluation["id"],
                    "next_evaluation_passed": True,
                    "source_experiment_unchanged": True,
                }
            print(json.dumps(summary, ensure_ascii=False, indent=2))
        finally:
            if app is not None:
                app.shutdown()
                app.server_close()
            provider.shutdown()
            provider.server_close()


if __name__ == "__main__":
    main()
