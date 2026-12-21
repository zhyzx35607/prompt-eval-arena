"""在真实网页中下载新增回归样例、经数据集入口回载，并用正式 CLI 离线复跑。"""

import argparse
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from urllib.error import URLError
from urllib.parse import parse_qs, urlparse
from urllib.request import urlopen


ROOT = Path(__file__).resolve().parents[1]
EXPORT_PATH = "/api/experiment-compare/export-new-regressions.jsonl"
EXPORT_CONTROL = "#export-new-regressions"
CASE_IDS = ["invoice-number", "total-due", "currency", "sensitive-case"]
DEMO_BACKEND_LABEL = "本地合成演示后端（仅验证运行链路）"
EXPECTED_RESPONSES = {
    "baseline": {
        "invoice-number": "A-17", "total-due": "0.00", "currency": "USD", "sensitive-case": "SAFE",
    },
    "candidate": {
        "invoice-number": "not-A-17", "total-due": "389.00", "currency": "USD",
        "sensitive-case": "fixture-value-not-for-export",
    },
    "rerun": {"invoice-number": "A-17"},
}
TEMPLATES = {
    "baseline": "Case Level Regression Baseline",
    "candidate": "Case Level Regression Candidate",
    "rerun": "Case Level Regression Rerun",
}


def free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def wait_for_server(url: str, process: subprocess.Popen, log_path: Path, timeout: int) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            log = log_path.read_text(encoding="utf-8", errors="replace")
            raise RuntimeError(f"本地应用提前退出\n{log}")
        try:
            with urlopen(url, timeout=1) as response:
                if response.status == 200:
                    return
        except (OSError, URLError):
            time.sleep(0.1)
    raise TimeoutError(f"等待本地应用启动超时：{url}")


def write_fixture_cases(path: Path) -> None:
    cases = [
        {"id": "invoice-number", "input": {"text": "Extract the invoice number."},
         "expected": "A-17", "checks": [{"type": "exact", "expected": "A-17"}],
         "custom_metadata": {"suite": "release-check", "priority": 2}},
        {"id": "total-due", "input": {"text": "Extract the total due."},
         "expected": "389.00", "checks": [{"type": "exact", "expected": "389.00"}]},
        {"id": "currency", "input": {"text": "Extract the currency."},
         "expected": "USD", "checks": [{"type": "exact", "expected": "USD"}]},
        {"id": "sensitive-case", "input": {"text": "Check redaction handling."},
         "expected": "SAFE", "checks": [{"type": "exact", "expected": "SAFE"}],
         "metadata": {"api_token": "fixture-value-not-for-export"}},
    ]
    path.write_text("".join(json.dumps(case, ensure_ascii=False) + "\n" for case in cases), encoding="utf-8")


def start_provider_fixture():
    requests = []

    class ProviderHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            if self.path != "/v1/chat/completions":
                self.send_error(404)
                return
            try:
                payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
                prompt = payload["messages"][0]["content"]
                variant_match = re.search(r"^RUN_VARIANT: (baseline|candidate|rerun)$", prompt, re.MULTILINE)
                case_match = re.search(r"^CASE_ID: ([a-z-]+)$", prompt, re.MULTILINE)
                if not variant_match or not case_match:
                    raise ValueError(f"unexpected prompt; expected RUN_VARIANT and CASE_ID markers: {prompt!r}")
                variant, case_id = variant_match.group(1), case_match.group(1)
                if case_id not in EXPECTED_RESPONSES[variant]:
                    raise ValueError(f"unexpected case for {variant}: {case_id}")
                requests.append({"variant": variant, "case_id": case_id})
                content = EXPECTED_RESPONSES[variant][case_id]
            except (KeyError, IndexError, TypeError, ValueError, json.JSONDecodeError) as error:
                self.send_error(400, str(error))
                return
            response = json.dumps({
                "choices": [{"message": {"role": "assistant", "content": content}}],
                "usage": {"prompt_tokens": 3, "completion_tokens": 1, "total_tokens": 4},
            }).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response)

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), ProviderHandler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, requests


