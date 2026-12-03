"""Optional browser check against a running Prompt Arena and a real model."""

import argparse
import json
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--url", default="http://127.0.0.1:8000")
parser.add_argument("--output", type=Path, default=Path(".prompt-arena/browser-smoke"))
parser.add_argument("--timeout", type=int, default=1800, help="Maximum model-run seconds")
args = parser.parse_args()
args.output.mkdir(parents=True, exist_ok=True)

with sync_playwright() as playwright:
    browser = playwright.chromium.launch()
    page = browser.new_page(viewport={"width": 1440, "height": 1000}, accept_downloads=True)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(args.url)
    expect(page.locator(".variant-card")).to_have_count(2)
    cases = page.locator('#case-list input[type="checkbox"]')
    case_count = cases.count()
    assert case_count > 0, "No cases loaded; use the bundled example configuration"
    for checkbox in cases.all():
        checkbox.check()
    for card, name in zip(page.locator(".variant-card").all(), ("Extract Concise", "Extract Careful")):
        card.locator(".template-select").select_option(label=name)
        card.locator(".variant-name").fill(name)
    with page.expect_response(lambda response: response.request.method == "POST"
                              and response.url.endswith("/api/evaluations"),
                              timeout=args.timeout * 1000) as completed:
        page.locator("#run-button").click()
    response = completed.value
    assert response.status == 201, response.text()
    result = response.json()
    assert result["case_count"] == case_count and len(result["variants"]) == 2
    for variant in result["variants"]:
        assert len(variant["rows"]) == case_count
        for row in variant["rows"]:
            assert not row.get("error"), row
            assert row["response"].strip() and isinstance(row["latency_ms"], (int, float)), row
            assert row["latency_ms"] >= 0 and row["checks"], row
    expect(page.locator("#results-section")).to_be_visible()
    expect(page.locator(".leader-row")).to_have_count(2)
    inspected = []
    for first_row in result["variants"][0]["rows"]:
        case_id = first_row["case_id"]
        page.locator("#inspect-case").select_option(case_id)
        page.locator("#inspect-context summary").click()
        expect(page.locator("#inspect-context pre")).to_have_count(2)
        expect(page.locator("#inspect-context pre").first).to_have_text(json.dumps(first_row["input"], ensure_ascii=False, indent=2))
        expect(page.locator(".answer-card")).to_have_count(2)
        rows = [next(row for row in variant["rows"] if row["case_id"] == case_id)
                for variant in result["variants"]]
        for card, row in zip(page.locator(".answer-card").all(), rows):
            assert card.locator(":scope > .response").text_content() == row["response"]
            expect(card.locator(".check-line")).to_have_count(len(row["checks"]))
            expect(card.locator(".check-line.fail")).to_have_count(sum(not check["passed"] for check in row["checks"]))
        inspected.append(case_id)
    with page.expect_download() as downloaded:
        page.locator("#export-link").click()
    report = args.output / "report.html"
    downloaded.value.save_as(report)
    report_page = page.context.new_page()
    report_page.goto(report.resolve().as_uri())
    expect(report_page.locator("h1")).to_have_text("Prompt Arena results")
    expect(report_page.locator("article")).to_have_count(case_count * 2)
    report_page.close()
    page.goto(args.url.rstrip("/") + "/")
    page.locator("#saved-evaluation").select_option(result["id"])
    page.locator("#load-evaluation").click()
    expect(page.locator("#results-section")).to_be_visible()
    expect(page.locator("#export-link")).to_have_attribute("href", f"/api/evaluations/{result['id']}/report.html")
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), "Mobile layout overflows"
    page.screenshot(path=str(args.output / "mobile.png"), full_page=True)
    assert not errors, errors
    summary = {key: result[key] for key in ("id", "created_at", "model", "provider", "case_count", "leaderboard")}
    summary.update(inspected_cases=inspected, saved_run_reopened=True, mobile_width=390, report=str(report))
    for filename, data in (("summary.json", summary), ("evaluation.json", result)):
        (args.output / filename).write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    browser.close()
print(json.dumps(summary, ensure_ascii=False, indent=2))
