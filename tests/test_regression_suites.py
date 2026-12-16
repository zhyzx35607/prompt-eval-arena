import copy
import json

import pytest

from prompt_arena.regression_suites import RegressionSuiteStore


def _case(case_id):
    return {
        "id": case_id,
        "input": {"prompt": f"question {case_id}"},
        "expected": f"answer {case_id}",
        "tags": ["invoice", case_id],
    }


def _row(case, response, passed):
    return {
        "case_id": case["id"],
        "case": copy.deepcopy(case),
        "input": copy.deepcopy(case["input"]),
        "expected": case["expected"],
        "tags": list(case["tags"]),
        "response": response,
        "checks": [{"type": "exact", "passed": passed}],
    }


def _evaluation(identifier, name, rows, *, model="example-model"):
    return {
        "id": identifier,
        "name": name,
        "dataset_id": "invoice-data",
        "model": model,
        "variants": [{"name": f"{name} prompt", "model": model, "rows": rows}],
    }


def _pair():
    cases = [_case("regression"), _case("tie"), _case("improvement")]
    baseline = _evaluation("baseline-id", "Baseline", [
        _row(cases[0], "old regression response", True),
        _row(cases[1], "same response", True),
        _row(cases[2], "old failing response", False),
    ], model="baseline-model")
    candidate = _evaluation("candidate-id", "Candidate", [
        _row(cases[0], "candidate regression response", False),
        _row(cases[1], "same response", True),
        _row(cases[2], "new passing response", True),
    ], model="candidate-model")
    return cases, baseline, candidate


def test_create_persists_and_reloads_only_regressions_with_fixed_snapshots(tmp_path):
    cases, baseline, candidate = _pair()
    store = RegressionSuiteStore(tmp_path)

    created = store.create("  release check  ", baseline, candidate)

    assert created["name"] == "release check"
    assert created["case_count"] == 1
    assert [case["case_id"] for case in created["cases"]] == ["regression"]
    saved_case = created["cases"][0]
    assert saved_case["case"] == cases[0]
    assert saved_case["input"] == cases[0]["input"]
    assert saved_case["tags"] == cases[0]["tags"]
    assert saved_case["baseline_response"] == "old regression response"
    assert saved_case["candidate_response"] == "candidate regression response"
    assert saved_case["baseline_score"] == 100
    assert saved_case["candidate_score"] == 0
    assert created["baseline_snapshot"]["variants"][0]["rows"] == [
        baseline["variants"][0]["rows"][0]
    ]

    baseline["variants"][0]["rows"][0]["case"]["input"]["prompt"] = "changed later"
    created["baseline_snapshot"]["variants"][0]["rows"][0]["response"] = "changed in memory"
    reloaded = RegressionSuiteStore(tmp_path).get(created["id"])

    assert reloaded is not None
    assert reloaded["baseline_snapshot"]["variants"][0]["rows"][0]["case"] == cases[0]
    assert reloaded["baseline_snapshot"]["variants"][0]["rows"][0]["response"] == "old regression response"
    listed = store.list()
    assert len(listed) == 1
    assert listed[0]["id"] == created["id"]
    assert "cases" not in listed[0]
    assert json.loads((tmp_path / "regression-suites" / f"{created['id']}.json").read_text(encoding="utf-8"))["id"] == created["id"]


def test_create_validates_requested_cases_and_duplicate_suite_names(tmp_path):
    _, baseline, candidate = _pair()
    store = RegressionSuiteStore(tmp_path)

    selected = store.create("selected", baseline, candidate, ["regression"])
    assert [case["case_id"] for case in selected["cases"]] == ["regression"]
    with pytest.raises(ValueError, match="not regressions"):
        store.create("not-regression", baseline, candidate, ["improvement"])
    with pytest.raises(ValueError, match="duplicates"):
        store.create("duplicate-cases", baseline, candidate, ["regression", "regression"])
    with pytest.raises(ValueError, match="at least one"):
        store.create("empty-cases", baseline, candidate, [])
    with pytest.raises(ValueError, match="already exists"):
        store.create("selected", baseline, candidate)


def test_record_run_uses_the_saved_baseline_and_persists_run_details(tmp_path):
    _, baseline, candidate = _pair()
    store = RegressionSuiteStore(tmp_path)
    suite = store.create("release check", baseline, candidate)
    rerun = _evaluation("rerun-id", "Rerun", [
        _row(_case("regression"), "rerun response", False),
        _row(_case("tie"), "tie response", True),
        _row(_case("improvement"), "improved response", True),
    ], model="rerun-model")

    updated = store.record_run(suite["id"], rerun, None)

    latest_run = updated["latest_run"]
    assert latest_run["evaluation_id"] == "rerun-id"
    assert latest_run["variant_name"] == "Rerun prompt"
    assert latest_run["model"] == "rerun-model"
    assert latest_run["recorded_at"]
    assert latest_run["cases"] == [{
        "case_id": "regression",
        "input": {"prompt": "question regression"},
        "tags": ["invoice", "regression"],
        "baseline_response": "old regression response",
        "candidate_response": "rerun response",
        "baseline_score": 100.0,
        "candidate_score": 0.0,
        "score_delta": -100.0,
        "status": "退步",
        "baseline_metadata": {
            "evaluation_id": "baseline-id",
            "run_name": "Baseline",
            "variant_name": "Baseline prompt",
            "error": None,
        },
        "candidate_metadata": {
            "evaluation_id": "rerun-id",
            "run_name": "Rerun",
            "variant_name": "Rerun prompt",
            "error": None,
        },
    }]
    reloaded = RegressionSuiteStore(tmp_path).get(suite["id"])
    assert reloaded["latest_run"] == latest_run


def test_get_and_record_run_reject_malformed_suite_ids(tmp_path):
    store = RegressionSuiteStore(tmp_path)

    with pytest.raises(ValueError, match="must be a UUID"):
        store.get("not-a-uuid")
    with pytest.raises(ValueError, match="must be a UUID"):
        store.record_run("NOT-A-UUID", {}, None)
