"""通过正式 CLI 验证逐样例回归对比。"""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import argparse
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading


ROOT = Path(__file__).resolve().parents[1]
SYNTHETIC_SOURCE_TAG = "脱敏本地合成数据"


def _free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def _fixture_response(prompt: str) -> str | None:
    mode = "candidate" if "MODE: candidate" in prompt else "baseline"
    case_id = next(
        (line.removeprefix("CASE: ") for line in prompt.splitlines() if line.startswith("CASE: ")),
        None,
    )
    if case_id == "provider-error" and mode == "candidate":
        return None
    responses = {
        ("improvement", "baseline"): "draft response",
        ("improvement", "candidate"): "strong response",
        ("regression", "baseline"): "accepted response",
        ("regression", "candidate"): "rejected response",
        ("still-failing", "baseline"): "steady response",
        ("still-failing", "candidate"): "steady response",
        ("still-passing", "baseline"): "steady response",
        ("still-passing", "candidate"): "steady response",
        ("quality-regression", "baseline"): "alpha beta",
        ("quality-regression", "candidate"): "alpha",
        ("scoring-rules-changed", "baseline"): "alpha basis answer",
        ("scoring-rules-changed", "candidate"): "beta basis answer",
        ("provider-error", "baseline"): "available response",
        ("baseline-only", "baseline"): "baseline answer",
        ("candidate-only", "candidate"): "candidate answer",
    }
    try:
        return responses[(case_id, mode)]
    except KeyError as error:
        raise ValueError(f"Unexpected fixture prompt: {prompt!r}") from error


