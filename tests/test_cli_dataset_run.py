import json
import sys
from uuid import UUID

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
