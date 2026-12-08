"""通过真实 OpenAI 兼容模型服务运行提示词改写端到端烟测。"""

import argparse
import json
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
from urllib.request import Request, urlopen

import yaml
from playwright.sync_api import expect, sync_playwright


ROOT = Path(__file__).resolve().parents[1]
CASE_IDS = ["revision-smoke-1", "revision-smoke-2", "revision-smoke-3"]
REVISED_CASE_IDS = CASE_IDS[:2]


def free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def upstream_base_url() -> str:
    base_url = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    if base_url.endswith("/chat/completions"):
        return base_url.removesuffix("/chat/completions")
    return base_url


def available_model() -> str:
    configured = os.environ.get("OPENAI_MODEL")
    if configured:
        return configured
    url = f"{upstream_base_url()}/models"
    headers = {"User-Agent": "PromptArena/1.0"}
    if os.environ.get("OPENAI_API_KEY"):
        headers["Authorization"] = f"Bearer {os.environ['OPENAI_API_KEY']}"
    try:
        with urlopen(Request(url, headers=headers), timeout=20) as response:
            models = json.loads(response.read()).get("data", [])
    except Exception:
        raise RuntimeError("无法读取模型列表。请设置 OPENAI_MODEL 并检查模型服务连接。") from None
    model_ids = [item.get("id") for item in models if isinstance(item, dict) and item.get("id")]
    if not model_ids:
        raise RuntimeError("模型服务未返回可用模型，请设置 OPENAI_MODEL。")
    return model_ids[0]


class RecordingProxy(ThreadingHTTPServer):
    def __init__(self, upstream: str):
        self.upstream = upstream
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
                    user_message = next(message.get("content", "") for message in reversed(payload["messages"])
                                        if message.get("role") == "user")
                    case_match = re.search(r"CASE_ID:\s*(\S+)", user_message)
                    call = {"case_id": case_match.group(1) if case_match else None,
                            "model": payload.get("model"), "temperature": payload.get("temperature")}
                except (KeyError, TypeError, ValueError, StopIteration):
                    call = {"case_id": None, "model": None, "temperature": None}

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
                call["status"] = status
                with proxy.calls_lock:
                    proxy.calls.append(call)
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(response_body)))
                self.end_headers()
                self.wfile.write(response_body)

        return Handler


def request_json(url: str, payload: dict[str, object] | None = None) -> dict[str, object]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    request = Request(url, data=data, headers={"Content-Type": "application/json"},
                      method="POST" if payload is not None else "GET")
    with urlopen(request, timeout=180) as response:
        return json.loads(response.read())


def wait_for_app(url: str, process: subprocess.Popen[bytes]) -> None:
    for _ in range(100):
        if process.poll() is not None:
            raise RuntimeError("Prompt Arena 未能启动，请检查烟测输出。")
        try:
            request_json(f"{url}/api/config")
            return
        except Exception:
            import time
            time.sleep(0.2)
    raise RuntimeError("等待 Prompt Arena 启动超时。")


