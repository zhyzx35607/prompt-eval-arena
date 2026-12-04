import json

from prompt_eval_arena.budget_picker import build_configurations, main


def _row(case_id, passed, input_tokens, output_tokens, latency_ms, tags=None):
    return {
        "case_id": case_id,
        "passed": passed,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "latency_ms": latency_ms,
        "tags": tags or [],
        "checks": [{"type": "exact", "passed": passed, "detail": "case result"}],
        "input": {"text": case_id},
        "expected": "ok",
        "response": "ok" if passed else "wrong",
    }


def test_cli_report_uses_saved_usage_and_recommends_cheapest_qualifying_run(tmp_path, capsys):
    runs = tmp_path / "runs"
    runs.mkdir()
    evaluations = [
        {
            "id": "run-cheap", "model": "cheap-model", "provider": "openai-compatible",
            "variants": [{"name": "accurate", "template": "short", "rows": [
                _row("case-a", True, 5, 10, 80, ["invoice"]),
                _row("case-b", True, 10, 20, 120, ["invoice"]),
            ]}],
        },
        {
            "id": "run-expensive", "model": "expensive-model", "provider": "openai-compatible",
            "variants": [{"name": "accurate", "template": "long", "rows": [
                _row("case-a", True, 1000, 1000, 40, ["invoice"]),
                _row("case-b", True, 1000, 1000, 50, ["invoice"]),
            ]}],
        },
    ]
    for evaluation in evaluations:
        (runs / f"{evaluation['id']}.json").write_text(json.dumps(evaluation), encoding="utf-8")
    report = tmp_path / "choice.html"

    assert main([
        "--runs", str(runs), "--min-score", "0.8",
        "--input-price-per-million", "1", "--output-price-per-million", "2",
        "--request-budget", "0.04", "--output", str(report),
    ]) == 0
    capsys.readouterr()

    html = report.read_text(encoding="utf-8")
    assert "Recommended: cheap-model / accurate" in html
    assert "$0.0375 per 1,000 requests" in html
    assert "case-a" in html and "case-b" in html
    assert "expensive-model" in html


def test_tag_threshold_uses_case_pass_rate_and_missing_usage_stays_unknown():
    run = {
        "id": "legacy", "model": "old-model", "variants": [{
            "name": "old", "check_pass_rate": 1.0,
            "rows": [
                _row("case-a", False, None, None, 90, ["target"]),
                _row("case-b", True, None, None, 30, ["other"]),
            ],
        }],
    }
    [candidate] = build_configurations(
        [run], input_price_per_million=1, output_price_per_million=1,
        min_score=0.8, tags=["target"],
    )

    assert candidate["score_scale"] == "case_pass_rate"
    assert candidate["case_ids"] == ["case-a"]
    assert candidate["case_pass_rate"] == 0
    assert candidate["qualifies"] is False
    assert candidate["estimated_cost_per_1000"] is None
    assert candidate["cost_status"] == "unknown"
    assert "token usage missing for 1 of 1 cases" in candidate["cost_unknown_reasons"]
