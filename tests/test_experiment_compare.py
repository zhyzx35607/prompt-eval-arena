import csv
from io import StringIO
import json
from pathlib import Path

import pytest

from prompt_eval_arena.experiment_compare import (
    build_comparison,
    export_csv,
    export_markdown,
    filter_comparison,
)


EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "regression_baselines"


def test_saved_experiments_align_by_id_and_export_current_changes():
    baseline, candidate = [
        json.loads((EXAMPLES / f"{name}.json").read_text(encoding="utf-8"))
        for name in ("base", "candidate")
    ]
    baseline["variants"][0]["rows"].reverse()
    candidate["variants"][0]["rows"].reverse()
    comparison = build_comparison(baseline, candidate)
    samples = {sample["case_id"]: sample for sample in comparison["samples"]}

    assert [sample["case_id"] for sample in comparison["samples"]] == [
        "invoice-number", "total-due", "currency",
    ]
    assert comparison["summary"]["matched_cases"] == 3
    assert comparison["summary"]["new_failures"] == 1
    assert samples["invoice-number"]["status"] == "退化"
    assert samples["invoice-number"]["score_delta"] == -100
    assert samples["total-due"]["score_delta"] == 100
    for filter_by in ("score", "failure_category", "answer"):
        filtered = filter_comparison(comparison, filter_by)
        assert {sample["case_id"] for sample in filtered["samples"]} == {"invoice-number", "total-due"}
        exported = list(csv.DictReader(StringIO(export_csv(comparison, filter_by))))
        assert {row["样本编号"] for row in exported} == {"invoice-number", "total-due"}
        assert next(row for row in exported if row["样本编号"] == "invoice-number")["候选回答"] == "Invoice number A-17"

    rated = build_comparison(
        baseline, candidate,
        candidate_ratings=[{
            "variant_name": "Release candidate", "case_id": "invoice-number",
            "check_index": 0, "human_passed": True,
        }],
    )
    rated_invoice = next(sample for sample in rated["samples"] if sample["case_id"] == "invoice-number")
    assert rated_invoice["candidate"]["score"] == 100
    assert rated_invoice["score_delta"] == 0
    assert not rated_invoice["new_failure"]


def test_chinese_character_highlight_and_dataset_boundary():
    def experiment(identifier, response):
        return {"id": identifier, "dataset_id": "invoice", "variants": [{"name": "提示词", "rows": [{
            "case_id": "total", "input": "提取金额", "response": response, "passed": False,
        }]}]}

    baseline, candidate = experiment("before", "金额为40元。"), experiment("after", "金额为42元。")
    sample = build_comparison(baseline, candidate)["samples"][0]
    assert "".join(span["text"] for span in sample["diff"] if span["kind"] == "removed") == "0"
    assert "".join(span["text"] for span in sample["diff"] if span["kind"] == "added") == "2"
    candidate["dataset_id"] = "other-invoices"
    with pytest.raises(ValueError, match="同一数据集"):
        build_comparison(baseline, candidate)


def test_scores_compare_only_when_scoring_bases_match():
    def experiment(identifier, response, passed, checks):
        case = {"id": "shared", "input": "question", "expected": "answer", "checks": checks}
        return {
            "id": identifier,
            "dataset_id": "dataset",
            "variants": [{"name": identifier, "rows": [{
                "case_id": "shared",
                "case": case,
                "input": case["input"],
                "response": response,
                "passed": passed,
                "checks": [{"passed": passed}],
            }]}],
        }

    definition = [{"type": "exact", "value": "answer"}]
    reordered_definition = [{"value": "answer", "type": "exact"}]
    same_basis = build_comparison(
        experiment("before", "wrong", False, definition),
        experiment("after", "answer", True, reordered_definition),
    )
    same_sample = same_basis["samples"][0]
    assert same_sample["status"] == "改进"
    assert same_sample["score_delta"] == 100
    assert same_sample["score_changed"]
    assert same_sample["comparison_reason"] == "matching_scoring_basis"
    assert same_sample["baseline"]["scoring_basis"] == definition
    assert same_sample["candidate"]["scoring_basis"] == reordered_definition
    assert same_basis["summary"]["incomparable_cases"] == 0
    assert same_basis["scoring_configuration"]["reason"] == "incomplete_score_configuration"

    different_basis = build_comparison(
        experiment("before", "wrong", False, definition),
        experiment("after", "answer", True, [{"type": "contains", "value": "answer"}]),
    )
    different_sample = different_basis["samples"][0]
    assert different_sample["status"] == "不可比较"
    assert different_sample["score_delta"] is None
    assert not different_sample["score_changed"]
    assert not different_sample["new_failure"]
    assert different_sample["comparison_reason"] == "scoring_basis_mismatch"
    assert different_sample["answer_changed"]
    assert different_basis["summary"]["incomparable_cases"] == 1
    assert different_basis["summary"]["improved_cases"] == 0
    assert different_basis["summary"]["regressed_cases"] == 0
    assert different_basis["summary"]["comparable_score_cases"] == 0
    assert different_basis["summary"]["shared_baseline_average_score"] is None
    assert different_basis["summary"]["shared_candidate_average_score"] is None
    assert different_basis["summary"]["average_score_delta"] is None
    assert different_basis["summary"]["average_score_delta_status"] == "no_comparable_scores"