def _start_provider_fixture():
    request_count = [0]
    request_count_lock = threading.Lock()

    class ProviderHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            if self.path != "/v1/chat/completions":
                self.send_error(404)
                return
            with request_count_lock:
                request_count[0] += 1
            try:
                content_length = int(self.headers.get("Content-Length", "0"))
                request = json.loads(self.rfile.read(content_length))
                prompt = request["messages"][0]["content"]
                answer = _fixture_response(prompt)
            except (KeyError, IndexError, TypeError, ValueError, json.JSONDecodeError) as error:
                self.send_error(400, str(error))
                return
            if answer is None:
                self.send_error(400, "fixture provider error")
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

    server = ThreadingHTTPServer(("127.0.0.1", _free_port()), ProviderHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def get_request_count() -> int:
        with request_count_lock:
            return request_count[0]

    return server, thread, get_request_count


def _run_cli(
    environment: dict[str, str], *arguments: str, output_path: Path | None = None,
) -> subprocess.CompletedProcess:
    command = [sys.executable, "-m", "prompt_arena.cli", *arguments]
    completed = subprocess.run(
        command, cwd=ROOT, env=environment, capture_output=True, text=True, timeout=60,
    )
    if output_path is not None:
        output_path.write_text(
            f"命令：{' '.join(command)}\n退出码：{completed.returncode}\n\n"
            f"标准输出：\n{completed.stdout}\n标准错误：\n{completed.stderr}",
            encoding="utf-8",
        )
    if completed.returncode:
        raise RuntimeError(
            f"CLI 命令失败（{completed.returncode}）：{' '.join(command)}\n"
            f"stdout:\n{completed.stdout}\nstderr:\n{completed.stderr}"
        )
    return completed


def _case(case_id: str, mode: str, checks: list[dict[str, str]]) -> dict:
    return {
        "id": case_id,
        "fixture_mode": mode,
        "input": {"text": f"Question for {case_id}"},
        "expected": f"Reference for {case_id}",
        "tags": [SYNTHETIC_SOURCE_TAG],
        "checks": checks,
    }


def _write_cases(path: Path, cases: list[dict]) -> None:
    path.write_text(
        "".join(json.dumps(case, ensure_ascii=False) + "\n" for case in cases),
        encoding="utf-8",
    )


def _read_evaluation(storage: Path, run: dict) -> dict:
    return json.loads((storage / f"{run['evaluation_id']}.json").read_text(encoding="utf-8"))


def _run_evaluation(environment: dict[str, str], config: Path, output_path: Path) -> dict:
    completed = _run_cli(
        environment, "run", "--config", str(config), "--template", "Regression",
        output_path=output_path,
    )
    return json.loads(completed.stdout)


def _compare_command(config: Path, baseline: dict, candidate: dict, *options: str) -> list[str]:
    return [
        "evaluation", "compare-samples", "--config", str(config),
        "--baseline-id", baseline["evaluation_id"], "--candidate-id", candidate["evaluation_id"], *options,
    ]


def main() -> None:
    parser = argparse.ArgumentParser(description="通过正式 CLI 验证已保存评测的逐样例对比")
    parser.add_argument(
        "--output", type=Path,
        help="将脱敏合成评测、正式 CLI 输出和 Markdown 报告保留在指定的空目录",
    )
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="prompt-arena-sample-regression-") as temporary_dir:
        if args.output is None:
            root = Path(temporary_dir)
        else:
            root = args.output.expanduser()
            if root.exists() and (not root.is_dir() or any(root.iterdir())):
                parser.error("--output 必须指向不存在或为空的目录")
            root.mkdir(parents=True, exist_ok=True)
        templates = root / "templates"
        templates.mkdir()
        command_outputs = root / "command-output"
        command_outputs.mkdir()
        cases_path = root / "cases.jsonl"
        storage = root / "results"
        (templates / "regression.txt").write_text(
            "MODE: {{fixture_mode}}\nCASE: {{id}}\n{{input.text}}\n", encoding="utf-8",
        )
        provider, provider_thread, get_request_count = _start_provider_fixture()
        config = root / "prompt-arena.json"
        config.write_text(json.dumps({
            "cases": str(cases_path),
            "templates_dir": str(templates),
            "storage_dir": str(storage),
            "provider": {
                "type": "openai-compatible",
                "base_url": f"http://127.0.0.1:{provider.server_port}/v1",
                "model": "offline-sample-regression-smoke",
                "timeout": 5,
            },
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        environment = os.environ.copy()
        environment["PYTHONPATH"] = str(ROOT / "src") + (
            os.pathsep + environment["PYTHONPATH"] if environment.get("PYTHONPATH") else ""
        )

        baseline_order = [
            _case("regression", "baseline", [{"type": "contains", "expected": "accepted"}]),
            _case("baseline-only", "baseline", [{"type": "contains", "expected": "baseline"}]),
            _case("still-failing", "baseline", [
                {"type": "contains", "expected": "bonus"},
                {"type": "contains", "expected": "excellent"},
            ]),
            _case("still-passing", "baseline", [{"type": "contains", "expected": "steady"}]),
            _case("quality-regression", "baseline", [
                {"type": "contains", "expected": "alpha"},
                {"type": "contains", "expected": "beta"},
            ]),
            _case("scoring-rules-changed", "baseline", [
                {"type": "contains", "expected": "alpha"},
            ]),
            _case("improvement", "baseline", [{"type": "contains", "expected": "strong"}]),
            _case("provider-error", "baseline", [{"type": "contains", "expected": "available"}]),
        ]
        candidate_order = [
            _case("candidate-only", "candidate", [{"type": "contains", "expected": "candidate"}]),
            _case("improvement", "candidate", [{"type": "contains", "expected": "strong"}]),
            _case("provider-error", "candidate", [{"type": "contains", "expected": "available"}]),
            _case("still-passing", "candidate", [{"type": "contains", "expected": "steady"}]),
            _case("still-failing", "candidate", [
                {"type": "contains", "expected": "bonus"},
                {"type": "contains", "expected": "excellent"},
            ]),
            _case("regression", "candidate", [{"type": "contains", "expected": "accepted"}]),
            _case("quality-regression", "candidate", [
                {"type": "contains", "expected": "alpha"},
                {"type": "contains", "expected": "beta"},
            ]),
            _case("scoring-rules-changed", "candidate", [
                {"type": "contains", "expected": "beta"},
            ]),
        ]

        try:
            _write_cases(cases_path, baseline_order)
            baseline_run = _run_evaluation(
                environment, config, command_outputs / "run-baseline.txt",
            )
            _write_cases(cases_path, candidate_order)
            candidate_run = _run_evaluation(
                environment, config, command_outputs / "run-candidate.txt",
            )
            baseline = _read_evaluation(storage, baseline_run)
            candidate = _read_evaluation(storage, candidate_run)

            expected_baseline_ids = [case["id"] for case in baseline_order]
            expected_candidate_ids = [case["id"] for case in candidate_order]
            assert baseline["selected_case_ids"] == expected_baseline_ids, baseline["selected_case_ids"]
            assert candidate["selected_case_ids"] == expected_candidate_ids, candidate["selected_case_ids"]
            baseline_rows = {row["case_id"]: row for row in baseline["variants"][0]["rows"]}
            candidate_rows = {row["case_id"]: row for row in candidate["variants"][0]["rows"]}
            assert all(
                row["case"].get("tags") == [SYNTHETIC_SOURCE_TAG]
                for row in [*baseline_rows.values(), *candidate_rows.values()]
            ), "样例必须显式标注为脱敏本地合成数据"
            assert baseline_rows["provider-error"]["checks"]
            assert candidate_rows["provider-error"]["response"] == ""
            assert candidate_rows["provider-error"]["checks"] == []
            assert candidate_rows["provider-error"].get("error")
            assert [check["passed"] for check in baseline_rows["quality-regression"]["checks"]] == [True, True]
            assert [check["passed"] for check in candidate_rows["quality-regression"]["checks"]] == [True, False]
            assert all(check["passed"] for check in baseline_rows["scoring-rules-changed"]["checks"])
            assert all(check["passed"] for check in candidate_rows["scoring-rules-changed"]["checks"])
            assert (
                baseline_rows["scoring-rules-changed"]["case"]["checks"]
                != candidate_rows["scoring-rules-changed"]["case"]["checks"]
            )
            assert all(check["passed"] for check in baseline_rows["still-passing"]["checks"])
            assert all(check["passed"] for check in candidate_rows["still-passing"]["checks"])
            assert not any(check["passed"] for check in baseline_rows["still-failing"]["checks"])
            assert not any(check["passed"] for check in candidate_rows["still-failing"]["checks"])

            requests_after_evaluations = get_request_count()
            expected_requests = len(baseline_order) + len(candidate_order)
            assert requests_after_evaluations == expected_requests, (
                f"provider 收到 {requests_after_evaluations} 次请求，预期 {expected_requests} 次"
            )

            baseline_path = storage / f"{baseline_run['evaluation_id']}.json"
            candidate_path = storage / f"{candidate_run['evaluation_id']}.json"
            original_run_bytes = (baseline_path.read_bytes(), candidate_path.read_bytes())

            provider.shutdown()
            provider.server_close()
            provider_thread.join(timeout=5)
            assert not provider_thread.is_alive(), "本地 provider fixture 未能停止"

            full = json.loads(_run_cli(
                environment, *_compare_command(config, baseline_run, candidate_run),
                output_path=command_outputs / "compare-json.txt",
            ).stdout)
            samples = {sample["case_id"]: sample for sample in full["samples"]}
            expected_statuses = {
                "improvement": "改进",
                "regression": "退化",
                "quality-regression": "退化",
                "still-passing": "无变化",
                "still-failing": "无变化",
                "provider-error": "不可比较",
                "scoring-rules-changed": "不可比较",
                "baseline-only": "移除样本",
                "candidate-only": "新增样本",
            }
            actual_statuses = {case_id: sample["status"] for case_id, sample in samples.items()}
            assert actual_statuses == expected_statuses, actual_statuses
            assert full["total_cases"] == len(expected_statuses)
            assert full["summary"]["total_cases"] == len(expected_statuses)
            assert full["cases"] == full["samples"]
            assert full["baseline"]["id"] == baseline_run["evaluation_id"]
            assert full["candidate"]["id"] == candidate_run["evaluation_id"]
            assert full["summary"]["pass_to_fail_cases"] == 2
            assert full["summary"]["fail_to_pass_cases"] == 1
            assert full["summary"]["still_passing_cases"] == 1
            assert full["summary"]["still_failing_cases"] == 1
            assert full["summary"]["incomparable_cases"] == 2
            assert samples["regression"]["pass_transition"] == "通过转失败"
            assert samples["improvement"]["pass_transition"] == "失败转通过"
            assert samples["still-passing"]["pass_transition"] == "保持通过"
            assert samples["still-failing"]["pass_transition"] == "保持失败"
            assert samples["provider-error"]["baseline"]["score"] is not None
            assert samples["provider-error"]["candidate"]["score"] == 0.0
            assert samples["provider-error"]["score_delta"] is None
            assert samples["provider-error"]["score_comparable"] is False
            assert samples["provider-error"]["comparison_reason"] == "execution_error"
            assert samples["provider-error"]["candidate"]["error"]
            assert samples["scoring-rules-changed"]["comparison_reason"] == "scoring_basis_mismatch"
            assert samples["scoring-rules-changed"]["score_comparable"] is False
            assert samples["scoring-rules-changed"]["score_delta"] is None
            assert samples["scoring-rules-changed"]["baseline"]["passed"] is True
            assert samples["scoring-rules-changed"]["candidate"]["passed"] is True
            assert samples["baseline-only"]["candidate"] is None
            assert samples["candidate-only"]["baseline"] is None

            filtered = json.loads(_run_cli(
                environment,
                *_compare_command(config, baseline_run, candidate_run, "--filter", "regressions-only"),
                output_path=command_outputs / "compare-regressions-json.txt",
            ).stdout)
            assert filtered["filter"] == "regressions-only"
            assert filtered["filtered_cases"] == 2
            assert {sample["case_id"] for sample in filtered["samples"]} == {
                "regression", "quality-regression",
            }
            assert all(sample["status"] == "退化" for sample in filtered["samples"])
            assert filtered["cases"] == filtered["samples"]

            markdown_path = root / "comparison.md"
            markdown_summary = _run_cli(
                environment,
                *_compare_command(
                    config, baseline_run, candidate_run,
                    "--format", "markdown", "--output", str(markdown_path),
                ),
                output_path=command_outputs / "compare-markdown.txt",
            ).stdout
            markdown = markdown_path.read_text(encoding="utf-8")
            assert "逐样本对比摘要" in markdown_summary
            assert f"基线评测 ID：{baseline_run['evaluation_id']}" in markdown_summary
            assert f"候选评测 ID：{candidate_run['evaluation_id']}" in markdown_summary
            assert "明细筛选：全部样本（9 条）" in markdown_summary
            assert "报告格式：Markdown" in markdown_summary
            assert f"基线评测 ID：{baseline_run['evaluation_id']}" in markdown
            assert f"候选评测 ID：{candidate_run['evaluation_id']}" in markdown
            assert SYNTHETIC_SOURCE_TAG in markdown
            assert "regression" in markdown and "quality-regression" in markdown
            assert "Question for regression" in markdown
            assert "accepted response" in markdown and "rejected response" in markdown
            assert "improvement" in markdown and "draft response" in markdown
            assert "strong response" in markdown
            assert "Question for quality-regression" in markdown
            assert "alpha beta" in markdown and "alpha" in markdown
            assert "scoring-rules-changed" in markdown
            assert "alpha basis answer" in markdown and "beta basis answer" in markdown
            assert "两侧评分依据不同" in markdown
            assert "provider-error" in markdown and "available response" in markdown
            assert "baseline-only" in markdown and "baseline answer" in markdown
            assert "candidate-only" in markdown and "candidate answer" in markdown
            assert (baseline_path.read_bytes(), candidate_path.read_bytes()) == original_run_bytes, (
                "比较命令不得修改已保存的评测运行"
            )
            assert get_request_count() == requests_after_evaluations, "比较命令不应请求模型 provider"
        finally:
            if provider_thread.is_alive():
                provider.shutdown()
                provider.server_close()
                provider_thread.join(timeout=5)

    print(
        "样本回归对比 smoke 通过：脱敏本地合成数据、通过/失败转变、单侧与不可比样本、"
        "评分依据不同时标记不可比较、Markdown 报告、原运行只读及零 provider 调用均已核验。"
    )
    if args.output is not None:
        print(f"烟测产物已保留：{root.resolve()}")


if __name__ == "__main__":
    main()
