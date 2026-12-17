"""Run a local evaluation and verify score and failure filters in Chromium."""

import argparse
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
MODEL = "offline-eval-case-filter-smoke"
VARIANTS = ("North", "South")
CASE_CHECKS = {
    "fully-passing": ["FULL_ONE", "FULL_TWO"],
    "mixed-score": ["MIXED_ONE", "MIXED_TWO"],
    "zero-score": ["ZERO_ONE", "ZERO_TWO"],
}
RESPONSES = {
    ("fully-passing", "North"): "FULL_ONE FULL_TWO NORTH_RESPONSE",
    ("fully-passing", "South"): "FULL_ONE FULL_TWO SOUTH_RESPONSE",
    ("mixed-score", "North"): "MIXED_ONE NORTH_PARTIAL_RESPONSE",
    ("mixed-score", "South"): "SOUTH_ZERO_RESPONSE",
    ("zero-score", "North"): "NORTH_ZERO_RESPONSE",
    ("zero-score", "South"): "SOUTH_ZERO_RESPONSE",
}
EXPECTED_SCORES = {
    "fully-passing": [100, 100],
    "mixed-score": [50, 0],
    "zero-score": [0, 0],
}


def free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def start_provider_fixture():
    class ProviderHandler(BaseHTTPRequestHandler):
        requests = []

        def do_POST(self):
            if self.path != "/v1/chat/completions":
                self.send_error(404)
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                request = json.loads(self.rfile.read(length))
                prompt = "\n".join(
                    message["content"] for message in request["messages"]
                    if isinstance(message.get("content"), str)
                )
                case_id = next(
                    (candidate for candidate in CASE_CHECKS if f"CASE: {candidate}" in prompt), None,
                )
                variant = next((candidate for candidate in VARIANTS if f"VARIANT: {candidate}" in prompt), None)
                if case_id is None or variant is None:
                    raise ValueError(f"Fixture received an unknown prompt: {prompt!r}")
                self.requests.append((case_id, variant))
                answer = RESPONSES[(case_id, variant)]
            except (KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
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

    ProviderHandler.requests = []
    server = ThreadingHTTPServer(("127.0.0.1", free_port()), ProviderHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, ProviderHandler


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


def stop_process(process: subprocess.Popen | None) -> None:
    if process is None or process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def visible_case_ids(page) -> list[str]:
    return page.locator("#inspect-case option").evaluate_all("options => options.map(option => option.value)")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--timeout", type=int, default=30, help="Timeout for app startup and CLI evaluation")
    parser.add_argument("--output", type=Path, help="Keep generated evaluation, logs, and summary in this directory")
    args = parser.parse_args()
    if args.timeout < 1:
        parser.error("--timeout must be greater than zero")
    try:
        from playwright.sync_api import expect, sync_playwright
    except ImportError as error:
        parser.error("Missing Playwright. Run: uv run --with playwright python -m playwright install chromium")
        raise error

    output = args.output.resolve() if args.output else Path(tempfile.mkdtemp(prefix="eval-case-filter-smoke-"))
    output.mkdir(parents=True, exist_ok=True)
    storage = output / "results"
    storage.mkdir(exist_ok=True)
    templates = output / "templates"
    templates.mkdir(exist_ok=True)
    cases_path = output / "cases.jsonl"
    config_path = output / "config.json"
    log_path = output / "server.log"

    cases = [
        {
            "id": case_id,
            "input": {"text": f"CASE: {case_id}"},
            "expected": f"EXPECTED: {case_id}",
            "checks": [{"type": "contains", "expected": check} for check in checks],
        }
        for case_id, checks in CASE_CHECKS.items()
    ]
    cases_path.write_text(
        "".join(json.dumps(case, ensure_ascii=False) + "\n" for case in cases), encoding="utf-8",
    )
    for variant in VARIANTS:
        (templates / f"{variant.lower()}.txt").write_text(
            f"{{{{input.text}}}}\nVARIANT: {variant}\n", encoding="utf-8",
        )

    provider, provider_thread, provider_handler = start_provider_fixture()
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
            "timeout": 10,
        },
        "server": {"host": "127.0.0.1", "port": app_port},
    }, ensure_ascii=False, indent=2), encoding="utf-8")

    environment = os.environ.copy()
    environment.pop("OPENAI_API_KEY", None)
    environment.pop("OPENAI_BASE_URL", None)
    environment["PYTHONPATH"] = str(ROOT / "src") + (
        os.pathsep + environment["PYTHONPATH"] if environment.get("PYTHONPATH") else ""
    )
    app_process = None
    summary = {}
    try:
        command = [sys.executable, "-m", "prompt_arena.cli", "run", "--config", str(config_path)]
        completed = subprocess.run(
            command, cwd=ROOT, env=environment, capture_output=True, text=True,
            timeout=args.timeout, check=False,
        )
        if completed.returncode:
            raise RuntimeError(f"CLI evaluation failed: {' '.join(command)}\n{completed.stdout}\n{completed.stderr}")
        try:
            run = json.loads(completed.stdout)
        except json.JSONDecodeError as error:
            raise RuntimeError(f"CLI did not return valid JSON:\n{completed.stdout}\n{completed.stderr}") from error

        evaluation_path = storage / f"{run['evaluation_id']}.json"
        evaluation = json.loads(evaluation_path.read_text(encoding="utf-8"))
        case_ids = list(CASE_CHECKS)
        expected_requests = [(case_id, variant) for variant in VARIANTS for case_id in case_ids]
        assert run["evaluation_id"] == evaluation["id"]
        assert run["model"] == evaluation["model"] == MODEL
        assert not run["provider_errors"], run["provider_errors"]
        assert run["selected_case_ids"] == evaluation["selected_case_ids"] == case_ids
        assert [variant["name"] for variant in evaluation["variants"]] == list(VARIANTS)
        for variant in evaluation["variants"]:
            rows = variant["rows"]
            assert [row["case_id"] for row in rows] == case_ids
            for row, score in zip(rows, [EXPECTED_SCORES[case_id][VARIANTS.index(variant["name"])] for case_id in case_ids]):
                assert row["input"] == {"text": f"CASE: {row['case_id']}"}, row
                assert row["expected"] == f"EXPECTED: {row['case_id']}", row
                assert round(sum(check["passed"] for check in row["checks"]) / len(row["checks"]) * 100) == score, row
        assert provider_handler.requests == expected_requests, provider_handler.requests

        with log_path.open("wb") as log_file:
            app_process = subprocess.Popen(
                [sys.executable, "-m", "prompt_arena.cli", "serve", "--config", str(config_path)],
                cwd=ROOT, env=environment, stdout=log_file, stderr=subprocess.STDOUT,
            )
            base_url = f"http://127.0.0.1:{app_port}"
            wait_for_server(base_url + "/", app_process, log_path, args.timeout)

        browser_errors = []
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                page = browser.new_page(viewport={"width": 1440, "height": 1000})
                page.on("pageerror", lambda error: browser_errors.append(str(error)))
                page.goto(f"{base_url}/#evaluation={evaluation['id']}")
                expect(page.locator("#results-section")).to_be_visible(timeout=args.timeout * 1000)
                expect(page.locator("#inspect-case option")).to_have_count(len(case_ids))
                assert visible_case_ids(page) == case_ids

                failures = page.locator("#inspect-failures")
                failures.check()
                assert visible_case_ids(page) == ["mixed-score", "zero-score"], {
                    "visible_case_ids": visible_case_ids(page),
                    "failures_checked": failures.is_checked(),
                }
                failures.uncheck()
                assert visible_case_ids(page) == case_ids

                page.locator("#inspect-score-min").fill("100")
                page.locator("#inspect-score-max").fill("100")
                page.locator("#inspect-score-max").press("Tab")
                assert visible_case_ids(page) == ["fully-passing"]
                page.locator("#inspect-score-min").fill("0")
                page.locator("#inspect-score-max").fill("0")
                page.locator("#inspect-score-max").press("Tab")
                assert visible_case_ids(page) == ["mixed-score", "zero-score"]

                page.locator("#inspect-score-min").fill("50")
                page.locator("#inspect-score-max").fill("50")
                page.locator("#inspect-score-max").press("Tab")
                assert visible_case_ids(page) == ["mixed-score"]
                page.locator("#inspect-case").select_option("mixed-score")
                expect(page.locator("#inspect-context .visual-question")).to_contain_text("CASE: mixed-score")
                page.locator("#inspect-context details.case-context summary").click()
                expect(page.locator("#inspect-context .context-grid")).to_contain_text('"text": "CASE: mixed-score"')
                expect(page.locator("#inspect-context .context-grid")).to_contain_text('"EXPECTED: mixed-score"')
                cards = page.locator("#answer-grid .answer-card")
                expect(cards).to_have_count(2)
                expect(cards.nth(0).locator(".answer-meta")).to_contain_text("50.0 / 100")
                expect(cards.nth(0).locator(".response").first).to_have_text(RESPONSES[("mixed-score", "North")])
                expect(cards.nth(1).locator(".answer-meta")).to_contain_text("0.0 / 100")
                expect(cards.nth(1).locator(".response").first).to_have_text(RESPONSES[("mixed-score", "South")])

                page.locator("#inspect-score-min").fill("50")
                page.locator("#inspect-score-max").fill("100")
                page.locator("#inspect-score-max").press("Tab")
                assert visible_case_ids(page) == ["fully-passing", "mixed-score"]
                page.locator("#inspect-score-min").fill("60")
                page.locator("#inspect-score-max").fill("99")
                page.locator("#inspect-score-max").press("Tab")
                assert visible_case_ids(page) == []
                expect(page.locator("#inspect-case")).to_be_disabled()
                expect(page.locator("#answer-grid")).to_contain_text("没有符合当前筛选条件的案例。")
                assert not browser_errors, browser_errors
            finally:
                browser.close()

        summary = {
            "evaluation_id": evaluation["id"],
            "model": MODEL,
            "provider_requests": provider_handler.requests,
            "case_scores_by_variant": EXPECTED_SCORES,
            "failure_filter_case_ids": ["mixed-score", "zero-score"],
            "inclusive_score_boundaries_verified": [0, 50, 100],
            "range_case_ids": ["fully-passing", "mixed-score"],
            "no_match_message_verified": True,
            "displayed_inputs_expected_responses_and_scores": True,
            "output_dir": str(output),
        }
        (output / "summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
        )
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