def test_comparison_without_shared_samples_returns_unavailable_averages():
    def experiment(identifier, case_id):
        case = {"id": case_id, "input": case_id, "checks": [{"type": "exact", "value": case_id}]}
        return {"id": identifier, "dataset_id": "dataset", "variants": [{"name": identifier, "rows": [{
            "case_id": case_id,
            "case": case,
            "response": case_id,
            "passed": True,
            "checks": [{"passed": True}],
        }]}]}

    comparison = build_comparison(experiment("before", "old-only"), experiment("after", "new-only"))

    assert comparison["comparison_status"] == "no_shared_samples"
    assert comparison["message"]
    assert comparison["summary"]["matched_cases"] == 0
    assert comparison["summary"]["shared_cases"] == 0
    assert comparison["summary"]["added_cases"] == 1
    assert comparison["summary"]["removed_cases"] == 1
    assert comparison["summary"]["comparable_score_cases"] == 0
    assert comparison["summary"]["shared_baseline_average_score"] is None
    assert comparison["summary"]["shared_candidate_average_score"] is None
    assert comparison["summary"]["average_score_delta"] is None
    assert comparison["summary"]["average_score_delta_status"] == "no_comparable_scores"
    assert all(sample["score_delta"] is None for sample in comparison["samples"])


def test_summary_averages_only_scores_with_matching_per_case_basis():
    matching_basis = [{"type": "exact", "value": "expected"}]
    mismatched_basis = [{"type": "contains", "value": "expected"}]

    def row(case_id, basis, checks):
        return {
            "case_id": case_id,
            "case": {"id": case_id, "input": case_id, "checks": basis},
            "response": case_id,
            "passed": all(check["passed"] for check in checks),
            "checks": checks,
        }

    baseline = {"id": "before", "variants": [{"name": "before", "rows": [
        row("first", matching_basis, [{"passed": True}]),
        row("second", matching_basis, [{"passed": False}]),
        row("different-basis", matching_basis, [{"passed": False}]),
    ]}]}
    candidate = {"id": "after", "variants": [{"name": "after", "rows": [
        row("first", matching_basis, [{"passed": True}]),
        row("second", matching_basis, [{"passed": True}]),
        row("different-basis", mismatched_basis, [{"passed": True}]),
    ]}]}

    summary = build_comparison(baseline, candidate)["summary"]

    assert summary["comparable_score_cases"] == 2
    assert summary["shared_baseline_average_score"] == 50.0
    assert summary["shared_candidate_average_score"] == 100.0
    assert summary["average_score_delta"] == 50.0
    assert summary["average_score_delta_status"] == "available"


