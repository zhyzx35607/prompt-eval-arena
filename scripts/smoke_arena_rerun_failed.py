"""使用本地 HTTP 合成回放验证执行错误样本的预览、重跑和导出。"""

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import threading

import yaml


ROOT = Path(__file__).resolve().parents[1]
MODEL = "local-replay-rerun-failed-smoke"
VARIANT = "Rerun Failed Local Replay"
SOURCE_CASE_IDS = ["full-pass", "low-score", "provider-error"]
RERUN_CASE_IDS = ["provider-error"]
CLEAN_CASE_ID = "clean-pass"
REPLAY_RESPONSE = "local-replay-ok"


def make_case(case_id: str, expected: str) -> dict:
    return {
        "id": case_id,
        "input": {"text": f"SMOKE_CASE_ID={case_id}"},
        "expected": expected,
        "checks": [{"type": "exact", "expected": expected}],
    }


def write_cases(path: Path, cases: list[dict]) -> None:
    path.write_text(
        "".join(json.dumps(case, ensure_ascii=False) + "\n" for case in cases),
        encoding="utf-8",
    )


def start_provider_fixture():
    requests = []
    requests_lock = threading.Lock()
    failed_once = set()
    known_case_ids = set(SOURCE_CASE_IDS + [CLEAN_CASE_ID])

    class ProviderHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            if self.path != "/v1/chat/completions":
                self.send_error(404)
                return

            try:
                length = int(self.headers.get("Content-Length", "0"))
                request_body = json.loads(self.rfile.read(length))
                prompt = "\n".join(
                    message["content"]
                    for message in request_body["messages"]
                    if isinstance(message.get("content"), str)
                )
                case_id = next(
                    (item for item in known_case_ids if f"SMOKE_CASE_ID={item}" in prompt),
                    None,
                )
                if case_id is None:
                    raise ValueError(f"Unknown case in fixture request: {prompt!r}")
                with requests_lock:
                    request_id = f"local-replay-request-{len(requests) + 1:03d}"
                    should_fail = case_id == "provider-error" and case_id not in failed_once
                    requests.append({
                        "request_id": request_id,
                        "case_id": case_id,
                        "result": "intentional-error" if should_fail else "response",
                    })
                    if should_fail:
                        failed_once.add(case_id)
            except (KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
                self.send_error(400, str(error))
                return

            if should_fail:
                body = json.dumps({"error": {"message": "intentional local replay failure"}}).encode()
                self.send_response(400)
                self.send_header("X-Request-ID", request_id)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            body = json.dumps({
                "id": request_id,
                "choices": [{"message": {"role": "assistant", "content": REPLAY_RESPONSE}}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            }).encode("utf-8")
            self.send_response(200)
            self.send_header("X-Request-ID", request_id)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, _format, *_args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), ProviderHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, requests, requests_lock


def run_cli(
    environment: dict[str, str], args: list[str], timeout: int,
) -> tuple[subprocess.CompletedProcess, str]:
    command = [sys.executable, "-m", "prompt_arena.cli", *args]
    completed = subprocess.run(
        command,
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    pythonpath = environment.get("PYTHONPATH", "")
    displayed_command = shlex.join([
        "env",
        f"PYTHONPATH={pythonpath}",
        *command,
    ])
    if completed.returncode:
        raise RuntimeError(
            f"CLI command failed: {displayed_command}\n"
            f"stdout:\n{completed.stdout}\nstderr:\n{completed.stderr}"
        )
    return completed, displayed_command


def parse_json_output(completed: subprocess.CompletedProcess, label: str) -> dict:
    try:
        return json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError(
            f"{label} did not return valid JSON:\n{completed.stdout}\n{completed.stderr}"
        ) from error


def parse_rerun_output(completed: subprocess.CompletedProcess) -> dict:
    _, separator, output_json = completed.stdout.partition("\n")
    if not separator:
        raise RuntimeError(f"Rerun output did not contain a JSON result:\n{completed.stdout}")
    try:
        return json.loads(output_json)
    except json.JSONDecodeError as error:
        raise RuntimeError(f"Rerun output did not contain valid JSON:\n{completed.stdout}") from error


def read_evaluation(storage: Path, evaluation_id: str) -> tuple[Path, dict]:
    path = storage / f"{evaluation_id}.json"
    return path, json.loads(path.read_text(encoding="utf-8"))


def write_runtime_files(output: Path, provider_port: int) -> tuple[Path, Path, Path]:
    storage = output / "results"
    templates = output / "templates"
    storage.mkdir(parents=True, exist_ok=True)
    templates.mkdir(parents=True, exist_ok=True)
    (templates / "rerun_failed_local_replay.txt").write_text(
        "Replay {{input.text}}", encoding="utf-8",
    )
    source_cases_file = output / "source-cases.jsonl"
    clean_cases_file = output / "clean-cases.jsonl"
    write_cases(source_cases_file, [
        make_case("full-pass", REPLAY_RESPONSE),
        make_case("low-score", "expected-answer-from-another-source"),
        make_case("provider-error", REPLAY_RESPONSE),
    ])
    write_cases(clean_cases_file, [make_case(CLEAN_CASE_ID, REPLAY_RESPONSE)])
    config_path = output / "arena.yaml"
    config_path.write_text(yaml.safe_dump({
        "cases": str(source_cases_file),
        "templates_dir": str(templates),
        "storage_dir": str(storage),
        "provider": {
            "type": "openai-compatible",
            "base_url": f"http://127.0.0.1:{provider_port}/v1",
            "model": MODEL,
            "timeout": 5,
        },
    }, allow_unicode=True), encoding="utf-8")
    return config_path, source_cases_file, clean_cases_file


def request_snapshot(requests: list[dict], requests_lock: threading.Lock) -> list[dict]:
    with requests_lock:
        return list(requests)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--timeout", type=int, default=30, help="timeout in seconds for each CLI command")
    parser.add_argument("--output", type=Path, help="directory for config, evaluations, and summary")
    args = parser.parse_args()
    if args.timeout < 1:
        parser.error("--timeout must be greater than zero")

    output = args.output.resolve() if args.output else Path(
        tempfile.mkdtemp(prefix="arena-rerun-failed-smoke-"),
    )
    output.mkdir(parents=True, exist_ok=True)

    provider, provider_thread, requests, requests_lock = start_provider_fixture()
    executed_commands = []
    try:
        config_path, source_cases_file, clean_cases_file = write_runtime_files(
            output, provider.server_port,
        )
        environment = os.environ.copy()
        environment["PYTHONPATH"] = str(ROOT / "src") + (
            os.pathsep + environment["PYTHONPATH"] if environment.get("PYTHONPATH") else ""
        )

        initial_completed, command = run_cli(environment, [
            "run", "--config", str(config_path), "--cases-file", str(source_cases_file),
            "--template", VARIANT,
        ], args.timeout)
        executed_commands.append(command)
        initial = parse_json_output(initial_completed, "source run")
        source_path, source_evaluation = read_evaluation(output / "results", initial["evaluation_id"])
        source_bytes = source_path.read_bytes()
        source_rows = source_evaluation["variants"][0]["rows"]
        assert initial["selected_case_ids"] == SOURCE_CASE_IDS, initial
        assert [row["case_id"] for row in source_rows] == SOURCE_CASE_IDS, source_rows
        assert source_rows[0]["passed"] is True and not source_rows[0].get("error"), source_rows[0]
        assert source_rows[1]["passed"] is False and not source_rows[1].get("error"), source_rows[1]
        assert source_rows[2].get("error") and source_rows[2]["checks"] == [], source_rows[2]
        assert len(initial.get("provider_errors", [])) == 1, initial
        initial_requests = request_snapshot(requests, requests_lock)
        assert [item["case_id"] for item in initial_requests] == SOURCE_CASE_IDS, initial_requests

        preview_completed, command = run_cli(environment, [
            "evaluation", "preview-failed", "--config", str(config_path),
            "--evaluation-id", initial["evaluation_id"], "--variant", VARIANT,
        ], args.timeout)
        executed_commands.append(command)
        preview_output = preview_completed.stdout
        assert "执行错误样例共 1 条" in preview_output, preview_output
        assert "provider-error" in preview_output, preview_output
        assert "full-pass" not in preview_output and "low-score" not in preview_output, preview_output
        assert request_snapshot(requests, requests_lock) == initial_requests
        assert source_path.read_bytes() == source_bytes

        rerun_completed, command = run_cli(environment, [
            "evaluation", "rerun-failed", "--config", str(config_path),
            "--evaluation-id", initial["evaluation_id"], "--variant", VARIANT, "--errors",
        ], args.timeout)
        executed_commands.append(command)
        assert "本次将重跑 1 条样例" in rerun_completed.stdout, rerun_completed.stdout
        rerun_result = parse_rerun_output(rerun_completed)
        assert rerun_result["selected_case_ids"] == RERUN_CASE_IDS, rerun_result
        assert rerun_result["case_count"] == len(RERUN_CASE_IDS), rerun_result
        rerun_path, rerun_evaluation = read_evaluation(output / "results", rerun_result["evaluation_id"])
        rerun_variant = rerun_evaluation["variants"][0]
        assert [row["case_id"] for row in rerun_variant["rows"]] == RERUN_CASE_IDS, rerun_variant
        assert rerun_evaluation["rerun_source"] == {
            "evaluation_id": initial["evaluation_id"],
            "variant_name": VARIANT,
            "case_ids": RERUN_CASE_IDS,
        }, rerun_evaluation.get("rerun_source")
        assert rerun_variant["rows"][0]["response"] == REPLAY_RESPONSE, rerun_variant["rows"]
        assert not rerun_variant["rows"][0].get("error"), rerun_variant["rows"][0]
        after_rerun_requests = request_snapshot(requests, requests_lock)
        assert [item["case_id"] for item in after_rerun_requests] == SOURCE_CASE_IDS + RERUN_CASE_IDS
        assert source_path.read_bytes() == source_bytes, "Rerun changed the source evaluation JSON"

        rerun_export_path = output / "rerun-export.json"
        export_completed, command = run_cli(environment, [
            "evaluation", "export", "--config", str(config_path),
            "--evaluation-id", rerun_result["evaluation_id"], "--format", "json",
            "--output", str(rerun_export_path),
        ], args.timeout)
        executed_commands.append(command)
        export_result = parse_json_output(export_completed, "rerun export")
        assert export_result["evaluation_id"] == rerun_result["evaluation_id"], export_result
        assert export_result["format"] == "json", export_result
        assert export_result["output"] == str(rerun_export_path), export_result
        exported_evaluation = json.loads(rerun_export_path.read_text(encoding="utf-8"))
        assert exported_evaluation == rerun_evaluation, exported_evaluation
        after_export_requests = request_snapshot(requests, requests_lock)
        assert after_export_requests == after_rerun_requests, after_export_requests

        comparison_completed, command = run_cli(environment, [
            "evaluation", "compare-samples", "--config", str(config_path),
            "--baseline-id", initial["evaluation_id"],
            "--candidate-id", rerun_result["evaluation_id"],
            "--baseline-variant", VARIANT, "--candidate-variant", VARIANT,
        ], args.timeout)
        executed_commands.append(command)
        comparison = parse_json_output(comparison_completed, "source-to-rerun sample comparison")
        comparison_summary = comparison["summary"]
        assert comparison_summary["matched_cases"] == 1, comparison_summary
        assert comparison_summary["removed_cases"] == 2, comparison_summary
        assert comparison_summary["added_cases"] == 0, comparison_summary
        assert comparison_summary["incomparable_cases"] == 1, comparison_summary
        assert comparison_summary["comparable_score_cases"] == 0, comparison_summary
        removed_ids = {
            sample["case_id"] for sample in comparison["samples"]
            if sample["status"] == "移除样本"
        }
        assert removed_ids == {"full-pass", "low-score"}, comparison["samples"]

        reverse_completed, command = run_cli(environment, [
            "evaluation", "compare-samples", "--config", str(config_path),
            "--baseline-id", rerun_result["evaluation_id"],
            "--candidate-id", initial["evaluation_id"],
            "--baseline-variant", VARIANT, "--candidate-variant", VARIANT,
        ], args.timeout)
        executed_commands.append(command)
        reverse_comparison = parse_json_output(reverse_completed, "rerun-to-source sample comparison")
        reverse_comparison_summary = reverse_comparison["summary"]
        assert reverse_comparison_summary["matched_cases"] == 1, reverse_comparison_summary
        assert reverse_comparison_summary["added_cases"] == 2, reverse_comparison_summary
        assert reverse_comparison_summary["removed_cases"] == 0, reverse_comparison_summary
        assert reverse_comparison_summary["incomparable_cases"] == 1, reverse_comparison_summary
        assert reverse_comparison_summary["comparable_score_cases"] == 0, reverse_comparison_summary
        added_ids = {
            sample["case_id"] for sample in reverse_comparison["samples"]
            if sample["status"] == "新增样本"
        }
        assert added_ids == {"full-pass", "low-score"}, reverse_comparison["samples"]
        assert request_snapshot(requests, requests_lock) == after_export_requests
        assert source_path.read_bytes() == source_bytes

        clean_completed, command = run_cli(environment, [
            "run", "--config", str(config_path), "--cases-file", str(clean_cases_file),
            "--template", VARIANT,
        ], args.timeout)
        executed_commands.append(command)
        clean_run = parse_json_output(clean_completed, "clean source run")
        clean_path, clean_evaluation = read_evaluation(output / "results", clean_run["evaluation_id"])
        clean_row = clean_evaluation["variants"][0]["rows"][0]
        assert clean_run["selected_case_ids"] == [CLEAN_CASE_ID], clean_run
        assert clean_row["passed"] is True and not clean_row.get("error"), clean_row
        clean_requests = request_snapshot(requests, requests_lock)
        assert [item["case_id"] for item in clean_requests] == (
            SOURCE_CASE_IDS + RERUN_CASE_IDS + [CLEAN_CASE_ID]
        ), clean_requests
        evaluation_count_before_empty_ops = len(list((output / "results").glob("*.json")))

        clean_preview_completed, command = run_cli(environment, [
            "evaluation", "preview-failed", "--config", str(config_path),
            "--evaluation-id", clean_run["evaluation_id"], "--variant", VARIANT,
        ], args.timeout)
        executed_commands.append(command)
        assert "执行错误样例共 0 条" in clean_preview_completed.stdout, clean_preview_completed.stdout
        assert "无需重跑" in clean_preview_completed.stdout, clean_preview_completed.stdout
        assert request_snapshot(requests, requests_lock) == clean_requests

        empty_rerun_completed, command = run_cli(environment, [
            "evaluation", "rerun-failed", "--config", str(config_path),
            "--evaluation-id", clean_run["evaluation_id"], "--variant", VARIANT, "--errors",
        ], args.timeout)
        executed_commands.append(command)
        assert "本次将重跑 0 条样例" in empty_rerun_completed.stdout, empty_rerun_completed.stdout
        assert "未请求模型，也未创建新评测记录" in empty_rerun_completed.stdout, empty_rerun_completed.stdout
        assert request_snapshot(requests, requests_lock) == clean_requests
        assert len(list((output / "results").glob("*.json"))) == evaluation_count_before_empty_ops
        assert source_path.read_bytes() == source_bytes
        assert clean_path.is_file() and rerun_path.is_file()

        final_requests = request_snapshot(requests, requests_lock)
        summary = {
            "replay_notice": "响应来自本地 HTTP 合成回放，评分仅用于验证 CLI 流程。",
            "fixture_availability": "本地 HTTP 服务仅在脚本运行期间监听。",
            "fixture_address": f"http://127.0.0.1:{provider.server_port}/v1",
            "source_evaluation_id": initial["evaluation_id"],
            "rerun_evaluation_id": rerun_result["evaluation_id"],
            "rerun_export_path": str(rerun_export_path),
            "clean_evaluation_id": clean_run["evaluation_id"],
            "selected_rerun_case_ids": rerun_result["selected_case_ids"],
            "request_count": len(final_requests),
            "requests_by_stage": {
                "source_run": len(initial_requests),
                "initial_preview": 0,
                "error_rerun": len(after_rerun_requests) - len(initial_requests),
                "rerun_export": len(after_export_requests) - len(after_rerun_requests),
                "clean_run": len(clean_requests) - len(after_rerun_requests),
                "clean_preview_and_empty_rerun": 0,
            },
            "fixture_requests": final_requests,
            "source_to_rerun_comparison": comparison_summary,
            "rerun_to_source_comparison": reverse_comparison_summary,
            "source_evaluation_unchanged": source_path.read_bytes() == source_bytes,
            "empty_rerun_created_no_record": True,
            "executed_cli_commands": executed_commands,
            "output_dir": str(output),
        }
        (output / "summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
        )
    finally:
        provider.shutdown()
        provider.server_close()
        provider_thread.join(timeout=5)

    print("本地回放冒烟测试通过。")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print("\n本次执行的 CLI 命令")
    for command in executed_commands:
        print(command)


if __name__ == "__main__":
    main()
