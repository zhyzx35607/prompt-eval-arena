"""在本地真实网页中导入两次已保存评测并核验逐条实验对比。"""

import argparse
import csv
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


ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples" / "regression_baselines"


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


def main() -> None:
    parser = ChineseArgumentParser(
        description="在本地网页导入两次已保存评测，比较逐条回答，筛选差异并下载 CSV。"
    )
    parser.add_argument("--timeout", type=int, default=30, help="等待本地网页启动的秒数")
    args = parser.parse_args()
    try:
        from playwright.sync_api import expect, sync_playwright
    except ModuleNotFoundError:
        parser.error("缺少 Playwright，请运行 uv run --with playwright python -m playwright install chromium")

    evaluation_paths = [EXAMPLES / "base.json", EXAMPLES / "candidate.json"]
    for path in evaluation_paths:
        if not path.is_file():
            parser.error(f"找不到仓库自带的已保存评测：{path}")
    evaluations = [json.loads(path.read_text(encoding="utf-8")) for path in evaluation_paths]

    temp_root = ROOT / ".prompt-arena"
    temp_root.mkdir(exist_ok=True)
    output = Path(tempfile.mkdtemp(prefix="experiment-compare-smoke-", dir=temp_root))
    storage = output / "results"
    storage.mkdir()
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
                page = context.new_page()
                page_errors = []
                page.on("pageerror", lambda error: page_errors.append(str(error)))
                page.goto(base_url + "/experiment-compare.html", wait_until="networkidle")

                # 通过真实文件输入和应用 API 导入原始已保存评测，不预置结果目录。
                page.locator("#import-evaluation").set_input_files([str(path) for path in evaluation_paths])
                import_status = page.locator("#import-status")
                expect(import_status).to_contain_text("2")
                baseline_id, candidate_id = (evaluation["id"] for evaluation in evaluations)
                page.locator("#baseline-evaluation").select_option(baseline_id)
                page.locator("#candidate-evaluation").select_option(candidate_id)
                page.locator("#baseline-variant").select_option(evaluations[0]["variants"][0]["name"])
                page.locator("#candidate-variant").select_option(evaluations[1]["variants"][0]["name"])
                page.locator("#compare-button").click()

                expect(page.locator("#comparison-result")).to_be_visible()
                cases = page.locator("#comparison-cases .comparison-case")
                expect(cases).to_have_count(3)
                invoice = page.locator('.comparison-case[data-case-id="invoice-number"]')
                expect(invoice).to_contain_text("Invoice A-17")
                expect(invoice).to_contain_text("A-17")
                expect(invoice).to_contain_text("Invoice number A-17")
                expect(invoice.locator(".comparison-summary")).to_contain_text("退化")
                expect(invoice.locator(".score-value")).to_have_count(2)
                expect(invoice.locator(".diff-added")).to_contain_text("Invoice number")
                total_due = page.locator('.comparison-case[data-case-id="total-due"]')
                expect(total_due.locator(".comparison-summary")).to_contain_text("改进")
                expect(total_due.locator(".diff-removed")).to_contain_text("40")
                expect(total_due.locator(".diff-added")).to_contain_text("42")
                expect(page.locator('.comparison-case[data-case-id="currency"]')).to_contain_text("无变化")

                filter_control = page.locator("#change-filter")
                for filter_name, expected_ids in (
                    ("score", {"invoice-number", "total-due"}),
                    ("failure_category", {"invoice-number", "total-due"}),
                    ("answer", {"invoice-number", "total-due"}),
                ):
                    filter_control.select_option(filter_name)
                    visible_ids = set(page.locator("#comparison-cases .comparison-case").evaluate_all(
                        "items => items.map(item => item.dataset.caseId)"
                    ))
                    assert visible_ids == expected_ids, (filter_name, visible_ids)

                # 当前回答变化筛选导出两条记录，CSV 与列表内容一致。
                with page.expect_download() as download_info:
                    page.locator("#export-csv").click()
                download = download_info.value
                csv_path = output / download.suggested_filename
                download.save_as(str(csv_path))
                with csv_path.open(encoding="utf-8-sig", newline="") as csv_file:
                    rows = list(csv.DictReader(csv_file))
                assert len(rows) == 2, f"回答变化 CSV 应含两条记录，实际为 {len(rows)}"
                by_id = {row["样本编号"]: row for row in rows}
                assert set(by_id) == {"invoice-number", "total-due"}, by_id
                assert by_id["invoice-number"]["基线回答"] == "A-17", by_id
                assert by_id["invoice-number"]["候选回答"] == "Invoice number A-17", by_id

                # 从比较卡跳转到候选评测的原始样本详情并确认已打开对应案例。
                detail = invoice.locator(f'.sample-detail-link[href*="{candidate_id}"]').first
                expect(detail).to_be_visible()
                detail_target = detail.get_attribute("target")
                if detail_target == "_blank":
                    with page.expect_popup() as popup_info:
                        detail.click()
                    detail_page = popup_info.value
                else:
                    detail.click()
                    detail_page = page
                expect(detail_page.locator("#results-section")).to_be_visible()
                expect(detail_page.locator("#inspect-case")).to_have_value("invoice-number")
                expect(detail_page.locator("#answer-grid")).to_contain_text("Invoice number A-17")
                expect(detail_page.locator("#scorecard-content")).to_contain_text("综合得分")

                # 原有报告入口仍可用且生成报告页面可正常打开。
                report_href = detail_page.locator("#view-report-link").get_attribute("href")
                assert report_href and candidate_id in report_href, report_href
                report_page = context.new_page()
                report_page.on("pageerror", lambda error: page_errors.append(str(error)))
                report_page.goto(urljoin(base_url + "/", report_href), wait_until="load")
                expect(report_page.get_by_role("heading", name="模型评测对比报告")).to_be_visible()
                expect(report_page.locator("table").first).to_contain_text("Invoice number A-17")
                assert not page_errors, page_errors

                summary = {
                    "已保存评测来源": [str(path.relative_to(ROOT)) for path in evaluation_paths],
                    "网页导入次数": len(evaluations),
                    "对齐样本数": 3,
                    "回答差异高亮": "已验证",
                    "评分变化": "已验证",
                    "变化筛选": ["score", "failure_category", "answer"],
                    "回答变化 CSV 行数": len(rows),
                    "原始样本详情跳转": "已验证",
                    "原评分卡与报告": "已打开",
                }
                browser.close()
        finally:
            server.terminate()
            try:
                server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait(timeout=5)
            shutil.rmtree(output, ignore_errors=True)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
