import csv
import json
import sys
from io import StringIO

import pytest
import yaml

import prompt_arena.cli as cli


BASELINE_ID = "00000000-0000-0000-0000-000000000001"
CANDIDATE_ID = "00000000-0000-0000-0000-000000000002"


def _write_saved_evaluations(
    tmp_path, *, candidate_dataset_id="invoice-dataset", candidate_case_id="invoice-total",
):
    storage = tmp_path / "results"
    storage.mkdir()
    checks = [{"type": "exact", "value": "42"}]
    for evaluation_id, dataset_id, variant_name, case_id, response, passed in (
        (BASELINE_ID, "invoice-dataset", "基线", "invoice-total", "40", False),
        (CANDIDATE_ID, candidate_dataset_id, "候选", candidate_case_id, "42", True),
    ):
        case = {"id": case_id, "input": "金额是多少？", "expected": "42", "checks": checks}
        evaluation = {
            "id": evaluation_id,
            "dataset_id": dataset_id,
            "variants": [{
                "name": variant_name,
                "rows": [{
                    "case_id": case_id,
                    "case": case,
                    "input": case["input"],
                    "response": response,
                    "passed": passed,
                    "checks": [{"passed": passed}],
                }],
            }],
        }
        (storage / f"{evaluation_id}.json").write_text(
            json.dumps(evaluation, ensure_ascii=False), encoding="utf-8",
        )

    config = tmp_path / "prompt-arena.yaml"
    config.write_text(yaml.safe_dump({"storage_dir": str(storage)}), encoding="utf-8")
    return config


def _invoke_compare(monkeypatch, config, *options):
    monkeypatch.chdir(config.parent)
    monkeypatch.setattr(sys, "argv", [
        "prompt-arena", "evaluation", "compare",
        "--config", str(config),
        "--baseline-id", BASELINE_ID,
        "--candidate-id", CANDIDATE_ID,
        *options,
    ])
    cli.main()


def test_evaluation_compare_prints_json_for_saved_evaluations(tmp_path, monkeypatch, capsys):
    config = _write_saved_evaluations(tmp_path)

    _invoke_compare(monkeypatch, config)

    comparison = json.loads(capsys.readouterr().out)
    assert comparison["status"] == "comparable"
    assert comparison["reason"] is None
    assert comparison["baseline"]["id"] == BASELINE_ID
    assert comparison["candidate"]["id"] == CANDIDATE_ID
    assert comparison["summary"]["improved_cases"] == 1
    assert comparison["samples"][0]["case_id"] == "invoice-total"


def test_evaluation_compare_exports_csv_to_file(tmp_path, monkeypatch, capsys):
    config = _write_saved_evaluations(tmp_path)
    output = tmp_path / "comparison.csv"

    _invoke_compare(monkeypatch, config, "--format", "csv", "--output", str(output))

    status = json.loads(capsys.readouterr().out)
    assert status["status"] == "comparable"
    assert status["output"] == str(output)
    [row] = csv.DictReader(StringIO(output.read_text(encoding="utf-8-sig")))
    assert row["样本编号"] == "invoice-total"
    assert row["变化"] == "改进"
    assert row["评分变化"] == "100.0"


@pytest.mark.parametrize("format_name", ("markdown", "md"))
def test_evaluation_compare_exports_markdown_with_chinese_differences(
    tmp_path, monkeypatch, capsys, format_name,
):
    config = _write_saved_evaluations(tmp_path)
    output = tmp_path / "comparison.md"

    _invoke_compare(monkeypatch, config, "--format", format_name, "--output", str(output))

    status = json.loads(capsys.readouterr().out)
    markdown = output.read_text(encoding="utf-8")
    assert status["status"] == "comparable"
    assert status["output"] == str(output)
    assert "改进" in markdown
    assert "基线均分 0" in markdown
    assert "候选均分 100" in markdown
    assert "评分变化" in markdown


def test_evaluation_compare_reports_dataset_incompatibility(tmp_path, monkeypatch, capsys):
    config = _write_saved_evaluations(tmp_path, candidate_dataset_id="other-dataset")

    _invoke_compare(monkeypatch, config)

    comparison = json.loads(capsys.readouterr().out)
    assert comparison["status"] == "not_comparable"
    assert comparison["reason"] == "只能比较同一数据集上的两次实验"


@pytest.mark.parametrize(
    ("side", "evaluation_id", "label"),
    (("baseline", BASELINE_ID, "基线"), ("candidate", CANDIDATE_ID, "候选")),
)
def test_evaluation_compare_reports_malformed_saved_json(
    tmp_path, monkeypatch, capsys, side, evaluation_id, label,
):
    config = _write_saved_evaluations(tmp_path)
    malformed_path = config.parent / "results" / f"{evaluation_id}.json"
    malformed_path.write_text("{broken", encoding="utf-8")

    with pytest.raises(SystemExit) as error:
        _invoke_compare(monkeypatch, config)

    assert error.value.code == 2
    message = capsys.readouterr().err
    assert f"已保存的{label}评测 JSON 格式错误" in message
    assert evaluation_id in message


def test_evaluation_compare_reports_no_shared_samples(tmp_path, monkeypatch, capsys):
    config = _write_saved_evaluations(tmp_path, candidate_case_id="different-invoice")

    _invoke_compare(monkeypatch, config)

    comparison = json.loads(capsys.readouterr().out)
    assert comparison["status"] == "no_shared_samples"
    assert comparison["comparison_status"] == "no_shared_samples"
    assert comparison["message"] == "两次实验没有共同样本，无法进行逐样本评分比较。"
    assert comparison["summary"]["added_cases"] == 1
    assert comparison["summary"]["removed_cases"] == 1


def test_evaluation_compare_exports_markdown_reason_for_incompatible_evaluations(
    tmp_path, monkeypatch, capsys,
):
    config = _write_saved_evaluations(tmp_path, candidate_dataset_id="other-dataset")
    output = tmp_path / "comparison.md"

    _invoke_compare(monkeypatch, config, "--format", "markdown", "--output", str(output))

    status = json.loads(capsys.readouterr().out)
    markdown = output.read_text(encoding="utf-8")
    assert status["status"] == "not_comparable"
    assert status["reason"] == "只能比较同一数据集上的两次实验"
    assert "- 对比状态：无法比较" in markdown
    assert "- 原因：只能比较同一数据集上的两次实验" in markdown
    assert "总体摘要" not in markdown
