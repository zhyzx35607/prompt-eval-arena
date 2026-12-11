import json
from http.server import ThreadingHTTPServer
from threading import Thread
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from prompt_arena.runner import EvaluationRunner
from prompt_arena.server import create_handler
from prompt_eval_arena.side_by_side_review import SideBySideReviewStore


def _evaluation():
    case_ids = ["case-1", "case-2", "case-3"]
    variants = []
    for name, offset in [("版本甲", 0), ("版本乙", 1)]:
        rows = [
            {
                "case_id": case_id,
                "input": {"question": f"问题 {case_id}"},
                "response": f"{name}回答 {case_id}",
                "passed": (index + offset) % 2 == 0,
                "checks": [{"name": "正确", "passed": (index + offset) % 2 == 0}],
            }
            for index, case_id in enumerate(case_ids)
        ]
        if offset:
            rows.reverse()
            rows.append({"case_id": "only-in-b", "response": "孤立回答"})
        variants.append({"name": name, "model": "本地测试模型", "template": "回答 {{input.question}}", "rows": rows})
    return {
        "id": "11111111-1111-4111-8111-111111111111",
        "created_at": "2026-12-11T00:00:00+00:00",
        "case_count": 3,
        "leaderboard": [],
        "variants": variants,
    }


def test_saved_run_api_aligns_rows_and_updates_live_preference_totals(tmp_path):
    storage = tmp_path / "results"
    storage.mkdir()
    evaluation = _evaluation()
    (storage / f"{evaluation['id']}.json").write_text(json.dumps(evaluation), encoding="utf-8")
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
    url = (f"http://127.0.0.1:{server.server_port}/api/side-by-side-review/{evaluation['id']}"
           f"?{urlencode({'variant_a': '版本甲', 'variant_b': '版本乙'})}")
    try:
        with urlopen(url) as response:
            review = json.loads(response.read())
        assert [row["case_id"] for row in review["rows"]] == ["case-1", "case-2", "case-3"]
        assert review["rows"][0]["b"]["response"] == "版本乙回答 case-1"
        assert review["rows"][0]["input"] == {"question": "问题 case-1"}
        assert review["rows"][0]["a"]["checks"][0]["passed"] is True
        assert review["rows"][0]["b"]["checks"][0]["passed"] is False
        assert review["summary"] == {
            "a": 0, "b": 0, "tie": 0, "reviewed": 0, "total": 3, "remaining": 3,
            "a_name": "版本甲", "b_name": "版本乙",
        }

        preference_url = f"http://127.0.0.1:{server.server_port}/api/side-by-side-review/preferences"
        for case_id, choice, expected in [("case-1", "a", (1, 0, 0)), ("case-2", "tie", (1, 0, 1)),
                                          ("case-3", "b", (1, 1, 1))]:
            request = Request(
                preference_url,
                data=json.dumps({"evaluation_id": evaluation["id"], "variant_a": "版本甲", "variant_b": "版本乙",
                                 "case_id": case_id, "choice": choice}).encode(),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urlopen(request) as response:
                saved = json.loads(response.read())
            assert saved["summary"]["reviewed"] == sum(expected)
            assert (saved["summary"]["a"], saved["summary"]["b"], saved["summary"]["tie"]) == expected
            with urlopen(f"http://127.0.0.1:{server.server_port}/api/evaluations/{evaluation['id']}") as response:
                detail = json.loads(response.read())
            assert detail["side_by_side_reviews"] == [{
                "variant_a": "版本甲", "variant_b": "版本乙", "summary": saved["summary"],
            }]

        request = Request(
            preference_url,
            data=json.dumps({"evaluation_id": evaluation["id"], "variant_a": "版本甲", "variant_b": "版本乙",
                             "case_id": "case-2", "choice": "a"}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(request) as response:
            changed = json.loads(response.read())
        assert changed["summary"]["a"] == 2 and changed["summary"]["tie"] == 0
        with urlopen(f"http://127.0.0.1:{server.server_port}/api/evaluations") as response:
            experiments = json.loads(response.read())
        assert experiments[0]["side_by_side_reviews"] == [{
            "variant_a": "版本甲", "variant_b": "版本乙", "summary": changed["summary"],
        }]
        reloaded = SideBySideReviewStore(storage).get_review(evaluation, "版本甲", "版本乙")
        assert reloaded["summary"] == changed["summary"]
        assert {row["case_id"]: row["preference"]["choice"] for row in reloaded["rows"]} == {
            "case-1": "a", "case-2": "a", "case-3": "b",
        }
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_preferences_are_scoped_to_variant_pair_and_reversed_labels(tmp_path):
    store = SideBySideReviewStore(tmp_path)
    evaluation = _evaluation()
    evaluation["variants"].append({"name": "版本丙", "model": "本地测试模型", "rows": [
        {"case_id": "case-1", "input": {"question": "问题 case-1"}, "response": "丙回答"},
    ]})
    store.save_preference(evaluation, "版本甲", "版本乙", "case-1", "a")
    store.save_preference(evaluation, "版本甲", "版本乙", "case-2", "tie")
    store.save_preference(evaluation, "版本甲", "版本丙", "case-1", "b")

    reversed_pair = store.get_review(evaluation, "版本乙", "版本甲")
    assert reversed_pair["summary"]["b"] == 1
    assert reversed_pair["summary"]["tie"] == 1
    assert reversed_pair["rows"][0]["preference"]["choice"] == "b"
    separate_pair = store.get_review(evaluation, "版本甲", "版本丙")
    assert separate_pair["summary"]["b"] == 1 and separate_pair["summary"]["reviewed"] == 1
    assert [row["case_id"] for row in separate_pair["rows"]] == ["case-1"]
