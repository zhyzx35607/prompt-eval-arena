import csv
import io
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from urllib.error import HTTPError
from uuid import uuid4
from urllib.request import Request, urlopen

from prompt_arena.runner import EvaluationRunner, load_cases
from prompt_arena.server import create_handler, export_evaluation_csv

REQUEST_TIMEOUT = 30
SERVER_POLL_INTERVAL = 0.01


def test_evaluation_csv_preserves_multiline_unicode_and_blanks_missing_values():
    evaluation = {
        "model": "模型",
        "variants": [{
            "name": "方案, 一",
            "rows": [
                {
                    "case_id": "案例-一",
                    "input": "第一行, 中文\n第二行",
                    "expected": "预期答案\n包含换行",
                    "prompt": "提示词, 中文\n下一行",
                    "response": "响应, 中文\n完成",
                    "checks": [{"type": "exact", "detail": "匹配, 成功\n通过", "passed": True}],
                    "passed": True,
                    "score": 0.75,
                },
                {"case_id": "缺失字段"},
            ],
        }],
    }

    exported = export_evaluation_csv(evaluation)
    rows = list(csv.DictReader(io.StringIO(exported, newline="")))

    assert rows[0]["case_id"] == "案例-一"
    assert rows[0]["variant"] == "方案, 一"
    assert rows[0]["model"] == "模型"
    assert rows[0]["input"] == "第一行, 中文\n第二行"
    assert rows[0]["expected"] == "预期答案\n包含换行"
    assert rows[0]["prompt"] == "提示词, 中文\n下一行"
    assert rows[0]["response"] == "响应, 中文\n完成"
    assert json.loads(rows[0]["checks"]) == [
        {"type": "exact", "detail": "匹配, 成功\n通过", "passed": True},
    ]
    assert rows[0]["score"] == "0.75"
    assert rows[0]["explanation"] == "匹配, 成功\n通过"
    assert rows[1]["input"] == ""
    assert rows[1]["expected"] == ""
    assert rows[1]["passed"] == ""
    assert rows[1]["score"] == ""
    assert rows[1]["explanation"] == ""


def test_evaluation_csv_preserves_saved_explanation_and_nested_case_fields():
    evaluation = {"variants": [{"rows": [{
        "case": {"id": "旧案例", "input": {"text": "中文, 输入"}, "expected": ["参考答案"]},
        "checks": [{"detail": "检查说明"}],
        "score": 0,
        "explanation": "已有判分说明\n不重新计算",
        "passed": False,
    }]}]}

    rows = list(csv.DictReader(io.StringIO(export_evaluation_csv(evaluation), newline="")))

    assert rows[0]["case_id"] == "旧案例"
    assert json.loads(rows[0]["input"]) == {"text": "中文, 输入"}
    assert json.loads(rows[0]["expected"]) == ["参考答案"]
    assert rows[0]["score"] == "0"
    assert rows[0]["passed"] == "False"
    assert rows[0]["explanation"] == "已有判分说明\n不重新计算"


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


