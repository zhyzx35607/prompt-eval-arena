"""Exercise failure-workbench dataset persistence across CLI server restarts."""

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.error import URLError
from urllib.request import urlopen

import yaml
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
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
            self.send_error(400, "Unexpected failure-dataset restart smoke prompt")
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


def free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def server_log(log_path: Path) -> str:
    return log_path.read_text(encoding="utf-8", errors="replace")


def start_cli_server(config_path: Path, port: int, log_path: Path) -> subprocess.Popen:
    environment = os.environ.copy()
    source_path = str(ROOT / "src")
    existing_pythonpath = environment.get("PYTHONPATH")
    environment["PYTHONPATH"] = os.pathsep.join(
        item for item in (source_path, existing_pythonpath) if item
    )
    with log_path.open("ab") as output:
        process = subprocess.Popen(
            [sys.executable, "-m", "prompt_arena.cli", "serve", "--config", str(config_path)],
            cwd=ROOT,
            env=environment,
            stdout=output,
            stderr=subprocess.STDOUT,
        )

    base_url = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"CLI server exited during startup.\n{server_log(log_path)}")
        try:
            with urlopen(f"{base_url}/api/config", timeout=0.5) as response:
                if response.status == 200:
                    return process
        except (OSError, URLError):
            time.sleep(0.1)
    stop_cli_server(process)
    raise RuntimeError(f"CLI server did not become ready.\n{server_log(log_path)}")


