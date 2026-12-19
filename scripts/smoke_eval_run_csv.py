"""通过真实 CLI 运行评测并逐行核验已保存评测的 CSV 导出。"""

import argparse
from collections.abc import Callable
import csv
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[1]
FIELDNAMES = (
    "case_id", "variant", "model", "input", "expected", "prompt", "response",
    "checks", "passed", "error", "latency_ms", "input_tokens", "output_tokens",
    "score", "explanation",
)
CASE_IDS = ("csv-complete", "csv-missing")
MODEL = "offline-eval-run-csv-smoke"


def fixture_response(prompt: str) -> str:
    variant = next((name for name in ("baseline", "candidate")
                    if prompt.startswith(f"Fixture variant: {name}\n")), None)
    case_id = next((case_id for case_id in CASE_IDS if f"CASE: {case_id}\n" in prompt), None)
    if variant is None or case_id is None:
        raise ValueError(f"无法识别测试请求：{prompt!r}")
    result = "待补充" if variant == "baseline" and case_id == "csv-missing" else "完整"
    return f'{variant} 中文回答,包含"引号"\n{case_id}\n{result}'


def start_provider_fixture() -> tuple[ThreadingHTTPServer, threading.Thread, Callable[[], int]]:
    request_count = 0
    request_lock = threading.Lock()

    class ProviderHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            nonlocal request_count
            if self.path != "/v1/chat/completions":
                self.send_error(404)
                return
            with request_lock:
                request_count += 1
            try:
                length = int(self.headers.get("Content-Length", "0"))
                request = json.loads(self.rfile.read(length))
                answer = fixture_response(request["messages"][0]["content"])
            except (KeyError, IndexError, TypeError, ValueError) as error:
                self.send_error(400, str(error))
                return
            response = json.dumps({
                "choices": [{"message": {"role": "assistant", "content": answer}}],
                "usage": {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18},
            }, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response)

        def log_message(self, _format, *_args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), ProviderHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def get_request_count() -> int:
        with request_lock:
            return request_count

    return server, thread, get_request_count


def run_cli(environment: dict[str, str], arguments: list[str], timeout: int) -> dict:
    command = [sys.executable, "-m", "prompt_arena.cli", *arguments]
    completed = subprocess.run(command, cwd=ROOT, env=environment, capture_output=True,
                               text=True, encoding="utf-8", timeout=timeout, check=False)
    if completed.returncode:
        raise RuntimeError(
            f"CLI 命令失败：{shlex.join(command)}\n{completed.stdout}\n{completed.stderr}"
        )
    try:
        return json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError(
            f"CLI 未返回有效 JSON：{shlex.join(command)}\n{completed.stdout}\n{completed.stderr}"
        ) from error


