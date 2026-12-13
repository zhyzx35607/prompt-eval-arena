import json
from http.server import ThreadingHTTPServer
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from prompt_arena.runner import EvaluationRunner
from prompt_arena.server import create_handler
from prompt_eval_arena.failure_workbench import list_datasets, load_dataset


EVALUATION_ID = "123e4567-e89b-12d3-a456-426614174000"
BASELINE_NAME = "基线版本"
CANDIDATE_NAME = "候选版本"


def _case(case_id, expected="正确答案"):
    return {
        "id": case_id,
        "input": {"question": f"问题 {case_id}"},
        "expected": expected,
        "checks": [{"type": "exact", "expected": expected}],
        "tags": ["回归", "优先"],
        "metadata": {"nested": [1, {"保留": True}]},
    }


def _row(case_id, outcomes, *, expected="正确答案", snapshot=True, error=None):
    row = {
        "case_id": case_id,
        "input": {"question": f"问题 {case_id}"},
        "expected": expected,
        "checks": [{"passed": outcome} for outcome in outcomes],
    }
    if snapshot:
        row["case"] = _case(case_id, expected)
    if error:
        row["error"] = error
    return row


def _start_server(tmp_path):
    storage = tmp_path / "results"
    workbench = tmp_path / "failure-workbench"
    config = {
        "provider": {"type": "openai-compatible", "model": "unused"},
        "storage_path": storage,
        "conversation_scenarios_path": tmp_path / "scenarios",
        "templates_path": tmp_path / "templates",
        "failure_workbench_path": workbench,
    }
    for directory in (storage, config["conversation_scenarios_path"], config["templates_path"]):
        directory.mkdir(parents=True)
    evaluation = {
        "id": EVALUATION_ID,
        "variants": [
            {
                "name": BASELINE_NAME,
                "rows": [
                    _row("regression", [True, True]),
                    _row("improvement", [False]),
                    _row("unchanged", [True]),
                    _row("missing-snapshot", [True, True]),
                    _row("unavailable", [True], error="provider failed"),
                    _row("other-regression", [True, True], expected="另一个正确答案"),
                ],
            },
            {
                "name": CANDIDATE_NAME,
                "rows": [
                    _row("regression", [True, False]),
                    _row("improvement", [True]),
                    _row("unchanged", [True]),
                    _row("missing-snapshot", [False], snapshot=False),
                    _row("unavailable", [False], error="provider failed"),
                    _row("other-regression", [True, False], expected="另一个正确答案"),
                ],
            },
        ],
    }
    evaluation_path = storage / f"{EVALUATION_ID}.json"
    evaluation_bytes = json.dumps(evaluation, ensure_ascii=False, indent=2).encode("utf-8")
    evaluation_path.write_bytes(evaluation_bytes)
    runner = EvaluationRunner(config, [], storage)
    server = ThreadingHTTPServer(("127.0.0.1", 0), create_handler(config, runner))
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, config, evaluation_bytes


def _post(server, evaluation_id, payload):
    request = Request(
        f"http://127.0.0.1:{server.server_port}/api/evaluations/{evaluation_id}/prompt-comparison/datasets",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=5) as response:
            return response.status, json.loads(response.read())
    except HTTPError as error:
        return error.code, json.load(error)


def test_saves_selected_regression_snapshots_without_modifying_evaluation(tmp_path):
    server, thread, config, evaluation_bytes = _start_server(tmp_path)
    try:
        status, dataset = _post(server, EVALUATION_ID, {
            "name": "回归数据集",
            "baseline": BASELINE_NAME,
            "candidate": CANDIDATE_NAME,
            "case_ids": ["regression", "regression"],
        })

        expected_case = _case("regression")
        unselected_case = _case("other-regression", "另一个正确答案")
        assert status == 201
        assert dataset["id"]
        assert dataset["name"] == "回归数据集"
        assert dataset["case_count"] == 1
        assert dataset["cases"] == [expected_case]
        assert unselected_case not in dataset["cases"]
        assert load_dataset(config["failure_workbench_path"], dataset["id"]) == dataset
        assert len(list_datasets(config["failure_workbench_path"])) == 1
        assert (config["storage_path"] / f"{EVALUATION_ID}.json").read_bytes() == evaluation_bytes
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.mark.parametrize(
    ("payload", "evaluation_id", "expected_status", "message"),
    [
        ({"name": "回归", "baseline": BASELINE_NAME, "candidate": CANDIDATE_NAME,
          "case_ids": ["improvement"]}, EVALUATION_ID, 400, "只能保存退步样本"),
        ({"name": "回归", "baseline": BASELINE_NAME, "candidate": CANDIDATE_NAME,
          "case_ids": ["unchanged"]}, EVALUATION_ID, 400, "只能保存退步样本"),
        ({"name": "回归", "baseline": BASELINE_NAME, "candidate": CANDIDATE_NAME,
          "case_ids": ["unavailable"]}, EVALUATION_ID, 400, "只能保存退步样本"),
        ({"name": "回归", "baseline": BASELINE_NAME, "candidate": CANDIDATE_NAME,
          "case_ids": ["missing-snapshot"]}, EVALUATION_ID, 400, "缺少候选版本的完整原始快照"),
        ({"name": "回归", "baseline": BASELINE_NAME, "candidate": BASELINE_NAME,
          "case_ids": ["regression"]}, EVALUATION_ID, 400, "两个不同的提示词版本"),
        ({"name": "回归", "baseline": BASELINE_NAME, "candidate": CANDIDATE_NAME,
          "case_ids": []}, EVALUATION_ID, 400, "至少一个有效的退步样本编号"),
        ({"name": "回归", "baseline": BASELINE_NAME, "candidate": CANDIDATE_NAME,
          "case_ids": [" "]}, EVALUATION_ID, 400, "至少一个有效的退步样本编号"),
        ({"name": "回归", "baseline": BASELINE_NAME, "candidate": CANDIDATE_NAME,
          "case_ids": ["not-found"]}, EVALUATION_ID, 400, "找不到所选样本"),
        ({"name": " ", "baseline": BASELINE_NAME, "candidate": CANDIDATE_NAME,
          "case_ids": ["regression"]}, EVALUATION_ID, 400, "请输入回归数据集名称"),
        ({"name": "回归", "baseline": BASELINE_NAME, "candidate": CANDIDATE_NAME,
          "case_ids": ["regression"]}, "not-an-id", 400, "评测编号必须是标准 UUID"),
    ],
)
def test_rejects_invalid_or_non_regression_selections_without_writes(
    tmp_path, payload, evaluation_id, expected_status, message,
):
    server, thread, config, evaluation_bytes = _start_server(tmp_path)
    try:
        status, response = _post(server, evaluation_id, payload)

        assert status == expected_status
        assert message in response["error"]
        assert list_datasets(config["failure_workbench_path"]) == []
        assert list(config["failure_workbench_path"].glob("*.jsonl")) == []
        assert (config["storage_path"] / f"{EVALUATION_ID}.json").read_bytes() == evaluation_bytes
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
