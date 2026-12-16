import json
import sys

import pytest
import yaml

from prompt_arena.cli import main
from prompt_arena.regression_baselines import compare_evaluations, render_json, render_markdown
from prompt_arena.runner import EvaluationRunner
from prompt_arena.server import load_config


def _row(case, response, passed, checks):
    return {"case_id": case["id"], "case": case, "response": response, "passed": passed,
            "checks": [{"type": "exact", "passed": value, "detail": ""} for value in checks]}


def test_baseline_snapshot_comparison_exports_and_cli(tmp_path, monkeypatch, capsys):
    case_a = {"id": "case-a", "input": "A", "expected": "yes", "checks": [{"type": "exact", "value": "yes"}]}
    case_b = {"id": "case-b", "input": "B", "expected": "yes", "checks": [{"type": "exact", "value": "yes"}]}
    case_c = {"id": "case-c", "input": "C", "expected": "yes", "checks": [{"type": "exact", "value": "yes"}]}
    original = {"id": "123e4567-e89b-12d3-a456-426614174000", "model": "old-model", "selected_case_ids": ["case-a", "case-b", "case-c"],
                "variants": [{"name": "Original", "template": "{{input}}", "rows": [
                    _row(case_a, "yes", True, [True]), _row(case_b, "no", False, [False]), _row(case_c, "same", True, [True]),
                ]}]}
    candidate = {"id": "123e4567-e89b-12d3-a456-426614174001", "model": "new-model", "variants": [{"name": "Candidate", "rows": [
        _row(case_a, "no", False, [False]), _row(case_b, "yes", True, [True]), _row(case_c, "changed answer", True, [True]),
    ]}]}
    storage = tmp_path / "results"
    storage.mkdir()
    (storage / f"{original['id']}.json").write_text(json.dumps(original), encoding="utf-8")
    (storage / f"{candidate['id']}.json").write_text(json.dumps(candidate), encoding="utf-8")
    cases_path = tmp_path / "cases.jsonl"
    # The dataset has since changed; baseline creation must use the saved run's case snapshot.
    cases_path.write_text(json.dumps(case_a | {"input": "edited"}) + "\n", encoding="utf-8")
    config_path = tmp_path / "arena.yaml"
    config_path.write_text(yaml.safe_dump({"cases": str(cases_path), "storage_dir": str(storage)}), encoding="utf-8")
    config, _ = load_config(config_path)
    runner = EvaluationRunner(config, [], storage)

    saved = runner.create_baseline("release-1", original["id"], "Original")
    assert saved["cases"][0] == case_a
    assert runner.get_baseline("release-1")["id"] == saved["id"]
    assert runner.list_baselines(include_archived=False)[0]["name"] == "release-1"

    summary = runner.compare_baseline(saved["id"], candidate["id"], "Candidate")
    assert summary["counts"] == {
        "total": 3, "regressions": 1, "improvements": 1, "unchanged": 1, "incomparable": 0,
    }
    assert summary["pass_rate_delta"] == 0
    assert summary["answer_changes"] == 3
    assert {case["case_id"]: case["score_delta"] for case in summary["cases"]} == {"case-a": -1, "case-b": 1, "case-c": 0}
    assert "答案变化" in render_markdown(summary)
    assert "100.0% → 0.0%" in render_markdown(summary)
    assert json.loads(render_json(summary))["counts"] == summary["counts"]

    export = tmp_path / "release.md"
    monkeypatch.setattr(sys, "argv", ["prompt-arena", "baseline", "compare", "--config", str(config_path),
                                      "--baseline", "release-1", "--evaluation-id", candidate["id"], "--variant", "Candidate",
                                      "--export", str(export)])
    main()
    cli_summary = json.loads(capsys.readouterr().out)
    assert cli_summary["summary"]["regressed_cases"] == 1
    assert cli_summary["summary"]["improved_cases"] == 1
    assert "退化 1 个" in export.read_text(encoding="utf-8")

    archived = runner.archive_baseline(saved["id"])
    assert archived["archived"] is True
    assert runner.list_baselines(include_archived=False) == []
    with pytest.raises(ValueError, match="already exists"):
        runner.create_baseline("release-1", original["id"], "Original")


def test_file_compare_cli_writes_json_release_summary(tmp_path, monkeypatch, capsys):
    case = {"id": "one", "checks": [{"type": "exact", "passed": True}]}
    old = {"id": "old", "model": "m1", "variants": [{"name": "p", "rows": [_row(case, "before", True, [True])]}]}
    new = {"id": "new", "model": "m2", "variants": [{"name": "p", "rows": [_row(case, "after", False, [False])]}]}
    old_path, new_path = tmp_path / "base.json", tmp_path / "candidate.json"
    export = tmp_path / "release.json"
    old_path.write_text(json.dumps(old), encoding="utf-8")
    new_path.write_text(json.dumps(new), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["prompt-arena", "baseline", "compare", str(old_path), str(new_path), "--export", str(export)])
    main()
    result = json.loads(capsys.readouterr().out)
    assert result["counts"]["regressions"] == 1
    assert json.loads(export.read_text(encoding="utf-8"))["cases"][0]["answer_changed"] is True


