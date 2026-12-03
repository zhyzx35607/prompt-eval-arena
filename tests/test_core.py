import pytest

from prompt_arena.scoring import score_response
from prompt_arena.templates import render_template


def test_scoring_reports_each_supported_check():
    result = score_response(
        '{"name":"Ada Lovelace","year":1843}',
        [
            {"type": "exact", "expected": '{"name":"Ada Lovelace","year":1843}'},
            {"type": "contains", "expected": "Ada Lovelace"},
            {"type": "regex", "pattern": r'year"\s*:\s*1843'},
            {"type": "json_parse"},
        ],
    )
    assert [check["passed"] for check in result] == [True, True, True, True]


def test_scoring_marks_invalid_output_and_rejects_unknown_checks():
    assert score_response("not json", [{"type": "json_parse"}])[0]["passed"] is False
    with pytest.raises(ValueError, match="Unsupported check"):
        score_response("answer", [{"type": "similarity"}])


def test_template_renders_flat_and_nested_case_values():
    case = {"id": "c1", "input": {"text": "Ship to Paris", "metadata": {"country": "France"}}}
    assert render_template("{{text}} / {{input.metadata.country}} / {{id}}", case) == "Ship to Paris / France / c1"
