"""通过真实 CLI 评测核验按标签和模型汇总及案例导航。"""

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import urlopen


ROOT = Path(__file__).resolve().parents[1]
MODEL = "offline-tagged-summary-smoke"
TEMPLATE_NAME = "Tagged Summary"
IMPROVING_CASE = "multi-tag-improves"
STABLE_CASE = "stable-tagged"
UNCLASSIFIED_CASE = "untagged-failure"
IMPROVING_TAG = "能力甲"


class ChineseArgumentParser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        kwargs["add_help"] = False
        super().__init__(*args, **kwargs)
        self.add_argument("-h", "--help", action="help", help="显示此帮助信息并退出")


def free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def fixture_response(prompt: str) -> str:
    candidate_mode = "Fixture mode: candidate" in prompt
    if "CASE: multi-tag-improves" in prompt:
        result = "candidate" if candidate_mode else "baseline"
    elif "CASE: stable-tagged" in prompt:
        result = "steady"
    elif "CASE: untagged-failure" in prompt:
        result = "still-bad"
    else:
        raise ValueError(f"Fixture received an unknown case prompt: {prompt!r}")
    return json.dumps({"result": result}, ensure_ascii=False)


def start_provider_fixture():
    class ProviderHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            if self.path != "/v1/chat/completions":
                self.send_error(404)
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                request = json.loads(self.rfile.read(length))
                prompt = request["messages"][0]["content"]
                answer = fixture_response(prompt)
            except (KeyError, IndexError, TypeError, ValueError, json.JSONDecodeError) as error:
                self.send_error(400, str(error))
                return
            response = json.dumps({
                "choices": [{"message": {"role": "assistant", "content": answer}}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            }).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response)

        def log_message(self, _format, *_args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", free_port()), ProviderHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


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


def run_evaluation(environment: dict[str, str], config_path: Path, timeout: int) -> tuple[dict, list[str]]:
    command = [sys.executable, "-m", "prompt_arena.cli", "run", "--config", str(config_path),
               "--template", TEMPLATE_NAME]
    completed = subprocess.run(command, cwd=ROOT, env=environment, capture_output=True,
                               text=True, timeout=timeout, check=False)
    if completed.returncode:
        raise RuntimeError(f"CLI 评测运行失败：{' '.join(command)}\n{completed.stdout}\n{completed.stderr}")
    try:
        return json.loads(completed.stdout), command
    except json.JSONDecodeError as error:
        raise RuntimeError(f"CLI 未返回有效 JSON：{completed.stdout}\n{completed.stderr}") from error


def request_json(url: str) -> dict:
    with urlopen(url, timeout=5) as response:
        return json.loads(response.read().decode("utf-8"))


def stop_process(process: subprocess.Popen | None) -> None:
    if process is None or process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def group_by_tag(payload: dict, tag: str) -> dict:
    matches = [group for group in payload["groups"] if group["tag"] == tag]
    assert len(matches) == 1, f"Expected one aggregate for tag {tag!r}, got {matches!r}"
    return matches[0]


def check_api(base_url: str, current_id: str, baseline_id: str) -> dict:
    endpoint = f"{base_url}/api/tagged-summary/evaluations/{current_id}"
    baseline_query = urlencode({"baseline_id": baseline_id})
    unfiltered = request_json(f"{endpoint}?{baseline_query}")
    tags = {group["tag"] for group in unfiltered["groups"]}
    assert {IMPROVING_TAG, "跨能力", "稳定", "未分类"} <= tags, tags

    filtered_query = urlencode({"baseline_id": baseline_id, "tag": IMPROVING_TAG})
    filtered = request_json(f"{endpoint}?{filtered_query}")
    assert len(filtered["groups"]) == 1, filtered
    group = group_by_tag(filtered, IMPROVING_TAG)
    assert group["model"] == MODEL
    assert group["variant_name"] == TEMPLATE_NAME
    assert group["current"]["score"] == 100.0
    assert group["current"]["pass_rate"] == 1.0
    assert group["current"]["sample_count"] == 1
    assert group["current"]["passed_samples"] == 1
    assert group["current"]["failed_samples"] == 0
    assert group["current"]["case_ids"] == [IMPROVING_CASE]
    assert group["baseline"]["score"] == 50.0
    assert group["baseline"]["pass_rate"] == 0.0
    assert group["baseline"]["sample_count"] == 1
    assert group["baseline"]["failed_samples"] == 1
    assert group["baseline"]["case_ids"] == [IMPROVING_CASE]
    assert group["change"] == {
        "score_delta": 50.0,
        "pass_rate_delta": 1.0,
        "failed_samples_delta": -1,
    }, group["change"]

    model_query = urlencode({"baseline_id": baseline_id, "model": MODEL})
    model_filtered = request_json(f"{endpoint}?{model_query}")
    assert {group["model"] for group in model_filtered["groups"]} == {MODEL}
    assert {group["tag"] for group in model_filtered["groups"]} == tags

    combined_query = urlencode({"baseline_id": baseline_id, "tag": IMPROVING_TAG, "model": MODEL})
    combined_filtered = request_json(f"{endpoint}?{combined_query}")
    assert len(combined_filtered["groups"]) == 1, combined_filtered
    assert combined_filtered["groups"][0]["model"] == MODEL
    assert combined_filtered["groups"][0]["tag"] == IMPROVING_TAG

    unclassified = group_by_tag(unfiltered, "未分类")
    assert unclassified["current"]["case_ids"] == [UNCLASSIFIED_CASE]
    assert unclassified["current"]["failed_samples"] == 1
    assert unclassified["baseline"]["case_ids"] == [UNCLASSIFIED_CASE]
    return {"unfiltered_tags": sorted(tags), "filtered_group": group, "unclassified_group": unclassified}


def main() -> None:
    parser = ChineseArgumentParser(description="通过两次真实 CLI 评测核验标签与模型汇总及案例导航。")
    parser.add_argument("--timeout", type=int, default=30, help="等待本地网页启动的秒数")
    parser.add_argument("--output", type=Path, help="保留生成评测、网页日志和摘要的目录")
    args = parser.parse_args()
    try:
        from playwright.sync_api import expect, sync_playwright
    except ModuleNotFoundError:
        parser.error("缺少 Playwright，请运行 uv run --with playwright python -m playwright install chromium")

    output = args.output.resolve() if args.output else Path(tempfile.mkdtemp(prefix="tagged-eval-summary-smoke-"))
    output.mkdir(parents=True, exist_ok=True)
    storage = output / "results"
    storage.mkdir(exist_ok=True)
    templates = output / "templates"
    templates.mkdir(exist_ok=True)
    cases_path = output / "cases.jsonl"
    template_path = templates / "tagged_summary.txt"
    log_path = output / "server.log"
    config_path = output / "config.json"
    cases = [
        {"id": IMPROVING_CASE, "input": {"text": "CASE: multi-tag-improves"},
         "tags": [IMPROVING_TAG, "跨能力"],
         "checks": [{"type": "contains", "expected": "candidate"}, {"type": "json_parse"}]},
        {"id": STABLE_CASE, "input": {"text": "CASE: stable-tagged"}, "tags": ["稳定"],
         "checks": [{"type": "contains", "expected": "steady"}]},
        {"id": UNCLASSIFIED_CASE, "input": {"text": "CASE: untagged-failure"}, "tags": [],
         "checks": [{"type": "contains", "expected": "expected-answer"}]},
    ]
    cases_path.write_text("".join(json.dumps(case, ensure_ascii=False) + "\n" for case in cases),
                          encoding="utf-8")
    template_path.write_text("Fixture mode: baseline\n{{input.text}}\n", encoding="utf-8")

    provider, provider_thread = start_provider_fixture()
    app_port = free_port()
    config_path.write_text(json.dumps({
        "cases": str(cases_path),
        "templates_dir": str(templates),
        "storage_dir": str(storage),
        "failure_workbench_dir": str(output / "failure-workbench"),
        "provider": {
            "type": "openai-compatible",
            "base_url": f"http://127.0.0.1:{provider.server_port}/v1",
            "model": MODEL,
        },
        "server": {"host": "127.0.0.1", "port": app_port},
    }, ensure_ascii=False, indent=2), encoding="utf-8")

    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(ROOT / "src") + (
        os.pathsep + environment["PYTHONPATH"] if environment.get("PYTHONPATH") else ""
    )
    app_process = None
    summary = {}
    try:
        baseline_run, baseline_command = run_evaluation(environment, config_path, args.timeout)
        template_path.write_text("Fixture mode: candidate\n{{input.text}}\n", encoding="utf-8")
        current_run, current_command = run_evaluation(environment, config_path, args.timeout)
        evaluation_paths = [storage / f"{run['evaluation_id']}.json" for run in (baseline_run, current_run)]
        evaluations = [json.loads(path.read_text(encoding="utf-8")) for path in evaluation_paths]
        assert all(not run["provider_errors"] for run in (baseline_run, current_run))
        assert baseline_run["model"] == current_run["model"] == MODEL
        assert [evaluation["selected_case_ids"] for evaluation in evaluations] == [
            [IMPROVING_CASE, STABLE_CASE, UNCLASSIFIED_CASE],
            [IMPROVING_CASE, STABLE_CASE, UNCLASSIFIED_CASE],
        ]
        assert evaluations[0]["variants"][0]["name"] == evaluations[1]["variants"][0]["name"] == TEMPLATE_NAME

        rows = [
            {row["case_id"]: row for row in evaluation["variants"][0]["rows"]}
            for evaluation in evaluations
        ]
        assert [check["passed"] for check in rows[0][IMPROVING_CASE]["checks"]] == [False, True]
        assert [check["passed"] for check in rows[1][IMPROVING_CASE]["checks"]] == [True, True]
        assert rows[0][STABLE_CASE]["passed"] is True and rows[1][STABLE_CASE]["passed"] is True
        assert rows[0][UNCLASSIFIED_CASE]["passed"] is False
        assert rows[1][UNCLASSIFIED_CASE]["passed"] is False

        with log_path.open("wb") as log_file:
            app_process = subprocess.Popen(
                [sys.executable, "-m", "prompt_arena.cli", "serve", "--config", str(config_path)],
                cwd=ROOT, env=environment, stdout=log_file, stderr=subprocess.STDOUT,
            )
            base_url = f"http://127.0.0.1:{app_port}"
            wait_for_server(base_url + "/", app_process, log_path, args.timeout)
            api_summary = check_api(base_url, current_run["evaluation_id"], baseline_run["evaluation_id"])

            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                try:
                    page = browser.new_page()
                    page_errors = []
                    page.on("console", lambda message: page_errors.append(message.text)
                            if message.type == "error" else None)
                    page.on("pageerror", lambda error: page_errors.append(str(error)))
                    page.on("response", lambda response: page_errors.append(
                        f"HTTP {response.status}: {response.url}"
                    ) if response.status >= 500 else None)
                    page.goto(base_url + "/", wait_until="networkidle")
                    page.locator("#saved-evaluation").select_option(current_run["evaluation_id"])
                    page.locator("#load-evaluation").click()
                    expect(page.locator("#inspect-case")).to_be_visible(timeout=args.timeout * 1000)

                    baseline_selector = page.locator("#tag-aggregation-baseline")
                    expect(baseline_selector.locator(f'option[value="{baseline_run["evaluation_id"]}"]')).to_have_count(1)
                    baseline_selector.select_option(baseline_run["evaluation_id"])
                    model_selector = page.locator("#tag-aggregation-model")
                    expect(model_selector.locator(f'option[value="{MODEL}"]')).to_have_count(1)
                    model_selector.select_option(MODEL)
                    rows = page.locator("#tag-aggregation-rows tr[data-model][data-tag]")
                    expect(rows).to_have_count(4, timeout=args.timeout * 1000)
                    tag_selector = page.locator("#tag-aggregation-tag")
                    expect(tag_selector.locator(f'option[value="{IMPROVING_TAG}"]')).to_have_count(1)
                    tag_selector.select_option(IMPROVING_TAG)
                    expect(rows).to_have_count(1, timeout=args.timeout * 1000)
                    expect(rows.first).to_have_attribute("data-tag", IMPROVING_TAG)
                    expect(rows.first).to_have_attribute("data-model", MODEL)
                    expect(rows.first).to_contain_text("100")
                    expect(rows.first).to_contain_text("50")
                    expect(rows.first).to_contain_text("100.0%")
                    expect(rows.first).to_contain_text("0.0%")
                    expect(rows.first).to_contain_text("通过率 +100.0 个百分点")
                    expect(rows.first).to_contain_text("失败 -1")

                    notice = page.locator("#tag-aggregation-notice")
                    expect(notice).to_contain_text("未分类失败案例 1 条，选择“未分类”查看案例。")
                    tag_selector.select_option("未分类")
                    expect(rows).to_have_count(1, timeout=args.timeout * 1000)
                    expect(rows.first).to_have_attribute("data-tag", "未分类")
                    unclassified_action = page.locator(
                        f'.tag-aggregation-inspect[data-case-id="{UNCLASSIFIED_CASE}"]'
                    ).first
                    page.locator(".tag-aggregation-case-details summary").first.click()
                    expect(unclassified_action).to_be_visible()
                    unclassified_action.click()
                    expect(page.locator("#inspect-case")).to_have_value(UNCLASSIFIED_CASE)
                    params = page.evaluate("Object.fromEntries(new URLSearchParams(location.hash.slice(1)))")
                    assert params.get("evaluation") == current_run["evaluation_id"], params
                    assert params.get("case_id") == UNCLASSIFIED_CASE, params

                    assert not page_errors, page_errors
                    summary = {
                        "evaluation_ids": [evaluation["id"] for evaluation in evaluations],
                        "evaluation_runs": [
                            {
                                "command": command,
                                "evaluation_id": run["evaluation_id"],
                                "model": run["model"],
                                "sample_count": len(evaluation["variants"][0]["rows"]),
                                "passed_samples": sum(row["passed"] is True for row in evaluation["variants"][0]["rows"]),
                                "failed_samples": sum(row["passed"] is not True for row in evaluation["variants"][0]["rows"]),
                                "provider_errors": run["provider_errors"],
                            }
                            for command, run, evaluation in zip(
                                (baseline_command, current_command),
                                (baseline_run, current_run),
                                evaluations,
                            )
                        ],
                        "model": MODEL,
                        "variant_name": TEMPLATE_NAME,
                        "provider_requests": sum(len(item["variants"][0]["rows"]) for item in evaluations),
                        "improving_tag_api_summary": api_summary["filtered_group"],
                        "unclassified_failure_prompt": "未分类失败案例 1 条，选择“未分类”查看案例。",
                        "case_navigation": {
                            "evaluation_id": params["evaluation"],
                            "case_id": params["case_id"],
                        },
                        "verified_checks": [
                            "按标签筛选聚合结果",
                            "未分类失败提示与空标签汇总",
                            "按模型筛选聚合结果",
                            "平均分、通过率和失败数量变化",
                            "从聚合结果跳转到具体案例",
                        ],
                        "browser_errors_or_http_5xx": page_errors,
                    }
                    (output / "summary.json").write_text(
                        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
                    )
                finally:
                    browser.close()
    finally:
        stop_process(app_process)
        provider.shutdown()
        provider.server_close()
        provider_thread.join(timeout=5)
        if not args.output:
            shutil.rmtree(output, ignore_errors=True)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
