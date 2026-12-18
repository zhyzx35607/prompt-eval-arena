import json
import sys
from uuid import uuid4

import yaml

import prompt_arena.cli as cli


def _case(case_id):
    return {
        "id": case_id,
        "input": {"question": f"Question for {case_id}"},
        "expected": "reference answer",
        "checks": [{"type": "exact", "expected": "reference answer"}],
        "tags": ["export-test"],
    }


def _row(case, *, passed, response="incorrect answer", score=0.5, error=None):
    row = {
        "case_id": case["id"],
        "case": case,
        "input": case["input"],
        "expected": case["expected"],
        "tags": case["tags"],
        "response": response,
        "checks": [{"type": "exact", "passed": passed}],
        "passed": passed,
        "score": score,
    }
    if error:
        row["error"] = error
    return row


def _save_evaluation(tmp_path, variants):
    storage_path = tmp_path / "results"
    storage_path.mkdir()
    evaluation_id = str(uuid4())
    evaluation = {"id": evaluation_id, "variants": variants}
    (storage_path / f"{evaluation_id}.json").write_text(
        json.dumps(evaluation), encoding="utf-8",
    )
    cases_path = tmp_path / "cases.jsonl"
    cases_path.write_text("", encoding="utf-8")
    config_path = tmp_path / "arena.yaml"
    config_path.write_text(yaml.safe_dump({
        "cases": str(cases_path),
        "storage_dir": str(storage_path),
    }), encoding="utf-8")
    return evaluation_id, config_path


def _run_cli(monkeypatch, args):
    monkeypatch.setattr(sys, "argv", ["prompt-arena", *args])
    cli.main()


def test_export_failed_cases_preserves_snapshot_and_skips_execution_errors(
    tmp_path, monkeypatch, capsys,
):
    failed_case = _case("failed-answer")
    passed_case = _case("passed-answer")
    error_case = _case("execution-error")
    other_variant_case = _case("other-variant-failure")
    evaluation_id, config_path = _save_evaluation(tmp_path, [
        {
            "name": "Target",
            "rows": [
                _row(failed_case, passed=False),
                _row(passed_case, passed=True, response="reference answer", score=1),
                _row(error_case, passed=False, response=None, error="provider unavailable"),
            ],
        },
        {"name": "Other", "rows": [_row(other_variant_case, passed=False)]},
    ])
    output_path = tmp_path / "failures.jsonl"

    _run_cli(monkeypatch, [
        "evaluation", "export-failed-cases", "--config", str(config_path),
        "--evaluation-id", evaluation_id, "--variant", "Target", "--output", str(output_path),
    ])

    exported = [json.loads(line) for line in output_path.read_text(encoding="utf-8").splitlines()]
    summary = json.loads(capsys.readouterr().out)
    assert len(exported) == 1
    assert exported[0]["id"].startswith("failure-")
    assert exported[0]["input"] == failed_case["input"]
    assert exported[0]["expected"] == failed_case["expected"]
    assert exported[0]["checks"] == failed_case["checks"]
    assert exported[0]["tags"] == failed_case["tags"]
    assert exported[0]["provenance"] == {
        "evaluation_id": evaluation_id,
        "variant": "Target",
        "case_id": "failed-answer",
        "observed_answer": "incorrect answer",
        "checks": [{"type": "exact", "passed": False}],
        "score": 0.5,
        "passed": False,
        "failed": True,
    }
    assert summary["exported_count"] == 1
    assert summary["skipped_without_answer"] == 1


def test_export_failed_cases_writes_empty_dataset_when_no_failures(
    tmp_path, monkeypatch, capsys,
):
    passed_case = _case("passed-answer")
    evaluation_id, config_path = _save_evaluation(tmp_path, [
        {"name": "Target", "rows": [_row(passed_case, passed=True, score=1)]},
    ])
    output_path = tmp_path / "empty.jsonl"

    _run_cli(monkeypatch, [
        "evaluation", "export-failed-cases", "--config", str(config_path),
        "--evaluation-id", evaluation_id, "--output", str(output_path),
    ])

    assert output_path.read_text(encoding="utf-8") == ""
    summary = json.loads(capsys.readouterr().out)
    assert summary["exported_count"] == 0
    assert summary["empty_dataset"] is True