def test_run_scores_average_all_rows_and_apply_human_ratings():
    matching_basis = [
        {"type": "exact", "value": "first"},
        {"type": "exact", "value": "second"},
    ]
    mismatched_basis = [{"type": "contains", "value": "expected"}]

    def row(case_id, basis, checks):
        return {
            "case_id": case_id,
            "case": {"id": case_id, "input": case_id, "checks": basis},
            "response": case_id,
            "passed": all(check["passed"] for check in checks),
            "checks": checks,
        }

    baseline = {"id": "before", "variants": [{"name": "before", "rows": [
        row("shared", matching_basis, [{"passed": True}, {"passed": False}]),
        row("different-basis", matching_basis, [{"passed": False}]),
        row("baseline-only", matching_basis, [{"passed": True}]),
    ]}]}
    candidate = {"id": "after", "variants": [{"name": "after", "rows": [
        row("shared", matching_basis, [{"passed": True}, {"passed": True}]),
        row("different-basis", mismatched_basis, [{"passed": True}]),
        row("candidate-only", matching_basis, [{"passed": False}]),
    ]}]}

    comparison = build_comparison(baseline, candidate)
    summary = comparison["summary"]

    assert summary["shared_baseline_average_score"] == 50.0
    assert summary["shared_candidate_average_score"] == 100.0
    assert summary["average_score_delta"] == 50.0
    assert summary["baseline_run_score"] == 50.0
    assert summary["candidate_run_score"] == 66.7
    assert summary["run_score_delta"] == 16.7
    assert summary["run_score_status"] == "available"
    assert summary["run_score_message"]

    rated = build_comparison(
        baseline,
        candidate,
        baseline_ratings=[{
            "variant_name": "before", "case_id": "shared",
            "check_index": 1, "human_passed": True,
        }],
    )
    rated_summary = rated["summary"]
    assert rated_summary["baseline_run_score"] == 66.7
    assert rated_summary["candidate_run_score"] == 66.7
    assert rated_summary["run_score_delta"] == 0.0


@pytest.mark.parametrize(
    ("rerun_sides", "expected_message"),
    [
        (("baseline",), "基线评测是独立重跑的样本子集。"),
        (("candidate",), "候选评测是独立重跑的样本子集。"),
        (("baseline", "candidate"), "基线评测与候选评测都是独立重跑的样本子集。"),
    ],
)
def test_available_run_score_message_identifies_rerun_subsets_in_markdown(
    rerun_sides, expected_message,
):
    baseline, candidate = [
        json.loads((EXAMPLES / f"{name}.json").read_text(encoding="utf-8"))
        for name in ("base", "candidate")
    ]
    for side, evaluation in (("baseline", baseline), ("candidate", candidate)):
        if side in rerun_sides:
            evaluation["rerun_source"] = {
                "evaluation_id": "source-evaluation",
                "case_ids": ["invoice-number"],
            }

    comparison = build_comparison(baseline, candidate)
    summary = comparison["summary"]
    markdown = export_markdown(comparison)
    run_score_line = next(line for line in markdown.splitlines() if "全量运行总分" in line)

    assert summary["run_score_status"] == "available"
    assert expected_message in summary["run_score_message"]
    assert summary["run_score_message"] in run_score_line


def test_empty_runs_have_unavailable_run_scores():
    def experiment(identifier):
        return {"id": identifier, "variants": [{"name": identifier, "rows": []}]}

    summary = build_comparison(experiment("before"), experiment("after"))["summary"]

    assert summary["baseline_run_score"] is None
    assert summary["candidate_run_score"] is None
    assert summary["run_score_delta"] is None
    assert summary["run_score_status"] != "available"
    assert summary["run_score_message"]


@pytest.mark.parametrize(
    ("configuration_key", "baseline_value", "candidate_value", "reason"),
    [
        ("score_metric", "accuracy", "f1", "score_metric_mismatch"),
        ("score_scale", "0-1", "0-100", "score_scale_mismatch"),
    ],
)
def test_explicit_scoring_configuration_conflicts_make_scores_incomparable(
    configuration_key, baseline_value, candidate_value, reason,
):
    basis = [{"type": "exact", "value": "expected"}]

    def experiment(identifier, value, passed):
        row = {
            "case_id": "shared",
            "case": {"id": "shared", "input": "question", "checks": basis},
            "response": identifier,
            "passed": passed,
            "checks": [{"passed": passed}],
        }
        return {
            "id": identifier,
            configuration_key: value,
            "variants": [{"name": identifier, "rows": [row]}],
        }

    comparison = build_comparison(
        experiment("before", baseline_value, False),
        experiment("after", candidate_value, True),
    )
    sample = comparison["samples"][0]

    assert comparison["scoring_configuration"]["comparable"] is False
    assert comparison["scoring_configuration"]["reason"] == reason
    assert sample["status"] == "不可比较"
    assert sample["comparison_reason"] == reason
    assert sample["score_delta"] is None
    assert comparison["summary"]["average_score_delta"] is None
    assert comparison["summary"]["run_score_delta"] is None
    assert comparison["summary"]["run_score_status"] == "incomparable_scoring_configuration"
    assert comparison["summary"]["still_passing_cases"] == 0
    assert comparison["summary"]["still_failing_cases"] == 0
    report = export_markdown(comparison)
    assert "两次评测的全局评分规则不同，总分变化不可比较。" in report
    reason_message = (
        "两侧全局评分指标不同" if reason == "score_metric_mismatch" else "两侧全局评分尺度不同"
    )
    assert f"| shared | question | question | before | after | {reason_message} |" in report


