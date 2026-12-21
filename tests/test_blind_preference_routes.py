import copy
import json
from http.server import ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.request import Request, urlopen
from uuid import uuid4

from prompt_arena.runner import EvaluationRunner
from prompt_arena.server import create_handler


def _request_json(base_url, method, path, payload=None):
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    request = Request(
        base_url + path,
        data=body,
        headers={"Content-Type": "application/json"} if body is not None else {},
        method=method,
    )
    with urlopen(request) as response:
        return response.status, json.loads(response.read())


def _evaluation(template, model, variant, source, dataset_id):
    evaluation = copy.deepcopy(template)
    evaluation["id"] = str(uuid4())
    evaluation["model"] = model
    evaluation["dataset_id"] = dataset_id
    selected_variant = evaluation["variants"][0]
    selected_variant["name"] = variant
    selected_variant["model"] = model
    selected_variant["template"] = f"仅揭晓后显示的提示词 {variant}"
    for row in selected_variant["rows"]:
        row["response"] = f"{source}-答案-{row['case_id']}"

    for case_id in ("shared-four", "shared-five", "shared-six", f"only-{source}"):
        row_input = {"text": f"问题 {case_id}"}
        selected_variant["rows"].append({
            "case_id": case_id,
            "input": row_input,
            "expected": "参考答案",
            "response": f"{source}-答案-{case_id}",
            "passed": True,
            "checks": [],
            "case": {"id": case_id, "input": row_input, "expected": "参考答案"},
        })
    return evaluation


def _source_for_answer(answer):
    return "A" if answer.startswith("甲-答案-") else "B"


