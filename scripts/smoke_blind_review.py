"""在真实本地网页中完成盲评、刷新续评、揭晓和导出检查。"""

import argparse
import csv
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from urllib.error import URLError
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PAIRS = ROOT / "examples" / "blind_review" / "pairs.json"


class ChineseArgumentParser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        kwargs["add_help"] = False
        super().__init__(*args, **kwargs)
        self.add_argument("-h", "--help", action="help", help="显示此帮助信息并退出")


def free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def read_pairs(path: Path) -> tuple[str, list[dict[str, str]]]:
    value = json.loads(path.read_text(encoding="utf-8"))
    title = "中文盲评体验"
    if isinstance(value, dict):
        title = value.get("title", title)
        value = value.get("pairs")
    if not isinstance(value, list) or len(value) < 3:
        raise ValueError("烟测答案对文件需要至少包含三组问题与答案，才能同时验证胜负和平局")
    required = ("question", "answer_a", "model_a", "answer_b", "model_b")
    for index, pair in enumerate(value, 1):
        if not isinstance(pair, dict) or any(not isinstance(pair.get(key), str) or not pair[key].strip() for key in required):
            raise ValueError(f"第 {index} 组答案对缺少必填文本字段")
    if len({pair["question"] for pair in value}) != len(value):
        raise ValueError("答案对中的问题必须各不相同")
    return title, value


def wait_for_server(url: str, process: subprocess.Popen[bytes], log_file: Path, timeout: float) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            detail = log_file.read_text(encoding="utf-8", errors="replace")
            raise RuntimeError(f"本地网页进程提前退出：\n{detail}")
        try:
            with urlopen(url, timeout=1):
                return
        except (OSError, URLError):
            time.sleep(0.2)
    raise TimeoutError(f"等待本地网页启动超时：{url}")


def response_json(response) -> dict:
    if not response.ok:
        raise AssertionError(f"HTTP {response.status}: {response.text()}")
    return response.json()


def revealed_models(question: dict) -> tuple[str, str]:
    left = question.get("left", {})
    right = question.get("right", {})
    left_model = question.get("left_model", left.get("model", left.get("name")))
    right_model = question.get("right_model", right.get("model", right.get("name")))
    if not left_model or not right_model:
        raise AssertionError(f"揭晓后的逐题结果没有左右模型身份：{question}")
    return left_model, right_model