def csv_value(value: object) -> str:
    if value is None:
        return ""
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def export_and_check(environment: dict[str, str], config_path: Path, source_path: Path,
                     output_path: Path, timeout: int) -> list[dict[str, str]]:
    source_bytes = source_path.read_bytes()
    evaluation = json.loads(source_bytes)
    status = run_cli(environment, [
        "evaluation", "export", "--config", str(config_path),
        "--evaluation-id", evaluation["id"], "--format", "csv", "--output", str(output_path),
    ], timeout)
    assert source_path.read_bytes() == source_bytes, "CSV 导出修改了源评测文件"
    assert output_path.read_bytes().startswith(b"\xef\xbb\xbf"), "CSV 缺少 UTF-8 BOM"
    with output_path.open(encoding="utf-8-sig", newline="") as output_file:
        reader = csv.DictReader(output_file)
        assert tuple(reader.fieldnames or ()) == FIELDNAMES, f"CSV 列异常：{reader.fieldnames}"
        rows = list(reader)

    saved_rows = {
        (variant["name"], row["case_id"]): (variant, row)
        for variant in evaluation["variants"] for row in variant["rows"]
    }
    exported_keys = [(row["variant"], row["case_id"]) for row in rows]
    assert len(rows) == len(saved_rows), f"CSV 记录数异常：{len(rows)} != {len(saved_rows)}"
    assert len(set(exported_keys)) == len(rows), f"CSV 包含重复记录：{exported_keys}"
    assert set(exported_keys) == set(saved_rows), f"CSV 记录标识异常：{exported_keys}"
    assert status == {
        "evaluation_id": evaluation["id"], "format": "csv",
        "exported_count": len(rows), "output": str(output_path),
    }, f"CLI 导出摘要异常：{status}"

    for exported in rows:
        key = (exported["variant"], exported["case_id"])
        variant, saved = saved_rows[key]
        checks = saved.get("checks", [])
        case = saved.get("case", {})
        passed = saved.get("passed")
        expected = {
            "case_id": saved["case_id"],
            "variant": variant["name"],
            "model": saved.get("model") or variant.get("model") or evaluation.get("model", ""),
            "input": csv_value(saved.get("input", case.get("input"))),
            "expected": csv_value(saved.get("expected", case.get("expected"))),
            "prompt": saved.get("prompt", ""),
            "response": saved.get("response", ""),
            "checks": json.dumps(checks, ensure_ascii=False),
            "passed": "" if passed is None else str(passed),
            "score": csv_value(saved.get("score")),
            "explanation": csv_value(saved["explanation"]) if "explanation" in saved else
            "\n".join(csv_value(check["detail"]) for check in checks
                     if check.get("detail") is not None),
        }
        for field in ("error", "latency_ms", "input_tokens", "output_tokens"):
            expected[field] = "" if saved.get(field) is None else str(saved[field])
        assert exported == expected, f"CSV 记录 {key!r} 与源评测不符：\n{exported!r}\n{expected!r}"
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, add_help=False)
    parser.add_argument("-h", "--help", action="help", help="显示此帮助信息并退出")
    parser.add_argument("--timeout", type=int, default=30, help="每条 CLI 命令的超时秒数（默认 30）")
    args = parser.parse_args()
    if args.timeout <= 0:
        parser.error("--timeout 必须大于零")

    with TemporaryDirectory(prefix="eval-run-csv-smoke-") as temporary:
        workspace = Path(temporary)
        templates = workspace / "templates"
        templates.mkdir()
        storage = workspace / "results"
        cases_path = workspace / "cases.jsonl"
        config_path = workspace / "config.json"
        cases = [
            {
                "id": CASE_IDS[0],
                "input": {"text": f'CASE: {CASE_IDS[0]}\n你好,世界\n第二行 "引号"'},
                "expected": {"text": "中文预期,答案\n第二行"},
                "checks": [{"type": "contains", "expected": "中文回答,包含"},
                           {"type": "contains", "expected": "完整"}],
            },
            {
                "id": CASE_IDS[1],
                "input": {"text": f"CASE: {CASE_IDS[1]}\n缺少预期,答案\n下一行"},
                "checks": [{"type": "contains", "expected": "中文回答,包含"},
                           {"type": "contains", "expected": "完整"}],
            },
        ]
        cases_path.write_text("".join(json.dumps(case, ensure_ascii=False) + "\n" for case in cases),
                              encoding="utf-8")
        for name in ("baseline", "candidate"):
            (templates / f"{name}.txt").write_text(
                f"Fixture variant: {name}\n{{{{input.text}}}}\n", encoding="utf-8",
            )
        environment = os.environ.copy()
        environment["PYTHONPATH"] = str(ROOT / "src") + (
            os.pathsep + environment["PYTHONPATH"] if environment.get("PYTHONPATH") else ""
        )
        environment["PYTHONDONTWRITEBYTECODE"] = "1"
        environment["TMPDIR"] = str(workspace)

        provider, provider_thread, get_request_count = start_provider_fixture()
        try:
            config_path.write_text(json.dumps({
                "cases": str(cases_path), "templates_dir": str(templates),
                "storage_dir": str(storage),
                "failure_workbench_dir": str(workspace / "failure-workbench"),
                "provider": {
                    "type": "openai-compatible", "model": MODEL, "timeout": args.timeout,
                    "base_url": f"http://127.0.0.1:{provider.server_port}/v1",
                },
            }, ensure_ascii=False), encoding="utf-8")
            run = run_cli(environment, [
                "run", "--config", str(config_path),
                "--template", "Baseline", "--template", "Candidate",
            ], args.timeout)
            assert not run.get("provider_errors"), f"评测请求失败：{run}"
            assert run["case_count"] == len(CASE_IDS), f"评测样例数异常：{run}"
            assert run["selected_case_ids"] == list(CASE_IDS), f"评测样例标识异常：{run}"
            assert get_request_count() == 4, "真实评测未发送预期的四条模型请求"

            source_path = storage / f"{run['evaluation_id']}.json"
            source_bytes = source_path.read_bytes()
            rows = export_and_check(environment, config_path, source_path,
                                    workspace / "exports" / "evaluation.csv", args.timeout)
            assert len(rows) == 4 and {row["variant"] for row in rows} == {"Baseline", "Candidate"}
            assert {row["passed"] for row in rows} == {"True", "False"}, "缺少通过或失败的评分结果"
            assert all(row["model"] == MODEL for row in rows), "CSV 模型名称异常"
            assert all(row["input_tokens"] == "11" and row["output_tokens"] == "7" for row in rows)
            assert all(row["score"] == "" for row in rows), "缺失分数字段应导出为空"
            assert all(row["expected"] == "" for row in rows if row["case_id"] == CASE_IDS[1])
            assert all('中文回答,包含"引号"\n' in row["response"] for row in rows)
            assert all("\n" in row["explanation"] for row in rows), "评分说明丢失了换行"

            compatible = json.loads(source_bytes)
            compatible["id"] = str(uuid4())
            compatible["variants"][0].pop("model", None)
            missing = compatible["variants"][0]["rows"][0]
            for field in ("model", "input", "expected", "passed", "error", "latency_ms",
                          "input_tokens", "output_tokens"):
                missing.pop(field, None)
            missing["explanation"] = '已保存说明,含逗号\n并保留"引号"'
            compatible["variants"][0]["rows"][1]["score"] = 0
            compatible["variants"][1]["rows"][0]["score"] = 0.75
            compatible["variants"][1]["rows"][1]["score"] = None
            compatible_path = storage / f"{compatible['id']}.json"
            compatible_path.write_text(json.dumps(compatible, ensure_ascii=False), encoding="utf-8")
            compatible_rows = export_and_check(environment, config_path, compatible_path,
                                               workspace / "exports" / "compatible.csv", args.timeout)
            assert {row["score"] for row in compatible_rows} == {"", "0", "0.75"}
            compatible_by_key = {(row["variant"], row["case_id"]): row for row in compatible_rows}
            fallback_row = compatible_by_key[("Baseline", CASE_IDS[0])]
            assert fallback_row["passed"] == "", "缺失 passed 应导出为空"
            assert fallback_row["input"] == csv_value(missing["case"]["input"])
            assert fallback_row["expected"] == csv_value(missing["case"]["expected"])
            assert fallback_row["input"] and fallback_row["expected"], "嵌套 case 回退值不应为空"
            assert fallback_row["explanation"] == missing["explanation"], "显式评分说明未优先保留"
            assert compatible_by_key[("Baseline", CASE_IDS[1])]["score"] == "0", "零分数值未保留"
            assert source_path.read_bytes() == source_bytes, "兼容性导出修改了原始评测"
            assert get_request_count() == 4, "导出不应再次调用模型"
            print(json.dumps({
                "status": "ok", "evaluation_id": run["evaluation_id"],
                "exported_count": len(rows), "compatible_exported_count": len(compatible_rows),
                "provider_requests": get_request_count(), "source_unchanged": True,
            }, ensure_ascii=False))
        finally:
            provider.shutdown()
            provider.server_close()
            provider_thread.join(timeout=5)


if __name__ == "__main__":
    main()
