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


def _invoke_compare_runs(monkeypatch, config, *options):
    monkeypatch.chdir(config.parent)
    monkeypatch.setattr(sys, "argv", [
        "prompt-arena", "evaluation", "compare-runs",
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
    assert comparison["summary"]["improved_cases"] == 1
    assert comparison["summary"]["unchanged_cases"] == 1
    assert comparison["summary"]["incomparable_cases"] == 2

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
    assert runtime_error["status"] == "不可比较"
    assert runtime_error["baseline"]["error"] == "provider error"
    assert runtime_error["baseline"]["score"] == 0
    assert runtime_error["baseline"]["failure_categories"] == ["运行错误"]
    assert runtime_error["candidate"]["score"] == 100
    assert runtime_error["score_delta"] is None
    assert runtime_error["comparison_reason"] == "execution_error"
    assert runtime_error["comparability_reason"] == "至少一侧请求执行出错"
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


def test_compare_runs_alias_outputs_all_questions_answers_scores_and_counts(
    tmp_path, monkeypatch, capsys,
):
    config = _write_saved_evaluations(tmp_path)

    _invoke_compare_runs(monkeypatch, config)

    comparison = json.loads(capsys.readouterr().out)
    assert comparison["filter"] == "all"
    assert comparison["filtered_cases"] == 5
    assert comparison["total_cases"] == 5
    assert comparison["summary"]["regressed_cases"] == 1
    regression = next(sample for sample in comparison["samples"] if sample["case_id"] == "regression")
    assert regression["baseline"]["input"] == "question regression"
    assert regression["baseline"]["response"] == "old strong"
    assert regression["baseline"]["score"] == 100
    assert regression["candidate"]["response"] == "new weak"
    assert regression["candidate"]["score"] == 50
    assert regression["score_delta"] == -50


def test_compare_runs_alias_filters_regressions_only(tmp_path, monkeypatch, capsys):
    config = _write_saved_evaluations(tmp_path)

    _invoke_compare_runs(monkeypatch, config, "--filter", "regressions-only")

    comparison = json.loads(capsys.readouterr().out)
    assert comparison["filter"] == "regressions-only"
    assert comparison["total_cases"] == 5
    assert comparison["filtered_cases"] == 1
    assert [sample["case_id"] for sample in comparison["samples"]] == ["regression"]
    assert comparison["summary"]["regressed_cases"] == 1


def test_compare_runs_alias_help_is_in_chinese(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["prompt-arena", "evaluation", "--help"])

    with pytest.raises(SystemExit) as error:
        cli.main()

    assert error.value.code == 0
    evaluation_help = "".join(capsys.readouterr().out.split())
    assert "compare-samples(compare-runs)" in evaluation_help
    assert "逐样本对比两次已保存评测的评分，不重新运行模型" in evaluation_help

    monkeypatch.setattr(sys, "argv", [
        "prompt-arena", "evaluation", "compare-runs", "--help",
    ])

    with pytest.raises(SystemExit) as error:
        cli.main()

    assert error.value.code == 0
    help_text = "".join(capsys.readouterr().out.split())
    assert "仅含可比较且评分下降的退步样本" in help_text
    assert "--filter{all,regressions-only}" in help_text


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


@pytest.mark.parametrize("report_format", ["json", "markdown"])
@pytest.mark.parametrize("filter_by, sample_count", [("all", 5), ("regressions-only", 1)])
def test_compare_samples_exports_reports_with_chinese_summary(
    tmp_path, monkeypatch, capsys, report_format, filter_by, sample_count,
):
    config = _write_saved_evaluations(tmp_path)
    suffix = "md" if report_format == "markdown" else "json"
    output = tmp_path / "reports" / f"{filter_by}.{suffix}"

    _invoke_compare_samples(
        monkeypatch, config,
        "--filter", filter_by, "--format", report_format, "--output", str(output),
    )

    summary = capsys.readouterr().out
    filter_label = "仅退步样本" if filter_by == "regressions-only" else "全部样本"
    format_label = "Markdown" if report_format == "markdown" else "JSON"
    assert summary.startswith("逐样本对比摘要\n")
    assert f"基线评测 ID：{BASELINE_ID}" in summary
    assert f"候选评测 ID：{CANDIDATE_ID}" in summary
    assert "样本总数：5" in summary
    assert "评分趋势：改进 1、退步 1、持平 1" in summary
    assert "通过状态：通过转失败 1、失败转通过 1、保持通过 0、保持失败 1" in summary
    assert "其他样本：不可比较 2、仅基线 0、仅候选 0" in summary
    assert f"明细筛选：{filter_label}（{sample_count} 条）" in summary
    assert f"报告格式：{format_label}" in summary
    assert f"报告路径：{output}" in summary
    assert "old strong" not in summary

    content = output.read_text(encoding="utf-8")
    if report_format == "json":
        comparison = json.loads(content)
        assert comparison["filter"] == filter_by
        assert comparison["filtered_cases"] == sample_count
        assert len(comparison["samples"]) == sample_count
        assert comparison["cases"] == comparison["samples"]
        assert comparison["summary"]["total_cases"] == 5
        assert comparison["summary"]["incomparable_cases"] == 2
        assert comparison["samples"][0]["case_id"] == "regression"
        assert comparison["samples"][0]["status"] == "退化"
    else:
        assert "基线" in content
        assert "候选" in content
        assert "regression" in content
        assert "退化" in content
        assert ("improvement" in content) == (filter_by == "all")


def test_compare_samples_summary_includes_single_sided_and_still_passing_cases(
    tmp_path, monkeypatch, capsys,
):
    config = _write_saved_evaluations(tmp_path)
    for evaluation_id, case_id in (
        (BASELINE_ID, "baseline-only"), (CANDIDATE_ID, "candidate-only"),
    ):
        saved_evaluation = config.parent / "results" / f"{evaluation_id}.json"
        evaluation = json.loads(saved_evaluation.read_text(encoding="utf-8"))
        evaluation["variants"][0]["rows"].extend([
            _row(case_id, [{"passed": True}], "single-sided answer"),
            _row("still-passing", [{"passed": True}], "same passing answer"),
        ])
        saved_evaluation.write_text(json.dumps(evaluation), encoding="utf-8")

    _invoke_compare_samples(monkeypatch, config, "--output", "comparison.json")

    summary = capsys.readouterr().out
    assert "样本总数：8" in summary
    assert "评分趋势：改进 1、退步 1、持平 2" in summary
    assert "通过状态：通过转失败 1、失败转通过 1、保持通过 1、保持失败 1" in summary
    assert "其他样本：不可比较 2、仅基线 1、仅候选 1" in summary
    assert f"报告路径：{tmp_path / 'comparison.json'}" in summary


def test_compare_samples_prints_markdown_without_output(tmp_path, monkeypatch, capsys):
    config = _write_saved_evaluations(tmp_path)

    _invoke_compare_samples(monkeypatch, config, "--format", "markdown")

    markdown = capsys.readouterr().out
    assert markdown.startswith("# 实验对比报告\n")
    assert "regression" in markdown
    assert "improvement" in markdown
    assert "逐样本对比摘要" not in markdown


def test_compare_samples_help_describes_report_output_in_chinese(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", [
        "prompt-arena", "evaluation", "compare-samples", "--help",
    ])

    with pytest.raises(SystemExit) as error:
        cli.main()

    assert error.value.code == 0
    help_text = "".join(capsys.readouterr().out.split())
    assert "仅含可比较且评分下降的退步样本" in help_text
    assert "报告格式：json或markdown（默认：json）" in help_text
    assert "指定后终端显示中文摘要，未指定时输出完整报告" in help_text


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
