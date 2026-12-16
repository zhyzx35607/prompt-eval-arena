"""Credential-free baseline comparison smoke with isolated evaluation records."""

from __future__ import annotations

import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
import tempfile
from threading import Thread


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.dont_write_bytecode = True

from prompt_arena.regression_baselines import render_markdown
from prompt_arena.runner import EvaluationRunner, load_cases


def evaluation_snapshot(storage_dir: Path) -> dict[Path, tuple[bytes, str]]:
    snapshot = {}
    for path in storage_dir.glob("*.json"):
        content = path.read_bytes()
        snapshot[path] = (content, hashlib.sha256(content).hexdigest())
    return snapshot


def main() -> None:
    request_count = 0

    class ModelHandler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            nonlocal request_count
            if self.path != "/v1/chat/completions":
                self.send_error(404)
                return
            try:
                payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
                model = payload["model"]
                prompt = payload["messages"][0]["content"]
                answers = {
                    ("smoke-baseline", "case-a"): "ALPHA",
                    ("smoke-candidate", "case-a"): "wrong",
                    ("smoke-baseline", "case-b"): "wrong",
                    ("smoke-candidate", "case-b"): "BETA",
                    ("smoke-baseline", "case-c"): "STABLE",
                    ("smoke-candidate", "case-c"): "STABLE",
                }
                answer = answers[(model, prompt)]
            except (KeyError, IndexError, TypeError, ValueError, json.JSONDecodeError) as error:
                self.send_error(400, str(error))
                return

            request_count += 1
            body = json.dumps({
                "choices": [{"message": {"role": "assistant", "content": answer}}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            }).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, _format: str, *_args: object) -> None:
            return

    model_server = ThreadingHTTPServer(("127.0.0.1", 0), ModelHandler)
    model_thread = Thread(target=model_server.serve_forever, daemon=True)
    model_thread.start()
    try:
        with tempfile.TemporaryDirectory(
            prefix="baseline-threshold-smoke-", dir=tempfile.gettempdir()
        ) as temporary_dir:
            root = Path(temporary_dir)
            cases_path = root / "cases.jsonl"
            cases = [
                {
                    "id": "case-a",
                    "input": {"text": "case-a"},
                    "expected": "ALPHA",
                    "checks": [{"type": "exact", "expected": "ALPHA"}],
                },
                {
                    "id": "case-b",
                    "input": {"text": "case-b"},
                    "expected": "BETA",
                    "checks": [{"type": "exact", "expected": "BETA"}],
                },
                {
                    "id": "case-c",
                    "input": {"text": "case-c"},
                    "expected": "STABLE",
                    "checks": [{"type": "exact", "expected": "STABLE"}],
                },
            ]
            cases_path.write_text(
                "".join(json.dumps(case) + "\n" for case in cases), encoding="utf-8"
            )
            templates_path = root / "templates"
            templates_path.mkdir()
            (templates_path / "smoke.txt").write_text("{{input.text}}", encoding="utf-8")

            storage_dir = root / "evaluations"
            config = {
                "cases_path": cases_path,
                "templates_path": templates_path,
                "storage_path": storage_dir,
                "provider": {
                    "type": "openai-compatible",
                    "base_url": f"http://127.0.0.1:{model_server.server_port}/v1",
                    "model": "smoke-baseline",
                },
            }
            runner = EvaluationRunner(config, load_cases(cases_path), storage_dir)

            baseline_run = runner.run([{
                "name": "Baseline prompt",
                "template": "{{input.text}}",
            }])
            baseline = runner.create_baseline(
                "Smoke baseline", baseline_run["id"], "Baseline prompt"
            )
            candidate_run = runner.rerun_baseline(
                baseline["id"],
                {"name": "Candidate prompt", "template": "{{input.text}}"},
                model="smoke-candidate",
            )

            assert candidate_run["selected_case_ids"] == [case["id"] for case in cases]
            original_records = evaluation_snapshot(storage_dir)
            assert len(original_records) == 2, original_records

            comparison = runner.compare_baseline(
                baseline["id"], candidate_run["id"], "Candidate prompt"
            )
            assert comparison["counts"] == {
                "total": 3,
                "regressions": 1,
                "improvements": 1,
                "unchanged": 1,
                "incomparable": 0,
            }, comparison["counts"]
            assert comparison["pass_rate_delta"] == 0, comparison["pass_rate_delta"]

            markdown = render_markdown(comparison)
            assert "# 发布回归摘要" in markdown
            assert "case-a" in markdown and "case-b" in markdown
            markdown_path = root / "comparison.md"
            markdown_path.write_text(markdown, encoding="utf-8")

            final_records = evaluation_snapshot(storage_dir)
            assert final_records == original_records, "Comparison/export changed evaluation JSON records"
            assert request_count == 6, f"Expected six fixture calls, received {request_count}"

            print(json.dumps({
                "baseline": baseline["name"],
                "candidate_evaluation": candidate_run["id"],
                "comparison_counts": comparison["counts"],
                "pass_rate_delta": comparison["pass_rate_delta"],
                "fixture_requests": request_count,
                "evaluation_records_unchanged": True,
                "evaluation_record_sha256": {
                    path.name: digest for path, (_content, digest) in original_records.items()
                },
                "markdown_exported": True,
                "artifacts_directory": str(root),
            }, indent=2))
    finally:
        model_server.shutdown()
        model_server.server_close()
        model_thread.join(timeout=5)


if __name__ == "__main__":
    main()
