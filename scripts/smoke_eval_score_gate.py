"""Exercise the saved-evaluation score gate through the real CLI."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]


def saved_evaluation(evaluation_id: str) -> dict[str, object]:
    checks = [
        {"type": "exact", "passed": True, "detail": "expected exactly 'ALPHA'"},
        {"type": "contains", "passed": True, "detail": "expected response to contain 'A'"},
        {"type": "exact", "passed": True, "detail": "expected exactly 'BETA'"},
        {"type": "contains", "passed": True, "detail": "expected response to contain 'B'"},
        {"type": "contains", "passed": False, "detail": "expected response to contain 'BE'"},
        {"type": "contains", "passed": False, "detail": "expected response to contain 'BET'"},
    ]
    rows = [
        {
            "case_id": "case-a",
            "input": {"text": "case-a"},
            "expected": "ALPHA",
            "case": {
                "id": "case-a",
                "input": {"text": "case-a"},
                "expected": "ALPHA",
                "checks": [
                    {"type": "exact", "expected": "ALPHA"},
                    {"type": "contains", "expected": "A"},
                ],
            },
            "tags": [],
            "response": "ALPHA",
            "latency_ms": 1.0,
            "input_tokens": 1,
            "output_tokens": 1,
            "checks": checks[:2],
            "passed": True,
        },
        {
            "case_id": "case-b",
            "input": {"text": "case-b"},
            "expected": "BETA",
            "case": {
                "id": "case-b",
                "input": {"text": "case-b"},
                "expected": "BETA",
                "checks": [
                    {"type": "exact", "expected": "BETA"},
                    {"type": "contains", "expected": "B"},
                    {"type": "contains", "expected": "BE"},
                    {"type": "contains", "expected": "BET"},
                ],
            },
            "tags": [],
            "response": "BETA",
            "latency_ms": 1.0,
            "input_tokens": 1,
            "output_tokens": 1,
            "checks": checks[2:],
            "passed": False,
        },
    ]
    return {
        "id": evaluation_id,
        "created_at": "2026-12-17T00:00:00+00:00",
        "model": "smoke-model",
        "models": ["smoke-model"],
        "provider": "openai-compatible",
        "temperature": 0,
        "generation_settings": {
            "provider": "openai-compatible",
            "model": "smoke-model",
            "temperature": 0,
        },
        "case_count": 2,
        "selected_case_ids": ["case-a", "case-b"],
        "selected_tags": [],
        "tag_match": "any",
        "score_metric": "case_pass_rate",
        "score_scale": "0_to_1",
        "leaderboard": [
            {
                "name": "Smoke variant",
                "model": "smoke-model",
                "passed_cases": 1,
                "case_count": 2,
                "pass_rate": 0.5,
                "check_pass_rate": 2 / 3,
                "avg_latency_ms": 1.0,
            }
        ],
        "variants": [
            {
                "name": "Smoke variant",
                "template": "{{input.text}}",
                "model": "smoke-model",
                "generation_settings": {
                    "provider": "openai-compatible",
                    "model": "smoke-model",
                    "temperature": 0,
                },
                "rows": rows,
                "passed_cases": 1,
                "case_count": 2,
                "pass_rate": 0.5,
                "check_pass_rate": 2 / 3,
                "avg_latency_ms": 1.0,
            }
        ],
    }


def run_gate(
    config_path: Path,
    evaluation_id: str,
    minimum_score: str,
    minimum_pass_rate: str,
) -> subprocess.CompletedProcess[str]:
    environment = os.environ.copy()
    source_path = str(ROOT / "src")
    existing_pythonpath = environment.get("PYTHONPATH")
    environment["PYTHONPATH"] = os.pathsep.join(
        item for item in (source_path, existing_pythonpath) if item
    )
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "prompt_arena.cli",
            "evaluation",
            "gate",
            "--config",
            str(config_path),
            "--evaluation-id",
            evaluation_id,
            "--min-score",
            minimum_score,
            "--min-pass-rate",
            minimum_pass_rate,
        ],
        cwd=ROOT,
        env=environment,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
        check=False,
    )


def combined_output(result: subprocess.CompletedProcess[str]) -> str:
    return f"{result.stdout}\n{result.stderr}"


def assert_chinese_output(result: subprocess.CompletedProcess[str], label: str) -> str:
    output = combined_output(result)
    assert any("\u4e00" <= character <= "\u9fff" for character in output), (
        f"{label} output should contain Chinese text:\n{output}"
    )
    return output


def save_record(storage_dir: Path, record: dict[str, object]) -> None:
    (storage_dir / f"{record['id']}.json").write_text(
        json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def main() -> None:
    temporary_directory = tempfile.TemporaryDirectory(
        prefix="eval-score-gate-smoke-", dir=os.environ.get("TMPDIR") or None
    )
    with temporary_directory as temporary_path:
        root = Path(temporary_path)
        storage_dir = root / "evaluations"
        storage_dir.mkdir()
        config_path = root / "prompt-arena.yaml"
        config_path.write_text(
            f"storage_dir: {json.dumps(str(storage_dir))}\n", encoding="utf-8"
        )

        passing_id = "10000000-0000-4000-8000-000000000001"
        failing_id = "10000000-0000-4000-8000-000000000002"
        invalid_id = "10000000-0000-4000-8000-000000000003"
        missing_id = "10000000-0000-4000-8000-000000000004"

        passing_record = saved_evaluation(passing_id)
        save_record(storage_dir, passing_record)
        passing = run_gate(config_path, passing_id, "0.70", "0.40")
        assert passing.returncode == 0, combined_output(passing)
        passing_output = assert_chinese_output(passing, "passing gate")
        assert "得分" in passing_output and "通过率" in passing_output, passing_output
        assert all(value in passing_output for value in ("75.0%", "50.0%", "70.0%", "40.0%", "达标")), (
            "Passing output should report observed metrics and thresholds:\n"
            f"{passing_output}"
        )

        failing = run_gate(config_path, passing_id, "0.80", "0.60")
        assert failing.returncode == 1, combined_output(failing)
        failing_output = assert_chinese_output(failing, "failing gate")
        assert "得分" in failing_output and "通过率" in failing_output, failing_output
        assert all(value in failing_output for value in ("75.0%", "50.0%", "80.0%", "60.0%", "未达标")), (
            "Failing output should report observed metrics and thresholds:\n"
            f"{failing_output}"
        )

        invalid_record = saved_evaluation(invalid_id)
        invalid_variant = invalid_record["variants"][0]
        invalid_row = invalid_variant["rows"][0]
        invalid_row["checks"] = []
        save_record(storage_dir, invalid_record)
        invalid = run_gate(config_path, invalid_id, "0.70", "0.40")
        assert invalid.returncode == 2, combined_output(invalid)
        invalid_output = assert_chinese_output(invalid, "invalid metrics")
        assert "评分项" in invalid_output, invalid_output

        missing = run_gate(config_path, missing_id, "0.70", "0.40")
        assert missing.returncode == 2, combined_output(missing)
        missing_output = assert_chinese_output(missing, "missing evaluation")
        assert "找不到已保存的评测" in missing_output, missing_output

        print(json.dumps({
            "pass": {"exit_code": passing.returncode, "metrics": {"score": 0.75, "pass_rate": 0.5}},
            "fail": {"exit_code": failing.returncode, "thresholds": {"min_score": 0.8, "min_pass_rate": 0.6}},
            "invalid_metrics_exit_code": invalid.returncode,
            "missing_evaluation_exit_code": missing.returncode,
            "chinese_cli_output": all((passing_output, failing_output, invalid_output, missing_output)),
        }, ensure_ascii=False, separators=(",", ":")))


if __name__ == "__main__":
    main()