def main() -> None:
    parser = ChineseArgumentParser(
        description="启动本地 Prompt Arena，在浏览器中导入答案对、盲评、刷新续评、揭晓并核对 CSV 和静态 HTML。"
    )
    parser.add_argument("--pairs", type=Path, default=DEFAULT_PAIRS, help="答案对 JSON 文件（默认：examples/blind_review/pairs.json）")
    parser.add_argument("--output", type=Path, default=ROOT / ".prompt-arena" / "blind-review-smoke", help="临时配置、日志和导出文件目录（必须位于仓库内）")
    parser.add_argument("--timeout", type=int, default=30, help="等待本地网页启动的秒数")
    args = parser.parse_args()

    try:
        from playwright.sync_api import expect, sync_playwright
    except ModuleNotFoundError as error:
        parser.error("缺少 Playwright，请先运行：uv run --with playwright python -m playwright install chromium")

    pairs_path = args.pairs.resolve() if args.pairs.is_absolute() else (ROOT / args.pairs).resolve()
    output = args.output.resolve() if args.output.is_absolute() else (ROOT / args.output).resolve()
    if ROOT not in pairs_path.parents:
        parser.error("答案对文件必须位于仓库目录内")
    if ROOT not in output.parents:
        parser.error("烟测输出目录必须位于仓库目录内")
    output.mkdir(parents=True, exist_ok=True)
    title, pairs = read_pairs(pairs_path)
    port = free_port()
    base_url = f"http://127.0.0.1:{port}"
    temp_dir = Path(tempfile.mkdtemp(prefix="run-", dir=output))
    results_dir = temp_dir / "results"
    results_dir.mkdir()
    evaluation_id = str(uuid.uuid4())
    saved_evaluation = {
        "id": evaluation_id,
        "created_at": "2026-12-06T00:00:00+00:00",
        "case_count": 1,
        "model": "无密钥评测示例",
        "leaderboard": [],
        "variants": [
            {"name": "评测候选甲", "rows": [{"case_id": "smoke-question", "input": {"问题": "如何节水？"}, "response": "修复漏水并缩短淋浴。"}]},
            {"name": "评测候选乙", "rows": [{"case_id": "smoke-question", "input": {"问题": "如何节水？"}, "response": "使用节水龙头并收集雨水。"}]},
        ],
    }
    (results_dir / f"{evaluation_id}.json").write_text(json.dumps(saved_evaluation, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    config_path = temp_dir / "prompt-arena.json"
    config_path.write_text(json.dumps({
        "cases": str(ROOT / "examples" / "cases" / "extraction.jsonl"),
        "templates_dir": str(ROOT / "examples" / "templates"),
        "storage_dir": str(results_dir),
        "failure_workbench_dir": str(temp_dir / "failure-workbench"),
        "provider": {"type": "ollama", "model": "smoke-only"},
        "server": {"host": "127.0.0.1", "port": port},
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    log_path = temp_dir / "server.log"
    environment = os.environ.copy()
    existing_pythonpath = environment.get("PYTHONPATH")
    environment["PYTHONPATH"] = str(ROOT / "src") + (os.pathsep + existing_pythonpath if existing_pythonpath else "")
    with log_path.open("wb") as log_file:
        server = subprocess.Popen(
            [sys.executable, "-m", "prompt_arena.cli", "serve", "--config", str(config_path)],
            cwd=ROOT,
            env=environment,
            stdout=log_file,
            stderr=subprocess.STDOUT,
        )
        try:
            wait_for_server(base_url + "/", server, log_path, args.timeout)
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                page = browser.new_page(accept_downloads=True)
                page_errors: list[str] = []
                page.on("pageerror", lambda error: page_errors.append(str(error)))
                page.goto(base_url + "/blind-review", wait_until="networkidle")
                expect(page.locator("#create-review")).to_be_visible()
                expect(page.locator("#pair-list")).to_be_visible()

                # 从浏览器文件导入入口载入随仓库提供的完整答案对，再通过页面创建会话。
                page.locator("#pair-import").set_input_files(str(pairs_path))
                expect(page.locator("[data-pair-editor]")).to_have_count(len(pairs))
                expect(page.locator("#review-title")).to_have_value(title)
                with page.expect_response(lambda response: response.request.method == "POST"
                                          and response.url.endswith("/api/blind-review/sessions")) as created_response:
                    page.locator("#create-review").click()
                created = response_json(created_response.value)
                session_id = created["id"]
                expect(page.locator("#blind-review")).to_be_visible()
                questions = response_json(page.request.get(base_url + f"/api/blind-review/sessions/{session_id}"))["questions"]
                assert len(questions) == len(pairs), "导入后的题目数量不匹配"
                hidden = json.dumps(created, ensure_ascii=False)
                hidden += json.dumps(response_json(page.request.get(base_url + f"/api/blind-review/sessions/{session_id}")), ensure_ascii=False)
                for pair in pairs:
                    assert pair["model_a"] not in hidden and pair["model_b"] not in hidden, "评审阶段 API 泄露了模型身份"

                # 前面的题目投给答案 A，最后一题平局，用来核对胜场、平局和左右映射。
                decisions: dict[str, tuple[str, str, str]] = {}
                first_question = questions[0]
                first_id = first_question["id"]
                for index, question in enumerate(questions):
                    question_id = question["id"]
                    pair = pairs[index]
                    block = page.locator(f'[data-question-id="{question_id}"]')
                    expect(block).to_be_visible()
                    left_answer = question["left"]["answer"]
                    right_answer = question["right"]["answer"]
                    assert left_answer in block.inner_text() and right_answer in block.inner_text(), "页面显示的答案与本次会话不一致"
                    if index == len(questions) - 1:
                        choice = "tie"
                        button = block.locator('[data-vote="tie"]')
                        expected_model = "平局"
                    else:
                        choice = "left" if left_answer == pair["answer_a"] else "right"
                        button = block.locator(f'[data-vote="{choice}"]')
                        expected_model = pair["model_a"]
                    comment = f"烟测评语：{pair['question']}"
                    block.locator("[data-comment]").fill(comment)
                    button.click()
                    decisions[question_id] = (choice, expected_model, comment)
                    if index == 0:
                        expect(page.locator("[data-progress]")).to_contain_text("1")
                        page.reload(wait_until="networkidle")
                        resumed = response_json(page.request.get(base_url + f"/api/blind-review/sessions/{session_id}"))
                        assert resumed["progress"]["voted"] == 1, "刷新后首题投票没有保存"
                        block = page.locator(f'[data-question-id="{first_id}"]')
                        expect(block.locator("[data-comment]")).to_have_value(comment)
                        expect(block.locator(f'[data-vote="{choice}"]')).to_have_attribute("aria-pressed", "true")

                saved = response_json(page.request.get(base_url + f"/api/blind-review/sessions/{session_id}"))
                assert saved["progress"]["voted"] == len(pairs), "完成评审后的进度不正确"
                page.locator("#reveal-review").click()
                expect(page.locator("#review-results")).to_be_visible()
                revealed = response_json(page.request.get(base_url + f"/api/blind-review/sessions/{session_id}"))
                assert revealed["revealed"] is True
                by_id = {question["id"]: question for question in revealed["questions"]}
                tally: dict[str, dict[str, int]] = {}
                for pair in pairs:
                    tally.setdefault(pair["model_a"], {"wins": 0, "ties": 0, "losses": 0})
                    tally.setdefault(pair["model_b"], {"wins": 0, "ties": 0, "losses": 0})
                for question_id, (choice, expected_model, comment) in decisions.items():
                    question = by_id[question_id]
                    left_model, right_model = revealed_models(question)
                    assert question.get("comment") == comment, "逐题评语未在揭晓结果中保留"
                    assert question.get("vote") == choice, "逐题投票未在揭晓结果中保留"
                    if choice == "tie":
                        assert expected_model == "平局"
                        tally[left_model]["ties"] += 1
                        tally[right_model]["ties"] += 1
                    else:
                        winner = left_model if choice == "left" else right_model
                        loser = right_model if choice == "left" else left_model
                        assert winner == expected_model, "随机左右位置映射到了错误的模型"
                        tally[winner]["wins"] += 1
                        tally[loser]["losses"] += 1

                rows = revealed.get("results", revealed.get("leaderboard", []))
                if isinstance(rows, dict):
                    rows = rows.get("models", rows.get("leaderboard", []))
                if isinstance(rows, list):
                    indexed = {row.get("model", row.get("name")): row for row in rows}
                    for model, counts in tally.items():
                        assert model in indexed, f"汇总缺少模型：{model}"
                        for key in ("wins", "ties", "losses"):
                            assert indexed[model].get(key) == counts[key], f"{model} 的 {key} 归属统计错误"

                csv_response = page.request.get(base_url + f"/api/blind-review/sessions/{session_id}/export.csv")
                assert csv_response.ok, f"CSV 导出失败：{csv_response.status} {csv_response.text()}"
                csv_text = csv_response.text()
                csv_path = output / "blind-review.csv"
                csv_path.write_text(csv_text, encoding="utf-8-sig")
                csv_rows = list(csv.DictReader(csv_text.splitlines()))
                assert len(csv_rows) == len(pairs), "CSV 导出的逐题记录数量不正确"
                for pair in pairs:
                    assert pair["model_a"] in csv_text and pair["model_b"] in csv_text
                    assert pair["question"] in csv_text
                for model, counts in tally.items():
                    assert sum(row.get("获胜模型") == model for row in csv_rows) == counts["wins"], f"CSV 中 {model} 的胜场归属错误"
                assert sum(row.get("选择") == "平局" for row in csv_rows) == 1, "CSV 未保留平局投票"

                html_response = page.request.get(base_url + f"/api/blind-review/sessions/{session_id}/report.html")
                assert html_response.ok, f"HTML 导出失败：{html_response.status} {html_response.text()}"
                report_text = html_response.text()
                report_path = output / "blind-review-report.html"
                report_path.write_text(report_text, encoding="utf-8")
                report_page = browser.new_page()
                report_page.goto(report_path.resolve().as_uri(), wait_until="load")
                expect(report_page.locator("html")).to_have_attribute("lang", "zh-CN")
                for pair in pairs:
                    expect(report_page.locator("body")).to_contain_text(pair["question"])
                    expect(report_page.locator("body")).to_contain_text(pair["model_a"])
                    expect(report_page.locator("body")).to_contain_text(pair["model_b"])
                caveat = report_page.locator("body").inner_text()
                assert "小样本" in caveat or "少量" in caveat, "静态报告缺少小样本胜率说明"

                # 同一真实网页还能从本地已保存的评测结果创建匿名会话。
                page.goto(base_url + "/blind-review", wait_until="networkidle")
                page.locator("#review-evaluation").select_option(evaluation_id)
                with page.expect_response(lambda response: response.request.method == "POST"
                                          and response.url.endswith("/api/blind-review/sessions/from-evaluation")) as evaluation_response:
                    page.locator("#create-from-evaluation").click()
                imported_evaluation = response_json(evaluation_response.value)
                assert imported_evaluation["source"]["evaluation_id"] == evaluation_id
                assert len(imported_evaluation["questions"]) == 1
                assert "评测候选甲" not in json.dumps(imported_evaluation, ensure_ascii=False)
                expect(page.locator("#blind-review")).to_be_visible()
                assert not page_errors, page_errors
                summary = {
                    "session_id": session_id,
                    "questions": len(pairs),
                    "refresh_resumed": True,
                    "model_attribution": tally,
                    "csv_rows": len(csv_rows),
                    "standalone_html_opened": True,
                    "saved_evaluation_import": True,
                    "exports": [str(csv_path), str(report_path)],
                }
                (output / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                report_page.close()
                browser.close()
        finally:
            server.terminate()
            try:
                server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait(timeout=5)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
