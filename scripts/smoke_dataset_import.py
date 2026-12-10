"""在真实浏览器中导入原创 CSV，再用常规工作台启动一次真实评测。"""

import argparse
import csv
import json
import os
import re
import sys
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from prompt_arena.runner import EvaluationRunner
from prompt_arena.server import create_handler, load_config

CSV_PATH = ROOT / "examples/dataset_import/original_samples.csv"
PROMPT = "Answer with only the answer to this question:\n\n{{input.text}}"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=ROOT / "examples/openai-compatible.yaml",
                        help="真实 OpenAI 兼容模型配置")
    parser.add_argument("--model", default=os.environ.get("OPENAI_MODEL", ""),
                        help="模型名称；默认使用环境变量或配置值")
    parser.add_argument("--output", type=Path, default=ROOT / ".prompt-arena/dataset-import-smoke",
                        help="评测结果及下载文件保存目录")
    parser.add_argument("--timeout", type=int, default=1800, help="等待真实模型调用的秒数")
    args = parser.parse_args()

    output = args.output.resolve()
    if not output.is_relative_to(ROOT):
        parser.error("输出目录必须位于仓库工作区内")
    config_path = args.config.resolve()
    if not config_path.is_file():
        parser.error(f"找不到模型配置：{config_path}")
    if args.timeout < 1:
        parser.error("--timeout 必须大于 0")

    os.chdir(ROOT)
    source_config, _ = load_config(config_path)
    provider = source_config["provider"] | {}
    model = args.model.strip() or str(provider.get("model", "")).strip()
    if not model:
        parser.error("请通过 --model 或配置文件中的 provider.model 指定模型")
    provider["model"] = model
    if "api_key" in provider and not provider["api_key"]:
        parser.error("真实模型配置缺少 API 密钥，请设置 OPENAI_API_KEY")
    provider["timeout"] = max(int(provider.get("timeout", 120)), args.timeout)

    output.mkdir(parents=True, exist_ok=True)
    csv_path = output / "原创问答样本.csv"
    csv_path.write_text(CSV_PATH.read_text(encoding="utf-8"), encoding="utf-8")
    cases_path = output / "cases.jsonl"
    cases_path.write_text("", encoding="utf-8")
    config = source_config | {
        "provider": provider,
        "cases_path": cases_path,
        "storage_path": output / "results",
        "failure_workbench_path": output / "failure-workbench",
        "conversation_scenarios_path": source_config["conversation_scenarios_path"],
    }
    runner = EvaluationRunner(config, [], config["storage_path"])
    server = ThreadingHTTPServer(("127.0.0.1", 0), create_handler(config, runner))
    Thread(target=server.serve_forever, daemon=True).start()
    base_url = f"http://127.0.0.1:{server.server_port}"

    try:
        try:
            from playwright.sync_api import expect, sync_playwright
        except ImportError:
            raise RuntimeError("运行此浏览器烟测需要 Playwright Python 包及 Chromium 浏览器") from None

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page(accept_downloads=True)
            page.add_init_script("localStorage.removeItem('prompt-arena-variants-v1')")
            page.set_default_timeout(args.timeout * 1000)
            page.goto(base_url)

            page.locator("#csv-file").set_input_files(csv_path)
            expect(page.locator("#preview-import-button")).to_be_enabled()
            page.locator("#id-column").select_option(label="sample_id")
            page.locator("#question-column").select_option(label="question")
            page.locator("#expected-column").select_option(label="reference")
            with page.expect_response(
                lambda response: response.request.method == "POST"
                and response.url.endswith("/api/dataset-import/preview"),
            ) as preview_response:
                page.locator("#preview-import-button").click()
            assert preview_response.value.status == 200, preview_response.value.text()
            preview = preview_response.value.json()
            assert preview["valid_count"] == 2 and preview["failure_count"] == 1, preview
            expect(page.locator("#import-preview-summary")).to_contain_text("2 条可导入 · 1 行失败")
            expect(page.locator("#import-preview-table tr")).to_have_count(2)
            preview_text = page.locator("#import-preview-table").inner_text()
            assert "willow-101" in preview_text and "willow-102" in preview_text, preview_text

            with page.expect_response(
                lambda response: response.request.method == "POST"
                and response.url.endswith("/api/dataset-import"),
                timeout=args.timeout * 1000,
            ) as import_response:
                page.locator("#save-import-button").click()
            assert import_response.value.status == 201, import_response.value.text()
            imported = import_response.value.json()
            assert imported["imported_count"] == 2 and imported["failed_count"] == 1, imported
            assert "evaluation" not in imported
            assert runner.list_evaluations() == []  # 保存数据集不会提前调用模型或创建评测
            expect(page.locator("#dataset-import-status")).to_contain_text("2")
            expect(page.locator("#imported-datasets button[data-dataset-id]")).to_have_count(1)

            with page.expect_download() as failed_download:
                page.locator("#failed-rows-link").click()
            failure_path = output / "导入失败行.csv"
            failed_download.value.save_as(failure_path)
            failure_text = failure_path.read_text(encoding="utf-8-sig")
            failure_rows = list(csv.DictReader(failure_text.splitlines()))
            assert len(failure_rows) == 1 and failure_rows[0]["sample_id"] == "willow-103", failure_text

            page.locator(
                f'#imported-datasets button[data-dataset-id="{imported["dataset_id"]}"]'
            ).click()
            expect(page).to_have_url(re.compile(rf"[?&]dataset_import={re.escape(imported['dataset_id'])}(?:[&#]|$)"))
            expect(page.locator("#case-count")).to_have_text("2")
            for case_id in ("willow-101", "willow-102"):
                expect(page.locator(f'#case-list input[value="{case_id}"]')).to_be_checked()
            expect(page.locator(".variant-card")).to_have_count(2)

            for index, card in enumerate(page.locator(".variant-card").all()):
                card.locator(".variant-name").fill(f"CSV 实测版本 {index + 1}")
                card.locator(".variant-prompt").fill(PROMPT)
            with page.expect_response(
                lambda response: response.request.method == "POST"
                and response.url.endswith("/api/evaluations"),
                timeout=args.timeout * 1000,
            ) as evaluation_response:
                page.locator("#run-button").click()
            assert evaluation_response.value.status in (200, 201), evaluation_response.value.text()
            evaluation = evaluation_response.value.json()
            assert evaluation["dataset_id"] == imported["dataset_id"], evaluation
            assert evaluation["selected_case_ids"] == ["willow-101", "willow-102"], evaluation
            assert len(evaluation["variants"]) == 2, evaluation
            rows = [row for variant in evaluation["variants"] for row in variant["rows"]]
            assert len(rows) == 4 and all(row.get("response", "").strip() and not row.get("error") for row in rows), rows
            assert [row["case"]["source"]["original_id"] for row in evaluation["variants"][0]["rows"]] == [
                "willow-101", "willow-102",
            ]
            expect(page.locator("#results-section")).to_be_visible()
            expect(page.locator("#answer-grid .answer-card")).to_have_count(2)

            stored = runner.get_evaluation(evaluation["id"])
            assert stored and stored["dataset_id"] == imported["dataset_id"], stored
            summary = {
                "evaluation_id": evaluation["id"],
                "dataset_id": imported["dataset_id"],
                "model": model,
                "imported_count": imported["imported_count"],
                "failed_rows": len(failure_rows),
                "selected_case_ids": evaluation["selected_case_ids"],
                "responses_received": len(rows),
                "downloaded_failure_csv": str(failure_path.relative_to(ROOT)),
            }
            (output / "summary.json").write_text(
                json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            browser.close()
    finally:
        server.shutdown()
        server.server_close()

    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
