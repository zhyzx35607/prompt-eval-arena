"""验证浏览器下载的失败案例能通过正式命令行入口重跑。"""

import argparse
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock, Thread
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

VARIANT_NAME = "Failed Case Rerun Smoke"
TEMPLATE = "CASE: {{id}}\n{{input.text}}"
REVISED_TEMPLATE = "CASE: {{id}}\nREVISED: answer with only the city.\n{{input.text}}"
CHINESE_INPUT = "请用中文回答。\n法国的首都是哪里？\n只需回答城市名称。"
EXPECTED_ANSWER = "Paris"


def make_case(case_id: str, text: str) -> dict:
    return {
        "id": case_id,
        "input": {"text": text},
        "expected": EXPECTED_ANSWER,
        "checks": [{"type": "exact", "expected": EXPECTED_ANSWER}],
        "provenance": {"source": "smoke_failed_case_rerun", "case_id": case_id},
    }


def start_provider_fixture():
    requests = []
    requests_lock = Lock()
    calls_by_case = {}

    class LocalProviderHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            if self.path != "/v1/chat/completions":
                self.send_error(404)
                return
            try:
                payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
                messages = payload["messages"]
                prompt = messages[0]["content"]
                if not isinstance(prompt, str):
                    raise ValueError("provider prompt must be a string")
                first_line = prompt.splitlines()[0]
                matched = re.fullmatch(r"CASE: (.+)", first_line)
                if matched is None:
                    raise ValueError(f"unrecognized case prompt: {prompt!r}")
                case_id = matched.group(1)
                if case_id not in {"pass", "score-fail", "execution-error"}:
                    raise ValueError(f"unknown case id: {case_id}")
                with requests_lock:
                    requests.append(payload)
                    calls_by_case[case_id] = calls_by_case.get(case_id, 0) + 1
                    is_initial_execution_error = case_id == "execution-error" and calls_by_case[case_id] == 1
                    answer = "Lyon" if case_id == "score-fail" and calls_by_case[case_id] == 1 else EXPECTED_ANSWER
            except (KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
                self.send_error(400, str(error))
                return
            if is_initial_execution_error:
                self.send_error(400, "intentional initial provider failure")
                return
            response = json.dumps({
                "choices": [{"message": {"role": "assistant", "content": answer}}],
                "usage": {"prompt_tokens": 3, "completion_tokens": 1, "total_tokens": 4},
            }).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response)

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), LocalProviderHandler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, requests, requests_lock


def run_cli(
    environment: dict[str, str], args: list[str], output: Path, label: str,
) -> subprocess.CompletedProcess:
    command = [sys.executable, "-m", "prompt_arena.cli", *args]
    completed = subprocess.run(
        command, cwd=ROOT, env=environment, capture_output=True, text=True,
        timeout=30, check=False,
    )
    (output / f"{label}.stdout.txt").write_text(completed.stdout, encoding="utf-8")
    (output / f"{label}.stderr.txt").write_text(completed.stderr, encoding="utf-8")
    if completed.returncode:
        raise RuntimeError(
            f"CLI command failed: {' '.join(command)}\n{completed.stdout}\n{completed.stderr}"
        )
    return completed


def parse_json_output(completed: subprocess.CompletedProcess, label: str) -> dict:
    try:
        return json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError(f"{label} did not return JSON:\n{completed.stdout}\n{completed.stderr}") from error


def read_evaluation(storage_path: Path, evaluation_id: str) -> tuple[Path, dict]:
    path = storage_path / f"{evaluation_id}.json"
    return path, json.loads(path.read_text(encoding="utf-8"))


def api_request(base_url: str, path: str, payload: dict | None = None) -> tuple[int, bytes]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    request = Request(base_url + path, data=data, headers=headers)
    try:
        with urlopen(request, timeout=30) as response:
            return response.status, response.read()
    except HTTPError as error:
        return error.code, error.read()


def require_json(status: int, body: bytes, expected_status: int) -> dict:
    assert status == expected_status, body.decode("utf-8", errors="replace")
    return json.loads(body)


