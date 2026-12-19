"""Verify failed evaluations export and replay as an isolated JSONL dataset."""

import copy
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Lock, Thread
from uuid import uuid4

import yaml


ROOT = Path(__file__).resolve().parents[1]
TEMPLATE_NAME = "Failed Case Dataset Smoke"
PASSING_CASE_ID = "dataset-smoke-passing"
FAILED_CASE_ID = "dataset-smoke-failed"
ERROR_CASE_ID = "dataset-smoke-error"
FAILURE_EXPECTED = "reference answer for the failed case"
FAILURE_INITIAL_RESPONSE = "incorrect initial response"

CASES = [
    {
        "id": PASSING_CASE_ID,
        "input": {"text": "dataset-smoke: passing"},
        "expected": "passing response",
        "checks": [{"type": "exact", "expected": "passing response"}],
        "tags": ["smoke", "passing"],
    },
    {
        "id": FAILED_CASE_ID,
        "input": {"text": "dataset-smoke: failed"},
        "expected": FAILURE_EXPECTED,
        "checks": [{"type": "exact", "expected": FAILURE_EXPECTED}],
        "tags": ["smoke", "failed"],
    },
    {
        "id": ERROR_CASE_ID,
        "input": {"text": "dataset-smoke: error"},
        "expected": "unused because generation fails",
        "checks": [{"type": "exact", "expected": "unused because generation fails"}],
        "tags": ["smoke", "error"],
    },
]


