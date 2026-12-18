"""Verify a failed evaluation runs and persists when launched outside the repo."""

import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Thread

import yaml


ROOT = Path(__file__).resolve().parents[1]
TEMPLATE_NAME = "Pytest Root Recovery Smoke"
CASE_ID = "pytest-root-recovery-case"
EXPECTED_RESPONSE = "expected response"
ACTUAL_RESPONSE = "intentionally incorrect response"
API_KEY_SENTINEL = "recovery-smoke-not-a-real-credential"


class LocalProviderHandler(BaseHTTPRequestHandler):
    calls = 0

    def do_POST(self) -> None:
        if self.path != "/v1/chat/completions":
            self.send_error(404, "Unexpected provider path")
            return
        if self.headers.get("Authorization") != f"Bearer {API_KEY_SENTINEL}":
            self.send_error(401, "Unexpected provider credentials")
            return
        try:
            payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            prompt = payload["messages"][-1]["content"]
            if f"CASE: {CASE_ID}" not in prompt:
                raise ValueError(f"Unexpected prompt: {prompt!r}")
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
            self.send_error(400, str(error))
            return

        type(self).calls += 1
        response = json.dumps({
            "choices": [{"message": {"role": "assistant", "content": ACTUAL_RESPONSE}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(response)))
        self.end_headers()
        self.wfile.write(response)

    def log_message(self, *_args: object) -> None:
        pass


def run_cli(environment: dict[str, str], config_path: Path) -> dict:
    command = [
        sys.executable, "-m", "prompt_arena.cli", "run",
        "--config", str(config_path), "--template", TEMPLATE_NAME,
    ]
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
    assert API_KEY_SENTINEL not in completed.stdout + completed.stderr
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


def main() -> None:
    LocalProviderHandler.calls = 0
    work = Path(tempfile.mkdtemp(prefix="eval-pytest-recovery-smoke-"))
    cases_path = work / "cases.jsonl"
    cases_path.write_text(json.dumps({
        "id": CASE_ID,
        "input": {"text": CASE_ID},
        "expected": EXPECTED_RESPONSE,
        "checks": [{"type": "exact", "expected": EXPECTED_RESPONSE}],
    }) + "\n", encoding="utf-8")
    template_dir = work / "templates"
    template_dir.mkdir()
    (template_dir / "pytest-root-recovery-smoke.md").write_text(
        "CASE: {{text}}", encoding="utf-8",
    )
    storage_dir = work / "results"
    config_path = work / "config.yaml"

    provider = ThreadingHTTPServer(("127.0.0.1", 0), LocalProviderHandler)
    provider_thread = Thread(target=provider.serve_forever, daemon=True)
    provider_thread.start()
    environment = os.environ.copy()
    source_path = str(ROOT / "src")
    environment["PYTHONPATH"] = os.pathsep.join(
        path for path in (source_path, environment.get("PYTHONPATH", "")) if path
    )
    config_path.write_text(yaml.safe_dump({
        "cases": str(cases_path),
        "templates_dir": str(template_dir),
        "storage_dir": str(storage_dir),
        "provider": {
            "type": "openai-compatible",
            "base_url": f"http://127.0.0.1:{provider.server_port}/v1",
            "model": "pytest-root-recovery-smoke",
            "api_key": API_KEY_SENTINEL,
            "temperature": 0,
            "timeout": 5,
        },
    }), encoding="utf-8")

    try:
        summary = run_cli(environment, config_path)
        assert summary["case_count"] == 1, summary
        evaluation_path = storage_dir / f"{summary['evaluation_id']}.json"
        persisted = evaluation_path.read_text(encoding="utf-8")
        assert API_KEY_SENTINEL not in persisted
        evaluation = json.loads(persisted)
        assert evaluation["id"] == summary["evaluation_id"], evaluation
        assert evaluation["case_count"] == 1, evaluation
        variant = next(
            item for item in evaluation["variants"]
            if item["name"] == TEMPLATE_NAME
        )
        assert len(variant["rows"]) == 1, variant
        row = variant["rows"][0]
        assert row["case_id"] == CASE_ID, row
        assert row["response"] == ACTUAL_RESPONSE, row
        assert not row.get("error"), row
        assert row["passed"] is False, row
        assert row["checks"] == [{
            "type": "exact",
            "passed": False,
            "detail": f"expected exactly {EXPECTED_RESPONSE!r}",
        }], row
        assert variant["pass_rate"] == variant["check_pass_rate"] == 0, variant
        assert LocalProviderHandler.calls == 1, LocalProviderHandler.calls

        print(json.dumps({
            "result": "PASS",
            "scope": "正式 CLI、本地协议评测、结果读取与失败评分核对；不代表真实模型质量",
            "evaluation_id": summary["evaluation_id"],
            "result_path": str(evaluation_path.resolve()),
            "case_count": evaluation["case_count"],
            "case_id": row["case_id"],
            "status": "scored_failed_case",
            "passed": row["passed"],
            "response": row["response"],
            "scores": row["checks"],
            "pass_rate": variant["pass_rate"],
            "check_pass_rate": variant["check_pass_rate"],
            "provider_requests": LocalProviderHandler.calls,
            "secret_check": "PASS",
            "cli_summary": summary,
        }, ensure_ascii=False, indent=2))
    finally:
        provider.shutdown()
        provider.server_close()
        provider_thread.join(timeout=2)


if __name__ == "__main__":
    main()