@pytest.mark.parametrize("missing_side", ["baseline", "candidate", "both"])
def test_missing_scoring_basis_makes_matched_scores_incomparable(missing_side):
    def experiment(identifier, passed, include_basis):
        case = {"id": "shared", "input": "question", "expected": "answer"}
        if include_basis:
            case["checks"] = [{"type": "exact", "value": "answer"}]
        return {"id": identifier, "variants": [{"name": identifier, "rows": [{
            "case_id": "shared", "case": case, "response": identifier,
            "passed": passed, "checks": [{"passed": passed}],
        }]}]}

    baseline_has_basis = missing_side == "candidate"
    candidate_has_basis = missing_side == "baseline"
    comparison = build_comparison(
        experiment("before", True, baseline_has_basis),
        experiment("after", False, candidate_has_basis),
    )
    sample = comparison["samples"][0]
    assert sample["status"] == "不可比较"
    assert sample["comparison_reason"] == "missing_scoring_basis"
    expected_basis = [{"type": "exact", "value": "answer"}]
    assert sample["baseline"]["scoring_basis"] == (expected_basis if baseline_has_basis else None)
    assert sample["candidate"]["scoring_basis"] == (expected_basis if candidate_has_basis else None)
    assert sample["score_delta"] is None
    assert not sample["score_changed"]
    assert not sample["new_failure"]
    assert sample["answer_changed"]
    assert comparison["summary"]["incomparable_cases"] == 1


def test_added_and_removed_cases_keep_presence_statuses_without_score_comparison():
    def row(case_id, passed, checks):
        case = {"id": case_id, "input": case_id, "checks": checks}
        return {
            "case_id": case_id,
            "case": case,
            "response": case_id,
            "passed": passed,
            "checks": [{"passed": passed}],
        }

    baseline = {"id": "before", "variants": [{"name": "before", "rows": [
        row("shared", True, [{"type": "exact", "value": "shared"}]),
        row("removed", True, []),
    ]}]}
    candidate = {"id": "after", "variants": [{"name": "after", "rows": [
        row("shared", True, [{"type": "exact", "value": "shared"}]),
        row("added", False, []),
    ]}]}

    comparison = build_comparison(baseline, candidate)
    samples = {sample["case_id"]: sample for sample in comparison["samples"]}
    assert samples["added"]["status"] == "新增样本"
    assert samples["added"]["new_failure"]
    assert samples["added"]["score_delta"] is None
    assert samples["removed"]["status"] == "移除样本"
    assert samples["removed"]["score_delta"] is None
    assert comparison["summary"]["added_cases"] == 1
    assert comparison["summary"]["removed_cases"] == 1
    assert comparison["summary"]["incomparable_cases"] == 0
    assert [sample["case_id"] for sample in comparison["samples"]] == ["added", "shared", "removed"]


