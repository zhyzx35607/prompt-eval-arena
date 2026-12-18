import json
import sys
from uuid import uuid4

import pytest
import yaml

import prompt_arena.cli as cli


def _case(case_id):
    return {
        "id": case_id,
        "input": {"text": f"Question for {case_id}"},
        "expected": "answer",
        "tags": ["rerun-test"],
        "checks": [
            {"type": "exact", "expected": "answer"},
            {"type": "contains", "value": "answer"},
            {"type": "json_parse"},
            {"type": "non_empty"},
        ],
    }


def _row(case, passed_check_count, *, error=None):
    checks = [] if error else [
        {"type": check["type"], "passed": index < passed_check_count}
        for index, check in enumerate(case["checks"])
    ]
    row = {
        "case_id": case["id"],
        "case": case,
        "input": case["input"],
        "expected": case["expected"],
        "tags": case["tags"],
        "response": "answer",
        "checks": checks,
        "passed": not error and passed_check_count == len(checks),
    }
    if error:
        row["error"] = error
    return row


def _write_config(tmp_path, *, provider=None):
    storage_path = tmp_path / "results"
    storage_path.mkdir()
    cases_path = tmp_path / "cases.jsonl"
    cases_path.write_text("", encoding="utf-8")
    config_path = tmp_path / "arena.yaml"
    config = {
        "cases": str(cases_path),
        "storage_dir": str(storage_path),
    }
    if provider is not None:
        config["provider"] = provider
    config_path.write_text(yaml.safe_dump(config), encoding="utf-8")
    return config_path, storage_path


def _save_evaluation(storage_path, variants, *, provider=None, generation_settings=None):
    evaluation_id = str(uuid4())
    evaluation = {
        "id": evaluation_id,
        "model": "saved-model",
        "variants": variants,
    }
    if provider is not None:
        evaluation["provider"] = provider
    if generation_settings is not None:
        evaluation["generation_settings"] = generation_settings
    (storage_path / f"{evaluation_id}.json").write_text(
        json.dumps(evaluation), encoding="utf-8",
    )
    return evaluation


def test_rerun_failed_uses_or_filters_and_only_matching_snapshots(
    tmp_path, monkeypatch, capsys,
):
    configured_provider = {
        "type": "openai-compatible",
        "base_url": "https://configured.example/v1",
        "api_key": "configured-key",
        "timeout": 45,
    }
    config_path, storage_path = _write_config(tmp_path, provider=configured_provider)
    prompt_file = tmp_path / "revised-prompt.txt"
    prompt_file.write_text("Revised template: {{input.text}}", encoding="utf-8")
    errored_case = _case("provider-error")
    low_score_case = _case("below-threshold")
    boundary_case = _case("at-threshold")
    higher_score_case = _case("above-threshold")
    unrelated_case = _case("other-variant-only")
    target_variant = {
        "name": "Target Prompt",
        "template": "Saved template: {{input.text}}",
        "generation_settings": {"model": "variant-snapshot-model"},
        "rows": [
            _row(errored_case, 4, error="provider unavailable"),
            _row(low_score_case, 1),
            _row(boundary_case, 2),
            _row(higher_score_case, 3),
        ],
    }
    evaluation = _save_evaluation(
        storage_path,
        [
            target_variant,
            {
                "name": "Other Prompt",
                "template": "Other template",
                "rows": [_row(unrelated_case, 0)],
            },
        ],
        provider="ollama",
        generation_settings={"temperature": 0.65},
    )
    captured = {}

    class RecordingRunner:
        def __init__(self, config, cases, run_storage_path):
            captured["config"] = config
            captured["cases"] = cases

        def run(self, variants, **options):
            captured["variants"] = variants
            captured["options"] = options
            return {
                "id": "rerun-evaluation-id",
                "model": "rerun-model",
                "case_count": len(options["case_snapshots"]),
                "selected_case_ids": [case["id"] for case in options["case_snapshots"]],
                "leaderboard": [],
                "variants": [],
            }

    monkeypatch.setattr(cli, "EvaluationRunner", RecordingRunner)
    monkeypatch.setattr(sys, "argv", [
        "prompt-arena", "evaluation", "rerun-failed",
        "--config", str(config_path),
        "--evaluation-id", evaluation["id"],
        "--variant", "Target Prompt",
        "--prompt-file", str(prompt_file),
        "--errors", "--below-score", "0.5",
    ])

    cli.main()
    stdout = capsys.readouterr().out
    assert stdout.startswith("本次将重跑 2 条样例：")
    output = json.loads(stdout.partition("\n")[2])

    assert captured["config"]["provider"] == configured_provider
    assert [case["id"] for case in captured["options"]["case_snapshots"]] == [
        errored_case["id"], low_score_case["id"],
    ]
    assert captured["options"]["case_snapshots"] == [errored_case, low_score_case]
    assert captured["variants"] == [{
        "name": "Target Prompt",
        "template": "Revised template: {{input.text}}",
    }]
    assert captured["options"]["rerun_source"] == {
        "evaluation_id": evaluation["id"],
        "variant_name": "Target Prompt",
        "case_ids": [errored_case["id"], low_score_case["id"]],
    }
    assert captured["options"]["provider_settings"] == {
        "type": "ollama",
        "model": "variant-snapshot-model",
        "temperature": 0.65,
    }
    assert output["selected_case_ids"] == [errored_case["id"], low_score_case["id"]]


def test_rerun_failed_does_not_construct_runner_when_no_rows_match(
    tmp_path, monkeypatch, capsys,
):
    config_path, storage_path = _write_config(tmp_path)
    boundary_case = _case("exactly-at-threshold")
    evaluation = _save_evaluation(storage_path, [{
        "name": "Target Prompt",
        "template": "Saved template: {{input.text}}",
        "rows": [_row(boundary_case, 2)],
    }])

    class UnexpectedRunner:
        def __init__(self, *args, **kwargs):
            pytest.fail("runner must not be initialized when no rows match")

    monkeypatch.setattr(cli, "EvaluationRunner", UnexpectedRunner)
    monkeypatch.setattr(sys, "argv", [
        "prompt-arena", "evaluation", "rerun-failed",
        "--config", str(config_path),
        "--evaluation-id", evaluation["id"],
        "--variant", "Target Prompt",
        "--below-score", "0.5",
    ])

    cli.main()

    assert "0" in capsys.readouterr().out
