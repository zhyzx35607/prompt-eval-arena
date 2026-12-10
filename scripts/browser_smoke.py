"""Optional browser check against a running Prompt Arena and a real model."""

import argparse
import json
from pathlib import Path
import uuid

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
    report_variants = page.locator('#report-variant-options input[type="checkbox"]')
    expect(report_variants).to_have_count(2)
    for checkbox in report_variants.all():
        expect(checkbox).to_be_checked()
    with page.expect_popup() as viewed:
        page.locator("#view-report-link").click()
    preview = viewed.value
    expect(preview.locator("h1")).to_have_text("模型评测对比报告")
    preview.close()
    with page.expect_download() as downloaded:
        page.locator("#download-report-link").click()
    report = args.output / "report.html"
    downloaded.value.save_as(report)
    report_page = page.context.new_page()
    report_page.goto(report.resolve().as_uri())
    expect(report_page.locator("h1")).to_have_text("模型评测对比报告")
    expect(report_page.locator("section")).to_have_count(2)
    expect(report_page.locator(".case")).to_have_count(case_count * 2)
    for index, variant in enumerate(result["variants"]):
        section = report_page.locator("section").nth(index)
        expect(section.locator("h2")).to_have_text(variant["name"])
        expect(section).to_contain_text(variant["model"])
        for case_index, row in enumerate(variant["rows"]):
            case = section.locator(".case").nth(case_index)
            expect(case.locator("summary")).to_contain_text("通过" if row["passed"] else "未通过")
            expect(case).to_contain_text(f"{row['latency_ms']} 毫秒")
            expect(case.locator("pre").nth(1)).to_have_text(row["response"])
            expect(case.locator("ul li")).to_have_count(len(row["checks"]))
            for check in row["checks"]:
                expect(case.locator("ul li")).to_contain_text(check["detail"])
    report_rows = [row for variant in result["variants"] for row in variant["rows"]]
    search_case_id = str(report_rows[0]["case_id"])
    report_page.locator("#sample-search").fill(search_case_id)
    visible_cases = report_page.locator(".case:visible")
    searched_rows = [row for row in report_rows if str(row["case_id"]) == search_case_id]
    expect(visible_cases).to_have_count(len(searched_rows))
    assert visible_cases.evaluate_all("cases => cases.map(caseRow => caseRow.dataset.caseId)") == [
        str(row["case_id"]) for row in searched_rows
    ]
    report_page.locator("#sample-search").fill("")
    for outcome, passed in (("pass", True), ("fail", False)):
        report_page.locator("#sample-outcome").select_option(outcome)
        matching_rows = [row for row in report_rows if row["passed"] is passed]
        expect(report_page.locator(".case:visible")).to_have_count(len(matching_rows))
        visible_outcomes = report_page.locator(".case:visible").evaluate_all(
            "cases => cases.map(caseRow => [caseRow.dataset.caseId, caseRow.dataset.outcome])"
        )
        assert sorted(visible_outcomes) == sorted(
            (str(row["case_id"]), outcome) for row in matching_rows
        )
    report_page.locator("#sample-outcome").select_option("all")
    report_page.emulate_media(media="print")
    expect(report_page.locator(".configuration dl").first).to_be_visible()
    for case in report_page.locator(".case").all():
        expect(case.locator(".grid")).to_be_visible()
        expect(case.locator("ul")).to_be_visible()
    printable = args.output / "report.pdf"
    report_page.pdf(path=str(printable), print_background=True)
    assert printable.read_bytes().startswith(b"%PDF-"), "Chromium did not create a printable report"
    report_page.emulate_media(media="screen")
    report_page.close()
    page.goto(args.url.rstrip("/") + "/")
    page.locator("#saved-evaluation").select_option(result["id"])
    page.locator("#load-evaluation").click()
    expect(page.locator("#results-section")).to_be_visible()
    expect(page.locator("#download-report-link")).to_have_attribute(
        "href", f"/api/evaluations/{result['id']}/report.html?variant=Extract+Concise&variant=Extract+Careful&download=1",
    )
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), "Mobile layout overflows"
    page.screenshot(path=str(args.output / "mobile.png"), full_page=True)

    source_row = result["variants"][0]["rows"][0]
    source_case_id = source_row["case_id"]
    page.locator("#inspect-case").select_option(source_case_id)
    page.locator(".add-case-button").first.click()
    expect(page.locator("#case-editor")).to_be_visible()
    expect(page.locator("#editor-expected")).to_have_value(source_row["response"])
    expect(page.locator("#editor-input")).to_have_value(json.dumps(source_row["input"], ensure_ascii=False, indent=2))

    tag = f"browser-smoke-{uuid.uuid4().hex[:8]}"
    page.locator("#editor-name").fill("Live response regression")
    page.locator("#editor-input").fill(json.dumps({"text": "Reply with exactly this word and no punctuation: ORBIT"}))
    page.locator("#editor-expected").fill("ORBIT")
    page.locator("#editor-tags").fill(tag)
    page.locator("#save-case").click()
    expect(page.locator("#case-editor")).to_be_hidden()
    created_cases = page.request.get(args.url.rstrip("/") + "/api/cases").json()
    created_case = next(case for case in created_cases if case.get("name") == "Live response regression")
    assert created_case["input"] == {"text": "Reply with exactly this word and no punctuation: ORBIT"}
    assert created_case["expected"] == "ORBIT"
    assert created_case["checks"][0] == {"type": "exact", "value": "ORBIT"}
    assert created_case["tags"] == [tag]
    assert created_case["source"]["case_id"] == source_case_id

    page.locator(f'#tag-filter input[value="{tag}"]').check()
    expect(page.locator('#case-list input[type="checkbox"]')).to_have_count(1)
    for card in page.locator(".variant-card").all():
        card.locator(".variant-prompt").fill("{{input.text}}")
    with page.expect_response(lambda response: response.request.method == "POST"
                              and response.url.endswith("/api/evaluations"),
                              timeout=args.timeout * 1000) as tagged_completed:
        page.locator("#run-button").click()
    tagged_response = tagged_completed.value
    assert tagged_response.status == 201, tagged_response.text()
    tagged_result = tagged_response.json()
    assert tagged_result["case_count"] == 1
    assert tagged_result["selected_case_ids"] == [created_case["id"]]
    assert tagged_result["selected_tags"] == [tag]
    assert all(not row.get("error") and row["passed"]
               for variant in tagged_result["variants"] for row in variant["rows"]), tagged_result

    assert not errors, errors
    summary = {key: result[key] for key in ("id", "created_at", "model", "provider", "case_count", "leaderboard")}
    summary.update(inspected_cases=inspected, saved_run_reopened=True, mobile_width=390, report=str(report),
                   print_pdf=str(printable),
                   source_case_id=source_case_id, created_case_id=created_case["id"], edited_input=created_case["input"],
                   edited_expected=created_case["expected"], tagged_evaluation_id=tagged_result["id"],
                   tagged_case_ids=tagged_result["selected_case_ids"], tagged_passed=True)
    for filename, data in (("summary.json", summary), ("evaluation.json", result),
                           ("tagged-evaluation.json", tagged_result)):
        (args.output / filename).write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    browser.close()
print(json.dumps(summary, ensure_ascii=False, indent=2))
