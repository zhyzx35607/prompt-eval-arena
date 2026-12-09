"""在真实网页中验证提示词评测对比、退步筛选和 CSV 导出。"""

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
        description="启动本地网页，使用两组示例评测查看评分差异、筛选退步样本并下载 CSV。"
    )
    parser.add_argument("--timeout", type=int, default=30, help="等待本地网页启动的秒数")
    args = parser.parse_args()
    try:
        from playwright.sync_api import expect, sync_playwright
    except ModuleNotFoundError:
        parser.error("缺少 Playwright，请运行 uv run --with playwright python -m playwright install chromium")

    temp_root = ROOT / ".prompt-arena"
    temp_root.mkdir(exist_ok=True)
    output = Path(tempfile.mkdtemp(prefix="regression-report-smoke-", dir=temp_root))
    storage = output / "results"
    storage.mkdir()
    log_path = output / "server.log"
    config_path = output / "config.json"
    port = free_port()
    base_url = f"http://127.0.0.1:{port}"
    evaluations = []
    for name in ("base", "candidate"):
        evaluation = json.loads((EXAMPLES / f"{name}.json").read_text(encoding="utf-8"))
        if name == "base":
            # 验证新版漏跑原本通过的样本也会列入退步，不修改共享示例。
            case = {"id": "baseline-only", "input": "仅基线覆盖的问题", "expected": "应保留的回答"}
            evaluation["variants"][0]["rows"].append({
                "case_id": case["id"], "case": case, "response": case["expected"],
                "passed": True, "checks": [{"type": "exact", "passed": True}],
            })
            evaluation["case_count"] += 1
            evaluation["selected_case_ids"].append(case["id"])
            for summary in (evaluation["variants"][0], evaluation["leaderboard"][0]):
                summary["case_count"] += 1
                summary["passed_cases"] += 1
                summary["pass_rate"] = summary["passed_cases"] / summary["case_count"]
        evaluations.append(evaluation)
        (storage / f"{evaluation['id']}.json").write_text(
            json.dumps(evaluation, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    config_path.write_text(json.dumps({
        "cases": str(ROOT / "examples" / "cases" / "extraction.jsonl"),
        "templates_dir": str(ROOT / "examples" / "templates"),
        "storage_dir": str(storage),
        "failure_workbench_dir": str(output / "failure-workbench"),
        "provider": {
            "type": "openai-compatible",
            "base_url": "http://127.0.0.1:9/v1",
            "model": "offline-regression-smoke",
        },
        "server": {"host": "127.0.0.1", "port": port},
    }, ensure_ascii=False, indent=2), encoding="utf-8")

    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(ROOT / "src") + (
        os.pathsep + environment["PYTHONPATH"] if environment.get("PYTHONPATH") else ""
    )
    server = subprocess.Popen(
        [sys.executable, "-m", "prompt_arena.cli", "serve", "--config", str(config_path)],
        cwd=ROOT, env=environment, stdout=log_path.open("wb"), stderr=subprocess.STDOUT,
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
            page.goto(base_url + "/", wait_until="networkidle")
            page.get_by_role("link", name="版本对比").click()
            expect(page.locator("#baseline-evaluation")).to_be_visible()
            expect(page.locator("#candidate-evaluation")).to_be_visible()

            baseline_id, candidate_id = (evaluation["id"] for evaluation in evaluations)
            page.locator("#baseline-evaluation").select_option(baseline_id)
            page.locator("#candidate-evaluation").select_option(candidate_id)
            expect(page.locator("#baseline-variant")).to_be_enabled()
            expect(page.locator("#candidate-variant")).to_be_enabled()
            page.locator("#baseline-variant").select_option(evaluations[0]["variants"][0]["name"])
            page.locator("#candidate-variant").select_option(evaluations[1]["variants"][0]["name"])
            compare = page.locator("#compare-button")
            expect(compare).to_be_enabled()
            compare.click()

            expect(page.locator("#comparison-result")).to_be_visible()
            cases = page.locator("#comparison-cases .comparison-case")
            expect(cases).to_have_count(4)
            all_cases_text = page.locator("#comparison-cases").inner_text()
            assert "invoice-number" in all_cases_text and "退步" in all_cases_text, all_cases_text
            assert "total-due" in all_cases_text and "提升" in all_cases_text, all_cases_text
            assert "currency" in all_cases_text and "不变" in all_cases_text, all_cases_text
            missing = cases.filter(has=page.get_by_text("baseline-only", exact=True))
            expect(missing).to_contain_text("新版未覆盖")
            expect(missing).to_contain_text("未评分")
            expect(missing).not_to_contain_text("0.0%")
            expect(page.locator("#comparison-summary")).to_contain_text("75.0% → 66.7%")

            page.locator("#regressions-only").check()
            expect(cases).to_have_count(2)
            regression_text = page.locator("#comparison-cases").inner_text()
            assert "invoice-number" in regression_text and "退步" in regression_text, regression_text
            assert "baseline-only" in regression_text and "新版未覆盖" in regression_text, regression_text
            assert "total-due" not in regression_text and "currency" not in regression_text, regression_text

            with page.expect_download() as download_info:
                page.locator("#export-csv").click()
            download = download_info.value
            csv_path = output / download.suggested_filename
            download.save_as(str(csv_path))
            csv_text = csv_path.read_text(encoding="utf-8-sig")
            rows = list(csv.DictReader(csv_text.splitlines()))
            assert len(rows) == 2, f"退步 CSV 应含两条记录，实际为 {len(rows)}"
            by_id = {row["案例 ID"]: row for row in rows}
            assert set(by_id) == {"invoice-number", "baseline-only"}, by_id
            assert by_id["invoice-number"]["变化"] == "退步", by_id
            assert by_id["invoice-number"]["旧版回答"] == "A-17", by_id
            assert by_id["invoice-number"]["新版回答"] == "Invoice number A-17", by_id
            assert by_id["baseline-only"]["变化"] == "新版缺失", by_id
            assert by_id["baseline-only"]["旧版回答"] == "应保留的回答", by_id
            assert by_id["baseline-only"]["新版回答"] == "", by_id
            assert not page_errors, page_errors
            summary = {
                "入口": "首页版本对比",
                "基线评测": baseline_id,
                "候选评测": candidate_id,
                "对比样本数": 4,
                "退步筛选样本数": 2,
                "退步样本": ["invoice-number", "baseline-only"],
                "CSV 导出行数": len(rows),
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
