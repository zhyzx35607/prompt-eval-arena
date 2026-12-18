"""Exercise rendered-request preview against the real CLI and a local provider."""

import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import subprocess
import sys
from threading import Thread
import tempfile

import yaml

ROOT = Path(__file__).resolve().parents[1]
CASE_ID = "preview-case-cn"
TEMPLATE_NAME = "Request Preview"
API_KEY_SENTINEL = "smoke-secret-must-not-print"
QUESTION = "请确认发票 INV-2026-18 的总额。"
DETAILS = "第一行：金额为 520 元。\n第二行：请保留换行并检查。"
EXPECTED_MESSAGE = (
    f"请核对发票编号 {QUESTION}\n\n客户备注：\n{DETAILS}"
    "\n\n请只回复“收到”。\n"
)


class CapturedProviderHandler(BaseHTTPRequestHandler):
    calls = []

    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
        self.calls.append({"path": self.path, "payload": payload})
        response = json.dumps({
            "choices": [{"message": {"content": "收到"}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(response)))
        self.end_headers()
        self.wfile.write(response)

    def log_message(self, *_args):
        pass


def run_cli(*arguments: str, cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "prompt_arena.cli", *arguments],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )


def storage_snapshot(storage_path: Path) -> dict[str, bytes]:
    if not storage_path.exists():
        return {}
    return {
        path.relative_to(storage_path).as_posix(): path.read_bytes()
        for path in sorted(storage_path.rglob("*"))
        if path.is_file()
    }


def messages_without_order(messages: list[dict[str, object]]) -> list[dict[str, object]]:
    return [{key: value for key, value in message.items() if key != "order"} for message in messages]


def main() -> None:
    CapturedProviderHandler.calls = []
    with tempfile.TemporaryDirectory(prefix="rendered-request-preview-smoke-") as scratch:
        temp_root = Path(scratch)
        cases_path = temp_root / "cases.jsonl"
        template_dir = temp_root / "templates"
        template_dir.mkdir()
        storage_path = temp_root / "results"
        storage_path.mkdir()
        existing_record_path = storage_path / "00000000-0000-4000-8000-000000000001.json"
        existing_record_path.write_text(json.dumps({
            "id": "00000000-0000-4000-8000-000000000001",
            "created_at": "2026-01-01T00:00:00+00:00",
            "case_count": 1,
            "leaderboard": [],
        }, ensure_ascii=False, indent=2), encoding="utf-8")
        storage_before_preview = storage_snapshot(storage_path)
        config_path = temp_root / "prompt-arena.yaml"
        template_path = template_dir / "request-preview.md"
        missing_template_path = template_dir / "missing-variable.md"

        case = {
            "id": CASE_ID,
            "input": {"question": QUESTION, "details": DETAILS},
            "checks": [{"type": "exact", "expected": "收到"}],
        }
        cases_path.write_text(json.dumps(case, ensure_ascii=False) + "\n", encoding="utf-8")
        template_path.write_text(
            "请核对发票编号 {{question}}\n\n客户备注：\n{{details}}"
            "\n\n请只回复“收到”。\n",
            encoding="utf-8",
        )
        missing_template_path.write_text("需要字段：{{absent_field}}\n", encoding="utf-8")

        provider = ThreadingHTTPServer(("127.0.0.1", 0), CapturedProviderHandler)
        provider_thread = Thread(target=provider.serve_forever, daemon=True)
        provider_thread.start()
        config_path.write_text(yaml.safe_dump({
            "cases": str(cases_path),
            "templates_dir": str(template_dir),
            "storage_dir": str(storage_path),
            "provider": {
                "type": "openai-compatible",
                "base_url": f"http://127.0.0.1:{provider.server_port}/v1",
                "model": "preview-smoke-model",
                "api_key": API_KEY_SENTINEL,
                "temperature": 0,
                "timeout": 10,
            },
        }, allow_unicode=True), encoding="utf-8")

        env = os.environ.copy()
        existing_pythonpath = env.get("PYTHONPATH")
        env["PYTHONPATH"] = str(ROOT / "src") + (os.pathsep + existing_pythonpath if existing_pythonpath else "")
        try:
            preview = run_cli(
                "preview", "--config", str(config_path), "--template", TEMPLATE_NAME,
                "--case-id", CASE_ID, cwd=temp_root, env=env,
            )
            assert preview.returncode == 0, preview.stderr
            preview_output = json.loads(preview.stdout)
            assert API_KEY_SENTINEL not in preview.stdout + preview.stderr, (
                "Preview must not print API credentials"
            )
            assert preview_output["source"] == {
                "config": str(config_path.resolve()),
                "template": str(template_path.resolve()),
                "cases": str(cases_path.resolve()),
            }, preview_output["source"]
            assert preview_output["template_name"] == TEMPLATE_NAME
            assert preview_output["case_id"] == CASE_ID
            assert preview_output["messages"] == [{
                "order": 1,
                "role": "user",
                "content": EXPECTED_MESSAGE,
            }], preview_output["messages"]
            assert [message["role"] for message in preview_output["messages"]] == ["user"]
            assert "未调用模型" in preview_output["message"]
            assert CapturedProviderHandler.calls == [], CapturedProviderHandler.calls
            assert storage_snapshot(storage_path) == storage_before_preview, (
                "Preview must not add, remove, or modify stored evaluation records"
            )

            missing_preview = run_cli(
                "preview", "--config", str(config_path), "--template", "Missing Variable",
                "--case-id", CASE_ID, cwd=temp_root, env=env,
            )
            assert missing_preview.returncode != 0, missing_preview.stdout
            missing_error = missing_preview.stdout + missing_preview.stderr
            assert "缺少提示词模板变量 'absent_field'" in missing_error, missing_error
            assert CASE_ID in missing_error, missing_error
            assert API_KEY_SENTINEL not in missing_error, (
                "Preview errors must not print API credentials"
            )
            assert CapturedProviderHandler.calls == [], CapturedProviderHandler.calls
            assert storage_snapshot(storage_path) == storage_before_preview, (
                "Failed preview must not add, remove, or modify stored evaluation records"
            )

            print("真实 CLI preview 输出：")
            print(preview.stdout.rstrip())
            print(
                "角色顺序断言通过："
                f"{preview_output['messages'][0]['order']}:{preview_output['messages'][0]['role']}"
            )
            print(f"缺失变量验证通过：退出码={missing_preview.returncode}；{missing_error.strip()}")
            print(
                "预览副作用断言通过：本地 HTTP 请求数=0；"
                f"评测记录数={len(storage_before_preview)}→{len(storage_snapshot(storage_path))}；"
                "记录文件快照未变。"
            )
            print("脱敏检查通过：成功与失败预览的 stdout/stderr 均未包含 API key sentinel。")

            run = run_cli(
                "run", "--config", str(config_path), "--template", TEMPLATE_NAME,
                "--case-id", CASE_ID, cwd=temp_root, env=env,
            )
            assert run.returncode == 0, run.stderr
            run_output = json.loads(run.stdout)
            assert run_output["case_count"] == 1, run_output
            assert run_output["selected_case_ids"] == [CASE_ID], run_output
            assert not run_output["provider_errors"], run_output["provider_errors"]
            assert len(CapturedProviderHandler.calls) == 1, CapturedProviderHandler.calls
            captured = CapturedProviderHandler.calls[0]
            assert captured["path"] == "/v1/chat/completions", captured["path"]
            assert captured["payload"]["messages"] == messages_without_order(preview_output["messages"]), (
                captured["payload"]["messages"]
            )

            evaluation_files = list(storage_path.glob("*.json"))
            assert set(evaluation_files) == {
                existing_record_path,
                storage_path / f"{run_output['evaluation_id']}.json",
            }, evaluation_files
            saved_evaluation = json.loads(
                (storage_path / f"{run_output['evaluation_id']}.json").read_text(encoding="utf-8")
            )
            assert saved_evaluation["selected_case_ids"] == [CASE_ID]
            assert existing_record_path.read_bytes() == storage_before_preview[existing_record_path.name]
            print(
                "真实 run 对照通过：本地 HTTP 请求数=1；"
                f"评测记录数={len(storage_before_preview)}→{len(evaluation_files)}。"
            )
            print("渲染请求预览烟测通过。")
        finally:
            provider.shutdown()
            provider.server_close()
            provider_thread.join(timeout=5)


if __name__ == "__main__":
    main()
