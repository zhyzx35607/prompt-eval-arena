"""用本地 Chromium 验证同次评测中的提示词回归比较。"""

import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from http.server import ThreadingHTTPServer
from urllib.parse import urlencode


ROOT = Path(__file__).resolve().parents[1]
EVALUATION_PATH = ROOT / "examples" / "blind_judging" / "3f91b27a-6d2f-47ce-82f8-1b8dbcc3a641.json"
sys.path.insert(0, str(ROOT / "src"))

from prompt_arena.runner import EvaluationRunner
from prompt_arena.server import create_handler, load_config


def main() -> int:
    try:
        from playwright.sync_api import expect, sync_playwright
    except ImportError as error:
        raise SystemExit("此烟测需要已安装的 Playwright Python 包") from error

    evaluation = json.loads(EVALUATION_PATH.read_text(encoding="utf-8"))
    baseline_name, candidate_name = [variant["name"] for variant in evaluation["variants"]]
    case_ids_by_variant = [
        [row["case_id"] for row in variant["rows"]]
        for variant in evaluation["variants"]
    ]
    assert case_ids_by_variant[0] == case_ids_by_variant[1], case_ids_by_variant
    expected_case_id = "invoice-example-3"
    page_errors = []
    console_errors = []
    http_errors = []
    original_directory = Path.cwd()
    os.chdir(ROOT)

    with TemporaryDirectory(prefix="prompt-comparison-smoke-") as temporary_directory:
        temporary_path = Path(temporary_directory)
        config, _ = load_config(ROOT / "examples" / "ollama.yaml")
        config["storage_path"] = temporary_path / "results"
        config["failure_workbench_path"] = temporary_path / "failure-workbench"
        runner = EvaluationRunner(config, [], config["storage_path"])
        server = ThreadingHTTPServer(("127.0.0.1", 0), create_handler(config, runner))
        server_thread = Thread(target=server.serve_forever, daemon=True)
        server_thread.start()
        base_url = f"http://127.0.0.1:{server.server_port}"

        try:
            with sync_playwright() as playwright:
                executable_path = Path(playwright.chromium.executable_path)
                if not executable_path.is_file():
                    raise RuntimeError(
                        f"本地 Chromium 不存在：{executable_path}；请预装浏览器，不要在烟测中下载"
                    )
                browser = playwright.chromium.launch(
                    executable_path=str(executable_path), headless=True
                )
                try:
                    context = browser.new_context(viewport={"width": 1440, "height": 1000})

                    def monitor_page(page) -> None:
                        page.on("pageerror", lambda error: page_errors.append(str(error)))
                        page.on("console", lambda message: console_errors.append(message.text)
                                if message.type == "error" else None)
                        page.on("response", lambda response: http_errors.append(
                            f"{response.status} {response.url}"
                        ) if response.status >= 500 else None)

                    context.on("page", monitor_page)
                    page = context.new_page()
                    monitor_page(page)

                    imported = page.request.post(
                        f"{base_url}/api/experiment-compare/import",
                        data={"evaluation": evaluation},
                    )
                    assert imported.status in {200, 201}, imported.text()
                    assert imported.json()["id"] == evaluation["id"]
                    stored_path = config["storage_path"] / f"{evaluation['id']}.json"
                    original_bytes = stored_path.read_bytes()

                    api_evaluations = f"{base_url}/api/evaluations"
                    history_before = page.request.get(api_evaluations)
                    assert history_before.ok, history_before.text()
                    assert evaluation["id"] in {item["id"] for item in history_before.json()}
                    comparison_url = (
                        f"{api_evaluations}/{evaluation['id']}/prompt-comparison?"
                        + urlencode({"baseline": baseline_name, "candidate": candidate_name})
                    )
                    comparison_response = page.request.get(comparison_url)
                    assert comparison_response.ok, comparison_response.text()
                    comparison = comparison_response.json()
                    assert comparison["summary"] == {
                        "regression": 1,
                        "improvement": 0,
                        "unchanged": 2,
                        "unavailable": 0,
                    }, comparison["summary"]
                    score_changes = [
                        {
                            "case_id": case["case_id"],
                            "baseline_score": case["baseline_score"],
                            "candidate_score": case["candidate_score"],
                            "change": case["change"],
                            "status": case["status"],
                        }
                        for case in comparison["cases"]
                    ]
                    assert score_changes == [
                        {
                            "case_id": "invoice-example-1",
                            "baseline_score": 100.0,
                            "candidate_score": 100.0,
                            "change": 0.0,
                            "status": "unchanged",
                        },
                        {
                            "case_id": "invoice-example-2",
                            "baseline_score": 100.0,
                            "candidate_score": 100.0,
                            "change": 0.0,
                            "status": "unchanged",
                        },
                        {
                            "case_id": expected_case_id,
                            "baseline_score": 100.0,
                            "candidate_score": 80.0,
                            "change": -20.0,
                            "status": "regression",
                        },
                    ], score_changes
                    regressions = [case for case in comparison["cases"] if case["change"] < 0]
                    assert [case["case_id"] for case in regressions] == [expected_case_id], regressions

                    page.goto(base_url + "/", wait_until="load")
                    expect(page.locator("#saved-evaluation")).to_be_visible()
                    page.locator("#saved-evaluation").select_option(evaluation["id"])
                    page.locator("#load-evaluation").click()
                    expect(page.locator("#prompt-comparison")).to_be_visible()
                    page.locator("#prompt-baseline").select_option(label=baseline_name)
                    page.locator("#prompt-candidate").select_option(label=candidate_name)
                    expect(page.locator("#prompt-comparison-summary")).to_contain_text("1")
                    page.locator("#prompt-regressions-only").check()
                    comparison_cases = page.locator("#prompt-comparison-cases .comparison-case")
                    expect(comparison_cases).to_have_count(1)
                    regression_card = comparison_cases.first
                    expect(regression_card).to_contain_text(expected_case_id)
                    expect(regression_card).to_contain_text("回归")

                    detail_link = regression_card.locator("a[href*='case_id=']")
                    detail_button = regression_card.locator("button[data-case-id]")
                    if detail_link.count():
                        href = detail_link.first.get_attribute("href")
                        if detail_link.first.get_attribute("target") == "_blank":
                            with page.expect_popup() as popup_info:
                                detail_link.first.click()
                            detail_page = popup_info.value
                        else:
                            detail_link.first.click()
                            detail_page = page
                    elif detail_button.count():
                        detail_button.first.click()
                        detail_page = page
                    else:
                        raise AssertionError("退步样本卡片没有打开评测详情的操作")

                    expect(detail_page.locator("#inspect-case")).to_have_value(expected_case_id)
                    expect(detail_page.locator("#answer-grid")).to_contain_text("due_date")
                    expect(detail_page.locator("#answer-grid")).to_contain_text("未通过")

                    if detail_page is not page:
                        detail_page.close()
                    page.reload(wait_until="load")
                    page.locator("#saved-evaluation").select_option(evaluation["id"])
                    page.locator("#load-evaluation").click()
                    expect(page.locator("#prompt-comparison")).to_be_visible()
                    page.locator("#prompt-baseline").select_option(label=baseline_name)
                    page.locator("#prompt-candidate").select_option(label=candidate_name)
                    page.locator("#prompt-regressions-only").check()
                    expect(page.locator("#prompt-comparison-cases .comparison-case")).to_have_count(1)

                    history_after = page.request.get(api_evaluations)
                    assert history_after.ok, history_after.text()
                    assert evaluation["id"] in {item["id"] for item in history_after.json()}
                    saved_evaluation = page.request.get(f"{api_evaluations}/{evaluation['id']}")
                    assert saved_evaluation.ok, saved_evaluation.text()
                    saved_payload = saved_evaluation.json()
                    assert saved_payload["id"] == evaluation["id"]
                    assert [variant["name"] for variant in saved_payload["variants"]] == [
                        variant["name"] for variant in evaluation["variants"]
                    ]
                    assert stored_path.read_bytes() == original_bytes
                    assert not page_errors, page_errors
                    assert not console_errors, console_errors
                    assert not http_errors, http_errors

                    result = {
                        "result": "通过",
                        "evaluation_id": evaluation["id"],
                        "application_entry": "真实 Web 服务路由与 Chromium 页面",
                        "sample_file": EVALUATION_PATH.relative_to(ROOT).as_posix(),
                        "aligned_case_ids": case_ids_by_variant[0],
                        "variants": [baseline_name, candidate_name],
                        "score_changes": score_changes,
                        "summary": comparison["summary"],
                        "matched_cases": len(comparison["cases"]),
                        "regressions": [case["case_id"] for case in regressions],
                        "regression_detail": "已打开并检查失败评分项",
                        "history_after_reload": "已保留且评测文件未变更",
                        "model_calls": 0,
                        "page_errors": page_errors,
                        "console_errors": console_errors,
                        "http_5xx": http_errors,
                    }
                    print(json.dumps(result, ensure_ascii=False, indent=2))
                finally:
                    browser.close()
        finally:
            server.shutdown()
            server.server_close()
            server_thread.join(timeout=5)
            os.chdir(original_directory)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
