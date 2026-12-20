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


def _write_evaluation(storage, evaluation_id, variants):
    evaluation = {"id": evaluation_id, "variants": variants}
    (storage / f"{evaluation_id}.json").write_text(
        json.dumps(evaluation, ensure_ascii=False), encoding="utf-8",
    )


def test_failed_case_export_preserves_original_cases_and_filters_variants(tmp_path):
    storage = tmp_path / "results"
    storage.mkdir()
    case_a = {
        "id": "case-é",
        "input": {"text": "需要保留的输入"},
        "expected": "答案甲",
        "tags": ["回归"],
        "metadata": {"owner": "测试"},
    }
    case_b = {"id": "case-b", "input": "第二个输入", "expected": "答案乙"}
    evaluation_id = "55555555-5555-4555-8555-555555555555"
    _write_evaluation(storage, evaluation_id, [
        {
            "name": "版本 A",
            "rows": [
                    {
                        "case_id": case_a["id"], "case": case_a,
                        "passed": False, "checks": [{"passed": False}],
                    },
                {"case_id": "passed", "case": {"id": "passed"}, "passed": True},
            ],
        },
            {
                "name": "版本 B",
                "rows": [{
                    "case_id": case_b["id"], "case": case_b,
                    "passed": False, "checks": [{"passed": False}],
                }],
            },
    ])
    server, thread = _start_report_server(storage)
    try:
        base = f"http://127.0.0.1:{server.server_port}/api/evaluations/{evaluation_id}/failed-cases.jsonl"
        with urlopen(base) as response:
            assert response.status == 200
            assert response.headers["Content-Type"] == "application/x-ndjson; charset=utf-8"
            assert response.headers["Content-Disposition"] == (
                f'attachment; filename="prompt-arena-{evaluation_id}-failed-cases.jsonl"'
            )
            exported = [json.loads(line) for line in response.read().decode("utf-8").splitlines()]

        with urlopen(f"{base}?variant={quote('版本 B')}") as response:
            filtered = [json.loads(line) for line in response.read().decode("utf-8").splitlines()]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    assert exported == [case_a, case_b]
    assert filtered == [case_b]


def test_failed_case_export_supports_scoring_failure_and_execution_error_modes(tmp_path):
    storage = tmp_path / "results"
    storage.mkdir()
    score_failure = {"id": "score-failure", "input": "bad score"}
    check_failure = {"id": "check-failure", "input": "failed check"}
    execution_error = {"id": "execution-error", "input": "provider call"}
    unscored = {"id": "unscored", "input": "pending score"}
    empty_checks = {"id": "empty-checks", "input": "pending checks"}
    incomplete_check = {"id": "incomplete-check", "input": "incomplete check"}
    unscored_error = {"id": "unscored-error", "input": "provider call before scoring"}
    evaluation_id = "66666666-6666-4666-8666-666666666666"
    _write_evaluation(storage, evaluation_id, [{
        "name": "版本 A",
        "rows": [
            {
                "case_id": score_failure["id"], "case": score_failure,
                "passed": False, "score": 0.5,
            },
            {
                "case_id": check_failure["id"], "case": check_failure,
                "passed": False, "checks": [{"passed": False}],
            },
            {
                "case_id": execution_error["id"], "case": execution_error,
                "passed": False, "error": "provider unavailable",
            },
            {"case_id": unscored["id"], "case": unscored},
            {
                "case_id": empty_checks["id"], "case": empty_checks,
                "passed": False, "checks": [],
            },
            {
                "case_id": incomplete_check["id"], "case": incomplete_check,
                "passed": False, "checks": [{"passed": None}],
            },
            {
                "case_id": unscored_error["id"], "case": unscored_error,
                "passed": None, "error": "provider unavailable",
            },
        ],
    }])
    server, thread = _start_report_server(storage)
    try:
        base = f"http://127.0.0.1:{server.server_port}/api/evaluations/{evaluation_id}/failed-cases.jsonl"
        with urlopen(base) as response:
            scoring_cases = [json.loads(line) for line in response.read().decode("utf-8").splitlines()]
        with urlopen(f"{base}?failure_mode=execution_errors") as response:
            execution_error_cases = [json.loads(line) for line in response.read().decode("utf-8").splitlines()]
        with urlopen(f"{base}?failure_mode=all") as response:
            all_cases = [json.loads(line) for line in response.read().decode("utf-8").splitlines()]
        with urlopen(f"{base}?include_errors=1") as response:
            legacy_all_cases = [json.loads(line) for line in response.read().decode("utf-8").splitlines()]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    assert scoring_cases == [score_failure, check_failure]
    assert execution_error_cases == [execution_error, unscored_error]
    assert all_cases == [score_failure, check_failure, execution_error, unscored_error]
    assert legacy_all_cases == all_cases


