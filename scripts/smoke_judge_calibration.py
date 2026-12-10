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
from urllib.parse import quote
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from prompt_arena.runner import EvaluationRunner
from prompt_arena.server import create_handler
from prompt_eval_arena.judge_calibration import build_report


EXPECTED_EVALUATION_ID = "2ad4524c-419c-4452-9881-23ee7de80673"
EXPECTED_MODEL = "gpt-6.2-sol"
EXPECTED_CASE_IDS = ("invoice-2041", "invoice-4307")
HUMAN_REVIEWS = {
    case_id: (
        True,
        "人工逐字段核对输入与参考答案：编号、供应商、日期和应付金额均正确。",
    )
    for case_id in EXPECTED_CASE_IDS
}


def request_json(url: str, payload: dict | None = None) -> tuple[object, int]:
    request = None
    if payload is not None:
        request = Request(
            url,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="PUT",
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
        if row.get("passed") is not True or not isinstance(checks, list) or not checks:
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
            assert [item["id"] for item in evaluations] == [evaluation_id]

            for case_id, (human_pass, note) in HUMAN_REVIEWS.items():
                saved, status = request_json(
                    f"{evaluation_url}/reviews/0/{quote(case_id, safe='')}",
                    {"human_pass": human_pass, "note": note},
                )
                assert status == 200 and saved["human_pass"] is human_pass

            detail, _ = request_json(evaluation_url)
            report = build_report(detail["evaluation"], detail["reviews"])
            assert report["summary"] == {
                "annotated": 2,
                "comparable": 2,
                "agreed": 2,
                "disagreement": 0,
                "agreement_rate": 1.0,
            }
            assert all(item["agreed"] is True for item in report["reviews"])
            assert [item["case_id"] for item in report["reviews"]] == list(EXPECTED_CASE_IDS)
            disagreements = [item for item in report["reviews"] if item["agreed"] is False]
            assert disagreements == []

            with urlopen(f"{evaluation_url}/export.csv") as response:
                assert response.status == 200 and response.headers.get_content_type() == "text/csv"
                csv_bytes = response.read()
                csv_text = csv_bytes.decode("utf-8-sig")
            rows = list(csv.DictReader(io.StringIO(csv_text, newline="")))
            assert [row["样本编号"] for row in rows] == list(EXPECTED_CASE_IDS)
            csv_by_case = {row["样本编号"]: row for row in rows}
            for source_row in source_rows:
                case_id = source_row["case_id"]
                exported = csv_by_case[case_id]
                assert exported["评测编号"] == evaluation_id
                assert exported["模型"] == EXPECTED_MODEL
                assert exported["样本输入"] == json.dumps(source_row["input"], ensure_ascii=False)
                assert exported["参考答案"] == json.dumps(source_row["expected"], ensure_ascii=False)
                assert exported["模型回答"] == source_row["response"]
                assert exported["自动判断"] == "通过"
                assert exported["人工判断"] == "通过"
                assert exported["是否一致"] == "一致"
                assert exported["备注"] == HUMAN_REVIEWS[case_id][1]

            output_path = args.csv_output.resolve()
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_text(
                csv_text.replace("\r\n", "\n"), encoding="utf-8-sig", newline="",
            )
            print(json.dumps({
                "evaluation_id": evaluation_id,
                "model": EXPECTED_MODEL,
                "sample_ids": list(EXPECTED_CASE_IDS),
                "summary": report["summary"],
                "disagreements": disagreements,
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