def stop_cli_server(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=10)


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="failure-dataset-restart-smoke-", dir=ROOT) as scratch:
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

        port = free_port()
        config_path = scratch_path / "prompt-arena.yaml"
        config_path.write_text(yaml.safe_dump({
            "cases": str(cases_path),
            "templates_dir": str(EXAMPLE),
            "conversation_scenarios_dir": str(scratch_path / "no-scenarios"),
            "failure_workbench_dir": str(scratch_path / "repair-datasets"),
            "storage_dir": str(storage_path),
            "server": {"host": "127.0.0.1", "port": port},
            "provider": {
                "type": "openai-compatible",
                "base_url": f"http://127.0.0.1:{provider.server_port}/v1",
                "model": "failure-dataset-restart-smoke",
                "temperature": 0,
                "timeout": 10,
            },
        }), encoding="utf-8")
        log_path = scratch_path / "cli-server.log"
        process = None

        try:
            process = start_cli_server(config_path, port, log_path)
            base_url = f"http://127.0.0.1:{port}"
            browser_errors = []
            dataset_tag = f"restart-smoke-{uuid.uuid4().hex[:8]}"
            expected_answers = [
                "Paris is the capital of France and the seat of government. [PARIS-OK]",
                '{"ok":true,"marker":"STATUS-OK"}',
            ]
            edited_inputs = [
                {"question": "What is the capital of France? Include marker PARIS-OK"},
                {"question": "Return service status JSON with marker STATUS-OK"},
            ]
            dataset_name = "CLI 重启持久化烟测数据集"

            with sync_playwright() as playwright, ExitStack() as cleanup:
                browser = playwright.chromium.launch()
                cleanup.callback(browser.close)
                page = browser.new_page(viewport={"width": 1440, "height": 1000})
                page.on("pageerror", lambda error: browser_errors.append(str(error)))

                page.goto(f"{base_url}/failure-workbench.html?evaluation={EVALUATION_ID}")
                expect(page.locator(".failure-answer")).to_have_count(2)
                answers = page.locator(".failure-answer")
                for index in range(2):
                    card = answers.nth(index)
                    expect(card.locator('[data-field="selected"]')).to_be_checked()
                    card.locator('[data-field="input"]').fill(json.dumps(edited_inputs[index], ensure_ascii=False))
                    card.locator('[data-field="expected"]').fill(expected_answers[index])
                    card.locator('[data-field="tags"]').fill(f"{dataset_tag}\n人工复核")
                    card.locator('[data-field="notes"]').fill("由 CLI 重启持久化烟测整理的修复说明。")

                page.locator(".failure-answer").nth(0).locator(
                    '[data-field="category"][value="missing_detail"]'
                ).check()
                page.locator(".failure-answer").nth(1).locator(
                    '[data-field="category"][value="wrong_format"]'
                ).check()
                page.locator("#dataset-name").fill(dataset_name)
                with page.expect_response(
                    lambda response: response.request.method == "POST"
                    and response.url.endswith("/api/failure-workbench/datasets")
                ) as saved:
                    page.locator("#save-failure-dataset").click()
                saved_response = saved.value
                assert saved_response.status == 201, saved_response.text()
                dataset_summary = saved_response.json()
                dataset_id = dataset_summary["id"]
                assert dataset_summary["case_count"] == 2, dataset_summary
                expect(page.locator(".saved-dataset-row")).to_have_count(1)
                expect(page.locator(".failure-processed.is-processed")).to_have_count(2)

                stop_cli_server(process)
                process = start_cli_server(config_path, port, log_path)

                page.goto(f"{base_url}/failure-workbench.html?evaluation={EVALUATION_ID}")
                dataset_row = page.locator(".saved-dataset-row")
                expect(dataset_row).to_have_count(1)
                expect(dataset_row).to_contain_text(dataset_name)
                expect(dataset_row).to_contain_text(EVALUATION_ID)
                page.locator(f'.saved-dataset-row a[href="/?dataset={dataset_id}"]').click()
                expect(page.locator("#config-summary")).to_contain_text("已载入复盘数据集")
                expect(page.locator("#case-count")).to_have_text("2")
                expect(page.locator("#case-list input[type=checkbox]")).to_have_count(2)
                variant_cards = page.locator(".variant-card")
                expect(variant_cards).to_have_count(2)
                for index in range(2):
                    variant_cards.nth(index).locator(".variant-name").fill(f"重启后修复版本 {index + 1}")
                    variant_cards.nth(index).locator(".variant-prompt").fill("{{input.question}}")

                with page.expect_response(
                    lambda response: response.request.method == "POST"
                    and response.url.endswith("/api/evaluations"),
                    timeout=30000,
                ) as evaluated:
                    page.locator("#run-button").click()
                evaluation_response = evaluated.value
                assert evaluation_response.status == 201, evaluation_response.text()
                evaluation = evaluation_response.json()
                assert evaluation["dataset_id"] == dataset_id, evaluation
                assert evaluation["case_count"] == 2, evaluation
                rows = [row for variant in evaluation["variants"] for row in variant["rows"]]
                assert len(rows) == 4, rows
                assert all(row["passed"] and not row.get("error") for row in rows), evaluation
                assert {row["response"] for row in rows} == set(expected_answers), evaluation
                expect(page.locator("#results-section")).to_be_visible()

                stop_cli_server(process)
                process = start_cli_server(config_path, port, log_path)
                results_page = browser.new_page(viewport={"width": 1440, "height": 1000})
                results_page.on("pageerror", lambda error: browser_errors.append(str(error)))
                results_page.goto(f"{base_url}/#evaluation={evaluation['id']}")
                expect(results_page.locator("#results-section")).to_be_visible()
                for case_id, expected_answer in zip(
                    ("capital-answer", "status-json"), expected_answers, strict=True
                ):
                    results_page.locator("#inspect-case").select_option(case_id)
                    cards = results_page.locator("#answer-grid .answer-card")
                    expect(cards).to_have_count(2)
                    expect(results_page.locator("#answer-grid .answer-card.pass")).to_have_count(2)
                    expect(cards.nth(0).locator(".response")).to_have_text(expected_answer)
                    expect(cards.nth(0).locator(".status-pill.pass")).to_contain_text("通过")

                assert original_result_path.read_bytes() == original_result, "The source experiment was modified"
                assert not browser_errors, browser_errors
                summary = {
                    "source_evaluation_opened": EVALUATION_ID,
                    "dataset_id": dataset_id,
                    "dataset_reappeared_after_cli_restart": True,
                    "dataset_opened_from_saved_list": True,
                    "evaluation_id": evaluation["id"],
                    "evaluation_passed": True,
                    "saved_answers_and_pass_status_rendered_after_restart": True,
                    "source_experiment_unchanged": True,
                }
            print(json.dumps(summary, ensure_ascii=False, indent=2))
        finally:
            if process is not None:
                stop_cli_server(process)
            provider.shutdown()
            provider.server_close()


if __name__ == "__main__":
    main()
