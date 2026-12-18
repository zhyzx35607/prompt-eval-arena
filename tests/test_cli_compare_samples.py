import json
import sys

import pytest
import yaml

import prompt_arena.cli as cli


BASELINE_ID = "00000000-0000-0000-0000-000000000001"
CANDIDATE_ID = "00000000-0000-0000-0000-000000000002"


def _row(case_id, checks, response, *, error=None):
    scoring_checks = [
        {"type": "exact", "value": f"reference {case_id}"}
        for check_definition in checks
    ]
    row = {
        "case_id": case_id,
        "case": {
            "id": case_id,
            "input": f"question {case_id}",
            "expected": f"reference {case_id}",
            "checks": scoring_checks,
        },
        "input": f"question {case_id}",
        "response": response,
        "checks": checks,
    }
    if error:
        row["error"] = error
    return row


def _write_saved_evaluations(tmp_path):
    storage = tmp_path / "results"
    storage.mkdir()
    baseline_rows = [
        _row("regression", [{"passed": True}, {"passed": True}], "old strong"),
        _row("improvement", [{"passed": False}], "old weak"),
        _row("unchanged", [{"passed": True}, {"passed": False}], "same"),
        _row("runtime-error", [{"passed": True}], "old answer", error="provider error"),
        _row("missing-checks", [], "old unscored"),
    ]
    candidate_rows = [
        _row("regression", [{"passed": True}, {"passed": False}], "new weak"),
        _row("improvement", [{"passed": True}], "new strong"),
        _row("unchanged", [{"passed": True}, {"passed": False}], "same"),
        _row("runtime-error", [{"passed": True}], "new answer"),
        _row("missing-checks", [], "new unscored"),
    ]
    for evaluation_id, name, rows in (
        (BASELINE_ID, "Baseline run", baseline_rows),
        (CANDIDATE_ID, "Candidate run", candidate_rows),
    ):
        evaluation = {
            "id": evaluation_id,
            "name": name,
            "dataset_id": "sample-dataset",
            "variants": [{"name": "default", "rows": rows}],
        }
        (storage / f"{evaluation_id}.json").write_text(
            json.dumps(evaluation, ensure_ascii=False), encoding="utf-8",
        )

    config = tmp_path / "prompt-arena.yaml"
    config.write_text(yaml.safe_dump({"storage_dir": str(storage)}), encoding="utf-8")
    return config


def _invoke_compare_samples(monkeypatch, config, *options):
    monkeypatch.chdir(config.parent)
    monkeypatch.setattr(sys, "argv", [
        "prompt-arena", "evaluation", "compare-samples",
        "--config", str(config),
        "--baseline-id", BASELINE_ID,
        "--candidate-id", CANDIDATE_ID,
        *options,
    ])
    cli.main()


def test_compare_samples_json_includes_statuses_errors_responses_and_diffs(
    tmp_path, monkeypatch, capsys,
):
    config = _write_saved_evaluations(tmp_path)

    _invoke_compare_samples(monkeypatch, config)

    comparison = json.loads(capsys.readouterr().out)
    samples = {sample["case_id"]: sample for sample in comparison["samples"]}
    assert {sample["status"] for sample in comparison["samples"]} == {
        "改进", "退化", "无变化", "不可比较",
    }
    assert comparison["total_cases"] == 5
    assert comparison["summary"]["total_cases"] == 5
    assert comparison["summary"]["regressed_cases"] == 1
    assert comparison["summary"]["improved_cases"] == 2
    assert comparison["summary"]["unchanged_cases"] == 1
    assert comparison["summary"]["incomparable_cases"] == 1

    regression = samples["regression"]
    assert regression["baseline"]["response"] == "old strong"
    assert regression["candidate"]["response"] == "new weak"
    baseline_diff = "".join(
        span["text"] for span in regression["diff"]
        if span["kind"] in {"equal", "removed"}
    )
    candidate_diff = "".join(
        span["text"] for span in regression["diff"]
        if span["kind"] in {"equal", "added"}
    )
    assert baseline_diff == "old strong"
    assert candidate_diff == "new weak"

    runtime_error = samples["runtime-error"]
    assert runtime_error["status"] == "改进"
    assert runtime_error["baseline"]["error"] == "provider error"
    assert runtime_error["baseline"]["score"] == 0
    assert runtime_error["baseline"]["failure_categories"] == ["运行错误"]
    assert runtime_error["candidate"]["score"] == 100
    assert runtime_error["score_delta"] == 100
    assert "provider error" not in runtime_error["baseline"]["failure_categories"]

    missing_checks = samples["missing-checks"]
    assert missing_checks["status"] == "不可比较"
    assert missing_checks["baseline"]["score"] == 0
    assert missing_checks["score_delta"] is None
    assert missing_checks["comparison_reason"] == "missing_scoring_basis"


def test_compare_samples_regressions_only_filters_json_samples_and_alias(
    tmp_path, monkeypatch, capsys,
):
    config = _write_saved_evaluations(tmp_path)

    _invoke_compare_samples(monkeypatch, config, "--filter", "regressions-only")

    comparison = json.loads(capsys.readouterr().out)
    assert comparison["total_cases"] == 5
    assert comparison["filtered_cases"] == 1
    assert [sample["case_id"] for sample in comparison["samples"]] == ["regression"]
    assert comparison["samples"][0]["status"] == "退化"
    assert comparison["summary"]["total_cases"] == 5


def test_compare_samples_reports_malformed_saved_json(tmp_path, monkeypatch, capsys):
    config = _write_saved_evaluations(tmp_path)
    malformed_path = config.parent / "results" / f"{BASELINE_ID}.json"
    malformed_path.write_text("{broken", encoding="utf-8")

    with pytest.raises(SystemExit) as error:
        _invoke_compare_samples(monkeypatch, config)

    assert error.value.code == 2
    message = capsys.readouterr().err
    assert "已保存的基线评测 JSON 格式错误" in message
    assert BASELINE_ID in message


def test_compare_samples_exports_filtered_markdown(tmp_path, monkeypatch, capsys):
    config = _write_saved_evaluations(tmp_path)
    output = tmp_path / "regressions.md"

    _invoke_compare_samples(
        monkeypatch, config,
        "--filter", "regressions-only", "--format", "markdown", "--output", str(output),
    )

    status = json.loads(capsys.readouterr().out)
    markdown = output.read_text(encoding="utf-8")
    assert status["sample_count"] == 1
    assert status["output"] == str(output)
    assert "基线" in markdown
    assert "候选" in markdown
    assert "regression" in markdown
    assert "退化" in markdown
    assert "improvement" not in markdown


def test_compare_samples_refuses_to_overwrite_a_saved_evaluation(
    tmp_path, monkeypatch, capsys,
):
    config = _write_saved_evaluations(tmp_path)
    saved_evaluation = config.parent / "results" / f"{BASELINE_ID}.json"
    original = saved_evaluation.read_text(encoding="utf-8")

    with pytest.raises(SystemExit) as error:
        _invoke_compare_samples(monkeypatch, config, "--output", str(saved_evaluation))

    assert error.value.code == 2
    assert "输出路径不能覆盖已保存评测" in capsys.readouterr().err
    assert saved_evaluation.read_text(encoding="utf-8") == original
