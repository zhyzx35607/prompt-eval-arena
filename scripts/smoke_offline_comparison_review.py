"""用本地合成模型验证实验对比、筛选和独立离线报告。"""

import argparse
from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from urllib.error import URLError
from urllib.parse import urlparse
from urllib.request import urlopen


ROOT = Path(__file__).resolve().parents[1]
DEMO_BACKEND_LABEL = "本地合成演示后端（仅验证运行链路）"
TEMPLATES = {
    "baseline": "Offline Comparison Baseline",
    "candidate": "Offline Comparison Candidate",
}
MULTILINE_RESPONSE = "第一行：保持中文原文。\n第二行：保留换行与缩进。\n  第三行：逐字核对。"
PAYLOAD_MARKER = "offlineComparisonPayloadExecuted"
PAYLOAD = (
    '<svg onload="window.offlineComparisonPayloadExecuted = true"></svg>'
    '<img src="https://example.invalid/offline-comparison-review-probe.png">'
)
CASE_EXPECTED = {
    "improvement": "correct-improvement",
    "regression": "correct-regression",
    "unchanged": MULTILINE_RESPONSE,
    "execution-error": "correct-error-case",
    "candidate-only": "safe-answer",
}
RESPONSES = {
    "baseline": {
        "improvement": "wrong-improvement",
        "regression": "correct-regression",
        "unchanged": MULTILINE_RESPONSE,
        "execution-error": "correct-error-case",
    },
    "candidate": {
        "improvement": "correct-improvement",
        "regression": "wrong-regression",
        "unchanged": MULTILINE_RESPONSE,
        "candidate-only": PAYLOAD,
    },
}


class Tee:
    def __init__(self, stream, log_file):
        self.stream = stream
        self.log_file = log_file

    def write(self, text):
        self.stream.write(text)
        self.log_file.write(text)
        self.flush()
        return len(text)

    def flush(self):
        self.stream.flush()
        self.log_file.flush()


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


def case_ids(variant: str) -> list[str]:
    return [case_id for case_id in CASE_EXPECTED if variant == "candidate" or case_id != "candidate-only"]


def write_fixture_cases(path: Path, variant: str) -> None:
    cases = [
        {
            "id": case_id,
            "input": {"text": f"Return the expected answer for {case_id}."},
            "expected": expected,
            "checks": [{"type": "exact", "expected": expected}],
        }
        for case_id, expected in CASE_EXPECTED.items() if case_id in case_ids(variant)
    ]
    path.write_text(
        "".join(json.dumps(case, ensure_ascii=False) + "\n" for case in cases),
        encoding="utf-8",
    )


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
                variant_match = re.search(r"^RUN_VARIANT: (baseline|candidate)$", prompt, re.MULTILINE)
                case_match = re.search(r"^CASE_ID: ([a-z-]+)$", prompt, re.MULTILINE)
                if not variant_match or not case_match:
                    raise ValueError(f"unexpected prompt markers: {prompt!r}")
                variant, case_id = variant_match.group(1), case_match.group(1)
                requests.append({"variant": variant, "case_id": case_id})
                print(f"Provider request {len(requests)}: {variant} / {case_id}")
                if variant == "candidate" and case_id == "execution-error":
                    self.send_error(500, "synthetic candidate execution failure")
                    return
                content = RESPONSES[variant][case_id]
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


