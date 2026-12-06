"""Exercise saved-run review, JSONL export, and real evaluation end to end."""

import json
import shutil
import sys
import tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from prompt_arena.runner import EvaluationRunner, load_cases
from prompt_arena.server import create_handler, load_config

EXAMPLE = ROOT / "examples/failure_workbench"
EVALUATION_ID = "11111111-2222-4333-8444-555555555555"


class LocalProviderHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
        prompt = body["messages"][-1]["content"]
        if "capital of France" in prompt:
            answer = "Paris is the capital of France and the seat of government."
        elif "service status" in prompt:
            answer = '{"ok":true}'
        else:
            self.send_error(400, "Unexpected smoke prompt")
            return
        response = json.dumps({
            "choices": [{"message": {"content": answer}}],
            "usage": {"prompt_tokens": 8, "completion_tokens": 8},
        }).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(response)))
        self.end_headers()
        self.wfile.write(response)

    def log_message(self, *_args):
        pass


def api_request(base_url: str, path: str, payload: dict | None = None) -> tuple[int, bytes, dict[str, str]]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    request = Request(base_url + path, data=data, headers=headers)
    try:
        with urlopen(request, timeout=30) as response:
            return response.status, response.read(), dict(response.headers.items())
    except HTTPError as error:
        return error.code, error.read(), dict(error.headers.items())


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="failure-workbench-smoke-", dir=ROOT) as scratch:
        root = Path(scratch)
        cases_path = root / "cases.jsonl"
        shutil.copyfile(EXAMPLE / "cases.jsonl", cases_path)
        storage_path = root / "results"
        storage_path.mkdir()
        shutil.copyfile(
            EXAMPLE / "saved-results" / f"{EVALUATION_ID}.json",
            storage_path / f"{EVALUATION_ID}.json",
        )

        provider = ThreadingHTTPServer(("127.0.0.1", 0), LocalProviderHandler)
        provider_thread = Thread(target=provider.serve_forever, daemon=True)
        provider_thread.start()
        config_path = root / "prompt-arena.yaml"
        config_path.write_text(yaml.safe_dump({
            "cases": str(cases_path),
            "templates_dir": str(EXAMPLE),
            "conversation_scenarios_dir": str(root / "no-scenarios"),
            "failure_workbench_dir": str(root / "repair-datasets"),
            "storage_dir": str(storage_path),
            "provider": {
                "type": "openai-compatible",
                "base_url": f"http://127.0.0.1:{provider.server_port}/v1",
                "model": "failure-workbench-smoke",
                "temperature": 0,
                "timeout": 10,
            },
        }), encoding="utf-8")

        app = None
        try:
            config, _ = load_config(config_path)
            runner = EvaluationRunner(config, load_cases(cases_path), config["storage_path"])
            app = ThreadingHTTPServer(("127.0.0.1", 0), create_handler(config, runner))
            app_thread = Thread(target=app.serve_forever, daemon=True)
            app_thread.start()
            base_url = f"http://127.0.0.1:{app.server_port}"

            status, body, _ = api_request(base_url, "/failure-workbench.html")
            assert status == 200 and "失败复盘".encode("utf-8") in body
            status, body, _ = api_request(base_url, "/")
            assert status == 200 and b"/failure-workbench.html" in body

            status, body, _ = api_request(base_url, f"/api/evaluations/{EVALUATION_ID}")
            assert status == 200, body.decode("utf-8")
            saved_run = json.loads(body)
            assert len(saved_run["variants"][0]["rows"]) == 2

            status, body, _ = api_request(base_url, "/api/failure-workbench/datasets")
            assert status == 200, body.decode("utf-8")
            assert json.loads(body) == []

            reviews = [
                {
                    "case_id": "capital-answer",
                    "variant_name": "Support prompt",
                    "expected": "Paris is the capital of France and the seat of government.",
                    "categories": ["missing-detail"],
                    "notes": "Include the seat of government for a complete answer.",
                },
                {
                    "case_id": "status-json",
                    "variant_name": "Support prompt",
                    "expected": '{"ok":true}',
                    "categories": ["wrong-format"],
                    "notes": "Return only the requested JSON object.",
                },
            ]
            status, body, _ = api_request(base_url, "/api/failure-workbench/datasets", {
                "evaluation_id": EVALUATION_ID,
                "name": "focused-repairs",
                "reviews": reviews,
            })
            assert status == 201, body.decode("utf-8")
            dataset_summary = json.loads(body)
            assert dataset_summary["case_count"] == 2

            dataset_id = dataset_summary["id"]
            status, body, _ = api_request(base_url, f"/api/failure-workbench/datasets/{dataset_id}")
            assert status == 200, body.decode("utf-8")
            dataset = json.loads(body)
            assert dataset["case_count"] == 2
            assert len(dataset["cases"]) == 2
            cases_by_source = {case["source"]["case_id"]: case for case in dataset["cases"]}
            assert cases_by_source["capital-answer"]["expected"] == reviews[0]["expected"]
            assert cases_by_source["capital-answer"]["source"]["observed_answer"] == "Paris."
            assert cases_by_source["capital-answer"]["notes"] == reviews[0]["notes"]
            assert cases_by_source["capital-answer"]["failure_categories"] == reviews[0]["categories"]
            assert cases_by_source["status-json"]["source"]["evaluation_id"] == EVALUATION_ID
            assert cases_by_source["status-json"]["failure_categories"] == reviews[1]["categories"]

            status, body, _ = api_request(base_url, f"/api/failure-workbench/datasets/{dataset_id}")
            assert status == 200, body.decode("utf-8")
            reloaded = json.loads(body)
            assert reloaded["cases"] == dataset["cases"]

            status, body, headers = api_request(base_url, f"/api/failure-workbench/datasets/{dataset_id}.jsonl")
            assert status == 200, body.decode("utf-8")
            assert "application/x-ndjson" in headers.get("Content-Type", "") or "jsonl" in headers.get("Content-Disposition", "")
            exported_path = root / "exported.jsonl"
            exported_path.write_bytes(body)
            exported_cases = load_cases(exported_path)
            assert exported_cases == dataset["cases"]
            assert exported_cases[0]["expected"] in {review["expected"] for review in reviews}

            status, body, _ = api_request(base_url, "/api/evaluations", {
                "dataset_id": dataset_id,
                "variants": [{"name": "Repaired reference check", "template": "{{input.question}}"}],
            })
            assert status == 201, body.decode("utf-8")
            result = json.loads(body)
            assert result["case_count"] == 2
            assert result["dataset_id"] == dataset_id
            status, body, _ = api_request(base_url, f"/api/evaluations/{result['id']}")
            assert status == 200 and json.loads(body)["dataset_id"] == dataset_id
            assert set(result["selected_case_ids"]) == {case["id"] for case in exported_cases}
            rows = result["variants"][0]["rows"]
            assert all(row["passed"] and not row.get("error") for row in rows), rows
            assert {row["response"] for row in rows} == {review["expected"] for review in reviews}
            assert all(row["case"]["source"]["evaluation_id"] == EVALUATION_ID for row in rows)

            print(json.dumps({
                "saved_evaluation_opened": EVALUATION_ID,
                "dataset_id": dataset_id,
                "reviewed_cases": len(dataset["cases"]),
                "jsonl_round_trip": True,
                "original_case_links": True,
                "runner_evaluation_id": result["id"],
                "runner_passed_cases": result["leaderboard"][0]["passed_cases"],
            }, ensure_ascii=False, indent=2))
        finally:
            if app is not None:
                app.shutdown()
                app.server_close()
            provider.shutdown()
            provider.server_close()


if __name__ == "__main__":
    main()
