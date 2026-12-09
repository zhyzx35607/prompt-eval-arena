import csv
import io

from prompt_eval_arena.model_value_map import aggregate_evaluation, export_csv, filter_candidates


def _row(case_id, *, passed, latency_ms, input_tokens, output_tokens, error=None):
    row = {
        "case_id": case_id,
        "passed": passed,
        "latency_ms": latency_ms,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
    }
    if error:
        row["error"] = error
    return row


def _evaluation(rows):
    return {
        "id": "evaluation-1",
        "model": "示例模型",
        "variants": [{"name": "默认提示词", "rows": rows}],
    }


def test_aggregate_uses_successful_latency_and_keeps_incomplete_total_cost_unknown():
    evaluation = _evaluation([
        _row("发票一", passed=True, latency_ms=100, input_tokens=1000, output_tokens=2000),
        _row("发票二", passed=False, latency_ms=300, input_tokens=2000, output_tokens=1000),
        _row("发票三", passed=False, latency_ms=1, input_tokens=500, output_tokens=500, error="请求失败"),
        _row("发票四", passed=False, latency_ms=None, input_tokens=None, output_tokens=None, error="请求失败"),
    ])

    [candidate] = aggregate_evaluation(evaluation, {
        "示例模型": {"input_price_per_million": 2, "output_price_per_million": 10},
    })

    assert candidate["successful_count"] == 2
    assert candidate["passed_count"] == 1
    assert candidate["case_count"] == 4
    assert candidate["average_score"] == 1 / 4
    assert candidate["avg_latency_ms"] == 200
    assert [row["estimated_cost_usd"] for row in candidate["rows"]] == [0.022, 0.014, 0.006, None]
    assert candidate["estimated_cost_usd"] is None
    assert candidate["cost_status"] == "未知"
    assert candidate["total_input_tokens"] is None
    assert "1 个调用缺少输入或输出 token 用量" in candidate["cost_unknown_reasons"]


def test_missing_price_or_successful_usage_is_unknown_and_budget_excludes_unknown():
    complete = _evaluation([
        _row("发票一", passed=True, latency_ms=100, input_tokens=1000, output_tokens=2000),
    ])
    [unpriced] = aggregate_evaluation(complete)
    assert unpriced["estimated_cost_usd"] is None
    assert unpriced["cost_status"] == "未知"
    assert unpriced["cost_unknown_reasons"]
    assert filter_candidates([unpriced], max_cost=1) == []

    missing_usage = _evaluation([
        _row("发票一", passed=True, latency_ms=100, input_tokens=1000, output_tokens=None),
    ])
    [unknown_usage] = aggregate_evaluation(missing_usage, {
        "示例模型": {"input_price_per_million": 2, "output_price_per_million": 10},
    })
    assert unknown_usage["estimated_cost_usd"] is None
    assert unknown_usage["cost_status"] == "未知"
    assert unknown_usage["cost_unknown_reasons"]
    assert filter_candidates([unknown_usage], max_cost=1) == []


def test_usage_accepts_provider_token_aliases_and_rejects_fractional_counts():
    evaluation = _evaluation([
        {"case_id": "完整用量", "passed": True, "latency_ms": 100,
         "usage": {"prompt_tokens": 12, "completion_tokens": 3}},
        _row("非整数用量", passed=True, latency_ms=100, input_tokens=1.5, output_tokens=3),
    ])

    [candidate] = aggregate_evaluation(evaluation, {
        "示例模型": {"input_price_per_million": 2, "output_price_per_million": 10},
    })

    assert candidate["rows"][0]["input_tokens"] == 12
    assert candidate["rows"][0]["output_tokens"] == 3
    assert candidate["rows"][1]["input_tokens"] is None
    assert candidate["estimated_cost_usd"] is None
    assert candidate["missing_usage_count"] == 1


def test_filters_apply_score_latency_and_known_cost_thresholds_and_csv_explains_basis():
    evaluation = _evaluation([
        _row("发票一", passed=True, latency_ms=100, input_tokens=1000, output_tokens=2000),
        _row("发票二", passed=False, latency_ms=300, input_tokens=2000, output_tokens=1000),
    ])
    [candidate] = aggregate_evaluation(evaluation, {
        "示例模型": {"input_price_per_million": 2, "output_price_per_million": 10},
    })

    assert candidate["estimated_cost_usd"] == 0.036
    assert candidate["cost_status"] == "已估算"
    assert filter_candidates([candidate], min_score=0.6) == []
    assert filter_candidates([candidate], max_latency_ms=199) == []
    assert filter_candidates([candidate], max_cost=0.035) == []
    assert filter_candidates([candidate], min_score=0.5, max_latency_ms=200, max_cost=0.036,
                             exclude_failures=False) == [candidate]

    csv_text = export_csv([candidate], exclude_failures=False)
    assert "发票一" in csv_text and "发票二" in csv_text
    assert "美元 / 百万 token" in csv_text
    assert "输入 token" in csv_text and "输出 token" in csv_text
    assert "费用缺失项" in csv_text and "评分口径" in csv_text
    assert "通过题数 / 全部题数，调用失败计为未通过" in csv_text

    [unpriced] = aggregate_evaluation(evaluation)
    csv_text = export_csv([unpriced], exclude_failures=False)
    assert "未知" in csv_text
    csv_row = next(csv.DictReader(io.StringIO(csv_text)))
    assert csv_row["汇总估算费用（美元）"] == ""
    assert csv_row["费用缺失项"] == "未填写输入单价；未填写输出单价"
    assert csv_row["价格口径"] == "USD / 1,000,000 tokens"


