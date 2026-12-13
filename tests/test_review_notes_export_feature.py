import json
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from prompt_arena.runner import EvaluationRunner
from prompt_arena.server import create_handler


def _start_server(config, storage):
    runner = EvaluationRunner(config, [], storage)
    server = ThreadingHTTPServer(("127.0.0.1", 0), create_handler(config, runner))
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, f"http://127.0.0.1:{server.server_port}"


def _stop_server(server, thread):
    server.shutdown()
    server.server_close()
    thread.join(timeout=2)


def _json_request(url, method="GET", payload=None):
    body = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = Request(url, data=body, headers={"Content-Type": "application/json"}, method=method)
    with urlopen(request) as response:
        return json.loads(response.read())


def _add_regression_case(baseline, candidate, case_id):
    baseline["variants"][0]["rows"].append({
        "case_id": case_id,
        "input": "legacy note input",
        "expected": "expected",
        "response": "expected",
        "passed": True,
        "checks": [{"type": "exact", "detail": "Exact match", "passed": True}],
    })
    candidate["variants"][0]["rows"].append({
        "case_id": case_id,
        "input": "legacy note input",
        "expected": "expected",
        "response": "incorrect",
        "passed": False,
        "checks": [{"type": "exact", "detail": "Expected exact value", "passed": False}],
    })


def test_review_note_fields_persist_and_appear_in_regression_markdown(tmp_path):
    storage = tmp_path / "results"
    storage.mkdir()
    examples = Path(__file__).resolve().parents[1] / "examples" / "regression_baselines"
    baseline = json.loads((examples / "base.json").read_text(encoding="utf-8"))
    candidate = json.loads((examples / "candidate.json").read_text(encoding="utf-8"))

    for row in baseline["variants"][0]["rows"]:
        if row["case_id"] == "total-due":
            row["checks"] = [{"type": "exact", "detail": "Exact match", "passed": True}]
    for row in candidate["variants"][0]["rows"]:
        if row["case_id"] in {"total-due", "currency"}:
            row["passed"] = False
            row["checks"] = [{"type": "exact", "detail": "Expected exact value", "passed": False}]
    _add_regression_case(baseline, candidate, "legacy-compatibility")
    for evaluation in (baseline, candidate):
        (storage / f"{evaluation['id']}.json").write_text(
            json.dumps(evaluation, ensure_ascii=False), encoding="utf-8"
        )

    config = {
        "provider": {"type": "openai-compatible", "base_url": "http://127.0.0.1:1/v1", "model": "unused"},
        "storage_path": storage,
        "conversation_scenarios_path": tmp_path / "scenarios",
        "templates_path": tmp_path / "templates",
        "failure_workbench_path": tmp_path / "failure-workbench",
    }
    collection_url = f"/api/review-notes/evaluations/{candidate['id']}"
    invoice_url = f"{collection_url}/cases/invoice-number"
    total_url = f"{collection_url}/cases/total-due"
    currency_url = f"{collection_url}/cases/currency"
    legacy_url = f"{collection_url}/cases/legacy-compatibility"
    server, thread, base_url = _start_server(config, storage)
    try:
        initial = _json_request(base_url + invoice_url)
        assert initial["failure_reason"] == ""
        assert initial["handling_note"] == ""
        assert initial["note"] == ""

        saved = _json_request(base_url + invoice_url, "PUT", {
            "failure_reason": "初始失败原因",
            "handling_note": "初始处理备注",
        })
        assert saved["failure_reason"] == "初始失败原因"
        assert saved["handling_note"] == "初始处理备注"

        edited = _json_request(base_url + invoice_url, "PUT", {
            "failure_reason": "响应额外添加了说明",
            "handling_note": "回滚候选提示词并补充严格格式约束",
        })
        assert edited["failure_reason"] == "响应额外添加了说明"
        assert edited["handling_note"] == "回滚候选提示词并补充严格格式约束"
        assert edited["note"] == "响应额外添加了说明\n回滚候选提示词并补充严格格式约束"

        empty = _json_request(base_url + total_url)
        assert empty["failure_reason"] == ""
        assert empty["handling_note"] == ""
        assert empty["note"] == ""

        handling_only = _json_request(base_url + currency_url, "PUT", {
            "failure_reason": "",
            "handling_note": "暂不处理，观察下一轮评测",
        })
        assert handling_only["failure_reason"] == ""
        assert handling_only["handling_note"] == "暂不处理，观察下一轮评测"

        legacy = _json_request(base_url + legacy_url, "PUT", {"note": "旧版备注仍可读取"})
        assert legacy["failure_reason"] == ""
        assert legacy["handling_note"] == "旧版备注仍可读取"
        assert legacy["note"] == "旧版备注仍可读取"
    finally:
        _stop_server(server, thread)

    server, thread, base_url = _start_server(config, storage)
    try:
        persisted = _json_request(base_url + invoice_url)
        assert persisted["failure_reason"] == "响应额外添加了说明"
        assert persisted["handling_note"] == "回滚候选提示词并补充严格格式约束"
        assert _json_request(base_url + currency_url)["handling_note"] == "暂不处理，观察下一轮评测"
        assert _json_request(base_url + legacy_url)["handling_note"] == "旧版备注仍可读取"

        compare_query = urlencode({
            "baseline_id": baseline["id"],
            "candidate_id": candidate["id"],
            "baseline_variant": "Release baseline",
            "candidate_variant": "Release candidate",
            "status": "全部",
        })
        with urlopen(f"{base_url}/api/regression-review/export.md?{compare_query}") as response:
            assert response.status == 200
            assert response.headers.get_content_type() == "text/markdown"
            markdown = response.read().decode("utf-8")

        for case_id in ("invoice-number", "total-due", "currency", "legacy-compatibility"):
            assert case_id in markdown

        def sample_section(case_id):
            heading = next(
                line for line in markdown.splitlines()
                if line.startswith("## ") and line.endswith(f"· {case_id}")
            )
            start = markdown.index(heading)
            end = markdown.find("\n## ", start + len(heading))
            return markdown[start:] if end < 0 else markdown[start:end]

        invoice_section = sample_section("invoice-number")
        assert "响应额外添加了说明" in invoice_section
        assert "回滚候选提示词并补充严格格式约束" in invoice_section
        assert "响应额外添加了说明" not in sample_section("total-due")
        assert "回滚候选提示词并补充严格格式约束" not in sample_section("total-due")
        assert "审阅备注：" not in sample_section("total-due")
        assert "暂不处理，观察下一轮评测" in sample_section("currency")
        assert "旧版备注仍可读取" in sample_section("legacy-compatibility")
    finally:
        _stop_server(server, thread)
