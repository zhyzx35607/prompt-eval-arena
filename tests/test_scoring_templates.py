import pytest

from prompt_arena.scoring import score_response
from prompt_arena.templates import render_template


def test_all_supported_checks_report_pass_and_failure():
    checks = [
        {"type": "exact", "expected": '{"id": "A-7"}'},
        {"type": "contains", "expected": "A-7"},
        {"type": "regex", "pattern": r'"id"\s*:\s*"A-7"'},
        {"type": "json_parse"},
    ]
    results = score_response('{"id": "A-7"}', checks)
    assert [result["passed"] for result in results] == [True, True, True, True]
    for invalid in ("not json", '```json\n{}\n```', '{"amount": NaN}', '[Infinity]'):
        assert score_response(invalid, [{"type": "json_parse"}])[0]["passed"] is False
    assert score_response("A-7", [{"type": "exact", "expected": "A-8"}])[0]["passed"] is False
    with pytest.raises(ValueError, match="Unsupported check"):
        score_response("A-7", [{"type": "similarity"}])
    with pytest.raises(ValueError, match="needs expected"):
        score_response("anything", [{"type": "contains"}])


def test_template_renders_case_input_and_nested_values():
    case = {"input": {"text": "Invoice 17", "supplier": {"name": "Cedar"}}}
    assert render_template("{{text}} from {{supplier.name}}", case) == "Invoice 17 from Cedar"
    assert render_template('{"source": "{{ input.text }}"}', case) == '{"source": "Invoice 17"}'
    with pytest.raises(ValueError, match="missing template field 'supplier.id'"):
        render_template("{{supplier.id}}", case)
