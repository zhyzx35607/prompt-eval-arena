"""Run a live two-prompt conversation through the web API and open its saved report."""

import argparse
import html
import json
import sys
import webbrowser
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from prompt_arena.conversation import ConversationRunner
from prompt_arena.runner import EvaluationRunner, load_cases
from prompt_arena.server import create_handler, load_config

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--config", type=Path, default=ROOT / "examples/ollama.yaml")
parser.add_argument("--scenario", default="support-correction")
parser.add_argument("--output", type=Path, default=ROOT / ".prompt-arena/conversation-smoke")
parser.add_argument("--require-token-usage", action="store_true", help="fail if the provider omits token counts")
parser.add_argument("--headless-open", action="store_true", help="open and inspect the report in headless Chromium")
args = parser.parse_args()
args.output.mkdir(parents=True, exist_ok=True)

config, _ = load_config(args.config.resolve())
runner = EvaluationRunner(config, load_cases(config["cases_path"]), config["storage_path"])
conversations = ConversationRunner(config, config["storage_path"])
server = ThreadingHTTPServer(("127.0.0.1", 0), create_handler(config, runner, conversations))
server_thread = Thread(target=server.serve_forever, daemon=True)
server_thread.start()
base_url = f"http://127.0.0.1:{server.server_port}"


def request(path: str, payload: dict | None = None) -> tuple[int, bytes]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    call = Request(base_url + path, data=data, headers=headers)
    with urlopen(call, timeout=1800) as response:
        return response.status, response.read()


try:
    status, body = request("/api/conversation-scenarios")
    assert status == 200
    scenarios = json.loads(body)
    scenario = next(item for item in scenarios if item["id"] == args.scenario)
    variants = []
    for name, filename in (
        ("Smoke concise", "support_concise.txt"),
        ("Smoke empathetic", "support_empathetic.txt"),
    ):
        variants.append({
            "name": name,
            "system_prompt": (ROOT / "examples/conversation_prompts" / filename).read_text(encoding="utf-8"),
        })

    status, body = request("/api/conversations", {"scenario_id": scenario["id"], "variants": variants})
    assert status == 201
    result = json.loads(body)
    assert result["scenario"]["id"] == args.scenario
    assert len(result["variants"]) == 2
    for variant in result["variants"]:
        turns = variant["turns"]
        assert len(turns) == len(scenario["turns"])
        assert all(not turn.get("error") for turn in turns), turns
        assert variant["passed_turns"] == sum(turn["passed"] for turn in turns)
        assert variant["pass_rate"] == round(variant["passed_turns"] / variant["turn_count"], 4)
        assert 0 <= variant["check_pass_rate"] <= 1
        assert isinstance(variant["avg_latency_ms"], (int, float)) and variant["avg_latency_ms"] >= 0
        if args.require_token_usage:
            for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
                assert variant["token_usage"][key] == sum(turn["token_usage"][key] for turn in turns), variant
        for index, turn in enumerate(turns):
            assert turn["response"].strip(), turn
            assert isinstance(turn["latency_ms"], (int, float)) and turn["latency_ms"] >= 0, turn
            assert isinstance(turn["passed"], bool) and turn["checks"], turn
            assert all(isinstance(check.get("passed"), bool) for check in turn["checks"]), turn
            usage = turn["token_usage"]
            if args.require_token_usage:
                assert all(isinstance(usage.get(key), int) and usage[key] >= 0
                           for key in ("prompt_tokens", "completion_tokens", "total_tokens")), turn
                assert usage["total_tokens"] > 0, turn
            expected_messages = [{"role": "system", "content": variant["system_prompt"]}]
            for earlier in turns[:index]:
                expected_messages.extend([
                    {"role": "user", "content": earlier["user"]},
                    {"role": "assistant", "content": earlier["response"]},
                ])
            expected_messages.append({"role": "user", "content": turn["user"]})
            assert turn["messages"] == expected_messages, (variant["name"], index, turn["messages"])

    status, saved_body = request(f"/api/conversations/{result['id']}")
    assert status == 200
    saved = json.loads(saved_body)
    assert saved["id"] == result["id"]
    status, report_body = request(f"/api/conversations/{result['id']}/report.html")
    assert status == 200
    report_html = report_body.decode("utf-8")
    report_path = args.output / "conversation-report.html"
    report_path.write_text(report_html, encoding="utf-8")
    for variant in result["variants"]:
        for turn in variant["turns"]:
            assert html.escape(turn["response"]) in report_html
            assert html.escape(f"{turn['latency_ms']} ms") in report_html
            usage = turn["token_usage"]
            if usage["total_tokens"] is not None:
                assert html.escape(
                    f"{usage['prompt_tokens']} prompt + {usage['completion_tokens']} completion = "
                    f"{usage['total_tokens']} total tokens"
                ) in report_html
        overall = (f"{variant['passed_turns']}/{variant['turn_count']} "
                   f"({variant['pass_rate']:.0%})")
        assert html.escape(overall) in report_html
        assert html.escape(f"{variant['avg_latency_ms']} ms") in report_html
        overall_tokens = variant["token_usage"]
        if overall_tokens["total_tokens"] is not None:
            assert html.escape(
                f"{overall_tokens['prompt_tokens']} prompt + {overall_tokens['completion_tokens']} completion = "
                f"{overall_tokens['total_tokens']} total tokens"
            ) in report_html

    if args.headless_open:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            page = browser.new_page()
            page.goto(report_path.resolve().as_uri(), wait_until="load")
            assert "conversation results" in page.title().lower()
            assert "Overall results" in page.locator("body").inner_text()
            browser.close()
        opened, open_method = True, "headless Chromium"
    else:
        opened = webbrowser.open(report_path.resolve().as_uri())
        open_method = "system browser" if opened else None

    summary = {
        "conversation_id": result["id"], "scenario": result["scenario"]["id"],
        "variants": [variant["name"] for variant in result["variants"]],
        "requests_contained_prior_turns": True, "saved_run_reopened": True,
        "rendered_actual_answers": sum(len(variant["turns"]) for variant in result["variants"]),
        "report": str(report_path), "report_opened": opened, "report_open_method": open_method,
        "provider": result["provider"], "model": result["model"],
        "overall_results": [{
            "variant": variant["name"], "model": variant["model"],
            "passed_turns": variant["passed_turns"], "turn_count": variant["turn_count"],
            "pass_rate": variant["pass_rate"], "check_pass_rate": variant["check_pass_rate"],
            "avg_latency_ms": variant["avg_latency_ms"], "token_usage": variant["token_usage"],
            "turns": [{
                "turn_id": turn["turn_id"], "response": turn["response"], "passed": turn["passed"],
                "checks_passed": sum(check["passed"] for check in turn["checks"]),
                "check_count": len(turn["checks"]), "latency_ms": turn["latency_ms"],
                "token_usage": turn["token_usage"],
            } for turn in variant["turns"]],
        } for variant in result["variants"]],
    }
    (args.output / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
finally:
    server.shutdown()
    server.server_close()
    server_thread.join(timeout=5)

print(json.dumps(summary, ensure_ascii=False, indent=2))
