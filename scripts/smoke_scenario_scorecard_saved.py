"""通过正式 CLI/API 入口读取固定脱敏评分样例。"""

import json
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from urllib.error import URLError
from urllib.parse import quote
from urllib.request import urlopen


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests/fixtures/scenario_scorecard_evaluation.json"
EVALUATION_ID = "77777777-7777-4777-8777-777777777777"
VARIANT_NAME = "脱敏离线样例"


def free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def read_scorecard(url: str, process: subprocess.Popen) -> dict:
    deadline = time.monotonic() + 10
    last_error = None
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"正式服务入口提前退出，返回码：{process.returncode}")
        try:
            with urlopen(url, timeout=2) as response:
                if response.status != 200:
                    raise RuntimeError(f"评分卡 API 返回 HTTP {response.status}")
                return json.load(response)
        except URLError as error:
            last_error = error
            time.sleep(0.1)
    raise RuntimeError(f"等待评分卡 API 超时：{last_error}")


def main() -> None:
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert fixture["id"] == EVALUATION_ID
    assert all("synthetic" in row["case_id"] for row in fixture["variants"][0]["rows"])

    with tempfile.TemporaryDirectory(prefix="scenario-scorecard-api-") as temporary:
        root = Path(temporary)
        cases_path = root / "cases.jsonl"
        cases_path.write_text("", encoding="utf-8")
        storage_path = root / "results"
        storage_path.mkdir()
        shutil.copyfile(FIXTURE, storage_path / f"{EVALUATION_ID}.json")
        port = free_port()
        config_path = root / "prompt-arena.json"
        config_path.write_text(json.dumps({
            "cases": str(cases_path),
            "storage_dir": str(storage_path),
            "provider": {"type": "openai-compatible", "model": "offline-fixture"},
            "server": {"host": "127.0.0.1", "port": port},
        }), encoding="utf-8")

        with (root / "server.log").open("w", encoding="utf-8") as log:
            process = subprocess.Popen(
                [sys.executable, "-m", "prompt_arena.cli", "serve", "--config", str(config_path)],
                cwd=ROOT,
                stdout=log,
                stderr=subprocess.STDOUT,
            )
            try:
                endpoint = (
                    f"http://127.0.0.1:{port}/api/experiment-scorecards/evaluations/"
                    f"{EVALUATION_ID}?variant_name={quote(VARIANT_NAME)}"
                )
                scorecard = read_scorecard(endpoint, process)
            finally:
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=3)

    assert scorecard["evaluation_id"] == EVALUATION_ID
    assert scorecard["variant_name"] == VARIANT_NAME
    assert scorecard["overall"]["sample_count"] == 5
    assert scorecard["overall"]["valid_score_count"] == 4
    assert scorecard["overall"]["missing_score_count"] == 1
    assert {dimension["name"] for dimension in scorecard["dimensions"]} == {
        "意图路由", "摘要质量", "安全合规", "风险识别", "未分类", "结构化输出",
    }

    samples = {sample["case_id"]: sample for sample in scorecard["samples"]}
    assert samples["synthetic-safety-review"]["tags"] == ["安全合规", "风险识别"]
    assert samples["synthetic-unclassified"]["tags"] == ["未分类"]
    missing_score = samples["synthetic-missing-score"]
    assert missing_score["has_valid_score"] is False
    assert missing_score["score"] == 0.0

    print("已通过正式 CLI/API 入口读取脱敏离线样例：多场景、多标签、未分类及缺失评分。")


if __name__ == "__main__":
    main()