def test_comparison_pairs_rows_by_case_id_and_preserves_responses_in_exports():
    basis = [{"type": "exact", "value": "expected"}]

    def row(case_id, response, passed):
        return {
            "case_id": case_id,
            "case": {"id": case_id, "input": f"input {case_id}", "checks": basis},
            "response": response,
            "passed": passed,
            "checks": [{"passed": passed}],
        }

    baseline = {"id": "before", "variants": [{"name": "before", "rows": [
        row("alpha", "baseline alpha", True),
        row("beta", "baseline beta", False),
    ]}]}
    candidate = {"id": "after", "variants": [{"name": "after", "rows": [
        row("beta", "candidate beta", True),
        row("alpha", "candidate alpha", False),
    ]}]}

    comparison = build_comparison(baseline, candidate)
    samples = {sample["case_id"]: sample for sample in comparison["samples"]}

    assert samples["alpha"]["baseline"]["response"] == "baseline alpha"
    assert samples["alpha"]["candidate"]["response"] == "candidate alpha"
    assert samples["alpha"]["pass_transition"] == "通过转失败"
    assert samples["beta"]["baseline"]["response"] == "baseline beta"
    assert samples["beta"]["candidate"]["response"] == "candidate beta"
    assert samples["beta"]["pass_transition"] == "失败转通过"

    csv_rows = list(csv.DictReader(StringIO(export_csv(comparison))))
    csv_by_id = {row["样本编号"]: row for row in csv_rows}
    assert csv_by_id["alpha"]["基线回答"] == "baseline alpha"
    assert csv_by_id["alpha"]["候选回答"] == "candidate alpha"
    assert csv_by_id["beta"]["基线回答"] == "baseline beta"
    assert csv_by_id["beta"]["候选回答"] == "candidate beta"
    markdown = export_markdown(comparison)
    assert "| alpha | input alpha | input alpha | baseline alpha | candidate alpha |" in markdown
    assert "| beta | input beta | input beta | baseline beta | candidate beta |" in markdown


def test_comparison_keeps_invalid_and_duplicate_case_ids_unmatched():
    basis = [{"type": "exact", "value": "expected"}]

    def row(case_id, response, passed):
        return {
            "case_id": case_id,
            "case": {"id": case_id, "input": f"input {case_id}", "checks": basis},
            "response": response,
            "passed": passed,
            "checks": [{"passed": passed}],
        }

    baseline_rows = [
        row("shared", "baseline shared", True),
        row("removed", "baseline removed", True),
        {"input": "missing id"},
        {"case_id": ""},
        {"case_id": None},
        {"case_id": 7},
        row("duplicate", "first duplicate", True),
        row("duplicate", "second duplicate", False),
    ]
    candidate_rows = [
        row("shared", "candidate shared", False),
        row("added", "candidate added", True),
        row("duplicate", "candidate duplicate", True),
        {"input": "candidate missing id"},
    ]

    def experiment(identifier, rows):
        return {"id": identifier, "variants": [{"name": identifier, "rows": rows}]}

    comparison = build_comparison(
        experiment("before", baseline_rows),
        experiment("after", candidate_rows),
    )

    samples = {sample["case_id"]: sample for sample in comparison["samples"]}
    assert set(samples) == {"shared", "added", "removed"}
    assert samples["shared"]["baseline"]["response"] == "baseline shared"
    assert samples["shared"]["candidate"]["response"] == "candidate shared"
    assert samples["shared"]["pass_transition"] == "通过转失败"
    assert samples["added"]["status"] == "新增样本"
    assert samples["removed"]["status"] == "移除样本"
    assert comparison["summary"]["shared_cases"] == 1
    assert comparison["summary"]["added_cases"] == 1
    assert comparison["summary"]["removed_cases"] == 1
    assert comparison["summary"]["total_cases"] == 3

    assert [
        (record["side"], record["row_index"], record["case_id"], record["reason"])
        for record in comparison["unmatched_records"]
    ] == [
        ("baseline", 2, None, "missing_case_id"),
        ("baseline", 3, "", "missing_case_id"),
        ("baseline", 4, None, "missing_case_id"),
        ("baseline", 5, 7, "invalid_case_id"),
        ("baseline", 6, "duplicate", "duplicate_case_id"),
        ("baseline", 7, "duplicate", "duplicate_case_id"),
        ("candidate", 2, "duplicate", "duplicate_case_id"),
        ("candidate", 3, None, "missing_case_id"),
    ]


