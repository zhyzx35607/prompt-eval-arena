import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import subprocess
import sys
from threading import Thread

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[1]
CASE_ID = "vision-case"
IMAGE_BASE64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8A"
    "AwMCAO+/ZV8AAAAASUVORK5CYII="
)
IMAGE_URL = f"data:image/png;base64,{IMAGE_BASE64}"
QUESTION = "这张图片是什么？"
NOTES = "第一行：金额为 520 元。\n第二行：请核验。"
EXPECTED_PROMPT = f"请检查：{NOTES}\n\n问题：{QUESTION}"


@pytest.fixture
def recording_provider():
    calls = []

    class RecordingHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            calls.append({"path": self.path, "payload": payload})
            response = json.dumps({
                "choices": [{"message": {"content": "收到"}}],
                "message": {"content": "收到"},
            }, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response)

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), RecordingHandler)
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", calls
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=5)


def _write_project(tmp_path, *, provider_type="openai-compatible", base_url="http://127.0.0.1:1"):
    case = {
        "id": CASE_ID,
        "input": {"text": QUESTION, "notes": NOTES},
        "image": {"name": "pixel.png", "mime_type": "image/png", "data_url": IMAGE_URL},
        "checks": [{"type": "exact", "expected": "收到"}],
    }
    cases = [case | {"id": f"{CASE_ID}-extra", "input": {"text": "不是目标题目"}}, case]
    (tmp_path / "cases.jsonl").write_text(
        "".join(json.dumps(item, ensure_ascii=False) + "\n" for item in cases), encoding="utf-8",
    )
    templates = tmp_path / "templates"
    templates.mkdir()
    (templates / "request-preview.md").write_text("请检查：{{notes}}", encoding="utf-8")
    (templates / "missing-variable.md").write_text("缺少：{{absent_field}}", encoding="utf-8")
    config_path = tmp_path / "arena.yaml"
    config_path.write_text(yaml.safe_dump({
        "cases": "cases.jsonl",
        "templates_dir": "templates",
        "storage_dir": "results",
        "provider": {
            "type": provider_type,
            "base_url": base_url,
            "model": "preview-model",
            "vision_models": ["preview-model"],
            "timeout": 2,
        },
    }), encoding="utf-8")
    return config_path


def _run_cli(tmp_path, command, *, template="Request Preview", case_id=CASE_ID):
    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(ROOT / "src") + (
        os.pathsep + environment["PYTHONPATH"] if environment.get("PYTHONPATH") else ""
    )
    return subprocess.run(
        [sys.executable, "-m", "prompt_arena.cli", command, "--config", str(tmp_path / "arena.yaml"),
         "--template", template, "--case-id", case_id],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=15,
        check=False,
    )


@pytest.mark.parametrize("provider_type", ["OPENAI_COMPATIBLE", "OLLAMA"], ids=["openai", "ollama"])
def test_preview_preserves_image_messages_and_saved_records(tmp_path, recording_provider, provider_type):
    base_url, calls = recording_provider
    config_path = _write_project(tmp_path, provider_type=provider_type, base_url=base_url)
    storage = tmp_path / "results"
    storage.mkdir()
    saved_record = storage / "existing.json"
    saved_record.write_text('{"id": "existing", "variants": []}\n', encoding="utf-8")
    saved_contents = saved_record.read_bytes()
    saved_modified = saved_record.stat().st_mtime_ns

    preview = _run_cli(tmp_path, "preview", template="request preview")

    assert preview.returncode == 0, preview.stderr
    output = json.loads(preview.stdout)
    assert output["case_id"] == CASE_ID
    assert output["template_name"] == "Request Preview"
    assert output["source"] == {
        "config": str(config_path.resolve()),
        "template": str((tmp_path / "templates" / "request-preview.md").resolve()),
        "cases": str((tmp_path / "cases.jsonl").resolve()),
    }
    if provider_type == "OLLAMA":
        expected_message = {"role": "user", "content": EXPECTED_PROMPT, "images": [IMAGE_BASE64]}
    else:
        expected_message = {"role": "user", "content": [
            {"type": "text", "text": EXPECTED_PROMPT},
            {"type": "image_url", "image_url": {"url": IMAGE_URL}},
        ]}
    assert output["messages"] == [{"order": 1, **expected_message}]
    assert "未调用模型" in output["message"]
    assert calls == []
    assert list(storage.iterdir()) == [saved_record]
    assert saved_record.read_bytes() == saved_contents
    assert saved_record.stat().st_mtime_ns == saved_modified

    run = _run_cli(tmp_path, "run")

    assert run.returncode == 0, run.stderr
    run_output = json.loads(run.stdout)
    assert run_output["selected_case_ids"] == [CASE_ID]
    assert run_output["provider_errors"] == []
    assert len(calls) == 1
    assert calls[0]["path"] == ("/api/chat" if provider_type == "OLLAMA" else "/chat/completions")
    assert calls[0]["payload"]["messages"] == [
        {key: value for key, value in message.items() if key != "order"}
        for message in output["messages"]
    ]


@pytest.mark.parametrize(("template", "case_id", "error"), [
    ("Request Preview", "vision", "找不到题目：vision"),
    ("Request Preview", "VISION-CASE", "找不到题目：VISION-CASE"),
    ("Not There", CASE_ID, "找不到提示词模板：Not There"),
    ("Missing Variable", CASE_ID, "缺少提示词模板变量 'absent_field'"),
])
def test_preview_errors_produce_no_success_json_or_records(tmp_path, template, case_id, error):
    _write_project(tmp_path)

    result = _run_cli(tmp_path, "preview", template=template, case_id=case_id)

    assert result.returncode == 2
    assert result.stdout == ""
    assert error in result.stderr
    if template == "Missing Variable":
        assert CASE_ID in result.stderr
    assert not (tmp_path / "results").exists()
