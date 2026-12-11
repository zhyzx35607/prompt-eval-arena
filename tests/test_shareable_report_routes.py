import json
from http.server import ThreadingHTTPServer
from threading import Thread
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import urlopen

import pytest

from prompt_arena.runner import EvaluationRunner
from prompt_arena.server import create_handler


def _start_report_server(storage):
    config = {
        "provider": {"type": "openai-compatible", "base_url": "http://127.0.0.1:1/v1", "model": "unused"},
        "storage_path": storage,
        "conversation_scenarios_path": storage / "scenarios",
        "templates_path": storage / "templates",
        "failure_workbench_path": storage / "failure-workbench",
    }
    runner = EvaluationRunner(config, [], storage)
    server = ThreadingHTTPServer(("127.0.0.1", 0), create_handler(config, runner))
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def test_saved_evaluation_report_filters_variants_and_downloads_html(tmp_path):
    storage = tmp_path / "results"
    storage.mkdir()
    config = {
        "provider": {"type": "openai-compatible", "base_url": "http://127.0.0.1:1/v1", "model": "unused"},
        "storage_path": storage,
        "conversation_scenarios_path": tmp_path / "scenarios",
        "templates_path": tmp_path / "templates",
        "failure_workbench_path": tmp_path / "failure-workbench",
    }
    evaluation_id = "33333333-3333-4333-8333-333333333333"
    evaluation = {
        "id": evaluation_id,
        "created_at": "2026-12-09T12:00:00+00:00",
        "case_count": 2,
        "score_metric": "case_pass_rate",
        "score_scale": "0_to_1",
        "provider": "openai-compatible",
        "temperature": 0.2,
        "selected_tags": ["财务", "发票"],
        "tag_match": "all",
        "generation_settings": {
            "provider": "openai-compatible", "temperature": 0.2, "api_key": "DO_NOT_EXPORT",
        },
        "variants": [
            {
                "name": "精选回答",
                "model": "model-alpha",
                "template": "请抽取发票号码：{{text}}",
                "passed_cases": 1,
                "case_count": 2,
                "pass_rate": 0.5,
                "avg_latency_ms": 65.25,
                "rows": [{
                    "case_id": "invoice-1",
                    "input": {"text": "抽取发票号码"},
                    "expected": "A-17",
                    "response": "发票号码：A-17",
                    "passed": True,
                    "latency_ms": 42.5,
                    "checks": [{"type": "contains", "detail": "A-17", "passed": True}],
                }, {
                    "case_id": "invoice-2",
                    "input": {"text": "查找第二张发票"},
                    "expected": "B-18",
                    "response": "无法识别税号",
                    "error": "401 Unauthorized: provider rejected DO_NOT_EXPORT",
                    "passed": False,
                    "latency_ms": 88.0,
                    "checks": [{"type": "contains", "detail": "B-18", "passed": False}],
                }],
            },
            {
                "name": "未选版本",
                "model": "model-beta",
                "passed_cases": 0,
                "case_count": 1,
                "pass_rate": 0.0,
                "avg_latency_ms": 88.0,
                "rows": [{
                    "case_id": "invoice-1",
                    "input": {"text": "抽取发票号码"},
                    "response": "内部比较答案",
                    "passed": False,
                    "latency_ms": 88.0,
                    "checks": [{"type": "contains", "detail": "A-17", "passed": False}],
                }],
            },
        ],
    }
    (storage / f"{evaluation_id}.json").write_text(json.dumps(evaluation, ensure_ascii=False), encoding="utf-8")
    runner = EvaluationRunner(config, [], storage)
    server = ThreadingHTTPServer(("127.0.0.1", 0), create_handler(config, runner))
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{server.server_port}/api/evaluations/{evaluation_id}/report.html?variant=%E7%B2%BE%E9%80%89%E5%9B%9E%E7%AD%94"
        with urlopen(url) as response:
            report = response.read().decode("utf-8")
            assert response.status == 200
            assert response.headers["Content-Type"] == "text/html; charset=utf-8"
            assert response.headers.get("Content-Disposition") is None

        assert "model-alpha" in report
        assert evaluation_id in report
        assert "case_pass_rate" in report and "0_to_1" in report
        assert "2026-12-09" in report and "案例数：2" in report
        assert "财务、发票" in report and "全部标签均需匹配" in report
        assert "请抽取发票号码：{{text}}" in report
        assert "openai-compatible" in report and "0.2" in report
        assert "DO_NOT_EXPORT" not in report
        assert "401 Unauthorized: provider rejected [已隐藏]" in report
        assert "1 / 2（50.0%）" in report
        assert "参考答案" in report and "A-17" in report
        assert "发票号码：A-17" in report
        assert "通过" in report and "未通过" in report and "42.5 毫秒" in report
        assert "invoice-1" in report and "invoice-2" in report
        assert "无法识别税号" in report and "B-18" in report
        assert "model-beta" not in report
        assert "内部比较答案" not in report
        assert "<h2>错误概况</h2>" in report
        assert "1 / 2" in report and "contains（1）" in report
        assert "<td>1</td><td>contains（1）</td>" in report
        assert "@media print" in report and "break-inside:avoid" in report
        assert "details:not([open])>:not(summary){display:block!important}" in report
        assert "id='sample-search'" in report and "id='sample-outcome'" in report
        assert "data-case-id='invoice-1'" in report and "data-outcome='pass'" in report
        assert "sample.hidden=!(matchesText&&matchesOutcome)" in report
        assert "match.open=true;match.scrollIntoView" in report
        assert report.count("<script>") == 1
        assert not any(f'{attribute}="http' in report for attribute in ("src", "href"))

        with urlopen(url + "&download=1") as response:
            downloaded = response.read().decode("utf-8")
            assert response.headers["Content-Disposition"] == f'attachment; filename="prompt-arena-{evaluation_id}-report.html"'
        assert downloaded == report
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_saved_evaluation_report_rejects_unknown_variant_and_missing_result(tmp_path):
    storage = tmp_path / "results"
    storage.mkdir()
    evaluation_id = "44444444-4444-4444-8444-444444444444"
    evaluation = {
        "id": evaluation_id,
        "variants": [{"name": "可用版本", "model": "model-alpha", "rows": []}],
    }
    (storage / f"{evaluation_id}.json").write_text(
        json.dumps(evaluation, ensure_ascii=False), encoding="utf-8"
    )
    server, thread = _start_report_server(storage)
    try:
        base = f"http://127.0.0.1:{server.server_port}/api/evaluations"
        with pytest.raises(HTTPError) as captured:
            unknown_variant = quote("不存在")
            urlopen(f"{base}/{evaluation_id}/report.html?variant={unknown_variant}")
        error = captured.value
        assert error.status == 400
        assert "找不到所选变体" in error.read().decode("utf-8")
        with pytest.raises(HTTPError) as captured:
            urlopen(f"{base}/missing/report.html")
        error = captured.value
        assert error.status == 404
        assert "找不到这份评测结果" in error.read().decode("utf-8")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
