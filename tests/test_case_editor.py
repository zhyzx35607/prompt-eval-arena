import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import sys
from threading import Thread
from urllib.request import Request, urlopen

import yaml
import pytest

from prompt_arena.cli import main
from prompt_arena.dataset import add_case
from prompt_arena.runner import load_cases
from prompt_arena.server import create_handler, load_config


def test_cli_clones_saved_response_to_jsonl_without_changing_original(tmp_path, monkeypatch, capsys):
    original = {
        "id": "source-case", "input": {"text": "question"}, "expected": "old",
        "checks": [{"type": "exact", "expected": "old"}], "tags": ["existing"],
    }
    cases_path = tmp_path / "cases.jsonl"
    cases_path.write_text(json.dumps(original) + "\n", encoding="utf-8")
    evaluation = {
        "id": "123e4567-e89b-12d3-a456-426614174000",
        "variants": [{"name": "Baseline", "rows": [{
            "case_id": "source-case", "input": original["input"], "response": "new answer",
        }]}],
    }
    results_path = tmp_path / "results"
    results_path.mkdir()
    (results_path / f"{evaluation['id']}.json").write_text(json.dumps(evaluation), encoding="utf-8")
    config_path = tmp_path / "arena.yaml"
    config_path.write_text(yaml.safe_dump({
        "cases": str(cases_path), "templates_dir": str(tmp_path / "templates"), "storage_dir": str(results_path),
    }), encoding="utf-8")

    monkeypatch.setattr(sys, "argv", [
        "prompt-arena", "cases", "clone-result", "--config", str(config_path),
        "--evaluation-id", evaluation["id"], "--variant", "Baseline", "--case-id", "source-case", "--tag", "regression",
    ])
    main()
    summary = json.loads(capsys.readouterr().out)
    loaded = load_cases(cases_path)
    saved = next(case for case in loaded if case["id"] == summary["case_id"])

    assert len(loaded) == 2
    assert loaded[0] == original
    assert saved != original
    assert saved["expected"] == "new answer"
    assert saved["checks"] == [{"type": "exact", "expected": "new answer"}]
    assert saved["source"] == {"evaluation_id": evaluation["id"], "variant": "Baseline", "case_id": "source-case"}
    with pytest.raises(ValueError, match="already exists"):
        add_case(cases_path, original)
    assert load_cases(cases_path)[0] == original


def test_browser_and_cli_run_the_same_tagged_subset(tmp_path, monkeypatch, capsys):
    class ChatHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            body = json.dumps({"choices": [{"message": {"content": "answer"}}],
                               "usage": {"prompt_tokens": 2, "completion_tokens": 1}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    provider = ThreadingHTTPServer(("127.0.0.1", 0), ChatHandler)
    provider_thread = Thread(target=provider.serve_forever, daemon=True)
    provider_thread.start()
    app = None
    try:
        cases_path = tmp_path / "cases.jsonl"
        cases = [
            {"id": "tagged", "input": {"text": "a"}, "expected": "answer", "checks": [{"type": "exact", "expected": "answer"}], "tags": ["regression"]},
            {"id": "untagged", "input": {"text": "b"}, "expected": "answer", "checks": [{"type": "exact", "expected": "answer"}], "tags": ["other"]},
        ]
        cases_path.write_text("".join(json.dumps(case) + "\n" for case in cases), encoding="utf-8")
        templates = tmp_path / "templates"
        templates.mkdir()
        (templates / "check.txt").write_text("{{input.text}}", encoding="utf-8")
        config_path = tmp_path / "arena.yaml"
        config_path.write_text(yaml.safe_dump({
            "cases": str(cases_path), "templates_dir": str(templates), "storage_dir": str(tmp_path / "results"),
            "provider": {"type": "openai-compatible", "base_url": f"http://127.0.0.1:{provider.server_port}/v1", "model": "local-smoke"},
        }), encoding="utf-8")
        config, _ = load_config(config_path)
        from prompt_arena.runner import EvaluationRunner

        runner = EvaluationRunner(config, load_cases(cases_path), config["storage_path"])
        app = ThreadingHTTPServer(("127.0.0.1", 0), create_handler(config, runner))
        Thread(target=app.serve_forever, daemon=True).start()

        ui_ids = [case["id"] for case in cases if "regression" in case["tags"]]
        request = Request(
            f"http://127.0.0.1:{app.server_port}/api/evaluations",
            data=json.dumps({"variants": [{"name": "Check", "template": "{{input.text}}"}], "case_ids": ui_ids, "tags": ["regression"]}).encode(),
            headers={"Content-Type": "application/json"}, method="POST",
        )
        with urlopen(request) as response:
            browser_result = json.loads(response.read())

        with urlopen(f"http://127.0.0.1:{app.server_port}/api/budget-picker") as response:
            picker_data = json.loads(response.read())

        capsys.readouterr()
        monkeypatch.setattr(sys, "argv", [
            "prompt-arena", "run", "--config", str(config_path), "--template", "Check", "--tag", "regression",
        ])
        main()
        cli_result = json.loads(capsys.readouterr().out)

        assert browser_result["selected_case_ids"] == ui_ids
        assert cli_result["selected_case_ids"] == ui_ids
        assert browser_result["case_count"] == cli_result["case_count"] == 1
        row = browser_result["variants"][0]["rows"][0]
        assert row["tags"] == ["regression"]
        assert (row["input_tokens"], row["output_tokens"]) == (2, 1)
        assert picker_data["evaluations"][0]["variants"][0]["rows"][0] == row
    finally:
        if app is not None:
            app.shutdown()
            app.server_close()
        provider.shutdown()
        provider.server_close()
