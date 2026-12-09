"""Run a tiny local-provider evaluation and verify its usage and cost report."""

import json
import math
import sys
import tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import yaml


ROOT = Path(__file__).resolve().parents[1]
MODEL = "cost-report-deterministic-smoke"
VARIANTS = ("精简提示词", "详细提示词")
sys.path.insert(0, str(ROOT / "src"))

from prompt_arena.runner import EvaluationRunner, load_cases
from prompt_arena.server import create_handler, load_config


class LocalProviderHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
        prompt = "\n".join(str(message.get("content", "")) for message in payload.get("messages", []))
        input_tokens, output_tokens = (13, 4) if "仔细思考" in prompt else (5, 2)
        body = json.dumps({
            "choices": [{"message": {"content": "巴黎"}}],
            "usage": {
                "prompt_tokens": input_tokens,
                "completion_tokens": output_tokens,
                "total_tokens": input_tokens + output_tokens,
            },
        }).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


def request(base_url: str, path: str, payload: dict | None = None, method: str | None = None):
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if body is not None else {}
    req = Request(base_url + path, data=body, headers=headers, method=method)
    try:
        with urlopen(req, timeout=30) as response:
            return response.status, response.read(), dict(response.headers.items())
    except HTTPError as error:
        return error.code, error.read(), dict(error.headers.items())


def json_request(base_url: str, path: str, payload: dict | None = None, method: str | None = None):
    status, body, _ = request(base_url, path, payload, method)
    if status not in {200, 201}:
        raise RuntimeError(f"{method or 'GET'} {path} 返回 HTTP {status}: {body.decode('utf-8', 'replace')}")
    return json.loads(body)


