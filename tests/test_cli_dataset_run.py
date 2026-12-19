import json
import sys
from uuid import UUID

import pytest
import yaml

import prompt_arena.cli as cli


def test_cli_run_loads_and_runs_named_imported_dataset(tmp_path, monkeypatch, capsys):
    dataset_id = str(UUID("123e4567-e89b-12d3-a456-426614174000"))
    case = {
        "id": "imported-case",
        "input": {"text": "Imported question"},
        "expected": "Imported answer",
        "checks": [{"type": "exact", "expected": "Imported answer"}],
    }
    default_cases_path = tmp_path / "default-cases.jsonl"
    default_cases_path.write_text("", encoding="utf-8")
    dataset_path = tmp_path / "results" / "dataset-import" / f"{dataset_id}.jsonl"
    dataset_path.parent.mkdir(parents=True)
    dataset_path.write_text(json.dumps(case) + "\n", encoding="utf-8")
    templates_path = tmp_path / "templates"
    templates_path.mkdir()
    (templates_path / "direct.txt").write_text("{{input.text}}", encoding="utf-8")
    config_path = tmp_path / "arena.yaml"
    config_path.write_text(yaml.safe_dump({
        "cases": str(default_cases_path),
        "templates_dir": str(templates_path),
        "storage_dir": str(tmp_path / "results"),
    }), encoding="utf-8")

    captured = {}

    class RecordingRunner:
        def __init__(self, config, cases, storage_dir):
            captured["cases"] = cases

        def run(self, variants, **options):
            captured["variants"] = variants
            captured["options"] = options
            return {
                "id": "evaluation-id",
                "model": "test-model",
                "case_count": 1,
                "selected_case_ids": [case["id"]],
                "selected_tags": [],
                "leaderboard": [],
                "variants": [],
            }

    monkeypatch.setattr(cli, "EvaluationRunner", RecordingRunner)
    monkeypatch.setattr(sys, "argv", [
        "prompt-arena", "run", "--config", str(config_path), "--dataset-id", dataset_id,
    ])

    cli.main()
    result = json.loads(capsys.readouterr().out)

    assert captured["cases"] == [case]
    assert captured["variants"] == [{"name": "Direct", "template": "{{input.text}}"}]
    assert captured["options"]["dataset_id"] == dataset_id
    assert result["dataset_id"] == dataset_id
    assert result["selected_case_ids"] == [case["id"]]


def test_cli_run_loads_cases_file_without_rebuilding_checks(tmp_path, monkeypatch, capsys):
    exported_case = {
        "id": "failure-original-case",
        "input": {"text": "Imported question"},
        "expected": "Imported answer",
        "checks": [
            {"type": "contains", "value": "answer"},
            {"type": "json_parse"},
        ],
        "tags": ["failed-case"],
        "provenance": {"evaluation_id": "source-evaluation", "case_id": "original-case"},
    }
    cases_file = tmp_path / "failures.jsonl"
    cases_file.write_text(json.dumps(exported_case) + "\n", encoding="utf-8")
    default_cases_path = tmp_path / "default-cases.jsonl"
    default_cases_path.write_text("", encoding="utf-8")
    templates_path = tmp_path / "templates"
    templates_path.mkdir()
    (templates_path / "direct.txt").write_text("{{input.text}}", encoding="utf-8")
    config_path = tmp_path / "arena.yaml"
    config_path.write_text(yaml.safe_dump({
        "cases": str(default_cases_path),
        "templates_dir": str(templates_path),
        "storage_dir": str(tmp_path / "results"),
    }), encoding="utf-8")

    captured = {}

    class RecordingRunner:
        def __init__(self, config, cases, storage_dir):
            captured["cases"] = cases

        def run(self, variants, **options):
            captured["options"] = options
            return {
                "id": "evaluation-id",
                "model": "test-model",
                "case_count": 1,
                "selected_case_ids": [exported_case["id"]],
                "selected_tags": [],
                "leaderboard": [],
                "variants": [],
            }

    monkeypatch.setattr(cli, "EvaluationRunner", RecordingRunner)
    monkeypatch.setattr(sys, "argv", [
        "prompt-arena", "run", "--config", str(config_path), "--cases-file", str(cases_file),
    ])

    cli.main()
    result = json.loads(capsys.readouterr().out)

    assert captured["cases"] == [exported_case]
    assert captured["cases"][0]["checks"] == exported_case["checks"]
    assert captured["cases"][0]["provenance"] == exported_case["provenance"]
    assert captured["options"]["dataset_id"] is None
    assert result["dataset_id"] is None


def test_cli_run_rejects_cases_file_with_dataset_id(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", [
        "prompt-arena", "run", "--dataset-id", "123e4567-e89b-12d3-a456-426614174000",
        "--cases-file", str(tmp_path / "failures.jsonl"),
    ])

    with pytest.raises(SystemExit) as error:
        cli.main()

    assert error.value.code == 2
    assert "不能与参数 --dataset-id 同时使用" in capsys.readouterr().err
