"""用真实 OpenAI 兼容模型验证模型选型页面和费用估算。"""

import csv
import json
import math
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Lock, Thread
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

import yaml


ROOT = Path(__file__).resolve().parents[1]
EXAMPLE_DIR = ROOT / "examples" / "model_value_map"
INPUT_PRICE = 0.25
OUTPUT_PRICE = 1.25
sys.path.insert(0, str(ROOT / "src"))

from prompt_arena.cli import ChineseArgumentParser


def free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def api_base_url() -> str:
    base = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    if base.endswith("/chat/completions"):
        base = base.removesuffix("/chat/completions")
    return base if base.endswith("/v1") else f"{base}/v1"


def request_headers() -> dict[str, str]:
    headers = {"User-Agent": "PromptArena/1.0"}
    if os.environ.get("OPENAI_API_KEY"):
        headers["Authorization"] = f"Bearer {os.environ['OPENAI_API_KEY']}"
    return headers


def available_models() -> list[str]:
    try:
        with urlopen(Request(f"{api_base_url()}/models", headers=request_headers()), timeout=20) as response:
            data = json.loads(response.read())
    except Exception:
        raise RuntimeError("无法读取模型列表，请检查真实服务配置，或使用 --model-a 和 --model-b 指定模型。") from None
    models = [item.get("id") for item in data.get("data", []) if isinstance(item, dict) and item.get("id")]
    if len(models) < 2:
        raise RuntimeError("模型服务至少需要提供两个模型，或通过 --model-a 和 --model-b 指定模型。")
    return models


class RecordingProxy(ThreadingHTTPServer):
    def __init__(self, upstream: str, case_inputs: dict[str, str], *, strip_usage_model: str,
                 strip_usage_case: str):
        self.upstream = upstream
        self.case_inputs = case_inputs
        self.strip_usage_model = strip_usage_model
        self.strip_usage_case = strip_usage_case
        self.calls: list[dict[str, object]] = []
        self.calls_lock = Lock()
        super().__init__(("127.0.0.1", 0), self.handler_type())

    def handler_type(self):
        proxy = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                return

            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                try:
                    payload = json.loads(body)
                    message_text = "\n".join(
                        str(message.get("content", ""))
                        for message in payload.get("messages", [])
                        if isinstance(message, dict)
                    )
                    case_id = next((item_id for item_id, text in proxy.case_inputs.items() if text in message_text), None)
                    call = {"case_id": case_id, "model": payload.get("model")}
                except (TypeError, ValueError):
                    call = {"case_id": None, "model": None}

                headers = {"Content-Type": "application/json", "User-Agent": "PromptArena/1.0"}
                authorization = self.headers.get("Authorization")
                if authorization:
                    headers["Authorization"] = authorization
                request = Request(f"{proxy.upstream}/chat/completions", data=body, headers=headers, method="POST")
                try:
                    with urlopen(request, timeout=180) as response:
                        status, response_body = response.status, response.read()
                        content_type = response.headers.get("Content-Type", "application/json")
                except HTTPError as error:
                    status, response_body = error.code, error.read()
                    content_type = error.headers.get("Content-Type", "application/json")
                except Exception:
                    status, response_body, content_type = 502, b'{"error":"upstream request failed"}', "application/json"
                try:
                    response_json = json.loads(response_body)
                    call["usage"] = response_json.get("usage") if isinstance(response_json, dict) else None
                    strip_usage = (
                        status == 200
                        and call.get("model") == proxy.strip_usage_model
                        and call.get("case_id") == proxy.strip_usage_case
                        and isinstance(response_json, dict)
                        and "usage" in response_json
                    )
                    call["usage_stripped"] = strip_usage
                    if strip_usage:
                        # Retain the real answer and all response fields except usage.
                        del response_json["usage"]
                        response_body = json.dumps(response_json, ensure_ascii=False).encode("utf-8")
                except (TypeError, ValueError):
                    call["usage"] = None
                    call["usage_stripped"] = False
                call["status"] = status
                with proxy.calls_lock:
                    proxy.calls.append(call)
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(response_body)))
                self.end_headers()
                self.wfile.write(response_body)

        return Handler


