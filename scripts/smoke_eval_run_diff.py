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
    is_candidate = "Fixture mode: candidate" in prompt
    if "CASE: improved-score" in prompt:
        result = "good approved" if is_candidate else "good"
    elif "CASE: regressed-score" in prompt:
        result = "wrong" if is_candidate else "good approved"
    elif "CASE: unchanged-score" in prompt:
        result = "steady"
    elif "CASE: baseline-only" in prompt:
        result = "baseline-only"
    elif "CASE: candidate-only" in prompt:
        result = "candidate-only"
    else:
        raise ValueError(f"Fixture received an unknown case prompt: {prompt!r}")
    return json.dumps({"result": result}, ensure_ascii=False)


def start_provider_fixture():
    request_count = [0]
    request_count_lock = threading.Lock()

    class ProviderHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            if self.path != "/v1/chat/completions":
                self.send_error(404)
                return
            with request_count_lock:
                request_count[0] += 1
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

    def get_request_count() -> int:
        with request_count_lock:
            return request_count[0]

    return server, thread, get_request_count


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


def assert_comparison_cli_error(environment: dict[str, str], config_path: Path,
                                baseline_id: str, candidate_id: str,
                                expected_error: str, timeout: int) -> None:
    command = [sys.executable, "-m", "prompt_arena.cli", "evaluation", "compare",
               "--config", str(config_path), "--baseline-id", baseline_id,
               "--candidate-id", candidate_id]
    completed = subprocess.run(command, cwd=ROOT, env=environment, capture_output=True,
                               text=True, timeout=timeout, check=False)
    if completed.returncode != 2:
        raise AssertionError(
            f"CLI 错误退出码异常，预期 2，实际 {completed.returncode}："
            f"{' '.join(command)}\n{completed.stdout}\n{completed.stderr}"
        )
    if completed.stdout:
        raise AssertionError(f"CLI 错误时 stdout 应为空：\n{completed.stdout}")
    if f"错误：{expected_error}" not in completed.stderr:
        raise AssertionError(
            f"CLI 错误信息不符合预期 {expected_error!r}：\n{completed.stderr}"
        )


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
        "共同样本", "改进", "退化", "无变化", "baseline-only", "候选缺失", "移除样本",
        "candidate-only", "候选新增", "新增样本", "全量运行总分", "基线运行总分 75",
        "候选运行总分 62.5", "总分变化 -12.5", "评分变化", "+50", "-100",
        "improved-score", "regressed-score", "unchanged-score",
    )
    missing_markdown = [fragment for fragment in required_markdown if fragment not in markdown_report]
    if missing_markdown:
        raise AssertionError(f"CLI Markdown 报告缺少关键信息 {missing_markdown}：\n{markdown_report}")
    return comparison, csv_rows, markdown_report


