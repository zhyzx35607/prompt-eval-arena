"""Exercise regression-suite creation and snapshot-based reruns through the CLI."""

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Thread


ROOT = Path(__file__).resolve().parents[1]


def start_provider_fixture() -> tuple[ThreadingHTTPServer, Thread]:
    class ProviderHandler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            if self.path != "/v1/chat/completions":
                self.send_error(404)
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                request = json.loads(self.rfile.read(length))
                prompt = request["messages"][-1]["content"]
                if "CASE: original regression question" in prompt:
                    answer = (
                        "incorrect answer"
                        if "Fixture mode: candidate" in prompt
                        else "correct answer v1"
                    )
                elif "CASE: stable question" in prompt:
                    answer = "stable answer"
                else:
                    self.send_error(400, "Unexpected prompt in regression-suite smoke")
                    return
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

        def log_message(self, _format: str, *_args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), ProviderHandler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def run_cli(environment: dict[str, str], timeout: int, *arguments: str) -> dict:
    command = [sys.executable, "-m", "prompt_arena.cli", *arguments]
    completed = subprocess.run(
        command, cwd=ROOT, env=environment, capture_output=True, text=True,
        timeout=timeout, check=False,
    )
    if completed.returncode:
        raise RuntimeError(
            f"CLI command failed: {' '.join(command)}\n{completed.stdout}\n{completed.stderr}"
        )
    try:
        return json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError(
            f"CLI did not return valid JSON: {completed.stdout}\n{completed.stderr}"
        ) from error


