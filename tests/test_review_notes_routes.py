import json
from http.server import ThreadingHTTPServer
from threading import Thread
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

import pytest

from prompt_arena.runner import EvaluationRunner
from prompt_arena.server import create_handler


def _serve_review_notes(storage, tmp_path):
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
    return server, thread, f"http://127.0.0.1:{server.server_port}"


def _json_request(url, method="GET", payload=None):
    body = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = Request(url, data=body, headers={"Content-Type": "application/json"}, method=method)
    with urlopen(request) as response:
        return json.loads(response.read())


def test_review_notes_save_filter_edit_delete_and_survive_server_restart(tmp_path):
    storage = tmp_path / "results"
    storage.mkdir()
    evaluation_id = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    evaluation = {
        "id": evaluation_id,
        "created_at": "2026-12-11T00:00:00+00:00",
        "case_count": 3,
        "variants": [{"name": "版本甲", "rows": [
            {"case_id": "case/one", "input": "问题一", "response": "回答一"},
            {"case_id": "case-two", "input": "问题二", "response": "回答二"},
            {"case_id": "case-three", "input": "问题三", "response": "回答三"},
        ]}],
    }
    (storage / f"{evaluation_id}.json").write_text(json.dumps(evaluation, ensure_ascii=False), encoding="utf-8")
    collection_url = f"/api/review-notes/evaluations/{evaluation_id}"
    first_case_url = f"{collection_url}/cases/{quote('case/one', safe='')}"
    second_case_url = f"{collection_url}/cases/case-two"

    server, thread, base_url = _serve_review_notes(storage, tmp_path)
    try:
        assert _json_request(base_url + collection_url + "?has_note=true")["case_ids"] == []

        saved_one = _json_request(base_url + first_case_url, "PUT", {"note": "事实正确，但太啰嗦"})
        saved_two = _json_request(base_url + second_case_url, "PUT", {"note": "需要专家复核：日期依据"})
        assert saved_one["case_id"] == "case/one"
        assert saved_two["case_id"] == "case-two"
        with pytest.raises(HTTPError) as error:
            _json_request(base_url + second_case_url, "PUT", {"note": "字" * 4001})
        assert error.value.code == 400

        with_notes = _json_request(base_url + collection_url + "?has_note=true")
        assert with_notes["case_ids"] == ["case/one", "case-two"]
        without_notes = _json_request(base_url + collection_url + "?has_note=false")
        assert without_notes["case_ids"] == ["case-three"]
        keyword_matches = _json_request(base_url + collection_url + "?q=" + quote("专家复核"))
        assert keyword_matches["case_ids"] == ["case-two"]

        edited = _json_request(base_url + first_case_url, "PUT", {"note": "事实正确，已精简"})
        assert edited["note"] == "事实正确，已精简"
        assert _json_request(base_url + first_case_url)["note"] == "事实正确，已精简"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    restarted_server, restarted_thread, restarted_url = _serve_review_notes(storage, tmp_path)
    try:
        assert _json_request(restarted_url + first_case_url)["note"] == "事实正确，已精简"
        reloaded = _json_request(restarted_url + collection_url + "?q=" + quote("已精简"))
        assert reloaded["case_ids"] == ["case/one"]
        deleted = _json_request(restarted_url + second_case_url, "DELETE")
        assert deleted["deleted"] is True
        assert _json_request(restarted_url + collection_url + "?has_note=true")["case_ids"] == ["case/one"]
    finally:
        restarted_server.shutdown()
        restarted_server.server_close()
        restarted_thread.join(timeout=2)


def test_review_notes_api_validates_notes_and_handles_missing_notes(tmp_path):
    storage = tmp_path / "results"
    storage.mkdir()
    evaluation_id = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
    evaluation = {
        "id": evaluation_id,
        "created_at": "2026-12-11T00:00:00+00:00",
        "case_count": 1,
        "variants": [{"name": "版本甲", "rows": [
            {"case_id": "case-one", "input": "问题一", "response": "回答一"},
        ]}],
    }
    (storage / f"{evaluation_id}.json").write_text(json.dumps(evaluation, ensure_ascii=False), encoding="utf-8")
    collection_url = f"/api/review-notes/evaluations/{evaluation_id}"
    case_url = f"{collection_url}/cases/case-one"
    missing_case_url = f"{collection_url}/cases/not-in-evaluation"

    server, thread, base_url = _serve_review_notes(storage, tmp_path)
    try:
        empty_note = _json_request(base_url + case_url)
        assert empty_note == {
            "evaluation_id": evaluation_id,
            "case_id": "case-one",
            "note": "",
            "failure_reason": "",
            "handling_note": "",
            "created_at": None,
            "updated_at": None,
        }

        with pytest.raises(HTTPError) as error:
            _json_request(base_url + case_url, "PUT", {"note": "   "})
        assert error.value.code == 400

        with pytest.raises(HTTPError) as error:
            _json_request(base_url + missing_case_url, "PUT", {"note": "不应保存"})
        assert error.value.code == 404

        with pytest.raises(HTTPError) as error:
            _json_request(base_url + collection_url + "?has_note=maybe")
        assert error.value.code == 400

        assert _json_request(base_url + case_url, "DELETE")["deleted"] is False
        assert _json_request(base_url + case_url, "DELETE")["deleted"] is False
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
