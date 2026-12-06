"""在真实网页中验证评测结果盲评、跳过、续评、揭晓和 CSV 下载。"""

import argparse
import csv
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from urllib.error import URLError
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
DEMO_PAIRS = ROOT / "examples" / "blind_review" / "pairs.json"


class ChineseArgumentParser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        kwargs["add_help"] = False
        super().__init__(*args, **kwargs)
        self.add_argument("-h", "--help", action="help", help="显示此帮助信息并退出")


def free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def load_demo() -> tuple[str, list[dict[str, str]]]:
    demo = json.loads(DEMO_PAIRS.read_text(encoding="utf-8"))
    pairs = demo["pairs"]
    if not isinstance(pairs, list) or len(pairs) < 3:
        raise ValueError("演示答案集至少需要三组真实回答")
    required = ("question", "answer_a", "model_a", "answer_b", "model_b")
    for index, pair in enumerate(pairs, 1):
        if not isinstance(pair, dict) or any(not isinstance(pair.get(key), str) or not pair[key].strip() for key in required):
            raise ValueError(f"第 {index} 组演示答案缺少必填字段")
    return demo.get("title", "中文盲评演示"), pairs


def build_evaluation(evaluation_id: str, pairs: list[dict[str, str]]) -> dict:
    variants = []
    for answer_key, model_key in (("answer_a", "model_a"), ("answer_b", "model_b")):
        name = pairs[0][model_key]
        variants.append({
            "name": name,
            "rows": [
                {
                    "case_id": f"demo-{index}",
                    "input": pair["question"],
                    "response": pair[answer_key],
                    "tags": [pair.get("question_type", "未分类")],
                }
                for index, pair in enumerate(pairs, 1)
            ],
        })
    return {
        "id": evaluation_id,
        "created_at": "2026-12-06T00:00:00+00:00",
        "model": "离线演示",
        "case_count": len(pairs),
        "leaderboard": [],
        "variants": variants,
    }


def wait_for_server(url: str, process: subprocess.Popen, log_path: Path, timeout: int) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"本地应用提前退出\n{log_path.read_text(encoding='utf-8', errors='replace')}")
        try:
            with urlopen(url, timeout=1):
                return
        except (OSError, URLError):
            time.sleep(0.2)
    raise TimeoutError(f"等待本地应用启动超时：{url}")


def response_json(response) -> dict:
    if not response.ok:
        raise AssertionError(f"HTTP {response.status}：{response.text()}")
    return response.json()


def revealed_models(question: dict) -> tuple[str, str]:
    left = question.get("left_model")
    right = question.get("right_model")
    if not left or not right:
        raise AssertionError(f"揭晓后的问题记录缺少模型归属：{question}")
    return left, right


