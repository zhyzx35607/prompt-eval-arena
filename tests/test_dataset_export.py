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


def test_saved_evaluation_exports_reimportable_jsonl_and_scored_csv(tmp_path):
    model_requests = []

    class LocalModel(BaseHTTPRequestHandler):
        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            prompt = request["messages"][0]["content"]
            model_requests.append(prompt)
            answer = "发票号码是 A-17" if "A-17" in prompt else "暂时无法识别"
            body = json.dumps({
                "choices": [{"message": {"content": answer}}],
                "usage": {"prompt_tokens": 2, "completion_tokens": 1},
            }, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    provider = ThreadingHTTPServer(("127.0.0.1", 0), LocalModel)
    provider_thread = Thread(
        target=provider.serve_forever,
        kwargs={"poll_interval": SERVER_POLL_INTERVAL},
        daemon=True,
    )
    provider_thread.start()

    cases_path = tmp_path / "cases.jsonl"
    cases_path.write_text("", encoding="utf-8")
    templates = tmp_path / "templates"
    templates.mkdir()
    (templates / "direct.txt").write_text("{{input.text}}", encoding="utf-8")
    storage = tmp_path / "results"
    config = {
        "provider": {
            "type": "openai-compatible",
            "base_url": f"http://127.0.0.1:{provider.server_port}/v1",
            "model": "local-export-test",
            "timeout": REQUEST_TIMEOUT,
        },
        "cases_path": cases_path,
        "templates_path": templates,
        "storage_path": storage,
        "failure_workbench_path": tmp_path / "failure-workbench",
        "conversation_scenarios_path": tmp_path / "scenarios",
    }
    runner = EvaluationRunner(config, [], storage)
    app = ThreadingHTTPServer(("127.0.0.1", 0), create_handler(config, runner))
    app_thread = Thread(
        target=app.serve_forever,
        kwargs={"poll_interval": SERVER_POLL_INTERVAL},
        daemon=True,
    )
    app_thread.start()
    base_url = f"http://127.0.0.1:{app.server_port}"
    source_jsonl = "\n".join([
        json.dumps({
            "sample_id": "发票-017",
            "question": "发票 A-17 的号码是什么？",
            "reference_answer": "发票号码是 A-17",
        }, ensure_ascii=False),
        json.dumps({
            "sample_id": "发票-018",
            "question": "第二张发票的号码是什么？",
            "reference_answer": "发票号码是 B-18",
        }, ensure_ascii=False),
    ])
    mapping = {"id": "sample_id", "input": "question", "expected": "reference_answer"}

    def request_json(method, path, payload=None):
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
        request = Request(
            base_url + path,
            data=data,
            headers={"Content-Type": "application/json; charset=utf-8"} if data else {},
            method=method,
        )
        with urlopen(request, timeout=REQUEST_TIMEOUT) as response:
            return json.loads(response.read().decode("utf-8"))

    try:
        imported = request_json("POST", "/api/dataset-import", {
            "jsonl_text": source_jsonl,
            "mapping": mapping,
        })
        evaluation = request_json("POST", "/api/evaluations", {
            "dataset_id": imported["dataset_id"],
            "dataset_source": "dataset_import",
            "variants": [{"name": "直接回答", "template": "{{input.text}}"}],
        })

        with urlopen(
            f"{base_url}/api/evaluations/{evaluation['id']}/export.jsonl",
            timeout=REQUEST_TIMEOUT,
        ) as response:
            exported_jsonl = response.read().decode("utf-8")
            assert response.status == 200

        reimport_preview = request_json("POST", "/api/dataset-import/preview", {
            "jsonl_text": exported_jsonl,
            "mapping": {"id": "id", "input": "input", "expected": "expected"},
        })

        with urlopen(
            f"{base_url}/api/evaluations/{evaluation['id']}/export.csv",
            timeout=REQUEST_TIMEOUT,
        ) as response:
            exported_csv = response.read().decode("utf-8-sig")
            assert response.status == 200
        csv_reader = csv.DictReader(io.StringIO(exported_csv))
        csv_rows = list(csv_reader)

        try:
            with urlopen(
                f"{base_url}/api/evaluations/missing/export.jsonl",
                timeout=REQUEST_TIMEOUT,
            ) as response:
                raise AssertionError(f"unknown evaluation unexpectedly returned {response.status}")
        except HTTPError as error:
            unknown_export_status = error.code
    finally:
        app.shutdown()
        app.server_close()
        app_thread.join(timeout=2)
        provider.shutdown()
        provider.server_close()
        provider_thread.join(timeout=2)

    exported_cases = [json.loads(line) for line in exported_jsonl.splitlines() if line.strip()]
    assert [case["id"] for case in exported_cases] == ["发票-017", "发票-018"]
    assert [case["input"] for case in exported_cases] == [
        {"text": "发票 A-17 的号码是什么？"},
        {"text": "第二张发票的号码是什么？"},
    ]
    assert [case["expected"] for case in exported_cases] == ["发票号码是 A-17", "发票号码是 B-18"]
    assert reimport_preview["valid_count"] == 2
    assert reimport_preview["failure_count"] == 0
    assert [case["id"] for case in reimport_preview["cases"]] == ["发票-017", "发票-018"]
    assert [case["input"] for case in reimport_preview["cases"]] == [
        {"text": "发票 A-17 的号码是什么？"},
        {"text": "第二张发票的号码是什么？"},
    ]
    assert [case["expected"] for case in reimport_preview["cases"]] == [
        "发票号码是 A-17",
        "发票号码是 B-18",
    ]

    assert {"case_id", "response", "passed"}.issubset(csv_reader.fieldnames or [])
    rows_by_id = {row["case_id"]: row for row in csv_rows}
    assert rows_by_id["发票-017"]["response"] == "发票号码是 A-17"
    assert rows_by_id["发票-017"]["passed"].lower() in {"true", "1", "通过"}
    assert rows_by_id["发票-018"]["response"] == "暂时无法识别"
    assert rows_by_id["发票-018"]["passed"].lower() in {"false", "0", "未通过"}
    assert unknown_export_status == 404
    assert len(model_requests) == 2
