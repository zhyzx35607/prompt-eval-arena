"""在本地真实网页中核验逐条实验对比及得分卡人工复核联动。"""

import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from urllib.error import URLError
from urllib.parse import urljoin
from urllib.request import urlopen
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples" / "regression_baselines"
SCORECARD_EXAMPLE = ROOT / "examples" / "failure_workbench" / "saved-results" / "11111111-2222-4333-8444-555555555555.json"


class ChineseArgumentParser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        kwargs["add_help"] = False
        super().__init__(*args, **kwargs)
        self.add_argument("-h", "--help", action="help", help="显示此帮助信息并退出")


def free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def wait_for_server(url: str, process: subprocess.Popen, log_path: Path, timeout: int) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            log = log_path.read_text(encoding="utf-8", errors="replace")
            raise RuntimeError(f"本地应用提前退出\n{log}")
        try:
            with urlopen(url, timeout=1):
                return
        except (OSError, URLError):
            time.sleep(0.2)
    raise TimeoutError(f"等待本地应用启动超时：{url}")


def check_scorecard_review(page, base_url: str, expect) -> None:
    evaluation = json.loads(SCORECARD_EXAMPLE.read_text(encoding="utf-8"))
    evaluation["id"] = str(uuid4())
    imported = page.request.post(f"{base_url}/api/experiment-compare/import", data={"evaluation": evaluation})
    assert imported.ok, imported.text()
    page.goto(f"{base_url}/#evaluation={evaluation['id']}")
    expect(page.locator(".scorecard-total strong")).to_have_text("0 / 100")
    expect(page.locator(".scorecard-sample-copy strong")).to_have_text("status-json · 代表性失败")
    geography = '[data-scorecard-dimension="geography"]'
    expect(page.locator(geography)).to_contain_text("0 通过 · 1 失败")
    page.locator(geography).click()
    expect(page.locator(".scorecard-sample-copy strong")).to_have_text("capital-answer · 代表性失败")
    expect(page.locator(".scorecard-sample-copy > span")).to_have_text("0 分 · 未通过")
    expect(page.locator("#inspect-case")).to_have_value("capital-answer")
    expect(page.locator("#answer-grid")).to_contain_text("Paris.")

    review = page.context.new_page()
    assert page.evaluate("new URLSearchParams(location.hash.slice(1)).get('dimension')") == "geography", page.url
    review.goto(page.url)
    expect(review.locator(geography)).to_have_attribute("aria-pressed", "true")
    review.locator(".scorecard-sample").get_by_role("link", name="人工复核").click()
    expect(review.locator(".calibration-sample-heading h2")).to_have_text("capital-answer")
    expect(review.locator("#calibration-variant")).to_have_value("Support prompt")
    review.locator(".calibration-human-rating").select_option("true")
    review.locator(".calibration-save").click()
    expect(review.locator("#calibration-message")).to_contain_text("人工判断已保存")
    expect(page.locator(geography)).to_contain_text("1 通过 · 0 失败")
    expect(page.locator(".scorecard-sample-copy > span")).to_have_text("100 分 · 通过 · 已人工复核 1 项")

    review.get_by_role("link", name="返回能力得分卡").click()
    expect(review.locator(geography)).to_have_attribute("aria-pressed", "true")
    expect(review.locator(geography)).to_contain_text("1 通过 · 0 失败")
    expect(review.locator(geography)).to_contain_text("1 个样本含人工结论")
    expect(review.locator('[data-scorecard-dimension="format"]')).to_contain_text("0 通过 · 1 失败")
    expect(review.locator(".scorecard-total strong")).to_have_text("50 / 100")
    expect(review.locator(".scorecard-sample-copy strong")).to_have_text("capital-answer")
    expect(review.locator(".scorecard-sample-copy > span")).to_have_text("100 分 · 通过 · 已人工复核 1 项")
    expect(review.locator("#inspect-case")).to_have_value("capital-answer")


