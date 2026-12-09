import json
import os
from pathlib import Path
import subprocess
import sys


def test_value_map_cli_uses_saved_usage_filters_unknown_cost_and_exports_csv(tmp_path):
    storage = tmp_path / "results"
    storage.mkdir()
    evaluation = {
        "id": "a1b2-c3d4",
        "model": "已定价模型",
        "variants": [
            {
                "name": "已定价配置",
                "model": "已定价模型",
                "rows": [{
                    "case_id": "发票字段",
                    "passed": True,
                    "latency_ms": 120,
                    "input_tokens": 1_000,
                    "output_tokens": 2_000,
                }],
            },
            {
                "name": "未定价配置",
                "model": "未定价模型",
                "rows": [{
                    "case_id": "发票字段",
                    "passed": True,
                    "latency_ms": 100,
                    "input_tokens": 1_000,
                    "output_tokens": 2_000,
                }],
            },
        ],
    }
    (storage / "a1b2-c3d4.json").write_text(json.dumps(evaluation), encoding="utf-8")
    config = tmp_path / "prompt-arena.yaml"
    config.write_text("storage_dir: results\n", encoding="utf-8")
    prices = tmp_path / "prices.json"
    prices.write_text(json.dumps({
        "已定价模型": {
            "input_price_per_million": 2,
            "output_price_per_million": 10,
        },
    }, ensure_ascii=False), encoding="utf-8")
    export_path = tmp_path / "candidates.csv"

    project_root = Path(__file__).resolve().parents[1]
    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(project_root / "src")
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "prompt_eval_arena",
            "value-map",
            "--config",
            str(config),
            "--evaluation-id",
            "a1b2-c3d4",
            "--prices",
            str(prices),
            "--min-score",
            "1",
            "--max-latency-ms",
            "150",
            "--max-cost",
            "0.03",
            "--export",
            str(export_path),
        ],
        cwd=tmp_path,
        env=environment,
        capture_output=True,
        text=True,
        check=True,
    )

    output = json.loads(result.stdout)
    [candidate] = output["candidates"]
    assert candidate["model"] == "已定价模型"
    assert candidate["successful_count"] == 1
    assert candidate["average_score"] == 1
    assert candidate["avg_latency_ms"] == 120
    assert candidate["total_input_tokens"] == 1_000
    assert candidate["total_output_tokens"] == 2_000
    assert candidate["estimated_cost_usd"] == 0.022
    assert "未定价模型" not in result.stdout

    csv_text = export_path.read_text(encoding="utf-8-sig")
    assert "已定价模型" in csv_text
    assert "费用估算口径" in csv_text
    assert "未定价模型" not in csv_text


def test_value_map_cli_excludes_failures_by_default_and_includes_them_on_request(tmp_path):
    storage = tmp_path / "results"
    storage.mkdir()
    evaluation = {
        "id": "face-cafe",
        "variants": [
            {
                "name": "正常配置",
                "model": "正常模型",
                "rows": [{"case_id": "成功题", "passed": True, "latency_ms": 100}],
            },
            {
                "name": "含失败配置",
                "model": "候选模型",
                "rows": [
                    {"case_id": "成功题", "passed": True, "latency_ms": 100},
                    {"case_id": "低耗时未通过题", "passed": False, "latency_ms": 10},
                    {"case_id": "报错题", "passed": False, "latency_ms": None, "error": "provider error"},
                ],
            },
        ],
    }
    (storage / "face-cafe.json").write_text(json.dumps(evaluation), encoding="utf-8")
    config = tmp_path / "prompt-arena.yaml"
    config.write_text("storage_dir: results\n", encoding="utf-8")
    project_root = Path(__file__).resolve().parents[1]
    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(project_root / "src")
    command = [
        sys.executable, "-m", "prompt_eval_arena", "value-map",
        "--config", str(config), "--evaluation-id", "face-cafe",
    ]

    default_result = subprocess.run(
        command, cwd=tmp_path, env=environment, capture_output=True, text=True, check=True,
    )
    default_output = json.loads(default_result.stdout)
    assert default_output["exclude_failures"] is True
    assert [candidate["variant"] for candidate in default_output["candidates"]] == ["正常配置"]

    included_result = subprocess.run(
        command + ["--include-failures"],
        cwd=tmp_path, env=environment, capture_output=True, text=True, check=True,
    )
    included_output = json.loads(included_result.stdout)
    assert included_output["exclude_failures"] is False
    assert [candidate["variant"] for candidate in included_output["candidates"]] == ["正常配置", "含失败配置"]
    failed_candidate = included_output["candidates"][1]
    assert failed_candidate["failure_count"] == 2
    assert failed_candidate["average_score"] == 1 / 3
    assert failed_candidate["avg_latency_ms"] == 55

    help_result = subprocess.run(
        [sys.executable, "-m", "prompt_eval_arena", "value-map", "--help"],
        cwd=tmp_path, env=environment, capture_output=True, text=True, check=True,
    )
    assert "--include-failures" in help_result.stdout
    assert "--exclude-failures" not in help_result.stdout
