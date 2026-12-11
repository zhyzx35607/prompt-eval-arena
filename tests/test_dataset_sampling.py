import json
from http.server import ThreadingHTTPServer
from threading import Thread
from urllib.request import Request, urlopen

from prompt_arena.runner import EvaluationRunner, load_cases
from prompt_arena.scoring import score_response
from prompt_arena.server import create_handler
from prompt_eval_arena.error_buckets import ErrorBucketStore
from prompt_eval_arena.failure_workbench import dataset_path, load_dataset


def test_http_sampling_saves_runner_dataset_for_next_evaluation(tmp_path):
    evaluation_id = "123e4567-e89b-12d3-a456-426614174000"
    variant_name = "简洁版"
    score_fractions = [1, 2, 2, 3, 1]
    categories = ["缺少细节", "格式错误", "缺少细节", "格式错误", "缺少细节"]
    cases = [
        {
            "id": f"case-{index}",
            "input": {"question": f"问题 {index}"},
            "expected": "正确答案",
            "checks": [
                {"type": "exact", "expected": "正确答案" if check < passed else "其他答案"}
                for check in range(4)
            ],
            "tags": (
                ["support", "priority"] if index == 1 else
                ["support"] if index < 4 else
                ["billing"]
            ),
        }
        for index, passed in enumerate(score_fractions, 1)
    ]
    rows = []
    for case in cases:
        checks = score_response("正确答案", case["checks"])
        rows.append({
            "case_id": case["id"],
            "input": case["input"],
            "expected": case["expected"],
            "tags": case["tags"],
            "case": case,
            "prompt": case["input"]["question"],
            "model": "sample-model",
            "response": "正确答案",
            "latency_ms": 12.3,
            "input_tokens": 5,
            "output_tokens": 2,
            "checks": checks,
            "passed": all(check["passed"] for check in checks),
        })

    config = {
        "cases_path": tmp_path / "cases.jsonl",
        "templates_path": tmp_path / "templates",
        "storage_path": tmp_path / "results",
        "failure_workbench_path": tmp_path / "failure-workbench",
        "conversation_scenarios_path": tmp_path / "scenarios",
        "provider": {
            "type": "openai-compatible",
            "base_url": "http://127.0.0.1:9/v1",
            "model": "unreachable-model",
        },
    }
    config["cases_path"].write_text("", encoding="utf-8")
    for directory in (config["templates_path"], config["conversation_scenarios_path"]):
        directory.mkdir()
    (config["storage_path"]).mkdir()
    evaluation = {"id": evaluation_id, "variants": [{"name": variant_name, "rows": rows}]}
    (config["storage_path"] / f"{evaluation_id}.json").write_text(
        json.dumps(evaluation, ensure_ascii=False), encoding="utf-8"
    )
    bucket_store = ErrorBucketStore(config["storage_path"])
    for case, category in zip(cases, categories):
        bucket_store.assign(evaluation_id, case["id"], variant_name, category)

    runner = EvaluationRunner(config, [], config["storage_path"])
    app = ThreadingHTTPServer(("127.0.0.1", 0), create_handler(config, runner))
    thread = Thread(target=app.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{app.server_port}"

    def post_json(path, payload):
        request = Request(
            base_url + path,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(request, timeout=10) as response:
            return response.status, json.loads(response.read())

    def get_json(path):
        with urlopen(base_url + path, timeout=10) as response:
            return response.status, json.loads(response.read())

    request = {
        "evaluation_id": evaluation_id,
        "variant_name": variant_name,
        "filters": {
            "labels": ["support"],
            "failure_categories": ["缺少细节", "格式错误"],
            "min_score": 0.2,
            "max_score": 0.6,
        },
        "count": 2,
        "stratify_by": "failure_category",
    }

    try:
        preview_status, preview = post_json("/api/dataset-sampling/preview", request)
        assert preview_status == 200
        assert preview["candidate_count"] == 5
        assert preview["eligible_count"] == 3
        assert preview["sampled_count"] == 2
        assert {case["sampling_source"]["failure_category"] for case in preview["cases"]} == {
            "缺少细节", "格式错误",
        }

        label_status, label_preview = post_json(
            "/api/dataset-sampling/preview",
            request | {
                "filters": {},
                "count": 3,
                "stratify_by": "labels",
            },
        )
        assert label_status == 200
        assert label_preview["sampled_count"] == 3
        assert sum(stratum["sampled_count"] for stratum in label_preview["strata"]) == 3
        assert sum(stratum["eligible_count"] for stratum in label_preview["strata"]) == 5
        assert {stratum["value"] for stratum in label_preview["strata"]} == {
            "billing", "priority", "support",
        }

        save_status, saved = post_json(
            "/api/dataset-sampling/datasets",
            request | {
                "name": "人工复核样本",
                "sampled_cases": preview["cases"],
            },
        )
        assert save_status == 201
        assert saved["dataset_id"] == saved["id"]
        assert saved["case_count"] == 2

        dataset_status, dataset = get_json(
            f"/api/failure-workbench/datasets/{saved['dataset_id']}"
        )
        assert dataset_status == 200
        assert dataset["id"] == saved["dataset_id"]
        stored_dataset = load_dataset(config["failure_workbench_path"], saved["dataset_id"])
        loaded_cases = load_cases(dataset_path(config["failure_workbench_path"], saved["dataset_id"]))
        assert dataset["cases"] == stored_dataset["cases"] == loaded_cases
        assert {case["tags"][0] for case in loaded_cases} == {"support"}
        assert all(case["sampling_source"]["evaluation_id"] == evaluation_id for case in loaded_cases)
        assert all(case["sampling_source"]["variant"] == variant_name for case in loaded_cases)
        assert [case["id"] for case in loaded_cases] == [case["id"] for case in preview["cases"]]

        evaluation_status, next_evaluation = post_json("/api/evaluations", {
            "dataset_id": saved["dataset_id"],
            "dataset_source": "failure_workbench",
            "variants": [{"name": "回归评测", "template": "{{input.question}}"}],
        })
        assert evaluation_status == 201
        assert next_evaluation["dataset_id"] == saved["dataset_id"]
        assert next_evaluation["case_count"] == saved["case_count"]
        next_rows = next_evaluation["variants"][0]["rows"]
        assert {row["case_id"] for row in next_rows} == {case["id"] for case in loaded_cases}
        assert all(row["case"]["sampling_source"]["evaluation_id"] == evaluation_id for row in next_rows)
    finally:
        app.shutdown()
        app.server_close()
        thread.join(timeout=2)
