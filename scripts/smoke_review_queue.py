"""真实浏览器烟测人工复核队列，复用已保存评测，不调用模型。"""

import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
from urllib.error import URLError
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
EVALUATION_PATH = ROOT / "examples" / "blind_judging" / "3f91b27a-6d2f-47ce-82f8-1b8dbcc3a641.json"


def free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def wait_for_server(url: str, process: subprocess.Popen[bytes], log_path: Path) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(log_path.read_text(encoding="utf-8", errors="replace"))
        try:
            with urlopen(url, timeout=1):
                return
        except (OSError, URLError):
            time.sleep(0.2)
    raise TimeoutError(f"local app did not start: {url}")


def main() -> None:
    try:
        from playwright.sync_api import expect, sync_playwright
    except ModuleNotFoundError as error:
        raise SystemExit("Missing Playwright. Run: uv run --with playwright python -m playwright install chromium") from error

    evaluation_bytes = EVALUATION_PATH.read_bytes()
    evaluation = json.loads(evaluation_bytes)
    evaluation_id = evaluation["id"]
    cases = ["invoice-example-1", "invoice-example-2"]
    variants = evaluation["variants"]
    names = [variant["name"] for variant in variants]
    assert len(variants) == 2 and all(len(variant["rows"]) == 3 for variant in variants)
    source_rows = {
        (variant["name"], row["case_id"]): row
        for variant in variants for row in variant["rows"]
    }
    original_hash = hashlib.sha256(evaluation_bytes).hexdigest()
    port = free_port()
    base_url = f"http://127.0.0.1:{port}"
    output = ROOT / ".prompt-arena" / "review-queue-smoke"
    output.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="run-", dir=output) as temporary:
        temp_dir = Path(temporary)
        results_dir = temp_dir / "results"
        results_dir.mkdir()
        saved_evaluation = results_dir / f"{evaluation_id}.json"
        saved_evaluation.write_bytes(evaluation_bytes)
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
        pythonpath = environment.get("PYTHONPATH")
        environment["PYTHONPATH"] = str(ROOT / "src") + (os.pathsep + pythonpath if pythonpath else "")

        with log_path.open("wb") as log_file:
            server = subprocess.Popen(
                [sys.executable, "-m", "prompt_arena.cli", "serve", "--config", str(config_path)],
                cwd=ROOT, env=environment, stdout=log_file, stderr=subprocess.STDOUT,
            )
            try:
                wait_for_server(base_url + "/", server, log_path)
                with sync_playwright() as playwright:
                    browser = playwright.chromium.launch()
                    page = browser.new_page()
                    page_errors: list[str] = []
                    api_writes: list[tuple[str, str]] = []
                    page.on("pageerror", lambda error: page_errors.append(str(error)))
                    page.on("request", lambda request: api_writes.append((request.method, request.url))
                            if request.method not in {"GET", "HEAD"} else None)

                    # 结果页入口：将已有第一个样本加入队列。
                    page.goto(f"{base_url}/#evaluation={evaluation_id}&case_id={cases[0]}", wait_until="networkidle")
                    expect(page.locator("#inspect-case")).to_have_value(cases[0])
                    first_responses = [source_rows[(name, cases[0])]["response"] for name in names]
                    answer_cards = page.locator("#answer-grid .answer-card")
                    expect(answer_cards).to_have_count(2)
                    for index, name in enumerate(names):
                        card = answer_cards.nth(index)
                        expect(card.locator(".response")).to_have_text(first_responses[index])
                        expect(card.locator(".check-line")).to_have_count(len(source_rows[(name, cases[0])]["checks"]))
                    note_one = "人工复核：确认发票日期与到期日映射。"
                    page.locator("#review-queue-note").fill(note_one)
                    page.locator("#add-review-case").click()
                    expect(page.locator("#review-queue-status")).to_contain_text("已加入")

                    # 并排回答入口：加入第二个已有样本并保留备注。
                    board = browser.new_page()
                    board.on("pageerror", lambda error: page_errors.append(str(error)))
                    board.on("request", lambda request: api_writes.append((request.method, request.url))
                             if request.method not in {"GET", "HEAD"} else None)
                    board.goto(f"{base_url}/review-board.html?evaluation_id={evaluation_id}", wait_until="networkidle")
                    case_card = board.locator(f'#review-case-list [data-case-id="{cases[1]}"]')
                    expect(case_card).to_be_visible()
                    case_card.click()
                    expect(board.locator("#review-detail h2")).to_have_text(cases[1])
                    board_responses = [source_rows[(name, cases[1])]["response"] for name in names]
                    board_answers = board.locator("#review-detail .review-answer-card")
                    expect(board_answers).to_have_count(2)
                    for index, name in enumerate(names):
                        answer = board_answers.nth(index)
                        expect(answer.locator(".review-answer-body")).to_have_text(board_responses[index])
                        expect(answer.locator(".review-check")).to_have_count(len(source_rows[(name, cases[1])]["checks"]))
                    note_two = "人工复核：两个版本均符合字段要求，建议平局。"
                    board.locator("#review-notes").fill(note_two)
                    board.locator("#add-review-case").click()
                    expect(board.locator("#queue-entry-status")).to_contain_text("已加入")

                    # 队列详情核对原回答、检查项、评分和备注，然后分别提交胜者与平局。
                    queue = browser.new_page()
                    queue.on("pageerror", lambda error: page_errors.append(str(error)))
                    queue.on("request", lambda request: api_writes.append((request.method, request.url))
                             if request.method not in {"GET", "HEAD"} else None)
                    queue.goto(base_url + "/review-queue.html", wait_until="networkidle")
                    expect(queue.locator("#rq-pending-count")).to_have_text("2")
                    expect(queue.locator("#rq-list .rq-item")).to_have_count(2)

                    expected_outcomes = {cases[0]: names[0], cases[1]: "tie"}
                    expected_notes = {cases[0]: note_one, cases[1]: note_two}
                    for case_id in cases:
                        item = queue.locator("#rq-list .rq-item").filter(has_text=case_id)
                        item.click()
                        expect(queue.locator("#rq-detail .rq-sample-heading")).to_contain_text(case_id)
                        expect(queue.locator("#rq-note")).to_have_value(expected_notes[case_id])
                        cards = queue.locator("#rq-detail .rq-answer-card")
                        expect(cards).to_have_count(2)
                        for index, name in enumerate(names):
                            row = source_rows[(name, case_id)]
                            card = cards.nth(index)
                            expect(card.locator(".rq-answer-body")).to_have_text(row["response"])
                            score = f"{sum(check['passed'] is True for check in row['checks'])}/{len(row['checks'])} 项通过"
                            expect(card.locator(".rq-answer-head b")).to_have_text(score)
                            expect(card.locator(".rq-check")).to_have_count(len(row["checks"]))
                        winner = expected_outcomes[case_id]
                        queue.locator(f'#rq-detail [data-winner="{winner}"]').click()
                        expect(queue.locator("#rq-pending-count")).to_have_text(str(1 if case_id == cases[0] else 0))
                        expect(queue.locator("#rq-list .rq-item")).to_have_count(1 if case_id == cases[0] else 0)

                    queue.locator("#rq-filter").select_option("done")
                    expect(queue.locator("#rq-done-count")).to_have_text("2")
                    expect(queue.locator("#rq-list .rq-item")).to_have_count(2)
                    for case_id in cases:
                        queue.locator("#rq-list .rq-item").filter(has_text=case_id).click()
                        expected_text = "两项回答持平" if expected_outcomes[case_id] == "tie" else f"{expected_outcomes[case_id]} 胜出"
                        expect(queue.locator("#rq-detail .rq-decision-done h3")).to_have_text(expected_text)
                        expect(queue.locator("#rq-detail .rq-saved-note")).to_contain_text(expected_notes[case_id])

                    # 回到原实验结果页，核对人工结论和备注；队列数据与评测 JSON 分离。
                    for case_id in cases:
                        page.goto(f"{base_url}/#evaluation={evaluation_id}&case_id={case_id}", wait_until="networkidle")
                        expect(page.locator("#inspect-case")).to_have_value(case_id)
                        conclusion = page.locator("#manual-review-conclusion")
                        expect(conclusion).to_be_visible()
                        if expected_outcomes[case_id] == "tie":
                            expect(conclusion).to_contain_text("平局")
                        else:
                            expect(conclusion).to_contain_text(f"{expected_outcomes[case_id]} 获胜")
                        expect(conclusion).to_contain_text(expected_notes[case_id])

                    assert not page_errors, f"browser errors: {page_errors}"
                    allowed_writes = {"POST", "PUT"}
                    assert all(method in allowed_writes and "/api/review-queue/" in url
                               for method, url in api_writes), f"unexpected mutating requests: {api_writes}"
                    assert hashlib.sha256(saved_evaluation.read_bytes()).hexdigest() == original_hash, "source evaluation was modified"
                    browser.close()
            finally:
                server.terminate()
                try:
                    server.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait(timeout=5)

    print(f"PASS: both entry points, answer/check/score/note inspection, winner/tie, pending removal, and source conclusions; evaluation={evaluation_id}")


if __name__ == "__main__":
    main()
