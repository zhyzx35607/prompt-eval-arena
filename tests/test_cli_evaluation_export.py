import csv
import io
import json
import sys
from uuid import uuid4

import pytest
import yaml

import prompt_arena.cli as cli


def test_evaluation_csv_export_counts_records_with_multiline_fields(tmp_path, monkeypatch, capsys):
    storage_path = tmp_path / "results"
    storage_path.mkdir()
    evaluation_id = str(uuid4())
    evaluation = {
        "id": evaluation_id,
        "variants": [{
            "name": "Target",
            "rows": [
                {
                    "case_id": "first",
                    "input": "输入第一行\n输入第二行",
                    "expected": "参考答案",
                    "prompt": "提示词",
                    "response": "输出第一行\n输出第二行",
                    "checks": [{"type": "contains", "detail": "评分说明\n继续说明", "passed": True}],
                    "passed": True,
                },
                {
                    "case_id": "second",
                    "input": "第二题输入",
                    "response": "第二题输出",
                    "checks": [],
                    "passed": False,
                },
            ],
        }],
    }
    (storage_path / f"{evaluation_id}.json").write_text(
        json.dumps(evaluation, ensure_ascii=False), encoding="utf-8",
    )
    cases_path = tmp_path / "cases.jsonl"
    cases_path.write_text("", encoding="utf-8")
    config_path = tmp_path / "arena.yaml"
    config_path.write_text(yaml.safe_dump({
        "cases": str(cases_path),
        "storage_dir": str(storage_path),
    }), encoding="utf-8")
    output_path = tmp_path / "evaluation.csv"

    monkeypatch.setattr(sys, "argv", [
        "prompt-arena", "evaluation", "export", "--config", str(config_path),
        "--evaluation-id", evaluation_id, "--format", "csv", "--output", str(output_path),
    ])
    cli.main()

    summary = json.loads(capsys.readouterr().out)
    with output_path.open(encoding="utf-8-sig", newline="") as output_file:
        reader = csv.DictReader(output_file)
        rows = list(reader)

    assert summary["exported_count"] == 2
    assert len(rows) == 2
    assert {"input", "response", "checks"}.issubset(reader.fieldnames or [])
    assert rows[0]["input"] == "输入第一行\n输入第二行"
    assert rows[0]["response"] == "输出第一行\n输出第二行"
    assert json.loads(rows[0]["checks"]) == [
        {"type": "contains", "detail": "评分说明\n继续说明", "passed": True},
    ]


def test_evaluation_export_help_explains_csv_content(capsys):
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["evaluation", "export", "--help"])

    help_text = capsys.readouterr().out
    assert "逐题输入、预期答案、提示词、模型输出与评分说明" in help_text
