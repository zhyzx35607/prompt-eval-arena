"""离线运行 CLI、API 与浏览器，验证业务场景成绩汇总。"""

import argparse
import csv
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import urlopen


ROOT = Path(__file__).resolve().parents[1]
MODEL = "offline-scenario-scorecard-smoke"
TEMPLATE_NAME = "Scenario Scorecard"
PASS_CASE = "scorecard-pass"
EXPRESSION_FAILURE = "scorecard-expression-failure"
FACT_FAILURE_ONE = "scorecard-fact-failure-one"
FACT_EXECUTION_ERROR = "scorecard-fact-execution-error"
EXECUTION_ERROR = "scorecard-execution-error"
EXPRESSION_TAG = "中文表达"
FACT_TAG = "事实准确"


class ChineseArgumentParser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        kwargs["add_help"] = False
        super().__init__(*args, **kwargs)
        self.add_argument("-h", "--help", action="help", help="显示此帮助信息并退出")


def free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def fixture_response(prompt: str) -> str:
    if f"CASE: {PASS_CASE}" in prompt:
        return "中文表达与事实准确 CASE: scorecard-pass"
    if f"CASE: {EXPRESSION_FAILURE}" in prompt:
        return "表达需要改进 CASE: scorecard-expression-failure"
    if f"CASE: {FACT_FAILURE_ONE}" in prompt:
        return "事实错误一 CASE: scorecard-fact-failure-one"
    if any(f"CASE: {case_id}" in prompt for case_id in (EXECUTION_ERROR, FACT_EXECUTION_ERROR)):
        raise RuntimeError("Fixture execution error should be returned as HTTP 400")
    raise ValueError(f"Fixture received an unknown case prompt: {prompt!r}")


def start_provider_fixture() -> tuple[ThreadingHTTPServer, threading.Thread]:
    class ProviderHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            if self.path != "/v1/chat/completions":
                self.send_error(404)
                return
            with self.server.request_count_lock:
                self.server.request_count += 1
            try:
                length = int(self.headers.get("Content-Length", "0"))
                request = json.loads(self.rfile.read(length))
                prompt = request["messages"][0]["content"]
                if any(
                    f"CASE: {case_id}" in prompt
                    for case_id in (EXECUTION_ERROR, FACT_EXECUTION_ERROR)
                ):
                    body = json.dumps({"error": {"message": "fixture execution error"}}).encode("utf-8")
                    self.send_response(400)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                answer = fixture_response(prompt)
            except (KeyError, IndexError, TypeError, ValueError, json.JSONDecodeError) as error:
                self.send_error(400, str(error))
                return
            response = json.dumps({
                "choices": [{"message": {"role": "assistant", "content": answer}}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            }, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response)

        def log_message(self, _format, *_args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), ProviderHandler)
    server.request_count = 0
    server.request_count_lock = threading.Lock()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def wait_for_server(url: str, process: subprocess.Popen, log_path: Path, timeout: int) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            log = log_path.read_text(encoding="utf-8", errors="replace")
            raise RuntimeError(f"Local app exited early\n{log}")
        try:
            with urlopen(url, timeout=1):
                return
        except (OSError, URLError):
            time.sleep(0.2)
    raise TimeoutError(f"Timed out waiting for local app: {url}")


def run_evaluation(
    environment: dict[str, str], config_path: Path, cases_path: Path, timeout: int,
) -> dict:
    command = [sys.executable, "-m", "prompt_arena.cli", "run", "--config", str(config_path),
               "--cases-file", str(cases_path), "--template", TEMPLATE_NAME]
    completed = subprocess.run(command, cwd=ROOT, env=environment, capture_output=True,
                               text=True, encoding="utf-8", timeout=timeout, check=False)
    if completed.returncode:
        raise RuntimeError(
            f"CLI evaluation failed: {' '.join(command)}\n{completed.stdout}\n{completed.stderr}"
        )
    try:
        return json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError(
            f"CLI did not return valid JSON:\n{completed.stdout}\n{completed.stderr}"
        ) from error