def run_no_shared_comparison(environment: dict[str, str], config_path: Path, baseline: dict,
                             candidate: dict, baseline_variant: str, candidate_variant: str,
                             output: Path, timeout: int) -> tuple[dict, list[dict[str, str]], str]:
    command = [sys.executable, "-m", "prompt_arena.cli", "evaluation", "compare",
               "--config", str(config_path), "--baseline-id", baseline["evaluation_id"],
               "--candidate-id", candidate["evaluation_id"], "--baseline-variant", baseline_variant,
               "--candidate-variant", candidate_variant]
    completed = subprocess.run(command, cwd=ROOT, env=environment, capture_output=True,
                               text=True, timeout=timeout, check=False)
    if completed.returncode:
        raise RuntimeError(f"CLI 无共同样本 JSON 对比失败：{' '.join(command)}\n{completed.stdout}\n{completed.stderr}")
    try:
        comparison = json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError(f"CLI 未返回有效无共同样本 JSON：{completed.stdout}\n{completed.stderr}") from error
    (output / "cli-no-shared-comparison.json").write_text(completed.stdout, encoding="utf-8")

    csv_path = output / "cli-no-shared-comparison.csv"
    csv_command = [*command, "--format", "csv", "--output", str(csv_path)]
    completed = subprocess.run(csv_command, cwd=ROOT, env=environment, capture_output=True,
                               text=True, timeout=timeout, check=False)
    if completed.returncode:
        raise RuntimeError(f"CLI 无共同样本 CSV 对比失败：{' '.join(csv_command)}\n{completed.stdout}\n{completed.stderr}")
    try:
        csv_status = json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError(f"CLI 未返回有效无共同样本 CSV 状态：{completed.stdout}\n{completed.stderr}") from error
    if csv_status.get("status") != "no_shared_samples" or not csv_path.is_file():
        raise AssertionError(f"CLI 无共同样本 CSV 导出状态异常：{csv_status}")
    with csv_path.open(encoding="utf-8-sig", newline="") as csv_file:
        reader = csv.DictReader(csv_file)
        csv_rows = list(reader)

    markdown_path = output / "cli-no-shared-comparison.md"
    markdown_command = [*command, "--format", "markdown", "--output", str(markdown_path)]
    completed = subprocess.run(markdown_command, cwd=ROOT, env=environment, capture_output=True,
                               text=True, timeout=timeout, check=False)
    if completed.returncode:
        raise RuntimeError(
            f"CLI 无共同样本 Markdown 对比失败：{' '.join(markdown_command)}\n{completed.stdout}\n{completed.stderr}"
        )
    try:
        markdown_status = json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError(
            f"CLI 未返回有效无共同样本 Markdown 状态：{completed.stdout}\n{completed.stderr}"
        ) from error
    if markdown_status.get("status") != "no_shared_samples" or not markdown_path.is_file():
        raise AssertionError(f"CLI 无共同样本 Markdown 导出状态异常：{markdown_status}")
    markdown_report = markdown_path.read_text(encoding="utf-8")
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

    if args.output:
        output_root = args.output.resolve()
        output_root.mkdir(parents=True, exist_ok=True)
        output = Path(tempfile.mkdtemp(prefix="eval-run-diff-smoke-", dir=output_root))
    else:
        output = Path(tempfile.mkdtemp(prefix="eval-run-diff-smoke-"))
    storage = output / "results"
    storage.mkdir(exist_ok=True)
    templates = output / "templates"
    templates.mkdir(exist_ok=True)
    cases_path = output / "cases.jsonl"
    log_path = output / "server.log"
    config_path = output / "config.json"
    case_definitions = [
        {"id": "improved-score", "input": {"text": "CASE: improved-score"},
         "checks": [{"type": "contains", "expected": "good"}, {"type": "contains", "expected": "approved"}]},
        {"id": "regressed-score", "input": {"text": "CASE: regressed-score"},
         "checks": [{"type": "contains", "expected": "good"}, {"type": "contains", "expected": "approved"}]},
        {"id": "unchanged-score", "input": {"text": "CASE: unchanged-score"},
         "checks": [{"type": "contains", "expected": "steady"}, {"type": "contains", "expected": "bonus"}]},
        {"id": "baseline-only", "input": {"text": "CASE: baseline-only"},
         "checks": [{"type": "contains", "expected": "baseline-only"}]},
        {"id": "candidate-only", "input": {"text": "CASE: candidate-only"},
         "checks": [{"type": "contains", "expected": "candidate-only"}]},
    ]
    cases_path.write_text("".join(json.dumps(case, ensure_ascii=False) + "\n" for case in case_definitions),
                          encoding="utf-8")
    (templates / "baseline.txt").write_text("Fixture mode: baseline\n{{input.text}}\n", encoding="utf-8")
    (templates / "candidate.txt").write_text("Fixture mode: candidate\n{{input.text}}\n", encoding="utf-8")

    provider, provider_thread, get_provider_request_count = start_provider_fixture()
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
                                      ["improved-score", "regressed-score", "unchanged-score", "baseline-only"],
                                      args.timeout)
        candidate_run = run_evaluation(environment, config_path, "Candidate",
                                       ["improved-score", "regressed-score", "unchanged-score", "candidate-only"],
                                       args.timeout)
        baseline_only_run = run_evaluation(environment, config_path, "Baseline", ["baseline-only"], args.timeout)
        candidate_only_run = run_evaluation(environment, config_path, "Candidate", ["candidate-only"], args.timeout)
        missing_baseline_id = "00000000-0000-0000-0000-000000000001"
        missing_candidate_id = "00000000-0000-0000-0000-000000000002"
        assert_comparison_cli_error(
            environment, config_path, "invalid-uuid", candidate_run["evaluation_id"],
            "基线评测编号必须是 UUID", args.timeout,
        )
        assert_comparison_cli_error(
            environment, config_path, missing_baseline_id, candidate_run["evaluation_id"],
            f"找不到已保存的基线评测：{missing_baseline_id}", args.timeout,
        )
        assert_comparison_cli_error(
            environment, config_path, baseline_run["evaluation_id"], missing_candidate_id,
            f"找不到已保存的候选评测：{missing_candidate_id}", args.timeout,
        )
        evaluation_paths = [storage / f"{run['evaluation_id']}.json" for run in (baseline_run, candidate_run)]
        evaluations = [json.loads(path.read_text(encoding="utf-8")) for path in evaluation_paths]
        source_hashes = [hashlib.sha256(path.read_bytes()).hexdigest() for path in evaluation_paths]
        assert all(not run["provider_errors"] for run in (baseline_run, candidate_run))
        assert [evaluation["selected_case_ids"] for evaluation in evaluations] == [
            ["improved-score", "regressed-score", "unchanged-score", "baseline-only"],
            ["improved-score", "regressed-score", "unchanged-score", "candidate-only"],
        ]

        baseline_rows = {row["case_id"]: row for row in evaluations[0]["variants"][0]["rows"]}
        candidate_rows = {row["case_id"]: row for row in evaluations[1]["variants"][0]["rows"]}
        improved_baseline = baseline_rows["improved-score"]
        improved_candidate = candidate_rows["improved-score"]
        regressed_baseline = baseline_rows["regressed-score"]
        regressed_candidate = candidate_rows["regressed-score"]
        unchanged_baseline = baseline_rows["unchanged-score"]
        unchanged_candidate = candidate_rows["unchanged-score"]
        assert improved_baseline["response"] == '{"result": "good"}'
        assert improved_candidate["response"] == '{"result": "good approved"}'
        assert [check["passed"] for check in improved_baseline["checks"]] == [True, False]
        assert [check["passed"] for check in improved_candidate["checks"]] == [True, True]
        assert [check["passed"] for check in regressed_baseline["checks"]] == [True, True]
        assert [check["passed"] for check in regressed_candidate["checks"]] == [False, False]
        assert [check["passed"] for check in unchanged_baseline["checks"]] == [True, False]
        assert [check["passed"] for check in unchanged_candidate["checks"]] == [True, False]
        assert baseline_rows["baseline-only"]["passed"] is True
        assert candidate_rows["candidate-only"]["passed"] is True

        isolated_evaluations = [
            json.loads((storage / f"{run['evaluation_id']}.json").read_text(encoding="utf-8"))
            for run in (baseline_only_run, candidate_only_run)
        ]
        assert [evaluation["selected_case_ids"] for evaluation in isolated_evaluations] == [
            ["baseline-only"], ["candidate-only"],
        ]
        provider_requests_after_evaluation = get_provider_request_count()
        expected_evaluation_requests = sum(
            len(evaluation["variants"][0]["rows"])
            for evaluation in (*evaluations, *isolated_evaluations)
        )
        assert provider_requests_after_evaluation == expected_evaluation_requests, (
            f"fixture 实际收到 {provider_requests_after_evaluation} 次模型请求，"
            f"预期评测运行共发出 {expected_evaluation_requests} 次"
        )

        sys.path.insert(0, str(ROOT / "src"))
        from prompt_eval_arena.experiment_compare import build_comparison

        variant_names = [evaluation["variants"][0]["name"] for evaluation in evaluations]
        comparison = build_comparison(evaluations[0], evaluations[1], *variant_names)
        sample_statuses = {sample["case_id"]: sample["status"] for sample in comparison["samples"]}
        assert sample_statuses == {
            "improved-score": "改进", "regressed-score": "退化", "unchanged-score": "无变化",
            "baseline-only": "移除样本", "candidate-only": "新增样本",
        }
        assert comparison["summary"]["baseline_run_score"] == 75.0
        assert comparison["summary"]["candidate_run_score"] == 62.5
        assert comparison["summary"]["run_score_delta"] == -12.5
        assert comparison["summary"]["unchanged_cases"] == 1
        cli_comparison, cli_csv_rows, _cli_markdown_report = run_comparison(
            environment, config_path, baseline_run, candidate_run,
            *variant_names, output, args.timeout,
        )
        assert cli_comparison["status"] == "comparable"
        assert cli_comparison["baseline"]["id"] == evaluations[0]["id"]
        assert cli_comparison["candidate"]["id"] == evaluations[1]["id"]
        assert cli_comparison["summary"]["improved_cases"] == 1
        assert cli_comparison["summary"]["regressed_cases"] == 1
        assert cli_comparison["summary"]["unchanged_cases"] == 1
        assert cli_comparison["summary"]["baseline_run_score"] == 75.0
        assert cli_comparison["summary"]["candidate_run_score"] == 62.5
        assert cli_comparison["summary"]["run_score_delta"] == -12.5
        assert {sample["case_id"]: sample["status"] for sample in cli_comparison["samples"]} == sample_statuses
        assert [row["样本编号"] for row in cli_csv_rows] == [
            sample["case_id"] for sample in cli_comparison["samples"]
        ]
        csv_by_case = {row["样本编号"]: row for row in cli_csv_rows}
        assert csv_by_case["improved-score"]["变化"] == "改进"
        assert csv_by_case["improved-score"]["基线评分"] == "50.0"
        assert csv_by_case["improved-score"]["候选评分"] == "100.0"
        assert csv_by_case["improved-score"]["评分变化"] == "50.0"
        assert csv_by_case["regressed-score"]["变化"] == "退化"
        assert csv_by_case["regressed-score"]["基线评分"] == "100.0"
        assert csv_by_case["regressed-score"]["候选评分"] == "0.0"
        assert csv_by_case["regressed-score"]["评分变化"] == "-100.0"
        assert csv_by_case["unchanged-score"]["变化"] == "无变化"
        assert csv_by_case["unchanged-score"]["基线评分"] == "50.0"
        assert csv_by_case["unchanged-score"]["候选评分"] == "50.0"
        assert csv_by_case["improved-score"]["基线回答"] == improved_baseline["response"]
        assert csv_by_case["improved-score"]["候选回答"] == improved_candidate["response"]
        assert csv_by_case["baseline-only"]["变化"] == "移除样本"
        assert csv_by_case["candidate-only"]["变化"] == "新增样本"

        no_shared_comparison, no_shared_csv_rows, no_shared_markdown_report = run_no_shared_comparison(
            environment, config_path, baseline_only_run, candidate_only_run,
            "Baseline", "Candidate", output, args.timeout,
        )
        assert no_shared_comparison["status"] == "no_shared_samples"
        assert no_shared_comparison["comparison_status"] == "no_shared_samples"
        assert no_shared_comparison["message"] == "两次实验没有共同样本，无法进行逐样本评分比较。"
        assert no_shared_comparison["summary"]["matched_cases"] == 0
        assert no_shared_comparison["summary"]["added_cases"] == 1
        assert no_shared_comparison["summary"]["removed_cases"] == 1
        no_shared_statuses = {
            sample["case_id"]: sample["status"] for sample in no_shared_comparison["samples"]
        }
        assert no_shared_statuses == {"baseline-only": "移除样本", "candidate-only": "新增样本"}
        assert len(no_shared_csv_rows) == 2
        assert {row["样本编号"]: row["变化"] for row in no_shared_csv_rows} == no_shared_statuses
        for fragment in (
            "两次实验没有共同样本，无法进行逐样本评分比较。", "共同 0 个", "候选新增 1 个",
            "候选缺失 1 个", "baseline-only", "candidate-only", "候选缺失", "候选新增",
        ):
            assert fragment in no_shared_markdown_report, no_shared_markdown_report
        assert get_provider_request_count() == provider_requests_after_evaluation, (
            "评测运行对比 CLI 调用了模型提供方"
        )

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
                    page.on("requestfailed", lambda request: page_errors.append(
                        f"Request failed ({request.failure}): {request.url}"
                    ))
                    page.on("response", lambda response: page_errors.append(
                        f"HTTP {response.status}: {response.url}"
                    ) if response.status >= 500 else None)
                    page.goto(base_url + "/", wait_until="networkidle")
                    evaluation_picker = page.locator("#saved-evaluation")
                    for evaluation, variant_name, expected_score in zip(
                        evaluations, variant_names, (75.0, 62.5)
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
                            "已保存 4 次实验", timeout=args.timeout * 1000
                        )
                        page.locator("#baseline-evaluation").select_option(evaluations[0]["id"])
                        page.locator("#candidate-evaluation").select_option(evaluations[1]["id"])
                        page.locator("#baseline-variant").select_option("Baseline")
                        page.locator("#candidate-variant").select_option("Candidate")
                        page.locator("#compare-button").click()
                    expect(page.locator("#comparison-result")).to_be_visible()
                    expect(page.locator("#baseline-evaluation")).to_have_value(evaluations[0]["id"])
                    expect(page.locator("#candidate-evaluation")).to_have_value(evaluations[1]["id"])
                    expect(page.locator("#comparison-meta")).to_contain_text("运行总分变化 -12.5 分")
                    expect(page.locator("#comparison-meta")).to_contain_text("共同样本平均评分变化 -16.7 分")
                    metrics = page.locator("#comparison-summary .metric")
                    expect(metrics).to_have_count(15)

                    def expect_metric(label: str, value: str) -> None:
                        card = metrics.filter(has=page.get_by_text(label, exact=True))
                        expect(card).to_have_count(1)
                        expect(card.locator(".metric-value")).to_have_text(value)

                    expect_metric("对齐样本", "3")
                    expect(metrics.filter(has=page.get_by_text("对齐样本", exact=True))).to_contain_text(
                        "新增 1 · 移除 1"
                    )
                    expect_metric("基线运行总分", "75.0 分")
                    expect_metric("候选运行总分", "62.5 分")
                    expect_metric("运行总分变化", "-12.5 分")
                    expect_metric("基线平均评分", "66.7 分")
                    expect_metric("候选平均评分", "50.0 分")
                    expect_metric("平均评分变化", "-16.7 分")
                    expect_metric("可比较评分样本", "3")
                    expect_metric("改进", "1")
                    expect_metric("退步", "1")
                    expect_metric("持平", "1")
                    expect(page.locator("#comparison-notices")).to_contain_text("按 3 个同评分口径样本计算")
                    cards = page.locator("#comparison-cases .comparison-case")
                    expect(cards).to_have_count(5)

                    improved = page.locator('.comparison-case[data-case-id="improved-score"]')
                    expect(improved.locator(".comparison-summary")).to_contain_text("改进")
                    expect(improved.locator(".score-value").nth(0)).to_have_text("50.0 分")
                    expect(improved.locator(".score-value").nth(1)).to_have_text("100.0 分")
                    assert improved.locator(".answer-text").nth(0).text_content() == improved_baseline["response"]
                    assert improved.locator(".answer-text").nth(1).text_content() == improved_candidate["response"]
                    expect(improved.locator(".answer-column").nth(0).locator(".checks .pass")).to_have_count(1)
                    expect(improved.locator(".answer-column").nth(0).locator(".checks .fail")).to_have_count(1)
                    expect(improved.locator(".answer-column").nth(1).locator(".checks .pass")).to_have_count(2)

                    regressed = page.locator('.comparison-case[data-case-id="regressed-score"]')
                    expect(regressed.locator(".comparison-summary")).to_contain_text("退步")
                    expect(regressed.locator(".score-value").nth(0)).to_have_text("100.0 分")
                    expect(regressed.locator(".score-value").nth(1)).to_have_text("0.0 分")
                    unchanged = page.locator('.comparison-case[data-case-id="unchanged-score"]')
                    expect(unchanged.locator(".comparison-summary")).to_contain_text("持平")
                    expect(unchanged.locator(".score-value").nth(0)).to_have_text("50.0 分")
                    expect(unchanged.locator(".score-value").nth(1)).to_have_text("50.0 分")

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

                    screenshot_path = output / "comparison.png"
                    if args.output:
                        page.screenshot(path=str(screenshot_path), full_page=True)

                    page.locator("#baseline-evaluation").select_option(isolated_evaluations[0]["id"])
                    page.locator("#candidate-evaluation").select_option(isolated_evaluations[1]["id"])
                    page.locator("#baseline-variant").select_option("Baseline")
                    page.locator("#candidate-variant").select_option("Candidate")
                    page.locator("#compare-button").click()
                    expect(page.locator("#comparison-result")).to_be_visible()
                    expect(page.locator("#comparison-notices")).to_contain_text(
                        "两次实验没有共同样本，无法进行逐样本评分比较。"
                    )
                    no_shared_metrics = page.locator("#comparison-summary .metric")
                    expect(no_shared_metrics).to_have_count(15)

                    def expect_no_shared_metric(label: str, value: str) -> None:
                        card = no_shared_metrics.filter(has=page.get_by_text(label, exact=True))
                        expect(card).to_have_count(1)
                        expect(card.locator(".metric-value")).to_have_text(value)

                    expect_no_shared_metric("对齐样本", "0")
                    expect(no_shared_metrics.filter(
                        has=page.get_by_text("对齐样本", exact=True)
                    )).to_contain_text("新增 1 · 移除 1")
                    expect_no_shared_metric("可比较评分样本", "0")
                    expect_no_shared_metric("基线平均评分", "暂不可用")
                    expect_no_shared_metric("候选平均评分", "暂不可用")
                    no_shared_cards = page.locator("#comparison-cases .comparison-case")
                    expect(no_shared_cards).to_have_count(2)
                    expect(
                        page.locator('.comparison-case[data-case-id="baseline-only"] .comparison-summary')
                    ).to_contain_text("移除样本")
                    expect(
                        page.locator('.comparison-case[data-case-id="baseline-only"] .badge.coverage')
                    ).to_have_text("候选缺失")
                    expect(
                        page.locator('.comparison-case[data-case-id="candidate-only"] .comparison-summary')
                    ).to_contain_text("新增样本")
                    expect(
                        page.locator('.comparison-case[data-case-id="candidate-only"] .badge.coverage')
                    ).to_have_text("基线缺失")

                    actual_hashes = [hashlib.sha256(path.read_bytes()).hexdigest() for path in evaluation_paths]
                    assert actual_hashes == source_hashes, "网页导入修改了 CLI 保存的原始评测文件"
                    assert not page_errors, page_errors
                    final_provider_request_count = get_provider_request_count()
                    assert final_provider_request_count == provider_requests_after_evaluation, (
                        "评测对比网页调用了模型提供方"
                    )
                    summary = {
                        "evaluation_ids": [evaluation["id"] for evaluation in evaluations],
                        "no_shared_evaluation_ids": [evaluation["id"] for evaluation in isolated_evaluations],
                        "source_evaluations_unchanged": True,
                        "provider_requests": final_provider_request_count,
                        "comparison_provider_requests": (
                            final_provider_request_count - provider_requests_after_evaluation
                        ),
                        "comparison": comparison["summary"],
                        "cli_comparison": cli_comparison["summary"],
                        "cli_json_csv_and_markdown": "已验证",
                        "cli_no_shared_json_csv_and_markdown": "已验证",
                        "saved_evaluation_scorecards": "API 与页面总分均已验证",
                        "homepage_evaluation_picker_and_comparison": "已验证" if homepage_entry else "未运行",
                        "comparison_metrics": "已验证",
                        "shared_sample_improved_regressed_unchanged_scores_and_checks": "已验证",
                        "one_sided_sample_states": "已验证",
                        "no_shared_samples_status_and_notice": "已验证",
                        "browser_errors_or_http_5xx": page_errors,
                    }
                    if args.output:
                        summary["output_directory"] = str(output)
                        summary["comparison_screenshot"] = str(screenshot_path)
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