def main() -> None:
    parser = ChineseArgumentParser(description="启动真实网页，从首页进入答案盲评并检查投票、刷新续评、揭晓和 CSV 下载。")
    parser.add_argument("--timeout", type=int, default=30, help="等待本地网页启动的秒数")
    args = parser.parse_args()
    try:
        from playwright.sync_api import expect, sync_playwright
    except ModuleNotFoundError:
        parser.error("缺少 Playwright，请运行 uv run --with playwright python -m playwright install chromium")

    _, pairs = load_demo()
    evaluation_id = str(uuid.uuid4())
    eval_pairs = list(pairs)
    if len(eval_pairs) < 4:
        eval_pairs.append({
            "question": "请用两句话说明整理书桌的好处。",
            "question_type": "生活建议",
            "answer_a": "整理书桌能更快找到需要的物品。桌面清爽也更容易专心。",
            "model_a": pairs[0]["model_a"],
            "answer_b": "先把桌面物品分区，再把暂时不用的东西收进抽屉。这样能减少寻找物品的时间，也能让工作更专注。",
            "model_b": pairs[0]["model_b"],
        })

    temp_root = ROOT / ".prompt-arena"
    temp_root.mkdir(exist_ok=True)
    output = Path(tempfile.mkdtemp(prefix="blind-voting-smoke-", dir=temp_root))
    storage = output / "results"
    storage.mkdir()
    config_path = output / "config.json"
    log_path = output / "server.log"
    port = free_port()
    base_url = f"http://127.0.0.1:{port}"
    (storage / f"{evaluation_id}.json").write_text(
        json.dumps(build_evaluation(evaluation_id, eval_pairs), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    config_path.write_text(json.dumps({
        "cases": str(ROOT / "examples" / "cases" / "extraction.jsonl"),
        "templates_dir": str(ROOT / "examples" / "templates"),
        "storage_dir": str(storage),
        "failure_workbench_dir": str(output / "failure-workbench"),
        "provider": {"type": "ollama", "model": "offline-smoke"},
        "server": {"host": "127.0.0.1", "port": port},
    }, ensure_ascii=False, indent=2), encoding="utf-8")

    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(ROOT / "src") + (os.pathsep + environment["PYTHONPATH"] if environment.get("PYTHONPATH") else "")
    server = subprocess.Popen(
        [sys.executable, "-m", "prompt_arena.cli", "serve", "--config", str(config_path)],
        cwd=ROOT, env=environment, stdout=log_path.open("wb"), stderr=subprocess.STDOUT,
    )
    summary = {}
    try:
        wait_for_server(base_url + "/", server, log_path, args.timeout)
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            context = browser.new_context(accept_downloads=True)
            page = context.new_page()
            page_errors = []
            page.on("pageerror", lambda error: page_errors.append(str(error)))
            page.goto(base_url + "/", wait_until="networkidle")
            page.get_by_role("link", name="答案盲评").click()
            expect(page.locator("#review-evaluation")).to_be_visible()
            page.locator("#review-evaluation").select_option(evaluation_id)
            with page.expect_response(lambda response: response.request.method == "POST" and response.url.endswith("/sessions/from-evaluation")) as created_response:
                page.get_by_role("button", name="从评测创建").click()
            created = response_json(created_response.value)
            session_id = created["id"]
            expect(page.locator("#blind-review")).to_be_visible()
            expect(page.locator("#review-create")).to_be_hidden()

            initial = response_json(page.request.get(base_url + f"/api/blind-review/sessions/{session_id}"))
            hidden_payload = json.dumps(initial, ensure_ascii=False)
            for pair in eval_pairs:
                assert pair["model_a"] not in hidden_payload and pair["model_b"] not in hidden_payload, "盲态 API 返回了模型名称"
            visible = page.locator("body").inner_text()
            labels = page.locator("[aria-label], label, [title]").evaluate_all(
                "elements => elements.map(element => element.getAttribute('aria-label') || element.innerText || element.getAttribute('title')).join(' ')"
            )
            for pair in eval_pairs:
                assert pair["model_a"] not in visible and pair["model_b"] not in visible, "投票页面显示了模型名称"
                assert pair["model_a"] not in labels and pair["model_b"] not in labels, "投票页面的可访问标签泄露模型名称"

            choices = ("left", "right", "tie", "skip")
            decisions = {}
            for index, question in enumerate(initial["questions"]):
                pair = eval_pairs[index]
                card = page.locator(f'[data-question-id="{question["id"]}"]')
                expect(card).to_be_visible()
                assert question["question"] in card.inner_text(), "投票页面的问题与原始案例不对应"
                assert question["left"]["answer"] in card.inner_text() and question["right"]["answer"] in card.inner_text(), "投票页面未显示原始答案"
                choice = choices[index % len(choices)]
                card.locator(f'[data-vote="{choice}"]').click()
                decisions[question["id"]] = choice
                if index == 0:
                    page.reload(wait_until="networkidle")
                    expect(page.locator(f'[data-question-id="{question["id"]}"] [data-vote="{choice}"]')).to_have_attribute("aria-pressed", "true")
                    resumed = response_json(page.request.get(base_url + f"/api/blind-review/sessions/{session_id}"))
                    assert resumed["progress"]["voted"] == 1, "刷新后投票没有保存"

            saved = response_json(page.request.get(base_url + f"/api/blind-review/sessions/{session_id}"))
            assert saved["progress"]["voted"] == len(eval_pairs), "跳过未计入已判断进度"
            assert sum(question["vote"] == "skip" for question in saved["questions"]) == 1, "跳过记录没有保存"
            page.get_by_role("button", name="完成并揭晓模型").click()
            expect(page.locator("#review-results")).to_be_visible()
            revealed = response_json(page.request.get(base_url + f"/api/blind-review/sessions/{session_id}"))
            assert revealed["revealed"] is True
            by_id = {question["id"]: question for question in revealed["questions"]}
            assert len(revealed["type_preferences"]) > 0, "揭晓后没有按问题类型汇总偏好"
            assert sum(row["sample_count"] for row in revealed["results"]) == 2 * (len(eval_pairs) - 1), "跳过记录进入了有效样本数"
            for original, pair in zip(initial["questions"], eval_pairs):
                result = by_id[original["id"]]
                assert result["question"] == original["question"], "揭晓记录的问题与原题不对应"
                assert result["left"]["answer"] == original["left"]["answer"] and result["right"]["answer"] == original["right"]["answer"], "揭晓记录的回答与投票内容不对应"
                assert result["vote"] == decisions[original["id"]]
            skip_question = next(question for question in revealed["questions"] if question["vote"] == "skip")
            skipped_type = next(item for item in revealed["type_preferences"] if item["question_type"] == skip_question["question_type"])
            assert all(row["sample_count"] == 0 and row["wins"] == row["ties"] == row["losses"] == 0 for row in skipped_type["results"]), "跳过的题目影响了按类型统计"

            with page.expect_download() as download_info:
                page.locator("#review-export-csv").click()
            download = download_info.value
            csv_path = output / download.suggested_filename
            download.save_as(str(csv_path))
            csv_text = csv_path.read_text(encoding="utf-8-sig")
            rows = list(csv.DictReader(csv_text.splitlines()))
            assert len(rows) == len(eval_pairs), "CSV 未导出全部题目记录"
            assert sum(row["选择"] == "跳过" for row in rows) == 1, "CSV 未保留跳过记录"
            for pair in eval_pairs:
                assert pair["question"] in csv_text and pair["answer_a"] in csv_text and pair["answer_b"] in csv_text, "CSV 中问题或原始回答缺失"
            assert not page_errors, page_errors
            summary = {
                "source": "演示评测结果",
                "session_id": session_id,
                "questions": len(eval_pairs),
                "choices": list(choices),
                "refresh_resumed": True,
                "blind_names_hidden": True,
                "revealed_records_match_answers": True,
                "skipped_counted_as_sample": False,
                "csv_rows": len(rows),
                "csv_downloaded": True,
            }
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=5)
        shutil.rmtree(output, ignore_errors=True)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