def request_json(url: str) -> dict:
    with urlopen(url, timeout=5) as response:
        return json.loads(response.read().decode("utf-8"))


def stop_process(process: subprocess.Popen | None) -> None:
    if process is None or process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def redact_service_log(raw_path: Path, redacted_path: Path) -> None:
    text = raw_path.read_text(encoding="utf-8", errors="replace") if raw_path.exists() else ""
    text = re.sub(
        r"(?i)(authorization\s*[:=]\s*(?:bearer\s+)?)[^\s,;]+",
        r"\1[REDACTED]",
        text,
    )
    text = re.sub(
        r"(?i)(api[_-]?key|access[_-]?token|secret)(\s*[:=]\s*)[^\s,;]+",
        r"\1\2[REDACTED]",
        text,
    )
    redacted_path.write_text(text, encoding="utf-8")
    raw_path.unlink(missing_ok=True)


def check_scorecard_api(base_url: str, evaluation_id: str) -> dict:
    query = urlencode({"variant_name": TEMPLATE_NAME})
    payload = request_json(
        f"{base_url}/api/experiment-scorecards/evaluations/{evaluation_id}?{query}"
    )
    overall = payload["overall"]
    assert overall["sample_count"] == 5, overall
    assert overall["passed_samples"] == 1, overall
    assert overall["failed_samples"] == 4, overall
    assert overall["pass_rate"] == 0.2, overall
    assert overall["judging_failure_samples"] == 2, overall
    assert overall["execution_error_samples"] == 2, overall

    dimensions = {dimension["name"]: dimension for dimension in payload["dimensions"]}
    assert set(dimensions) == {EXPRESSION_TAG, FACT_TAG, "未分类"}, dimensions
    assert dimensions[EXPRESSION_TAG]["sample_count"] == 2, dimensions[EXPRESSION_TAG]
    assert dimensions[EXPRESSION_TAG]["passed_samples"] == 1, dimensions[EXPRESSION_TAG]
    assert dimensions[EXPRESSION_TAG]["failed_samples"] == 1, dimensions[EXPRESSION_TAG]
    assert dimensions[EXPRESSION_TAG]["pass_rate"] == 0.5, dimensions[EXPRESSION_TAG]
    assert set(dimensions[EXPRESSION_TAG]["case_ids"]) == {PASS_CASE, EXPRESSION_FAILURE}
    assert dimensions[FACT_TAG]["sample_count"] == 3, dimensions[FACT_TAG]
    assert dimensions[FACT_TAG]["passed_samples"] == 1, dimensions[FACT_TAG]
    assert dimensions[FACT_TAG]["failed_samples"] == 2, dimensions[FACT_TAG]
    assert dimensions[FACT_TAG]["judging_failure_samples"] == 1, dimensions[FACT_TAG]
    assert dimensions[FACT_TAG]["execution_error_samples"] == 1, dimensions[FACT_TAG]
    assert dimensions[FACT_TAG]["pass_rate"] == round(1 / 3, 4), dimensions[FACT_TAG]
    assert set(dimensions[FACT_TAG]["case_ids"]) == {
        PASS_CASE, FACT_FAILURE_ONE, FACT_EXECUTION_ERROR,
    }
    assert dimensions["未分类"]["case_ids"] == [EXECUTION_ERROR], dimensions["未分类"]
    assert dimensions["未分类"]["pass_rate"] == 0.0, dimensions["未分类"]
    assert dimensions["未分类"]["failed_samples"] == 1, dimensions["未分类"]
    assert dimensions["未分类"]["execution_error_samples"] == 1, dimensions["未分类"]

    samples = {sample["case_id"]: sample for sample in payload["samples"]}
    assert samples[PASS_CASE]["passed"] is True
    assert set(samples[PASS_CASE]["tags"]) == {EXPRESSION_TAG, FACT_TAG}
    assert samples[EXPRESSION_FAILURE]["passed"] is False
    assert samples[EXPRESSION_FAILURE]["failed_checks"]
    assert samples[FACT_FAILURE_ONE]["passed"] is False
    assert samples[FACT_FAILURE_ONE]["failed_checks"]
    for case_id in (EXECUTION_ERROR, FACT_EXECUTION_ERROR):
        assert samples[case_id]["error"]
        assert samples[case_id]["passed"] is False
    return payload