def request_json(url: str, payload: dict[str, object] | None = None, method: str | None = None) -> dict[str, object]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    verb = method or ("POST" if payload is not None else "GET")
    request = Request(url, data=data, headers={"Content-Type": "application/json"}, method=verb)
    with urlopen(request, timeout=180) as response:
        return json.loads(response.read())


def wait_for_app(url: str, process: subprocess.Popen[bytes]) -> None:
    import time

    for _ in range(100):
        if process.poll() is not None:
            raise RuntimeError("Prompt Arena 服务启动失败，请查看烟测日志。")
        try:
            request_json(f"{url}/api/config")
            return
        except Exception:
            time.sleep(0.2)
    raise RuntimeError("等待 Prompt Arena 服务启动超时。")


def sanitized_startup_log(log_path: Path) -> str:
    log_lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
    log_text = "\n".join(log_lines[-30:])
    api_key = os.environ.get("OPENAI_API_KEY")
    if api_key:
        log_text = log_text.replace(api_key, "<已脱敏>")
    log_text = re.sub(r"(?i)\bBearer\s+[^\s,;\"']+", "Bearer <已脱敏>", log_text)
    log_text = re.sub(r"\bsk-[A-Za-z0-9_-]{8,}", "<已脱敏>", log_text)
    return log_text or "（服务未输出日志）"


def expected_cost(rows: list[dict[str, object]]) -> float:
    return sum(
        (float(row["input_tokens"]) * INPUT_PRICE + float(row["output_tokens"]) * OUTPUT_PRICE) / 1_000_000
        for row in rows
    )


