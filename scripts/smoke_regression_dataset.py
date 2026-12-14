import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import traceback
import uuid
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.error import URLError
from urllib.request import urlopen

import yaml
from playwright.sync_api import expect, sync_playwright

ROOT = Path(os.environ.get("SMOKE_REPO_ROOT", Path(__file__).resolve().parents[1]))
ARTIFACTS = Path(
    os.environ.get("SMOKE_ARTIFACT_DIR", tempfile.mkdtemp(prefix="smoke-regression-dataset-"))
)
EXAMPLE = ROOT / "examples/failure_workbench"
EVALUATION_ID = "11111111-2222-4333-8444-555555555555"
DATASET_NAME = "CLI restart persistence regression dataset"
EXPECTED_ANSWERS = [
    "Paris is the capital of France and the seat of government. [PARIS-OK]",
    '{"ok":true,"marker":"STATUS-OK"}',
]
EDITED_INPUTS = [
    {"question": "What is the capital of France? Include marker PARIS-OK"},
    {"question": "Return service status JSON with marker STATUS-OK"},
]
SOURCE_CASES = [
    {
        "case_id": "capital-answer",
        "observed_answer": "Paris.",
        "error_category": "未分类",
        "source_tag": "geography",
        "failure_category": "缺少细节",
    },
    {
        "case_id": "status-json",
        "observed_answer": 'The service is running. {"ok":true}',
        "error_category": "未分类",
        "source_tag": "format",
        "failure_category": "格式错误",
    },
]


class LocalProviderHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
        prompt = body["messages"][-1]["content"]
        if "PARIS-OK" in prompt:
            answer = "Paris is the capital of France and the seat of government. [PARIS-OK]"
        elif "STATUS-OK" in prompt:
            answer = '{"ok":true,"marker":"STATUS-OK"}'
        else:
            self.send_error(400, "Unexpected regression-dataset recovery smoke prompt")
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


def write_json(path: Path, value: object) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def save_screenshot(page, filename: str) -> None:
    page.screenshot(path=str(ARTIFACTS / "evidence" / filename), full_page=True)


def free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def server_log(log_path: Path) -> str:
    return log_path.read_text(encoding="utf-8", errors="replace")


def print_stage(stage: str, message: str) -> None:
    print(f"[{stage}] {message}", flush=True)


def read_jsonl(path: Path) -> list[dict]:
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def validate_persisted_dataset(dataset_path: Path, dataset_id: str, dataset_tag: str) -> list[dict]:
    metadata_path = dataset_path.with_suffix(".meta.json")
    assert metadata_path.is_file(), metadata_path
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    assert set(metadata) == {"id", "name", "case_count"}, metadata
    assert metadata == {"id": dataset_id, "name": DATASET_NAME, "case_count": 2}, metadata
    assert re.fullmatch(r"cli-restart-persistence-regression-dataset-[a-f0-9]{8}", dataset_id), dataset_id

    cases = read_jsonl(dataset_path)
    assert len(cases) == 2, cases
    case_ids = []
    expected_fields = {
        "id", "input", "expected", "checks", "tags", "failure_categories", "notes", "source"
    }
    for index, case in enumerate(cases):
        source = SOURCE_CASES[index]
        expected_answer = EXPECTED_ANSWERS[index]
        assert set(case) == expected_fields, case
        assert re.fullmatch(r"repair-[a-f0-9]{12}", case["id"]), case
        case_ids.append(case["id"])
        assert case["input"] == EDITED_INPUTS[index], case
        assert case["expected"] == expected_answer, case
        assert case["checks"] == [{"type": "exact", "expected": expected_answer}], case
        assert case["tags"] == [
            source["source_tag"],
            f"failure:{source['failure_category']}",
            dataset_tag,
            "manual-review",
        ], case
        assert case["failure_categories"] == [source["failure_category"]], case
        assert case["notes"] == "Prepared by the CLI restart persistence regression smoke test.", case
        assert case["source"] == {
            "evaluation_id": EVALUATION_ID,
            "variant": "Support prompt",
            "case_id": source["case_id"],
            "observed_answer": source["observed_answer"],
            "error_category": source["error_category"],
        }, case
    assert len(set(case_ids)) == len(cases), case_ids
    return cases