def run_cli_evaluation(
    label: str,
    template_name: str,
    cases_path: Path,
    config_path: Path,
    environment: dict[str, str],
    output: Path,
    timeout: int,
) -> dict:
    command = [
        sys.executable, "-m", "prompt_arena.cli", "run",
        "--config", str(config_path), "--cases-file", str(cases_path),
        "--template", template_name,
    ]
    print(f"\n{label}: {command!r}")
    result = subprocess.run(
        command,
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    (output / f"{label}.stdout.txt").write_text(result.stdout, encoding="utf-8")
    (output / f"{label}.stderr.txt").write_text(result.stderr, encoding="utf-8")
    print(f"{label} stdout:\n{result.stdout}")
    print(f"{label} stderr:\n{result.stderr}")
    if result.returncode:
        raise RuntimeError(f"{label} CLI run failed\n{result.stdout}\n{result.stderr}")
    return json.loads(result.stdout)


def load_generated_evaluation(run_result: dict, storage: Path) -> tuple[dict, Path]:
    evaluation_id = run_result.get("evaluation_id")
    if not isinstance(evaluation_id, str):
        raise AssertionError(f"CLI run did not return an evaluation_id: {run_result}")
    path = storage / f"{evaluation_id}.json"
    if not path.is_file():
        raise AssertionError(f"CLI did not save the evaluation: {path}")
    return json.loads(path.read_text(encoding="utf-8")), path


def rows_by_case(evaluation: dict, expected_variant: str) -> dict:
    variants = evaluation.get("variants", [])
    assert len(variants) == 1, evaluation
    assert variants[0]["name"] == TEMPLATES[expected_variant], variants[0]
    rows = {row["case_id"]: row for row in variants[0]["rows"]}
    assert list(rows) == case_ids(expected_variant), rows
    return rows


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_summary(output: Path, summary: dict) -> None:
    (output / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
    )


def assert_original_hashes(original_hashes: dict[str, str]) -> None:
    for path_string, expected_hash in original_hashes.items():
        assert sha256(Path(path_string)) == expected_hash, f"原始 CLI 评测被修改：{path_string}"


def rendered_case_ids(page) -> list[str]:
    return page.locator("#records article").evaluate_all("""articles => articles.map(article => {
      const heading = article.querySelector('h2').textContent;
      if (heading.startsWith('用例 ')) return heading.slice(3);
      const field = [...article.querySelectorAll('.field')].find(item => item.querySelector('strong').textContent === '样本编号');
      return field?.querySelector('pre').textContent;
    })""")


def side_field(side, label: str) -> str:
    return side.evaluate("""(section, label) => {
      const field = [...section.querySelectorAll('.field')].find(item => item.querySelector('strong').textContent === label);
      return field?.querySelector('pre').textContent;
    }""", label)


def assert_replies(page, expect, baseline_rows: dict, candidate_rows: dict, expected_ids: list[str]) -> None:
    for case_id in expected_ids:
        card = page.locator("#records article").filter(
            has=page.get_by_role("heading", name=f"用例 {case_id}", exact=True),
        )
        expect(card).to_have_count(1)
        expect(card.locator(".side")).to_have_count(2)
        for side_index, (label, rows) in enumerate((("基线", baseline_rows), ("候选", candidate_rows))):
            side = card.locator(".side").nth(side_index)
            expect(side.locator("h3")).to_have_text(label)
            expected_response = rows.get(case_id, {}).get("response") or "未记录"
            assert side_field(side, "模型回复") == expected_response, (case_id, label, expected_response)
            if rows.get(case_id, {}).get("error"):
                assert side_field(side, "执行错误") == rows[case_id]["error"]


def download_report(page, output_path: Path, original_hashes: dict, provider_requests: list, calls_after_runs: int) -> None:
    page.once("dialog", lambda dialog: dialog.accept())
    with page.expect_download() as download_info:
        page.locator("#export-offline-report").click()
    download = download_info.value
    assert download.suggested_filename == "prompt-arena-comparison-report.html", download.suggested_filename
    download.save_as(str(output_path))
    assert output_path.is_file(), f"离线报告没有下载到本地：{output_path}"
    assert len(provider_requests) == calls_after_runs, provider_requests
    assert_original_hashes(original_hashes)
    print(f"Downloaded {output_path.name}: {output_path.stat().st_size} bytes; provider calls unchanged ({calls_after_runs})")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="保留评测副本、报告、截图和服务日志的目录")
    parser.add_argument("--timeout", type=int, default=45, help="各本地服务和 CLI 操作的超时秒数")
    args = parser.parse_args()
    output = args.output.resolve() if args.output else None
    if output is not None and output.exists() and (
        not output.is_dir() or any(output.iterdir())
    ):
        parser.error(f"--output 必须指向不存在或为空的目录，避免覆盖已有产物：{output}")
    if output is None:
        output = Path(tempfile.mkdtemp(
            prefix="offline-comparison-review-smoke-", dir=os.environ.get("TMPDIR") or None,
        ))
    output.mkdir(parents=True, exist_ok=True)
    summary = {"result": "FAIL", "artifacts": str(output)}
    write_summary(output, summary)
    try:
        from playwright.sync_api import expect, sync_playwright
    except ModuleNotFoundError as error:
        summary["error"] = repr(error)
        write_summary(output, summary)
        parser.error("缺少 Playwright；本 smoke 不会安装 Playwright 或 Chromium")

    raw_storage = output / "raw-results"
    browser_storage = output / "browser-results"
    templates_dir = output / "templates"
    import_files = output / "browser-imports"
    for path in (raw_storage, browser_storage, templates_dir, import_files):
        path.mkdir(exist_ok=True)
    if any(browser_storage.iterdir()):
        parser.error(f"浏览器导入存储目录必须为空：{browser_storage}")

    baseline_cases_path = output / "baseline-cases.jsonl"
    candidate_cases_path = output / "candidate-cases.jsonl"
    write_fixture_cases(baseline_cases_path, "baseline")
    write_fixture_cases(candidate_cases_path, "candidate")
    for variant, name in TEMPLATES.items():
        template_path = templates_dir / f"offline_comparison_{variant}.txt"
        template_path.write_text(
            f"RUN_VARIANT: {variant}\nCASE_ID: {{{{id}}}}\n{{{{input.text}}}}", encoding="utf-8",
        )
    config_path = output / "config.json"
    log_path = output / "server.log"
    provider, provider_thread, provider_requests = start_provider_fixture()
    port = free_port()
    base_url = f"http://127.0.0.1:{port}"
    config_path.write_text(json.dumps({
        "cases": str(baseline_cases_path),
        "templates_dir": str(templates_dir),
        "storage_dir": str(raw_storage),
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
    browser = None
    page_errors = []
    console_errors = []
    online_external_requests = []
    offline_external_requests = []
    offline_console_errors = []
    original_hashes = {}
    try:
        baseline_run = run_cli_evaluation(
            "baseline-run", TEMPLATES["baseline"], baseline_cases_path, config_path,
            environment, output, args.timeout,
        )
        candidate_run = run_cli_evaluation(
            "candidate-run", TEMPLATES["candidate"], candidate_cases_path, config_path,
            environment, output, args.timeout,
        )
        baseline_evaluation, baseline_path = load_generated_evaluation(baseline_run, raw_storage)
        candidate_evaluation, candidate_path = load_generated_evaluation(candidate_run, raw_storage)
        baseline_rows = rows_by_case(baseline_evaluation, "baseline")
        candidate_rows = rows_by_case(candidate_evaluation, "candidate")
        assert [baseline_rows[key]["passed"] for key in case_ids("baseline")] == [False, True, True, True]
        assert [candidate_rows[key]["passed"] for key in case_ids("candidate")] == [True, False, True, False, False]
        assert candidate_rows["candidate-only"]["response"] == PAYLOAD
        assert not baseline_rows["execution-error"].get("error"), baseline_rows["execution-error"]
        assert candidate_rows["execution-error"].get("error"), candidate_rows["execution-error"]
        request_counts = Counter((item["variant"], item["case_id"]) for item in provider_requests)
        assert request_counts[("baseline", "execution-error")] == 1, request_counts
        assert request_counts[("candidate", "execution-error")] > 1, request_counts
        assert len(provider_requests) == 8 + request_counts[("candidate", "execution-error")], provider_requests

        original_hashes = {str(path): sha256(path) for path in (baseline_path, candidate_path)}
        baseline_import = import_files / f"{baseline_evaluation['id']}.json"
        candidate_import = import_files / f"{candidate_evaluation['id']}.json"
        baseline_import.write_bytes(baseline_path.read_bytes())
        candidate_import_evaluation = json.loads(candidate_path.read_text(encoding="utf-8"))
        candidate_import.write_text(
            json.dumps(candidate_import_evaluation, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

        with log_path.open("wb") as log_file:
            server = subprocess.Popen(
                [sys.executable, "-m", "prompt_arena.cli", "serve", "--config", str(config_path)],
                cwd=ROOT, env=environment, stdout=log_file, stderr=subprocess.STDOUT,
            )
            wait_for_server(base_url + "/", server, log_path, args.timeout)

        try:
            with sync_playwright() as playwright:
                try:
                    browser = playwright.chromium.launch()
                except Exception as error:
                    raise RuntimeError(
                        "无法启动 Chromium；请在已有 Playwright 环境中准备 Chromium（本 smoke 不会安装）"
                    ) from error
                context = browser.new_context(accept_downloads=True)
                page = context.new_page()
                page.set_default_timeout(args.timeout * 1000)
                page.add_init_script(f"window.{PAYLOAD_MARKER} = false;")
                page.on("pageerror", lambda error: page_errors.append(str(error)))
                page.on(
                    "console",
                    lambda message: console_errors.append(message.text) if message.type == "error" else None,
                )
                page.on(
                    "request",
                    lambda request: online_external_requests.append(request.url)
                    if request.url.startswith(("http://", "https://"))
                    and urlparse(request.url).netloc != urlparse(base_url).netloc
                    else None,
                )
                page.route("https://example.invalid/**", lambda route: route.abort())
                page.goto(base_url + "/experiment-compare.html", wait_until="networkidle")
                page.locator("#import-evaluation").set_input_files([
                    str(baseline_import), str(candidate_import),
                ])
                expect(page.locator("#import-status")).to_contain_text("已导入 2 次实验")
                page.locator("#baseline-evaluation").select_option(baseline_evaluation["id"])
                page.locator("#candidate-evaluation").select_option(candidate_evaluation["id"])
                page.locator("#baseline-variant").select_option(TEMPLATES["baseline"])
                page.locator("#candidate-variant").select_option(TEMPLATES["candidate"])
                page.locator("#compare-button").click()
                expect(page.locator("#comparison-result")).to_be_visible()

                for case_id, status in (
                    ("improvement", "改进"),
                    ("regression", "退步"),
                    ("unchanged", "持平"),
                ):
                    sample = page.locator(
                        f'#comparison-cases .comparison-case[data-case-id="{case_id}"]'
                    )
                    expect(sample).to_have_count(1)
                    expect(sample.locator(".comparison-summary")).to_contain_text(status)
                for case_id in ("execution-error", "candidate-only"):
                    expect(page.locator(
                        f'#comparison-cases .comparison-case[data-case-id="{case_id}"]'
                    )).to_have_count(1)
                assert page.evaluate(f"window.{PAYLOAD_MARKER}") is False
                assert not online_external_requests, online_external_requests

                filters = {
                    "new_pass": "improvement",
                    "new_failure": "regression",
                    "execution_error": "execution-error",
                }
                for filter_value, expected_id in filters.items():
                    page.locator("#change-filter").select_option(filter_value)
                    expect(page.locator("#comparison-cases .comparison-case")).to_have_count(1)
                    expect(page.locator(
                        f'#comparison-cases .comparison-case[data-case-id="{expected_id}"]'
                    )).to_have_count(1)
                page.locator("#change-filter").select_option("all")

                page.once("dialog", lambda dialog: dialog.accept())
                with page.expect_download() as download_info:
                    page.locator("#export-offline-report").click()
                download = download_info.value
                assert download.suggested_filename.endswith(".html"), download.suggested_filename
                report_path = output / download.suggested_filename
                download.save_as(str(report_path))
                assert report_path.is_file(), f"离线报告没有下载到本地：{report_path}"
                screenshot_path = output / "browser-success.png"
                page.screenshot(path=str(screenshot_path), full_page=True)

                assert not page_errors, page_errors
                assert not console_errors, console_errors
                assert not online_external_requests, online_external_requests

                stop_process(server)
                server = None
                offline_context = browser.new_context()
                offline_context.set_offline(True)
                offline_page = offline_context.new_page()
                offline_page.set_default_timeout(args.timeout * 1000)
                offline_page.add_init_script(f"window.{PAYLOAD_MARKER} = false;")
                offline_page.on("pageerror", lambda error: page_errors.append(str(error)))
                offline_page.on(
                    "console",
                    lambda message: offline_console_errors.append(message.text)
                    if message.type == "error" else None,
                )
                offline_page.on(
                    "request",
                    lambda request: offline_external_requests.append(request.url)
                    if request.url.startswith(("http://", "https://")) else None,
                )
                offline_page.route("https://example.invalid/**", lambda route: route.abort())
                offline_page.goto(report_path.as_uri(), wait_until="load")
                expect(offline_page.locator("body")).to_contain_text("模型评测对比报告")
                expected_report_ids = case_ids("candidate")
                actual_report_ids = rendered_case_ids(offline_page)
                assert Counter(actual_report_ids) == Counter(expected_report_ids), actual_report_ids
                for case_id, category in (
                    ("improvement", "improvement"),
                    ("regression", "regression"),
                    ("unchanged", "unchanged"),
                    ("execution-error", "incomparable"),
                    ("candidate-only", "unmatched"),
                ):
                    card = offline_page.locator(f'#records article[data-case-id="{case_id}"]')
                    expect(card).to_have_count(1)
                    expect(card).to_have_attribute("data-category", category)
                assert_replies(
                    offline_page, expect, baseline_rows, candidate_rows, expected_report_ids,
                )
                assert offline_page.locator("body").evaluate(
                    "(element, payload) => element.innerText.includes(payload)", PAYLOAD,
                ), "恶意样例未以文本形式出现在离线报告中"
                assert offline_page.evaluate(f"window.{PAYLOAD_MARKER}") is False
                assert not offline_external_requests, offline_external_requests
                assert not page_errors, page_errors
                assert not offline_console_errors, offline_console_errors

                summary = {
                    "result": "PASS",
                    "artifacts": str(output),
                    "backend": DEMO_BACKEND_LABEL,
                    "model_quality_validated": False,
                    "baseline_evaluation_id": baseline_evaluation["id"],
                    "candidate_evaluation_id": candidate_evaluation["id"],
                    "shared_case_statuses": {
                        "improvement": "改进",
                        "regression": "退步",
                        "unchanged": "持平",
                        "execution-error": "执行错误变化已筛选",
                    },
                    "candidate_only_case": "candidate-only",
                    "provider_requests": provider_requests,
                    "report": str(report_path),
                    "browser_screenshot": str(screenshot_path),
                    "raw_evaluation_sha256": original_hashes,
                    "offline_payload_rendered_as_text": True,
                    "payload_executed": False,
                    "offline_external_requests": offline_external_requests,
                    "offline_console_errors": offline_console_errors,
                    "page_errors": page_errors,
                    "console_errors": console_errors,
                }
                write_summary(output, summary)
                if browser is not None:
                    try:
                        browser.close()
                    finally:
                        browser = None
        except Exception:
            if page and not page.is_closed():
                try:
                    page.screenshot(path=str(output / "browser-failure.png"), full_page=True)
                except Exception:
                    pass
            raise

        for path_string, expected_hash in original_hashes.items():
            assert sha256(Path(path_string)) == expected_hash, f"原始 CLI 评测被修改：{path_string}"
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    except Exception as error:
        summary.update({
            "error": repr(error),
            "provider_requests": provider_requests,
            "page_errors": page_errors,
            "console_errors": console_errors,
            "online_external_requests": online_external_requests,
            "offline_external_requests": offline_external_requests,
            "offline_console_errors": offline_console_errors,
        })
        write_summary(output, summary)
        raise
    finally:
        stop_process(server)
        provider.shutdown()
        provider.server_close()
        provider_thread.join(timeout=5)


if __name__ == "__main__":
    main()