def test_comparison_distinguishes_pass_fail_transitions_from_execution_errors():
    basis = [{"type": "exact", "value": "expected"}]

    def row(case_id, passed=None, error=None):
        row_result = {
            "case_id": case_id,
            "case": {"id": case_id, "input": f"input {case_id}", "checks": basis},
            "response": f"partial response {case_id}" if error else f"response {case_id}",
            "passed": passed is True,
            "checks": [{"passed": passed is True}],
        }
        if error:
            row_result["error"] = error
        return row_result

    baseline = {"id": "before", "variants": [{"name": "before", "rows": [
        row("regression", True),
        row("recovery", False),
        row("error-cleared", error="baseline execution failed"),
        row("error-added", True),
    ]}]}
    candidate = {"id": "after", "variants": [{"name": "after", "rows": [
        row("regression", False),
        row("recovery", True),
        row("error-cleared", True),
        row("error-added", error="candidate execution failed"),
    ]}]}

    comparison = build_comparison(baseline, candidate)
    samples = {sample["case_id"]: sample for sample in comparison["samples"]}

    assert samples["regression"]["status"] == "退化"
    assert samples["regression"]["pass_transition"] == "通过转失败"
    assert samples["regression"]["new_failure"]
    assert samples["recovery"]["status"] == "改进"
    assert samples["recovery"]["pass_transition"] == "失败转通过"
    assert not samples["recovery"]["new_failure"]
    for case_id in ("error-cleared", "error-added"):
        sample = samples[case_id]
        assert sample["status"] == "不可比较"
        assert sample["pass_transition"] == "不可比较"
        assert sample["comparison_reason"] == "execution_error"
        assert not sample["new_failure"]
    assert samples["error-cleared"]["baseline"]["error"] == "baseline execution failed"
    assert samples["error-added"]["candidate"]["error"] == "candidate execution failed"
    assert comparison["summary"]["pass_to_fail_cases"] == 1
    assert comparison["summary"]["fail_to_pass_cases"] == 1
    assert comparison["summary"]["incomparable_cases"] == 2
    assert comparison["summary"]["new_failures"] == 1


def test_markdown_export_summarizes_presence_scores_and_applies_filter():
    basis = [{"type": "exact", "value": "expected"}]

    def row(case_id, passed):
        return {
            "case_id": case_id,
            "case": {"id": case_id, "input": case_id, "checks": basis},
            "response": case_id,
            "passed": passed,
            "checks": [{"passed": passed}],
        }

    baseline = {"id": "before", "variants": [{"name": "基线版", "rows": [
        row("shared", False), row("missing", True),
    ]}]}
    candidate = {"id": "after", "variants": [{"name": "候选版", "rows": [
        row("shared", True), row("added", False),
    ]}]}
    comparison = build_comparison(baseline, candidate)

    report = export_markdown(comparison)
    assert "共同 1 个、候选新增 1 个、候选缺失 1 个" in report
    assert "基线均分 0，候选均分 100，平均变化 +100" in report
    assert "| shared |  | 共同样本 | 改进 | 0 | 100 | +100 | 失败 | 通过 |" in report
    assert "| added |  | 候选新增 | 新增样本 | — | 0 | — | — | 失败 |" in report
    assert "| missing |  | 候选缺失 | 移除样本 | 100 | — | — | 通过 | — |" in report

    score_report = export_markdown(comparison, "score")
    assert "明细筛选：评分变化，列出 1 / 3 个样本" in score_report
    assert "| shared |  | 共同样本 | 改进 | 0 | 100 | +100 | 失败 | 通过 |" in score_report
    assert "| added |" not in score_report
    with pytest.raises(ValueError, match="筛选类型"):
        export_markdown(comparison, "unknown")


def test_markdown_export_includes_ids_context_missing_sides_and_stable_outcomes():
    basis = [{"type": "exact", "value": "expected"}]

    def row(case_id, passed, input_text, response):
        return {
            "case_id": case_id,
            "case": {"id": case_id, "input": input_text, "checks": basis},
            "response": response,
            "passed": passed,
            "checks": [{"passed": passed}],
        }

    baseline = {
        "id": "eval-before",
        "dataset_id": "dataset",
        "variants": [{"name": "before", "rows": [
            row("steady-pass", True, "old passing input", "old passing answer"),
            row("steady-fail", False, "old failing input", "old failing answer"),
            row("baseline-only", True, "baseline-only input", "baseline-only answer"),
        ]}],
    }
    candidate = {
        "id": "eval-after",
        "dataset_id": "dataset",
        "variants": [{"name": "after", "rows": [
            row("steady-pass", True, "new passing input", "new passing answer"),
            row("steady-fail", False, "new failing input", "new failing answer"),
            row("candidate-only", False, "candidate-only input", "candidate-only answer"),
        ]}],
    }

    comparison = build_comparison(baseline, candidate)
    report = export_markdown(comparison)

    assert comparison["summary"]["still_passing_cases"] == 1
    assert comparison["summary"]["still_failing_cases"] == 1
    assert "基线评测 ID：eval-before" in report
    assert "候选评测 ID：eval-after" in report
    assert "保持通过 1 个、保持失败 1 个" in report
    assert "| steady-pass | old passing input | new passing input | old passing answer | new passing answer | 评分可比较 |" in report
    assert "| baseline-only | baseline-only input | —（未运行） | baseline-only answer | —（未运行） | 候选未运行该样本 |" in report
    assert "| candidate-only | —（未运行） | candidate-only input | —（未运行） | candidate-only answer | 基线未运行该样本 |" in report


