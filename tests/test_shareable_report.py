from prompt_eval_arena.shareable_report import render_report
from prompt_eval_arena.shareable_reports import render_report as legacy_render_report


def test_report_redacts_credentials_and_renders_usage_and_costs():
    evaluation = {
        "generation_settings": {"api_key": "DO_NOT_EXPORT"},
        "cost_report": {"candidates": [{
            "variant": "A", "model": "m",
            "total_input_tokens": 1200, "total_output_tokens": 300,
            "input_price_per_million": 2, "output_price_per_million": 8,
            "estimated_cost_usd": 0.0048,
            "rows": [{"case_id": "case-1", "input_tokens": 1000,
                      "output_tokens": 200, "estimated_cost_usd": 0.0036}],
        }]},
        "variants": [{
            "name": "A", "model": "m", "rows": [{
                "case_id": "case-1", "error": (
                    "rejected DO_NOT_EXPORT; Authorization: Bearer private-token; "
                    "Authorization: Bearer \"quoted-token\"; Authorization: Basic dXNlcjpwYXNz; "
                    "Bearer standalone-token; api_key=sk-proj-abcdefghijklmnop"
                ),
            }],
        }],
    }

    report = render_report(evaluation)
    assert legacy_render_report(evaluation) == report

    assert "DO_NOT_EXPORT" not in report
    assert "private-token" not in report
    assert "quoted-token" not in report and "dXNlcjpwYXNz" not in report
    assert "sk-proj-abcdefghijklmnop" not in report
    assert "Authorization: [已隐藏]" in report and "Bearer [已隐藏]" in report
    assert "1,200 / 300" in report and "$2 / $8" in report and "$0.0048" in report
    assert (
        "<th>提示词变体 / 模型</th><th>通过案例</th><th>平均响应时间</th>"
        "<th>输入 / 输出令牌</th><th>输入 / 输出单价（美元 / 百万令牌）</th>"
        "<th>估算费用（美元）</th>"
    ) in report
    assert report.count("<th>") == 7 and report.count("<td>") == 5
    assert "输入 1,000 / 输出 200" in report and "$0.0036" in report
