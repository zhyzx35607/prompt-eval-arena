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
    def __init__(self, upstream: str, case_inputs: dict[str, str]):
        self.upstream = upstream
        self.case_inputs = case_inputs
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
                except (TypeError, ValueError):
                    call["usage"] = None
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
        expect(page.locator("#candidate-rows tr")).to_have_count(len(candidates), timeout=20_000)

        editors = page.locator(".price-editor")
        expect(editors).to_have_count(len(candidates))
        for editor in editors.all():
            editor.locator('[data-price="input"]').fill(str(INPUT_PRICE))
            editor.locator('[data-price="output"]').fill(str(OUTPUT_PRICE))
            with page.expect_response(lambda response: response.request.method == "PUT"
                                      and response.url.endswith("/model-value-map/prices")) as saved:
                editor.locator(".save-price").click()
            assert saved.value.status == 200, saved.value.text()

        api_data = request_json(f"{app_url}/api/evaluations/{evaluation_id}/model-value-map")
        by_model = {candidate["model"]: candidate for candidate in api_data["candidates"]}
        manual = {}
        for candidate in candidates:
            model = candidate["model"]
            updated = by_model[model]
            rows = updated["rows"]
            assert all(row.get("input_tokens") is not None and row.get("output_tokens") is not None for row in rows), rows
            first_row = rows[0]
            first_cost = (first_row["input_tokens"] * INPUT_PRICE + first_row["output_tokens"] * OUTPUT_PRICE) / 1_000_000
            total_cost = expected_cost(rows)
            assert math.isclose(first_row["estimated_cost_usd"], first_cost, rel_tol=1e-10), first_row
            assert math.isclose(updated["estimated_cost_usd"], total_cost, rel_tol=1e-10), updated
            manual[model] = {"first_row_cost_usd": first_cost, "total_cost_usd": total_cost}

        expect(page.locator("#candidate-details .candidate-detail")).to_have_count(len(candidates))
        visible = page.locator("#candidate-rows tr")
        assert len(candidates) == visible.count()
        score_cutoff = max(float(candidate["average_score"]) for candidate in candidates) * 100
        max_latency = max(float(candidate["avg_latency_ms"]) for candidate in candidates)
        max_cost = max(item["total_cost_usd"] for item in manual.values())
        page.locator("#minimum-score").fill(str(score_cutoff))
        page.locator("#maximum-latency").fill(str(max_latency))
        page.locator("#maximum-budget").fill(str(max_cost))
        expected_models = sum(float(candidate["average_score"]) * 100 >= score_cutoff
                              and float(candidate["avg_latency_ms"]) <= max_latency
                              and manual[candidate["model"]]["total_cost_usd"] <= max_cost
                              for candidate in candidates)
        expect(page.locator("#candidate-rows tr")).to_have_count(expected_models)

        page.locator("#maximum-budget").fill("0")
        expect(page.locator("#candidate-rows tr")).to_have_count(1)
        expect(page.locator("#candidate-rows")).to_contain_text("没有候选模型")
        page.locator("#clear-filters").click()
        expect(page.locator("#candidate-rows tr")).to_have_count(len(candidates))

        with page.expect_download() as download:
            page.locator("#csv-export").click()
        csv_path = work / "模型选型结果.csv"
        download.value.save_as(csv_path)
        with csv_path.open(encoding="utf-8-sig", newline="") as csv_file:
            csv_rows = list(csv.DictReader(csv_file))
        assert len(csv_rows) == len(candidates) * 3, len(csv_rows)
        assert all(row["价格口径"] == "USD / 1,000,000 tokens" for row in csv_rows), csv_rows[0]
        assert all(row["费用状态"] == "已估算" for row in csv_rows), csv_rows[0]

        cleared_model = str(candidates[0]["model"])
        editor = page.locator(f'.price-editor[data-model="{cleared_model}"]')
        with page.expect_response(lambda response: response.request.method == "DELETE"
                                  and "/model-value-map/prices/" in response.url) as cleared:
            editor.locator(".clear-price").click()
        assert cleared.value.status == 200, cleared.value.text()
        api_after_clear = cleared.value.json()
        cleared_candidate = next(item for item in api_after_clear["candidates"] if item["model"] == cleared_model)
        assert cleared_candidate["estimated_cost_usd"] is None
        assert cleared_candidate["cost_status"] == "未知"
        page.locator("#maximum-budget").fill("100")
        expect(page.locator("#candidate-rows tr")).to_have_count(len(candidates) - 1)
        assert cleared_model not in page.locator("#candidate-rows").inner_text()
        assert not page_errors, page_errors
        browser.close()
    return {"manual_costs": manual, "cleared_model": cleared_model,
            "csv_rows": len(csv_rows), "filtered_candidates": expected_models}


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
        proxy = RecordingProxy(api_base_url(), case_inputs)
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

            map_data = request_json(f"{app_url}/api/evaluations/{result['id']}/model-value-map")
            assert len(map_data["candidates"]) == 2, map_data
            for candidate in map_data["candidates"]:
                assert candidate["successful_count"] == len(case_ids), candidate
                assert candidate["avg_latency_ms"] is not None, candidate
                for call_row in candidate["rows"]:
                    assert call_row["call_status"] == "成功" and call_row["latency_ms"] is not None, call_row
                    assert call_row["input_tokens"] is not None and call_row["output_tokens"] is not None, call_row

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
