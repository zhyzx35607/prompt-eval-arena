"""通过真实工作台、图片上传和视觉模型请求检查视觉评测闭环。"""

import argparse
import base64
import hashlib
import html
import json
from http.server import ThreadingHTTPServer
from pathlib import Path
import sys
from threading import Thread

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from prompt_arena import providers
from prompt_arena.cli import ChineseArgumentParser
from prompt_arena.runner import EvaluationRunner, load_cases
from prompt_arena.server import create_handler, load_config


def main() -> int:
    parser = ChineseArgumentParser(prog="smoke_vision_cases", description=__doc__)
    parser.add_argument("--config", type=Path, default=ROOT / "examples/vision_cases/arena.yaml",
                        help="视觉评测服务配置文件")
    parser.add_argument("--model", action="append", help="视觉模型名称，可重复指定两次")
    parser.add_argument("--output", type=Path, default=ROOT / ".prompt-arena/vision-smoke",
                        help="位于仓库内的临时评测与浏览器下载目录")
    parser.add_argument("--timeout", type=int, default=1800, help="每次真实模型请求的最长等待秒数")
    args = parser.parse_args()
    output = args.output.resolve()
    if not output.is_relative_to(ROOT):
        parser.error("输出目录必须位于仓库工作区内")
    config_path = args.config.resolve()
    if not config_path.is_file():
        parser.error(f"找不到服务配置文件：{config_path}")

    source_config, _ = load_config(config_path)
    models = args.model or source_config["provider"].get("vision_models", [])
    if len(models) != 2 or any(not isinstance(model, str) or not model.strip() for model in models):
        parser.error("请在配置中提供两个视觉模型，或使用 --model 重复指定两个模型")
    source_cases = load_cases(source_config["cases_path"])
    visual_cases = [case for case in source_cases if case.get("image")]
    if len(visual_cases) < 3:
        parser.error("视觉数据集至少需要三道附图题")

    output.mkdir(parents=True, exist_ok=True)
    cases_path = output / "cases.jsonl"
    cases_path.write_text(source_config["cases_path"].read_text(encoding="utf-8"), encoding="utf-8")
    config = dict(source_config)
    config["cases_path"] = cases_path
    config["storage_path"] = output / "results"
    config["provider"] = source_config["provider"] | {"model": models[0]}
    runner = EvaluationRunner(config, load_cases(cases_path), config["storage_path"])

    sent_images: list[tuple[str, str, set[str]]] = []
    provider_calls: list[str] = []
    original_urlopen = providers.urlopen

    def record_real_request(request, *request_args, **request_kwargs):
        payload = json.loads(request.data)
        provider_calls.append(payload.get("model", ""))
        digests = set()
        prompt = ""
        for message in payload.get("messages", []):
            content = message.get("content", [])
            if isinstance(content, str):
                prompt = content
            for part in content if isinstance(content, list) else []:
                if isinstance(part, dict) and part.get("type") == "text":
                    prompt = part.get("text", "")
                image_url = part.get("image_url", {}).get("url", "") if isinstance(part, dict) else ""
                if image_url.startswith("data:"):
                    encoded = image_url.split(",", 1)[1]
                    digests.add(hashlib.sha256(base64.b64decode(encoded)).hexdigest())
            for encoded in message.get("images", []):
                digests.add(hashlib.sha256(base64.b64decode(encoded)).hexdigest())
        if digests:
            sent_images.append((payload.get("model", ""), prompt, digests))
        return original_urlopen(request, *request_args, **request_kwargs)

    providers.urlopen = record_real_request
    server = ThreadingHTTPServer(("127.0.0.1", 0), create_handler(config, runner))
    Thread(target=server.serve_forever, daemon=True).start()
    base_url = f"http://127.0.0.1:{server.server_port}"

    try:
        from playwright.sync_api import expect, sync_playwright

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page(accept_downloads=True)
            page.set_default_timeout(args.timeout * 1000)
            page.goto(base_url)

            page.locator("#new-case").click()
            page.locator("#editor-name").fill("图片上传闭环检查")
            page.locator("#editor-tags").fill("冒烟")
            page.locator("#editor-question").fill("检查图片添加、更换、移除与重新打开。")
            page.locator("#editor-check-type").select_option("contains")
            page.locator("#editor-check-value").fill("视觉")
            first_image = ROOT / "examples/vision_cases/images/sales-chart.png"
            replacement_image = ROOT / "examples/vision_cases/images/dashboard.png"
            page.locator("#editor-image").set_input_files(first_image)
            expect(page.locator("#editor-image-preview")).to_be_visible()
            first_data_url = page.locator("#editor-image-preview").get_attribute("src")
            assert first_data_url.startswith("data:image/png;base64,")
            page.locator("#editor-image").set_input_files(replacement_image)
            expect(page.locator("#editor-image-preview")).to_be_visible()
            assert page.locator("#editor-image-preview").get_attribute("src") != first_data_url
            page.locator("#save-case").click()
            expect(page.locator("#case-editor")).to_be_hidden()
            uploaded_name = "图片上传闭环检查"
            uploaded_case = page.locator(".case-option").filter(has_text=uploaded_name)
            expect(uploaded_case).to_be_visible()
            uploaded_case.locator(".edit-case").click()
            expect(page.locator("#editor-image-preview")).to_be_visible()
            saved_data_url = page.locator("#editor-image-preview").get_attribute("src")
            expected_data_url = "data:image/png;base64," + base64.b64encode(replacement_image.read_bytes()).decode()
            assert saved_data_url == expected_data_url
            page.locator("#remove-editor-image").click()
            expect(page.locator("#editor-image-preview")).to_be_hidden()
            page.locator("#save-case").click()
            expect(page.locator("#case-editor")).to_be_hidden()
            uploaded_case.locator(".edit-case").click()
            expect(page.locator("#editor-image-preview")).to_be_hidden()
            page.locator("#editor-image").set_input_files(replacement_image)
            expect(page.locator("#editor-image-preview")).to_be_visible()
            page.locator("#save-case").click()
            expect(page.locator("#case-editor")).to_be_hidden()

            uploaded_case = page.locator(".case-option").filter(has_text=uploaded_name)
            uploaded_case_id = uploaded_case.locator('input[type="checkbox"]').get_attribute("value")
            assert uploaded_case_id
            uploaded_case_snapshot = next(
                case for case in load_cases(cases_path) if case["id"] == uploaded_case_id
            )
            uploaded_image_digest = hashlib.sha256(replacement_image.read_bytes()).hexdigest()
            case_ids = [case["id"] for case in visual_cases] + [uploaded_case_id]
            run_cases = [*visual_cases, uploaded_case_snapshot]
            for option in page.locator('#case-list input[type="checkbox"]').all():
                if option.get_attribute("value") in case_ids:
                    option.check()
                else:
                    option.uncheck()
            variants = page.locator(".variant-card")
            expect(variants).to_have_count(2)
            for index, variant in enumerate(variants.all()):
                variant.locator(".variant-name").fill(f"视觉比较 {index + 1}")
                variant.locator(".variant-prompt").fill(
                    "仔细查看随题图片，使用简体中文回答问题，只报告图片中看得到的信息。\n问题：{{input.text}}"
                )
                variant.locator(".variant-model").fill("不支持图片的测试型号" if index == 0 else models[index])
            page.locator("#run-button").click()
            expect(page.locator("#setup-error")).to_be_visible()
            setup_error = page.locator("#setup-error").inner_text()
            assert "不支持图片输入" in setup_error and "视觉模型" in setup_error, setup_error
            assert provider_calls == [] and sent_images == []
            variants.first.locator(".variant-model").fill(models[0])

            with page.expect_response(
                lambda response: response.request.method == "POST" and response.url.endswith("/api/evaluations"),
                timeout=args.timeout * 1000,
            ) as completed:
                page.locator("#run-button").click()
            response = completed.value
            assert response.status == 201, response.text()
            result = response.json()
            assert result["case_count"] == len(run_cases) and len(result["variants"]) == 2, result
            assert len(provider_calls) == len(models) * len(run_cases)
            assert all(provider_calls.count(model) == len(run_cases) for model in models)
            for variant, model in zip(result["variants"], models):
                assert variant["model"] == model, variant
                assert len(variant["rows"]) == len(run_cases)
                assert all(row["response"].strip() and not row.get("error") for row in variant["rows"]), variant

            for model in models:
                calls = [(prompt, digests) for sent_model, prompt, digests in sent_images if sent_model == model]
                assert len(calls) == len(run_cases), (model, calls)
                for case in run_cases:
                    expected_digest = hashlib.sha256(base64.b64decode(case["image"]["data_url"].split(",", 1)[1])).hexdigest()
                    matching = [digests for prompt, digests in calls if case["input"]["text"] in prompt]
                    assert len(matching) == 1 and expected_digest in matching[0], (model, case["id"], matching)
                uploaded_calls = [digests for prompt, digests in calls
                                  if uploaded_case_snapshot["input"]["text"] in prompt]
                assert len(uploaded_calls) == 1 and uploaded_image_digest in uploaded_calls[0], (model, uploaded_case_id)

            for case in run_cases:
                assert all(row["case"].get("image", {}).get("data_url", "").startswith("data:image/png;base64,")
                           for variant in result["variants"]
                           for row in variant["rows"] if row["case_id"] == case["id"]), case["id"]

            run_id = result["id"]
            page.goto(base_url)
            expect(page.locator(f'#saved-evaluation option[value="{run_id}"]')).to_have_count(1)
            page.locator("#saved-evaluation").select_option(run_id)
            page.locator("#load-evaluation").click()
            page.locator("#inspect-case").select_option(uploaded_case_id)
            expect(page.locator(".case-image")).to_be_visible()
            expect(page.locator(".visual-question")).to_contain_text(uploaded_case_snapshot["input"]["text"])
            expect(page.locator(".answer-card")).to_have_count(2)
            assert all(model in text for model, text in zip(models, page.locator(".answer-meta").all_text_contents()))
            page.locator(".case-image-open").click()
            expect(page.locator("#image-viewer")).to_be_visible()
            assert page.locator("#image-viewer-content").get_attribute("src") == page.locator(".case-image").get_attribute("src")

            report_response = page.request.get(f"{base_url}/api/evaluations/{run_id}/report.html")
            assert report_response.ok, report_response.text()
            report = report_response.text()
            assert "data:image/png;base64," in report and visual_cases[0]["input"]["text"] in report
            assert all(html.escape(row["response"]) in report
                       for variant in result["variants"] for row in variant["rows"])
            (output / "vision-report.html").write_text(report, encoding="utf-8")

            plain_case = next((case for case in load_cases(ROOT / "examples/cases/extraction.jsonl")
                               if case.get("case_type") != "multiturn"), None)
            assert plain_case is not None
            plain_result = runner.run(
                [{"name": "纯文本回归", "model": models[0],
                  "template": "请用简体中文简短说明以下文本的内容：{{input.text}}"}],
                case_snapshots=[plain_case], persist=False,
            )
            plain_row = plain_result["variants"][0]["rows"][0]
            assert plain_row["response"].strip() and not plain_row.get("error"), plain_row
            browser.close()
    finally:
        providers.urlopen = original_urlopen
        server.shutdown()
        server.server_close()

    summary = {
        "evaluation_id": run_id,
        "models": models,
        "image_questions": len(run_cases),
        "uploaded_image_requests": len(models),
        "real_image_requests": len(sent_images),
        "saved_report": str(output / "vision-report.html"),
        "text_regression_case": plain_row["case_id"],
        "result": "通过",
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