class LocalProviderHandler(BaseHTTPRequestHandler):
    calls: list[str] = []
    counts: dict[str, int] = {}
    lock = Lock()

    def do_POST(self) -> None:
        if self.path != "/v1/chat/completions":
            self.send_error(404, "Unexpected provider path")
            return
        try:
            payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            prompt = payload["messages"][-1]["content"]
            case_id = next((case["id"] for case in CASES
                            if f"CASE: {case['input']['text']}" in prompt), None)
            if case_id is None:
                raise ValueError(f"Unexpected prompt: {prompt!r}")
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
            self.send_error(400, str(error))
            return

        with self.lock:
            self.calls.append(case_id)
            call_number = self.counts.get(case_id, 0) + 1
            self.counts[case_id] = call_number

        if case_id == ERROR_CASE_ID:
            self.send_error(400, "intentional smoke execution error")
            return
        if case_id == PASSING_CASE_ID:
            answer = "passing response"
        elif call_number == 1:
            answer = FAILURE_INITIAL_RESPONSE
        else:
            answer = FAILURE_EXPECTED

        response = json.dumps({
            "choices": [{"message": {"role": "assistant", "content": answer}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(response)))
        self.end_headers()
        self.wfile.write(response)

    def log_message(self, *_args: object) -> None:
        pass


def write_cases(path: Path, cases: list[dict]) -> None:
    path.write_text(
        "".join(json.dumps(case, ensure_ascii=False) + "\n" for case in cases),
        encoding="utf-8",
    )


def run_cli(environment: dict[str, str], *arguments: str) -> dict:
    command = [sys.executable, "-m", "prompt_arena.cli", *arguments]
    completed = subprocess.run(
        command,
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
    )
    if completed.returncode:
        raise AssertionError(
            f"CLI failed ({completed.returncode}): {' '.join(command)}\n"
            f"stdout:\n{completed.stdout}\nstderr:\n{completed.stderr}"
        )
    try:
        result = json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        raise AssertionError(
            f"CLI did not return JSON:\n{completed.stdout}\n{completed.stderr}"
        ) from error
    if not isinstance(result, dict):
        raise AssertionError(f"CLI returned an unexpected JSON value: {result!r}")
    return result


def make_config(
    config_path: Path,
    cases_path: Path,
    template_dir: Path,
    storage_dir: Path,
    provider_port: int,
) -> None:
    config_path.write_text(yaml.safe_dump({
        "cases": str(cases_path),
        "templates_dir": str(template_dir),
        "storage_dir": str(storage_dir),
        "provider": {
            "type": "openai-compatible",
            "base_url": f"http://127.0.0.1:{provider_port}/v1",
            "model": "failed-case-dataset-smoke",
            "temperature": 0,
            "timeout": 5,
        },
    }), encoding="utf-8")


def main() -> None:
    LocalProviderHandler.calls = []
    LocalProviderHandler.counts = {}
    LocalProviderHandler.lock = Lock()

    temp_root = os.environ.get("TMPDIR")
    with tempfile.TemporaryDirectory(
        prefix="failed-case-dataset-smoke-", dir=temp_root,
    ) as scratch:
        work = Path(scratch)
        source_cases_path = work / "source-cases.jsonl"
        write_cases(source_cases_path, CASES)
        template_dir = work / "templates"
        template_dir.mkdir()
        (template_dir / "failed-case-dataset-smoke.md").write_text(
            "CASE: {{text}}", encoding="utf-8",
        )
        storage_dir = work / "results"
        storage_dir.mkdir()
        source_config_path = work / "source-config.yaml"
        exported_cases_path = work / "exports" / "failed-cases.jsonl"
        errors_export_path = work / "exports" / "failed-cases-with-errors.jsonl"
        fallback_export_path = work / "exports" / "legacy-failed-cases.jsonl"
        empty_cases_path = work / "passing-cases.jsonl"
        empty_config_path = work / "passing-config.yaml"
        empty_export_path = work / "exports" / "no-failures.jsonl"

        provider = ThreadingHTTPServer(("127.0.0.1", 0), LocalProviderHandler)
        provider_thread = Thread(target=provider.serve_forever, daemon=True)
        provider_thread.start()
        environment = os.environ.copy()
        source_path = str(ROOT / "src")
        environment["PYTHONPATH"] = os.pathsep.join(
            path for path in (source_path, environment.get("PYTHONPATH", "")) if path
        )
        make_config(
            source_config_path,
            source_cases_path,
            template_dir,
            storage_dir,
            provider.server_port,
        )

        try:
            source_cases_bytes = source_cases_path.read_bytes()
            first_run = run_cli(
                environment,
                "run", "--config", str(source_config_path), "--template", TEMPLATE_NAME,
            )
            assert first_run["case_count"] == len(CASES), first_run
            assert first_run["selected_case_ids"] == [case["id"] for case in CASES], first_run
            evaluation_id = first_run["evaluation_id"]
            saved_evaluation_path = storage_dir / f"{evaluation_id}.json"
            saved_evaluation_bytes = saved_evaluation_path.read_bytes()
            saved_evaluation = json.loads(saved_evaluation_bytes)
            variant = next(item for item in saved_evaluation["variants"] if item["name"] == TEMPLATE_NAME)
            rows = {row["case_id"]: row for row in variant["rows"]}
            assert rows[PASSING_CASE_ID]["passed"] is True, rows[PASSING_CASE_ID]
            assert rows[FAILED_CASE_ID]["passed"] is False, rows[FAILED_CASE_ID]
            assert rows[FAILED_CASE_ID]["response"] == FAILURE_INITIAL_RESPONSE, rows[FAILED_CASE_ID]
            assert rows[ERROR_CASE_ID].get("error"), rows[ERROR_CASE_ID]
            assert not rows[ERROR_CASE_ID].get("response"), rows[ERROR_CASE_ID]
            assert LocalProviderHandler.calls == [PASSING_CASE_ID, FAILED_CASE_ID, ERROR_CASE_ID], (
                LocalProviderHandler.calls
            )

            export = run_cli(
                environment,
                "evaluation", "export-failed-cases",
                "--config", str(source_config_path),
                "--evaluation-id", evaluation_id,
                "--variant", TEMPLATE_NAME,
                "--output", str(exported_cases_path),
            )
            exported_cases = [
                json.loads(line)
                for line in exported_cases_path.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            assert export["exported_count"] == 1, export
            assert export["skipped_execution_errors"] == 1, export
            assert [case["provenance"]["case_id"] for case in exported_cases] == [FAILED_CASE_ID], (
                exported_cases
            )
            exported_case = exported_cases[0]
            assert exported_case["input"] == CASES[1]["input"], exported_case
            assert exported_case["expected"] == CASES[1]["expected"], exported_case
            assert exported_case["checks"] == CASES[1]["checks"], exported_case
            assert exported_case["id"] == f"failure-{FAILED_CASE_ID}", exported_case

            include_errors = run_cli(
                environment,
                "evaluation", "export-failed-cases",
                "--config", str(source_config_path),
                "--evaluation-id", evaluation_id,
                "--variant", TEMPLATE_NAME,
                "--include-errors",
                "--output", str(errors_export_path),
            )
            errors_exported_cases = [
                json.loads(line)
                for line in errors_export_path.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
            assert include_errors["exported_count"] == 2, include_errors
            assert include_errors["execution_error_ids"] == [ERROR_CASE_ID], include_errors
            assert {case["provenance"]["case_id"] for case in errors_exported_cases} == {
                FAILED_CASE_ID, ERROR_CASE_ID,
            }, errors_exported_cases

            legacy_evaluation = copy.deepcopy(saved_evaluation)
            legacy_evaluation_id = str(uuid4())
            legacy_evaluation["id"] = legacy_evaluation_id
            legacy_variant = next(
                item for item in legacy_evaluation["variants"]
                if item["name"] == TEMPLATE_NAME
            )
            legacy_variant["rows"] = [copy.deepcopy(rows[FAILED_CASE_ID])]
            for field in ("case", "input", "expected", "tags"):
                legacy_variant["rows"][0].pop(field, None)
            (storage_dir / f"{legacy_evaluation_id}.json").write_text(
                json.dumps(legacy_evaluation), encoding="utf-8",
            )
            fallback_export = run_cli(
                environment,
                "evaluation", "export-failed-cases",
                "--config", str(source_config_path),
                "--evaluation-id", legacy_evaluation_id,
                "--variant", TEMPLATE_NAME,
                "--source-dataset", str(source_cases_path),
                "--output", str(fallback_export_path),
            )
            fallback_case = json.loads(fallback_export_path.read_text(encoding="utf-8"))
            assert fallback_export["exported_count"] == 1, fallback_export
            assert fallback_case["input"] == CASES[1]["input"], fallback_case
            assert fallback_case["expected"] == CASES[1]["expected"], fallback_case
            assert fallback_case["checks"] == CASES[1]["checks"], fallback_case

            write_cases(empty_cases_path, [CASES[0]])
            make_config(
                empty_config_path,
                empty_cases_path,
                template_dir,
                storage_dir,
                provider.server_port,
            )
            passing_run = run_cli(
                environment,
                "run", "--config", str(empty_config_path), "--template", TEMPLATE_NAME,
            )
            empty_export = run_cli(
                environment,
                "evaluation", "export-failed-cases",
                "--config", str(empty_config_path),
                "--evaluation-id", passing_run["evaluation_id"],
                "--output", str(empty_export_path),
            )
            assert empty_export["exported_count"] == 0, empty_export
            assert empty_export["empty_dataset"] is True, empty_export
            assert empty_export["message"] == "没有符合条件的失败样例，已创建空 JSONL 文件", empty_export
            assert empty_export_path.read_bytes() == b""

            replay_config_path = work / "replay-config.yaml"
            make_config(
                replay_config_path,
                source_cases_path,
                template_dir,
                storage_dir,
                provider.server_port,
            )
            requests_before_replay = len(LocalProviderHandler.calls)
            replay = run_cli(
                environment,
                "run", "--config", str(replay_config_path),
                "--cases-file", str(exported_cases_path), "--template", TEMPLATE_NAME,
            )
            assert replay["case_count"] == 1, replay
            assert replay["selected_case_ids"] == [exported_case["id"]], replay
            assert len(LocalProviderHandler.calls) == requests_before_replay + 1, LocalProviderHandler.calls
            assert LocalProviderHandler.calls[-1] == FAILED_CASE_ID, LocalProviderHandler.calls

            replay_saved = json.loads((storage_dir / f"{replay['evaluation_id']}.json").read_text(encoding="utf-8"))
            replay_variant = next(item for item in replay_saved["variants"] if item["name"] == TEMPLATE_NAME)
            assert len(replay_variant["rows"]) == 1, replay_variant["rows"]
            assert replay_variant["rows"][0]["case_id"] == exported_case["id"]
            assert replay_variant["rows"][0]["case"] == exported_case
            assert replay_variant["rows"][0]["passed"] is True, replay_variant["rows"][0]
            assert source_cases_path.read_bytes() == source_cases_bytes
            assert saved_evaluation_path.read_bytes() == saved_evaluation_bytes

            print(json.dumps({
                "result": "PASS",
                "scope": "本地协议流程回放，不代表真实模型质量",
                "source_evaluation": evaluation_id,
                "exported_case_count": len(exported_cases),
                "included_execution_errors": len(errors_exported_cases) - len(exported_cases),
                "source_dataset_fallback_count": fallback_export["exported_count"],
                "empty_dataset_message": empty_export["message"],
                "skipped_execution_errors": export["skipped_execution_errors"],
                "replayed_case_id": exported_case["id"],
                "provider_requests": len(LocalProviderHandler.calls),
                "source_dataset_unchanged": True,
                "source_evaluation_unchanged": True,
            }, ensure_ascii=False, indent=2))
        finally:
            provider.shutdown()
            provider.server_close()
            provider_thread.join(timeout=2)


if __name__ == "__main__":
    main()