def test_blind_preference_api_hides_sources_until_reveal_and_saves_votes(tmp_path):
    storage = tmp_path / "results"
    config = {
        "provider": {"type": "openai-compatible", "model": "无需连接模型"},
        "storage_path": storage,
        "conversation_scenarios_path": tmp_path / "scenarios",
        "templates_path": tmp_path / "templates",
        "failure_workbench_path": tmp_path / "failure-workbench",
    }
    runner = EvaluationRunner(config, [], storage)
    server = ThreadingHTTPServer(("127.0.0.1", 0), create_handler(config, runner))
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    source_path = Path(__file__).resolve().parents[1] / "examples/regression_baselines/base.json"
    template = json.loads(source_path.read_text(encoding="utf-8"))
    private_model_a = "模型甲-揭晓前隐藏"
    private_model_b = "模型乙-揭晓前隐藏"
    private_variant_a = "版本甲-揭晓前隐藏"
    private_variant_b = "版本乙-揭晓前隐藏"
    evaluation_a = _evaluation(template, private_model_a, private_variant_a, "甲", "共享数据集")
    evaluation_b = _evaluation(template, private_model_b, private_variant_b, "乙", "共享数据集")

    try:
        for evaluation in (evaluation_a, evaluation_b):
            status, imported = _request_json(
                base_url,
                "POST",
                "/api/experiment-compare/import",
                {"evaluation": evaluation},
            )
            assert status == 201
            assert imported["id"] == evaluation["id"]

        status, source_list = _request_json(base_url, "GET", "/api/blind-preference/evaluations")
        assert status == 200
        assert {item["id"] for item in source_list["evaluations"]} >= {
            evaluation_a["id"], evaluation_b["id"]
        }

        selection = {
            "evaluation_a_id": evaluation_a["id"],
            "variant_a": private_variant_a,
            "evaluation_b_id": evaluation_b["id"],
            "variant_b": private_variant_b,
        }
        status, preview = _request_json(
            base_url,
            "POST",
            "/api/blind-preference/preview",
            selection,
        )
        assert status == 200
        assert preview == {"paired_count": 6, "unmatched_count": 2}

        status, created = _request_json(
            base_url,
            "POST",
            "/api/blind-preference/sessions",
            selection,
        )
        assert status == 201
        assert len(created["questions"]) == 6
        assert {question["case_id"] for question in created["questions"]} == {
            "invoice-number", "total-due", "currency", "shared-four", "shared-five", "shared-six"
        }

        def assert_anonymous(session):
            encoded = json.dumps(session, ensure_ascii=False)
            for private_value in (
                evaluation_a["id"], evaluation_b["id"], private_model_a, private_model_b,
                private_variant_a, private_variant_b,
            ):
                assert private_value not in encoded
            for question in session["questions"]:
                assert "left_source" not in question
                assert "right_source" not in question

        assert_anonymous(created)
        status, resumed = _request_json(
            base_url, "GET", f"/api/blind-preference/sessions/{created['id']}"
        )
        assert status == 200
        assert_anonymous(resumed)
        assert resumed["current_question"]["id"] == resumed["questions"][0]["id"]

        choices = ("甲", "乙", "甲", "tie", "skip", "neither")
        manual_wins = {"A": 0, "B": 0}
        for index, preferred in enumerate(choices[:2]):
            question = resumed["questions"][index]
            choice = preferred
            if preferred in {"甲", "乙"}:
                source = "A" if preferred == "甲" else "B"
                choice = "left" if _source_for_answer(question["left_answer"]) == source else "right"
                manual_wins[source] += 1
            status, updated = _request_json(
                base_url,
                "POST",
                f"/api/blind-preference/sessions/{created['id']}/votes",
                {"question_id": question["id"], "choice": choice},
            )
            assert status == 200
            assert_anonymous(updated)

        status, resumed = _request_json(
            base_url, "GET", f"/api/blind-preference/sessions/{created['id']}"
        )
        assert status == 200
        assert resumed["progress"] == {"total": 6, "completed": 2, "remaining": 4}
        assert resumed["current_question"]["id"] == resumed["questions"][2]["id"]

        manual_selected = []
        for question, preferred in zip(resumed["questions"][2:], choices[2:]):
            if preferred in {"甲", "乙"}:
                source = "A" if preferred == "甲" else "B"
                choice = "left" if _source_for_answer(question["left_answer"]) == source else "right"
                selected_source = source
                manual_wins[source] += 1
            else:
                choice = preferred
                selected_source = {
                    "tie": "平局",
                    "skip": "已跳过",
                    "neither": "都不满意",
                }[preferred]
            manual_selected.append(selected_source)
            status, updated = _request_json(
                base_url,
                "POST",
                f"/api/blind-preference/sessions/{created['id']}/votes",
                {"question_id": question["id"], "choice": choice},
            )
            assert status == 200
            assert_anonymous(updated)

        status, revealed = _request_json(
            base_url,
            "POST",
            f"/api/blind-preference/sessions/{created['id']}/reveal",
            {},
        )
        assert status == 200
        assert revealed["revealed"] is True
        assert revealed["sources"]["A"]["evaluation_id"] == evaluation_a["id"]
        assert revealed["sources"]["A"]["model"] == private_model_a
        assert revealed["sources"]["A"]["variant"] == private_variant_a
        assert revealed["sources"]["B"]["evaluation_id"] == evaluation_b["id"]
        assert revealed["sources"]["B"]["model"] == private_model_b
        assert revealed["sources"]["B"]["variant"] == private_variant_b

        revealed_by_id = {question["id"]: question for question in revealed["questions"]}
        for question in resumed["questions"]:
            result = revealed_by_id[question["id"]]
            assert result["left_source"] == _source_for_answer(question["left_answer"])
            assert result["right_source"] == _source_for_answer(question["right_answer"])
        assert [revealed_by_id[question["id"]]["selected_source"] for question in resumed["questions"]] == [
            "A", "B", *manual_selected
        ]
        decisive_votes = sum(manual_wins.values())
        summary = revealed["summary"]
        assert summary["source_a_wins"] == manual_wins["A"]
        assert summary["source_b_wins"] == manual_wins["B"]
        assert summary["decisive_votes"] == decisive_votes
        assert summary["source_a_win_rate"] == round(manual_wins["A"] / decisive_votes, 4)
        assert summary["source_b_win_rate"] == round(manual_wins["B"] / decisive_votes, 4)
        assert summary["ties"] == 1
        assert summary["skipped"] == 1
        assert summary["neither"] == 1
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_blind_preference_preview_and_session_exclude_malformed_case_ids(tmp_path):
    storage = tmp_path / "results"
    config = {
        "provider": {"type": "openai-compatible", "model": "无需连接模型"},
        "storage_path": storage,
        "conversation_scenarios_path": tmp_path / "scenarios",
        "templates_path": tmp_path / "templates",
        "failure_workbench_path": tmp_path / "failure-workbench",
    }
    runner = EvaluationRunner(config, [], storage)
    server = ThreadingHTTPServer(("127.0.0.1", 0), create_handler(config, runner))
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    source_path = Path(__file__).resolve().parents[1] / "examples/regression_baselines/base.json"
    template = json.loads(source_path.read_text(encoding="utf-8"))
    evaluation_a = _evaluation(template, "模型甲", "版本甲", "甲", "共享数据集")
    evaluation_b = _evaluation(template, "模型乙", "版本乙", "乙", "共享数据集")
    evaluation_a["variants"][0]["rows"] = [
        {"case_id": "valid", "input": {"text": "有效问题"}, "response": "甲-有效回答"},
        {"case_id": "duplicate", "input": {"text": "重复问题一"}, "response": "甲-重复回答一"},
        {"case_id": "duplicate", "input": {"text": "重复问题二"}, "response": "甲-重复回答二"},
        {"input": {"text": "缺少编号的问题"}, "response": "甲-无编号回答"},
    ]
    evaluation_b["variants"][0]["rows"] = [
        {"case_id": "valid", "input": {"text": "有效问题"}, "response": "乙-有效回答"},
        {"case_id": "duplicate", "input": {"text": "重复问题"}, "response": "乙-重复回答"},
    ]
    for evaluation in (evaluation_a, evaluation_b):
        (storage / f"{evaluation['id']}.json").write_text(
            json.dumps(evaluation, ensure_ascii=False),
            encoding="utf-8",
        )
    selection = {
        "evaluation_a_id": evaluation_a["id"],
        "variant_a": "版本甲",
        "evaluation_b_id": evaluation_b["id"],
        "variant_b": "版本乙",
    }

    try:
        status, preview = _request_json(
            base_url,
            "POST",
            "/api/blind-preference/preview",
            selection,
        )
        assert status == 200
        assert preview == {"paired_count": 1, "unmatched_count": 4}

        status, created = _request_json(
            base_url,
            "POST",
            "/api/blind-preference/sessions",
            selection,
        )
        assert status == 201
        assert [question["case_id"] for question in created["questions"]] == ["valid"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
