"""Verify a saved failure can be exported, re-imported, and re-evaluated."""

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


def api_request(
    base_url: str, path: str, payload: dict | None = None
) -> tuple[int, bytes, dict[str, str]]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    request = Request(base_url + path, data=data, headers=headers)
    try:
        with urlopen(request, timeout=30) as response:
            return response.status, response.read(), dict(response.headers.items())
    except HTTPError as error:
        return error.code, error.read(), dict(error.headers.items())


def require_json(status: int, body: bytes, expected_status: int) -> dict:
    assert status == expected_status, body.decode("utf-8", errors="replace")
    return json.loads(body)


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
            "failure_workbench_dir": str(root / "failure-workbench"),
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
        app_thread = None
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
            saved_run = require_json(status, body, 200)
            source_cases = {case["id"]: case for case in load_cases(cases_path)}
            variant = next(item for item in saved_run["variants"] if item["name"] == "Support prompt")
            failed_rows = [row for row in variant["rows"] if row.get("passed") is False]
            assert len(failed_rows) == 2
            for row in failed_rows:
                source = source_cases[row["case_id"]]
                assert row["input"] == source["input"]
                assert row["response"] in {"Paris.", 'The service is running. {"ok":true}'}
                assert row["case"]["checks"] == source["checks"]
                assert any(check.get("passed") is False and check.get("detail") for check in row["checks"])

            status, body, _ = api_request(base_url, "/api/failure-workbench/case-packs", {
                "evaluation_id": EVALUATION_ID,
                "name": "原始失败复跑样例",
                "selections": [
                    {"variant_name": variant["name"], "case_id": row["case_id"]}
                    for row in failed_rows
                ],
            })
            case_pack = require_json(status, body, 201)
            assert case_pack["case_count"] == 2
            pack_by_source = {case["provenance"]["case_id"]: case for case in case_pack["cases"]}
            assert set(pack_by_source) == {row["case_id"] for row in failed_rows}
            for row in failed_rows:
                case = pack_by_source[row["case_id"]]
                source = source_cases[row["case_id"]]
                assert case["input"] == source["input"]
                assert case["checks"] == source["checks"]
                assert case["provenance"]["observed_answer"] == row["response"]
                assert case["provenance"]["checks"] == row["checks"]

            status, body, headers = api_request(base_url, case_pack["download_url"])
            assert status == 200, body.decode("utf-8", errors="replace")
            assert "application/x-ndjson" in headers.get("Content-Type", "")
            exported_path = root / "failure-case-pack.jsonl"
            exported_path.write_bytes(body)
            exported_cases = load_cases(exported_path)
            assert exported_cases == case_pack["cases"]

            status, body, _ = api_request(base_url, "/api/dataset-import/preview", {
                "jsonl_text": body.decode("utf-8"),
            })
            preview = require_json(status, body, 200)
            assert preview["valid_count"] == 2 and preview["failure_count"] == 0
            assert preview["cases"] == exported_cases

            status, body, _ = api_request(base_url, "/api/dataset-import", {
                "name": "重新导入的失败复跑样例",
                "jsonl_text": exported_path.read_text(encoding="utf-8"),
            })
            imported = require_json(status, body, 201)
            assert imported["imported_count"] == 2 and imported["failed_count"] == 0

            status, body, _ = api_request(
                base_url, f"/api/dataset-import/datasets/{imported['dataset_id']}"
            )
            imported_dataset = require_json(status, body, 200)
            assert imported_dataset["cases"] == exported_cases

            status, body, _ = api_request(base_url, "/api/evaluations", {
                "dataset_source": "dataset_import",
                "dataset_id": imported["dataset_id"],
                "variants": [{"name": "Local reference check", "template": "{{input.question}}"}],
            })
            result = require_json(status, body, 201)
            assert result["dataset_id"] == imported["dataset_id"]
            assert set(result["selected_case_ids"]) == {case["id"] for case in exported_cases}
            rows = result["variants"][0]["rows"]
            assert len(rows) == 2 and all(row["passed"] and not row.get("error") for row in rows), rows
            assert {row["response"] for row in rows} == {case["expected"] for case in exported_cases}
            assert all(row["case"]["provenance"]["evaluation_id"] == EVALUATION_ID for row in rows)
            assert result["leaderboard"][0]["passed_cases"] == 2

            status, body, _ = api_request(base_url, f"/api/evaluations/{result['id']}")
            reloaded_run = require_json(status, body, 200)
            assert reloaded_run["variants"][0]["rows"] == rows

            print(json.dumps({
                "source_evaluation": EVALUATION_ID,
                "failed_inputs_answers_and_checks_verified": len(failed_rows),
                "case_pack_export_import_round_trip": len(exported_cases),
                "imported_evaluation": result["id"],
                "passed_cases": result["leaderboard"][0]["passed_cases"],
            }, ensure_ascii=False, indent=2))
        finally:
            if app is not None:
                app.shutdown()
                app.server_close()
            if app_thread is not None:
                app_thread.join(timeout=2)
            provider.shutdown()
            provider.server_close()
            provider_thread.join(timeout=2)


if __name__ == "__main__":
    main()
