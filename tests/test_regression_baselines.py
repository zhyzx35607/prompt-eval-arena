import json
from pathlib import Path
import sys

import pytest
import yaml

from prompt_arena.cli import main
from prompt_arena.regression_baselines import render_json, render_markdown
from prompt_arena.runner import EvaluationRunner
from prompt_arena.server import load_config


def _row(case, response, passed, checks):
    return {"case_id": case["id"], "case": case, "response": response, "passed": passed,
            "checks": [{"type": "exact", "passed": value, "detail": ""} for value in checks]}


def test_baseline_snapshot_comparison_exports_and_cli(tmp_path, monkeypatch, capsys):
    case_a = {"id": "case-a", "input": "A", "expected": "yes", "checks": [{"type": "exact", "value": "yes"}]}
    case_b = {"id": "case-b", "input": "B", "expected": "yes", "checks": [{"type": "exact", "value": "yes"}]}
    case_c = {"id": "case-c", "input": "C", "expected": "yes", "checks": [{"type": "exact", "value": "yes"}]}
    original = {"id": "123e4567-e89b-12d3-a456-426614174000", "model": "old-model", "selected_case_ids": ["case-a", "case-b", "case-c"],
                "variants": [{"name": "Original", "template": "{{input}}", "rows": [
                    _row(case_a, "yes", True, [True]), _row(case_b, "no", False, [False]), _row(case_c, "same", True, [True]),
                ]}]}
    candidate = {"id": "123e4567-e89b-12d3-a456-426614174001", "model": "new-model", "variants": [{"name": "Candidate", "rows": [
        _row(case_a, "no", False, [False]), _row(case_b, "yes", True, [True]), _row(case_c, "changed answer", True, [True]),
    ]}]}
    storage = tmp_path / "results"
    storage.mkdir()
    (storage / f"{original['id']}.json").write_text(json.dumps(original), encoding="utf-8")
    (storage / f"{candidate['id']}.json").write_text(json.dumps(candidate), encoding="utf-8")
    cases_path = tmp_path / "cases.jsonl"
    # The dataset has since changed; baseline creation must use the saved run's case snapshot.
    cases_path.write_text(json.dumps(case_a | {"input": "edited"}) + "\n", encoding="utf-8")
    config_path = tmp_path / "arena.yaml"
    config_path.write_text(yaml.safe_dump({"cases": str(cases_path), "storage_dir": str(storage)}), encoding="utf-8")
    config, _ = load_config(config_path)
    runner = EvaluationRunner(config, [], storage)

    saved = runner.create_baseline("release-1", original["id"], "Original")
    assert saved["cases"][0] == case_a
    assert runner.get_baseline("release-1")["id"] == saved["id"]
    assert runner.list_baselines(include_archived=False)[0]["name"] == "release-1"

    summary = runner.compare_baseline(saved["id"], candidate["id"], "Candidate")
    assert summary["counts"] == {"total": 3, "regressions": 1, "improvements": 1, "unchanged": 1}
    assert summary["pass_rate_delta"] == 0
    assert summary["answer_changes"] == 3
    assert {case["case_id"]: case["score_delta"] for case in summary["cases"]} == {"case-a": -1, "case-b": 1, "case-c": 0}
    assert "Changed answers" in render_markdown(summary)
    assert json.loads(render_json(summary))["counts"] == summary["counts"]

    export = tmp_path / "release.md"
    monkeypatch.setattr(sys, "argv", ["prompt-arena", "baseline", "compare", "--config", str(config_path),
                                      "--baseline", "release-1", "--evaluation-id", candidate["id"], "--variant", "Candidate",
                                      "--export", str(export)])
    main()
    cli_summary = json.loads(capsys.readouterr().out)
    assert cli_summary["counts"] == summary["counts"]
    assert "Regressions: 1" in export.read_text(encoding="utf-8")

    archived = runner.archive_baseline(saved["id"])
    assert archived["archived"] is True
    assert runner.list_baselines(include_archived=False) == []
    with pytest.raises(ValueError, match="already exists"):
        runner.create_baseline("release-1", original["id"], "Original")


def test_file_compare_cli_writes_json_release_summary(tmp_path, monkeypatch, capsys):
    case = {"id": "one", "checks": [{"type": "exact", "passed": True}]}
    old = {"id": "old", "model": "m1", "variants": [{"name": "p", "rows": [_row(case, "before", True, [True])]}]}
    new = {"id": "new", "model": "m2", "variants": [{"name": "p", "rows": [_row(case, "after", False, [False])]}]}
    old_path, new_path = tmp_path / "base.json", tmp_path / "candidate.json"
    export = tmp_path / "release.json"
    old_path.write_text(json.dumps(old), encoding="utf-8")
    new_path.write_text(json.dumps(new), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["prompt-arena", "baseline", "compare", str(old_path), str(new_path), "--export", str(export)])
    main()
    result = json.loads(capsys.readouterr().out)
    assert result["counts"]["regressions"] == 1
    assert json.loads(export.read_text(encoding="utf-8"))["cases"][0]["answer_changed"] is True
