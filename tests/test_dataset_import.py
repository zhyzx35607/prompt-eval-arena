import csv
import io
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from prompt_arena.runner import EvaluationRunner
from prompt_arena.server import create_handler

REQUEST_TIMEOUT = 30
SERVER_POLL_INTERVAL = 0.01


def test_csv_import_runs_mapped_samples_and_downloads_failed_rows(tmp_path):
    class LocalModel(BaseHTTPRequestHandler):
        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            prompt = request["messages"][0]["content"]
            answer = "4" if "2 + 2" in prompt else "Paris"
            body = json.dumps({
                "choices": [{"message": {"content": answer}}],
                "usage": {"prompt_tokens": 2, "completion_tokens": 1},
            }).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    provider = ThreadingHTTPServer(("127.0.0.1", 0), LocalModel)
    Thread(
        target=provider.serve_forever,
        kwargs={"poll_interval": SERVER_POLL_INTERVAL},
        daemon=True,
    ).start()
    templates = tmp_path / "templates"
    templates.mkdir()
    (templates / "direct.txt").write_text("{{input.text}}", encoding="utf-8")
    config = {
        "provider": {
            "type": "openai-compatible",
            "base_url": f"http://127.0.0.1:{provider.server_port}/v1",
            "model": "local-smoke",
            "timeout": REQUEST_TIMEOUT,
        },
        "cases_path": tmp_path / "cases.jsonl",
        "templates_path": templates,
        "storage_path": tmp_path / "results",
        "failure_workbench_path": tmp_path / "failure-workbench",
        "conversation_scenarios_path": tmp_path / "scenarios",
    }
    config["cases_path"].write_text("", encoding="utf-8")
    runner = EvaluationRunner(config, [], config["storage_path"])
    app = ThreadingHTTPServer(("127.0.0.1", 0), create_handler(config, runner))
    Thread(
        target=app.serve_forever,
        kwargs={"poll_interval": SERVER_POLL_INTERVAL},
        daemon=True,
    ).start()
    base_url = f"http://127.0.0.1:{app.server_port}"
    csv_text = (
        "sample_id,question,reference\n"
        "math-001,What is 2 + 2?,4\n"
        "geo-002,What is the capital of France?,Paris\n"
        "bad-003,,Unknown\n"
    )
    mapping = {"id": "sample_id", "question": "question", "expected": "reference"}

    def post(path, payload):
        request = Request(
            base_url + path,
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(request, timeout=REQUEST_TIMEOUT) as response:
            return json.loads(response.read())

    try:
        try:
            post("/api/dataset-import/preview", {
                "csv_text": 'sample_id,"question,reference\n',
                "mapping": mapping,
            })
            raise AssertionError("畸形表头应返回 400")
        except HTTPError as error:
            assert error.code == 400
            assert "CSV 格式错误" in json.loads(error.read())["error"]

        try:
            post("/api/dataset-import", {
                "csv_text": "sample_id,question,reference\nbad-004,,Unknown\n",
                "mapping": mapping,
                "variants": [{"name": "直接回答", "template": "{{input.text}}"}],
            })
            raise AssertionError("全行无效时应返回 422")
        except HTTPError as error:
            assert error.code == 422
            rejected = json.loads(error.read())
        with urlopen(base_url + rejected["failed_csv_url"], timeout=REQUEST_TIMEOUT) as response:
            rejected_failures_csv = response.read().decode("utf-8-sig")

        preview = post("/api/dataset-import/preview", {"csv_text": csv_text, "mapping": mapping})
        imported = post("/api/dataset-import", {
            "csv_text": csv_text,
            "mapping": mapping,
            "variants": [{"name": "直接回答", "template": "{{input.text}}"}],
            "model": "local-smoke",
        })
        with urlopen(base_url + imported["failed_csv_url"], timeout=REQUEST_TIMEOUT) as response:
            failures_csv = response.read().decode("utf-8-sig")
        saved = runner.get_evaluation(imported["evaluation"]["id"])
    finally:
        app.shutdown()
        app.server_close()
        provider.shutdown()
        provider.server_close()

    assert preview["headers"] == ["sample_id", "question", "reference"]
    assert preview["row_count"] == 3
    assert rejected["imported_count"] == 0
    assert len(rejected["failed_rows"]) == 1
    assert "bad-004" in rejected_failures_csv
    assert imported["imported_count"] == 2
    assert len(imported["failed_rows"]) == 1
    assert imported["evaluation"]["selected_case_ids"] == ["math-001", "geo-002"]
    rows = saved["variants"][0]["rows"]
    assert [(row["case_id"], row["response"], row["passed"]) for row in rows] == [
        ("math-001", "4", True), ("geo-002", "Paris", True),
    ]
    assert [row["case"]["source"]["original_id"] for row in rows] == ["math-001", "geo-002"]
    failure_rows = list(csv.DictReader(io.StringIO(failures_csv)))
    assert len(failure_rows) == 1
    assert "bad-003" in failures_csv