def check_export_csv(csv_path: Path, expected_groups: dict[str, dict[str, str]]) -> dict:
    assert csv_path.read_bytes().startswith(b"\xef\xbb\xbf"), "CSV is missing its UTF-8 BOM"
    with csv_path.open(encoding="utf-8-sig", newline="") as csv_file:
        reader = csv.DictReader(csv_file)
        rows = list(reader)
        fieldnames = reader.fieldnames or []
    assert "业务场景" in fieldnames, fieldnames
    assert len(rows) == len(expected_groups), rows
    rows_by_tag = {row["业务场景"]: row for row in rows}
    assert set(rows_by_tag) == set(expected_groups), rows_by_tag
    for tag, expected in expected_groups.items():
        row = rows_by_tag[tag]
        for column, value in expected.items():
            assert row[column] == value, {"tag": tag, "column": column, "row": row}
    return {"headers": fieldnames, "rows": len(rows), "scenarios": sorted(rows_by_tag)}


def main() -> None:
    parser = ChineseArgumentParser(description=__doc__)
    parser.add_argument("--timeout", type=int, default=30, help="每项检查等待的秒数")
    args = parser.parse_args()
    if args.timeout <= 0:
        parser.error("--timeout 必须大于零")

    default_parent = Path(os.environ.get("TMPDIR") or tempfile.gettempdir())
    output = (default_parent / "scenario-scorecard-smoke").resolve()
    output.mkdir(parents=True, exist_ok=True)
    storage = output / "results"
    templates = output / "templates"
    storage.mkdir(exist_ok=True)
    templates.mkdir(exist_ok=True)
    cases_path = output / "cases.jsonl"
    config_path = output / "config.json"
    template_path = templates / "scenario_scorecard.txt"
    raw_log_path = output / "service.log.raw"
    redacted_log_path = output / "service.log.redacted"
    screenshot_path = output / "scenario-scorecard.png"
    overview_screenshot_path = output / "scenario-scorecard-all.png"
    details_screenshot_path = output / "scenario-scorecard-details.png"
    csv_path = output / "scenario-scorecard.csv"
    all_csv_path = output / "scenario-scorecard-all.csv"

    cases = [
        {
            "id": PASS_CASE,
            "input": {"text": f"CASE: {PASS_CASE}"},
            "tags": [EXPRESSION_TAG, FACT_TAG],
            "checks": [
                {"type": "contains", "expected": "中文表达与事实准确"},
                {"type": "contains", "expected": f"CASE: {PASS_CASE}"},
            ],
        },
        {
            "id": EXPRESSION_FAILURE,
            "input": {"text": f"CASE: {EXPRESSION_FAILURE}"},
            "tags": [EXPRESSION_TAG],
            "checks": [{"type": "contains", "expected": "表达正确"}],
        },
        {
            "id": FACT_FAILURE_ONE,
            "input": {"text": f"CASE: {FACT_FAILURE_ONE}"},
            "tags": [FACT_TAG],
            "checks": [{"type": "contains", "expected": "事实正确"}],
        },
        {
            "id": FACT_EXECUTION_ERROR,
            "input": {"text": f"CASE: {FACT_EXECUTION_ERROR}"},
            "tags": [FACT_TAG],
            "checks": [{"type": "contains", "expected": "事实正确"}],
        },
        {
            "id": EXECUTION_ERROR,
            "input": {"text": f"CASE: {EXECUTION_ERROR}"},
            "checks": [{"type": "contains", "expected": "不会收到回答"}],
        },
    ]
    cases_path.write_text(
        "".join(json.dumps(case, ensure_ascii=False) + "\n" for case in cases), encoding="utf-8",
    )
    template_path.write_text("Offline scenario scorecard fixture\n{{input.text}}\n", encoding="utf-8")

    provider, provider_thread = start_provider_fixture()
    app_port = free_port()
    config_path.write_text(json.dumps({
        "cases": str(cases_path),
        "templates_dir": str(templates),
        "storage_dir": str(storage),
        "failure_workbench_dir": str(output / "failure-workbench"),
        "provider": {
            "type": "openai-compatible",
            "base_url": f"http://127.0.0.1:{provider.server_port}/v1",
            "model": MODEL,
            "timeout": args.timeout,
        },
        "server": {"host": "127.0.0.1", "port": app_port},
    }, ensure_ascii=False, indent=2), encoding="utf-8")

    environment = os.environ.copy()
    environment.pop("OPENAI_API_KEY", None)
    environment.pop("OPENAI_BASE_URL", None)
    environment["PYTHONPATH"] = str(ROOT / "src") + (
        os.pathsep + environment["PYTHONPATH"] if environment.get("PYTHONPATH") else ""
    )
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    environment["TMPDIR"] = str(output)
    app_process = None
    summary = {}
    try:
        run = run_evaluation(environment, config_path, cases_path, args.timeout)
        evaluation_id = run["evaluation_id"]
        evaluation_path = storage / f"{evaluation_id}.json"
        evaluation_bytes = evaluation_path.read_bytes()
        evaluation_sha256 = hashlib.sha256(evaluation_bytes).hexdigest()
        model_requests_after_evaluation = provider.request_count
        assert model_requests_after_evaluation == len(cases), model_requests_after_evaluation
        evaluation = json.loads(evaluation_bytes)
        assert evaluation["id"] == evaluation_id
        assert evaluation["model"] == MODEL
        assert run["selected_case_ids"] == [case["id"] for case in cases]
        assert evaluation["selected_case_ids"] == [case["id"] for case in cases]
        variant = next(item for item in evaluation["variants"] if item["name"] == TEMPLATE_NAME)
        assert len(variant["rows"]) == len(cases), variant["rows"]
        rows = {row["case_id"]: row for row in variant["rows"]}
        assert len(rows) == len(variant["rows"]), "Evaluation contains duplicate case IDs"
        assert set(rows) == {case["id"] for case in cases}, rows
        assert all(check["passed"] for check in rows[PASS_CASE]["checks"]), rows[PASS_CASE]
        for case_id in (EXPRESSION_FAILURE, FACT_FAILURE_ONE):
            assert not rows[case_id].get("error"), rows[case_id]
            assert any(not check["passed"] for check in rows[case_id]["checks"]), rows[case_id]
        assert rows[EXECUTION_ERROR].get("error"), rows[EXECUTION_ERROR]

        with raw_log_path.open("wb") as log_file:
            app_process = subprocess.Popen(
                [sys.executable, "-m", "prompt_arena.cli", "serve", "--config", str(config_path)],
                cwd=ROOT, env=environment, stdout=log_file, stderr=subprocess.STDOUT,
            )
            base_url = f"http://127.0.0.1:{app_port}"
            wait_for_server(base_url + "/", app_process, raw_log_path, args.timeout)
            scorecard = check_scorecard_api(base_url, evaluation_id)
            evaluation_unchanged_after_view = evaluation_path.read_bytes() == evaluation_bytes
            assert evaluation_unchanged_after_view, (
                "Reading the scorecard report changed the saved evaluation JSON"
            )
            browser_errors = []
            from playwright.sync_api import expect, sync_playwright

            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                try:
                    page = browser.new_page(viewport={"width": 1440, "height": 1000})
                    page.on("pageerror", lambda error: browser_errors.append(str(error)))
                    page.on("console", lambda message: browser_errors.append(
                        f"console.error: {message.text}"
                    ) if message.type == "error" else None)
                    page.on("response", lambda response: browser_errors.append(
                        f"HTTP {response.status}: {response.url}"
                    ) if response.status >= 500 else None)
                    page.goto(f"{base_url}/#evaluation={evaluation_id}", wait_until="networkidle")
                    expect(page.locator("#results-section")).to_be_visible(
                        timeout=args.timeout * 1000
                    )
                    dimensions = page.locator("#scorecard-content [data-scorecard-dimension]")
                    expect(dimensions).to_have_count(3, timeout=args.timeout * 1000)
                    table_rows = page.locator("#tag-aggregation-rows tr[data-model][data-tag]")
                    expect(table_rows).to_have_count(3, timeout=args.timeout * 1000)
                    unclassified_row = page.locator(
                        '#tag-aggregation-rows tr[data-model][data-tag="未分类"]'
                    )
                    expect(unclassified_row).to_contain_text("执行错误 1")
                    page.screenshot(path=str(overview_screenshot_path), full_page=True)

                    page.locator(
                        f'#scorecard-content [data-scorecard-dimension="{EXPRESSION_TAG}"]'
                    ).click()
                    expression_samples = page.locator("#scorecard-content .scorecard-sample")
                    expect(expression_samples).to_have_count(2)
                    page.locator(
                        f'.scorecard-inspect[data-case-id="{EXPRESSION_FAILURE}"]'
                    ).click()
                    expect(page.locator("#inspect-case")).to_have_value(EXPRESSION_FAILURE)
                    expect(page.locator("#answer-grid")).to_contain_text("表达需要改进")

                    page.locator(
                        f'#scorecard-content [data-scorecard-dimension="{FACT_TAG}"]'
                    ).click()
                    fact_samples = page.locator("#scorecard-content .scorecard-sample")
                    expect(fact_samples).to_have_count(3)
                    page.locator(
                        f'.scorecard-inspect[data-case-id="{FACT_FAILURE_ONE}"]'
                    ).click()
                    expect(page.locator("#inspect-case")).to_have_value(FACT_FAILURE_ONE)
                    expect(page.locator("#answer-grid")).to_contain_text("事实错误一")
                    page.screenshot(path=str(details_screenshot_path), full_page=True)

                    with page.expect_download() as download_info:
                        page.locator("#tag-aggregation-export-csv").click()
                    download_info.value.save_as(str(all_csv_path))
                    all_csv_summary = check_export_csv(all_csv_path, {
                        EXPRESSION_TAG: {
                            "当前样本数": "2",
                            "当前通过率": "50.0%",
                            "当前通过样本数": "1",
                            "当前失败样本数": "1",
                            "当前判分失败样本数": "1",
                            "当前执行错误样本数": "0",
                        },
                        FACT_TAG: {
                            "当前样本数": "3",
                            "当前通过率": "33.3%",
                            "当前通过样本数": "1",
                            "当前失败样本数": "2",
                            "当前判分失败样本数": "1",
                            "当前执行错误样本数": "1",
                        },
                        "未分类": {
                            "当前样本数": "1",
                            "当前通过率": "0.0%",
                            "当前通过样本数": "0",
                            "当前失败样本数": "1",
                            "当前判分失败样本数": "0",
                            "当前执行错误样本数": "1",
                        },
                    })
                    evaluation_unchanged_after_all_scenarios_export = (
                        evaluation_path.read_bytes() == evaluation_bytes
                    )
                    assert evaluation_unchanged_after_all_scenarios_export, (
                        "CSV export changed the saved evaluation JSON"
                    )

                    page.locator(
                        f'#tag-aggregation-rows .tag-aggregation-tag[data-tag="{FACT_TAG}"]'
                    ).click()
                    table_rows = page.locator("#tag-aggregation-rows tr[data-model][data-tag]")
                    expect(page.locator("#tag-aggregation-tag")).to_have_value(FACT_TAG)
                    expect(table_rows).to_have_count(1, timeout=args.timeout * 1000)
                    expect(table_rows.first).to_have_attribute("data-tag", FACT_TAG)
                    case_details = table_rows.first.locator(".tag-aggregation-case-details")
                    case_details.locator("summary").click()
                    inspect_link = case_details.locator(
                        f'.tag-aggregation-inspect[data-case-id="{FACT_FAILURE_ONE}"]'
                    )
                    expect(inspect_link).to_be_visible()
                    page.screenshot(path=str(screenshot_path), full_page=True)
                    inspect_link.click()
                    expect(page.locator("#inspect-case")).to_have_value(FACT_FAILURE_ONE)
                    expect(page.locator("#answer-grid")).to_contain_text("事实错误一")

                    with page.expect_download() as download_info:
                        page.locator("#tag-aggregation-export-csv").click()
                    download_info.value.save_as(str(csv_path))
                    csv_summary = check_export_csv(csv_path, {
                        FACT_TAG: {
                            "当前样本数": "3",
                            "当前通过率": "33.3%",
                            "当前通过样本数": "1",
                            "当前失败样本数": "2",
                            "当前判分失败样本数": "1",
                            "当前执行错误样本数": "1",
                        },
                    })
                    evaluation_unchanged_after_filtered_export_and_details = (
                        evaluation_path.read_bytes() == evaluation_bytes
                    )
                    assert evaluation_unchanged_after_filtered_export_and_details, (
                        "CSV export changed the saved evaluation JSON"
                    )
                    assert provider.request_count == model_requests_after_evaluation, (
                        "Viewing, filtering, or exporting re-called the model"
                    )
                    assert not browser_errors, browser_errors
                finally:
                    browser.close()

            summary = {
                "evaluation_id": evaluation_id,
                "selected_case_ids": run["selected_case_ids"],
                "overall": scorecard["overall"],
                "dimensions": {
                    name: {
                        "sample_count": dimension["sample_count"],
                        "passed_samples": dimension["passed_samples"],
                        "failed_samples": dimension["failed_samples"],
                        "pass_rate": dimension["pass_rate"],
                        "judging_failure_samples": dimension["judging_failure_samples"],
                        "execution_error_samples": dimension["execution_error_samples"],
                    }
                    for name, dimension in (
                        (dimension["name"], dimension) for dimension in scorecard["dimensions"]
                    )
                },
                "browser": "passed",
                "provider_model_requests_during_evaluation": model_requests_after_evaluation,
                "provider_model_requests_during_view_and_export": (
                    provider.request_count - model_requests_after_evaluation
                ),
                "evaluation_record_unchanged": {
                    "after_scorecard_view": evaluation_unchanged_after_view,
                    "after_all_scenarios_csv_export": (
                        evaluation_unchanged_after_all_scenarios_export
                    ),
                    "after_filtered_export_and_details": (
                        evaluation_unchanged_after_filtered_export_and_details
                    ),
                },
                "evaluation_sha256_before_view_and_export": evaluation_sha256,
                "evaluation_sha256_after_view_and_export": hashlib.sha256(
                    evaluation_path.read_bytes()
                ).hexdigest(),
                "legacy_case_without_tags": EXECUTION_ERROR,
                "details_navigation": {
                    EXPRESSION_TAG: EXPRESSION_FAILURE,
                    FACT_TAG: FACT_FAILURE_ONE,
                },
                "all_scenarios_csv": all_csv_summary,
                "csv": csv_summary,
                "browser_errors": browser_errors,
                "artifacts": {
                    "evaluation": str(evaluation_path),
                    "screenshot": str(screenshot_path) if screenshot_path.exists() else None,
                    "overview_screenshot": str(overview_screenshot_path),
                    "details_screenshot": str(details_screenshot_path),
                    "csv": str(csv_path) if csv_path.exists() else None,
                    "all_scenarios_csv": str(all_csv_path) if all_csv_path.exists() else None,
                    "service_log": str(redacted_log_path),
                },
            }
    finally:
        stop_process(app_process)
        redact_service_log(raw_log_path, redacted_log_path)
        provider.shutdown()
        provider.server_close()
        provider_thread.join(timeout=5)

    summary_path = output / "summary.json"
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Artifacts: {output}")
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
