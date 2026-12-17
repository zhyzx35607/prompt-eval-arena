"""在本地真实网页中核验 CLI 生成的已保存评测差异。"""

import argparse
import csv
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from urllib.error import URLError
from urllib.request import urlopen


ROOT = Path(__file__).resolve().parents[1]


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
    if "CASE: shared-answer" in prompt:
        result = "candidate" if "Fixture mode: candidate" in prompt else "baseline"
    elif "CASE: baseline-only" in prompt:
        result = "baseline-only"
    elif "CASE: candidate-only" in prompt:
        result = "candidate-only"
    else:
        raise ValueError(f"Fixture received an unknown case prompt: {prompt!r}")
    return json.dumps({"result": result}, ensure_ascii=False)


def start_provider_fixture():
    class ProviderHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            if self.path != "/v1/chat/completions":
                self.send_error(404)
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                request = json.loads(self.rfile.read(length))
                prompt = request["messages"][0]["content"]
                answer = fixture_response(prompt)
            except (KeyError, IndexError, TypeError, ValueError, json.JSONDecodeError) as error:
                self.send_error(400, str(error))
                return
            response = json.dumps({
                "choices": [{"message": {"role": "assistant", "content": answer}}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            }).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response)

        def log_message(self, _format, *_args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", free_port()), ProviderHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def wait_for_server(url: str, process: subprocess.Popen, log_path: Path, timeout: int) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            log = log_path.read_text(encoding="utf-8", errors="replace")
            raise RuntimeError(f"本地应用提前退出\n{log}")
        try:
            with urlopen(url, timeout=1):
                return
        except (OSError, URLError):
            time.sleep(0.2)
    raise TimeoutError(f"等待本地应用启动超时：{url}")


def run_evaluation(environment: dict[str, str], config_path: Path, template: str,
                   case_ids: list[str], timeout: int) -> dict:
    command = [sys.executable, "-m", "prompt_arena.cli", "run", "--config", str(config_path),
               "--template", template]
    for case_id in case_ids:
        command.extend(("--case-id", case_id))
    completed = subprocess.run(command, cwd=ROOT, env=environment, capture_output=True,
                               text=True, timeout=timeout, check=False)
    if completed.returncode:
        raise RuntimeError(f"CLI 评测运行失败：{' '.join(command)}\n{completed.stdout}\n{completed.stderr}")
    try:
        return json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError(f"CLI 未返回有效 JSON：{completed.stdout}\n{completed.stderr}") from error


def run_comparison(environment: dict[str, str], config_path: Path, baseline: dict,
                   candidate: dict, baseline_variant: str, candidate_variant: str,
                   output: Path, timeout: int) -> tuple[dict, list[dict[str, str]], str]:
    command = [sys.executable, "-m", "prompt_arena.cli", "evaluation", "compare",
               "--config", str(config_path), "--baseline-id", baseline["evaluation_id"],
               "--candidate-id", candidate["evaluation_id"], "--baseline-variant", baseline_variant,
               "--candidate-variant", candidate_variant]
    completed = subprocess.run(command, cwd=ROOT, env=environment, capture_output=True,
                               text=True, timeout=timeout, check=False)
    if completed.returncode:
        raise RuntimeError(f"CLI JSON 对比失败：{' '.join(command)}\n{completed.stdout}\n{completed.stderr}")
    try:
        comparison = json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError(f"CLI 未返回有效对比 JSON：{completed.stdout}\n{completed.stderr}") from error
    (output / "cli-comparison.json").write_text(completed.stdout, encoding="utf-8")

    csv_path = output / "cli-comparison.csv"
    csv_command = [*command, "--format", "csv", "--output", str(csv_path)]
    completed = subprocess.run(csv_command, cwd=ROOT, env=environment, capture_output=True,
                               text=True, timeout=timeout, check=False)
    if completed.returncode:
        raise RuntimeError(f"CLI CSV 对比失败：{' '.join(csv_command)}\n{completed.stdout}\n{completed.stderr}")
    try:
        csv_status = json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError(f"CLI 未返回有效 CSV 状态：{completed.stdout}\n{completed.stderr}") from error
    if csv_status.get("status") != "comparable" or not csv_path.is_file():
        raise AssertionError(f"CLI CSV 导出状态异常：{csv_status}")
    with csv_path.open(encoding="utf-8-sig", newline="") as csv_file:
        reader = csv.DictReader(csv_file)
        if not reader.fieldnames or "候选回答" not in reader.fieldnames:
            raise AssertionError(f"CLI CSV 缺少预期列：{reader.fieldnames}")
        csv_rows = list(reader)

    markdown_path = output / "cli-comparison.md"
    markdown_command = [*command, "--format", "markdown", "--output", str(markdown_path)]
    completed = subprocess.run(markdown_command, cwd=ROOT, env=environment, capture_output=True,
                               text=True, timeout=timeout, check=False)
    if completed.returncode:
        raise RuntimeError(
            f"CLI Markdown 对比失败：{' '.join(markdown_command)}\n{completed.stdout}\n{completed.stderr}"
        )
    try:
        markdown_status = json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError(
            f"CLI 未返回有效 Markdown 状态：{completed.stdout}\n{completed.stderr}"
        ) from error
    if markdown_status.get("status") != "comparable" or not markdown_path.is_file():
        raise AssertionError(f"CLI Markdown 导出状态异常：{markdown_status}")
    markdown_report = markdown_path.read_text(encoding="utf-8")
    required_markdown = (
        "shared-answer", "共同样本", "改进", "baseline-only", "候选缺失", "移除样本",
        "candidate-only", "候选新增", "新增样本", "评分变化", "+50",
    )
    missing_markdown = [fragment for fragment in required_markdown if fragment not in markdown_report]
    if missing_markdown:
        raise AssertionError(f"CLI Markdown 报告缺少关键信息 {missing_markdown}：\n{markdown_report}")
    return comparison, csv_rows, markdown_report


def stop_process(process: subprocess.Popen | None) -> None:
    if process is None or process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def main(homepage_entry: bool = False) -> None:
    description = "从首页打开已保存评测并核验实验对比。" if homepage_entry else (
        "运行两次真实评测，通过对比 CLI 和实验对比页核验差异。"
    )
    parser = ChineseArgumentParser(description=description)
    parser.add_argument("--timeout", type=int, default=30, help="等待本地网页启动的秒数")
    parser.add_argument("--output", type=Path, help="保留生成评测、网页日志和摘要的目录")
    args = parser.parse_args()
    try:
        from playwright.sync_api import expect, sync_playwright
    except ModuleNotFoundError:
        parser.error("缺少 Playwright，请运行 uv run --with playwright python -m playwright install chromium")

    output = args.output.resolve() if args.output else Path(tempfile.mkdtemp(prefix="eval-run-diff-smoke-"))
    output.mkdir(parents=True, exist_ok=True)
    storage = output / "results"
    storage.mkdir(exist_ok=True)
    templates = output / "templates"
    templates.mkdir(exist_ok=True)
    cases_path = output / "cases.jsonl"
    log_path = output / "server.log"
    config_path = output / "config.json"
    case_definitions = [
        {"id": "shared-answer", "input": {"text": "CASE: shared-answer"},
         "checks": [{"type": "contains", "expected": "candidate"}, {"type": "json_parse"}]},
        {"id": "baseline-only", "input": {"text": "CASE: baseline-only"},
         "checks": [{"type": "contains", "expected": "baseline-only"}]},
        {"id": "candidate-only", "input": {"text": "CASE: candidate-only"},
         "checks": [{"type": "contains", "expected": "candidate-only"}]},
    ]
    cases_path.write_text("".join(json.dumps(case, ensure_ascii=False) + "\n" for case in case_definitions),
                          encoding="utf-8")
    (templates / "baseline.txt").write_text("Fixture mode: baseline\n{{input.text}}\n", encoding="utf-8")
    (templates / "candidate.txt").write_text("Fixture mode: candidate\n{{input.text}}\n", encoding="utf-8")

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
            "model": "offline-eval-run-diff-smoke",
        },
        "server": {"host": "127.0.0.1", "port": app_port},
    }, ensure_ascii=False, indent=2), encoding="utf-8")

    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(ROOT / "src") + (
        os.pathsep + environment["PYTHONPATH"] if environment.get("PYTHONPATH") else ""
    )
    app_process = None
    summary = {}
    try:
        baseline_run = run_evaluation(environment, config_path, "Baseline",
                                      ["shared-answer", "baseline-only"], args.timeout)
        candidate_run = run_evaluation(environment, config_path, "Candidate",
                                       ["shared-answer", "candidate-only"], args.timeout)
        evaluation_paths = [storage / f"{run['evaluation_id']}.json" for run in (baseline_run, candidate_run)]
        evaluations = [json.loads(path.read_text(encoding="utf-8")) for path in evaluation_paths]
        source_hashes = [hashlib.sha256(path.read_bytes()).hexdigest() for path in evaluation_paths]
        assert all(not run["provider_errors"] for run in (baseline_run, candidate_run))
        assert [evaluation["selected_case_ids"] for evaluation in evaluations] == [
            ["shared-answer", "baseline-only"], ["shared-answer", "candidate-only"]
        ]

        baseline_rows = {row["case_id"]: row for row in evaluations[0]["variants"][0]["rows"]}
        candidate_rows = {row["case_id"]: row for row in evaluations[1]["variants"][0]["rows"]}
        shared_baseline = baseline_rows["shared-answer"]
        shared_candidate = candidate_rows["shared-answer"]
        assert shared_baseline["response"] == '{"result": "baseline"}'
        assert shared_candidate["response"] == '{"result": "candidate"}'
        assert [check["passed"] for check in shared_baseline["checks"]] == [False, True]
        assert [check["passed"] for check in shared_candidate["checks"]] == [True, True]
        assert baseline_rows["baseline-only"]["passed"] is True
        assert candidate_rows["candidate-only"]["passed"] is True

        sys.path.insert(0, str(ROOT / "src"))
        from prompt_eval_arena.experiment_compare import build_comparison

        variant_names = [evaluation["variants"][0]["name"] for evaluation in evaluations]
        comparison = build_comparison(evaluations[0], evaluations[1], *variant_names)
        assert [(sample["case_id"], sample["status"]) for sample in comparison["samples"]] == [
            ("shared-answer", "改进"), ("baseline-only", "移除样本"), ("candidate-only", "新增样本")
        ]
        cli_comparison, cli_csv_rows, _cli_markdown_report = run_comparison(
            environment, config_path, baseline_run, candidate_run,
            *variant_names, output, args.timeout,
        )
        assert cli_comparison["status"] == "comparable"
        assert cli_comparison["baseline"]["id"] == evaluations[0]["id"]
        assert cli_comparison["candidate"]["id"] == evaluations[1]["id"]
        assert cli_comparison["summary"]["improved_cases"] == 1
        assert [(sample["case_id"], sample["status"]) for sample in cli_comparison["samples"]] == [
            ("shared-answer", "改进"), ("baseline-only", "移除样本"), ("candidate-only", "新增样本")
        ]
        assert [row["样本编号"] for row in cli_csv_rows] == [
            "shared-answer", "baseline-only", "candidate-only"
        ]
        csv_by_case = {row["样本编号"]: row for row in cli_csv_rows}
        assert csv_by_case["shared-answer"]["变化"] == "改进"
        assert csv_by_case["shared-answer"]["基线评分"] == "50.0"
        assert csv_by_case["shared-answer"]["候选评分"] == "100.0"
        assert csv_by_case["shared-answer"]["评分变化"] == "50.0"
        assert csv_by_case["shared-answer"]["基线回答"] == shared_baseline["response"]
        assert csv_by_case["shared-answer"]["候选回答"] == shared_candidate["response"]
        assert csv_by_case["baseline-only"]["变化"] == "移除样本"
        assert csv_by_case["candidate-only"]["变化"] == "新增样本"

        with log_path.open("wb") as log_file:
            app_process = subprocess.Popen(
                [sys.executable, "-m", "prompt_arena.cli", "serve", "--config", str(config_path)],
                cwd=ROOT, env=environment, stdout=log_file, stderr=subprocess.STDOUT,
            )
            base_url = f"http://127.0.0.1:{app_port}"
            wait_for_server(base_url + "/", app_process, log_path, args.timeout)
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                try:
                    page = browser.new_page()
                    page_errors = []
                    page.on("console", lambda message: page_errors.append(message.text)
                            if message.type == "error" else None)
                    page.on("pageerror", lambda error: page_errors.append(str(error)))
                    page.on("response", lambda response: page_errors.append(
                        f"HTTP {response.status}: {response.url}"
                    ) if response.status >= 500 else None)
                    page.goto(base_url + "/", wait_until="networkidle")
                    evaluation_picker = page.locator("#saved-evaluation")
                    for evaluation, variant_name, expected_score in zip(
                        evaluations, variant_names, (75.0, 100.0)
                    ):
                        evaluation_picker.select_option(evaluation["id"])
                        page.locator("#load-evaluation").click()
                        expect(page.locator("#results-section")).to_be_visible(
                            timeout=args.timeout * 1000
                        )
                        expect(page.locator("#download-evaluation-jsonl-link")).to_have_attribute(
                            "href", f"/api/evaluations/{evaluation['id']}/export.jsonl",
                            timeout=args.timeout * 1000,
                        )
                        scorecard_response = page.request.get(
                            f"{base_url}/api/experiment-scorecards/evaluations/{evaluation['id']}"
                            f"?variant_name={variant_name}"
                        )
                        assert scorecard_response.status == 200, scorecard_response.text()
                        scorecard = scorecard_response.json()
                        assert scorecard["overall"]["score"] == expected_score, scorecard
                        expect(page.locator("#scorecard-content .scorecard-total > strong")).to_have_text(
                            f"{expected_score:g} / 100", timeout=args.timeout * 1000
                        )

                    if homepage_entry:
                        page.locator("#compare-baseline-evaluation").select_option(evaluations[0]["id"])
                        page.locator("#compare-candidate-evaluation").select_option(evaluations[1]["id"])
                        compare_button = page.locator("#compare-saved-evaluations")
                        expect(compare_button).to_be_enabled()
                        compare_button.click()
                        page.wait_for_url("**/experiment-compare.html?*")
                    else:
                        page.goto(base_url + "/experiment-compare.html", wait_until="networkidle")
                        expect(page.locator("#evaluation-count")).to_have_text(
                            "已保存 2 次实验", timeout=args.timeout * 1000
                        )
                        page.locator("#baseline-evaluation").select_option(evaluations[0]["id"])
                        page.locator("#candidate-evaluation").select_option(evaluations[1]["id"])
                        page.locator("#baseline-variant").select_option("Baseline")
                        page.locator("#candidate-variant").select_option("Candidate")
                        page.locator("#compare-button").click()
                    expect(page.locator("#comparison-result")).to_be_visible()
                    expect(page.locator("#baseline-evaluation")).to_have_value(evaluations[0]["id"])
                    expect(page.locator("#candidate-evaluation")).to_have_value(evaluations[1]["id"])
                    expect(page.locator("#comparison-meta")).to_contain_text("平均评分变化 +50.0 分")
                    metrics = page.locator("#comparison-summary .metric")
                    expect(metrics).to_have_count(11)
                    expect(metrics.nth(0)).to_contain_text("对齐样本")
                    expect(metrics.nth(0).locator(".metric-value")).to_have_text("1")
                    expect(metrics.nth(0)).to_contain_text("新增 1 · 移除 1")
                    expect(metrics.nth(1)).to_contain_text("基线平均评分")
                    expect(metrics.nth(1).locator(".metric-value")).to_have_text("50.0 分")
                    expect(metrics.nth(2)).to_contain_text("候选平均评分")
                    expect(metrics.nth(2).locator(".metric-value")).to_have_text("100.0 分")
                    expect(metrics.nth(3)).to_contain_text("平均评分变化")
                    expect(metrics.nth(3).locator(".metric-value")).to_have_text("+50.0 分")
                    expect(metrics.nth(4)).to_contain_text("可比较评分样本")
                    expect(metrics.nth(4).locator(".metric-value")).to_have_text("1")
                    expect(page.locator("#comparison-notices")).to_contain_text("按 1 个同评分口径样本计算")
                    expect(metrics.nth(5).locator(".metric-value")).to_have_text("1")
                    cards = page.locator("#comparison-cases .comparison-case")
                    expect(cards).to_have_count(3)

                    shared = page.locator('.comparison-case[data-case-id="shared-answer"]')
                    expect(shared.locator(".comparison-summary")).to_contain_text("改进")
                    expect(shared.locator(".score-value").nth(0)).to_have_text("50.0 分")
                    expect(shared.locator(".score-value").nth(1)).to_have_text("100.0 分")
                    assert shared.locator(".answer-text").nth(0).text_content() == shared_baseline["response"]
                    assert shared.locator(".answer-text").nth(1).text_content() == shared_candidate["response"]
                    expect(shared.locator(".answer-column").nth(0).locator(".checks .fail")).to_have_count(1)
                    expect(shared.locator(".answer-column").nth(0).locator(".checks .pass")).to_have_count(1)
                    expect(shared.locator(".answer-column").nth(1).locator(".checks .pass")).to_have_count(2)

                    removed = page.locator('.comparison-case[data-case-id="baseline-only"]')
                    expect(removed.locator(".comparison-summary")).to_contain_text("移除样本")
                    expect(removed.locator(".badge.coverage")).to_have_text("候选缺失")
                    expect(removed.locator(".answer-column").nth(1).locator(".answer-text")).to_have_text("此实验未运行该样本")
                    expect(removed.locator(".answer-column").nth(1).locator(".score-value")).to_have_text("未评分")

                    added = page.locator('.comparison-case[data-case-id="candidate-only"]')
                    expect(added.locator(".comparison-summary")).to_contain_text("新增样本")
                    expect(added.locator(".badge.coverage")).to_have_text("基线缺失")
                    expect(added.locator(".answer-column").nth(0).locator(".answer-text")).to_have_text("此实验未运行该样本")
                    expect(added.locator(".answer-column").nth(0).locator(".score-value")).to_have_text("未评分")

                    actual_hashes = [hashlib.sha256(path.read_bytes()).hexdigest() for path in evaluation_paths]
                    assert actual_hashes == source_hashes, "网页导入修改了 CLI 保存的原始评测文件"
                    assert not page_errors, page_errors
                    summary = {
                        "evaluation_ids": [evaluation["id"] for evaluation in evaluations],
                        "source_evaluations_unchanged": True,
                        "provider_requests": len(evaluations[0]["variants"][0]["rows"])
                        + len(evaluations[1]["variants"][0]["rows"]),
                        "comparison": comparison["summary"],
                        "cli_comparison": cli_comparison["summary"],
                        "cli_json_csv_and_markdown": "已验证",
                        "saved_evaluation_scorecards": "API 与页面总分均已验证",
                        "homepage_evaluation_picker_and_comparison": "已验证" if homepage_entry else "未运行",
                        "comparison_metrics": "已验证",
                        "shared_sample_answer_score_and_checks": "已验证",
                        "one_sided_sample_states": "已验证",
                        "browser_errors_or_http_5xx": page_errors,
                    }
                    (output / "summary.json").write_text(
                        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
                    )
                finally:
                    browser.close()
    finally:
        stop_process(app_process)
        provider.shutdown()
        provider.server_close()
        provider_thread.join(timeout=5)
        if not args.output:
            shutil.rmtree(output, ignore_errors=True)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