def test_compare_marks_missing_and_invalid_scores_incomparable_and_excludes_them_from_rates():
    case_ok = {"id": "ok", "checks": [{"type": "exact", "value": "yes"}]}
    case_basis = {"id": "basis", "checks": [{"type": "exact", "value": "yes"}]}
    case_invalid = {"id": "invalid", "checks": [{"type": "exact", "value": "yes"}]}
    case_missing_candidate = {"id": "missing-candidate", "checks": [{"type": "exact", "value": "yes"}]}
    case_missing_baseline = {"id": "missing-baseline", "checks": [{"type": "exact", "value": "yes"}]}
    baseline = {"variants": [{"name": "old", "rows": [
        _row(case_ok, "yes", True, [True]),
        _row(case_basis, "yes", True, [True]),
        _row(case_invalid, "maybe", False, ["yes"]),
        _row(case_missing_candidate, "yes", True, [True]),
    ]}]}
    candidate_basis = case_basis | {"checks": [{"type": "contains", "value": "yes"}]}
    candidate = {"variants": [{"name": "new", "rows": [
        _row(case_ok, "no", False, [False]),
        _row(candidate_basis, "yes", True, [True]),
        _row(case_invalid, "yes", True, [True]),
        _row(case_missing_baseline, "yes", True, [True]),
    ]}]}

    summary = compare_evaluations(baseline, candidate)
    cases = {case["case_id"]: case for case in summary["cases"]}

    assert summary["counts"] == {
        "total": 5, "regressions": 1, "improvements": 0, "unchanged": 0, "incomparable": 4,
    }
    assert summary["comparable_cases"] == 1
    assert summary["baseline_pass_rate"] == 1
    assert summary["candidate_pass_rate"] == 0
    assert summary["pass_rate_delta"] == -1
    assert summary["average_score_delta"] == -1
    assert cases["basis"]["status"] == "incomparable"
    assert cases["basis"]["score_delta"] is None
    assert cases["basis"]["incomparable_reasons"] == ["scoring_basis_mismatch"]
    assert cases["invalid"]["incomparable_reasons"] == ["baseline_invalid_checks"]
    assert cases["missing-candidate"]["incomparable_reasons"] == ["missing_candidate"]
    assert cases["missing-baseline"]["incomparable_reasons"] == ["missing_baseline"]
    assert summary["incomparable_reasons"] == {
        "scoring_basis_mismatch": 1,
        "baseline_invalid_checks": 1,
        "missing_candidate": 1,
        "missing_baseline": 1,
    }
    markdown = render_markdown(summary)
    assert "不可比较" in markdown
    assert "基线与候选的评分依据不同" in markdown
    assert "100.0% → 缺失" in markdown
    assert "缺失 → 100.0%" in markdown


@pytest.mark.parametrize(
    ("baseline_config", "candidate_config", "reason", "reason_message"),
    [
        ({"score_metric": "exact_match"}, {"score_metric": "semantic"}, "score_metric_mismatch", "基线与候选的全局评分指标不同"),
        ({"score_scale": "0-1"}, {"score_scale": "0-100"}, "score_scale_mismatch", "基线与候选的全局评分尺度不同"),
    ],
)
def test_compare_marks_conflicting_global_score_configuration_incomparable(
    baseline_config, candidate_config, reason, reason_message,
):
    case = {"id": "one", "checks": [{"type": "exact", "value": "yes"}]}
    baseline = {**baseline_config, "variants": [{"name": "old", "rows": [_row(case, "yes", True, [True])]}]}
    candidate = {**candidate_config, "variants": [{"name": "new", "rows": [_row(case, "yes", True, [True])]}]}

    summary = compare_evaluations(baseline, candidate)

    assert summary["cases"][0]["status"] == "incomparable"
    assert summary["cases"][0]["score_delta"] is None
    assert summary["cases"][0]["incomparable_reasons"] == [reason]
    assert summary["average_score_delta"] is None
    assert summary["baseline_pass_rate"] is None
    assert reason_message in render_markdown(summary)


def test_compare_handles_missing_score_checks_without_comparable_rows():
    case = {"id": "one", "checks": [{"type": "exact", "value": "yes"}]}
    baseline = {"variants": [{"name": "old", "rows": [{"case_id": "one", "case": case, "passed": True}]}]}
    candidate = {"variants": [{"name": "new", "rows": [_row(case, "yes", True, [True])]}]}

    summary = compare_evaluations(baseline, candidate)
    markdown = render_markdown(summary)

    assert summary["cases"][0]["incomparable_reasons"] == ["baseline_missing_checks"]
    assert summary["average_score_delta"] is None
    assert summary["candidate_pass_rate"] is None
    assert "— → —" in markdown
    assert "基线缺少有效评分检查项" in markdown