def check_results_page(base_url: str, evaluation_id: str) -> None:
    from playwright.sync_api import expect, sync_playwright

    page_errors: list[str] = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page()
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        try:
            page.goto(f"{base_url}/#evaluation={evaluation_id}")
            rows = page.locator("#cost-report-rows tr")
            expect(rows).to_have_count(2, timeout=20_000)
            headers = page.locator(".cost-report-table thead th")
            expect(headers).to_have_text(["提示词版本", "模型", "输入 token", "输出 token", "估算费用"])
            for name, input_tokens, output_tokens, cost in (
                (VARIANTS[0], 5, 2, "$0.000020"),
                (VARIANTS[1], 13, 4, "$0.000046"),
            ):
                row = rows.filter(has_text=name)
                expect(row).to_contain_text(str(input_tokens))
                expect(row).to_contain_text(str(output_tokens))
                expect(row).to_contain_text(cost)

            settings = page.locator(".cost-price-settings")
            settings.locator("summary").click()
            editor = page.locator(f'.cost-price-editor[data-model="{MODEL}"]')
            expect(editor.locator('[data-price="input"]')).to_be_visible()
            expect(editor.locator('[data-price="output"]')).to_be_visible()
            assert editor.locator('[data-price="input"]').input_value() == "2"
            assert editor.locator('[data-price="output"]').input_value() == "5"
            editor.locator('[data-price="input"]').fill("3")
            editor.locator('[data-price="output"]').fill("6")
            editor.get_by_role("button", name="保存单价").click()
            expect(page.locator("#cost-report-status")).to_contain_text("费用估算已更新", timeout=10_000)
            for name, cost in ((VARIANTS[0], "$0.000027"), (VARIANTS[1], "$0.000063")):
                expect(rows.filter(has_text=name)).to_contain_text(cost)
            assert editor.locator('[data-price="input"]').input_value() == "3"
            assert editor.locator('[data-price="output"]').input_value() == "6"
        finally:
            browser.close()
    assert not page_errors, f"结果页产生浏览器错误：{page_errors}"


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="cost-report-smoke-", dir=ROOT) as scratch:
        work = Path(scratch)
        cases_path = work / "cases.jsonl"
        cases_path.write_text(json.dumps({
            "id": "paris-capital",
            "input": {"question": "法国的首都是哪里？"},
            "expected": "巴黎",
            "checks": [{"type": "exact", "expected": "巴黎"}],
        }, ensure_ascii=False) + "\n", encoding="utf-8")
        templates_path = work / "templates"
        templates_path.mkdir()
        storage_path = work / "results"
        storage_path.mkdir()

        provider = ThreadingHTTPServer(("127.0.0.1", 0), LocalProviderHandler)
        provider_worker = Thread(target=provider.serve_forever, daemon=True)
        provider_worker.start()
        config_path = work / "prompt-arena.yaml"
        config_path.write_text(yaml.safe_dump({
            "cases": str(cases_path),
            "templates_dir": str(templates_path),
            "conversation_scenarios_dir": str(work / "no-scenarios"),
            "failure_workbench_dir": str(work / "repair-datasets"),
            "storage_dir": str(storage_path),
            "provider": {
                "type": "openai-compatible",
                "base_url": f"http://127.0.0.1:{provider.server_port}/v1",
                "model": MODEL,
                "temperature": 0,
                "timeout": 10,
            },
        }), encoding="utf-8")

        app = None
        app_worker = None
        try:
            config, _ = load_config(config_path)
            runner = EvaluationRunner(config, load_cases(cases_path), config["storage_path"])
            app = ThreadingHTTPServer(("127.0.0.1", 0), create_handler(config, runner))
            app_worker = Thread(target=app.serve_forever, daemon=True)
            app_worker.start()
            base_url = f"http://127.0.0.1:{app.server_port}"

            status, page, _ = request(base_url, "/")
            assert status == 200 and "模型选型".encode("utf-8") in page
            variants = [
                {"name": VARIANTS[0], "model": MODEL, "template": "回答：{{input.question}}"},
                {"name": VARIANTS[1], "model": MODEL, "template": "请仔细思考后回答：{{input.question}}"},
            ]
            evaluation = json_request(base_url, "/api/evaluations", {"variants": variants}, "POST")
            evaluation_id = evaluation["id"]
            run_candidates = {item["name"]: item for item in evaluation["variants"]}
            assert set(run_candidates) == set(VARIANTS)
            assert all(item["rows"][0]["passed"] for item in run_candidates.values())
            assert run_candidates[VARIANTS[0]]["rows"][0]["input_tokens"] == 5
            assert run_candidates[VARIANTS[1]]["rows"][0]["output_tokens"] == 4

            prices_url = f"/api/evaluations/{evaluation_id}/model-value-map/prices"
            first_prices = {"prices": {MODEL: {
                "input_price_per_million": 1,
                "output_price_per_million": 1,
            }}}
            json_request(base_url, prices_url, first_prices, "PUT")
            report = json_request(base_url, f"/api/evaluations/{evaluation_id}")["cost_report"]
            candidates = {item["variant"]: item for item in report["candidates"]}
            assert candidates[VARIANTS[0]]["total_input_tokens"] == 5
            assert candidates[VARIANTS[0]]["total_output_tokens"] == 2
            assert math.isclose(candidates[VARIANTS[0]]["estimated_cost_usd"], 0.000007)
            assert math.isclose(candidates[VARIANTS[1]]["estimated_cost_usd"], 0.000017)

            changed_prices = {"prices": {MODEL: {
                "input_price_per_million": 2,
                "output_price_per_million": 5,
            }}}
            updated = json_request(base_url, prices_url, changed_prices, "PUT")
            candidates = {item["variant"]: item for item in updated["candidates"]}
            assert math.isclose(candidates[VARIANTS[0]]["estimated_cost_usd"], 0.000020)
            assert math.isclose(candidates[VARIANTS[1]]["estimated_cost_usd"], 0.000046)
            check_results_page(base_url, evaluation_id)

            final_report = json_request(base_url, f"/api/evaluations/{evaluation_id}")["cost_report"]
            assert final_report["prices"][MODEL]["input_price_per_million"] == 3
            assert final_report["prices"][MODEL]["output_price_per_million"] == 6
            candidates = {item["variant"]: item for item in final_report["candidates"]}
            assert math.isclose(candidates[VARIANTS[0]]["estimated_cost_usd"], 0.000027)
            assert math.isclose(candidates[VARIANTS[1]]["estimated_cost_usd"], 0.000063)

            status, html_report, _ = request(base_url, f"/api/evaluations/{evaluation_id}/report.html?download=1")
            report_html = html_report.decode("utf-8")
            assert status == 200
            for text in ("输入 / 输出令牌", "输入 / 输出单价（美元 / 百万令牌）", "估算费用（美元）",
                         "美元 / 百万令牌", *VARIANTS, "输入 5 / 输出 2", "输入 13 / 输出 4",
                         "$3 / $6", "$0.000027", "$0.000063"):
                assert text in report_html, f"导出报告缺少 {text!r}"

            print(json.dumps({
                "evaluation_id": evaluation_id,
                "model": MODEL,
                "variants": {
                    name: {
                        "input_tokens": candidates[name]["total_input_tokens"],
                        "output_tokens": candidates[name]["total_output_tokens"],
                        "estimated_cost_usd": candidates[name]["estimated_cost_usd"],
                    }
                    for name in VARIANTS
                },
                "price_update_recalculated_cost": True,
                "html_report_includes_usage_and_cost": True,
            }, ensure_ascii=False, indent=2))
        finally:
            if app is not None:
                app.shutdown()
                app.server_close()
            if app_worker is not None:
                app_worker.join(timeout=5)
            provider.shutdown()
            provider.server_close()
            provider_worker.join(timeout=5)


if __name__ == "__main__":
    main()
