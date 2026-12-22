"""Verify the saved-run comparison CLI against its checked-in fixtures."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / "examples/run_comparison/prompt-arena.yaml"
BASELINE_ID = "10000000-0000-4000-8000-000000000001"
CANDIDATE_ID = "10000000-0000-4000-8000-000000000002"
INPUT_PATHS = (
    CONFIG_PATH,
    ROOT / f"examples/run_comparison/{BASELINE_ID}.json",
    ROOT / f"examples/run_comparison/{CANDIDATE_ID}.json",
)
EXPECTED_STATUSES = {
    "improved-answer": "改进",
    "regressed-answer": "退化",
    "unchanged-pass": "无变化",
    "persistent-failure": "无变化",
    "baseline-only": "移除样本",
    "candidate-only-failure": "新增样本",
}


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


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
    environment = os.environ.copy()
    source_path = str(ROOT / "src")
    environment["PYTHONPATH"] = os.pathsep.join(
        part for part in (source_path, environment.get("PYTHONPATH", "")) if part
    )
    command = [
        sys.executable,
        "-m",
        "prompt_arena.cli",
        "evaluation",
        "compare",
        "--config",
        str(CONFIG_PATH),
        "--baseline-id",
        BASELINE_ID,
        "--candidate-id",
        CANDIDATE_ID,
        "--baseline-variant",
        "Baseline",
        "--candidate-variant",
        "Candidate",
    ]
    completed = subprocess.run(
        command,
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        timeout=args.timeout,
        check=False,
    )
    hashes_after = {path: sha256(path) for path in INPUT_PATHS}
    if hashes_after != hashes_before:
        changed = [str(path.relative_to(ROOT)) for path in INPUT_PATHS if hashes_after[path] != hashes_before[path]]
        raise AssertionError(f"CLI 修改了输入 fixture：{', '.join(changed)}")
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

    if comparison.get("status") != "comparable":
        raise AssertionError(f"对比状态异常：{comparison.get('status')!r}")
    if comparison.get("comparison_status") != "ready":
        raise AssertionError(f"comparison_status 异常：{comparison.get('comparison_status')!r}")
    expected_summary = {
        "total_cases": 6,
        "matched_cases": 4,
        "added_cases": 1,
        "removed_cases": 1,
        "improved_cases": 1,
        "regressed_cases": 1,
        "unchanged_cases": 2,
    }
    summary = comparison.get("summary")
    if not isinstance(summary, dict):
        raise AssertionError(f"CLI 缺少 summary：{summary!r}")
    for key, expected in expected_summary.items():
        if summary.get(key) != expected:
            raise AssertionError(f"summary.{key} 应为 {expected}，实际为 {summary.get(key)!r}")
    expected_score_summary = {
        "still_failing_cases": 1,
        "run_score_delta": -20.0,
        "average_score_delta": 0.0,
    }
    for key, expected in expected_score_summary.items():
        if summary.get(key) != expected:
            raise AssertionError(f"summary.{key} 应为 {expected}，实际为 {summary.get(key)!r}")

    samples = comparison.get("samples")
    if not isinstance(samples, list):
        raise AssertionError(f"CLI 缺少 samples：{samples!r}")
    actual_statuses = {sample.get("case_id"): sample.get("status") for sample in samples}
    if actual_statuses != EXPECTED_STATUSES:
        raise AssertionError(f"样本状态异常：{actual_statuses!r}")
    samples_by_id = {sample["case_id"]: sample for sample in samples}
    expected_details = {
        "improved-answer": {"score_delta": 100.0, "sample_presence": "两侧均运行"},
        "regressed-answer": {"score_delta": -100.0, "sample_presence": "两侧均运行"},
        "persistent-failure": {"score_delta": 0.0, "pass_transition": "保持失败"},
        "baseline-only": {"score_delta": None, "sample_presence": "候选缺失"},
        "candidate-only-failure": {"score_delta": None, "sample_presence": "基线缺失"},
    }
    for case_id, expected in expected_details.items():
        sample = samples_by_id[case_id]
        actual = {key: sample.get(key) for key in expected}
        if actual != expected:
            raise AssertionError(f"样本 {case_id} 详情应为 {expected!r}，实际为 {actual!r}")
    persistent_failure = samples_by_id["persistent-failure"]
    if persistent_failure["baseline"].get("passed") is not False or persistent_failure["candidate"].get("passed") is not False:
        raise AssertionError("共同失败项必须在基线和候选中都未通过")
    if samples_by_id["baseline-only"].get("candidate") is not None:
        raise AssertionError("基线独有样本不应有候选侧记录")
    if samples_by_id["candidate-only-failure"].get("baseline") is not None:
        raise AssertionError("候选独有样本不应有基线侧记录")
    if comparison.get("unmatched_records") != []:
        raise AssertionError(f"示例不应包含无法识别的原始记录：{comparison.get('unmatched_records')!r}")

    print(json.dumps({"status": comparison["status"], "summary": summary,
                      "sample_statuses": actual_statuses, "inputs_unchanged": True},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
