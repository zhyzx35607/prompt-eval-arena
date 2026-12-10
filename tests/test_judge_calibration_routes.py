import csv
import io
import json
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.request import Request, urlopen

from prompt_arena.runner import EvaluationRunner
from prompt_arena.server import create_handler


def test_judge_calibration_routes_compare_human_ratings_and_export_disagreements(tmp_path):
    storage = tmp_path / "results"
    storage.mkdir()
    evaluation_path = (
        Path(__file__).resolve().parents[1]
        / "examples/failure_workbench/saved-results/11111111-2222-4333-8444-555555555555.json"
    )
    evaluation = json.loads(evaluation_path.read_text(encoding="utf-8"))
    evaluation_id = evaluation["id"]
    (storage / f"{evaluation_id}.json").write_text(
        json.dumps(evaluation, ensure_ascii=False), encoding="utf-8",
    )
    config = {
        "provider": {"type": "openai-compatible", "base_url": "http://127.0.0.1:1/v1", "model": "unused"},
        "storage_path": storage,
        "conversation_scenarios_path": tmp_path / "scenarios",
        "templates_path": tmp_path / "templates",
        "failure_workbench_path": tmp_path / "failure-workbench",
    }
    runner = EvaluationRunner(config, [], storage)
    server = ThreadingHTTPServer(("127.0.0.1", 0), create_handler(config, runner))
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}/api/judge-calibration/evaluations"
    evaluation_url = f"{base_url}/{evaluation_id}"
    try:
        with urlopen(base_url) as response:
            listed = json.loads(response.read())
        assert [item["id"] for item in listed["evaluations"]] == [evaluation_id]

        with urlopen(evaluation_url) as response:
            initial = json.loads(response.read())
        assert initial["evaluation_id"] == evaluation_id
        assert initial["reviewed_count"] == 0
        assert initial["agreement_rate"] is None

        ratings = [
            {"variant_name": "Support prompt", "case_id": "capital-answer", "check_index": 0,
             "human_passed": False, "notes": "简短回答表达正确。"},
            {"variant_name": "Support prompt", "case_id": "status-json", "check_index": 0,
             "human_passed": True, "notes": "JSON 内容正确，前后说明可忽略。"},
        ]
        for rating in ratings:
            request = Request(
                evaluation_url,
                data=json.dumps(rating, ensure_ascii=False).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urlopen(request) as response:
                saved = json.loads(response.read())
            assert saved["case_id"] == rating["case_id"]

        with urlopen(evaluation_url) as response:
            calibration = json.loads(response.read())
        assert calibration["reviewed_count"] == 2
        assert calibration["agreement_count"] == 1
        assert calibration["disagreement_count"] == 1
        assert calibration["agreement_rate"] == 0.5
        assert {row["case_id"] for row in calibration["rows"] if row["agreed"] is False} == {"status-json"}

        with urlopen(evaluation_url + "/export.csv?filter=disagreements") as response:
            assert response.headers.get_content_type() == "text/csv"
            rows = list(csv.DictReader(io.StringIO(response.read().decode("utf-8-sig"), newline="")))
        assert len(rows) == 1
        assert rows[0]["样本编号"] == "status-json"
        assert rows[0]["自动判断"] == "未通过"
        assert rows[0]["人工判断"] == "通过"
        assert rows[0]["是否一致"] == "分歧"
        assert rows[0]["人工备注"] == "JSON 内容正确，前后说明可忽略。"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
