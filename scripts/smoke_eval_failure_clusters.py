"""Run local evaluations and verify the failure-cluster API end to end."""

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
MODEL = "offline-eval-failure-clusters-smoke"
TEMPLATE_NAME = "Failure Clusters Smoke"
SHARED_CASES = ("shared-failure-a", "shared-failure-b")
DISTINCT_CASE = "distinct-failure"
PASSING_CASE = "passing-case"

FAILURE_RESPONSES = {
    SHARED_CASES[0]: "group answer A",
    SHARED_CASES[1]: "group answer B",
    DISTINCT_CASE: "not a number",
    PASSING_CASE: "passing answer",
}
PASSING_RESPONSES = {
    SHARED_CASES[0]: "all-pass answer A",
    SHARED_CASES[1]: "all-pass answer B",
    DISTINCT_CASE: "all-pass answer C",
    PASSING_CASE: "all-pass answer D",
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
                    (candidate for candidate in (*SHARED_CASES, DISTINCT_CASE, PASSING_CASE)
                     if f"CASE: {candidate}" in prompt),
                    None,
                )
                if case_id is None:
                    raise ValueError(f"Fixture received an unknown prompt: {prompt!r}")
                passing_mode = "MODE: all-pass" in prompt
                answers = PASSING_RESPONSES if passing_mode else FAILURE_RESPONSES
                answer = answers[case_id]
                self.requests.append(("all-pass" if passing_mode else "failures", case_id))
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


def write_cases(path: Path, cases: list[dict]) -> None:
    path.write_text(
        "".join(json.dumps(case, ensure_ascii=False) + "\n" for case in cases),
        encoding="utf-8",
    )


