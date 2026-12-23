"""Verify the saved-run comparison CLI against checked-in and edge-case fixtures."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parents[1]
FIXTURE_DIR = ROOT / "examples/run_comparison"
CONFIG_PATH = FIXTURE_DIR / "prompt-arena.yaml"
BASELINE_ID = "10000000-0000-4000-8000-000000000001"
CANDIDATE_ID = "10000000-0000-4000-8000-000000000002"
INPUT_PATHS = (
    CONFIG_PATH,
    FIXTURE_DIR / f"{BASELINE_ID}.json",
    FIXTURE_DIR / f"{CANDIDATE_ID}.json",
)
EXPECTED_STATUSES = {
    "regressed-answer": "退化",
    "improved-answer": "改进",
    "changed-input": "无变化",
    "unchanged-pass": "无变化",
    "persistent-failure": "无变化",
    "error-then-recovery": "不可比较",
    "mismatched-scoring-basis": "不可比较",
    "missing-scoring-basis": "不可比较",
    "baseline-only": "移除样本",
    "candidate-only": "新增样本",
}
SCORING_BASIS = [{"type": "contains", "value": "expected"}]


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _environment_without_model_keys() -> dict[str, str]:
    environment = os.environ.copy()
    for name in list(environment):
        if "API_KEY" in name.upper():
            environment.pop(name)
    return environment


def _run_comparison(
    config_path: Path,
    baseline_id: str,
    candidate_id: str,
    timeout: int,
    *,
    filter_by: str = "all",
) -> dict:
    command = [
        "prompt-arena",
        "evaluation",
        "compare-runs",
        "--config",
        str(config_path),
        "--baseline-id",
        baseline_id,
        "--candidate-id",
        candidate_id,
        "--baseline-variant",
        "Baseline",
        "--candidate-variant",
        "Candidate",
    ]
    if filter_by != "all":
        command.extend(("--filter", filter_by))

    try:
        completed = subprocess.run(
            command,
            cwd=ROOT,
            env=_environment_without_model_keys(),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        raise RuntimeError(
            f"prompt-arena evaluation compare-runs 超过 {timeout} 秒：{error.cmd!r}"
        ) from error
    except OSError as error:
        raise RuntimeError(
            "无法启动已安装的 prompt-arena CLI；请先安装当前项目。"
        ) from error

    if completed.returncode:
        raise RuntimeError(
            f"评测对比 CLI 失败（退出码 {completed.returncode}）：\n"
            f"{completed.stdout}\n{completed.stderr}"
        )
    try:
        comparison = json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError(
            f"CLI 未返回有效 JSON：\n{completed.stdout}\n{completed.stderr}"
        ) from error
    if not isinstance(comparison, dict):
        raise AssertionError(f"CLI JSON 根节点应为对象：{comparison!r}")
    return comparison


def _assert_fixture_comparison(comparison: dict) -> dict:
    if comparison.get("comparison_status") != "ready":
        raise AssertionError(
            f"comparison_status 异常：{comparison.get('comparison_status')!r}"
        )
    if comparison.get("filter") != "all" or comparison.get("filtered_cases") != 10:
        raise AssertionError("全量比较必须返回 10 个样本")

    expected_summary = {
        "total_cases": 10,
        "matched_cases": 8,
        "added_cases": 1,
        "removed_cases": 1,
        "improved_cases": 1,
        "regressed_cases": 1,
        "unchanged_cases": 3,
        "still_failing_cases": 1,
        "run_score_delta": 4.2,
        "average_score_delta": 0.0,
    }
    summary = comparison.get("summary")
    if not isinstance(summary, dict):
        raise AssertionError(f"CLI 缺少 summary：{summary!r}")
    for key, expected in expected_summary.items():
        if summary.get(key) != expected:
            raise AssertionError(
                f"summary.{key} 应为 {expected}，实际为 {summary.get(key)!r}"
            )

    samples = comparison.get("samples")
    if not isinstance(samples, list):
        raise AssertionError(f"CLI 缺少 samples：{samples!r}")
    actual_statuses = {
        sample.get("case_id"): sample.get("status") for sample in samples
    }
    if actual_statuses != EXPECTED_STATUSES:
        raise AssertionError(f"样本状态异常：{actual_statuses!r}")
    samples_by_id = {sample["case_id"]: sample for sample in samples}
    expected_details = {
        "improved-answer": {"score_delta": 100.0, "sample_presence": "两侧均运行"},
        "regressed-answer": {"score_delta": -100.0, "sample_presence": "两侧均运行"},
        "persistent-failure": {"score_delta": 0.0, "pass_transition": "保持失败"},
        "baseline-only": {"score_delta": None, "sample_presence": "候选缺失"},
        "candidate-only": {"score_delta": None, "sample_presence": "基线缺失"},
    }
    for case_id, expected in expected_details.items():
        actual = {key: samples_by_id[case_id].get(key) for key in expected}
        if actual != expected:
            raise AssertionError(
                f"样本 {case_id} 详情应为 {expected!r}，实际为 {actual!r}"
            )
    if samples_by_id["persistent-failure"]["baseline"].get("passed") is not False:
        raise AssertionError("共同失败项的基线侧必须未通过")
    if samples_by_id["persistent-failure"]["candidate"].get("passed") is not False:
        raise AssertionError("共同失败项的候选侧必须未通过")
    if samples_by_id["baseline-only"].get("candidate") is not None:
        raise AssertionError("基线独有样本不应有候选侧记录")
    if samples_by_id["candidate-only"].get("baseline") is not None:
        raise AssertionError("候选独有样本不应有基线侧记录")
    if samples_by_id["changed-input"].get("input_changed") is not True:
        raise AssertionError("输入改变样例必须标记 input_changed")
    expected_reasons = {
        "error-then-recovery": "execution_error",
        "mismatched-scoring-basis": "scoring_basis_mismatch",
        "missing-scoring-basis": "missing_scoring_basis",
    }
    for case_id, reason in expected_reasons.items():
        if samples_by_id[case_id].get("comparison_reason") != reason:
            raise AssertionError(
                f"{case_id} 的 comparison_reason 应为 {reason!r}，"
                f"实际为 {samples_by_id[case_id].get('comparison_reason')!r}"
            )
    if comparison.get("unmatched_records") != []:
        raise AssertionError(
            f"示例不应包含无法识别的原始记录：{comparison.get('unmatched_records')!r}"
        )
    return summary


def _assert_regression_filter(comparison: dict) -> None:
    if comparison.get("filter") != "regressions-only":
        raise AssertionError(f"筛选类型异常：{comparison.get('filter')!r}")
    if comparison.get("total_cases") != 10 or comparison.get("filtered_cases") != 1:
        raise AssertionError("仅退步筛选应保留全量总数并输出 1 个样本")
    samples = comparison.get("samples")
    cases = comparison.get("cases")
    if not isinstance(samples, list) or len(samples) != 1:
        raise AssertionError(f"退步筛选结果异常：{samples!r}")
    if samples[0].get("case_id") != "regressed-answer" or samples[0].get("status") != "退化":
        raise AssertionError(f"退步筛选应只含 regressed-answer：{samples!r}")
    if cases != samples:
        raise AssertionError("cases 应与过滤后的 samples 一致")


def _row(
    case_id: str,
    input_value: str,
    passed_checks: list[bool] | None,
    *,
    error: str | None = None,
    has_scoring_basis: bool = True,
) -> dict:
    result_checks = [
        {"type": "contains", "passed": passed, "detail": "expected value"}
        for passed in (passed_checks or [])
    ]
    row = {
        "case_id": case_id,
        "input": input_value,
        "expected": f"expected {case_id}",
        "response": f"response {case_id}",
        "passed": all(passed_checks) if passed_checks else True,
        "checks": result_checks,
        "case": {
            "id": case_id,
            "input": input_value,
            "expected": f"expected {case_id}",
        },
    }
    if has_scoring_basis:
        row["case"]["checks"] = SCORING_BASIS
    if error:
        row["error"] = error
    return row


def _write_pair(
    root: Path,
    name: str,
    baseline_rows: list[dict],
    candidate_rows: list[dict],
    *,
    baseline_metric: str | None = None,
    candidate_metric: str | None = None,
) -> tuple[Path, str, str]:
    storage_path = root / name / "results"
    storage_path.mkdir(parents=True)
    baseline_id = "20000000-0000-4000-8000-000000000001"
    candidate_id = "20000000-0000-4000-8000-000000000002"
    for evaluation_id, variant_name, rows, metric in (
        (baseline_id, "Baseline", baseline_rows, baseline_metric),
        (candidate_id, "Candidate", candidate_rows, candidate_metric),
    ):
        evaluation = {
            "id": evaluation_id,
            "dataset_id": name,
            "variants": [{"name": variant_name, "rows": rows}],
        }
        if metric:
            evaluation["score_metric"] = metric
            evaluation["score_scale"] = "0-100"
        (storage_path / f"{evaluation_id}.json").write_text(
            json.dumps(evaluation, ensure_ascii=False, indent=2), encoding="utf-8",
        )
    config_path = root / name / "prompt-arena.yaml"
    config_path.write_text(
        json.dumps({"storage_dir": str(storage_path)}, ensure_ascii=False),
        encoding="utf-8",
    )
    return config_path, baseline_id, candidate_id


def _assert_edge_cases(timeout: int, temp_root: Path) -> dict:
    positive_baseline = [
        _row("gain-primary", "gain primary?", [False]),
        _row("gain-secondary", "gain secondary?", [False]),
        _row("critical-regression", "critical behavior?", [True]),
    ]
    positive_candidate = [
        _row("gain-primary", "gain primary?", [True]),
        _row("gain-secondary", "gain secondary?", [True]),
        _row("critical-regression", "critical behavior?", [False]),
    ]
    positive_config, positive_baseline_id, positive_candidate_id = _write_pair(
        temp_root, "overall-improvement", positive_baseline, positive_candidate,
    )
    positive = _run_comparison(
        positive_config, positive_baseline_id, positive_candidate_id, timeout,
    )
    positive_summary = positive.get("summary", {})
    positive_samples = {sample["case_id"]: sample for sample in positive.get("samples", [])}
    if positive_summary.get("run_score_delta") != 33.4:
        raise AssertionError(
            "含关键退步的总体改善场景应仍显示正总分变化，实际为 "
            f"{positive_summary.get('run_score_delta')!r}"
        )
    if positive_samples.get("critical-regression", {}).get("status") != "退化":
        raise AssertionError("总体改善不能掩盖 critical-regression 的退步状态")
    filtered_positive = _run_comparison(
        positive_config,
        positive_baseline_id,
        positive_candidate_id,
        timeout,
        filter_by="regressions-only",
    )
    if [sample.get("case_id") for sample in filtered_positive.get("samples", [])] != [
        "critical-regression"
    ]:
        raise AssertionError("regressions-only 必须显示总体改善中的关键退步")

    edge_baseline = [
        _row("execution-recovered", "recover request?", [True], error="baseline timeout"),
        _row("missing-scoring", "unscored request?", [], has_scoring_basis=False),
        _row("input-changed", "old question", [True]),
        _row("removed-question", "removed question?", [True]),
    ]
    edge_candidate = [
        _row("execution-recovered", "recover request?", [True]),
        _row("missing-scoring", "unscored request?", [], has_scoring_basis=False),
        _row("input-changed", "new question", [True]),
        _row("added-question", "added question?", [True]),
    ]
    edge_config, edge_baseline_id, edge_candidate_id = _write_pair(
        temp_root, "comparison-edge-cases", edge_baseline, edge_candidate,
    )
    edge_comparison = _run_comparison(
        edge_config, edge_baseline_id, edge_candidate_id, timeout,
    )
    edge_samples = {sample["case_id"]: sample for sample in edge_comparison.get("samples", [])}
    expected_reasons = {
        "execution-recovered": "execution_error",
        "missing-scoring": "missing_scoring_basis",
    }
    for case_id, reason in expected_reasons.items():
        sample = edge_samples.get(case_id, {})
        if sample.get("comparison_reason") != reason:
            raise AssertionError(
                f"{case_id} 的 comparison_reason 应为 {reason!r}，"
                f"实际为 {sample.get('comparison_reason')!r}"
            )
    if edge_samples.get("execution-recovered", {}).get("candidate", {}).get("passed") is not True:
        raise AssertionError("执行恢复样例的候选侧应成功运行并通过")
    if edge_samples.get("input-changed", {}).get("input_changed") is not True:
        raise AssertionError("输入改变样例必须标记 input_changed")
    if edge_samples.get("removed-question", {}).get("status") != "移除样本":
        raise AssertionError("样例集删除必须标记为移除样本")
    if edge_samples.get("added-question", {}).get("status") != "新增样本":
        raise AssertionError("样例集新增必须标记为新增样本")

    mismatch_config, mismatch_baseline_id, mismatch_candidate_id = _write_pair(
        temp_root,
        "scoring-rule-change",
        [_row("same-question", "same question?", [True])],
        [_row("same-question", "same question?", [False])],
        baseline_metric="accuracy",
        candidate_metric="helpfulness",
    )
    mismatch = _run_comparison(
        mismatch_config, mismatch_baseline_id, mismatch_candidate_id, timeout,
    )
    mismatch_sample = mismatch.get("samples", [{}])[0]
    if mismatch.get("scoring_configuration", {}).get("reason") != "score_metric_mismatch":
        raise AssertionError("全局评分指标变化必须标记为不可比较口径")
    if mismatch_sample.get("comparison_reason") != "score_metric_mismatch":
        raise AssertionError("评分口径变化必须使共同样本不可比较")
    if mismatch_sample.get("score_delta") is not None:
        raise AssertionError("评分口径变化时不应计算 score_delta")

    return {
        "overall_improvement_delta": positive_summary["run_score_delta"],
        "critical_regression_status": positive_samples["critical-regression"]["status"],
        "edge_case_statuses": {
            case_id: sample["status"] for case_id, sample in edge_samples.items()
        },
        "scoring_rule_reason": mismatch_sample["comparison_reason"],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--timeout", type=int, default=30, help="CLI 超时秒数")
    args = parser.parse_args()
    if args.timeout <= 0:
        parser.error("--timeout 必须大于 0")

    for path in INPUT_PATHS:
        if not path.is_file():
            raise FileNotFoundError(f"找不到对比 fixture：{path}")
    hashes_before = {path: sha256(path) for path in INPUT_PATHS}
    try:
        comparison = _run_comparison(
            CONFIG_PATH, BASELINE_ID, CANDIDATE_ID, args.timeout,
        )
        summary = _assert_fixture_comparison(comparison)
        filtered_comparison = _run_comparison(
            CONFIG_PATH,
            BASELINE_ID,
            CANDIDATE_ID,
            args.timeout,
            filter_by="regressions-only",
        )
        _assert_regression_filter(filtered_comparison)
        with tempfile.TemporaryDirectory(prefix="prompt-arena-run-comparison-") as temp_dir:
            edge_cases = _assert_edge_cases(args.timeout, Path(temp_dir))
    finally:
        hashes_after = {path: sha256(path) for path in INPUT_PATHS}
        if hashes_after != hashes_before:
            changed = [
                str(path.relative_to(ROOT))
                for path in INPUT_PATHS
                if hashes_after[path] != hashes_before[path]
            ]
            raise AssertionError(f"CLI 修改了输入 fixture：{', '.join(changed)}")

    print(json.dumps({
        "status": "PASS",
        "summary": summary,
        "sample_statuses": {
            sample["case_id"]: sample["status"] for sample in comparison["samples"]
        },
        "regressions_only_cases": filtered_comparison["filtered_cases"],
        "edge_cases": edge_cases,
        "inputs_unchanged": True,
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
