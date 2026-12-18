"""通过真实 CLI 核验按失败和低分条件重跑已保存样例。"""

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


ROOT = Path(__file__).resolve().parents[1]
MODEL = "offline-rerun-failed-smoke"
VARIANT = "Evaluation Rerun Failed Smoke"
CASE_IDS = ["full-pass", "below-score", "at-threshold", "provider-error"]
RERUN_CASE_IDS = ["below-score", "provider-error"]


def free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def make_case(case_id: str, passing_checks: int) -> dict:
    checks = [
        {"type": "exact", "expected": "ok" if index < passing_checks else "not-ok"}
        for index in range(5)
    ]
    return {
        "id": case_id,
        "input": {"text": case_id},
        "expected": "ok",
        "checks": checks,
    }


def start_provider_fixture():
    requests = []
    requests_lock = threading.Lock()
    failed_once = set()

    class ProviderHandler(BaseHTTPRequestHandler):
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
                case_id = next((item for item in CASE_IDS if f"CASE: {item}" in prompt), None)
                if case_id is None:
                    raise ValueError(f"Fixture received an unknown case prompt: {prompt!r}")
                with requests_lock:
                    requests.append(case_id)
                    should_fail = case_id == "provider-error" and case_id not in failed_once
                    if should_fail:
                        failed_once.add(case_id)
            except (KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
                self.send_error(400, str(error))
                return
            if should_fail:
                self.send_error(400, "intentional initial provider failure")
                return
            response = json.dumps({
                "choices": [{"message": {"role": "assistant", "content": "ok"}}],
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
    return server, thread, requests, requests_lock


def run_cli(environment: dict[str, str], args: list[str], timeout: int) -> subprocess.CompletedProcess:
    command = [sys.executable, "-m", "prompt_arena.cli", *args]
    completed = subprocess.run(
        command, cwd=ROOT, env=environment, capture_output=True, text=True,
        timeout=timeout, check=False,
    )
    if completed.returncode:
        raise RuntimeError(
            f"CLI 命令执行失败：{' '.join(command)}\n{completed.stdout}\n{completed.stderr}"
        )
    return completed


def parse_json_output(completed: subprocess.CompletedProcess, label: str) -> dict:
    try:
        return json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError(f"{label}未返回有效 JSON：\n{completed.stdout}\n{completed.stderr}") from error


def read_evaluation(storage: Path, evaluation_id: str) -> tuple[Path, dict]:
    path = storage / f"{evaluation_id}.json"
    return path, json.loads(path.read_text(encoding="utf-8"))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--timeout", type=int, default=30, help="每条 CLI 命令的超时秒数")
    parser.add_argument("--output", type=Path, help="保留生成的配置、评测记录和摘要")
    args = parser.parse_args()
    if args.timeout < 1:
        parser.error("--timeout 必须大于零")

    output = args.output.resolve() if args.output else Path(tempfile.mkdtemp(prefix="eval-rerun-failed-smoke-"))
    output.mkdir(parents=True, exist_ok=True)
    storage = output / "results"
    storage.mkdir(exist_ok=True)
    templates = output / "templates"
    templates.mkdir(exist_ok=True)
    cases_path = output / "cases.jsonl"
    template_path = templates / "evaluation_rerun_failed_smoke.txt"
    config_path = output / "config.json"
    cases = [
        make_case("full-pass", 5),
        make_case("below-score", 3),
        make_case("at-threshold", 4),
        make_case("provider-error", 5),
    ]
    cases_path.write_text(
        "".join(json.dumps(case, ensure_ascii=False) + "\n" for case in cases), encoding="utf-8",
    )
    template_path.write_text("CASE: {{input.text}}\n", encoding="utf-8")

    provider, provider_thread, requests, requests_lock = start_provider_fixture()
    config_path.write_text(json.dumps({
        "cases": str(cases_path),
        "templates_dir": str(templates),
        "storage_dir": str(storage),
        "failure_workbench_dir": str(output / "failure-workbench"),
        "provider": {
            "type": "openai-compatible",
            "base_url": f"http://127.0.0.1:{provider.server_port}/v1",
            "model": MODEL,
            "timeout": 5,
        },
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(ROOT / "src") + (
        os.pathsep + environment["PYTHONPATH"] if environment.get("PYTHONPATH") else ""
    )

    summary = {}
    try:
        initial = parse_json_output(run_cli(environment, [
            "run", "--config", str(config_path), "--template", VARIANT,
        ], args.timeout), "初次评测")
        source_path, source_evaluation = read_evaluation(storage, initial["evaluation_id"])
        source_bytes = source_path.read_bytes()
        source_variant = source_evaluation["variants"][0]
        source_rows = source_variant["rows"]
        assert initial["selected_case_ids"] == CASE_IDS, initial
        assert [row["case_id"] for row in source_rows] == CASE_IDS, source_rows
        assert [sum(check["passed"] for check in row["checks"]) / len(row["checks"])
                for row in source_rows[:3]] == [1.0, 0.6, 0.8], source_rows[:3]
        assert source_rows[0]["passed"] is True, source_rows[0]
        assert source_rows[1]["passed"] is False, source_rows[1]
        assert source_rows[2]["passed"] is False, source_rows[2]
        assert source_rows[3].get("error") and source_rows[3]["checks"] == [], source_rows[3]
        with requests_lock:
            initial_requests = list(requests)
        assert initial_requests == CASE_IDS, initial_requests
        assert len(initial.get("provider_errors", [])) == 1, initial

        rerun = run_cli(environment, [
            "evaluation", "rerun-failed", "--config", str(config_path),
            "--evaluation-id", initial["evaluation_id"], "--variant", VARIANT,
            "--errors", "--below-score", "0.8",
        ], args.timeout)
        notice, separator, rerun_json = rerun.stdout.partition("\n")
        assert separator and "本次将重跑 2 条样例" in notice, rerun.stdout
        rerun_result = parse_json_output(
            subprocess.CompletedProcess(rerun.args, rerun.returncode, rerun_json, rerun.stderr),
            "失败样例重跑",
        )
        assert rerun_result["selected_case_ids"] == RERUN_CASE_IDS, rerun_result
        assert rerun_result["case_count"] == len(RERUN_CASE_IDS), rerun_result

        rerun_path, rerun_evaluation = read_evaluation(storage, rerun_result["evaluation_id"])
        rerun_variant = rerun_evaluation["variants"][0]
        assert rerun_evaluation["rerun_source"] == {
            "evaluation_id": initial["evaluation_id"],
            "variant_name": VARIANT,
            "case_ids": RERUN_CASE_IDS,
        }, rerun_evaluation.get("rerun_source")
        assert [row["case_id"] for row in rerun_variant["rows"]] == RERUN_CASE_IDS
        assert all(row["response"] == "ok" and not row.get("error") for row in rerun_variant["rows"])
        with requests_lock:
            after_rerun_requests = list(requests)
        assert after_rerun_requests == CASE_IDS + RERUN_CASE_IDS, after_rerun_requests
        assert source_path.read_bytes() == source_bytes, "重跑修改了源评测记录"

        comparison = parse_json_output(run_cli(environment, [
            "evaluation", "compare", "--config", str(config_path),
            "--baseline-id", initial["evaluation_id"],
            "--candidate-id", rerun_result["evaluation_id"],
            "--baseline-variant", VARIANT, "--candidate-variant", VARIANT,
        ], args.timeout), "评测对比")
        assert comparison["status"] == "comparable", comparison
        assert comparison["summary"]["matched_cases"] == len(RERUN_CASE_IDS), comparison["summary"]

        evaluation_count_before_zero_match = len(list(storage.glob("*.json")))
        zero_match = run_cli(environment, [
            "evaluation", "rerun-failed", "--config", str(config_path),
            "--evaluation-id", initial["evaluation_id"], "--variant", VARIANT,
            "--below-score", "0.5",
        ], args.timeout)
        assert "本次将重跑 0 条样例" in zero_match.stdout, zero_match.stdout
        assert "未请求模型，也未创建新评测记录" in zero_match.stdout, zero_match.stdout
        with requests_lock:
            after_zero_match_requests = list(requests)
        assert after_zero_match_requests == after_rerun_requests, after_zero_match_requests
        assert len(list(storage.glob("*.json"))) == evaluation_count_before_zero_match
        assert source_path.read_bytes() == source_bytes, "零命中重跑修改了源评测记录"
        assert rerun_path.is_file()

        summary = {
            "source_evaluation_id": initial["evaluation_id"],
            "rerun_evaluation_id": rerun_result["evaluation_id"],
            "fixture_requests": after_zero_match_requests,
            "rerun_case_ids": rerun_result["selected_case_ids"],
            "comparison_status": comparison["status"],
            "matched_cases": comparison["summary"]["matched_cases"],
            "zero_match_created_no_record": True,
            "source_evaluation_unchanged": True,
            "output_dir": str(output),
        }
        (output / "summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
        )
    finally:
        provider.shutdown()
        provider.server_close()
        provider_thread.join(timeout=5)
        if not args.output:
            shutil.rmtree(output, ignore_errors=True)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