def main() -> None:
    parser = ChineseArgumentParser(
        description="在本地网页导入两次已保存评测，比较逐条回答，筛选差异并下载 CSV。"
    )
    parser.add_argument("--timeout", type=int, default=30, help="等待本地网页启动的秒数")
    parser.add_argument("--baseline", type=Path, default=EXAMPLES / "base.json", help="基线已保存评测 JSON")
    parser.add_argument("--candidate", type=Path, default=EXAMPLES / "candidate.json", help="候选已保存评测 JSON")
    parser.add_argument("--output", type=Path, help="保留运行摘要、CSV 和服务日志的目录")
    args = parser.parse_args()
    try:
        from playwright.sync_api import expect, sync_playwright
    except ModuleNotFoundError:
        parser.error("缺少 Playwright，请运行 uv run --with playwright python -m playwright install chromium")

    evaluation_paths = [args.baseline.resolve(), args.candidate.resolve()]
    for path in evaluation_paths:
        if not path.is_file():
            parser.error(f"找不到已保存评测：{path}")
    evaluations = [json.loads(path.read_text(encoding="utf-8")) for path in evaluation_paths]
    sys.path.insert(0, str(ROOT / "src"))
    from prompt_eval_arena.experiment_compare import build_comparison, filter_comparison

    variant_names = [evaluation["variants"][0]["name"] for evaluation in evaluations]
    comparison = build_comparison(*evaluations, *variant_names)

    output = args.output.resolve() if args.output else Path(
        tempfile.mkdtemp(prefix="experiment-compare-smoke-")
    )
    output.mkdir(parents=True, exist_ok=True)
    storage = output / "results"
    storage.mkdir(exist_ok=True)
    log_path = output / "server.log"
    config_path = output / "config.json"
    port = free_port()
    base_url = f"http://127.0.0.1:{port}"
    config_path.write_text(json.dumps({
        "cases": str(ROOT / "examples" / "cases" / "extraction.jsonl"),
        "templates_dir": str(ROOT / "examples" / "templates"),
        "storage_dir": str(storage),
        "failure_workbench_dir": str(output / "failure-workbench"),
        "provider": {
            "type": "openai-compatible",
            "base_url": "http://127.0.0.1:9/v1",
            "model": "offline-experiment-compare-smoke",
        },
        "server": {"host": "127.0.0.1", "port": port},
    }, ensure_ascii=False, indent=2), encoding="utf-8")

    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(ROOT / "src") + (
        os.pathsep + environment["PYTHONPATH"] if environment.get("PYTHONPATH") else ""
    )
    with log_path.open("wb") as log_file:
        server = subprocess.Popen(
            [sys.executable, "-m", "prompt_arena.cli", "serve", "--config", str(config_path)],
            cwd=ROOT, env=environment, stdout=log_file, stderr=subprocess.STDOUT,
        )
        summary = {}
        try:
            wait_for_server(base_url + "/", server, log_path, args.timeout)
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                context = browser.new_context(accept_downloads=True)
                page_errors = []
                context.on("page", lambda opened: opened.on("pageerror", lambda error: page_errors.append(str(error))))
                page = context.new_page()
                page.goto(base_url + "/experiment-compare.html", wait_until="networkidle")

                # 通过真实文件输入和应用 API 导入原始已保存评测，不预置结果目录。
                page.locator("#import-evaluation").set_input_files([str(path) for path in evaluation_paths])
                import_status = page.locator("#import-status")
                expect(import_status).to_contain_text("已导入 2 次实验")
                baseline_id, candidate_id = (evaluation["id"] for evaluation in evaluations)
                page.locator("#baseline-evaluation").select_option(baseline_id)
                page.locator("#candidate-evaluation").select_option(candidate_id)
                page.locator("#baseline-variant").select_option(variant_names[0])
                page.locator("#candidate-variant").select_option(variant_names[1])
                page.locator("#compare-button").click()

                expect(page.locator("#comparison-result")).to_be_visible()
                cases = page.locator("#comparison-cases .comparison-case")
                expect(cases).to_have_count(comparison["total_cases"])
                for index, sample in enumerate(comparison["samples"]):
                    card = cases.nth(index)
                    assert card.get_attribute("data-case-id") == sample["case_id"]
                    visible_status = {"退化": "退步", "无变化": "持平"}.get(
                        sample["status"], sample["status"]
                    )
                    expect(card.locator(".comparison-summary")).to_contain_text(visible_status)
                    for side_index, side_name in enumerate(("baseline", "candidate")):
                        side = sample[side_name]
                        expected_answer = (side["response"] or "（无回答内容）") if side else "此实验未运行该样本"
                        assert card.locator(".answer-text").nth(side_index).text_content() == expected_answer
                        expected_score = f'{side["score"]:.1f} 分' if side else "未评分"
                        expect(card.locator(".score-value").nth(side_index)).to_have_text(expected_score)
                        if side:
                            value = side["input"]
                            expected_input = "（无）" if value is None or value == "" else (
                                value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=2)
                            )
                            assert card.locator(".context-box").nth(side_index).locator("pre").first.text_content() == expected_input
                    for kind in ("removed", "added"):
                        assert card.locator(f".diff-{kind}").all_text_contents() == [
                            part["text"] for part in sample["diff"] if part["kind"] == kind
                        ]

                filter_control = page.locator("#change-filter")
                filter_counts = {}
                for filter_name in ("all", "score", "failure_category", "answer"):
                    expected_samples = filter_comparison(comparison, filter_name)["samples"]
                    expected_ids = [sample["case_id"] for sample in expected_samples]
                    filter_control.select_option(filter_name)
                    expect(cases).to_have_count(len(expected_samples))
                    visible_ids = cases.evaluate_all(
                        "items => items.map(item => item.dataset.caseId)"
                    )
                    assert visible_ids == expected_ids, (filter_name, visible_ids)
                    if not expected_samples:
                        expect(page.locator("#comparison-cases .empty")).to_be_visible()
                    with page.expect_download() as download_info:
                        page.locator("#export-csv").click()
                    csv_path = output / f"comparison-{filter_name}.csv"
                    download_info.value.save_as(str(csv_path))
                    with csv_path.open(encoding="utf-8-sig", newline="") as csv_file:
                        reader = csv.DictReader(csv_file)
                        assert reader.fieldnames and "候选回答" in reader.fieldnames
                        rows = list(reader)
                    assert [row["样本编号"] for row in rows] == expected_ids
                    for row, sample in zip(rows, expected_samples):
                        assert row["变化"] == sample["status"]
                        for label, side_name in (("基线", "baseline"), ("候选", "candidate")):
                            side = sample[side_name]
                            assert row[f"{label}回答"] == (side["response"] if side else "")
                            assert row[f"{label}评分"] == (str(side["score"]) if side else "")
                    filter_counts[filter_name] = len(rows)

                # 从比较卡跳转到候选评测的原始样本详情并确认已打开对应案例。
                filter_control.select_option("all")
                detail_index, detail_sample = next(
                    (index, sample) for index, sample in enumerate(comparison["samples"]) if sample["candidate"]
                )
                detail_card = cases.nth(detail_index)
                sample_details = detail_card.locator("details.sample-details")
                sample_details.locator("summary.sample-details-summary").click()
                assert sample_details.get_attribute("open") is not None
                detail = detail_card.locator(".answer-column").nth(1).locator(".sample-detail-link")
                expect(detail).to_be_visible()
                detail_target = detail.get_attribute("target")
                if detail_target == "_blank":
                    with page.expect_popup() as popup_info:
                        detail.click()
                    detail_page = popup_info.value
                else:
                    detail.click()
                    detail_page = page
                try:
                    expect(detail_page.locator("#results-section")).to_be_visible()
                except AssertionError as error:
                    setup_error = detail_page.locator("#setup-error")
                    detail_state = {
                        "url": detail_page.url,
                        "setup_error": setup_error.inner_text() if setup_error.is_visible() else "",
                        "page_errors": page_errors,
                    }
                    raise AssertionError(f"原始评测详情未能打开：{detail_state}") from error
                expect(detail_page.locator("#inspect-case")).to_have_value(detail_sample["case_id"])
                expect(detail_page.locator("#answer-grid")).to_contain_text(detail_sample["candidate"]["response"])
                expect(detail_page.locator("#scorecard-content")).to_contain_text("综合得分")

                # 原有报告入口仍可用且生成报告页面可正常打开。
                report_href = detail_page.locator("#view-report-link").get_attribute("href")
                assert report_href and candidate_id in report_href, report_href
                report_page = context.new_page()
                report_page.goto(urljoin(base_url + "/", report_href), wait_until="load")
                expect(report_page.get_by_role("heading", name="模型评测对比报告")).to_be_visible()
                report_samples = report_page.locator(".case").evaluate_all(
                    "items => items.map(item => ({case_id: item.dataset.caseId, "
                    "response: item.querySelector('.grid > div:nth-child(2) pre').textContent}))"
                )
                assert {"case_id": detail_sample["case_id"], "response": detail_sample["candidate"]["response"]} in report_samples
                check_scorecard_review(page, base_url, expect)
                assert not page_errors, page_errors

                summary = {
                    "已保存评测来源": [os.path.relpath(path, ROOT) for path in evaluation_paths],
                    "来源 SHA256": [hashlib.sha256(path.read_bytes()).hexdigest() for path in evaluation_paths],
                    "提示词版本": variant_names,
                    "网页导入次数": len(evaluations),
                    "对齐样本数": comparison["summary"]["matched_cases"],
                    "逐条样本数": comparison["total_cases"],
                    "回答差异高亮": "已验证",
                    "评分变化": "已验证",
                    "变化筛选与 CSV 行数": filter_counts,
                    "实际对比摘要": comparison["summary"],
                    "原始样本详情跳转": "已验证",
                    "原评分卡与报告": "已打开",
                    "得分卡维度切换、人工改判、跨窗口更新及返回": "已验证",
                    "浏览器脚本错误": page_errors,
                }
                (output / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                browser.close()
        finally:
            server.terminate()
            try:
                server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait(timeout=5)
            if not args.output:
                shutil.rmtree(output, ignore_errors=True)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
