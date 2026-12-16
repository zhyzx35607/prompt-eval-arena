import csv
from io import StringIO

from prompt_eval_arena.regression_report import build_report, filter_cases, render_csv


def test_regressions_only_includes_missing_previously_passed_cases():
    baseline = {
        "variants": [{
            "name": "baseline",
            "rows": [
                {
                    "case_id": "previously-passed",
                    "case": {"id": "previously-passed", "checks": [{"type": "exact"}]},
                    "response": "pass",
                    "passed": True,
                    "checks": [{"type": "exact", "passed": True}],
                },
                {
                    "case_id": "previously-failed",
                    "case": {"id": "previously-failed", "checks": [{"type": "exact"}]},
                    "response": "fail",
                    "passed": False,
                    "checks": [{"type": "exact", "passed": False}],
                },
            ],
        }],
    }
    candidate = {"variants": [{"name": "candidate", "rows": []}]}

    report = build_report(baseline, candidate)

    assert [case["case_id"] for case in filter_cases(report, regressions_only=True)] == [
        "previously-passed"
    ]
    cases = {case["case_id"]: case for case in report["cases"]}
    assert all(case["status"] == "missing_candidate" for case in cases.values())
    assert cases["previously-passed"]["is_regression"] is True
    assert cases["previously-failed"]["is_regression"] is False
    assert report["counts"]["regressions"] == 1
    assert report["counts"]["missing_candidates"] == 2
    rows = list(csv.DictReader(StringIO(render_csv(report, regressions_only=True))))
    assert [row["案例 ID"] for row in rows] == ["previously-passed"]
    assert rows[0]["变化"] == "新版缺失"
