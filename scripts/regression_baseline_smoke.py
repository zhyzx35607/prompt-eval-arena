"""Credential-free end-to-end baseline, rerun, and comparison smoke flow."""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import tempfile
from threading import Thread
from urllib.request import Request, urlopen

from prompt_arena.runner import EvaluationRunner, load_cases
from prompt_arena.server import create_handler


def request_json(url: str, data: dict | None = None) -> dict | list:
    request = Request(url, data=json.dumps(data).encode() if data is not None else None,
                      headers={"Content-Type": "application/json"}, method="POST" if data is not None else "GET")
    with urlopen(request) as response:
        return json.loads(response.read())


def main() -> None:
    workspace = Path(__file__).resolve().parents[1]
    artifacts = workspace / ".prompt-arena"
    artifacts.mkdir(exist_ok=True)

    class ModelHandler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            model = payload["model"]
            prompt = payload["messages"][0]["content"]
            candidate = model == "smoke-candidate"
            answer = {
                (False, "case-a"): "ALPHA", (True, "case-a"): "wrong",
                (False, "case-b"): "wrong", (True, "case-b"): "BETA",
                (False, "case-c"): "STABLE", (True, "case-c"): "STABLE",
            }[(candidate, prompt)]
            body = json.dumps({"choices": [{"message": {"content": answer}}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args) -> None:
            pass

    model_server = ThreadingHTTPServer(("127.0.0.1", 0), ModelHandler)
    Thread(target=model_server.serve_forever, daemon=True).start()
    app_server = None
    try:
        with tempfile.TemporaryDirectory(prefix="baseline-smoke-", dir=artifacts) as scratch:
            root = Path(scratch)
            cases_path = root / "cases.jsonl"
            cases = [
                {"id": "case-a", "input": {"text": "case-a"}, "expected": "ALPHA", "checks": [{"type": "exact", "value": "ALPHA"}]},
                {"id": "case-b", "input": {"text": "case-b"}, "expected": "BETA", "checks": [{"type": "exact", "value": "BETA"}]},
                {"id": "case-c", "input": {"text": "case-c"}, "expected": "STABLE", "checks": [{"type": "exact", "value": "STABLE"}]},
            ]
            cases_path.write_text("".join(json.dumps(case) + "\n" for case in cases), encoding="utf-8")
            templates = root / "templates"
            templates.mkdir()
            (templates / "smoke.txt").write_text("{{input.text}}", encoding="utf-8")
            config = {
                "cases_path": cases_path,
                "templates_path": templates,
                "storage_path": root / "results",
                "provider": {"type": "openai-compatible", "base_url": f"http://127.0.0.1:{model_server.server_port}/v1", "model": "smoke-baseline"},
            }
            runner = EvaluationRunner(config, load_cases(cases_path), config["storage_path"])
            app_server = ThreadingHTTPServer(("127.0.0.1", 0), create_handler(config, runner))
            Thread(target=app_server.serve_forever, daemon=True).start()
            base_url = f"http://127.0.0.1:{app_server.server_port}"

            baseline_run = request_json(f"{base_url}/api/evaluations", {
                "variants": [{"name": "Baseline prompt", "template": "{{input.text}}"}],
            })
            baseline = request_json(f"{base_url}/api/baselines", {
                "name": "Smoke baseline", "evaluation_id": baseline_run["id"], "variant_name": "Baseline prompt",
            })
            candidate = request_json(f"{base_url}/api/baselines/{baseline['id']}/rerun", {
                "variant": {"name": "Candidate prompt", "template": "{{input.text}}"}, "model": "smoke-candidate",
            })
            opened = request_json(f"{base_url}/api/baselines/{baseline['id']}/compare/{candidate['id']}?variant=Candidate%20prompt")
            assert candidate["selected_case_ids"] == [case["id"] for case in cases]
            assert opened["counts"] == {"total": 3, "regressions": 1, "improvements": 1, "unchanged": 1}
            assert opened["pass_rate_delta"] == 0
            markdown = urlopen(f"{base_url}/api/baselines/{baseline['id']}/compare/{candidate['id']}/export.md?variant=Candidate%20prompt").read().decode()
            assert "Regression" in markdown and "case-a" in markdown and "case-b" in markdown
            release_json = json.loads(urlopen(
                f"{base_url}/api/baselines/{baseline['id']}/compare/{candidate['id']}/export.json?variant=Candidate%20prompt"
            ).read())
            assert release_json["counts"] == opened["counts"]
            page = urlopen(base_url).read().decode()
            assert "baseline-controls" in page and "baseline-comparison" in page
            print(json.dumps({"baseline": baseline["name"], "candidate_evaluation": candidate["id"],
                              "counts": opened["counts"], "pass_rate_delta": opened["pass_rate_delta"],
                              "comparison_opened": True, "markdown_exported": True, "json_exported": True}, indent=2))
    finally:
        if app_server is not None:
            app_server.shutdown()
            app_server.server_close()
        model_server.shutdown()
        model_server.server_close()


if __name__ == "__main__":
    main()