def test_all_failed_calls_are_not_recommended_as_fast_or_low_cost():
    evaluation = _evaluation([
        _row("发票一", passed=False, latency_ms=None, input_tokens=None,
             output_tokens=None, error="请求失败"),
        _row("发票二", passed=False, latency_ms=1, input_tokens=0,
             output_tokens=0, error="请求失败"),
    ])
    [candidate] = aggregate_evaluation(evaluation, {
        "示例模型": {"input_price_per_million": 0, "output_price_per_million": 0},
    })

    assert candidate["successful_count"] == 0
    assert candidate["average_score"] == 0
    assert candidate["avg_latency_ms"] is None
    assert candidate["estimated_cost_usd"] is None
    assert candidate["cost_status"] == "未知"
    assert filter_candidates([candidate]) == []
    assert filter_candidates([candidate], max_latency_ms=1, max_cost=0) == []


def test_failed_only_variant_keeps_cost_from_complete_returned_usage_but_is_not_recommended():
    evaluation = _evaluation([
        _row("发票一", passed=False, latency_ms=1, input_tokens=10,
             output_tokens=20, error="模型返回失败状态但附带用量"),
    ])

    [candidate] = aggregate_evaluation(evaluation, {
        "示例模型": {"input_price_per_million": 2, "output_price_per_million": 4},
    })

    assert candidate["successful_count"] == 0
    assert candidate["avg_latency_ms"] is None
    assert candidate["total_input_tokens"] == 10
    assert candidate["total_output_tokens"] == 20
    assert candidate["estimated_cost_usd"] == 0.0001
    assert filter_candidates([candidate], max_cost=1) == []


def test_exact_decimal_cost_at_budget_limit_remains_eligible():
    evaluation = _evaluation([
        _row("发票一", passed=True, latency_ms=100, input_tokens=18_270, output_tokens=0),
        _row("发票二", passed=True, latency_ms=100, input_tokens=0, output_tokens=9_730),
    ])

    [candidate] = aggregate_evaluation(evaluation, {
        "示例模型": {"input_price_per_million": 1, "output_price_per_million": 1},
    })

    assert [row["estimated_cost_usd"] for row in candidate["rows"]] == [0.01827, 0.00973]
    assert candidate["estimated_cost_usd"] == 0.028
    assert filter_candidates([candidate], max_cost=0.028) == [candidate]


def test_failure_filter_infers_legacy_rows_and_excludes_unknown_failure_state():
    passed = {
        "successful_count": 1,
        "rows": [{"passed": True, "latency_ms": 10}],
    }
    failed = {
        "successful_count": 1,
        "rows": [{"passed": True}, {"passed": False}],
    }
    unknown = {"successful_count": 1}

    assert filter_candidates([passed, failed, unknown]) == [passed]
    assert filter_candidates([passed, failed, unknown], exclude_failures=False) == [passed, failed, unknown]
    assert filter_candidates([passed, failed, unknown], exclude_failures=True) == [passed]


def test_error_call_does_not_count_as_pass_and_csv_records_cost_formula():
    evaluation = _evaluation([
        _row("异常记录", passed=True, latency_ms=None, input_tokens=10,
             output_tokens=20, error="请求失败"),
    ])
    [candidate] = aggregate_evaluation(evaluation, {
        "示例模型": {"input_price_per_million": 2, "output_price_per_million": 4},
    })

    assert candidate["passed_count"] == 0
    assert candidate["average_score"] == 0
    assert candidate["failure_count"] == 1
    csv_row = next(csv.DictReader(io.StringIO(export_csv([candidate], exclude_failures=False))))
    assert csv_row["费用估算口径"] == "（输入 token × 输入单价 + 输出 token × 输出单价）/ 1,000,000；按已记录的实际 token 用量估算"
    assert csv_row["费用缺失项"] == ""