def write_config(
    path: Path,
    cases_path: Path,
    templates_path: Path,
    storage_path: Path,
    provider_port: int,
    app_port: int,
) -> None:
    path.write_text(json.dumps({
        "cases": str(cases_path),
        "templates_dir": str(templates_path),
        "storage_dir": str(storage_path),
        "failure_workbench_dir": str(path.parent / "failure-workbench"),
        "provider": {
            "type": "openai-compatible",
            "base_url": f"http://127.0.0.1:{provider_port}/v1",
            "model": MODEL,
            "timeout": 10,
        },
        "server": {"host": "127.0.0.1", "port": app_port},
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def run_evaluation(environment: dict[str, str], config_path: Path, timeout: int) -> tuple[dict, list[str]]:
    command = [
        sys.executable, "-m", "prompt_arena.cli", "run", "--config", str(config_path),
        "--template", TEMPLATE_NAME,
    ]
    completed = subprocess.run(
        command, cwd=ROOT, env=environment, capture_output=True, text=True,
        timeout=timeout, check=False,
    )
    if completed.returncode:
        raise RuntimeError(
            f"CLI evaluation failed: {' '.join(command)}\n{completed.stdout}\n{completed.stderr}"
        )
    try:
        return json.loads(completed.stdout), command
    except json.JSONDecodeError as error:
        raise RuntimeError(
            f"CLI did not return valid JSON:\n{completed.stdout}\n{completed.stderr}"
        ) from error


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


def request_json(url: str) -> dict:
    with urlopen(url, timeout=10) as response:
        if response.status != 200:
            raise AssertionError(f"Unexpected HTTP status {response.status} for {url}")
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


def failure_cases() -> list[dict]:
    return [
        {
            "id": SHARED_CASES[0],
            "input": {"text": f"CASE: {SHARED_CASES[0]}"},
            "checks": [
                {"type": "contains", "expected": "missing marker"},
                {"type": "exact", "expected": FAILURE_RESPONSES[SHARED_CASES[0]]},
            ],
        },
        {
            "id": SHARED_CASES[1],
            "input": {"text": f"CASE: {SHARED_CASES[1]}"},
            "checks": [{"type": "contains", "expected": "missing marker"}],
        },
        {
            "id": DISTINCT_CASE,
            "input": {"text": f"CASE: {DISTINCT_CASE}"},
            "checks": [{"type": "regex", "pattern": r"^\d+$"}],
        },
        {
            "id": PASSING_CASE,
            "input": {"text": f"CASE: {PASSING_CASE}"},
            "checks": [{"type": "exact", "expected": FAILURE_RESPONSES[PASSING_CASE]}],
        },
    ]


def passing_cases() -> list[dict]:
    return [
        {
            "id": case_id,
            "input": {"text": f"CASE: {case_id}"},
            "checks": [{"type": "exact", "expected": answer}],
        }
        for case_id, answer in PASSING_RESPONSES.items()
    ]


def check_saved_run(run: dict, cases: list[dict], expected_passed: dict[str, bool], storage: Path) -> dict:
    assert run["model"] == MODEL, run
    assert not run["provider_errors"], run["provider_errors"]
    assert run["selected_case_ids"] == [case["id"] for case in cases], run["selected_case_ids"]
    evaluation_path = storage / f"{run['evaluation_id']}.json"
    evaluation = json.loads(evaluation_path.read_text(encoding="utf-8"))
    assert evaluation["id"] == run["evaluation_id"]
    assert len(evaluation["variants"]) == 1, evaluation["variants"]
    variant = evaluation["variants"][0]
    assert variant["name"] == TEMPLATE_NAME
    rows = {row["case_id"]: row for row in variant["rows"]}
    assert set(rows) == set(expected_passed), rows
    for case_id, passed in expected_passed.items():
        row = rows[case_id]
        assert row["passed"] is passed, row
        assert isinstance(row["response"], str), row
        assert all(isinstance(check.get("passed"), bool) for check in row["checks"]), row
        assert "score" not in row, "Evaluation rows expose check-level results, not a separate numeric score"
    return evaluation


def verify_failure_clusters(base_url: str, evaluation: dict) -> dict:
    variant = evaluation["variants"][0]
    rows = {row["case_id"]: row for row in variant["rows"]}
    endpoint = f"{base_url}/api/evaluations/{evaluation['id']}/failure-clusters"
    result = request_json(endpoint)
    assert result["evaluation_id"] == evaluation["id"], result
    assert result["failure_count"] == 3, result
    assert result["group_count"] == 2, result
    groups = {group["reason"]: group for group in result["groups"]}
    assert set(groups) == {"contains", "regex"}, groups
    assert groups["contains"]["count"] == 2, groups["contains"]
    assert groups["regex"]["count"] == 1, groups["regex"]

    shared_examples = {
        example["row"]["case_id"]: example for example in groups["contains"]["examples"]
    }
    assert set(shared_examples) == set(SHARED_CASES), shared_examples
    for case_id in SHARED_CASES:
        example = shared_examples[case_id]
        row = rows[case_id]
        assert example["row"] == row, example
        assert example["checks"] == row["checks"], example
        assert example["check_index"] == 0, example
        assert example["check"] == row["checks"][0], example
        assert example["check"]["passed"] is False, example
        assert example["row"]["response"] == FAILURE_RESPONSES[case_id], example
        assert example["row"]["passed"] is False, example
    assert shared_examples[SHARED_CASES[0]]["checks"][1]["passed"] is True

    distinct_examples = groups["regex"]["examples"]
    assert len(distinct_examples) == 1, distinct_examples
    distinct = distinct_examples[0]
    assert distinct["row"] == rows[DISTINCT_CASE], distinct
    assert distinct["checks"] == rows[DISTINCT_CASE]["checks"], distinct
    assert distinct["check_index"] == 0, distinct
    assert distinct["check"] == rows[DISTINCT_CASE]["checks"][0], distinct
    assert distinct["row"]["response"] == FAILURE_RESPONSES[DISTINCT_CASE], distinct
    assert distinct["row"]["passed"] is False, distinct
    assert rows[PASSING_CASE]["passed"] is True
    return result


def verify_empty_clusters(base_url: str, evaluation: dict) -> dict:
    result = request_json(f"{base_url}/api/evaluations/{evaluation['id']}/failure-clusters")
    assert result["evaluation_id"] == evaluation["id"], result
    assert result["failure_count"] == 0, result
    assert result["group_count"] == 0, result
    assert result["groups"] == [], result
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--timeout", type=int, default=30, help="Timeout for CLI runs and app startup")
    parser.add_argument("--output", type=Path, help="Keep generated evaluations and server log here")
    args = parser.parse_args()
    if args.timeout < 1:
        parser.error("--timeout must be greater than zero")

    temporary = None
    if args.output:
        output = args.output.resolve()
    else:
        temporary = tempfile.TemporaryDirectory(prefix="eval-failure-clusters-smoke-")
        output = Path(temporary.name)
    output.mkdir(parents=True, exist_ok=True)
    storage = output / "results"
    storage.mkdir(exist_ok=True)
    templates = output / "templates"
    templates.mkdir(exist_ok=True)
    template_path = templates / "failure_clusters_smoke.txt"
    cases_fail_path = output / "failure-cases.jsonl"
    cases_pass_path = output / "passing-cases.jsonl"
    config_path = output / "config.json"
    log_path = output / "server.log"
    write_cases(cases_fail_path, failure_cases())
    write_cases(cases_pass_path, passing_cases())

    provider, provider_thread, provider_handler = start_provider_fixture()
    app_port = free_port()
    environment = os.environ.copy()
    environment.pop("OPENAI_API_KEY", None)
    environment["PYTHONPATH"] = str(ROOT / "src") + (
        os.pathsep + environment["PYTHONPATH"] if environment.get("PYTHONPATH") else ""
    )
    app_process = None
    summary = {}
    try:
        template_path.write_text("MODE: failures\n{{input.text}}\n", encoding="utf-8")
        write_config(config_path, cases_fail_path, templates, storage, provider.server_port, app_port)
        failed_run, failed_command = run_evaluation(environment, config_path, args.timeout)
        failed_evaluation = check_saved_run(
            failed_run,
            failure_cases(),
            {SHARED_CASES[0]: False, SHARED_CASES[1]: False, DISTINCT_CASE: False, PASSING_CASE: True},
            storage,
        )

        template_path.write_text("MODE: all-pass\n{{input.text}}\n", encoding="utf-8")
        write_config(config_path, cases_pass_path, templates, storage, provider.server_port, app_port)
        passing_run, passing_command = run_evaluation(environment, config_path, args.timeout)
        passing_evaluation = check_saved_run(
            passing_run,
            passing_cases(),
            {case_id: True for case_id in PASSING_RESPONSES},
            storage,
        )
        assert provider_handler.requests == [
            ("failures", case["id"]) for case in failure_cases()
        ] + [
            ("all-pass", case["id"]) for case in passing_cases()
        ], provider_handler.requests

        with log_path.open("wb") as log_file:
            app_process = subprocess.Popen(
                [sys.executable, "-m", "prompt_arena.cli", "serve", "--config", str(config_path)],
                cwd=ROOT, env=environment, stdout=log_file, stderr=subprocess.STDOUT,
            )
            base_url = f"http://127.0.0.1:{app_port}"
            wait_for_server(base_url + "/", app_process, log_path, args.timeout)
            failure_result = verify_failure_clusters(base_url, failed_evaluation)
            empty_result = verify_empty_clusters(base_url, passing_evaluation)

        summary = {
            "model": MODEL,
            "variant_name": TEMPLATE_NAME,
            "evaluations": [
                {
                    "command": failed_command,
                    "evaluation_id": failed_evaluation["id"],
                    "case_count": len(failed_evaluation["variants"][0]["rows"]),
                },
                {
                    "command": passing_command,
                    "evaluation_id": passing_evaluation["id"],
                    "case_count": len(passing_evaluation["variants"][0]["rows"]),
                },
            ],
            "provider_requests": provider_handler.requests,
            "raw_check_results": [
                {
                    "case_id": row["case_id"],
                    "response": row["response"],
                    "passed": row["passed"],
                    "checks": row["checks"],
                }
                for row in failed_evaluation["variants"][0]["rows"]
            ],
            "failure_cluster_counts": {
                "failure_count": failure_result["failure_count"],
                "group_count": failure_result["group_count"],
                "groups": [
                    {
                        "reason": group["reason"],
                        "count": group["count"],
                        "examples": [
                            {
                                "case_id": example["row"]["case_id"],
                                "check_index": example["check_index"],
                                "check": example["check"],
                            }
                            for example in group["examples"]
                        ],
                    }
                    for group in failure_result["groups"]
                ],
            },
            "all_pass_cluster_counts": {
                "failure_count": empty_result["failure_count"],
                "group_count": empty_result["group_count"],
                "groups": empty_result["groups"],
            },
            "verified": [
                "actual CLI evaluations against a local OpenAI-compatible fixture",
                "multiple failure reasons with representative rows and original check data",
                "preserved raw responses, pass flags, and complete check lists",
                "empty cluster response for an all-passing evaluation",
            ],
        }
        if args.output:
            (output / "summary.json").write_text(
                json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
            )
    finally:
        stop_process(app_process)
        provider.shutdown()
        provider.server_close()
        provider_thread.join(timeout=5)
        if temporary is not None:
            temporary.cleanup()
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