def test_failed_case_export_returns_204_when_no_cases_match(tmp_path):
    storage = tmp_path / "results"
    storage.mkdir()
    evaluation_id = "77777777-7777-4777-8777-777777777777"
    _write_evaluation(storage, evaluation_id, [{
        "name": "版本 A",
        "rows": [{"case_id": "passed", "case": {"id": "passed"}, "passed": True}],
    }])
    server, thread = _start_report_server(storage)
    try:
        url = f"http://127.0.0.1:{server.server_port}/api/evaluations/{evaluation_id}/failed-cases.jsonl"
        with urlopen(url) as response:
            assert response.status == 204
            assert response.read() == b""
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_failed_case_export_rejects_unknown_evaluations_and_invalid_filters(tmp_path):
    storage = tmp_path / "results"
    storage.mkdir()
    evaluation_id = "88888888-8888-4888-8888-888888888888"
    _write_evaluation(storage, evaluation_id, [{"name": "版本 A", "rows": []}])
    server, thread = _start_report_server(storage)
    try:
        base = f"http://127.0.0.1:{server.server_port}/api/evaluations"
        for url, expected_status in [
            (f"{base}/missing/failed-cases.jsonl", 404),
            (f"{base}/{evaluation_id}/failed-cases.jsonl?include_errors=maybe", 400),
            (f"{base}/{evaluation_id}/failed-cases.jsonl?failure_mode=unknown", 400),
            (f"{base}/{evaluation_id}/failed-cases.jsonl?failure_mode=all&include_errors=1", 400),
            (f"{base}/{evaluation_id}/failed-cases.jsonl?variant=", 400),
            (f"{base}/{evaluation_id}/failed-cases.jsonl?variant=unknown", 400),
        ]:
            with pytest.raises(HTTPError) as captured:
                urlopen(url)
            assert captured.value.code == expected_status
            assert json.loads(captured.value.read())["error"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.mark.parametrize(("row", "error_message"), [
    (
        {"case_id": "expected-id", "passed": False, "checks": [{"passed": False}]},
        "失败样例缺少有效的原始案例快照",
    ),
    (
        {
            "case_id": "expected-id", "case": {"id": "different-id"},
            "passed": False, "checks": [{"passed": False}],
        },
        "编号与原始案例快照不一致",
    ),
])
def test_failed_case_export_rejects_missing_or_mismatched_case_snapshots(tmp_path, row, error_message):
    storage = tmp_path / "results"
    storage.mkdir()
    evaluation_id = "99999999-9999-4999-8999-999999999999"
    _write_evaluation(storage, evaluation_id, [{
        "name": "版本 A",
        "rows": [row],
    }])
    server, thread = _start_report_server(storage)
    try:
        url = f"http://127.0.0.1:{server.server_port}/api/evaluations/{evaluation_id}/failed-cases.jsonl"
        with pytest.raises(HTTPError) as captured:
            urlopen(url)
        assert captured.value.code == 400
        assert error_message in json.loads(captured.value.read())["error"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
