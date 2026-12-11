"""在真实网页中下载已保存评测的独立 HTML 报告并验证离线阅读。"""

import argparse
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
DEFAULT_EVALUATION = (
    ROOT / "examples" / "failure_workbench" / "saved-results"
    / "11111111-2222-4333-8444-555555555555.json"
)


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
        description="启动本地网页，从已保存评测下载 HTML 报告，并验证其可离线阅读。"
    )
    parser.add_argument(
        "--evaluation", type=Path, default=DEFAULT_EVALUATION,
        help="已保存的评测 JSON 文件（默认使用仓库中的离线失败案例）",
    )
    parser.add_argument("--timeout", type=int, default=30, help="等待本地网页启动的秒数")
    args = parser.parse_args()
    try:
        from playwright.sync_api import expect, sync_playwright
    except ModuleNotFoundError:
        parser.error("缺少 Playwright，请运行 uv run --with playwright python -m playwright install chromium")

    evaluation_path = args.evaluation
    if not evaluation_path.is_absolute():
        evaluation_path = ROOT / evaluation_path
    evaluation_path = evaluation_path.resolve()
    if not evaluation_path.is_file():
        parser.error(f"找不到已保存评测文件：{evaluation_path}")

    temp_root = ROOT / ".prompt-arena"
    temp_root.mkdir(exist_ok=True)
    output = Path(tempfile.mkdtemp(prefix="shareable-report-smoke-", dir=temp_root))
    storage = output / "results"
    storage.mkdir()
    evaluation = json.loads(evaluation_path.read_text(encoding="utf-8"))
    evaluation_id = evaluation["id"]
    shutil.copyfile(evaluation_path, storage / f"{evaluation_id}.json")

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
            "model": "offline-shareable-report-smoke",
        },
        "server": {"host": "127.0.0.1", "port": port},
    }, ensure_ascii=False, indent=2), encoding="utf-8")

    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(ROOT / "src") + (
        os.pathsep + environment["PYTHONPATH"] if environment.get("PYTHONPATH") else ""
    )
    log_file = log_path.open("wb")
    server = subprocess.Popen(
        [sys.executable, "-m", "prompt_arena.cli", "serve", "--config", str(config_path)],
        cwd=ROOT, env=environment, stdout=log_file, stderr=subprocess.STDOUT,
    )
    summary = {}
    browser = None
    try:
        wait_for_server(base_url + "/", server, log_path, args.timeout)
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            context = browser.new_context(accept_downloads=True)
            app_page = context.new_page()
            page_errors = []
            report_external_requests = []
            app_page.on("pageerror", lambda error: page_errors.append(str(error)))
            app_page.goto(base_url + "/", wait_until="networkidle")
            app_page.locator("#saved-evaluation").select_option(evaluation_id)
            app_page.locator("#load-evaluation").click()

            report_section = app_page.locator("#results-section")
            expect(report_section).to_be_visible()
            expect(app_page.locator("#download-report-link")).to_be_visible()
            expect(app_page.locator("#download-report-link")).to_have_attribute(
                "aria-disabled", "false"
            )
            expect(app_page.locator("#report-variant-options input:checked")).to_have_count(1)
            report_url = app_page.locator("#view-report-link").get_attribute("href")
            assert report_url and evaluation_id in report_url, report_url

            with app_page.expect_download() as download_info:
                app_page.locator("#download-report-link").click()
            download = download_info.value
            report_path = output / download.suggested_filename
            download.save_as(str(report_path))
            assert report_path.is_file(), f"报告未下载到本地：{report_path}"

            report_page = context.new_page()
            report_page.on("pageerror", lambda error: page_errors.append(str(error)))
            report_page.on("request", lambda request: report_external_requests.append(request.url)
                           if request.url.startswith(("http://", "https://")) else None)
            report_page.goto(report_path.as_uri(), wait_until="load")
            expect(report_page).to_have_title(f"模型评测报告 · {evaluation_id}")
            expect(report_page.get_by_role("heading", name="模型评测对比报告")).to_be_visible()
            expect(report_page.locator("table").first).to_contain_text("Support prompt")
            expect(report_page.locator("table").first).to_contain_text("0 / 2（0.0%）")
            expect(report_page.get_by_role("heading", name="错误概况")).to_be_visible()
            error_summary = report_page.get_by_role("heading", name="错误概况").locator("..")
            expect(error_summary).to_contain_text("2 / 2")
            expect(error_summary).to_contain_text("exact（2）")
            expect(report_page.locator(".case[data-case-id='capital-answer']")).to_contain_text(
                "What is the capital of France?"
            )
            expect(report_page.locator(".case[data-case-id='capital-answer']")).to_contain_text("Paris.")
            assert "system-ui" in report_page.locator("body").evaluate(
                "element => getComputedStyle(element).fontFamily"
            )
            background = report_page.locator("pre").first.evaluate(
                "element => getComputedStyle(element).backgroundColor"
            )
            assert background != "rgba(0, 0, 0, 0)", background

            report_page.locator("#sample-search").fill("capital-answer")
            expect(report_page.locator(".case:not([hidden])")).to_have_count(1)
            report_page.locator("#sample-outcome").select_option("fail")
            expect(report_page.locator(".case:not([hidden])")).to_have_count(1)
            expect(report_page.locator(".case[data-case-id='capital-answer']")).not_to_have_attribute(
                "hidden", ""
            )
            report_page.locator("#locate-sample").click()
            expect(report_page.locator(".case[data-case-id='capital-answer']")).to_have_attribute("open", "")

            assert not report_external_requests, f"离线报告发起了外部网络请求：{report_external_requests}"
            assert not page_errors, page_errors
            summary = {
                "入口": "已保存评测结果页",
                "评测编号": evaluation_id,
                "下载文件": download.suggested_filename,
                "得分": "0 / 2（0.0%）",
                "失败概况": "2 个失败样本 · exact（2）",
                "离线样本筛选": "通过",
                "外部网络请求": len(report_external_requests),
            }
            browser.close()
    finally:
        try:
            if browser is not None:
                browser.close()
        finally:
            server.terminate()
            try:
                server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait(timeout=5)
            log_file.close()
            shutil.rmtree(output, ignore_errors=True)
            try:
                temp_root.rmdir()
            except OSError:
                pass
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
