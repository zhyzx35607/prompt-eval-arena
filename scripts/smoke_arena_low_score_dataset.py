"""Exercise low-score case selection and JSONL download through Chromium."""

import copy
import json
import shutil
import sys
import tempfile
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import yaml
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from prompt_arena.runner import EvaluationRunner, load_cases
from prompt_arena.server import create_handler, load_config

EXAMPLE = ROOT / "examples/low_score_dataset"
EVALUATION_ID = "22222222-3333-4444-8555-666666666666"
BASELINE_VARIANT = "Synthetic prompt"
HIGH_SCORING_VARIANT = "High-scoring prompt"


def high_scoring_variant_rows(source_rows: list[dict]) -> list[dict]:
    rows = []
    for source_row in source_rows:
        row = copy.deepcopy(source_row)
        case_checks = row["case"]["checks"]
        passed = not bool(row.get("error"))
        row["checks"] = [
            {
                **check,
                "passed": passed,
                "detail": "synthetic high-scoring variant",
            }
            for check in case_checks
        ]
        row["passed"] = passed
        if passed:
            row["response"] = row["case"]["expected"]
        rows.append(row)
    return rows


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="arena-low-score-dataset-smoke-") as scratch:
        scratch_path = Path(scratch)
        cases_path = scratch_path / "cases.jsonl"
        shutil.copyfile(EXAMPLE / "cases.jsonl", cases_path)
        source_cases = [json.loads(line) for line in cases_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        source_cases_by_id = {case["id"]: case for case in source_cases}

        storage_path = scratch_path / "results"
        storage_path.mkdir()
        evaluation_path = storage_path / f"{EVALUATION_ID}.json"
        shutil.copyfile(EXAMPLE / "saved-results" / evaluation_path.name, evaluation_path)
        evaluation = json.loads(evaluation_path.read_text(encoding="utf-8"))
        baseline_variant = evaluation["variants"][0]
        added_rows = high_scoring_variant_rows(baseline_variant["rows"])
        assert {row["case_id"] for row in added_rows} == set(source_cases_by_id)
        assert len({row["case_id"] for row in added_rows}) == len(added_rows)
        assert all(isinstance(row.get("passed"), bool) for row in added_rows)
        assert all(
            isinstance(check.get("passed"), bool)
            for row in added_rows
            for check in row["checks"]
        )
        evaluation["variants"].append({
            "name": HIGH_SCORING_VARIANT,
            "template": "Return the expected answer: {{input.text}}",
            "passed_cases": sum(row["passed"] for row in added_rows),
            "case_count": len(added_rows),
            "pass_rate": sum(row["passed"] for row in added_rows) / len(added_rows),
            "check_pass_rate": (
                sum(check["passed"] for row in added_rows for check in row["checks"])
                / sum(len(row["checks"]) for row in added_rows)
            ),
            "avg_latency_ms": 1.0,
            "rows": added_rows,
        })
        evaluation["leaderboard"].append({
            "name": HIGH_SCORING_VARIANT,
            "passed_cases": sum(row["passed"] for row in added_rows),
            "case_count": len(added_rows),
            "pass_rate": sum(row["passed"] for row in added_rows) / len(added_rows),
            "check_pass_rate": (
                sum(check["passed"] for row in added_rows for check in row["checks"])
                / sum(len(row["checks"]) for row in added_rows)
            ),
            "avg_latency_ms": 1.0,
        })
        evaluation_path.write_text(
            json.dumps(evaluation, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

        config_path = scratch_path / "prompt-arena.yaml"
        config_path.write_text(yaml.safe_dump({
            "cases": str(cases_path),
            "templates_dir": str(EXAMPLE),
            "conversation_scenarios_dir": str(scratch_path / "no-scenarios"),
            "storage_dir": str(storage_path),
            "provider": {
                "type": "openai-compatible",
                "base_url": "http://127.0.0.1:9/v1",
                "model": "arena-low-score-dataset-smoke",
                "temperature": 0,
                "timeout": 1,
            },
        }), encoding="utf-8")

        config, _ = load_config(config_path)
        runner = EvaluationRunner(config, load_cases(cases_path), config["storage_path"])
        app = ThreadingHTTPServer(("127.0.0.1", 0), create_handler(config, runner))
        app_thread = Thread(target=app.serve_forever, daemon=True)
        app_thread.start()
        base_url = f"http://127.0.0.1:{app.server_port}"
        browser_errors = []

        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                try:
                    page = browser.new_page(viewport={"width": 1440, "height": 1000})
                    page.on("pageerror", lambda error: browser_errors.append(str(error)))
                    page.goto(f"{base_url}/#evaluation={EVALUATION_ID}")
                    expect(page.locator("#results-section")).to_be_visible()

                    threshold = page.locator("#low-score-threshold")
                    threshold.fill("50")
                    expect(threshold).to_have_value("50")
                    count = page.locator("#low-score-case-count")
                    case_list = page.locator("#low-score-case-list")
                    download_button = page.locator("#download-low-score-cases")
                    expect(count).to_have_text("2")
                    expect(case_list).to_contain_text("low-score")
                    expect(case_list).to_contain_text("boundary-50")
                    for excluded_case_id in ("high-score", "unscored", "execution-error"):
                        expect(case_list).not_to_contain_text(excluded_case_id)

                    variant_select = page.locator("#failed-case-export-variant")
                    variant_select.select_option(label=BASELINE_VARIANT)
                    expect(count).to_have_text("2")
                    variant_select.select_option(label=HIGH_SCORING_VARIANT)
                    expect(count).to_have_text("0")
                    expect(page.locator("#low-score-export-empty")).to_be_visible()
                    expect(download_button).to_be_disabled()

                    variant_select.select_option(label="全部版本")
                    expect(count).to_have_text("2")
                    expect(download_button).to_be_enabled()
                    threshold.fill("49.9")
                    expect(count).to_have_text("1")
                    expect(case_list).to_contain_text("low-score")
                    expect(case_list).not_to_contain_text("boundary-50")
                    threshold.fill("50")
                    expect(count).to_have_text("2")

                    with page.expect_download() as download_info:
                        download_button.click()
                    download = download_info.value
                    downloaded_path = download.path()
                    exported_cases = [
                        json.loads(line)
                        for line in Path(downloaded_path).read_text(encoding="utf-8").splitlines()
                        if line.strip()
                    ]
                    assert [case["id"] for case in exported_cases] == ["low-score", "boundary-50"]
                    assert exported_cases == [
                        source_cases_by_id["low-score"],
                        source_cases_by_id["boundary-50"],
                    ]
                    assert all("checks" in case and "tags" in case for case in exported_cases)
                    assert browser_errors == [], browser_errors

                    print(json.dumps({
                        "evaluation_id": EVALUATION_ID,
                        "baseline_variant": BASELINE_VARIANT,
                        "added_variant": HIGH_SCORING_VARIANT,
                        "threshold_50_case_ids": [case["id"] for case in exported_cases],
                        "threshold_49_9_case_ids": ["low-score"],
                        "downloaded_case_count": len(exported_cases),
                        "page_errors": browser_errors,
                    }, ensure_ascii=False, indent=2))
                finally:
                    browser.close()
        finally:
            app.shutdown()
            app.server_close()
            app_thread.join(timeout=2)


if __name__ == "__main__":
    main()
