"""Exercise judge calibration with a saved, real evaluation result."""

import argparse
import csv
import io
import json
from http.server import ThreadingHTTPServer
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from prompt_arena.runner import EvaluationRunner
from prompt_arena.server import create_handler


EXPECTED_EVALUATION_ID = "2ad4524c-419c-4452-9881-23ee7de80673"
EXPECTED_MODEL = "gpt-6.2-sol"
EXPECTED_CASE_IDS = ("invoice-2041", "invoice-4307")
HUMAN_REVIEW_NOTES = (
    "人工复核：模型回答可解析为有效 JSON。",
    "人工复核：发票编号与参考答案一致。",
    "人工复核：供应商名称与参考答案一致。",
    "人工复核：发票日期与参考答案一致。",
    "人工复核：到期日期与参考答案一致。",
    "人工复核：应付总额与参考答案一致。",
)
EXPECTED_VARIANT = "Extract Careful"
EXPECTED_CHECK_COUNT = len(HUMAN_REVIEW_NOTES)


def request_json(url: str, payload: dict | None = None) -> tuple[object, int]:
    request = None
    if payload is not None:
        request = Request(
            url,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
    with urlopen(request or url) as response:
        return json.loads(response.read()), response.status


def load_repository_cases() -> dict[str, dict]:
    cases_path = ROOT / "examples/cases/extraction.jsonl"
    cases = [
        json.loads(line)
        for line in cases_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    return {case["id"]: case for case in cases}


def validate_live_evaluation(evaluation: dict) -> list[dict]:
    if evaluation.get("id") != EXPECTED_EVALUATION_ID:
        raise AssertionError("实时评测编号与本次烟测配置不符")
    if evaluation.get("provider") != "openai-compatible" or evaluation.get("model") != EXPECTED_MODEL:
        raise AssertionError("评测来源或模型与已记录的真实运行不符")

    variants = evaluation.get("variants")
    if not isinstance(variants, list) or len(variants) != 1:
        raise AssertionError("本次评测应只包含一个提示词版本")
    if variants[0].get("name") != EXPECTED_VARIANT:
        raise AssertionError("提示词版本与本次烟测配置不符")
    rows = variants[0].get("rows")
    if not isinstance(rows, list) or tuple(row.get("case_id") for row in rows) != EXPECTED_CASE_IDS:
        raise AssertionError("真实评测样本与烟测配置不符")

    repository_cases = load_repository_cases()
    for row in rows:
        case_id = row["case_id"]
        source_case = repository_cases.get(case_id)
        if source_case is None or row.get("input") != source_case.get("input"):
            raise AssertionError(f"{case_id} 的评测输入与仓库样本不符")
        if row.get("expected") != source_case.get("expected"):
            raise AssertionError(f"{case_id} 的参考答案与仓库样本不符")
        if row.get("provider_error") or row.get("error"):
            raise AssertionError(f"{case_id} 的真实模型调用含错误")
        checks = row.get("checks")
        if (row.get("passed") is not True or not isinstance(checks, list)
                or len(checks) != EXPECTED_CHECK_COUNT):
            raise AssertionError(f"{case_id} 未通过全部自动检查")
        if any(check.get("passed") is not True for check in checks):
            raise AssertionError(f"{case_id} 存在未通过的自动检查")
        response = json.loads(row["response"])
        if response != source_case["expected"]:
            raise AssertionError(f"{case_id} 的模型回答未逐字段匹配参考答案")
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("evaluation_json", type=Path, help="已保存的真实评测 JSON 文件")
    parser.add_argument(
        "--csv-output",
        type=Path,
        default=ROOT / "docs/judge-calibration-live-smoke.csv",
        help="复核后保留的 CSV 路径",
    )
    args = parser.parse_args()

    source_evaluation = json.loads(args.evaluation_json.read_text(encoding="utf-8"))
    source_rows = validate_live_evaluation(source_evaluation)
    evaluation_id = source_evaluation["id"]

    with TemporaryDirectory(prefix="judge-calibration-live-smoke-") as temp_dir:
        storage = Path(temp_dir) / "results"
        storage.mkdir()
        shutil.copyfile(args.evaluation_json, storage / f"{evaluation_id}.json")
        config = {
            "provider": {
                "type": "openai-compatible",
                "base_url": "http://127.0.0.1:1/v1",
                "model": "unused",
            },
            "storage_path": storage,
            "conversation_scenarios_path": Path(temp_dir) / "scenarios",
            "templates_path": Path(temp_dir) / "templates",
            "failure_workbench_path": Path(temp_dir) / "failure-workbench",
        }
        runner = EvaluationRunner(config, [], storage)
        server = ThreadingHTTPServer(("127.0.0.1", 0), create_handler(config, runner))
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base_url = f"http://127.0.0.1:{server.server_port}"
        evaluation_url = f"{base_url}/api/judge-calibration/evaluations/{evaluation_id}"
        try:
            evaluations, _ = request_json(f"{base_url}/api/judge-calibration/evaluations")
            assert [item["id"] for item in evaluations["evaluations"]] == [evaluation_id]

            for source_row in source_rows:
                for check_index, note in enumerate(HUMAN_REVIEW_NOTES):
                    saved, status = request_json(evaluation_url, {
                        "variant_name": EXPECTED_VARIANT,
                        "case_id": source_row["case_id"],
                        "check_index": check_index,
                        "human_passed": True,
                        "notes": note,
                    })
                    assert status == 200
                    assert saved["human_passed"] is True
                    assert saved["check_index"] == check_index

            calibration, _ = request_json(evaluation_url)
            assert calibration["reviewed_count"] == len(source_rows) * EXPECTED_CHECK_COUNT
            assert calibration["agreement_count"] == calibration["reviewed_count"]
            assert calibration["disagreement_count"] == 0
            assert calibration["agreement_rate"] == 1.0
            assert all(item["agreed"] is True for item in calibration["rows"])

            disagreements, _ = request_json(evaluation_url + "?filter=disagreements")
            assert disagreements["disagreement_count"] == 0
            assert disagreements["rows"] == []

            with urlopen(f"{evaluation_url}/export.csv") as response:
                assert response.status == 200 and response.headers.get_content_type() == "text/csv"
                csv_bytes = response.read()
                csv_text = csv_bytes.decode("utf-8-sig")
            rows = list(csv.DictReader(io.StringIO(csv_text, newline="")))
            assert len(rows) == len(source_rows) * EXPECTED_CHECK_COUNT
            row_index = 0
            for source_row in source_rows:
                for check_index, note in enumerate(HUMAN_REVIEW_NOTES):
                    exported = rows[row_index]
                    criterion = source_row["case"]["checks"][check_index]
                    assert exported["提示词版本"] == EXPECTED_VARIANT
                    assert exported["样本编号"] == source_row["case_id"]
                    assert exported["评分标准"] == json.dumps(
                        criterion, ensure_ascii=False, sort_keys=True,
                    )
                    assert exported["输入"] == json.dumps(source_row["input"], ensure_ascii=False)
                    assert exported["参考答案"] == json.dumps(source_row["expected"], ensure_ascii=False)
                    assert exported["模型回答"] == source_row["response"]
                    assert exported["自动判断"] == "通过"
                    assert exported["人工判断"] == "通过"
                    assert exported["是否一致"] == "一致"
                    assert exported["人工备注"] == note
                    assert exported["更新时间"]
                    row_index += 1

            output_path = args.csv_output.resolve()
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_text(
                csv_text.replace("\r\n", "\n"), encoding="utf-8-sig", newline="",
            )
            print(json.dumps({
                "evaluation_id": evaluation_id,
                "model": EXPECTED_MODEL,
                "sample_ids": list(EXPECTED_CASE_IDS),
                "summary": {
                    "reviewed_count": calibration["reviewed_count"],
                    "agreement_count": calibration["agreement_count"],
                    "disagreement_count": calibration["disagreement_count"],
                    "agreement_rate": calibration["agreement_rate"],
                },
                "disagreements": disagreements["rows"],
                "csv_rows_verified": len(rows),
                "csv_output": str(output_path),
                "result": "PASS",
            }, ensure_ascii=False, indent=2))
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


if __name__ == "__main__":
    main()