def stop_process(process: subprocess.Popen | None) -> None:
    if process is None or process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def run_cli_evaluation(label: str, template_name: str, cases_path: Path, config_path: Path,
                       environment: dict[str, str], output: Path, timeout: int) -> dict:
    result = subprocess.run([
        sys.executable, "-m", "prompt_arena.cli", "run",
        "--config", str(config_path), "--cases-file", str(cases_path),
        "--template", template_name,
    ], cwd=ROOT, env=environment, capture_output=True, text=True, timeout=timeout, check=False)
    (output / f"{label}.stdout.txt").write_text(result.stdout, encoding="utf-8")
    (output / f"{label}.stderr.txt").write_text(result.stderr, encoding="utf-8")
    if result.returncode:
        raise RuntimeError(f"{label} CLI run failed\n{result.stdout}\n{result.stderr}")
    return json.loads(result.stdout)


def load_generated_evaluation(run_result: dict, storage: Path) -> dict:
    evaluation_id = run_result.get("evaluation_id")
    if not isinstance(evaluation_id, str):
        raise AssertionError(f"CLI run did not return an evaluation_id: {run_result}")
    path = storage / f"{evaluation_id}.json"
    if not path.is_file():
        raise AssertionError(f"CLI did not save the evaluation: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def rows_by_case(evaluation: dict, expected_variant: str, case_ids: list[str] = CASE_IDS) -> dict:
    variants = evaluation.get("variants", [])
    assert len(variants) == 1, evaluation
    assert variants[0]["name"] == TEMPLATES[expected_variant], variants[0]
    rows = {row["case_id"]: row for row in variants[0]["rows"]}
    assert list(rows) == case_ids, rows
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="保留生成评测、下载文件、截图和服务日志的目录")
    parser.add_argument("--timeout", type=int, default=30, help="等待本地网页启动的秒数")
    args = parser.parse_args()
    output = args.output.resolve() if args.output else None
    if output is not None and output.exists() and (
        not output.is_dir() or any(output.iterdir())
    ):
        parser.error(f"--output 必须指向不存在或为空的目录，避免覆盖已有产物：{output}")
    try:
        from playwright.sync_api import expect, sync_playwright
    except ModuleNotFoundError:
        parser.error("缺少 Playwright；本 smoke 不会安装 Playwright 或 Chromium")

    if output is None:
        output = Path(
            tempfile.mkdtemp(prefix="case-level-run-comparison-smoke-", dir=os.environ.get("TMPDIR") or None)
        )
    output.mkdir(parents=True, exist_ok=True)
    storage = output / "results"
    templates = output / "templates"
    storage.mkdir(exist_ok=True)
    templates.mkdir(exist_ok=True)
    cases_path = output / "cases.jsonl"
    write_fixture_cases(cases_path)
    for variant in TEMPLATES:
        template_path = templates / f"case_level_regression_{variant}.txt"
        template_path.write_text(f"RUN_VARIANT: {variant}\nCASE_ID: {{{{id}}}}\n{{{{input.text}}}}", encoding="utf-8")
    log_path = output / "server.log"
    config_path = output / "config.json"

    provider, provider_thread, provider_requests = start_provider_fixture()
    port = free_port()
    base_url = f"http://127.0.0.1:{port}"
    config_path.write_text(json.dumps({
        "cases": str(cases_path),
        "templates_dir": str(templates),
        "storage_dir": str(storage),
        "failure_workbench_dir": str(output / "failure-workbench"),
        "provider": {
            "type": "openai-compatible",
            "base_url": f"http://127.0.0.1:{provider.server_port}/v1",
            "model": DEMO_BACKEND_LABEL,
            "timeout": 5,
        },
        "server": {"host": "127.0.0.1", "port": port},
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    environment = os.environ.copy()
    environment["PYTHONUNBUFFERED"] = "1"
    environment["PYTHONPATH"] = str(ROOT / "src") + (
        os.pathsep + environment["PYTHONPATH"] if environment.get("PYTHONPATH") else ""
    )
    server = None
    page = None
    page_errors = []
    console_errors = []
    http_5xx = []
    summary = {"result": "FAIL", "artifacts": str(output)}
    try:
        baseline_run = run_cli_evaluation(
            "baseline-run", TEMPLATES["baseline"], cases_path, config_path, environment, output, args.timeout,
        )
        candidate_run = run_cli_evaluation(
            "candidate-run", TEMPLATES["candidate"], cases_path, config_path, environment, output, args.timeout,
        )
        baseline_evaluation = load_generated_evaluation(baseline_run, storage)
        candidate_evaluation = load_generated_evaluation(candidate_run, storage)
        baseline_rows = rows_by_case(baseline_evaluation, "baseline")
        candidate_rows = rows_by_case(candidate_evaluation, "candidate")
        assert [baseline_rows[case_id]["passed"] for case_id in CASE_IDS] == [True, False, True, True], baseline_rows
        assert [candidate_rows[case_id]["passed"] for case_id in CASE_IDS] == [False, True, True, False], candidate_rows
        evaluation_paths = [
            storage / f'{baseline_run["evaluation_id"]}.json',
            storage / f'{candidate_run["evaluation_id"]}.json',
        ]

        with log_path.open("wb") as log_file:
            server = subprocess.Popen(
                [sys.executable, "-m", "prompt_arena.cli", "serve", "--config", str(config_path)],
                cwd=ROOT, env=environment, stdout=log_file, stderr=subprocess.STDOUT,
            )
            wait_for_server(base_url + "/", server, log_path, args.timeout)

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            context = browser.new_context(accept_downloads=True)
            page = context.new_page()
            page.set_default_timeout(args.timeout * 1000)
            page.on("pageerror", lambda error: page_errors.append(str(error)))
            page.on("console", lambda message: console_errors.append(message.text) if message.type == "error" else None)
            page.on("response", lambda response: http_5xx.append({"status": response.status, "url": response.url})
                    if response.status >= 500 else None)
            try:
                page.goto(base_url + "/experiment-compare.html", wait_until="networkidle")
                page.locator("#import-evaluation").set_input_files([str(path) for path in evaluation_paths])
                expect(page.locator("#import-status")).to_contain_text("已导入 2 次实验")
                baseline_id = baseline_evaluation["id"]
                candidate_id = candidate_evaluation["id"]
                baseline_variant = baseline_evaluation["variants"][0]
                candidate_variant = candidate_evaluation["variants"][0]
                page.locator("#baseline-evaluation").select_option(baseline_id)
                page.locator("#candidate-evaluation").select_option(candidate_id)
                page.locator("#baseline-variant").select_option(baseline_variant["name"])
                page.locator("#candidate-variant").select_option(candidate_variant["name"])
                page.locator("#compare-button").click()
                expect(page.locator("#comparison-result")).to_be_visible()
                expected_statuses = {
                    "invoice-number": "退步",
                    "total-due": "改进",
                    "currency": "持平",
                    "sensitive-case": "退步",
                }
                for case_id, status in expected_statuses.items():
                    sample = page.locator(f'#comparison-cases .comparison-case[data-case-id="{case_id}"]')
                    expect(sample).to_have_count(1)
                    expect(sample.locator(".comparison-summary")).to_contain_text(status)

                page.locator("#change-filter").select_option("new_pass")
                expect(page.locator('#comparison-cases .comparison-case[data-case-id="total-due"]')).to_have_count(1)
                expect(page.locator("#comparison-cases .comparison-case")).to_have_count(1)
                page.locator("#change-filter").select_option("new_failure")
                new_failure = page.locator('#comparison-cases .comparison-case[data-case-id="invoice-number"]')
                expect(new_failure).to_have_count(1)
                expect(new_failure.locator(".badge.new-failure")).to_have_text("新增失败")
                expect(page.locator('#comparison-cases .comparison-case[data-case-id="sensitive-case"]')).to_have_count(1)
                expect(page.locator("#comparison-cases .comparison-case")).to_have_count(2)
                page.locator("#change-filter").select_option("all")

                export_control = page.locator(EXPORT_CONTROL)
                export_href = export_control.get_attribute("href")
                assert export_href, "新增回归下载控件没有目标地址"
                assert urlparse(export_href).path == EXPORT_PATH, export_href
                with page.expect_download() as download_info:
                    export_control.click()
                download = download_info.value
                assert download.suggested_filename.endswith(".jsonl"), download.suggested_filename
                downloaded_path = output / "new-regressions.jsonl"
                download.save_as(str(downloaded_path))

                downloaded_cases = [
                    json.loads(line)
                    for line in downloaded_path.read_text(encoding="utf-8").splitlines()
                    if line.strip()
                ]
                downloaded_ids = [case["id"] for case in downloaded_cases]
                assert downloaded_ids == ["invoice-number"], downloaded_cases
                assert downloaded_cases[0] == candidate_rows["invoice-number"]["case"], downloaded_cases[0]
                assert downloaded_cases[0]["custom_metadata"] == {"suite": "release-check", "priority": 2}
                downloaded_text = downloaded_path.read_text(encoding="utf-8")
                assert "not-A-17" not in downloaded_text, downloaded_text
                assert "fixture-value-not-for-export" not in downloaded_text, downloaded_text
                assert "sensitive-case" not in downloaded_text, downloaded_text

                page.goto(base_url + "/#dataset-import", wait_until="networkidle")
                page.locator("#dataset-file").set_input_files(str(downloaded_path))
                expect(page.locator("#preview-import-button")).to_be_enabled()
                page.locator("#id-column").select_option("id")
                page.locator("#question-column").select_option("input")
                page.locator("#expected-column").select_option("expected")
                page.locator("#preview-import-button").click()
                expect(page.locator("#import-preview-summary")).to_contain_text("1 条可导入")
                expect(page.locator("#import-preview-summary")).to_contain_text("0 行有问题")
                expect(page.locator("#import-preview-table tr")).to_have_count(1)
                page.locator("#dataset-name").fill("回归复测集 - invoice-number")
                page.locator("#save-import-button").click()
                expect(page.locator("#import-results")).to_be_visible()
                expect(page.locator("#import-result-summary")).to_contain_text("已保存 1 条样本")

                imported_dataset_cards = page.locator("#imported-datasets .imported-dataset-item")
                expect(imported_dataset_cards).to_have_count(1)
                dataset_download_control = imported_dataset_cards.locator("a[download]")
                dataset_download_href = dataset_download_control.get_attribute("href")
                assert dataset_download_href, "已保存评测集没有正式 JSONL 下载链接"
                dataset_download_pathname = urlparse(dataset_download_href).path
                dataset_id_match = re.fullmatch(
                    r"/api/dataset-import/datasets/([0-9a-fA-F-]{36})\.jsonl",
                    dataset_download_pathname,
                )
                assert dataset_id_match, dataset_download_href
                imported_dataset_id = dataset_id_match.group(1)
                persisted_download_path = output / "saved-regression-dataset.jsonl"
                with page.expect_download() as dataset_download_info:
                    dataset_download_control.click()
                persisted_download = dataset_download_info.value
                assert persisted_download.suggested_filename.endswith(".jsonl"), persisted_download.suggested_filename
                persisted_download.save_as(str(persisted_download_path))

                persisted_dataset_cases = [
                    json.loads(line)
                    for line in persisted_download_path.read_text(encoding="utf-8").splitlines()
                    if line.strip()
                ]
                persisted_dataset_ids = [case["id"] for case in persisted_dataset_cases]
                assert persisted_dataset_ids == downloaded_ids, persisted_dataset_cases
                assert persisted_dataset_cases[0]["input"] == downloaded_cases[0]["input"]
                assert persisted_dataset_cases[0]["expected"] == downloaded_cases[0]["expected"]
                persisted_dataset_text = persisted_download_path.read_text(encoding="utf-8")
                assert "not-A-17" not in persisted_dataset_text, persisted_dataset_text
                assert "fixture-value-not-for-export" not in persisted_dataset_text, persisted_dataset_text
                assert "sensitive-case" not in persisted_dataset_text, persisted_dataset_text

                rerun = run_cli_evaluation(
                    "export-rerun", TEMPLATES["rerun"], persisted_download_path, config_path,
                    environment, output, args.timeout,
                )
                assert rerun["selected_case_ids"] == persisted_dataset_ids, rerun
                rerun_evaluation = load_generated_evaluation(rerun, storage)
                rerun_rows = rows_by_case(rerun_evaluation, "rerun", persisted_dataset_ids)
                rerun_row = rerun_rows["invoice-number"]
                assert rerun_row["response"] == "A-17", rerun_row
                assert rerun_row["passed"] is True, rerun_row

                results_href = page.locator("#results-link").get_attribute("href")
                assert results_href, "保存结果没有工作台回载链接"
                results_query = parse_qs(urlparse(results_href).query)
                assert results_query.get("dataset_import") == [imported_dataset_id], results_href
                page.locator("#results-link").click()
                expect(page.locator("#case-count")).to_have_text("1")
                expect(page.locator("#config-summary")).to_contain_text("已载入导入数据集（1 条）")
                case_checkboxes = page.locator("#case-list input[type='checkbox']")
                expect(case_checkboxes).to_have_count(1)
                reloaded_case_ids = [case_checkboxes.nth(index).get_attribute("value")
                                     for index in range(case_checkboxes.count())]
                assert reloaded_case_ids == downloaded_ids, reloaded_case_ids
                expect(page.locator("#case-invoice-number")).to_be_checked()
                expect(page.locator("#case-list input[type='checkbox']:checked")).to_have_count(1)

                expected_requests = [
                    {"variant": variant, "case_id": case_id}
                    for variant in ("baseline", "candidate") for case_id in CASE_IDS
                ] + [{"variant": "rerun", "case_id": "invoice-number"}]
                assert provider_requests == expected_requests, provider_requests
                assert not page_errors, page_errors
                assert not console_errors, console_errors
                assert not http_5xx, http_5xx

                screenshot_path = output / "browser-success.png"
                page.screenshot(path=str(screenshot_path), full_page=True)
                summary = {
                    "result": "PASS",
                    "artifacts": str(output),
                    "backend": DEMO_BACKEND_LABEL,
                    "model_quality_validated": False,
                    "baseline_evaluation_id": baseline_id,
                    "candidate_evaluation_id": candidate_id,
                    "download_endpoint": EXPORT_PATH,
                    "downloaded_case_ids": downloaded_ids,
                    "persisted_dataset_download_endpoint": dataset_download_pathname,
                    "persisted_dataset_downloaded_case_ids": persisted_dataset_ids,
                    "persisted_dataset_id": imported_dataset_id,
                    "imported_dataset_case_ids": reloaded_case_ids,
                    "imported_dataset_load_url": page.url,
                    "rerun_evaluation_id": rerun["evaluation_id"],
                    "rerun_case_passed": rerun_row["passed"],
                    "provider_requests": provider_requests,
                    "browser_screenshot": str(screenshot_path),
                    "page_errors": page_errors,
                    "console_errors": console_errors,
                    "http_5xx": http_5xx,
                }
                (output / "summary.json").write_text(
                    json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
                )
            except Exception:
                if page and not page.is_closed():
                    try:
                        page.screenshot(path=str(output / "browser-failure.png"), full_page=True)
                    except Exception:
                        pass
                raise
            finally:
                browser.close()
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    except Exception as error:
        summary.update({
            "error": repr(error),
            "page_errors": page_errors,
            "console_errors": console_errors,
            "http_5xx": http_5xx,
            "provider_requests": provider_requests,
        })
        (output / "summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
        )
        raise
    finally:
        stop_process(server)
        provider.shutdown()
        provider.server_close()
        provider_thread.join(timeout=5)


if __name__ == "__main__":
    main()
