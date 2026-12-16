import json
import sys
from uuid import uuid4

import pytest
import yaml

import prompt_arena.cli as cli
from prompt_arena.regression_suites import RegressionSuiteStore


def _evaluation(identifier, name, case, response, passed, model):
    row = {
        "case_id": case["id"],
        "case": case,
        "input": case["input"],
        "expected": case["expected"],
        "tags": case["tags"],
        "response": response,
        "checks": [{"type": "exact", "passed": passed}],
    }
    return {
        "id": identifier,
        "name": name,
        "dataset_id": "billing-dataset",
        "model": model,
        "variants": [{"name": f"{name} Prompt", "model": model, "rows": [row]}],
    }


def test_regression_suite_cli_creates_lists_shows_and_runs_saved_snapshots(
    tmp_path, monkeypatch, capsys,
):
    storage_path = tmp_path / "results"
    storage_path.mkdir()
    templates_path = tmp_path / "templates"
    templates_path.mkdir()
    (templates_path / "release_prompt.txt").write_text("Answer: {{input.text}}", encoding="utf-8")
    cases_path = tmp_path / "cases.jsonl"
    cases_path.write_text("", encoding="utf-8")
    config_path = tmp_path / "arena.yaml"
    config_path.write_text(yaml.safe_dump({
        "cases": str(cases_path),
        "templates_dir": str(templates_path),
        "storage_dir": str(storage_path),
    }), encoding="utf-8")

    case = {
        "id": "saved-case",
        "input": {"text": "question from saved run"},
        "expected": "correct answer",
        "tags": ["billing"],
        "checks": [{"type": "exact", "expected": "correct answer"}],
    }
    baseline = _evaluation(str(uuid4()), "Baseline", case, "correct answer", True, "base-model")
    candidate = _evaluation(str(uuid4()), "Candidate", case, "wrong answer", False, "candidate-model")
    for evaluation in (baseline, candidate):
        (storage_path / f"{evaluation['id']}.json").write_text(
            json.dumps(evaluation), encoding="utf-8",
        )

    monkeypatch.setattr(sys, "argv", [
        "prompt-arena", "regression-suite", "create", "--config", str(config_path),
        "--name", "release check", "--baseline-id", baseline["id"],
        "--candidate-id", candidate["id"],
    ])
    cli.main()
    created = json.loads(capsys.readouterr().out)
    suite_id = created["id"]
    assert created["case_count"] == 1
    assert created["cases"][0]["case"] == case

    monkeypatch.setattr(sys, "argv", [
        "prompt-arena", "regression-suite", "list", "--config", str(config_path),
    ])
    cli.main()
    listed = json.loads(capsys.readouterr().out)
    assert [item["id"] for item in listed] == [suite_id]

    monkeypatch.setattr(sys, "argv", [
        "prompt-arena", "regression-suite", "show", "--config", str(config_path),
        "--suite-id", suite_id,
    ])
    cli.main()
    shown = json.loads(capsys.readouterr().out)
    assert shown["cases"][0]["case"] == case

    rerun = _evaluation(str(uuid4()), "Rerun", case, "still wrong", False, "override-model")
    rerun["variants"][0]["name"] = "Release Prompt"
    captured = {}

    class RecordingRunner:
        def __init__(self, config, cases, run_storage_path):
            captured["cases"] = cases
            captured["storage_path"] = run_storage_path

        def run(self, variants, **options):
            captured["variants"] = variants
            captured["options"] = options
            return rerun

    monkeypatch.setattr(cli, "EvaluationRunner", RecordingRunner)
    monkeypatch.setattr(sys, "argv", [
        "prompt-arena", "regression-suite", "run", "--config", str(config_path),
        "--suite-id", suite_id, "--template", "release prompt", "--model", "override-model",
    ])
    cli.main()
    run_output = json.loads(capsys.readouterr().out)

    assert captured["cases"] == []
    assert captured["variants"] == [{"name": "Release Prompt", "template": "Answer: {{input.text}}"}]
    assert captured["options"] == {
        "case_snapshots": [case],
        "dataset_id": "billing-dataset",
        "model": "override-model",
    }
    assert run_output["evaluation_id"] == rerun["id"]
    assert run_output["model"] == "override-model"
    assert run_output["cases"][0]["case_id"] == case["id"]
    assert run_output["cases"][0]["status"] == "退步"

    saved_suite = RegressionSuiteStore(storage_path).get(suite_id)
    assert saved_suite["latest_run"]["evaluation_id"] == rerun["id"]
    assert saved_suite["latest_run"]["cases"][0]["candidate_response"] == "still wrong"


def test_regression_suite_run_rejects_snapshot_without_checks_before_running(
    tmp_path, monkeypatch, capsys,
):
    storage_path = tmp_path / "results"
    templates_path = tmp_path / "templates"
    templates_path.mkdir()
    (templates_path / "release_prompt.txt").write_text("Answer: {{input.text}}", encoding="utf-8")
    cases_path = tmp_path / "cases.jsonl"
    cases_path.write_text("", encoding="utf-8")
    config_path = tmp_path / "arena.yaml"
    config_path.write_text(yaml.safe_dump({
        "cases": str(cases_path),
        "templates_dir": str(templates_path),
        "storage_dir": str(storage_path),
    }), encoding="utf-8")

    suite_id = str(uuid4())
    suite = {
        "id": suite_id,
        "dataset_id": "billing-dataset",
        "cases": [{"case_id": "saved-case", "case": {"id": "saved-case", "checks": []}}],
    }

    class UnexpectedRunner:
        def __init__(self, *args, **kwargs):
            pytest.fail("runner must not be initialized for an invalid snapshot")

    monkeypatch.setattr(RegressionSuiteStore, "get", lambda self, requested_id: suite)
    monkeypatch.setattr(cli, "EvaluationRunner", UnexpectedRunner)
    monkeypatch.setattr(sys, "argv", [
        "prompt-arena", "regression-suite", "run", "--config", str(config_path),
        "--suite-id", suite_id, "--template", "release prompt",
    ])

    with pytest.raises(SystemExit) as error:
        cli.main()

    assert error.value.code == 2
    assert "回归套件题目快照缺少有效评分项" in capsys.readouterr().err