def main() -> None:
    parser = argparse.ArgumentParser(description="使用真实模型服务验证提示词改写、局部重跑、刷新与报告导出。")
    parser.add_argument("--model", help="覆盖 OPENAI_MODEL。默认使用环境变量，或服务返回的首个模型。")
    parser.add_argument("--timeout", type=int, default=180, help="单次模型调用的最长等待秒数。")
    args = parser.parse_args()

    if not (args.model or os.environ.get("OPENAI_MODEL") or os.environ.get("OPENAI_API_KEY")):
        parser.error("请设置 OPENAI_API_KEY，或通过 --model 和 OPENAI_BASE_URL 配置真实服务。")
    model = args.model or available_model()

    smoke_root = ROOT / ".prompt-arena"
    smoke_root.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="prompt-revision-", dir=smoke_root) as temporary:
        work = Path(temporary)
        cases_path = work / "cases.jsonl"
        templates_path = work / "templates"
        storage_path = work / "results"
        templates_path.mkdir()
        cases = [
            {"id": case_id, "input": {"text": f"编号：{code}。请为物流人员记录此号码。"},
             "expected": code, "checks": [{"type": "exact", "expected": code}]}
            for case_id, code in zip(CASE_IDS, ("MAPLE-14", "ORBIT-28", "FROST-53"))
        ]
        cases_path.write_text("".join(json.dumps(case, ensure_ascii=False) + "\n" for case in cases), encoding="utf-8")
        (templates_path / "摘要版.txt").write_text(
            "用一句话概括这条记录，保留关键编号。\nCASE_ID: {{id}}\n{{input.text}}", encoding="utf-8")

        proxy = RecordingProxy(upstream_base_url())
        proxy_thread = Thread(target=proxy.serve_forever, daemon=True)
        proxy_thread.start()
        app_port = free_port()
        app_url = f"http://127.0.0.1:{app_port}"
        config_path = work / "prompt-arena.yaml"
        config = {
            "cases": str(cases_path), "templates_dir": str(templates_path), "storage_dir": str(storage_path),
            "provider": {"type": "openai-compatible", "base_url": f"http://127.0.0.1:{proxy.server_port}/v1",
                         "model": model, "api_key": "${OPENAI_API_KEY}", "temperature": 0, "timeout": args.timeout},
            "server": {"host": "127.0.0.1", "port": app_port},
        }
        config_path.write_text(yaml.safe_dump(config, allow_unicode=True, sort_keys=False), encoding="utf-8")
        environment = os.environ.copy()
        environment["PYTHONPATH"] = str(ROOT / "src")
        server_log_path = work / "prompt-arena.log"
        server_log = server_log_path.open("wb")
        server = subprocess.Popen(
            [sys.executable, "-m", "prompt_arena.cli", "serve", "--config", str(config_path)],
            cwd=ROOT, env=environment, stdout=server_log, stderr=subprocess.STDOUT,
        )
        try:
            try:
                wait_for_app(app_url, server)
            except RuntimeError:
                server_log.flush()
                details = server_log_path.read_text(encoding="utf-8", errors="replace")
                raise RuntimeError(f"Prompt Arena 启动失败：\n{details}") from None
            original = request_json(f"{app_url}/api/evaluations", {
                "variants": [{"name": "摘要版", "template": "用一句话概括这条记录，保留关键编号。\nCASE_ID: {{id}}\n{{input.text}}"}],
                "case_ids": CASE_IDS,
            })
            assert original["case_count"] == 3 and len(proxy.calls) == 3, proxy.calls
            assert all(row.get("response") and not row.get("error") for row in original["variants"][0]["rows"]), original
            original_file = storage_path / f"{original['id']}.json"
            original_bytes = original_file.read_bytes()
            initial_calls = list(proxy.calls)

            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                page = browser.new_page(accept_downloads=True)
                page_errors: list[str] = []
                failed_requests: list[str] = []
                page.on("pageerror", lambda error: page_errors.append(str(error)))
                page.on("requestfailed", lambda request: failed_requests.append(
                    f"{request.method} {request.url}: {request.failure}"
                ))
                page.goto(f"{app_url}/#evaluation={original['id']}")
                try:
                    expect(page.locator("#results-section")).to_be_visible(timeout=20_000)
                except AssertionError:
                    setup_error = page.locator("#setup-error").inner_text() if page.locator("#setup-error").is_visible() else ""
                    raise RuntimeError(
                        f"结果页未打开；页面错误：{page_errors}；请求失败：{failed_requests}；提示：{setup_error}"
                    ) from None
                expect(page.locator("#revision-case-list input")).to_have_count(3)
                expect(page.locator("#revision-source-variant")).to_have_value("摘要版")
                for case_id in REVISED_CASE_IDS:
                    page.locator(f'#revision-case-list input[value="{case_id}"]').check()
                page.locator("#revision-name").fill("精确提取 v2")
                page.locator("#revision-prompt").fill(
                    "只返回“编号：”后面的代码，禁止添加解释、标点或格式。\nCASE_ID: {{id}}\n{{input.text}}")
                with page.expect_response(lambda response: response.request.method == "POST"
                                          and response.url.endswith("/api/prompt-revisions"),
                                          timeout=args.timeout * 1000) as rerun_response:
                    page.locator("#revision-rerun").click()
                assert rerun_response.value.status == 201, rerun_response.value.text()
                revision = rerun_response.value.json()
                assert [row["case_id"] for row in revision["results"]] == REVISED_CASE_IDS, revision
                assert all(row.get("response") and not row.get("error")
                           and len(row["checks"]) == len(row["original_checks"]) == 1
                           for row in revision["results"]), revision
                expect(page.locator("#revision-comparisons .revision-comparison")).to_have_count(2)
                expect(page.locator("#revision-prompt-diff")).to_contain_text("用一句话概括这条记录")
                expect(page.locator("#revision-prompt-diff")).to_contain_text("精确提取 v2")
                cards = page.locator("#revision-comparisons .revision-comparison").all()
                for card, result in zip(cards, revision["results"]):
                    expect(card.locator(".revision-answer-grid section")).to_have_count(2)
                    expect(card.locator(".revision-answer-grid .checks .check-line")).to_have_count(2)
                    assert card.locator(".revision-answer-grid pre").all_text_contents() == [
                        result["original_response"], result["response"]]
                    assert card.locator(".revision-comparison-heading").inner_text().startswith(result["case_id"])
                assert len(proxy.calls) == 5, proxy.calls
                rerun_calls = proxy.calls[len(initial_calls):]
                assert [call["case_id"] for call in rerun_calls] == REVISED_CASE_IDS, rerun_calls
                assert all(call["status"] == 200 and call["model"] == model and call["temperature"] == 0
                           for call in proxy.calls), proxy.calls

                with page.expect_response(lambda response: response.request.method == "POST"
                                          and response.url.endswith("/default")) as default_response:
                    page.locator("#revision-set-default").click()
                assert default_response.value.status == 200, default_response.value.text()
                assert page.locator(".variant-prompt").first.input_value().startswith("只返回“编号：”")
                templates = request_json(f"{app_url}/api/templates")
                assert [item["name"] for item in templates[:2]] == ["精确提取 v2", "摘要版"]
                promoted = templates[0]
                assert "只返回“编号：”" in promoted["template"]

                with page.expect_download() as download:
                    page.locator("#revision-export").click()
                report_path = work / "对照报告.md"
                download.value.save_as(report_path)
                report = report_path.read_text(encoding="utf-8")
                assert "原答案" in report and "新答案" in report and "精确提取 v2" in report

                assert "精确提取 v2" in page.locator(".template-select").first.locator("option").all_text_contents()
                page.reload()
                expect(page.locator("#revision-comparisons .revision-comparison")).to_have_count(2)
                expect(page.locator("#revision-set-default")).to_have_text("当前为默认版本")
                assert page.locator(".variant-prompt").first.input_value().startswith("只返回“编号：”")
                assert not page_errors, page_errors
                browser.close()

            reopened = request_json(f"{app_url}/api/evaluations/{original['id']}")
            assert reopened == original
            assert original_file.read_bytes() == original_bytes
            collection = request_json(f"{app_url}/api/prompt-revisions/{original['id']}")
            assert collection["default_revision_id"] == revision["id"]
            assert len(collection["revisions"]) == 1
            assert len(proxy.calls) == 5

            print(json.dumps({
                "模型": model,
                "原评测编号": original["id"],
                "原评测样例": original["selected_case_ids"],
                "修订样例": [row["case_id"] for row in revision["results"]],
                "真实模型服务调用记录": proxy.calls,
                "原评测未被覆盖": original_file.read_bytes() == original_bytes,
                "刷新后版本与结果仍在": len(collection["revisions"]) == 1,
                "默认版本已设置": collection["default_revision_id"] == revision["id"],
                "对照报告已下载": report_path.is_file(),
                "逐题对照已在页面呈现": True,
            }, ensure_ascii=False, indent=2))
        finally:
            server.terminate()
            server.wait(timeout=10)
            server_log.close()
            proxy.shutdown()
            proxy.server_close()
            proxy_thread.join(timeout=2)


if __name__ == "__main__":
    main()