def free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def wait_for_server(base_url: str, process: subprocess.Popen, log_path: Path, timeout: int) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"App exited before startup:\n{log_path.read_text(encoding='utf-8')}")
        try:
            with urlopen(base_url + "/api/config", timeout=1) as response:
                if response.status == 200:
                    return
        except (OSError, URLError):
            time.sleep(0.1)
    raise TimeoutError(f"App did not start within {timeout}s; see {log_path}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="保存日志、下载文件和截图的目录")
    parser.add_argument("--timeout", type=int, default=30, help="服务和浏览器的启动超时秒数")
    args = parser.parse_args()
    root = args.output.resolve() if args.output else Path(tempfile.mkdtemp(
        prefix="failed-case-rerun-smoke-", dir=os.environ.get("TMPDIR") or None,
    ))
    root.mkdir(parents=True, exist_ok=True)
    print(f"Artifacts: {root}", flush=True)
    try:
        from playwright.sync_api import expect, sync_playwright

        storage_path = root / "results"
        templates_path = root / "templates"
        storage_path.mkdir(exist_ok=True)
        templates_path.mkdir(exist_ok=True)
        cases_path = root / "cases.jsonl"
        template_path = templates_path / "failed_case_rerun_smoke.txt"
        config_path = root / "config.json"
        cases = [
            make_case("pass", "请回答：巴黎是法国的首都。"),
            make_case("score-fail", CHINESE_INPUT),
            make_case("execution-error", "请回答：法国的首都是什么？"),
        ]
        cases_path.write_text(
            "".join(json.dumps(case, ensure_ascii=False) + "\n" for case in cases), encoding="utf-8",
        )
        (root / "original-cases.jsonl").write_bytes(cases_path.read_bytes())
        template_path.write_text(TEMPLATE, encoding="utf-8")

        provider, provider_thread, provider_requests, requests_lock = start_provider_fixture()
        port = free_port()
        config_path.write_text(json.dumps({
            "cases": str(cases_path),
            "templates_dir": str(templates_path),
            "storage_dir": str(storage_path),
            "failure_workbench_dir": str(root / "failure-workbench"),
            "conversation_scenarios_dir": str(root / "no-scenarios"),
            "server": {"host": "127.0.0.1", "port": port},
            "provider": {
                "type": "openai-compatible",
                "base_url": f"http://127.0.0.1:{provider.server_port}/v1",
                "model": "failed-case-rerun-smoke-model",
                "temperature": 0.25,
                "timeout": 5,
            },
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        environment = os.environ.copy()
        environment["PYTHONUNBUFFERED"] = "1"
        environment["PYTHONPATH"] = str(ROOT / "src") + (
            os.pathsep + environment["PYTHONPATH"] if environment.get("PYTHONPATH") else ""
        )

        app = None
        app_log = None
        try:
            initial = parse_json_output(run_cli(environment, [
                "run", "--config", str(config_path), "--template", VARIANT_NAME,
            ], root, "initial-evaluation"), "initial evaluation")
            source_path, source_evaluation = read_evaluation(storage_path, initial["evaluation_id"])
            source_bytes = source_path.read_bytes()
            source_variant = next(item for item in source_evaluation["variants"] if item["name"] == VARIANT_NAME)
            source_rows = {row["case_id"]: row for row in source_variant["rows"]}
            assert initial["selected_case_ids"] == ["pass", "score-fail", "execution-error"], initial
            assert source_rows["pass"]["passed"] is True, source_rows["pass"]
            assert source_rows["score-fail"]["passed"] is False, source_rows["score-fail"]
            assert source_rows["score-fail"]["response"] == "Lyon"
            assert source_rows["execution-error"].get("error"), source_rows["execution-error"]
            assert source_rows["execution-error"]["checks"] == [], source_rows["execution-error"]
            with requests_lock:
                initial_requests = list(provider_requests)
            initial_prompts = [item["messages"][0]["content"] for item in initial_requests]
            assert initial_prompts == [
                "CASE: pass\n请回答：巴黎是法国的首都。",
                f"CASE: score-fail\n{CHINESE_INPUT}",
                "CASE: execution-error\n请回答：法国的首都是什么？",
            ], initial_prompts
            assert len(initial.get("provider_errors", [])) == 1, initial

            cli_rerun = run_cli(environment, [
                "evaluation", "rerun-failed", "--config", str(config_path),
                "--evaluation-id", initial["evaluation_id"], "--variant", VARIANT_NAME, "--errors",
            ], root, "cli-errors-rerun")
            notice, separator, rerun_json = cli_rerun.stdout.partition("\n")
            assert separator and "本次将重跑 1 条样例：execution-error" in notice, cli_rerun.stdout
            rerun_result = parse_json_output(
                subprocess.CompletedProcess(cli_rerun.args, cli_rerun.returncode, rerun_json, cli_rerun.stderr),
                "CLI error rerun",
            )
            assert rerun_result["selected_case_ids"] == ["execution-error"], rerun_result
            assert rerun_result["case_count"] == 1, rerun_result
            cli_rerun_path, cli_rerun_evaluation = read_evaluation(storage_path, rerun_result["evaluation_id"])
            assert cli_rerun_evaluation["rerun_source"]["case_ids"] == ["execution-error"]
            assert cli_rerun_evaluation["variants"][0]["rows"][0]["passed"] is True
            with requests_lock:
                after_cli_rerun_requests = list(provider_requests)
            assert [item["messages"][0]["content"] for item in after_cli_rerun_requests[-1:]] == [
                "CASE: execution-error\n请回答：法国的首都是什么？",
            ]
            assert source_path.read_bytes() == source_bytes, "CLI rerun modified the source evaluation"

            count_before_zero_match = len(list(storage_path.glob("*.json")))
            zero_match = run_cli(environment, [
                "evaluation", "rerun-failed", "--config", str(config_path),
                "--evaluation-id", initial["evaluation_id"], "--variant", VARIANT_NAME,
                "--below-score", "0.0",
            ], root, "cli-zero-match")
            assert "本次将重跑 0 条样例" in zero_match.stdout, zero_match.stdout
            assert "未请求模型，也未创建新评测记录" in zero_match.stdout, zero_match.stdout
            with requests_lock:
                after_zero_match_requests = list(provider_requests)
            assert after_zero_match_requests == after_cli_rerun_requests
            assert len(list(storage_path.glob("*.json"))) == count_before_zero_match
            assert source_path.read_bytes() == source_bytes, "zero-hit rerun modified the source evaluation"

            stale_cases = [make_case("score-fail", "LIVE DATA MUST NOT BE USED")]
            cases_path.write_text(
                "".join(json.dumps(case, ensure_ascii=False) + "\n" for case in stale_cases), encoding="utf-8",
            )
            app_log_path = root / "serve.log"
            app_log = app_log_path.open("w", encoding="utf-8")
            app = subprocess.Popen(
                [sys.executable, "-m", "prompt_arena.cli", "serve", "--config", str(config_path)],
                cwd=ROOT, env=environment, stdout=app_log, stderr=subprocess.STDOUT,
            )
            base_url = f"http://127.0.0.1:{port}"
            wait_for_server(base_url, app, app_log_path, args.timeout)

            browser_errors = []
            downloaded_reruns = []
            downloads_summary = []
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(headless=True)
                page = browser.new_page(accept_downloads=True, viewport={"width": 1440, "height": 1100})
                page.set_default_timeout(args.timeout * 1000)
                page.on("pageerror", lambda error: browser_errors.append(str(error)))
                page.on("console", lambda message: browser_errors.append(message.text)
                        if message.type == "error" else None)
                page.on("response", lambda response: browser_errors.append(f"HTTP {response.status}: {response.url}")
                        if response.status >= 500 else None)
                try:
                    page.goto(f"{base_url}/#evaluation={initial['evaluation_id']}")
                    expect(page.locator("#results-section")).to_be_visible()
                    expect(page.locator("#failed-case-scoring-count")).to_have_text("1")
                    expect(page.locator("#failed-case-error-count")).to_have_text("1")
                    expect(page.locator("#failed-case-export-empty")).to_be_hidden()
                    page.locator("#failed-case-export-variant").select_option(VARIANT_NAME)
                    page.locator(".failed-case-export").scroll_into_view_if_needed()
                    page.screenshot(path=str(root / "source-evaluation.png"), full_page=True)

                    for label, selector, export_query, expected_filename, expected_ids in [
                        ("scoring-failures", "#download-scoring-failures", "include_errors=0",
                         "failed-cases.jsonl", ["score-fail"]),
                        ("execution-errors", "#download-execution-errors", "failure_mode=execution_errors",
                         "failed-execution-errors.jsonl", ["execution-error"]),
                        ("failures-with-errors", "#download-failures-with-errors", "include_errors=1",
                         "failed-cases-with-errors.jsonl", ["score-fail", "execution-error"]),
                    ]:
                        with page.expect_download() as download_event:
                            page.locator(selector).click()
                        download = download_event.value
                        download_path = root / f"{label}.jsonl"
                        download.save_as(download_path)
                        assert download.failure() is None
                        assert download.suggested_filename == expected_filename, download.suggested_filename
                        exported_cases = [
                            json.loads(line)
                            for line in download_path.read_text(encoding="utf-8").splitlines()
                            if line.strip()
                        ]
                        assert [case["id"] for case in exported_cases] == expected_ids, exported_cases
                        for exported_case in exported_cases:
                            case_id = exported_case["id"]
                            source_row = source_rows[case_id]
                            assert exported_case == source_row["case"], exported_case
                            assert exported_case["provenance"] == {
                                "source": "smoke_failed_case_rerun", "case_id": case_id,
                            }, exported_case
                            if case_id == "score-fail":
                                assert exported_case["input"]["text"] == CHINESE_INPUT
                        export_status, export_body = api_request(
                            base_url,
                            f"/api/evaluations/{initial['evaluation_id']}/failed-cases.jsonl?{export_query}",
                        )
                        assert export_status == 200, export_body
                        assert [json.loads(line) for line in export_body.splitlines()] == exported_cases
                        (root / f"{label}.api.jsonl").write_bytes(export_body)

                        downloaded_result = parse_json_output(run_cli(environment, [
                            "run", "--config", str(config_path), "--cases-file", str(download_path),
                            "--template", VARIANT_NAME,
                        ], root, f"{label}-rerun"), f"{label} CLI rerun")
                        assert downloaded_result["case_count"] == len(expected_ids), downloaded_result
                        assert downloaded_result["selected_case_ids"] == expected_ids, downloaded_result
                        assert not downloaded_result.get("provider_errors"), downloaded_result
                        downloaded_id = downloaded_result["evaluation_id"]
                        assert downloaded_id not in {
                            initial["evaluation_id"], rerun_result["evaluation_id"], *downloaded_reruns,
                        }
                        _, downloaded_evaluation = read_evaluation(storage_path, downloaded_id)
                        downloaded_rows = downloaded_evaluation["variants"][0]["rows"]
                        assert [row["case_id"] for row in downloaded_rows] == expected_ids
                        for row, exported_case in zip(downloaded_rows, exported_cases):
                            assert row["case"] == exported_case, row
                            assert row["passed"] is True and row["response"] == EXPECTED_ANSWER, row
                            assert not row.get("error"), row
                        assert source_path.read_bytes() == source_bytes, "Downloaded rerun changed source"
                        downloaded_reruns.append(downloaded_id)
                        downloads_summary.append({
                            "file": str(download_path), "suggested_filename": download.suggested_filename,
                            "case_ids": expected_ids, "rerun_evaluation_id": downloaded_id,
                        })

                    page.goto(f"{base_url}/#evaluation={downloaded_reruns[-1]}")
                    expect(page.locator("#results-section")).to_be_visible()
                    expect(page.locator("#failed-case-scoring-count")).to_have_text("0")
                    expect(page.locator("#failed-case-error-count")).to_have_text("0")
                    expect(page.locator("#failed-case-export-empty")).to_be_visible()
                    empty_downloads = []
                    page.on("download", lambda download: empty_downloads.append(download.suggested_filename))
                    with requests_lock:
                        before_empty_requests = list(provider_requests)
                    records_before_empty = set(storage_path.glob("*.json"))
                    for selector, export_query in [
                        ("#download-scoring-failures", "include_errors=0"),
                        ("#download-execution-errors", "failure_mode=execution_errors"),
                        ("#download-failures-with-errors", "include_errors=1"),
                    ]:
                        with page.expect_response(lambda response: "failed-cases.jsonl" in response.url) as empty_response:
                            page.locator(selector).click()
                        assert empty_response.value.status == 204
                        assert empty_response.value.body() == b""
                        expect(page.locator("#failed-case-export-status")).to_have_text("没有符合条件的案例可下载。")
                        empty_status, empty_body = api_request(
                            base_url,
                            f"/api/evaluations/{downloaded_reruns[-1]}/failed-cases.jsonl"
                            f"?{export_query}",
                        )
                        assert empty_status == 204 and empty_body == b"", (empty_status, empty_body)
                    page.wait_for_timeout(300)
                    assert empty_downloads == [], empty_downloads
                    assert set(storage_path.glob("*.json")) == records_before_empty
                    with requests_lock:
                        assert provider_requests == before_empty_requests
                    page.locator(".failed-case-export").scroll_into_view_if_needed()
                    page.screenshot(path=str(root / "passing-evaluation.png"), full_page=True)
                    assert not browser_errors, browser_errors
                except Exception:
                    if not page.is_closed():
                        page.screenshot(path=str(root / "browser-failure.png"), full_page=True)
                    raise
                finally:
                    (root / "browser-errors.json").write_text(
                        json.dumps(browser_errors, ensure_ascii=False, indent=2), encoding="utf-8",
                    )
                    browser.close()

            original_row = source_rows["score-fail"]
            assert original_row["case"]["input"]["text"] == CHINESE_INPUT
            assert original_row["checks"][0]["passed"] is False

            rerun_status, rerun_body = api_request(
                base_url,
                f"/api/evaluations/{initial['evaluation_id']}/cases/{quote('score-fail', safe='')}/rerun",
                {"variant_name": VARIANT_NAME},
            )
            api_rerun = require_json(rerun_status, rerun_body, 201)
            api_rerun_id = api_rerun["id"]
            assert api_rerun_id not in {
                initial["evaluation_id"], rerun_result["evaluation_id"], *downloaded_reruns,
            }
            api_rerun_path, api_rerun_evaluation = read_evaluation(storage_path, api_rerun_id)
            api_rerun_variant = api_rerun_evaluation["variants"][0]
            api_rerun_row = api_rerun_variant["rows"][0]
            assert api_rerun_evaluation["rerun_source"]["evaluation_id"] == initial["evaluation_id"]
            assert api_rerun_evaluation["rerun_source"]["case_id"] == "score-fail"
            assert api_rerun_row["case"] == original_row["case"]
            assert api_rerun_row["response"] == EXPECTED_ANSWER and api_rerun_row["passed"] is True
            assert api_rerun_variant["template"] == TEMPLATE

            revised_status, revised_body = api_request(
                base_url,
                f"/api/evaluations/{initial['evaluation_id']}/cases/score-fail/rerun",
                {"variant_name": VARIANT_NAME, "prompt": REVISED_TEMPLATE},
            )
            revised = require_json(revised_status, revised_body, 201)
            revised_id = revised["id"]
            assert revised_id not in {
                initial["evaluation_id"], api_rerun_id, rerun_result["evaluation_id"], *downloaded_reruns,
            }
            revised_path, revised_evaluation = read_evaluation(storage_path, revised_id)
            revised_variant = revised_evaluation["variants"][0]
            revised_row = revised_variant["rows"][0]
            assert revised_variant["template"] == REVISED_TEMPLATE
            assert revised_row["case"] == original_row["case"]
            assert revised_row["response"] == EXPECTED_ANSWER and revised_row["passed"] is True
            assert revised_evaluation["rerun_source"]["evaluation_id"] == initial["evaluation_id"]

            with requests_lock:
                all_requests = list(provider_requests)
            assert all_requests[-2]["model"] == source_variant["model"]
            assert all_requests[-2]["temperature"] == source_variant["generation_settings"]["temperature"]
            assert all_requests[-1]["model"] == source_variant["model"]
            assert all_requests[-1]["temperature"] == source_variant["generation_settings"]["temperature"]
            assert all_requests[-2]["messages"] == [{"role": "user", "content": f"CASE: score-fail\n{CHINESE_INPUT}"}]
            assert all_requests[-1]["messages"] == [{
                "role": "user",
                "content": f"CASE: score-fail\nREVISED: answer with only the city.\n{CHINESE_INPUT}",
            }]
            assert source_path.read_bytes() == source_bytes, "API rerun modified the source evaluation"
            assert cli_rerun_path.is_file() and api_rerun_path.is_file() and revised_path.is_file()
            listed_status, listed_body = api_request(base_url, "/api/evaluations")
            listed_ids = {item["id"] for item in require_json(listed_status, listed_body, 200)}
            assert {
                initial["evaluation_id"], rerun_result["evaluation_id"], api_rerun_id,
                revised_id, *downloaded_reruns,
            }.issubset(listed_ids), listed_ids
            summary = {
                "result": "PASS",
                "artifacts": str(root),
                "source_evaluation_id": initial["evaluation_id"],
                "source_cases": list(source_rows),
                "cli_errors_rerun_case_ids": rerun_result["selected_case_ids"],
                "zero_match_created_no_record": True,
                "api_rerun_evaluation_ids": [api_rerun_id, revised_id],
                "browser_downloads": downloads_summary,
                "all_passing_export_has_no_download": True,
                "all_passing_export_status": 204,
                "browser_errors": browser_errors,
                "chinese_multiline_input_preserved": True,
                "source_evaluation_unchanged": True,
                "provider_request_count": len(all_requests),
            }
            (root / "summary.json").write_text(
                json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
            )
            print(json.dumps(summary, ensure_ascii=False, indent=2))
        finally:
            if app is not None and app.poll() is None:
                app.terminate()
                try:
                    app.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    app.kill()
                    app.wait(timeout=5)
            if app_log is not None:
                app_log.close()
            provider.shutdown()
            provider.server_close()
            provider_thread.join(timeout=5)
    except Exception as error:
        (root / "summary.json").write_text(json.dumps({
            "result": "FAIL", "artifacts": str(root), "error": repr(error),
        }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        raise


if __name__ == "__main__":
    main()