def test_tag_filtered_saved_evaluation_exports_only_selected_cases(tmp_path):
    class LocalModel(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            body = json.dumps({
                "choices": [{"message": {"content": "answer"}}],
                "usage": {"prompt_tokens": 2, "completion_tokens": 1},
            }).encode("utf-8")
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
    cases = [
        {
            "id": "both-tags",
            "input": {"text": "matches both tags"},
            "expected": "answer",
            "checks": [{"type": "exact", "expected": "answer"}],
            "tags": ["regression", "security"],
        },
        {
            "id": "one-tag",
            "input": {"text": "matches only one tag"},
            "expected": "answer",
            "checks": [{"type": "exact", "expected": "answer"}],
            "tags": ["regression"],
        },
        {
            "id": "other-tag",
            "input": {"text": "matches neither tag"},
            "expected": "answer",
            "checks": [{"type": "exact", "expected": "answer"}],
            "tags": ["other"],
        },
    ]
    cases_path.write_text(
        "".join(json.dumps(case, ensure_ascii=False) + "\n" for case in cases),
        encoding="utf-8",
    )
    templates = tmp_path / "templates"
    templates.mkdir()
    (templates / "direct.txt").write_text("{{input.text}}", encoding="utf-8")
    storage = tmp_path / "results"
    config = {
        "provider": {
            "type": "openai-compatible",
            "base_url": f"http://127.0.0.1:{provider.server_port}/v1",
            "model": "local-tag-filter-test",
            "timeout": REQUEST_TIMEOUT,
        },
        "cases_path": cases_path,
        "templates_path": templates,
        "storage_path": storage,
        "failure_workbench_path": tmp_path / "failure-workbench",
        "conversation_scenarios_path": tmp_path / "scenarios",
    }
    runner = EvaluationRunner(config, load_cases(cases_path), storage)
    app = ThreadingHTTPServer(("127.0.0.1", 0), create_handler(config, runner))
    app_thread = Thread(
        target=app.serve_forever,
        kwargs={"poll_interval": SERVER_POLL_INTERVAL},
        daemon=True,
    )
    app_thread.start()
    base_url = f"http://127.0.0.1:{app.server_port}"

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
        evaluation = request_json("POST", "/api/evaluations", {
            "variants": [{"name": "直接回答", "template": "{{input.text}}"}],
            "tags": ["regression", "security"],
            "tag_match": "all",
        })
        saved_evaluation = request_json("GET", f"/api/evaluations/{evaluation['id']}")

        with urlopen(
            f"{base_url}/api/evaluations/{evaluation['id']}/export.jsonl",
            timeout=REQUEST_TIMEOUT,
        ) as response:
            exported_jsonl = response.read().decode("utf-8")
            assert response.status == 200
        with urlopen(
            f"{base_url}/api/evaluations/{evaluation['id']}/export.csv",
            timeout=REQUEST_TIMEOUT,
        ) as response:
            exported_csv = response.read().decode("utf-8-sig")
            assert response.status == 200

        reimport_preview = request_json("POST", "/api/dataset-import/preview", {
            "jsonl_text": exported_jsonl,
        })
    finally:
        app.shutdown()
        app.server_close()
        app_thread.join(timeout=2)
        provider.shutdown()
        provider.server_close()
        provider_thread.join(timeout=2)

    exported_cases = [json.loads(line) for line in exported_jsonl.splitlines() if line.strip()]
    csv_rows = list(csv.DictReader(io.StringIO(exported_csv)))
    assert evaluation["selected_case_ids"] == ["both-tags"]
    assert evaluation["selected_tags"] == ["regression", "security"]
    assert evaluation["tag_match"] == "all"
    assert saved_evaluation["selected_case_ids"] == ["both-tags"]
    assert saved_evaluation["variants"][0]["rows"][0]["tags"] == ["regression", "security"]
    assert [case["id"] for case in exported_cases] == ["both-tags"]
    assert exported_cases[0]["tags"] == ["regression", "security"]
    assert [row["case_id"] for row in csv_rows] == ["both-tags"]
    assert reimport_preview["valid_count"] == 1
    assert reimport_preview["failure_count"] == 0
    assert reimport_preview["cases"][0]["tags"] == ["regression", "security"]


def test_saved_evaluation_detail_and_exports_filter_historical_case_tags(tmp_path):
    cases = [
        {
            "id": "both-tags",
            "input": {"text": "matches both historical tags"},
            "expected": "answer",
            "checks": [{"type": "exact", "expected": "answer"}],
            "tags": ["regression", "security"],
        },
        {
            "id": "regression-only",
            "input": {"text": "matches only regression"},
            "expected": "answer",
            "checks": [{"type": "exact", "expected": "answer"}],
            "tags": ["regression"],
        },
        {
            "id": "security-only",
            "input": {"text": "matches only security"},
            "expected": "answer",
            "checks": [{"type": "exact", "expected": "answer"}],
            "tags": ["security"],
        },
        {
            "id": "other-tag",
            "input": {"text": "matches neither historical tag"},
            "expected": "answer",
            "checks": [{"type": "exact", "expected": "answer"}],
            "tags": ["archive"],
        },
    ]
    cases_path = tmp_path / "cases.jsonl"
    cases_path.write_text(
        "".join(json.dumps(case, ensure_ascii=False) + "\n" for case in cases),
        encoding="utf-8",
    )
    storage = tmp_path / "results"
    config = {
        "provider": {"type": "openai-compatible", "base_url": "http://127.0.0.1:1/v1", "model": "unused"},
        "cases_path": cases_path,
        "templates_path": tmp_path / "templates",
        "storage_path": storage,
        "failure_workbench_path": tmp_path / "failure-workbench",
        "conversation_scenarios_path": tmp_path / "scenarios",
    }
    runner = EvaluationRunner(config, load_cases(cases_path), storage)
    evaluation_id = str(uuid4())
    rows = [
        {
            "case_id": case["id"],
            "input": case["input"],
            "expected": case["expected"],
            "tags": list(case["tags"]),
            "case": case,
            "prompt": case["input"]["text"],
            "response": "answer",
            "checks": [{"type": "exact", "passed": True}],
            "passed": True,
            "model": "unused",
            "latency_ms": 1,
            "input_tokens": 1,
            "output_tokens": 1,
        }
        for case in cases
    ]
    evaluation = {
        "id": evaluation_id,
        "created_at": "2026-12-17T00:00:00+00:00",
        "model": "unused",
        "provider": "openai-compatible",
        "case_count": len(cases),
        "selected_case_ids": [case["id"] for case in cases],
        "selected_tags": [],
        "tag_match": "any",
        "variants": [{
            "name": "saved variant",
            "model": "unused",
            "template": "{{input.text}}",
            "passed_cases": len(cases),
            "case_count": len(cases),
            "pass_rate": 1,
            "check_pass_rate": 1,
            "avg_latency_ms": 1,
            "rows": rows,
        }],
    }
    (storage / f"{evaluation_id}.json").write_text(
        json.dumps(evaluation, ensure_ascii=False), encoding="utf-8",
    )

    changed_cases = [
        dict(case, tags=tags)
        for case, tags in zip(cases, [
            ["archive"],
            ["regression", "security"],
            ["regression", "security"],
            ["security"],
        ])
    ]
    cases_path.write_text(
        "".join(json.dumps(case, ensure_ascii=False) + "\n" for case in changed_cases),
        encoding="utf-8",
    )
    runner.cases = load_cases(cases_path)

    app = ThreadingHTTPServer(("127.0.0.1", 0), create_handler(config, runner))
    app_thread = Thread(
        target=app.serve_forever,
        kwargs={"poll_interval": SERVER_POLL_INTERVAL},
        daemon=True,
    )
    app_thread.start()
    base_url = f"http://127.0.0.1:{app.server_port}"

    def get_json(path):
        with urlopen(base_url + path, timeout=REQUEST_TIMEOUT) as response:
            assert response.status == 200
            return json.loads(response.read().decode("utf-8"))

    def get_text(path):
        with urlopen(base_url + path, timeout=REQUEST_TIMEOUT) as response:
            assert response.status == 200
            return response.read().decode("utf-8-sig")

    try:
        detail_path = f"/api/evaluations/{evaluation_id}"
        jsonl_path = f"{detail_path}/export.jsonl"
        csv_path = f"{detail_path}/export.csv"
        all_detail = get_json(detail_path)
        all_jsonl = get_text(jsonl_path)
        all_csv = get_text(csv_path)

        filter_query = "tags=regression&tags=security&tag_match=all"
        filtered_detail = get_json(f"{detail_path}?{filter_query}")
        filtered_jsonl = get_text(f"{jsonl_path}?{filter_query}")
        filtered_csv = get_text(f"{csv_path}?{filter_query}")
    finally:
        app.shutdown()
        app.server_close()
        app_thread.join(timeout=2)

    expected_ids = ["both-tags", "regression-only", "security-only", "other-tag"]
    assert [row["case_id"] for row in all_detail["variants"][0]["rows"]] == expected_ids
    assert [case["id"] for case in map(json.loads, all_jsonl.splitlines())] == expected_ids
    assert [row["case_id"] for row in csv.DictReader(io.StringIO(all_csv))] == expected_ids

    historical_match = ["both-tags"]
    assert [row["case_id"] for row in filtered_detail["variants"][0]["rows"]] == historical_match
    assert filtered_detail["variants"][0]["rows"][0]["tags"] == ["regression", "security"]
    assert filtered_detail["variants"][0]["rows"][0]["case"]["tags"] == ["regression", "security"]
    filtered_cases = [json.loads(line) for line in filtered_jsonl.splitlines()]
    assert [case["id"] for case in filtered_cases] == historical_match
    assert filtered_cases[0]["tags"] == ["regression", "security"]
    assert [row["case_id"] for row in csv.DictReader(io.StringIO(filtered_csv))] == historical_match
