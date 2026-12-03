import json
from pathlib import Path

from prompt_arena.runner import load_cases
from prompt_arena.scoring import score_response
from prompt_arena.templates import load_templates, render_template


def test_bundled_extraction_cases_check_missing_fields_and_wrong_totals():
    examples = Path(__file__).resolve().parents[1] / "examples"
    for case in load_cases(examples / "cases/extraction.jsonl"):
        assert all(check["passed"] for check in score_response(json.dumps(case["expected"]), case["checks"]))
        for field in case["expected"]:
            incomplete = {key: value for key, value in case["expected"].items() if key != field}
            assert not all(check["passed"] for check in score_response(json.dumps(incomplete), case["checks"]))
        wrong_total = case["expected"] | {"total_due": str(case["expected"]["total_due"]) + "99"}
        assert not all(check["passed"] for check in score_response(json.dumps(wrong_total), case["checks"]))
        for template in load_templates(examples / "templates"):
            assert case["input"]["text"] in render_template(template["template"], case)
