"""通过真实模型和浏览器检查多轮样例、结果复看及单轮评测入口。"""

import argparse
import json
import os
from http.server import ThreadingHTTPServer
from pathlib import Path
import sys
from threading import Thread
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from prompt_arena.runner import EvaluationRunner, load_cases
from prompt_arena.server import create_handler, load_config


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=ROOT / "examples/openai-compatible.yaml",
                        help="已配置真实模型的服务配置")
    parser.add_argument("--model", default=os.environ.get("OPENAI_MODEL", ""),
                        help="模型名称；默认使用配置中的模型")
    parser.add_argument("--output", type=Path, default=ROOT / ".prompt-arena/multiturn-smoke",
                        help="浏览器下载和临时评测数据的工作区目录")
    parser.add_argument("--timeout", type=int, default=1800, help="等待真实模型请求的秒数")
    args = parser.parse_args()
    output = args.output.resolve()
    if not output.is_relative_to(ROOT):
        parser.error("输出目录必须位于仓库工作区内")
    if not args.config.is_file():
        parser.error(f"找不到配置文件：{args.config}")

    source_config, _ = load_config(args.config.resolve())
    model = args.model.strip() or str(source_config["provider"].get("model", "")).strip()
    if not model:
        parser.error("请使用 --model 或在服务配置中指定 provider.model")

    output.mkdir(parents=True, exist_ok=True)
    source_case = next((case for case in load_cases(source_config["cases_path"])
                        if case.get("case_type") != "multiturn"), None)
    if source_case is None:
        parser.error("配置的数据集没有可用于单轮回归的案例")
    cases_path = output / "cases.jsonl"
    cases_path.write_text(json.dumps(source_case, ensure_ascii=False) + "\n", encoding="utf-8")
    config = dict(source_config)
    config["cases_path"] = cases_path
    config["storage_path"] = output / "results"
    config["provider"] = source_config["provider"] | {"model": model}
    runner = EvaluationRunner(config, load_cases(config["cases_path"]), config["storage_path"])
    server = ThreadingHTTPServer(("127.0.0.1", 0), create_handler(config, runner))
    Thread(target=server.serve_forever, daemon=True).start()
    base_url = f"http://127.0.0.1:{server.server_port}"

    from playwright.sync_api import expect, sync_playwright

    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page(accept_downloads=True)
            page.set_default_timeout(args.timeout * 1000)
            page.goto(base_url)
            page.locator("#show-conversations").click()
            expect(page.locator("#multiturn-case-select")).to_be_visible()

            examples_response = page.request.get(f"{base_url}/api/multiturn-cases/examples")
            assert examples_response.ok, examples_response.text()
            examples = examples_response.json()
            sample = next((item for item in examples
                           if any(word in (item.get("title", "") + item.get("name", "") + item.get("id", ""))
                                  for word in ("更正", "修改"))), examples[0])
            assert len(sample["turns"]) == 3, sample
            expect(page.locator(f'#multiturn-case-select option[value="example:{sample["id"]}"]')).to_have_count(1)
            page.locator("#multiturn-case-select").select_option(f"example:{sample['id']}")
            page.locator("#load-multiturn-case").click()
            expect(page.locator("#conversation-turns .conversation-turn")).to_have_count(3)

            while page.locator(".remove-candidate").count() > 1:
                page.locator(".remove-candidate").last.click()
            smoke_name = f"真实模型冒烟 {uuid.uuid4().hex[:8]}"
            page.locator("#multiturn-case-name").fill(smoke_name)
            page.locator("#multiturn-case-tags").fill("冒烟")
            page.locator(".conversation-candidate-name").fill("真实调用")
            page.locator(".conversation-candidate-model").fill(model)
            page.locator("#save-multiturn-case").click()
            expect(page.locator("#save-multiturn-case")).to_have_text("已保存")
            saved_cases_response = page.request.get(f"{base_url}/api/multiturn-cases")
            assert saved_cases_response.ok, saved_cases_response.text()
            saved_cases = saved_cases_response.json()
            saved_case = next(item for item in saved_cases
                              if item.get("title") == smoke_name or item.get("name") == smoke_name)
            page.locator("#multiturn-case-name").fill("未保存的名称更改")
            page.locator("#multiturn-case-select").select_option(f"saved:{saved_case['id']}")
            page.locator("#load-multiturn-case").click()
            expect(page.locator("#multiturn-case-name")).to_have_value(smoke_name)
            turns = saved_case["turns"]

            with page.expect_response(
                lambda response: response.request.method == "POST"
                and response.url.endswith("/api/conversation-runs"),
                timeout=args.timeout * 1000,
            ) as completed:
                page.locator("#run-multiturn").click()
            response = completed.value
            assert response.status == 201, response.text()
            result = response.json()
            assert result["turn_count"] == 3 and len(result["candidates"]) == 1, result
            candidate = result["candidates"][0]
            assert candidate["model"] == model and len(candidate["turns"]) == 3, candidate
            for index, turn in enumerate(candidate["turns"]):
                assert turn["response"].strip() and not turn.get("error"), turn
                expected_context = [{"role": "system", "content": candidate["system_prompt"]}]
                for earlier in range(index):
                    expected_context.extend([
                        {"role": "user", "content": turns[earlier]["user"]},
                        {"role": "assistant", "content": candidate["turns"][earlier]["response"]},
                    ])
                expected_context.append({"role": "user", "content": turns[index]["user"]})
                assert turn["history"][:-1] == expected_context, (index, turn["history"], expected_context)

            expect(page.locator(".conversation-turn-result")).to_have_count(3)
            reply_cards = page.locator(".conversation-reply")
            expect(reply_cards).to_have_count(3)
            for index, turn in enumerate(candidate["turns"]):
                assert reply_cards.nth(index).locator(".response").inner_text() == turn["response"]
            review_inputs = (
                (0, "pass", "人工确认第一轮回答"),
                (1, "fail", "人工记录第二轮问题"),
            )
            for index, status, note in review_inputs:
                card = reply_cards.nth(index)
                card.locator(".conversation-review-status").select_option(status)
                card.locator(".conversation-review-note").fill(note)
                card.locator(".save-conversation-review").click()
                expect(card.locator(".conversation-review-save-status")).to_have_text("已保存")

            run_id = result["id"]
            page.goto(base_url)
            page.locator("#show-conversations").click()
            expect(page.locator(f'#saved-conversation option[value="{run_id}"]')).to_have_count(1)
            page.locator("#saved-conversation").select_option(run_id)
            page.locator("#load-conversation").click()
            expect(page.locator(".conversation-turn-result")).to_have_count(3)
            expect(page.locator(".conversation-reply").nth(0).locator(".conversation-review-status")).to_have_value("pass")
            expect(page.locator(".conversation-reply").nth(0).locator(".conversation-review-note")).to_have_value("人工确认第一轮回答")
            expect(page.locator(".conversation-reply").nth(1).locator(".conversation-review-status")).to_have_value("fail")
            with page.expect_download() as downloaded:
                page.locator("#conversation-export").click()
            export_path = output / "conversation-result.json"
            downloaded.value.save_as(export_path)
            exported = json.loads(export_path.read_text(encoding="utf-8"))
            assert exported["id"] == run_id and len(exported["candidates"][0]["turns"]) == 3
            assert exported["manual_reviews"]["0"]["1"]["status"] == "pass"
            assert exported["manual_reviews"]["0"]["2"]["status"] == "fail"

            page.locator("#show-shootouts").click()
            single_turn_cases = page.locator('#case-list input[type="checkbox"]')
            expect(single_turn_cases).to_have_count(1)
            single_turn_cases.first.check()
            for card, template_name in zip(page.locator(".variant-card").all(), ("Extract Concise", "Extract Careful")):
                card.locator(".template-select").select_option(label=template_name)
                card.locator(".variant-name").fill(template_name)
            with page.expect_response(
                lambda item: item.request.method == "POST" and item.url.endswith("/api/evaluations"),
                timeout=args.timeout * 1000,
            ) as single_completed:
                page.locator("#run-button").click()
            single_response = single_completed.value
            assert single_response.status == 201, single_response.text()
            single_result = single_response.json()
            assert single_result["case_count"] == 1 and len(single_result["variants"]) == 2
            assert all(not row.get("error") and row["response"].strip()
                       for variant in single_result["variants"] for row in variant["rows"]), single_result
            browser.close()

        summary = {
            "model": model,
            "provider": config["provider"]["type"],
            "sample_id": sample["id"],
            "saved_case_id": saved_case["id"],
            "conversation_run_id": run_id,
            "conversation_turns": 3,
            "previous_real_answers_in_next_requests": True,
            "turn_reviews_saved_reopened": True,
            "json_export": str(export_path),
            "single_turn_evaluation_id": single_result["id"],
            "single_turn_case_count": single_result["case_count"],
        }
        (output / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    raise SystemExit(main())
