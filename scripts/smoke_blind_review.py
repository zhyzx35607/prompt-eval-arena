"""在真实本地网页中完成盲评、刷新续评、揭晓和导出检查。"""

import csv
import hashlib
import io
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
sys.path.insert(0, str(ROOT / "src"))

from prompt_arena.cli import ChineseArgumentParser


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
        raise ValueError("烟测答案对文件至少需要三组问题与答案")
    required = ("question", "answer_a", "model_a", "answer_b", "model_b")
    for index, pair in enumerate(value, 1):
        if not isinstance(pair, dict) or any(not isinstance(pair.get(key), str) or not pair[key].strip() for key in required):
            raise ValueError(f"第 {index} 组答案对缺少必填文本字段")
    if len({pair["question"] for pair in value}) != len(value):
        raise ValueError("答案对中的问题必须各不相同")
    return title, value


def read_evaluation(path: Path) -> tuple[dict, list[dict[str, str]]]:
    """从已保存记录读取两个版本，用于真实浏览器验证。"""
    evaluation = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(evaluation, dict):
        raise ValueError("评测结果必须是 JSON 对象")
    evaluation_id = evaluation.get("id")
    try:
        if str(uuid.UUID(evaluation_id)) != evaluation_id:
            raise ValueError
    except (ValueError, TypeError, AttributeError):
        raise ValueError("评测结果缺少有效的评测编号") from None
    variants = evaluation.get("variants")
    if not isinstance(variants, list) or len(variants) != 2:
        raise ValueError("网页烟测要求评测记录中恰好有两个答案版本")

    by_variant = []
    for index, variant in enumerate(variants, 1):
        if not isinstance(variant, dict) or not isinstance(variant.get("name"), str):
            raise ValueError(f"第 {index} 个答案版本缺少名称")
        model = variant.get("model")
        rows = variant.get("rows")
        if not isinstance(rows, list):
            raise ValueError(f"第 {index} 个答案版本缺少逐题结果")
        indexed = {}
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get("case_id"), str):
                continue
            case_id = row["case_id"]
            if case_id in indexed:
                raise ValueError(f"答案版本 {variant['name']} 中的问题编号重复：{case_id}")
            if isinstance(row.get("response"), str) and row["response"].strip() and not row.get("error"):
                identity = model or row.get("model") or variant["name"]
                if not isinstance(identity, str) or not identity.strip():
                    raise ValueError(f"答案版本 {variant['name']} 缺少模型身份")
                indexed[case_id] = (row.get("input"), row["response"], identity)
        by_variant.append(indexed)

    pairs = []
    first, second = by_variant
    for case_id, (question, answer_a, model_a) in first.items():
        other = second.get(case_id)
        if other is None:
            continue
        _, answer_b, model_b = other
        question_text = question if isinstance(question, str) else json.dumps(question, ensure_ascii=False, indent=2)
        pairs.append({
            "question": question_text,
            "answer_a": answer_a,
            "model_a": model_a,
            "answer_b": answer_b,
            "model_b": model_b,
        })
    if not pairs:
        raise ValueError("评测记录中没有两个版本都成功回答的问题")
    return evaluation, pairs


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


def build_evaluation(evaluation_id: str, pairs: list[dict[str, str]]) -> dict:
    """构造包含两份逐题回答的已完成示例评测。"""
    model_a, model_b = pairs[0]["model_a"], pairs[0]["model_b"]
    if any(pair["model_a"] != model_a or pair["model_b"] != model_b for pair in pairs):
        raise ValueError("网页烟测要求所有问题都来自同一对模型")
    variants = []
    for answer_key, model_key in (("answer_a", "model_a"), ("answer_b", "model_b")):
        variants.append({
            "name": pairs[0][model_key],
            "rows": [
                {
                    "case_id": f"smoke-question-{index}",
                    "input": pair["question"],
                    "response": pair[answer_key],
                }
                for index, pair in enumerate(pairs, 1)
            ],
        })
    return {
        "id": evaluation_id,
        "created_at": "2026-12-06T00:00:00+00:00",
        "case_count": len(pairs),
        "model": "无密钥评测示例",
        "leaderboard": [],
        "variants": variants,
    }


