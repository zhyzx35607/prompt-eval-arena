import csv
from io import StringIO
import json
from pathlib import Path

import pytest

from prompt_eval_arena.experiment_compare import build_comparison, export_csv, filter_comparison


EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "regression_baselines"


def test_saved_experiments_align_by_id_and_export_current_changes():
    baseline, candidate = [
        json.loads((EXAMPLES / f"{name}.json").read_text(encoding="utf-8"))
        for name in ("base", "candidate")
    ]
    candidate["variants"][0]["rows"].reverse()
    comparison = build_comparison(baseline, candidate)
    samples = {sample["case_id"]: sample for sample in comparison["samples"]}

    assert comparison["summary"]["matched_cases"] == 3
    assert comparison["summary"]["new_failures"] == 1
    assert samples["invoice-number"]["status"] == "退化"
    assert samples["invoice-number"]["score_delta"] == -100
    assert samples["total-due"]["score_delta"] == 100
    for filter_by in ("score", "failure_category", "answer"):
        filtered = filter_comparison(comparison, filter_by)
        assert {sample["case_id"] for sample in filtered["samples"]} == {"invoice-number", "total-due"}
        exported = list(csv.DictReader(StringIO(export_csv(comparison, filter_by))))
        assert {row["样本编号"] for row in exported} == {"invoice-number", "total-due"}
        assert next(row for row in exported if row["样本编号"] == "invoice-number")["候选回答"] == "Invoice number A-17"

    rated = build_comparison(
        baseline, candidate,
        candidate_ratings=[{
            "variant_name": "Release candidate", "case_id": "invoice-number",
            "check_index": 0, "human_passed": True,
        }],
    )
    rated_invoice = next(sample for sample in rated["samples"] if sample["case_id"] == "invoice-number")
    assert rated_invoice["candidate"]["score"] == 100
    assert rated_invoice["score_delta"] == 0
    assert not rated_invoice["new_failure"]


def test_chinese_character_highlight_and_dataset_boundary():
    def experiment(identifier, response):
        return {"id": identifier, "dataset_id": "invoice", "variants": [{"name": "提示词", "rows": [{
            "case_id": "total", "input": "提取金额", "response": response, "passed": False,
        }]}]}

    baseline, candidate = experiment("before", "金额为40元。"), experiment("after", "金额为42元。")
    sample = build_comparison(baseline, candidate)["samples"][0]
    assert "".join(span["text"] for span in sample["diff"] if span["kind"] == "removed") == "0"
    assert "".join(span["text"] for span in sample["diff"] if span["kind"] == "added") == "2"
    candidate["dataset_id"] = "other-invoices"
    with pytest.raises(ValueError, match="同一数据集"):
        build_comparison(baseline, candidate)