def check_browser(app_url: str, evaluation_id: str, candidates: list[dict[str, object]], work: Path) -> dict[str, object]:
    from playwright.sync_api import expect, sync_playwright

    page_errors: list[str] = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(accept_downloads=True)
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        page.goto(f"{app_url}/model-value-map.html?evaluation_id={quote(evaluation_id)}")
        recommended = [candidate for candidate in candidates if candidate["failure_count"] == 0]
        expect(page.locator("#candidate-rows tr")).to_have_count(len(recommended), timeout=20_000)
        expect(page.locator("#value-chart .chart-point")).to_have_count(len(recommended))
        assert page.locator("#exclude-failures").is_checked()

        def visible_models() -> set[str]:
            return {
                row.locator("td").first.locator("small").inner_text()
                for row in page.locator("#candidate-rows tr").all()
                if row.locator("td").first.locator("small").count()
            }

        expected_recommended = {str(candidate["model"]) for candidate in recommended}
        assert visible_models() == expected_recommended, visible_models()
        page.locator("#exclude-failures").uncheck()
        expect(page.locator("#candidate-rows tr")).to_have_count(len(candidates))
        expect(page.locator("#value-chart .chart-point")).to_have_count(len(candidates))
        assert "exclude_failures=false" in page.locator("#csv-export").get_attribute("href")

        editors = page.locator(".price-editor")
        expect(editors).to_have_count(len(candidates))
        for editor in editors.all():
            model = editor.get_attribute("data-model")
            editor.locator('[data-price="input"]').fill(str(INPUT_PRICE))
            editor.locator('[data-price="output"]').fill(str(OUTPUT_PRICE))
            with page.expect_response(lambda response: response.request.method == "PATCH"
                                      and response.url.endswith("/model-value-map/prices")) as saved:
                editor.locator(".save-price").click()
            assert saved.value.status == 200, saved.value.text()
            assert json.loads(saved.value.request.post_data or "{}") == {
                "model": model,
                "price": {
                    "input_price_per_million": INPUT_PRICE,
                    "output_price_per_million": OUTPUT_PRICE,
                },
            }

        api_data = request_json(f"{app_url}/api/evaluations/{evaluation_id}/model-value-map")
        by_model = {candidate["model"]: candidate for candidate in api_data["candidates"]}
        manual: dict[str, dict[str, float | None]] = {}
        for candidate in candidates:
            model = candidate["model"]
            updated = by_model[model]
            rows = updated["rows"]
            complete_rows = [row for row in rows
                             if row.get("input_tokens") is not None and row.get("output_tokens") is not None]
            assert len(complete_rows) == len(rows) - int(updated["missing_usage_count"]), updated
            for row in complete_rows:
                row_cost = (row["input_tokens"] * INPUT_PRICE + row["output_tokens"] * OUTPUT_PRICE) / 1_000_000
                assert math.isclose(row["estimated_cost_usd"], row_cost, rel_tol=1e-10), row
            if updated["missing_usage_count"]:
                assert updated["missing_usage_count"] == 1, updated
                assert updated["estimated_cost_usd"] is None and updated["cost_status"] == "未知", updated
                assert "1 个调用缺少输入或输出 token 用量" in updated["cost_unknown_reasons"], updated
                assert len(complete_rows) == len(rows) - 1
                manual[model] = {"first_row_cost_usd": None, "total_cost_usd": None}
            else:
                first_row = rows[0]
                first_cost = (first_row["input_tokens"] * INPUT_PRICE + first_row["output_tokens"] * OUTPUT_PRICE) / 1_000_000
                total_cost = expected_cost(rows)
                assert math.isclose(first_row["estimated_cost_usd"], first_cost, rel_tol=1e-10), first_row
                assert math.isclose(updated["estimated_cost_usd"], total_cost, rel_tol=1e-10), updated
                manual[model] = {"first_row_cost_usd": first_cost, "total_cost_usd": total_cost}

        missing_usage_candidate = next(item for item in by_model.values() if item["missing_usage_count"])
        complete_candidate = next(item for item in by_model.values() if not item["missing_usage_count"])
        missing_model = str(missing_usage_candidate["model"])
        complete_model = str(complete_candidate["model"])
        assert len(by_model) == 2 and missing_model != complete_model, by_model

        expect(page.locator("#candidate-details .candidate-detail")).to_have_count(len(candidates))
        visible = page.locator("#candidate-rows tr")
        assert len(candidates) == visible.count()
        assert page.locator(".candidate-metrics").first.evaluate(
            "element => getComputedStyle(element).gridTemplateColumns.split(' ').length"
        ) == 3

        expected_metric_labels = ["成功调用数", "通过题数", "失败 / 未通过题数", "平均得分", "平均耗时", "估算费用"]
        for candidate in by_model.values():
            detail = page.locator("#candidate-details .candidate-detail").filter(has_text=str(candidate["model"]))
            detail.evaluate("element => { element.open = true; }")
            metrics = detail.locator(".candidate-metrics")
            assert metrics.locator("dt").all_text_contents() == expected_metric_labels
            expected_values = page.evaluate("""candidate => {
              const tokens = value => value == null ? '未知'
                : new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 0 }).format(value);
              const number = value => value == null ? '未知'
                : new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 1 }).format(value);
              const money = value => new Intl.NumberFormat('en-US', {
                style: 'currency', currency: 'USD', minimumFractionDigits: 6, maximumFractionDigits: 6,
              }).format(value);
              const reasons = candidate.cost_unknown_reasons || [];
              const cost = candidate.estimated_cost_usd == null || candidate.cost_status !== '已估算'
                ? `未知（${reasons.length ? reasons.join('、') : '单价或成功调用用量不完整'}）`
                : money(candidate.estimated_cost_usd);
              return [
                `${tokens(candidate.successful_count)} / ${tokens(candidate.case_count)}`,
                `${tokens(candidate.passed_count)} / ${tokens(candidate.case_count)}`,
                `${tokens(candidate.failure_count)} / ${tokens(candidate.case_count)}`,
                candidate.average_score == null ? '未知' : `${number(candidate.average_score * 100)}%`,
                candidate.avg_latency_ms == null ? '未知' : `${number(candidate.avg_latency_ms)} 毫秒`,
                cost,
              ];
            }""", candidate)
            assert metrics.locator("dd").all_text_contents() == expected_values, candidate

        missing_row = page.locator("#candidate-rows tr").filter(has_text=missing_model)
        expect(missing_row).to_contain_text("未知")
        missing_detail = page.locator("#candidate-details .candidate-detail").filter(has_text=missing_model)
        missing_detail.locator("summary").click()
        expect(missing_detail).to_contain_text("1 个调用缺少输入或输出 token 用量")
        expect(missing_detail).to_contain_text("未知")
        chart_points = page.locator("#value-chart .chart-point").evaluate_all(
            "points => points.map(point => ({"
            "title: point.querySelector('title')?.textContent || '', "
            "fill: point.querySelector('circle')?.getAttribute('fill')"
            "}))"
        )
        missing_chart_point = next(point for point in chart_points if missing_model in point["title"])
        assert "未知" in missing_chart_point["title"]
        assert "1 个调用缺少输入或输出 token 用量" in missing_chart_point["title"]
        assert missing_chart_point["fill"] == "white", missing_chart_point

        score_cutoff = max(float(candidate["average_score"]) for candidate in candidates) * 100
        max_latency = max(float(candidate["avg_latency_ms"]) for candidate in candidates)
        min_latency = min(float(candidate["avg_latency_ms"]) for candidate in candidates)
        min_latency_models = sum(float(candidate["avg_latency_ms"]) == min_latency for candidate in candidates)
        page.locator("#minimum-score").fill(str(score_cutoff))
        expected_score_models = {str(candidate["model"]) for candidate in candidates
                                 if float(candidate["average_score"]) * 100 >= score_cutoff}
        expect(page.locator("#candidate-rows tr")).to_have_count(len(expected_score_models))
        assert visible_models() == expected_score_models, visible_models()
        exclusion_score_cutoff = score_cutoff + 0.01
        page.locator("#minimum-score").fill(str(exclusion_score_cutoff))
        expect(page.locator("#candidate-rows tr")).to_have_count(1)
        expect(page.locator("#candidate-rows")).to_contain_text("没有候选模型符合当前筛选条件")
        page.locator("#minimum-score").fill("")
        page.locator("#maximum-latency").fill(str(max_latency))
        expect(page.locator("#candidate-rows tr")).to_have_count(len(candidates))
        page.locator("#maximum-latency").fill(str(min_latency))
        expect(page.locator("#candidate-rows tr")).to_have_count(min_latency_models)
        expected_latency_models = {str(candidate["model"]) for candidate in candidates
                                   if float(candidate["avg_latency_ms"]) <= min_latency}
        assert visible_models() == expected_latency_models, visible_models()
        page.locator("#maximum-latency").fill("")

        # Use the server's exact aggregate value so the inclusive budget boundary
        # is not shifted by Python's independently summed float rounding.
        complete_cost = float(by_model[complete_model]["estimated_cost_usd"])
        assert complete_cost > 0, manual
        page.locator("#maximum-budget").fill(str(complete_cost))
        expect(page.locator("#candidate-rows tr")).to_have_count(1)
        assert complete_model in page.locator("#candidate-rows").inner_text()
        assert missing_model not in page.locator("#candidate-rows").inner_text()
        page.locator("#minimum-score").fill(str(exclusion_score_cutoff))
        expected_models = {str(candidate["model"]) for candidate in candidates
                           if float(candidate["average_score"]) * 100 >= exclusion_score_cutoff
                           and candidate["model"] == complete_model}
        expect(page.locator("#candidate-rows tr")).to_have_count(max(1, len(expected_models)))
        assert visible_models() == expected_models, visible_models()
        if not expected_models:
            expect(page.locator("#candidate-rows")).to_contain_text("没有候选模型符合当前筛选条件")
            expect(page.locator("#candidate-rows td.value-empty")).to_have_attribute("colspan", "6")

        # The minimum-score filter remains active; no candidate can fit a zero budget.
        page.locator("#maximum-budget").fill("0")
        expect(page.locator("#candidate-rows tr")).to_have_count(1)
        expect(page.locator("#candidate-rows")).to_contain_text("没有候选模型")
        page.locator("#clear-filters").click()
        assert page.locator("#exclude-failures").is_checked()
        assert "exclude_failures=true" in page.locator("#csv-export").get_attribute("href")
        expect(page.locator("#candidate-rows tr")).to_have_count(len(recommended))
        page.locator("#exclude-failures").uncheck()
        expect(page.locator("#candidate-rows tr")).to_have_count(len(candidates))

        with page.expect_download() as download:
            page.locator("#csv-export").click()
        csv_path = work / "模型选型结果.csv"
        download.value.save_as(csv_path)
        with csv_path.open(encoding="utf-8-sig", newline="") as csv_file:
            csv_rows = list(csv.DictReader(csv_file))
        assert len(csv_rows) == len(candidates) * 3, len(csv_rows)
        assert all(row["价格口径"] == "USD / 1,000,000 tokens" for row in csv_rows), csv_rows[0]
        usage_missing_csv_rows = [row for row in csv_rows if row["模型"] == missing_model]
        complete_csv_rows = [row for row in csv_rows if row["模型"] == complete_model]
        assert len(usage_missing_csv_rows) == len(complete_csv_rows) == 3, csv_rows
        assert all(row["费用状态"] == "未知" and row["汇总估算费用（美元）"] == ""
                   for row in usage_missing_csv_rows), usage_missing_csv_rows
        missing_usage_csv_row = next(row for row in usage_missing_csv_rows if row["题目编号"] == missing_usage_candidate["rows"][0]["case_id"]
                                     and not row["输入 token"] and not row["输出 token"])
        assert missing_usage_csv_row["单题估算费用（美元）"] == ""
        assert "缺少输入或输出 token 用量" in missing_usage_csv_row["费用缺失项"]
        assert all(row["费用状态"] == "已估算" for row in complete_csv_rows), complete_csv_rows

        cleared_model = complete_model
        editor = page.locator(f'.price-editor[data-model="{cleared_model}"]')
        with page.expect_response(lambda response: response.request.method == "DELETE"
                                  and "/model-value-map/prices/" in response.url) as cleared:
            editor.locator(".clear-price").click()
        assert cleared.value.status == 200, cleared.value.text()
        api_after_clear = cleared.value.json()
        cleared_candidate = next(item for item in api_after_clear["candidates"] if item["model"] == cleared_model)
        assert cleared_candidate["estimated_cost_usd"] is None
        assert cleared_candidate["cost_status"] == "未知"
        assert "未填写输入单价" in cleared_candidate["cost_unknown_reasons"]
        page.locator("#maximum-budget").fill("100")
        expect(page.locator("#candidate-rows tr")).to_have_count(1)
        assert cleared_model not in page.locator("#candidate-rows").inner_text()
        page.locator("#clear-filters").click()
        expect(page.locator("#candidate-rows tr")).to_have_count(len(recommended))
        page.locator("#exclude-failures").uncheck()
        expect(page.locator("#candidate-rows tr")).to_have_count(len(candidates))
        assert missing_model in page.locator("#candidate-rows").inner_text()
        with page.expect_download() as unknown_price_download:
            page.locator("#csv-export").click()
        unknown_price_download.value.save_as(work / "模型选型结果-缺价.csv")
        with (work / "模型选型结果-缺价.csv").open(encoding="utf-8-sig", newline="") as csv_file:
            unknown_price_rows = list(csv.DictReader(csv_file))
        missing_usage_rows = [row for row in unknown_price_rows if row["模型"] == missing_model]
        missing_price_rows = [row for row in unknown_price_rows if row["模型"] == complete_model]
        assert all(row["费用状态"] == "未知" and row["汇总估算费用（美元）"] == ""
                   for row in missing_usage_rows + missing_price_rows), unknown_price_rows
        assert all("缺少输入或输出 token 用量" in row["费用缺失项"] for row in missing_usage_rows), missing_usage_rows
        assert all("未填写输入单价" in row["费用缺失项"] and "未填写输出单价" in row["费用缺失项"]
                   for row in missing_price_rows), missing_price_rows
        assert not page_errors, page_errors
        browser.close()
    return {"manual_costs": manual, "cleared_model": cleared_model,
            "csv_rows": len(csv_rows), "filtered_candidates": sorted(expected_models)}


