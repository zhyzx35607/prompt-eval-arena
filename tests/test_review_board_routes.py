import csv
import io
import json
from http.server import ThreadingHTTPServer
from threading import Thread
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

from prompt_arena.runner import EvaluationRunner
from prompt_arena.server import create_handler
from prompt_eval_arena.review_board.store import ReviewBoardStore, export_csv


def test_review_board_routes_save_encoded_sample_and_export_csv(tmp_path):
    storage = tmp_path / "results"
    storage.mkdir()
    evaluation_id = "33333333-3333-4333-8333-333333333333"
    case_id = "题目+一/二"
    evaluation = {
        "id": evaluation_id,
        "created_at": "2026-12-09T00:00:00+00:00",
        "case_count": 2,
        "model": "复核测试模型",
        "leaderboard": [],
        "variants": [
            {"name": "版本甲", "model": "模型甲", "rows": [
                {"case_id": case_id, "input": {"question": "应付金额？"}, "expected": "12 元",
                 "response": "12 元", "checks": [{"passed": True}]},
                {"case_id": "题目二", "input": "日期？", "expected": "今天",
                 "response": "昨天", "checks": [{"passed": False}]},
            ]},
            {"name": "版本乙", "model": "模型乙", "rows": [
                {"case_id": case_id, "response": "十二元", "checks": [{"passed": False}]},
                {"case_id": "题目二", "response": "今天", "checks": [{"passed": True}]},
            ]},
        ],
    }
    (storage / f"{evaluation_id}.json").write_text(json.dumps(evaluation, ensure_ascii=False), encoding="utf-8")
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
    base_url = f"http://127.0.0.1:{server.server_port}"
    review_url = f"{base_url}/api/review-board/evaluations/{evaluation_id}"
    encoded_case_id = quote(case_id, safe="")
    try:
        with urlopen(f"{base_url}/api/evaluations") as response:
            assert json.loads(response.read())[0]["id"] == evaluation_id

        with urlopen(review_url) as response:
            assert json.loads(response.read())["evaluation"]["id"] == evaluation_id

        request = Request(
            f"{review_url}/reviews/{encoded_case_id}",
            data=json.dumps({"status": "review", "notes": "核对金额与写法。"}, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="PUT",
        )
        with urlopen(request) as response:
            assert json.loads(response.read())["case_id"] == case_id

        saved_path = storage / ".review-board" / f"{evaluation_id}.json"
        assert json.loads(saved_path.read_text(encoding="utf-8"))["reviews"][case_id]["notes"] == "核对金额与写法。"
        with urlopen(review_url) as response:
            review_result = json.loads(response.read())
        reviews = review_result["reviews"]
        assert reviews[0]["case_id"] == case_id
        assert reviews[0]["status"] == "review"

        preference_url = f"{review_url}/preferences/{encoded_case_id}"
        request = Request(
            preference_url,
            data=b'{"choice":"a"}',
            headers={"Content-Type": "application/json"},
            method="PUT",
        )
        with urlopen(request) as response:
            saved_preference = json.loads(response.read())
        assert saved_preference["case_id"] == case_id
        assert saved_preference["choice"] == "a"

        request = Request(
            preference_url,
            data=b'{"choice":"tie"}',
            headers={"Content-Type": "application/json"},
            method="PUT",
        )
        with urlopen(request) as response:
            assert json.loads(response.read())["choice"] == "tie"
        with urlopen(review_url) as response:
            review_result = json.loads(response.read())
        assert len(review_result["preferences"]) == 1
        assert review_result["preferences"][0]["case_id"] == case_id
        assert review_result["preferences"][0]["choice"] == "tie"
        assert review_result["preferences"][0]["updated_at"]
        assert review_result["preference_summary"] == {"a": 0, "b": 0, "tie": 1, "total": 1}
        saved_record = json.loads((storage / ".review-board" / f"{evaluation_id}.json").read_text(encoding="utf-8"))
        assert saved_record["preferences"][case_id]["choice"] == "tie"

        request = Request(
            preference_url,
            data=b'{"choice":"neither"}',
            method="PUT",
        )
        try:
            urlopen(request)
        except HTTPError as error:
            assert error.code == 400
            assert "人工偏好" in json.loads(error.read())["error"]
        else:
            raise AssertionError("无效人工偏好应返回 400")

        invalid_json = Request(
            f"{review_url}/reviews/{encoded_case_id}", data=b"{", method="PUT",
        )
        try:
            urlopen(invalid_json)
        except HTTPError as error:
            assert error.code == 400
            assert json.loads(error.read()) == {"error": "JSON 格式有误，请检查请求内容"}
        else:
            raise AssertionError("非法 JSON 应返回 400")

        unknown_sample = Request(
            f"{review_url}/reviews/{quote('未知样本', safe='')}",
            data=b'{"status":"done","notes":""}',
            method="PUT",
        )
        try:
            urlopen(unknown_sample)
        except HTTPError as error:
            assert error.code == 400
            assert json.loads(error.read()) == {"error": "找不到这份评测中的样本"}
        else:
            raise AssertionError("未知样本应被拒绝")

        with urlopen(f"{review_url}/export.csv") as response:
            assert response.headers.get_content_type() == "text/csv"
            assert response.headers.get_content_charset() == "utf-8"
            content = response.read()
        assert content.startswith(b"\xef\xbb\xbf")
        rows = list(csv.DictReader(io.StringIO(content.decode("utf-8-sig"), newline="")))
        assert [row["样本编号"] for row in rows] == [case_id, "题目二"]
        assert rows[0]["样本输入"] == '{"question": "应付金额？"}'
        assert rows[0]["版本1（版本甲 / 模型甲）得分"] == "1.0"
        assert rows[0]["版本2（版本乙 / 模型乙）与首版分差"] == "-1.0"
        assert rows[0]["复核状态"] == "复核中"
        assert rows[0]["人工备注"] == "核对金额与写法。"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_review_board_csv_escapes_formula_cells_and_preserves_scores():
    evaluation = {
        "id": "44444444-4444-4444-8444-444444444444",
        "variants": [{"name": "版本甲", "model": "模型甲", "rows": [{
            "case_id": "case-1",
            "input": " \t=2+2",
            "expected": "12 元",
            "response": "@SUM(A1:A2)",
            "checks": [{"passed": True}],
        }]}],
    }
    csv_rows = list(csv.reader(io.StringIO(export_csv(evaluation, [{
        "case_id": "case-1", "status": "review", "notes": "\n=执行公式()",
    }]))))

    assert csv_rows[1][0] == "case-1"
    assert csv_rows[1][1] == "' \t=2+2"
    assert csv_rows[1][3] == "'@SUM(A1:A2)"
    assert csv_rows[1][4] == "1.0"
    assert csv_rows[1][-2] == "'\n=执行公式()"


def test_corrupt_review_record_is_not_overwritten(tmp_path):
    evaluation_id = "55555555-5555-4555-8555-555555555555"
    store = ReviewBoardStore(tmp_path)
    record_path = store.storage_dir / f"{evaluation_id}.json"
    record_path.write_text("{damaged", encoding="utf-8")

    try:
        store.list_reviews(evaluation_id)
    except ValueError as error:
        assert "无法读取" in str(error)
    else:
        raise AssertionError("损坏的复核记录不应显示为空记录")

    try:
        store.save_review(evaluation_id, "case-1", "done", "新的备注")
    except ValueError as error:
        assert "未覆盖现有数据" in str(error)
    else:
        raise AssertionError("损坏的复核记录不应被静默覆盖")
    assert record_path.read_text(encoding="utf-8") == "{damaged"

    malformed = {"evaluation_id": evaluation_id, "reviews": {"case-1": {"status": [], "notes": ""}}}
    record_path.write_text(json.dumps(malformed), encoding="utf-8")
    try:
        store.list_reviews(evaluation_id)
    except ValueError as error:
        assert "格式无效" in str(error)
    else:
        raise AssertionError("无效状态类型不应导致读取接口异常")
    try:
        store.save_review(evaluation_id, "case-1", "done", "新的备注")
    except ValueError as error:
        assert "未覆盖现有数据" in str(error)
    else:
        raise AssertionError("无效状态类型的复核记录不应被覆盖")
    assert json.loads(record_path.read_text(encoding="utf-8")) == malformed