def write_cases(path: Path, cases: list[dict]) -> None:
    path.write_text(
        "".join(json.dumps(case, ensure_ascii=False) + "\n" for case in cases),
        encoding="utf-8",
    )


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Exercise regression-suite snapshots and reruns with a local provider fixture."
    )
    parser.add_argument("--timeout", type=int, default=30, help="CLI subprocess timeout in seconds")
    args = parser.parse_args()

    with tempfile.TemporaryDirectory(prefix="regression-suite-smoke-") as temporary_directory:
        output = Path(temporary_directory)
        storage = output / "results"
        templates = output / "templates"
        storage.mkdir()
        templates.mkdir()
        cases_path = output / "cases.jsonl"
        config_path = output / "config.json"

        regression_case = {
            "id": "regression-case",
            "input": {"text": "CASE: original regression question"},
            "expected": "correct answer v1",
            "tags": ["billing", "release-blocker"],
            "checks": [{"type": "exact", "expected": "correct answer v1"}],
        }
        stable_case = {
            "id": "stable-case",
            "input": {"text": "CASE: stable question"},
            "expected": "stable answer",
            "tags": ["billing"],
            "checks": [{"type": "exact", "expected": "stable answer"}],
        }
        write_cases(cases_path, [regression_case, stable_case])
        (templates / "baseline.txt").write_text(
            "Fixture mode: baseline\n{{input.text}}\n", encoding="utf-8"
        )
        (templates / "candidate.txt").write_text(
            "Fixture mode: candidate\n{{input.text}}\n", encoding="utf-8"
        )

        provider, provider_thread = start_provider_fixture()
        config_path.write_text(json.dumps({
            "cases": str(cases_path),
            "templates_dir": str(templates),
            "storage_dir": str(storage),
            "failure_workbench_dir": str(output / "failure-workbench"),
            "provider": {
                "type": "openai-compatible",
                "base_url": f"http://127.0.0.1:{provider.server_port}/v1",
                "model": "offline-regression-suite-smoke",
                "timeout": 5,
            },
        }, ensure_ascii=False, indent=2), encoding="utf-8")

        environment = os.environ.copy()
        environment["PYTHONPATH"] = str(ROOT / "src") + (
            os.pathsep + environment["PYTHONPATH"] if environment.get("PYTHONPATH") else ""
        )
        try:
            baseline_run = run_cli(
                environment, args.timeout, "run", "--config", str(config_path), "--template", "Baseline"
            )
            candidate_run = run_cli(
                environment, args.timeout, "run", "--config", str(config_path), "--template", "Candidate"
            )
            assert baseline_run["provider_errors"] == [], baseline_run
            assert candidate_run["provider_errors"] == [], candidate_run
            assert baseline_run["selected_case_ids"] == candidate_run["selected_case_ids"] == [
                "regression-case", "stable-case",
            ]

            evaluations = [
                json.loads((storage / f"{run['evaluation_id']}.json").read_text(encoding="utf-8"))
                for run in (baseline_run, candidate_run)
            ]
            rows = [
                {row["case_id"]: row for row in evaluation["variants"][0]["rows"]}
                for evaluation in evaluations
            ]
            assert rows[0]["regression-case"]["response"] == "correct answer v1"
            assert rows[0]["regression-case"]["passed"] is True
            assert rows[1]["regression-case"]["response"] == "incorrect answer"
            assert rows[1]["regression-case"]["passed"] is False
            assert rows[0]["stable-case"]["passed"] is True
            assert rows[1]["stable-case"]["passed"] is True

            created = run_cli(
                environment, args.timeout,
                "regression-suite", "create", "--config", str(config_path),
                "--name", "Regression suite smoke",
                "--baseline-id", baseline_run["evaluation_id"],
                "--candidate-id", candidate_run["evaluation_id"],
            )
            suite_id = created["id"]
            assert created["case_count"] == 1, created
            assert created["cases"][0]["case_id"] == "regression-case", created
            assert created["cases"][0]["case"] == regression_case, created

            listed = run_cli(
                environment, args.timeout, "regression-suite", "list", "--config", str(config_path)
            )
            assert [suite["id"] for suite in listed] == [suite_id], listed

            changed_case = {
                **regression_case,
                "input": {"text": "CASE: changed source question"},
                "expected": "changed expected answer",
                "tags": ["changed-label"],
            }
            write_cases(cases_path, [changed_case, stable_case])
            (templates / "repaired.txt").write_text(
                "Fixture mode: repaired\n{{input.text}}\n", encoding="utf-8"
            )

            rerun = run_cli(
                environment, args.timeout,
                "regression-suite", "run", "--config", str(config_path),
                "--suite-id", suite_id, "--template", "Repaired",
            )
            assert len(rerun["cases"]) == 1, rerun
            rerun_case = rerun["cases"][0]
            assert rerun_case["case_id"] == "regression-case", rerun_case
            assert rerun_case["baseline_response"] == "correct answer v1", rerun_case
            assert rerun_case["candidate_response"] == "correct answer v1", rerun_case
            assert rerun_case["baseline_score"] == 100.0, rerun_case
            assert rerun_case["candidate_score"] == 100.0, rerun_case
            assert rerun_case["score_delta"] == 0.0, rerun_case
            assert rerun_case["status"] == "持平", rerun_case

            shown = run_cli(
                environment, args.timeout,
                "regression-suite", "show", "--config", str(config_path), "--suite-id", suite_id,
            )
            saved_case = shown["cases"][0]
            latest_case = shown["latest_run"]["cases"][0]
            assert saved_case["case"] == regression_case, saved_case
            assert saved_case["input"] == regression_case["input"], saved_case
            assert saved_case["tags"] == regression_case["tags"], saved_case
            assert latest_case["input"] == regression_case["input"], latest_case
            assert latest_case["tags"] == regression_case["tags"], latest_case
            assert latest_case["baseline_score"] == latest_case["candidate_score"] == 100.0, latest_case
            assert latest_case["score_delta"] == 0.0 and latest_case["status"] == "持平", latest_case

            print(json.dumps({
                "suite_id": suite_id,
                "regression_case_id": saved_case["case_id"],
                "snapshot_preserved_after_source_edit": True,
                "rerun_status": latest_case["status"],
                "rerun_scores": [latest_case["baseline_score"], latest_case["candidate_score"]],
            }, ensure_ascii=False, indent=2))
        finally:
            provider.shutdown()
            provider.server_close()
            provider_thread.join(timeout=5)


if __name__ == "__main__":
    main()