def validate_persisted_evaluation(
    evaluation: dict, dataset_id: str, dataset_cases: list[dict]
) -> list[dict]:
    assert evaluation["dataset_id"] == dataset_id, evaluation
    assert evaluation["case_count"] == len(dataset_cases), evaluation
    assert evaluation["selected_case_ids"] == [case["id"] for case in dataset_cases], evaluation
    variants = evaluation["variants"]
    assert len(variants) == 2, variants
    rows = []
    for variant in variants:
        variant_rows = variant["rows"]
        assert len(variant_rows) == len(dataset_cases), variant
        for index, row in enumerate(variant_rows):
            dataset_case = dataset_cases[index]
            source = SOURCE_CASES[index]
            expected_answer = EXPECTED_ANSWERS[index]
            assert row["case_id"] == dataset_case["id"], row
            assert row["case_id"] != source["case_id"], row
            assert row["input"] == EDITED_INPUTS[index], row
            assert row["expected"] == expected_answer, row
            assert row["response"] == expected_answer, row
            assert row["passed"] is True and not row.get("error"), row
            assert row["checks"] == [{
                "type": "exact",
                "passed": True,
                "detail": f"expected exactly {expected_answer!r}",
            }], row
            result_case = row["case"]
            assert result_case == dataset_case, result_case
            result_source = result_case["source"]
            assert result_source["evaluation_id"] == EVALUATION_ID, result_source
            assert result_source["case_id"] == source["case_id"], result_source
            rows.append(row)
    assert len(rows) == 4, rows
    return rows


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
                    print_stage(
                        "服务启动",
                        f"CLI 服务已就绪：/api/config HTTP {response.status}，pid={process.pid}",
                    )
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
    print_stage("证据", f"运行 artifact：{ARTIFACTS}")
    print_stage(
        "浏览器安装",
        "本脚本只验证已安装的 Chromium 能启动；安装命令单独执行，不能替代业务结果验收。",
    )
    for directory in ("config", "evidence", "input", "logs", "repair-datasets", "results"):
        (ARTIFACTS / directory).mkdir(parents=True, exist_ok=True)
    cases_path = ARTIFACTS / "input" / "cases.jsonl"
    shutil.copyfile(EXAMPLE / "cases.jsonl", cases_path)
    storage_path = ARTIFACTS / "results"
    original_result_path = storage_path / f"{EVALUATION_ID}.json"
    shutil.copyfile(EXAMPLE / "saved-results" / original_result_path.name, original_result_path)
    original_result = original_result_path.read_bytes()

    provider = ThreadingHTTPServer(("127.0.0.1", 0), LocalProviderHandler)
    provider_thread = Thread(target=provider.serve_forever, daemon=True)
    provider_thread.start()

    port = free_port()
    config_path = ARTIFACTS / "config" / "prompt-arena.yaml"
    config_path.write_text(yaml.safe_dump({
        "cases": str(cases_path),
        "templates_dir": str(EXAMPLE),
        "conversation_scenarios_dir": str(ARTIFACTS / "input" / "no-scenarios"),
        "failure_workbench_dir": str(ARTIFACTS / "repair-datasets"),
        "storage_dir": str(storage_path),
        "server": {"host": "127.0.0.1", "port": port},
        "provider": {
            "type": "openai-compatible",
            "base_url": f"http://127.0.0.1:{provider.server_port}/v1",
            "model": "regression-dataset-recovery-smoke",
            "temperature": 0,
            "timeout": 10,
        },
    }), encoding="utf-8")
    log_path = ARTIFACTS / "logs" / "cli-server.log"
    process = None

    try:
        process = start_cli_server(config_path, port, log_path)
        base_url = f"http://127.0.0.1:{port}"
        browser_errors = []
        dataset_tag = f"regression-recovery-{uuid.uuid4().hex[:8]}"
        expected_answers = EXPECTED_ANSWERS
        edited_inputs = EDITED_INPUTS
        dataset_name = DATASET_NAME

        with sync_playwright() as playwright, ExitStack() as cleanup:
            browser = playwright.chromium.launch()
            cleanup.callback(browser.close)
            print_stage("页面交互", "Chromium 已启动，打开失败复盘页并编辑退步样本。")
            page = browser.new_page(viewport={"width": 1440, "height": 1000})
            page.on("pageerror", lambda error: browser_errors.append(str(error)))

            page.goto(f"{base_url}/failure-workbench.html?evaluation={EVALUATION_ID}")
            expect(page.locator(".failure-answer")).to_have_count(2)
            answers = page.locator(".failure-answer")
            for index in range(2):
                card = answers.nth(index)
                expect(card.locator('[data-field="selected"]')).to_be_checked()
                card.locator('[data-field="input"]').fill(json.dumps(edited_inputs[index]))
                card.locator('[data-field="expected"]').fill(expected_answers[index])
                card.locator('[data-field="tags"]').fill(f"{dataset_tag}\nmanual-review")
                card.locator('[data-field="notes"]').fill(
                    "Prepared by the CLI restart persistence regression smoke test."
                )

            page.locator(".failure-answer").nth(0).locator(
                '[data-field="category"][value="missing_detail"]'
            ).check()
            page.locator(".failure-answer").nth(1).locator(
                '[data-field="category"][value="wrong_format"]'
            ).check()
            page.locator("#dataset-name").fill(dataset_name)
            save_screenshot(page, "01-failure-workbench-ready.png")
            with page.expect_response(
                lambda response: response.request.method == "POST"
                and response.url.endswith("/api/failure-workbench/datasets")
            ) as saved:
                page.locator("#save-failure-dataset").click()
            saved_response = saved.value
            assert saved_response.status == 201, saved_response.text()
            dataset_summary = saved_response.json()
            dataset_id = dataset_summary["id"]
            assert set(dataset_summary) == {"id", "name", "case_count", "cases"}, dataset_summary
            assert dataset_summary["name"] == dataset_name, dataset_summary
            assert dataset_summary["case_count"] == 2, dataset_summary
            assert len(dataset_summary["cases"]) == 2, dataset_summary
            print_stage(
                "页面交互",
                f"已保存退步样本数据集：HTTP 201，dataset_id={dataset_id}，case_count=2。",
            )
            expect(page.locator(".saved-dataset-row")).to_have_count(1)
            expect(page.locator(".failure-processed.is-processed")).to_have_count(2)
            persisted_dataset_path = ARTIFACTS / "repair-datasets" / f"{dataset_id}.jsonl"
            assert persisted_dataset_path.is_file(), persisted_dataset_path
            persisted_dataset_cases = validate_persisted_dataset(
                persisted_dataset_path, dataset_id, dataset_tag
            )
            assert dataset_summary["cases"] == persisted_dataset_cases, dataset_summary
            shutil.copyfile(
                persisted_dataset_path,
                ARTIFACTS / "evidence" / "persisted-dataset.jsonl",
            )
            persisted_metadata = persisted_dataset_path.with_suffix(".meta.json")
            shutil.copyfile(
                persisted_metadata,
                ARTIFACTS / "evidence" / "persisted-dataset.meta.json",
            )
            save_screenshot(page, "02-dataset-saved.png")

            stop_cli_server(process)
            process = start_cli_server(config_path, port, log_path)

            page.goto(f"{base_url}/failure-workbench.html?evaluation={EVALUATION_ID}")
            dataset_row = page.locator(".saved-dataset-row")
            expect(dataset_row).to_have_count(1)
            expect(dataset_row).to_contain_text(dataset_name)
            expect(dataset_row).to_contain_text(EVALUATION_ID)
            print_stage("页面交互", "CLI 重启后数据集重新出现在列表中，并从保存列表打开。")
            save_screenshot(page, "03-dataset-listed-after-restart.png")
            page.locator(f'.saved-dataset-row a[href="/?dataset={dataset_id}"]').click()
            expect(page.locator("#config-summary")).to_contain_text("已载入复盘数据集")
            expect(page.locator("#case-count")).to_have_text("2")
            expect(page.locator("#case-list input[type=checkbox]")).to_have_count(2)
            variant_cards = page.locator(".variant-card")
            expect(variant_cards).to_have_count(2)
            for index in range(2):
                variant_cards.nth(index).locator(".variant-name").fill(f"Post-restart repair {index + 1}")
                variant_cards.nth(index).locator(".variant-prompt").fill("{{input.question}}")
            save_screenshot(page, "04-dataset-loaded-for-evaluation.png")

            print_stage("业务评测", "通过页面启动真实 /api/evaluations 评测，等待 HTTP 201。")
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
            print_stage(
                "业务评测",
                "业务结果验收通过：4 行结果、4 行 passed=true、4 行无 error、回答与期望值完全一致。",
            )
            expect(page.locator("#results-section")).to_be_visible()
            persisted_evaluation_path = storage_path / f"{evaluation['id']}.json"
            assert persisted_evaluation_path.is_file(), persisted_evaluation_path
            persisted_evaluation = json.loads(persisted_evaluation_path.read_text(encoding="utf-8"))
            persisted_rows = validate_persisted_evaluation(
                persisted_evaluation, dataset_id, persisted_dataset_cases
            )
            shutil.copyfile(
                persisted_evaluation_path,
                ARTIFACTS / "evidence" / "persisted-evaluation.json",
            )
            save_screenshot(page, "05-evaluation-results.png")

            stop_cli_server(process)
            process = start_cli_server(config_path, port, log_path)
            results_page = browser.new_page(viewport={"width": 1440, "height": 1000})
            results_page.on("pageerror", lambda error: browser_errors.append(str(error)))
            results_page.goto(f"{base_url}/#evaluation={evaluation['id']}")
            expect(results_page.locator("#results-section")).to_be_visible()
            for row in persisted_rows[:2]:
                case_id = row["case_id"]
                expected_answer = row["response"]
                assert row["case"]["source"]["case_id"] in {
                    source["case_id"] for source in SOURCE_CASES
                }, row
                results_page.locator("#inspect-case").select_option(case_id)
                cards = results_page.locator("#answer-grid .answer-card")
                expect(cards).to_have_count(2)
                expect(results_page.locator("#answer-grid .answer-card.pass")).to_have_count(2)
                expect(cards.nth(0).locator(".response").first).to_have_text(expected_answer)
                expect(cards.nth(0).locator(".status-pill.pass")).to_contain_text("通过")
            save_screenshot(results_page, "06-results-restored-after-restart.png")
            print_stage(
                "业务结果恢复",
                "再次重启后重新打开评测，逐案例核对回答文本与“通过”状态。",
            )

            assert original_result_path.read_bytes() == original_result, "The source experiment was modified"
            assert not browser_errors, browser_errors
            summary = {
                "success": True,
                "artifact_dir": str(ARTIFACTS),
                "source_evaluation_opened": EVALUATION_ID,
                "dataset_id": dataset_id,
                "dataset_reappeared_after_cli_restart": True,
                "dataset_opened_from_saved_list": True,
                "evaluation_id": evaluation["id"],
                "evaluation_passed": True,
                "saved_answers_and_pass_status_rendered_after_restart": True,
                "source_experiment_unchanged": True,
                "browser_errors": browser_errors,
                "acceptance": {
                    "browser_installation": "独立前置步骤，不作为业务验收",
                    "cli_service_start": {
                        "initial_start_ready": True,
                        "restart_count": 2,
                        "api_config_http_200": True,
                    },
                    "page_interaction": {
                        "dataset_saved_http_201": True,
                        "dataset_reopened_from_saved_list": True,
                        "browser_errors": [],
                    },
                    "business_result": {
                        "evaluation_post_http_201": True,
                        "result_rows": 4,
                        "passed_rows": 4,
                        "rows_without_error": 4,
                        "exact_expected_answers": True,
                        "results_restored_after_restart": True,
                    },
                },
                "screenshots": sorted(path.name for path in (ARTIFACTS / "evidence").glob("*.png")),
            }
            write_json(ARTIFACTS / "evidence" / "dataset-api-response.json", dataset_summary)
            write_json(ARTIFACTS / "evidence" / "evaluation.json", evaluation)
            write_json(ARTIFACTS / "evidence" / "run-summary.json", summary)
            print(json.dumps(summary, ensure_ascii=False, indent=2))
    finally:
        if process is not None:
            stop_cli_server(process)
        provider.shutdown()
        provider.server_close()
        provider_thread.join(timeout=5)


try:
    main()
except Exception as error:
    failure = {
        "success": False,
        "error": str(error),
        "traceback": traceback.format_exc(),
    }
    (ARTIFACTS / "evidence" / "run-summary.json").write_text(
        json.dumps(failure, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    raise
