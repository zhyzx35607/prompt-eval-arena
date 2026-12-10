import csv
import io
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from prompt_arena.runner import EvaluationRunner
from prompt_arena.server import create_handler
from prompt_eval_arena.dataset_import import failures_csv

REQUEST_TIMEOUT = 30
SERVER_POLL_INTERVAL = 0.01


def test_failed_csv_keeps_source_headers_that_match_import_metadata():
    output = failures_csv([{
        "row_number": 3,
        "reason": "问题为空",
        "record": {"CSV 行号": "来源行号", "失败原因": "来源原因"},
        "values": ["来源行号", "来源原因"],
    }], ["CSV 行号", "失败原因"])
    reader = csv.DictReader(io.StringIO(output))
    row = next(reader)

    assert len(reader.fieldnames) == len(set(reader.fieldnames))
    assert row["CSV 行号（导入信息）"] == "3"
    assert row["失败原因（导入信息）"] == "问题为空"
    assert row["CSV 行号"] == "来源行号"
    assert row["失败原因"] == "来源原因"


def test_csv_import_saves_dataset_then_runs_it_and_downloads_failed_rows(tmp_path):
    model_requests = []

    class LocalModel(BaseHTTPRequestHandler):
        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            prompt = request["messages"][0]["content"]
            model_requests.append(prompt)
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
    Thread(target=provider.serve_forever, kwargs={"poll_interval": SERVER_POLL_INTERVAL}, daemon=True).start()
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
    Thread(target=app.serve_forever, kwargs={"poll_interval": SERVER_POLL_INTERVAL}, daemon=True).start()
    base_url = f"http://127.0.0.1:{app.server_port}"
    csv_text = (
        "sample_id,question,reference,labels\n"
        "math-001,What is 2 + 2?,4,calculation;数学，calculation；核心、数学|精确\n"
        "geo-002,What is the capital of France?,Paris,geography|places\n"
        "bad-003,,Unknown,invalid,unexpected-one,unexpected-two\n"
    )
    mapping = {"id": "sample_id", "question": "question", "expected": "reference", "tags": "labels"}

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
        try:
            request_json("POST", "/api/dataset-import/preview", {
                "csv_text": 'sample_id,"question,reference\n', "mapping": mapping,
            })
            raise AssertionError("畸形表头应返回 400")
        except HTTPError as error:
            assert error.code == 400
            assert "CSV 格式错误" in json.loads(error.read())["error"]

        try:
            request_json("POST", "/api/dataset-import", {
                "csv_text": "sample_id,question,reference,labels\nbad-004,,Unknown,invalid\n",
                "mapping": mapping,
            })
            raise AssertionError("全行无效时应返回 422")
        except HTTPError as error:
            assert error.code == 422
            rejected = json.loads(error.read())
        with urlopen(base_url + rejected["failed_csv_url"], timeout=REQUEST_TIMEOUT) as response:
            rejected_failures_csv = response.read().decode("utf-8-sig")

        preview = request_json("POST", "/api/dataset-import/preview", {
            "csv_text": csv_text, "mapping": mapping,
        })
        imported = request_json("POST", "/api/dataset-import", {
            "csv_text": csv_text, "mapping": mapping,
        })
        assert model_requests == []  # 导入只保存样本，不运行评测
        datasets = request_json("GET", "/api/dataset-import/datasets")
        dataset = request_json("GET", f"/api/dataset-import/datasets/{imported['dataset_id']}")
        assert len(datasets) == 1  # 全部无效的 CSV 不会留下空数据集
        evaluation = request_json("POST", "/api/evaluations", {
            "dataset_id": imported["dataset_id"],
            "dataset_source": "dataset_import",
            "variants": [{"name": "直接回答", "template": "{{input.text}}"}],
        })
        saved = runner.get_evaluation(evaluation["id"])
        with urlopen(base_url + imported["failed_csv_url"], timeout=REQUEST_TIMEOUT) as response:
            failures_csv = response.read().decode("utf-8-sig")
    finally:
        app.shutdown()
        app.server_close()
        provider.shutdown()
        provider.server_close()

    assert preview["headers"] == ["sample_id", "question", "reference", "labels"]
    assert preview["row_count"] == 3
    assert preview["valid_count"] == 2
    assert imported["imported_count"] == 2
    assert imported["failed_count"] == 1
    assert "bad-004" in rejected_failures_csv
    assert "bad-003" in failures_csv
    assert any(item["id"] == imported["dataset_id"] and item["imported_count"] == 2 for item in datasets)
    assert dataset["id"] == imported["dataset_id"]
    assert [case["id"] for case in dataset["cases"]] == ["math-001", "geo-002"]
    assert dataset["cases"][0]["tags"] == ["calculation", "数学", "核心", "精确"]
    assert dataset["cases"][1]["tags"] == ["geography", "places"]
    assert evaluation["dataset_id"] == imported["dataset_id"]
    assert len(model_requests) == 2
    rows = saved["variants"][0]["rows"]
    assert [(row["case_id"], row["response"], row["passed"]) for row in rows] == [
        ("math-001", "4", True), ("geo-002", "Paris", True),
    ]
    assert [row["case"]["source"]["original_id"] for row in rows] == ["math-001", "geo-002"]
    failed_row = list(csv.DictReader(io.StringIO(failures_csv)))[0]
    assert failed_row["sample_id"] == "bad-003"
    assert failed_row["超出表头字段 1"] == "unexpected-one"
    assert failed_row["超出表头字段 2"] == "unexpected-two"
