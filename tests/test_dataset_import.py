import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.request import Request, urlopen

from prompt_arena.runner import EvaluationRunner
from prompt_arena.server import create_handler

REQUEST_TIMEOUT = 30
SERVER_POLL_INTERVAL = 0.01
SAMPLE_PATH = Path(__file__).resolve().parents[1] / "examples/dataset_import/original_samples.jsonl"


def test_jsonl_import_runs_in_the_existing_evaluation_flow_and_exports_bad_rows(tmp_path):
    model_requests = []

    class LocalModel(BaseHTTPRequestHandler):
        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            prompt = request["messages"][0]["content"]
            model_requests.append(prompt)
            answer = "Locker 17" if "blue parcel" in prompt else "12:40"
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
    Thread(target=provider.serve_forever, kwargs={"poll_interval": SERVER_POLL_INTERVAL}, daemon=True).start()
    templates = tmp_path / "templates"
    templates.mkdir()
    (templates / "direct.txt").write_text("{{input.text}}", encoding="utf-8")
    cases_path = tmp_path / "cases.jsonl"
    cases_path.write_text("", encoding="utf-8")
    config = {
        "provider": {
            "type": "openai-compatible",
            "base_url": f"http://127.0.0.1:{provider.server_port}/v1",
            "model": "local-smoke",
            "timeout": REQUEST_TIMEOUT,
        },
        "cases_path": cases_path,
        "templates_path": templates,
        "storage_path": tmp_path / "results",
        "failure_workbench_path": tmp_path / "failure-workbench",
        "conversation_scenarios_path": tmp_path / "scenarios",
    }
    runner = EvaluationRunner(config, [], config["storage_path"])
    app = ThreadingHTTPServer(("127.0.0.1", 0), create_handler(config, runner))
    Thread(target=app.serve_forever, kwargs={"poll_interval": SERVER_POLL_INTERVAL}, daemon=True).start()
    base_url = f"http://127.0.0.1:{app.server_port}"
    jsonl_text = SAMPLE_PATH.read_text(encoding="utf-8")
    mapping = {"id": "sample_id", "input": "question", "expected": "reference_answer"}

    def request_json(method, path, payload=None):
        data = json.dumps(payload).encode() if payload is not None else None
        request = Request(
            base_url + path,
            data=data,
            headers={"Content-Type": "application/json"} if data else {},
            method=method,
        )
        with urlopen(request, timeout=REQUEST_TIMEOUT) as response:
            return json.loads(response.read())

    try:
        columns = request_json("POST", "/api/dataset-import/preview", {"jsonl_text": jsonl_text})
        preview = request_json("POST", "/api/dataset-import/preview", {
            "jsonl_text": jsonl_text, "mapping": mapping,
        })
        imported = request_json("POST", "/api/dataset-import", {
            "jsonl_text": jsonl_text, "mapping": mapping,
        })
        assert model_requests == []  # 导入只保存数据集，评测仍由现有工作台启动

        dataset = request_json("GET", f"/api/dataset-import/datasets/{imported['dataset_id']}")
        with urlopen(base_url + imported["failed_jsonl_url"], timeout=REQUEST_TIMEOUT) as response:
            failed_lines = response.read().decode("utf-8").splitlines()
        failed_rows = [json.loads(line) for line in failed_lines]

        csv_text = "question,reference\n旧版有效问题,答案\n旧版问题, \n"
        csv_mapping = {"question": "question", "expected": "reference"}
        csv_preview = request_json("POST", "/api/dataset-import/preview", {
            "csv_text": csv_text, "mapping": csv_mapping,
        })
        csv_import = request_json("POST", "/api/dataset-import", {
            "csv_text": csv_text, "mapping": csv_mapping,
        })
        with urlopen(base_url + csv_import["failed_csv_url"], timeout=REQUEST_TIMEOUT) as response:
            failed_csv = response.read().decode("utf-8-sig")

        evaluation = request_json("POST", "/api/evaluations", {
            "dataset_id": imported["dataset_id"],
            "dataset_source": "dataset_import",
            "variants": [{"name": "直接回答", "template": "{{input.text}}"}],
        })
        saved = runner.get_evaluation(evaluation["id"])
    finally:
        app.shutdown()
        app.server_close()
        provider.shutdown()
        provider.server_close()

    assert columns["headers"] == ["sample_id", "question", "reference_answer"]
    assert columns["row_count"] == 3
    assert preview["valid_count"] == 2 and preview["failure_count"] == 1
    assert imported["imported_count"] == 2 and imported["failed_count"] == 1
    assert dataset["id"] == imported["dataset_id"]
    assert [case["id"] for case in dataset["cases"]] == ["willow-101", "willow-102"]
    assert [row["sample_id"] for row in failed_rows] == ["willow-103"]
    assert failed_rows[0]["_import_error"]
    assert csv_preview["valid_count"] == 1 and csv_preview["failure_count"] == 1
    assert csv_import["imported_count"] == 1 and csv_import["failed_count"] == 1
    assert "旧版问题" in failed_csv and "参考答案为空" in failed_csv
    assert evaluation["dataset_id"] == imported["dataset_id"]
    rows = saved["variants"][0]["rows"]
    assert [(row["case_id"], row["response"], row["passed"]) for row in rows] == [
        ("willow-101", "Locker 17", True), ("willow-102", "12:40", True),
    ]
    assert [row["case"]["source"]["original_id"] for row in rows] == ["willow-101", "willow-102"]
    assert len(model_requests) == 2