def main() -> None:
    parser = ChineseArgumentParser(
        description="启动本地 Prompt Arena，使用已保存的双模型评测或答案对，在浏览器中盲评、刷新续评、揭晓并核对导出结果。"
    )
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--pairs", type=Path, default=DEFAULT_PAIRS, help="答案对 JSON 文件（默认：examples/blind_review/pairs.json）")
    source.add_argument("--evaluation", type=Path, help="已保存的双模型评测 JSON 文件")
    parser.add_argument("--output", type=Path, default=ROOT / ".prompt-arena" / "blind-review-smoke", help="临时配置、日志和导出文件目录（必须位于仓库内）")
    parser.add_argument("--timeout", type=int, default=30, help="等待本地网页启动的秒数")
    args = parser.parse_args()

    try:
        from playwright.sync_api import expect, sync_playwright
    except ModuleNotFoundError:
        parser.error("缺少 Playwright，请先运行：uv run --with playwright python -m playwright install chromium")

    source_path = args.evaluation if args.evaluation is not None else args.pairs
    pairs_path = source_path.resolve() if source_path.is_absolute() else (ROOT / source_path).resolve()
    output = args.output.resolve() if args.output.is_absolute() else (ROOT / args.output).resolve()
    if ROOT not in output.parents:
        parser.error("烟测输出目录必须位于仓库目录内")
    output.mkdir(parents=True, exist_ok=True)
    evaluation = None
    if args.evaluation is not None:
        try:
            evaluation, pairs = read_evaluation(pairs_path)
        except (OSError, json.JSONDecodeError, ValueError) as error:
            parser.error(f"无法读取已保存评测：{error}")
        title = "真实已保存评测盲评"
    else:
        title, pairs = read_pairs(pairs_path)
    # 答案对模式需要留一题未投票来验证提前揭晓；示例过短时补充专用样本。
    if evaluation is None and len(pairs) < 4:
        extra = dict(pairs[0])
        extra["question"] += "（提前揭晓烟测样本）"
        extra["answer_a"] = "这道补充题用于确认未投票答案会在揭晓后标为未评审。"
        extra["answer_b"] = "这道补充题保留空白判断，用于核验统计不会计入未投票题。"
        pairs.append(extra)
    port = free_port()
    base_url = f"http://127.0.0.1:{port}"
    temp_dir = Path(tempfile.mkdtemp(prefix="run-", dir=output))
    results_dir = temp_dir / "results"
    results_dir.mkdir()
    if evaluation is None:
        evaluation_id = str(uuid.uuid4())
        saved_evaluation = build_evaluation(evaluation_id, pairs)
        (results_dir / f"{evaluation_id}.json").write_text(json.dumps(saved_evaluation, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    else:
        evaluation_id = evaluation["id"]
        # 将原始评测记录直接复制到临时网页配置，不改写其评测内容。
        (results_dir / f"{evaluation_id}.json").write_bytes(pairs_path.read_bytes())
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
                page.goto(base_url + "/", wait_until="networkidle")
                page.locator('a[href="/blind-review"]').first.click()
                expect(page).to_have_url(base_url + "/blind-review")
                expect(page.locator("#create-review")).to_be_visible()
                expect(page.locator("#pair-list")).to_be_visible()
                for invalid, message in (("{", "JSON 格式有误"), ("null", "JSON 须为答案对数组"), ("[null]", "每组答案对必须是")):
                    page.locator("#pair-json").fill(invalid)
                    page.locator("#import-json").click()
                    expect(page.locator("#create-error")).to_contain_text(message)
                page.locator("#pair-json").fill("")

                # 先在页面中选择已保存的双版本评测，再创建盲评会话。
                page.locator("#review-evaluation").select_option(evaluation_id)
                with page.expect_response(lambda response: response.request.method == "POST"
                                          and response.url.endswith("/api/blind-review/sessions/from-evaluation")) as created_response:
                    page.locator("#create-from-evaluation").click()
                created = response_json(created_response.value)
                session_id = created["id"]
                assert created["source"] == {"type": "evaluation", "evaluation_id": evaluation_id}
                expect(page.locator("#blind-review")).to_be_visible()
                questions = response_json(page.request.get(base_url + f"/api/blind-review/sessions/{session_id}"))["questions"]
                assert len(questions) == len(pairs), "导入后的题目数量不匹配"
                hidden = json.dumps(created, ensure_ascii=False)
                hidden += json.dumps(response_json(page.request.get(base_url + f"/api/blind-review/sessions/{session_id}")), ensure_ascii=False)
                for pair in pairs:
                    assert pair["model_a"] not in hidden and pair["model_b"] not in hidden, "评审阶段 API 泄露了模型身份"

                # 评审前页面和会话列表都不能暴露模型身份或提供商。
                sessions = response_json(page.request.get(base_url + "/api/blind-review/sessions"))
                visible_page = page.locator("body").inner_text()
                serialized_page = page.content()
                for pair in pairs:
                    for identity in (pair["model_a"], pair["model_b"]):
                        assert identity not in visible_page, "评审页面可见内容泄露了模型身份"
                        assert identity not in serialized_page, "评审页面 DOM 泄露了模型身份"
                        assert identity not in json.dumps(sessions, ensure_ascii=False), "盲评会话列表泄露了模型身份"
                assert created.get("revealed") is False

                # 从保存会话列表重新打开尚未投票的题目，验证实际续评入口。
                resume_page = browser.new_page(accept_downloads=True)
                resume_page.on("pageerror", lambda error: page_errors.append(str(error)))
                resume_page.goto(base_url + "/blind-review", wait_until="networkidle")
                resume_button = resume_page.locator(f'.resume-review[data-session-id="{session_id}"]')
                expect(resume_button).to_be_visible()
                expect(resume_button).to_have_text("继续评审")
                resume_card = resume_button.locator("xpath=..").inner_text()
                assert f"0 / {len(questions)} 题已投票" in resume_card, "未完成会话列表没有显示正确进度"
                resume_button.click()
                expect(resume_page.locator("#blind-review")).to_be_visible()
                resumed = response_json(resume_page.request.get(base_url + f"/api/blind-review/sessions/{session_id}"))
                assert resumed["progress"]["voted"] == 0, "继续评审前不应已有投票"
                assert "待评审" in resume_page.locator(".review-question-status").first.inner_text(), "继续评审没有恢复未完成题目"
                resumed_body = resume_page.locator("body").inner_text()
                resumed_dom = resume_page.content()
                for pair in pairs:
                    for identity in (pair["model_a"], pair["model_b"]):
                        assert identity not in resumed_body and identity not in resumed_dom, "会话列表续评泄露了模型身份"
                page.close()
                page = resume_page

                # 分别覆盖获选、平局、“都不好”和未投票题，核验左右顺序及统计归属。
                decisions: dict[str, tuple[str, str]] = {}
                first_question = questions[0]
                first_id = first_question["id"]
                first_order = (first_question["left"]["answer"], first_question["right"]["answer"])
                for index, question in enumerate(questions):
                    if evaluation is None and index == len(questions) - 1:
                        break
                    question_id = question["id"]
                    pair = pairs[index]
                    block = page.locator(f'[data-question-id="{question_id}"]')
                    expect(block).to_be_visible()
                    left_answer = question["left"]["answer"]
                    right_answer = question["right"]["answer"]
                    assert left_answer in block.inner_text() and right_answer in block.inner_text(), "页面显示的答案与本次会话不一致"
                    if index == 1:
                        choice = "tie"
                        button = block.locator('[data-vote="tie"]')
                    elif index == 2:
                        choice = "both_bad"
                        button = block.locator('[data-vote="both_bad"]')
                    elif left_answer == right_answer:
                        choice = "tie"
                        button = block.locator('[data-vote="tie"]')
                    else:
                        choice = "left" if left_answer == pair["answer_a"] else "right"
                        button = block.locator(f'[data-vote="{choice}"]')
                    comment = f"烟测评语：{pair['question']}"
                    block.locator("[data-comment]").fill(comment)
                    button.click()
                    decisions[question_id] = (choice, comment)
                    if index == 0:
                        expect(page.locator("[data-progress]")).to_contain_text("1")
                        # 修改已保存评语并显式保存，随后从会话列表恢复未完成会话。
                        saved_comment = comment + "（修改后显式保存）"
                        block = page.locator(f'[data-question-id="{first_id}"]')
                        block.locator("[data-comment]").fill(saved_comment)
                        block.locator("[data-save-comment]").click()
                        decisions[question_id] = (choice, saved_comment)

                        resumed_page = browser.new_page(accept_downloads=True)
                        resumed_page.on("pageerror", lambda error: page_errors.append(str(error)))
                        resumed_page.goto(base_url + "/blind-review", wait_until="networkidle")
                        resume_button = resumed_page.locator(f'.resume-review[data-session-id="{session_id}"]')
                        expect(resume_button).to_be_visible()
                        expect(resume_button).to_have_text("继续评审")
                        resume_card = resume_button.locator("xpath=..").inner_text()
                        assert f"1 / {len(questions)} 题已投票" in resume_card, "部分完成会话列表没有显示正确进度"
                        resume_button.click()
                        expect(resumed_page.locator("#blind-review")).to_be_visible()
                        resumed = response_json(resumed_page.request.get(base_url + f"/api/blind-review/sessions/{session_id}"))
                        assert resumed["progress"]["voted"] == 1, "刷新后首题投票没有保存"
                        resumed_first = resumed["questions"][0]
                        resumed_order = (resumed_first["left"]["answer"], resumed_first["right"]["answer"])
                        assert resumed_order == first_order, "刷新续评后首题左右答案顺序发生变化"
                        resumed_body = resumed_page.locator("body").inner_text()
                        resumed_dom = resumed_page.content()
                        for pair in pairs:
                            for identity in (pair["model_a"], pair["model_b"]):
                                assert identity not in resumed_body and identity not in resumed_dom, "新页面续评泄露了模型身份"
                        block = resumed_page.locator(f'[data-question-id="{first_id}"]')
                        expect(block.locator(".review-answer-grid")).to_contain_text(first_order[0])
                        expect(block.locator(".review-answer-grid")).to_contain_text(first_order[1])
                        expect(block.locator("[data-comment]")).to_have_value(saved_comment)
                        expect(block.locator(f'[data-vote="{choice}"]')).to_have_attribute("aria-pressed", "true")
                        if len(questions) > 1:
                            next_block = resumed_page.locator(f'[data-question-id="{questions[1]["id"]}"]')
                            expect(next_block.locator(".review-question-status")).to_have_text("待评审")
                        page.close()
                        page = resumed_page

                saved = response_json(page.request.get(base_url + f"/api/blind-review/sessions/{session_id}"))
                expected_votes = len(pairs) if evaluation is not None else len(pairs) - 1
                assert saved["progress"]["voted"] == expected_votes, "揭晓前的评审进度不正确"
                if evaluation is None:
                    assert saved["questions"][-1]["vote"] is None, "最后一题应保持未评审"
                page.locator("#reveal-review").click()
                expect(page.locator("#review-results")).to_be_visible()
                if evaluation is None:
                    expect(page.locator("#review-recap")).to_contain_text("未评审")
                expect(page.locator("#review-recap")).to_contain_text("已揭晓")
                revealed = response_json(page.request.get(base_url + f"/api/blind-review/sessions/{session_id}"))
                assert revealed["revealed"] is True
                by_id = {question["id"]: question for question in revealed["questions"]}
                tally: dict[str, dict[str, int]] = {}
                for pair in pairs:
                    tally.setdefault(pair["model_a"], {"wins": 0, "ties": 0, "both_bad": 0, "losses": 0, "votes": 0})
                    tally.setdefault(pair["model_b"], {"wins": 0, "ties": 0, "both_bad": 0, "losses": 0, "votes": 0})
                for question_id, (choice, comment) in decisions.items():
                    question = by_id[question_id]
                    pair = pairs[question["number"] - 1]
                    left_model, right_model = revealed_models(question)
                    if pair["answer_a"] == pair["answer_b"]:
                        assert {left_model, right_model} == {pair["model_a"], pair["model_b"]}, "揭晓后的左右模型与原始评测不一致"
                    else:
                        models_by_answer = {
                            pair["answer_a"]: pair["model_a"],
                            pair["answer_b"]: pair["model_b"],
                        }
                        assert (question["left"]["answer"], question["right"]["answer"]) in {
                            (pair["answer_a"], pair["answer_b"]),
                            (pair["answer_b"], pair["answer_a"]),
                        }, "揭晓后的左右答案与原始评测不一致"
                        assert (left_model, right_model) == (
                            models_by_answer[question["left"]["answer"]],
                            models_by_answer[question["right"]["answer"]],
                        ), "揭晓后的左右模型与答案映射不一致"
                    assert question.get("comment") == comment, "逐题评语未在揭晓结果中保留"
                    assert question.get("vote") == choice, "逐题投票未在揭晓结果中保留"
                    tally[left_model]["votes"] += 1
                    tally[right_model]["votes"] += 1
                    if choice == "tie":
                        tally[left_model]["ties"] += 1
                        tally[right_model]["ties"] += 1
                    elif choice == "both_bad":
                        tally[left_model]["both_bad"] += 1
                        tally[right_model]["both_bad"] += 1
                    else:
                        winner = left_model if choice == "left" else right_model
                        loser = right_model if choice == "left" else left_model
                        tally[winner]["wins"] += 1
                        tally[loser]["losses"] += 1
                assert all(question["revealed"] is True for question in revealed["questions"])
                if evaluation is None:
                    assert by_id[questions[-1]["id"]]["vote"] is None

                rows = revealed.get("results", revealed.get("leaderboard", []))
                if isinstance(rows, dict):
                    rows = rows.get("models", rows.get("leaderboard", []))
                if isinstance(rows, list):
                    indexed = {row.get("model", row.get("name")): row for row in rows}
                    for model, counts in tally.items():
                        assert model in indexed, f"汇总缺少模型：{model}"
                        for key in ("wins", "ties", "both_bad", "losses", "votes"):
                            assert indexed[model].get(key) == counts[key], f"{model} 的 {key} 归属统计错误"
                        expected_rate = (counts["wins"] + counts["ties"] / 2) / counts["votes"] if counts["votes"] else 0
                        assert indexed[model]["win_rate"] == expected_rate, "模型胜率与逐题投票不一致"

                csv_path = output / "blind-review.csv"
                with page.expect_download() as csv_download:
                    page.locator("#review-export-csv").click()
                csv_download.value.save_as(csv_path)
                csv_text = csv_path.read_text(encoding="utf-8-sig")
                csv_rows = list(csv.DictReader(io.StringIO(csv_text)))
                assert len(csv_rows) == len(pairs), "CSV 导出的逐题记录数量不正确"
                for pair in pairs:
                    assert pair["model_a"] in csv_text and pair["model_b"] in csv_text
                    row = next(row for row in csv_rows if row["问题"] == pair["question"])
                    assert {row["左侧答案"], row["右侧答案"]} == {pair["answer_a"], pair["answer_b"]}, "CSV 未完整保留原始回答"
                for model, counts in tally.items():
                    assert sum(row.get("获胜模型") == model for row in csv_rows) == counts["wins"], f"CSV 中 {model} 的胜场归属错误"
                assert sum(row.get("选择") == "平局" for row in csv_rows) == sum(counts["ties"] for counts in tally.values()) // 2, "CSV 未保留平局投票"
                assert sum(row.get("选择") == "都不好" for row in csv_rows) == sum(counts["both_bad"] for counts in tally.values()) // 2, "CSV 未保留都不好的判断"
                unvoted_rows = [row for row in csv_rows if row.get("是否已评审") == "否"]
                assert len(unvoted_rows) == len(pairs) - expected_votes, "CSV 的未评审题数与会话进度不一致"
                assert all(row.get("是否已揭晓") == "是" for row in unvoted_rows), "CSV 未明确标记提前揭晓的未评审题目"
                for question_id, (choice, comment) in decisions.items():
                    question = by_id[question_id]
                    row = next(row for row in csv_rows if row["问题"] == (question["question"] if isinstance(question["question"], str) else json.dumps(question["question"], ensure_ascii=False, indent=2)))
                    labels = {"left": "左侧更好", "right": "右侧更好", "tie": "平局", "both_bad": "都不好"}
                    assert row["选择"] == labels[choice] and row["评语"] == comment, "CSV 逐题判断或评语与 API 结果不一致"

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
                if evaluation is None:
                    expect(report_page.locator("body")).to_contain_text("未评审")
                caveat = report_page.locator("body").inner_text()
                assert "小样本" in caveat or "少量" in caveat, "静态报告缺少小样本胜率说明"

                assert not page_errors, page_errors
                screenshot_path = output / "blind-review-browser.png"
                page.screenshot(path=screenshot_path, full_page=True)
                summary = {
                    "盲评会话编号": session_id,
                    "题目数": len(pairs),
                    "来源评测编号": evaluation_id,
                    "原记录文件校验值（SHA-256）": hashlib.sha256(pairs_path.read_bytes()).hexdigest(),
                    "工作台导航进入盲评": True,
                    "无效导入中文提示": True,
                    "会话列表继续未完成题目": True,
                    "部分完成会话列表续评成功": len(questions) > 1,
                    "修改评语后显式保存成功": True,
                    "左右顺序保持一致": True,
                    "揭晓前身份匿名": True,
                    "提前揭晓含未评审题": evaluation is None,
                    "已投票题数": expected_votes,
                    "模型统计": {
                        model: {label: counts[key] for key, label in (("wins", "胜场"), ("ties", "平局"), ("both_bad", "都不好"), ("losses", "负场"), ("votes", "已评审题数"))}
                        for model, counts in tally.items()
                    },
                    "包含都不好的选择": any(choice == "both_bad" for choice, _ in decisions.values()),
                    "CSV 下载行数": len(csv_rows),
                    "CSV 完整保留题目与回答": True,
                    "独立 HTML 打开成功": True,
                    "浏览器截图": str(screenshot_path),
                    "使用真实已保存评测": evaluation is not None,
                    "导出文件": [str(csv_path), str(report_path)],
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
