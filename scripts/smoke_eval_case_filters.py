"""Run a local evaluation and verify historical case-tag filters and exports."""

import argparse
import csv
import io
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
from urllib.parse import urlencode
from urllib.request import urlopen


ROOT = Path(__file__).resolve().parents[1]
MODEL = "offline-eval-case-filters-smoke"
TEMPLATE_NAME = "Evaluation Case Filters"
CASE_TAGS = {
    "both-tags": ["regression", "security"],
    "regression-only": ["regression"],
    "security-only": ["security"],
    "unrelated-tag": ["archive"],
}
ANY_CASE_IDS = ["both-tags", "regression-only", "security-only"]
ALL_CASE_IDS = ["both-tags"]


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
                    (candidate for candidate in CASE_TAGS if f"CASE: {candidate}" in prompt), None,
                )
                if case_id is None:
                    raise ValueError(f"Fixture received an unknown case prompt: {prompt!r}")
                self.requests.append(case_id)
            except (KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
                self.send_error(400, str(error))
                return
            response = json.dumps({
                "choices": [{"message": {"role": "assistant", "content": "answer"}}],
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


def request_bytes(url: str) -> bytes:
    with urlopen(url, timeout=10) as response:
        if response.status != 200:
            raise AssertionError(f"Unexpected HTTP status {response.status} for {url}")
        return response.read()


def request_json(url: str) -> dict:
    return json.loads(request_bytes(url).decode("utf-8"))


def stop_process(process: subprocess.Popen | None) -> None:
    if process is None or process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def filtered_url(endpoint: str, match: str) -> str:
    query = urlencode({"tags": ["regression", "security"], "tag_match": match}, doseq=True)
    return f"{endpoint}?{query}"


def result_ids(detail: dict) -> list[str]:
    variants = detail.get("variants", [])
    assert len(variants) == 1, variants
    return [row["case_id"] for row in variants[0]["rows"]]


def verify_case_result(case_id: str, result: dict) -> None:
    assert result["response"] == "answer", result
    assert result["passed"] is True, result
    assert result["checks"] and all(check["passed"] is True for check in result["checks"]), result


def verify_detail(endpoint: str, match: str, expected_ids: list[str]) -> dict:
    detail = request_json(filtered_url(endpoint, match))
    assert result_ids(detail) == expected_ids, result_ids(detail)
    for row in detail["variants"][0]["rows"]:
        expected_tags = CASE_TAGS[row["case_id"]]
        assert row["tags"] == expected_tags, row
        assert row["case"]["tags"] == expected_tags, row["case"]
        assert row["input"] == {"text": f"CASE: {row['case_id']}"}, row
        assert row["expected"] == "answer", row
        verify_case_result(row["case_id"], row)
    return detail


def verify_jsonl(endpoint: str, match: str, expected_ids: list[str]) -> list[dict]:
    text = request_bytes(filtered_url(endpoint, match)).decode("utf-8")
    cases = [json.loads(line) for line in text.splitlines() if line.strip()]
    assert [case["id"] for case in cases] == expected_ids, cases
    for case in cases:
        assert case["tags"] == CASE_TAGS[case["id"]], case
        assert case["input"] == {"text": f"CASE: {case['id']}"}, case
        assert case["expected"] == "answer", case
        results = case["evaluation_results"]
        assert len(results) == 1, results
        verify_case_result(case["id"], results[0])
    return cases


def verify_csv(endpoint: str, match: str, expected_ids: list[str]) -> list[dict[str, str]]:
    text = request_bytes(filtered_url(endpoint, match)).decode("utf-8-sig")
    rows = list(csv.DictReader(io.StringIO(text)))
    assert [row["case_id"] for row in rows] == expected_ids, rows
    for row in rows:
        assert json.loads(row["input"]) == {"text": f"CASE: {row['case_id']}"}, row
        assert row["expected"] == "answer", row
        assert row["response"] == "answer", row
        assert row["passed"].lower() in {"true", "1"}, row
        checks = json.loads(row["checks"])
        assert checks and all(check["passed"] is True for check in checks), row
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--timeout", type=int, default=30, help="Timeout for local app startup and CLI evaluation")
    parser.add_argument("--output", type=Path, help="Keep generated evaluation, logs, and summary in this directory")
    args = parser.parse_args()
    if args.timeout < 1:
        parser.error("--timeout must be greater than zero")

    output = args.output.resolve() if args.output else Path(tempfile.mkdtemp(prefix="eval-case-filters-smoke-"))
    output.mkdir(parents=True, exist_ok=True)
    storage = output / "results"
    storage.mkdir(exist_ok=True)
    templates = output / "templates"
    templates.mkdir(exist_ok=True)
    cases_path = output / "cases.jsonl"
    template_path = templates / "evaluation_case_filters.txt"
    config_path = output / "config.json"
    log_path = output / "server.log"

    cases = [
        {
            "id": case_id,
            "input": {"text": f"CASE: {case_id}"},
            "expected": "answer",
            "checks": [{"type": "exact", "expected": "answer"}],
            "tags": tags,
        }
        for case_id, tags in CASE_TAGS.items()
    ]
    cases_path.write_text(
        "".join(json.dumps(case, ensure_ascii=False) + "\n" for case in cases), encoding="utf-8",
    )
    template_path.write_text("{{input.text}}\n", encoding="utf-8")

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
        command = [sys.executable, "-m", "prompt_arena.cli", "run", "--config", str(config_path),
                   "--template", TEMPLATE_NAME]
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
        expected_case_ids = list(CASE_TAGS)
        assert run["evaluation_id"] == evaluation["id"]
        assert run["model"] == evaluation["model"] == MODEL
        assert not run["provider_errors"], run["provider_errors"]
        assert run["selected_case_ids"] == expected_case_ids, run["selected_case_ids"]
        assert evaluation["selected_case_ids"] == expected_case_ids, evaluation["selected_case_ids"]
        assert len(evaluation["variants"]) == 1
        saved_rows = evaluation["variants"][0]["rows"]
        assert [row["case_id"] for row in saved_rows] == expected_case_ids
        assert all(row["tags"] == CASE_TAGS[row["case_id"]] for row in saved_rows)
        assert provider_handler.requests == expected_case_ids, provider_handler.requests

        changed_cases = [
            dict(case, tags=tags)
            for case, tags in zip(cases, [
                ["archive"],
                ["security"],
                ["regression", "security"],
                ["regression", "security"],
            ])
        ]
        cases_path.write_text(
            "".join(json.dumps(case, ensure_ascii=False) + "\n" for case in changed_cases), encoding="utf-8",
        )

        with log_path.open("wb") as log_file:
            app_process = subprocess.Popen(
                [sys.executable, "-m", "prompt_arena.cli", "serve", "--config", str(config_path)],
                cwd=ROOT, env=environment, stdout=log_file, stderr=subprocess.STDOUT,
            )
            base_url = f"http://127.0.0.1:{app_port}"
            wait_for_server(base_url + "/", app_process, log_path, args.timeout)

            detail_endpoint = f"{base_url}/api/evaluations/{run['evaluation_id']}"
            all_detail = request_json(detail_endpoint)
            assert result_ids(all_detail) == expected_case_ids
            for row in all_detail["variants"][0]["rows"]:
                assert row["tags"] == CASE_TAGS[row["case_id"]], row
                verify_case_result(row["case_id"], row)
            any_detail = verify_detail(detail_endpoint, "any", ANY_CASE_IDS)
            all_match_detail = verify_detail(detail_endpoint, "all", ALL_CASE_IDS)

            jsonl_endpoint = f"{detail_endpoint}/export.jsonl"
            all_jsonl = [json.loads(line) for line in request_bytes(jsonl_endpoint).decode("utf-8").splitlines()
                         if line.strip()]
            assert [case["id"] for case in all_jsonl] == expected_case_ids
            for case in all_jsonl:
                assert case["tags"] == CASE_TAGS[case["id"]], case
                assert case["input"] == {"text": f"CASE: {case['id']}"}, case
                results = case["evaluation_results"]
                assert len(results) == 1, results
                verify_case_result(case["id"], results[0])
            any_jsonl = verify_jsonl(jsonl_endpoint, "any", ANY_CASE_IDS)
            all_match_jsonl = verify_jsonl(jsonl_endpoint, "all", ALL_CASE_IDS)

            csv_endpoint = f"{detail_endpoint}/export.csv"
            all_csv = list(csv.DictReader(io.StringIO(request_bytes(csv_endpoint).decode("utf-8-sig"))))
            assert [row["case_id"] for row in all_csv] == expected_case_ids
            for row in all_csv:
                assert json.loads(row["input"]) == {"text": f"CASE: {row['case_id']}"}, row
                assert row["response"] == "answer", row
                assert row["passed"].lower() in {"true", "1"}, row
            any_csv = verify_csv(csv_endpoint, "any", ANY_CASE_IDS)
            all_match_csv = verify_csv(csv_endpoint, "all", ALL_CASE_IDS)

        summary = {
            "evaluation_id": evaluation["id"],
            "model": MODEL,
            "provider_requests": provider_handler.requests,
            "fixture_cases": expected_case_ids,
            "any_case_ids": result_ids(any_detail),
            "all_case_ids": result_ids(all_match_detail),
            "jsonl_any_case_ids": [case["id"] for case in any_jsonl],
            "jsonl_all_case_ids": [case["id"] for case in all_match_jsonl],
            "csv_any_case_ids": [row["case_id"] for row in any_csv],
            "csv_all_case_ids": [row["case_id"] for row in all_match_csv],
            "historical_tags_verified": True,
            "current_case_tags_changed_after_evaluation": True,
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
