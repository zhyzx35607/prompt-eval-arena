"""用真实 CSV 样例走浏览器导入，并通过现有评测流程运行一次。"""

import argparse
import csv
import hashlib
import json
import os
import re
import sys
import tempfile
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from prompt_arena.runner import EvaluationRunner
from prompt_arena.server import create_handler, load_config

CSV_PATH = ROOT / "examples/dataset_import/original_samples.csv"
PROMPT = "Answer with only the answer to this question:\n\n{{input.text}}"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


class LocalModel(BaseHTTPRequestHandler):
    requests = []

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        prompt = request["messages"][0]["content"]
        self.requests.append(prompt)
        answer = "Locker 17" if "blue parcel" in prompt else "12:40"
        body = json.dumps({
            "choices": [{"message": {"content": answer}}],
            "usage": {"prompt_tokens": 2, "completion_tokens": 1},
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path,
                        default=Path(tempfile.gettempdir()) / "prompt-arena-dataset-import-smoke",
                        help="评测结果及下载文件保存目录")
    parser.add_argument("--config", type=Path,
                        help="使用指定 OpenAI 兼容配置连接真实模型；不指定时使用本地模拟模型")
    parser.add_argument("--model", help="真实模型名称；默认使用配置中的模型")
    parser.add_argument("--timeout", type=int, default=180, help="浏览器及模型调用超时秒数")
    args = parser.parse_args()

    output = args.output.resolve()
    temp_root = Path(os.environ.get("TMPDIR", tempfile.gettempdir())).resolve()
    smoke_root = (ROOT / ".prompt-arena").resolve()
    if not any(output.is_relative_to(root) for root in (temp_root, smoke_root)):
        parser.error(f"输出目录必须位于临时目录 {temp_root} 或隔离目录 {smoke_root} 内")
    if args.timeout < 1:
        parser.error("--timeout 必须大于 0")

    LocalModel.requests = []
    output.mkdir(parents=True, exist_ok=True)
    cases_path = output / "cases.jsonl"
    cases_path.write_text("", encoding="utf-8")
    templates = output / "templates"
    templates.mkdir(parents=True, exist_ok=True)
    (templates / "direct.txt").write_text("{{input.text}}", encoding="utf-8")
    provider = None
    if args.config:
        config, _ = load_config(args.config.resolve())
        model = args.model or config["provider"].get("model")
        if not model:
            parser.error("真实模型模式需要配置 provider.model 或传入 --model")
        config["provider"]["model"] = model
        config["provider"]["timeout"] = args.timeout
        if config["provider"].get("type", "openai-compatible").lower().replace("_", "-") not in {
            "openai-compatible", "openai", "openai-compat",
        }:
            parser.error("真实模型烟测仅支持 OpenAI 兼容 provider")
    else:
        if args.model:
            parser.error("--model 仅能与 --config 一起使用")
        provider = ThreadingHTTPServer(("127.0.0.1", 0), LocalModel)
        Thread(target=provider.serve_forever, daemon=True).start()
        model = "本地 OpenAI 兼容烟测模型"
        config = {
            "provider": {
                "type": "openai-compatible",
                "base_url": f"http://127.0.0.1:{provider.server_port}/v1",
                "model": "jsonl-import-smoke",
                "timeout": args.timeout,
            },
        }
    config.update({
        "cases_path": cases_path,
        "templates_path": templates,
        "storage_path": output / "results",
        "failure_workbench_path": output / "failure-workbench",
        "conversation_scenarios_path": output / "scenarios",
    })
    runner = EvaluationRunner(config, [], config["storage_path"])
    server = ThreadingHTTPServer(("127.0.0.1", 0), create_handler(config, runner))
    Thread(target=server.serve_forever, daemon=True).start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    csv_path = output / "原创问答样例.csv"
    csv_path.write_text(CSV_PATH.read_text(encoding="utf-8"), encoding="utf-8")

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

            page.locator("#dataset-file").set_input_files(csv_path)
            expect(page.locator("#preview-import-button")).to_be_enabled()
            page.locator("#id-column").select_option(label="sample_id")
            page.locator("#question-column").select_option(label="question")
            page.locator("#expected-column").select_option(label="reference")
            page.locator("#dataset-name").fill("Willow Station CSV 烟测数据集")
            with page.expect_response(
                lambda response: response.request.method == "POST"
                and response.url.endswith("/api/dataset-import/preview"),
            ) as preview_response:
                page.locator("#preview-import-button").click()
            assert preview_response.value.status == 200, preview_response.value.text()
            preview = preview_response.value.json()
            assert preview["valid_count"] == 2 and preview["failure_count"] == 1, preview
            expect(page.locator("#import-preview-summary")).to_contain_text("1 行有问题")
            expect(page.locator("#import-preview-table tr")).to_have_count(2)
            preview_text = page.locator("#import-preview-table").inner_text()
            assert "willow-101" in preview_text and "willow-102" in preview_text, preview_text
            expect(page.locator("#import-failure-table tr")).to_have_count(1)
            failure_preview = page.locator("#import-failure-table").inner_text()
            assert "willow-103" in failure_preview and "问题为空" in failure_preview, failure_preview

            with page.expect_response(
                lambda response: response.request.method == "POST"
                and response.url.endswith("/api/dataset-import"),
            ) as import_response:
                page.locator("#save-import-button").click()
            assert import_response.value.status == 201, import_response.value.text()
            imported = import_response.value.json()
            assert imported["imported_count"] == 2 and imported["failed_count"] == 1, imported
            assert runner.list_evaluations() == []
            expect(page.locator("#dataset-import-status")).to_contain_text("2")
            expect(page.locator("#imported-datasets button[data-dataset-id]")).to_have_count(1)

            with page.expect_download() as failed_download:
                page.locator("#failed-rows-link").click()
            failure_path = output / "导入失败行.csv"
            failed_download.value.save_as(failure_path)
            with failure_path.open(encoding="utf-8-sig", newline="") as failure_file:
                failure_rows = list(csv.DictReader(failure_file))
            assert len(failure_rows) == 1 and failure_rows[0]["sample_id"] == "willow-103", failure_rows
            assert failure_rows[0]["CSV 行号"] == "4", failure_rows
            assert "问题为空" in failure_rows[0]["失败原因"], failure_rows

            page.locator(
                f'#imported-datasets button[data-dataset-id="{imported["dataset_id"]}"]'
            ).click()
            expect(page).to_have_url(re.compile(rf"[?&]dataset_import={re.escape(imported['dataset_id'])}(?:[&#]|$)"))
            expect(page.locator("#case-count")).to_have_text("2")
            for case_id in ("willow-101", "willow-102"):
                expect(page.locator(f'#case-list input[value="{case_id}"]')).to_be_checked()
            expect(page.locator(".variant-card")).to_have_count(2)

            for index, card in enumerate(page.locator(".variant-card").all()):
                card.locator(".variant-name").fill(f"CSV 导入实测版本 {index + 1}")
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
            rows = [row for variant in evaluation["variants"] for row in variant["rows"]]
            assert len(rows) == 4 and all(row.get("response", "").strip() and not row.get("error") for row in rows), rows
            assert [row["case"]["source"]["original_id"] for row in evaluation["variants"][0]["rows"]] == [
                "willow-101", "willow-102",
            ]
            expect(page.locator("#results-section")).to_be_visible()
            expect(page.locator("#answer-grid .answer-card")).to_have_count(2)

            stored = runner.get_evaluation(evaluation["id"])
            assert stored and stored["dataset_id"] == imported["dataset_id"], stored
            if provider:
                assert len(LocalModel.requests) == 4

            page.goto(f"{base_url}/#evaluation={evaluation['id']}")
            expect(page.locator("#results-section")).to_be_visible()
            expect(page.locator("#answer-grid .answer-card")).to_have_count(2)
            expect(page.locator("#run-meta")).to_contain_text(model)
            restored_result_card_count = page.locator("#answer-grid .answer-card").count()

            dataset_link = page.locator("#imported-datasets a[download]")
            expect(dataset_link).to_have_count(1)
            with page.expect_download() as dataset_download:
                dataset_link.click()
            dataset_jsonl_path = output / "导入数据集.jsonl"
            dataset_download.value.save_as(dataset_jsonl_path)
            exported_cases = [
                json.loads(line) for line in dataset_jsonl_path.read_text(encoding="utf-8").splitlines()
            ]
            assert len(exported_cases) == 2, exported_cases
            assert [case["id"] for case in exported_cases] == ["willow-101", "willow-102"], exported_cases
            assert [case["input"]["text"] for case in exported_cases] == [
                "At the fictional Willow Station, the blue parcel is stored in locker 17. Which locker holds the blue parcel?",
                "At Willow Station, the noon dispatch leaves at 12:40. What time does the noon dispatch leave?",
            ], exported_cases
            assert [case["expected"] for case in exported_cases] == ["Locker 17", "12:40"], exported_cases

            page.locator("#dataset-file").set_input_files(dataset_jsonl_path)
            expect(page.locator("#preview-import-button")).to_be_enabled()
            page.locator("#id-column").select_option(label="id")
            page.locator("#question-column").select_option(label="input")
            page.locator("#expected-column").select_option(label="expected")
            with page.expect_response(
                lambda response: response.request.method == "POST"
                and response.url.endswith("/api/dataset-import/preview"),
            ) as reimport_preview_response:
                page.locator("#preview-import-button").click()
            assert reimport_preview_response.value.status == 200, reimport_preview_response.value.text()
            reimport_preview = reimport_preview_response.value.json()
            assert reimport_preview["valid_count"] == 2 and reimport_preview["failure_count"] == 0, reimport_preview
            expect(page.locator("#import-preview-table tr")).to_have_count(2)
            reimport_preview_text = page.locator("#import-preview-table").inner_text()
            assert "willow-101" in reimport_preview_text and "willow-102" in reimport_preview_text, reimport_preview_text

            summary = {
                "run_at_utc": datetime.now(timezone.utc).isoformat(),
                "mode": "real-openai-compatible" if args.config else "local-simulator",
                "evaluation_id": evaluation["id"],
                "dataset_id": imported["dataset_id"],
                "model": model,
                "imported_count": imported["imported_count"],
                "failed_rows": len(failure_rows),
                "selected_case_ids": evaluation["selected_case_ids"],
                "responses_received": len(rows),
                "evaluation_row_count": len(rows),
                "error_count": sum(bool(row.get("error")) for row in rows),
                "stored_result_verified": bool(stored),
                "result_view_restored": True,
                "result_view_card_count": restored_result_card_count,
                "failure_csv_sha256": sha256_file(failure_path),
                "dataset_jsonl_sha256": sha256_file(dataset_jsonl_path),
                "exported_count": len(exported_cases),
                "exported_case_ids": [case["id"] for case in exported_cases],
                "reimport_preview_count": reimport_preview["valid_count"],
                "reimport_preview_failure_count": reimport_preview["failure_count"],
            }
            (output / "summary.json").write_text(
                json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            browser.close()
    finally:
        server.shutdown()
        server.server_close()
        if provider:
            provider.shutdown()
            provider.server_close()

    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
