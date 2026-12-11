"""通过真实模型和 Chromium 验证逐样本 A/B 审阅闭环。"""

import json
import os
import sys
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from prompt_arena.cli import ChineseArgumentParser
from prompt_arena.runner import EvaluationRunner, load_cases
from prompt_arena.server import create_handler, load_config


def main() -> int:
    parser = ChineseArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=ROOT / "examples/openai-compatible.yaml",
                        help="真实模型服务配置文件")
    parser.add_argument("--model", help="覆盖配置中的模型名称")
    parser.add_argument("--case-count", type=int, default=3, help="同一数据集的评测样本数，至少三条")
    parser.add_argument("--timeout", type=int, default=900, help="等待真实评测完成的最长秒数")
    parser.add_argument("--output", type=Path, default=ROOT / ".prompt-arena/side-by-side-smoke",
                        help="工作区内的结果和截图目录")
    args = parser.parse_args()
    if args.case_count < 3:
        parser.error("至少评测三条样本，分别验证 A 更好、持平和 B 更好")
    output = args.output.resolve()
    if not output.is_relative_to(ROOT):
        parser.error("输出目录必须位于仓库工作区内")

    try:
        from playwright.sync_api import expect, sync_playwright
    except ImportError:
        parser.error("请先安装 Playwright 和 Chromium，具体命令见 README 的开发检查部分")

    os.chdir(ROOT)
    config, _ = load_config(args.config.resolve())
    if args.model:
        config["provider"]["model"] = args.model
    cases = [case for case in load_cases(config["cases_path"])
             if case.get("case_type") != "multiturn" and not case.get("image")][:args.case_count]
    if len(cases) != args.case_count:
        parser.error("配置的数据集没有足够的纯文本样本")
    output.mkdir(parents=True, exist_ok=True)
    cases_path = output / "cases.jsonl"
    cases_path.write_text("".join(json.dumps(case, ensure_ascii=False) + "\n" for case in cases),
                          encoding="utf-8")
    config["cases_path"] = cases_path
    config["storage_path"] = output / "results"
    config["failure_workbench_path"] = output / "failure-workbench"
    runner = EvaluationRunner(config, cases, config["storage_path"])
    server = ThreadingHTTPServer(("127.0.0.1", 0), create_handler(config, runner))
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"

    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            context = browser.new_context(viewport={"width": 1440, "height": 1100})
            workbench = context.new_page()
            workbench.goto(base_url)
            expect(workbench.locator("#case-list input[type=checkbox]")).to_have_count(len(cases))
            for checkbox in workbench.locator("#case-list input[type=checkbox]").all():
                checkbox.check()
            cards = workbench.locator("#variants .variant-card")
            expect(cards).to_have_count(2)
            prompts = (
                "请直接提取输入中最重要的信息，用简洁 JSON 回答，不要解释。输入：{{input}}",
                "请仔细阅读输入，完整保留关键字段并统一日期格式，仅输出 JSON。输入：{{input}}",
            )
            for index, prompt in enumerate(prompts):
                cards.nth(index).locator(".variant-name").fill(f"烟测版本 {'AB'[index]}")
                cards.nth(index).locator(".variant-prompt").fill(prompt)
            with workbench.expect_response(
                lambda response: response.url == base_url + "/api/evaluations"
                and response.request.method == "POST", timeout=args.timeout * 1000,
            ) as completed:
                workbench.locator("#run-button").click()
            response = completed.value
            assert response.ok, f"真实评测失败：HTTP {response.status}"
            evaluation = response.json()
            assert len(evaluation["variants"]) == 2
            for variant in evaluation["variants"]:
                assert len(variant["rows"]) == len(cases)
                for row in variant["rows"]:
                    assert not row.get("error"), f"样本 {row['case_id']} 的真实模型调用失败"
                    assert row["response"].strip(), f"样本 {row['case_id']} 的真实回答为空"
                    assert row["checks"], "真实评测没有保存自动评分"
            expect(workbench.locator("#side-by-side-summary-panel")).to_be_visible()
            expect(workbench.locator("#side-by-side-start")).to_have_attribute("href", "/side-by-side-review?" +
                workbench.locator("#side-by-side-start").get_attribute("href").split("?", 1)[1])
            review = context.new_page()
            review.goto(base_url + workbench.locator("#side-by-side-start").get_attribute("href"))
            expect(review.locator("#review-workspace")).to_be_visible()
            expect(review.locator("#summary-total")).to_have_text(str(len(cases)))
            by_variant = [{row["case_id"]: row for row in variant["rows"]}
                          for variant in evaluation["variants"]]
            chosen = {}
            counts = {"a": 0, "tie": 0, "b": 0}

            def check_totals() -> None:
                for choice, count in counts.items():
                    expect(review.locator(f"#summary-{choice}")).to_have_text(str(count))
                expect(review.locator("#summary-reviewed")).to_have_text(str(sum(counts.values())))
                expect(workbench.locator("#side-by-side-summary strong")).to_have_text([
                    str(counts["a"]), str(counts["tie"]), str(counts["b"]),
                    f"{sum(counts.values())} / {len(cases)}",
                ])

            for choice in ("a", "tie", "b"):
                case_id = review.locator("#sample-select").input_value()
                assert case_id not in chosen, "保存后未前进到下一条未审阅样本"
                row_a, row_b = [rows[case_id] for rows in by_variant]
                expected_input = row_a["input"]
                expect(review.locator("#sample-input")).to_have_text(
                    expected_input if isinstance(expected_input, str)
                    else json.dumps(expected_input, ensure_ascii=False, indent=2))
                for label, row in (("a", row_a), ("b", row_b)):
                    expect(review.locator(f"#answer-{label}")).to_have_text(row["response"])
                    passed = sum(bool(check["passed"]) for check in row["checks"])
                    expect(review.locator(f"#score-{label}")).to_contain_text(
                        f"自动评分 {passed} / {len(row['checks'])}")
                review.locator(f'[data-choice="{choice}"]').click()
                chosen[case_id] = choice
                counts[choice] += 1
                check_totals()
                if len(chosen) < len(cases):
                    expect(review.locator("#sample-select")).not_to_have_value(case_id)

            review.screenshot(path=str(output / "three-preferences.png"), full_page=True)
            tie_case = next(case_id for case_id, choice in chosen.items() if choice == "tie")
            review.locator("#sample-select").select_option(tie_case)
            review.locator('[data-choice="a"]').click()
            counts.update(a=2, tie=0)
            check_totals()
            review.locator("#sample-select").select_option(tie_case)
            review.locator('[data-choice="tie"]').click()
            counts.update(a=1, tie=1)
            check_totals()
            review.reload()
            check_totals()
            for case_id, choice in chosen.items():
                review.locator("#sample-select").select_option(case_id)
                expect(review.locator(f'[data-choice="{choice}"]')).to_have_attribute("aria-pressed", "true")
            workbench.reload()
            workbench.locator("#saved-evaluation").select_option(evaluation["id"])
            workbench.locator("#load-evaluation").click()
            check_totals()
            workbench.screenshot(path=str(output / "experiment-summary.png"), full_page=True)
            saved = context.request.get(base_url + f"/api/evaluations/{evaluation['id']}").json()
            summary = saved["side_by_side_reviews"][0]["summary"]
            assert all(summary[key] == value for key, value in counts.items())
            assert summary["reviewed"] == 3
            browser.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    evidence = {"result": "通过", "evaluation_id": evaluation["id"],
                "model": config["provider"]["model"], "case_count": len(cases),
                "real_answers": len(cases) * 2, "preferences": chosen,
                "summary": summary, "revision_and_reload": "通过"}
    (output / "summary.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(evidence, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
