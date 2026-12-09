"""通过浏览器入口导入 CSV、运行真实模型并查看已保存结果。"""

import argparse
import csv
import json
import os
import sys
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from prompt_arena.runner import EvaluationRunner
from prompt_arena.server import create_handler, load_config

CSV_TEXT = (
    "sample_id,question,reference\n"
    'willow-101,"At the fictional Willow Station, the blue parcel is stored in locker 17. Which locker holds the blue parcel?",Locker 17\n'
    'willow-102,"At Willow Station, the noon dispatch leaves at 12:40. What time does the noon dispatch leave?",12:40\n'
    "willow-103,,No answer\n"
)
PROMPT = "Answer with only the answer to this question:\n\n{{input.text}}"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=ROOT / "examples/openai-compatible.yaml",
                        help="真实 OpenAI 兼容模型配置")
    parser.add_argument("--model", default=os.environ.get("OPENAI_MODEL", ""),
                        help="模型名称；默认使用环境变量或配置值")
    parser.add_argument("--output", type=Path, default=ROOT / ".prompt-arena/dataset-import-smoke",
                        help="评测结果及下载文件保存目录")
    parser.add_argument("--timeout", type=int, default=1800, help="等待一次模型调用的秒数")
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
    if not provider.get("api_key") and "api_key" in provider:
        parser.error("真实模型配置缺少 API 密钥，请设置 OPENAI_API_KEY")
    provider["timeout"] = max(int(provider.get("timeout", 120)), args.timeout)

    output.mkdir(parents=True, exist_ok=True)
    csv_path = output / "原创问答样本.csv"
    csv_path.write_text(CSV_TEXT, encoding="utf-8")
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
            page.set_default_timeout(args.timeout * 1000)
            page.goto(base_url)
            expect(page.locator("#model-input")).to_have_value(model)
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

            page.locator("#variant-name").fill("原创 CSV 实测")
            page.locator("#model-input").fill(model)
            page.locator("#prompt-template").fill(PROMPT)
            with page.expect_response(
                lambda response: response.request.method == "POST"
                and response.url.endswith("/api/dataset-import"),
                timeout=args.timeout * 1000,
            ) as import_response:
                page.locator("#run-import-button").click()
            assert import_response.value.status == 201, import_response.value.text()
            imported = import_response.value.json()
            evaluation = imported["evaluation"]
            assert imported["imported_count"] == 2 and len(imported["failed_rows"]) == 1, imported
            assert evaluation["selected_case_ids"] == ["willow-101", "willow-102"], evaluation
            rows = evaluation["variants"][0]["rows"]
            assert [row["case_id"] for row in rows] == ["willow-101", "willow-102"], rows
            assert all(row.get("response", "").strip() and not row.get("error") for row in rows), rows
            assert [row["case"]["source"]["original_id"] for row in rows] == ["willow-101", "willow-102"], rows

            expect(page.locator("#import-results")).to_be_visible()
            expect(page.locator("#import-result-summary")).to_contain_text("模型调用成功 2/2")
            failure_link = page.locator("#failed-rows-link")
            expect(failure_link).to_be_visible()
            with page.expect_download() as failed_download:
                failure_link.click()
            failure_path = output / "导入失败行.csv"
            failed_download.value.save_as(failure_path)
            failure_text = failure_path.read_text(encoding="utf-8-sig")
            failure_rows = list(csv.DictReader(failure_text.splitlines()))
            assert len(failure_rows) == 1 and failure_rows[0]["sample_id"] == "willow-103", failure_text

            page.locator("#results-link").click()
            expect(page.locator("#results-section")).to_be_visible()
            expect(page.locator("#inspect-case option")).to_have_count(2)
            inspected = []
            for row in rows:
                case_id = row["case_id"]
                page.locator("#inspect-case").select_option(case_id)
                expect(page.locator("#answer-grid .answer-card")).to_have_count(1)
                expect(page.locator("#answer-grid .answer-card > pre.response")).to_have_text(row["response"])
                expect(page.locator("#inspect-context .visual-question")).to_contain_text(row["input"]["text"])
                page.locator("#inspect-context summary").click()
                context = page.locator("#inspect-context .context-grid").inner_text()
                assert row["expected"] in context, context
                inspected.append(case_id)

            stored = runner.get_evaluation(evaluation["id"])
            assert stored and stored["dataset_id"] == imported["dataset_id"], stored
            summary = {
                "evaluation_id": evaluation["id"],
                "dataset_id": imported["dataset_id"],
                "model": model,
                "imported_count": imported["imported_count"],
                "failed_rows": len(failure_rows),
                "inspected_case_ids": inspected,
                "downloaded_failure_csv": str(failure_path.relative_to(ROOT)),
                "responses_received": len(rows),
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
