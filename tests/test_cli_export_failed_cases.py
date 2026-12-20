import json
import sys
from uuid import uuid4

import pytest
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
    assert exported[0]["id"] == failed_case["id"]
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


@pytest.mark.parametrize(("row_fields", "should_export"), [
    pytest.param({"passed": False}, False, id="unfinished-without-evidence"),
    pytest.param({"passed": False, "response": None}, False, id="unfinished-without-response"),
    pytest.param({"passed": False, "checks": [], "score": None}, False, id="empty-evidence"),
    pytest.param(
        {"passed": False, "checks": [None, {"passed": 0}, {"passed": "false"}]},
        False, id="non-boolean-check-results",
    ),
    pytest.param({"passed": False, "checks": {"passed": False}}, False, id="non-list-checks"),
    pytest.param({"passed": False, "score": False}, False, id="false-score"),
    pytest.param({"passed": False, "score": True}, False, id="true-score"),
    pytest.param({"passed": False, "score": "0"}, False, id="string-score"),
    pytest.param({"passed": False, "score": float("nan")}, False, id="nan-score"),
    pytest.param({"passed": False, "score": float("inf")}, False, id="positive-infinity-score"),
    pytest.param({"passed": False, "score": float("-inf")}, False, id="negative-infinity-score"),
    pytest.param({"passed": False, "checks": [{"passed": False}]}, True, id="failed-check"),
    pytest.param({"passed": False, "checks": [{"passed": True}]}, True, id="completed-passing-check"),
    pytest.param(
        {"passed": False, "checks": [None, {"passed": False}], "score": float("nan")},
        True, id="completed-check-with-invalid-score",
    ),
    pytest.param({"passed": False, "score": 0}, True, id="zero-score"),
    pytest.param({"passed": False, "score": 1.0}, True, id="finite-passing-score"),
    pytest.param({"passed": False, "score": -0.25}, True, id="finite-negative-score"),
    pytest.param({"passed": False, "score": 10 ** 400}, True, id="huge-integer-score"),
    pytest.param(
        {"passed": True, "checks": [{"passed": False}], "score": 0},
        False, id="passed-with-failed-evidence",
    ),
    pytest.param({"passed": None, "score": 0}, False, id="null-passed"),
    pytest.param({"passed": 0, "score": 0}, False, id="non-boolean-passed"),
    pytest.param({"checks": [{"passed": False}], "score": 0}, False, id="missing-passed"),
])
def test_export_failed_cases_requires_completed_scoring_failure(
    tmp_path, monkeypatch, capsys, row_fields, should_export,
):
    source_case = _case("scoring-boundary")
    result_row = {
        "case_id": source_case["id"],
        "case": source_case,
        "response": "incorrect answer",
        **row_fields,
    }
    evaluation_id, config_path = _save_evaluation(tmp_path, [
        {"name": "Target", "rows": [result_row]},
    ])
    output_path = tmp_path / "failures.jsonl"

    _run_cli(monkeypatch, [
        "evaluation", "export-failed-cases", "--config", str(config_path),
        "--evaluation-id", evaluation_id, "--output", str(output_path),
    ])

    exported = [json.loads(line) for line in output_path.read_text(encoding="utf-8").splitlines()]
    summary = json.loads(capsys.readouterr().out)
    expected_ids = [source_case["id"]] if should_export else []
    assert [case["id"] for case in exported] == expected_ids
    assert summary["scoring_failure_ids"] == expected_ids
    assert summary["execution_error_ids"] == []
    assert summary["exported_count"] == int(should_export)
    assert summary["skipped_without_answer"] == 0


@pytest.mark.parametrize("include_errors", [False, True])
def test_export_failed_cases_execution_errors_override_scoring_state(
    tmp_path, monkeypatch, capsys, include_errors,
):
    unfinished_error = _row(
        _case("unfinished-error"), passed=False, response=None,
        score=None, error="provider unavailable",
    )
    unfinished_error["checks"] = []
    completed_error = _row(
        _case("completed-error"), passed=True, response=None,
        score=1, error="scoring execution failed",
    )
    evaluation_id, config_path = _save_evaluation(tmp_path, [
        {"name": "Target", "rows": [unfinished_error, completed_error]},
    ])
    output_path = tmp_path / "errors.jsonl"
    args = [
        "evaluation", "export-failed-cases", "--config", str(config_path),
        "--evaluation-id", evaluation_id, "--output", str(output_path),
    ]
    if include_errors:
        args.append("--include-errors")

    _run_cli(monkeypatch, args)

    exported = [json.loads(line) for line in output_path.read_text(encoding="utf-8").splitlines()]
    summary = json.loads(capsys.readouterr().out)
    expected_ids = ["completed-error", "unfinished-error"] if include_errors else []
    assert sorted(case["id"] for case in exported) == expected_ids
    assert summary["execution_error_ids"] == expected_ids
    assert summary["scoring_failure_ids"] == []
    assert summary["skipped_execution_errors"] == (0 if include_errors else 2)


def test_export_failed_cases_includes_execution_errors_when_requested(
    tmp_path, monkeypatch, capsys,
):
    failed_case = _case("failed-answer")
    error_case = _case("execution-error")
    evaluation_id, config_path = _save_evaluation(tmp_path, [
        {"name": "Target", "rows": [
            _row(failed_case, passed=False),
            _row(error_case, passed=False, response=None, error="provider unavailable"),
        ]},
    ])
    output_path = tmp_path / "failures-with-errors.jsonl"

    _run_cli(monkeypatch, [
        "evaluation", "export-failed-cases", "--config", str(config_path),
        "--evaluation-id", evaluation_id, "--include-errors", "--output", str(output_path),
    ])

    exported = [json.loads(line) for line in output_path.read_text(encoding="utf-8").splitlines()]
    summary = json.loads(capsys.readouterr().out)
    assert {case["provenance"]["case_id"] for case in exported} == {
        "failed-answer", "execution-error",
    }
    error_export = next(case for case in exported if case["provenance"]["case_id"] == "execution-error")
    assert error_export["provenance"]["error"] == "provider unavailable"
    assert summary["exported_count"] == 2
    assert summary["execution_error_ids"] == ["execution-error"]


def test_export_failed_cases_completes_snapshot_from_explicit_source_dataset(
    tmp_path, monkeypatch, capsys,
):
    source_case = _case("legacy-failure")
    result_row = _row(source_case, passed=False)
    result_row.pop("case")
    result_row.pop("input")
    result_row.pop("expected")
    result_row.pop("tags")
    evaluation_id, config_path = _save_evaluation(tmp_path, [
        {"name": "Target", "rows": [result_row]},
    ])
    source_dataset_path = tmp_path / "original-cases.jsonl"
    source_dataset_path.write_text(json.dumps(source_case) + "\n", encoding="utf-8")
    output_path = tmp_path / "completed-failure.jsonl"

    _run_cli(monkeypatch, [
        "evaluation", "export-failed-cases", "--config", str(config_path),
        "--evaluation-id", evaluation_id, "--source-dataset", str(source_dataset_path),
        "--output", str(output_path),
    ])

    exported = json.loads(output_path.read_text(encoding="utf-8"))
    summary = json.loads(capsys.readouterr().out)
    assert exported["input"] == source_case["input"]
    assert exported["expected"] == source_case["expected"]
    assert exported["checks"] == source_case["checks"]
    assert exported["id"] == source_case["id"]
    assert summary["exported_count"] == 1