def test_comparison_tag_filter_uses_case_snapshot_then_row_fallback():
    def experiment(identifier, case_tags, row_tags):
        rows = []
        for case_id in ("case-snapshot", "row-fallback"):
            case = {"id": case_id}
            if case_id in case_tags:
                case["tags"] = case_tags[case_id]
            rows.append({
                "case_id": case_id,
                "case": case,
                "tags": row_tags[case_id],
                "response": "same",
                "passed": True,
                "checks": [],
            })
        return {"id": identifier, "variants": [{"name": identifier, "rows": rows}]}

    baseline = experiment(
        "before",
        {"case-snapshot": ["case-tag", "shared"]},
        {"case-snapshot": ["ignored-row-tag"], "row-fallback": ["fallback-tag", "fallback-tag"]},
    )
    candidate = experiment(
        "after",
        {"case-snapshot": ["candidate-tag", "shared"]},
        {"case-snapshot": ["ignored-candidate-tag"], "row-fallback": ["fallback-tag"]},
    )

    comparison = build_comparison(baseline, candidate)
    samples = {sample["case_id"]: sample for sample in comparison["samples"]}
    assert samples["case-snapshot"]["tags"] == ["case-tag", "shared", "candidate-tag"]
    assert samples["row-fallback"]["tags"] == ["fallback-tag"]
    assert {sample["case_id"] for sample in filter_comparison(
        comparison, tags=["fallback-tag"],
    )["samples"]} == {"row-fallback"}

    with pytest.raises(ValueError, match="tags must not be blank"):
        filter_comparison(comparison, tags=[""])
    with pytest.raises(ValueError, match="tag_match"):
        filter_comparison(comparison, tags=["case-tag"], tag_match="exact")


def test_comparison_orders_regressions_first_and_case_ids_stably():
    matching_basis = [{"type": "exact", "value": "expected"}]

    def row(case_id, passed, basis=matching_basis):
        case = {"id": case_id, "input": f"问题 {case_id}"}
        if basis is not None:
            case["checks"] = basis
        return {
            "case_id": case_id,
            "case": case,
            "response": f"回答 {case_id}",
            "passed": passed,
            "checks": [{"passed": passed}],
        }

    baseline_rows = [
        row("regression-z", True),
        row("regression-a", True),
        row("improvement", False),
        row("unchanged", True),
        row("mismatch", True, matching_basis),
        row("missing", True, None),
        row("removed", True),
    ]
    candidate_rows = [
        row("regression-z", False),
        row("regression-a", False),
        row("improvement", True),
        row("unchanged", True),
        row("mismatch", True, [{"type": "contains", "value": "expected"}]),
        row("missing", False, None),
        row("added-failure", False),
    ]

    def experiment(identifier, rows):
        return {"id": identifier, "variants": [{"name": identifier, "rows": rows}]}

    expected_order = [
        "regression-a", "regression-z", "added-failure", "improvement", "unchanged",
        "mismatch", "missing", "removed",
    ]
    forward = build_comparison(experiment("before", baseline_rows), experiment("after", candidate_rows))
    reversed_rows = build_comparison(
        experiment("before", list(reversed(baseline_rows))),
        experiment("after", list(reversed(candidate_rows))),
    )

    assert [sample["case_id"] for sample in forward["samples"]] == expected_order
    assert [sample["case_id"] for sample in reversed_rows["samples"]] == expected_order
    assert [sample["status"] for sample in forward["samples"]] == [
        "退化", "退化", "新增样本", "改进", "无变化", "不可比较", "不可比较", "移除样本",
    ]