def main() -> None:
    parser = ChineseArgumentParser(
        prog="smoke_model_value_map",
        description="用真实模型服务验证模型选型页面、费用估算、筛选和 CSV 导出。",
    )
    parser.add_argument("--model-a", help="第一个真实模型，默认使用服务模型列表中的首个模型。")
    parser.add_argument("--model-b", help="第二个真实模型，默认使用服务模型列表中的另一个模型。")
    parser.add_argument("--timeout", type=int, default=180, help="单次模型调用的最长等待秒数。")
    args = parser.parse_args()

    if not os.environ.get("OPENAI_API_KEY"):
        parser.error("请设置 OPENAI_API_KEY。")
    discovered = available_models() if not (args.model_a and args.model_b) else []
    model_a = args.model_a or os.environ.get("OPENAI_MODEL_A") or discovered[0]
    model_b = args.model_b or os.environ.get("OPENAI_MODEL_B") or next(
        (model for model in discovered if model != model_a), None
    )
    if not model_b:
        parser.error("请通过 --model-b 或 OPENAI_MODEL_B 指定与第一个不同的模型。")
    if model_a == model_b:
        parser.error("两个模型名称必须不同，才能执行同题对比。")

    cases = [json.loads(line) for line in (EXAMPLE_DIR / "cases.jsonl").read_text(encoding="utf-8").splitlines() if line]
    case_ids = [case["id"] for case in cases]
    case_inputs = {case["id"]: case["input"]["text"] for case in cases}
    template = (EXAMPLE_DIR / "extract_fields_zh.txt").read_text(encoding="utf-8").strip()

    temporary_root = ROOT / ".prompt-arena"
    temporary_root.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="model-value-map-", dir=temporary_root) as temporary:
        work = Path(temporary)
        proxy = RecordingProxy(
            api_base_url(), case_inputs, strip_usage_model=model_a, strip_usage_case=case_ids[0]
        )
        proxy_thread = Thread(target=proxy.serve_forever, daemon=True)
        proxy_thread.start()
        app_port = free_port()
        app_url = f"http://127.0.0.1:{app_port}"
        config = {
            "cases": str(EXAMPLE_DIR / "cases.jsonl"),
            "templates_dir": str(EXAMPLE_DIR),
            "storage_dir": str(work / "results"),
            "provider": {"type": "openai-compatible", "base_url": f"http://127.0.0.1:{proxy.server_port}/v1",
                         "model": model_a, "api_key": "${OPENAI_API_KEY}", "temperature": 0, "timeout": args.timeout},
            "server": {"host": "127.0.0.1", "port": app_port},
        }
        config_path = work / "prompt-arena.yaml"
        config_path.write_text(yaml.safe_dump(config, allow_unicode=True, sort_keys=False), encoding="utf-8")
        environment = os.environ.copy()
        environment["PYTHONPATH"] = str(ROOT / "src")
        log_path = work / "server.log"
        log_file = log_path.open("wb")
        server = subprocess.Popen(
            [sys.executable, "-m", "prompt_arena.cli", "serve", "--config", str(config_path)],
            cwd=ROOT, env=environment, stdout=log_file, stderr=subprocess.STDOUT,
        )
        try:
            try:
                wait_for_app(app_url, server)
            except RuntimeError:
                log_file.flush()
                raise RuntimeError(
                    f"Prompt Arena 服务启动失败，最近日志如下（密钥已脱敏）：\n{sanitized_startup_log(log_path)}"
                ) from None

            result = request_json(f"{app_url}/api/evaluations", {
                "variants": [
                    {"name": model_a, "model": model_a, "template": template},
                    {"name": model_b, "model": model_b, "template": template},
                ],
                "case_ids": case_ids,
            })
            assert result["case_count"] == len(case_ids), result
            assert [variant["model"] for variant in result["variants"]] == [model_a, model_b], result
            assert all(len(variant["rows"]) == len(case_ids) for variant in result["variants"]), result
            assert all(not row.get("error") and row.get("response") for variant in result["variants"]
                       for row in variant["rows"]), result
            assert len(proxy.calls) == len(case_ids) * 2, proxy.calls
            assert all(call["status"] == 200 and call.get("usage") for call in proxy.calls), proxy.calls
            assert {call["case_id"] for call in proxy.calls} == set(case_ids), proxy.calls
            stripped_calls = [call for call in proxy.calls if call.get("usage_stripped")]
            assert len(stripped_calls) == 1, proxy.calls
            stripped_call = stripped_calls[0]
            assert stripped_call["model"] == model_a and stripped_call["case_id"] == case_ids[0], stripped_call
            assert isinstance(stripped_call["usage"], dict)
            assert stripped_call["usage"].get("prompt_tokens") is not None
            assert stripped_call["usage"].get("completion_tokens") is not None

            map_data = request_json(f"{app_url}/api/evaluations/{result['id']}/model-value-map")
            assert len(map_data["candidates"]) == 2, map_data
            for candidate in map_data["candidates"]:
                assert candidate["successful_count"] == len(case_ids), candidate
                assert candidate["avg_latency_ms"] is not None, candidate
                successful_rows = [row for row in candidate["rows"] if row["call_status"] == "成功"]
                observed_latencies = [row["latency_ms"] for row in successful_rows]
                assert all(latency is not None for latency in observed_latencies), candidate
                expected_avg_latency = sum(observed_latencies) / len(observed_latencies)
                assert math.isclose(candidate["avg_latency_ms"], expected_avg_latency, rel_tol=1e-10), candidate
                for call_row in candidate["rows"]:
                    assert call_row["call_status"] == "成功" and call_row["latency_ms"] is not None, call_row
                if candidate["model"] == model_a:
                    assert candidate["missing_usage_count"] == 1, candidate
                    missing_row = next(row for row in candidate["rows"] if row["case_id"] == case_ids[0])
                    assert missing_row["input_tokens"] is None and missing_row["output_tokens"] is None, missing_row
                    assert "1 个调用缺少输入或输出 token 用量" in candidate["cost_unknown_reasons"], candidate
                else:
                    assert candidate["missing_usage_count"] == 0, candidate
                    assert all(row["input_tokens"] is not None and row["output_tokens"] is not None
                               for row in candidate["rows"]), candidate

            browser_result = check_browser(app_url, result["id"], map_data["candidates"], work)
            print(json.dumps({
                "evaluation_id": result["id"],
                "models": [{
                    "model": candidate["model"],
                    "successful_count": candidate["successful_count"],
                    "average_score": candidate["average_score"],
                    "avg_latency_ms": candidate["avg_latency_ms"],
                    "actual_usage": [{"case_id": row["case_id"], "input_tokens": row["input_tokens"],
                                      "output_tokens": row["output_tokens"]} for row in candidate["rows"]],
                } for candidate in map_data["candidates"]],
                "browser_checks": browser_result,
            }, ensure_ascii=False, indent=2))
        finally:
            server.terminate()
            try:
                server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait()
            log_file.close()
            proxy.shutdown()
            proxy.server_close()
            proxy_thread.join(timeout=5)


if __name__ == "__main__":
    main()
