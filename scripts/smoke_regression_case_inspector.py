"""使用真实浏览器烟测已保存实验的退步样本检查功能。"""

from __future__ import annotations

import argparse
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from urllib.error import URLError
from urllib.parse import urlparse
from urllib.request import ProxyHandler, Request, build_opener


ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "examples" / "regression_review"
BASELINE_ID = "6f1f08ba-4158-4d1d-9fbf-ea3e2a032101"
CANDIDATE_ID = "6f1f08ba-4158-4d1d-9fbf-ea3e2a032102"
BASELINE_VARIANT = "基线提示词"
CANDIDATE_VARIANT = "候选提示词"
CASE_A = "合成样本-退步-大"
CASE_B = "合成样本-退步-小"
CASE_F = "合成样本-缺失评分"
CASE_E = "仅基线存在"
CASE_G = "仅候选存在"
CASE_H = "合成样本-无效评分依据"


def free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def redact(text: str) -> str:
    text = re.sub(
        r"(?i)(authorization|api[_-]?key|token|secret|password|credential)(\s*[:=]\s*)([^\s,;]+)",
        r"\1\2[REDACTED]",
        text,
    )
    text = re.sub(r"(?i)\bBearer\s+[^\s,;]+", "Bearer [REDACTED]", text)
    text = re.sub(r"https?://[^/\s:@]+:[^/\s@]+@", "http://[REDACTED]@", text)
    return re.sub(r"127\.0\.0\.1:\d+", "localhost:[PORT]", text)


def redact_value(value):
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, list):
        return [redact_value(item) for item in value]
    if isinstance(value, dict):
        return {key: redact_value(item) for key, item in value.items()}
    return value


def sanitized_environment() -> dict[str, str]:
    secret_markers = ("api_key", "apikey", "token", "secret", "password", "passwd", "credential", "proxy")
    removed_suffixes = ("_url", "_uri")
    environment = {}
    for key, value in os.environ.items():
        normalized = key.lower()
        if any(marker in normalized for marker in secret_markers):
            continue
        if normalized.endswith(removed_suffixes) and normalized not in {"playwright_browsers_path"}:
            continue
        environment[key] = value
    environment["PYTHONPATH"] = str(ROOT / "src") + (
        os.pathsep + environment["PYTHONPATH"] if environment.get("PYTHONPATH") else ""
    )
    return environment


def make_temporary_fixtures(directory: Path, originals: list[Path]) -> list[Path]:
    scoring_basis = [
        {"type": "内容匹配", "name": "内容匹配"},
        {"type": "格式检查", "name": "格式检查"},
    ]
    output_paths = []
    for source in originals:
        evaluation = json.loads(source.read_text(encoding="utf-8"))
        rows = evaluation["variants"][0]["rows"]
        for row in rows:
            row["case"].setdefault("checks", json.loads(json.dumps(scoring_basis, ensure_ascii=False)))
            if row["case_id"] == CASE_A:
                first_check = row["checks"][0]
                first_check["reason"] = (
                    "基线侧理由：回答符合基线要求。" if evaluation["id"] == BASELINE_ID
                    else "候选侧理由：候选回答缺少必要信息。"
                )
        passed = evaluation["id"] == BASELINE_ID
        rows.append(
            {
                "case_id": CASE_H,
                "case": {
                    "id": CASE_H,
                    "input": "合成问题 H",
                    "expected": "合成参考答案 H",
                    "checks": [{}],
                },
                "input": "合成问题 H",
                "expected": "合成参考答案 H",
                "response": "合成回答 H：两次实验回答相同。",
                "passed": passed,
                "checks": [
                    {
                        "type": "内容匹配",
                        "detail": "合成评分结果",
                        "reason": "没有有效评分依据，不能据此判定退步。",
                        "passed": passed,
                    }
                ],
            }
        )
        if evaluation["id"] == CANDIDATE_ID:
            rows.append(
                {
                    "case_id": CASE_G,
                    "case": {
                        "id": CASE_G,
                        "input": "合成问题 G",
                        "expected": "合成参考答案 G",
                        "checks": json.loads(json.dumps(scoring_basis, ensure_ascii=False)),
                    },
                    "input": "合成问题 G",
                    "expected": "合成参考答案 G",
                    "response": "候选回答 G：仅候选实验运行。",
                    "passed": False,
                    "checks": [
                        {"type": "内容匹配", "detail": "关键内容待改进", "passed": False},
                        {"type": "格式检查", "detail": "输出格式待改进", "passed": False},
                    ],
                }
            )
        evaluation["case_count"] = len(rows)
        if evaluation["id"] == CANDIDATE_ID:
            rows.reverse()
        path = directory / source.name
        path.write_text(json.dumps(evaluation, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        output_paths.append(path)
    return output_paths


class ModelRequestHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self._respond()

    def do_POST(self):
        self._respond()

    def do_PUT(self):
        self._respond()

    def do_DELETE(self):
        self._respond()

    def _respond(self):
        server = self.server
        with server.count_lock:
            server.request_count += 1
        body = json.dumps({"error": {"message": "offline smoke model endpoint"}}).encode()
        self.send_response(503)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, _format, *_args):
        return


def start_model_sentinel() -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", 0), ModelRequestHandler)
    server.daemon_threads = True
    server.request_count = 0
    server.count_lock = threading.Lock()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def wait_for_server(url: str, process: subprocess.Popen, raw_log: Path, timeout: int) -> None:
    deadline = time.monotonic() + timeout
    opener = build_opener(ProxyHandler({}))
    while time.monotonic() < deadline:
        if process.poll() is not None:
            details = raw_log.read_text(encoding="utf-8", errors="replace") if raw_log.exists() else ""
            raise RuntimeError(f"本地应用提前退出：{redact(details)}")
        try:
            with opener.open(url, timeout=1):
                return
        except (OSError, URLError):
            time.sleep(0.2)
    raise TimeoutError(f"等待本地应用启动超时：{url}")


def assert_visible_text(locator, text: str, expect) -> None:
    expect(locator).to_be_visible()
    expect(locator).to_contain_text(text)


def run_smoke_in_workspace(args, output: Path, workspace: Path) -> int:
    from playwright.sync_api import expect, sync_playwright

    original_paths = [FIXTURES / "baseline.json", FIXTURES / "candidate.json"]
    original_hashes: list[str] = []
    fixture_directory = workspace / "fixtures"
    fixture_paths: list[Path] = []

    raw_server_log = workspace / "server.log.raw"
    server_log = output / "server.log"
    browser_events: list[dict] = []
    blocked_requests: list[dict] = []
    failures: list[str] = []
    context = None
    playwright = None
    page = None
    server_process = None
    server_log_handle = None
    model_sentinel = None
    original_tmpdir = os.environ.get("TMPDIR")
    original_tempfile_dir = tempfile.tempdir
    playwright_profile = None
    browser_tmpdir_fd = None
    result = 1
    summary = {}

    def record_failure(stage: str, error: Exception) -> None:
        failures.append(f"{stage}: {type(error).__name__}: {redact(str(error))}")

    def attempt(stage: str, operation):
        try:
            return operation()
        except Exception as error:
            record_failure(stage, error)
            return None

    try:
        original_hashes.extend(sha256(path) for path in original_paths)
        fixture_directory.mkdir(parents=True, exist_ok=True)
        fixture_paths = make_temporary_fixtures(fixture_directory, original_paths)
        model_sentinel = start_model_sentinel()
        app_port = free_port()
        base_url = f"http://127.0.0.1:{app_port}"
        storage = workspace / "results"
        storage.mkdir(parents=True, exist_ok=True)
        config_path = workspace / "config.json"
        config_path.write_text(
            json.dumps(
                {
                    "cases": str(ROOT / "examples" / "cases" / "extraction.jsonl"),
                    "templates_dir": str(ROOT / "examples" / "templates"),
                    "storage_dir": str(storage),
                    "failure_workbench_dir": str(output / "failure-workbench"),
                    "provider": {
                        "type": "openai-compatible",
                        "base_url": f"http://127.0.0.1:{model_sentinel.server_port}/v1",
                        "model": "offline-regression-case-inspector-smoke",
                        "api_key": "smoke-only-not-a-credential",
                    },
                    "server": {"host": "127.0.0.1", "port": app_port},
                },
                ensure_ascii=False,
                indent=2,
            ) + "\n",
            encoding="utf-8",
        )

        command = [sys.executable, "-m", "prompt_arena.cli", "serve", "--config", str(config_path)]
        command_text = shlex.join(command).replace(str(config_path), "$TMPDIR/regression-case-inspector/config.json")
        (output / "server-command.txt").write_text(command_text + "\n", encoding="utf-8")
        server_log_handle = raw_server_log.open("wb")
        server_process = subprocess.Popen(
            command,
            cwd=ROOT,
            env=sanitized_environment(),
            stdout=server_log_handle,
            stderr=subprocess.STDOUT,
        )
        wait_for_server(base_url + "/", server_process, raw_server_log, args.timeout)

        temporary_root = Path(original_tmpdir).expanduser() if original_tmpdir else Path(tempfile.gettempdir())
        browser_profile_argument = None
        browser_tmpdir_alias = None
        if sys.platform.startswith("linux"):
            browser_tmpdir_fd = os.open(temporary_root, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            browser_tmpdir_alias = f"/proc/{os.getpid()}/fd/{browser_tmpdir_fd}"
        playwright_profile = Path(tempfile.mkdtemp(prefix="p-", dir=temporary_root))
        browser_profile_argument = (
            f"{browser_tmpdir_alias}/{playwright_profile.name}"
            if browser_tmpdir_alias else str(playwright_profile)
        )
        os.environ["TMPDIR"] = str(temporary_root)
        tempfile.tempdir = str(temporary_root)
        playwright = sync_playwright().start()
        browser_environment = sanitized_environment()
        if browser_tmpdir_alias:
            browser_environment["TMPDIR"] = browser_tmpdir_alias
        launch_options = {"env": browser_environment}
        if args.browser_path:
            browser_path = args.browser_path.expanduser().resolve()
            if not browser_path.is_file():
                raise FileNotFoundError(f"找不到 Chromium 可执行文件：{browser_path}")
            launch_options["executable_path"] = str(browser_path)
        context = playwright.chromium.launch_persistent_context(
            browser_profile_argument,
            accept_downloads=True,
            viewport={"width": 1440, "height": 1000},
            **launch_options,
        )

        expected_origin = urlparse(base_url).netloc

        def route_request(route):
            request = route.request
            parsed = urlparse(request.url)
            same_origin = parsed.scheme == "http" and parsed.netloc == expected_origin
            allowed_import = same_origin and parsed.path == "/api/experiment-compare/import" and request.method == "POST"
            if (same_origin and request.method in {"GET", "HEAD"}) or allowed_import:
                route.continue_()
                return
            blocked_requests.append({"method": request.method, "url": redact(request.url)})
            route.abort()

        context.route("**/*", route_request)

        def observe_page(opened_page):
            opened_page.on("pageerror", lambda error: browser_events.append({"type": "pageerror", "text": str(error)}))
            opened_page.on(
                "console",
                lambda message: browser_events.append({"type": "console.error", "text": message.text})
                if message.type == "error" else None,
            )
            opened_page.on(
                "response",
                lambda response: browser_events.append(
                    {"type": "http.error", "status": response.status, "url": response.url}
                ) if response.status >= 500 else None,
            )

        context.on("page", observe_page)
        page = context.new_page()
        page.set_default_timeout(args.timeout * 1000)
        page.goto(base_url + "/", wait_until="networkidle")
        compare_link = page.locator('a[href="/experiment-compare.html"]').first
        expect(compare_link).to_be_visible()
        compare_link.click()
        expect(page.locator("#baseline-evaluation")).to_be_visible()
        page.locator("#import-evaluation").set_input_files([str(path) for path in fixture_paths])
        expect(page.locator("#import-status")).to_contain_text("已导入 2 次实验")
        page.screenshot(path=str(output / "import.png"), full_page=True)

        page.locator("#baseline-evaluation").select_option(BASELINE_ID)
        page.locator("#candidate-evaluation").select_option(CANDIDATE_ID)
        page.locator("#baseline-variant").select_option(BASELINE_VARIANT)
        page.locator("#candidate-variant").select_option(CANDIDATE_VARIANT)
        expect(page.locator("#compare-button")).to_be_enabled()
        page.locator("#compare-button").click()
        expect(page.locator("#comparison-result")).to_be_visible()
        expect(page.locator("#comparison-cases .comparison-case")).to_have_count(8)
        expect(page.locator("#case-count-label")).to_contain_text("当前显示 8 / 8 条样本")

        metrics = page.locator("#comparison-summary .metric").evaluate_all(
            "cards => Object.fromEntries(cards.map(card => ["
            "card.querySelector('.metric-label').textContent.trim(), "
            "card.querySelector('.metric-value').textContent.trim()]))"
        )
        expected_metrics = {
            "对齐样本": "6", "可比较评分样本": "4", "退步": "2", "改进": "1", "持平": "1", "不可比较": "2",
        }
        for label, value in expected_metrics.items():
            assert metrics.get(label) == value, {"expected": expected_metrics, "actual": metrics}
        aligned_metric = page.locator("#comparison-summary .metric").filter(
            has=page.locator(".metric-label", has_text="对齐样本")
        )
        expect(aligned_metric.locator(".metric-detail")).to_have_text("新增 1 · 移除 1")

        cards = page.locator("#comparison-cases .comparison-case")
        card_by_id = {card.get_attribute("data-case-id"): card for card in cards.all()}
        assert set(card_by_id) == {
            CASE_A, CASE_B, CASE_F, "合成样本-改进", "合成样本-持平", CASE_E,
            CASE_G, CASE_H,
        }, card_by_id.keys()
        expected_badges = {
            CASE_A: "退步", CASE_B: "退步", CASE_F: "不可比较",
            "合成样本-改进": "改进", "合成样本-持平": "持平", CASE_E: "移除样本",
            CASE_G: "新增样本", CASE_H: "不可比较",
        }
        actual_badges = []
        for case_id, badge in expected_badges.items():
            actual_badge = card_by_id[case_id].locator(".badge").first.inner_text()
            assert actual_badge == badge
            actual_badges.append(actual_badge)
        expected_status_counts = {"退步": 2, "改进": 1, "持平": 1, "不可比较": 2, "移除样本": 1, "新增样本": 1}
        status_counts = {badge: actual_badges.count(badge) for badge in expected_status_counts}
        assert status_counts == expected_status_counts, status_counts
        page.screenshot(path=str(output / "summary.png"), full_page=True)

        regression_card = card_by_id[CASE_A]
        details = regression_card.locator("details.sample-details")
        assert not details.evaluate("element => element.open"), "样本详情应默认折叠"
        details.locator("summary.sample-details-summary").click()
        assert details.evaluate("element => element.open"), "点击摘要应展开样本详情"
        answers = regression_card.locator(".answers .answer-column")
        expect(regression_card.locator(".context-box").nth(0).locator("pre").nth(0)).to_have_text("合成问题 A")
        expect(regression_card.locator(".context-box").nth(0).locator("pre").nth(1)).to_have_text("合成参考答案 A")
        expect(answers.nth(0).locator(".answer-text")).to_contain_text("基线回答 A：符合两个检查项。")
        expect(answers.nth(1).locator(".answer-text")).to_contain_text("候选回答 A：未通过任何检查项。")
        expect(answers.nth(0).locator(".score-value")).to_have_text("100.0 分")
        expect(answers.nth(1).locator(".score-value")).to_have_text("0.0 分")
        baseline_check = answers.nth(0).locator(".check-item").first
        candidate_check = answers.nth(1).locator(".check-item").first
        assert "关键内容正确" in baseline_check.inner_text()
        assert "基线侧理由：回答符合基线要求。" in baseline_check.inner_text()
        assert "关键内容待改进" in candidate_check.inner_text()
        assert "候选侧理由：候选回答缺少必要信息。" in candidate_check.inner_text()
        page.screenshot(path=str(output / "details.png"), full_page=True)
        details.locator("summary.sample-details-summary").click()
        assert not details.evaluate("element => element.open"), "再次点击摘要应折叠样本详情"

        page.locator("#change-filter").select_option("regressions-only")
        regression_cards = page.locator("#comparison-cases .comparison-case")
        expect(regression_cards).to_have_count(2)
        regression_ids = regression_cards.evaluate_all("items => items.map(item => item.dataset.caseId)")
        assert set(regression_ids) == {CASE_A, CASE_B}, regression_ids
        assert not {CASE_F, CASE_E, CASE_G, CASE_H}.intersection(regression_ids)
        expect(page.locator("#case-count-label")).to_contain_text("当前显示 2 / 8 条样本")
        assert page.locator("#change-filter").input_value() == "regressions-only"
        second_regression = page.locator(f'.comparison-case[data-case-id="{CASE_B}"]')
        second_details = second_regression.locator("details.sample-details")
        second_details.locator("summary.sample-details-summary").click()
        assert second_details.evaluate("element => element.open"), "切换到另一退步样本后应能展开详情"
        assert page.locator("#change-filter").input_value() == "regressions-only"
        expect(regression_cards).to_have_count(2)
        current_ids = regression_cards.evaluate_all("items => items.map(item => item.dataset.caseId)")
        assert set(current_ids) == {CASE_A, CASE_B}, current_ids
        second_answers = second_regression.locator(".answers .answer-column")
        expect(second_answers.nth(0).locator(".answer-text")).to_contain_text("基线回答 B：符合两个检查项。")
        expect(second_answers.nth(1).locator(".answer-text")).to_contain_text("候选回答 B：只符合一个检查项。")
        page.screenshot(path=str(output / "regressions-only.png"), full_page=True)

        page.locator("#change-filter").select_option("all")
        incomparable_card = page.locator(f'.comparison-case[data-case-id="{CASE_F}"]')
        assert_visible_text(incomparable_card.locator(".badge"), "不可比较", expect)
        assert_visible_text(incomparable_card.locator(".comparability-note"), "至少一侧评分结果不完整", expect)
        incomplete_details = incomparable_card.locator("details.sample-details")
        assert not incomplete_details.evaluate("element => element.open")
        incomplete_details.locator("summary.sample-details-summary").click()
        expect(incomparable_card.locator(".answer-column").nth(1).locator(".checks")).to_contain_text(
            "本次实验未提供评分检查与理由。"
        )
        expect(incomparable_card.locator(".answer-column").nth(1).locator(".answer-text")).to_contain_text(
            "候选回答 F：尚未评分。"
        )
        invalid_basis_card = page.locator(f'.comparison-case[data-case-id="{CASE_H}"]')
        assert_visible_text(invalid_basis_card.locator(".badge"), "不可比较", expect)
        assert_visible_text(
            invalid_basis_card.locator(".comparability-note"), "至少一侧缺少有效评分依据", expect,
        )
        expect(invalid_basis_card.locator(".case-delta")).to_have_text("评分变化 不可比较")
        expect(invalid_basis_card.locator(".badge.new-failure")).to_have_count(0)
        invalid_details = invalid_basis_card.locator("details.sample-details")
        assert not invalid_details.evaluate("element => element.open")
        invalid_details.locator("summary.sample-details-summary").click()
        invalid_answers = invalid_basis_card.locator(".answer-column")
        for side_index, expected_score in enumerate(("100.0 分", "0.0 分")):
            side_context = invalid_basis_card.locator(".context-box").nth(side_index)
            expect(side_context.locator("pre").nth(0)).to_have_text("合成问题 H")
            expect(side_context.locator("pre").nth(1)).to_have_text("合成参考答案 H")
            answer = invalid_answers.nth(side_index)
            expect(answer.locator(".answer-text")).to_have_text("合成回答 H：两次实验回答相同。")
            expect(answer.locator(".score-value")).to_have_text(expected_score)
            expect(answer.locator(".answer-meta > span").nth(1)).to_have_text("通过" if side_index == 0 else "未通过")
            expect(answer.locator(".checks")).to_contain_text("合成评分结果")
            expect(answer.locator(".check-reason")).to_have_text("评分理由：没有有效评分依据，不能据此判定退步。")
            basis_details = answer.locator(".scoring-basis-details")
            basis_details.locator("summary").click()
            expect(basis_details.locator("pre")).to_be_visible()
            assert json.loads(basis_details.locator("pre").inner_text()) == [{}]

        for case_id, badge, absent_index, sample_letter, response in (
            (CASE_G, "新增样本", 0, "G", "候选回答 G：仅候选实验运行。"),
            (CASE_E, "移除样本", 1, "E", "基线回答 E：符合两个检查项。"),
        ):
            coverage_card = page.locator(f'.comparison-case[data-case-id="{case_id}"]')
            assert_visible_text(coverage_card.locator(".badge"), badge, expect)
            assert_visible_text(coverage_card.locator(".comparability-note"), "不纳入退步样本", expect)
            coverage_details = coverage_card.locator("details.sample-details")
            assert not coverage_details.evaluate("element => element.open")
            coverage_details.locator("summary.sample-details-summary").click()
            expect(coverage_card.locator(".context-box").nth(absent_index).locator("pre")).to_have_text(
                "此实验未运行该样本"
            )
            present_context = coverage_card.locator(".context-box").nth(1 - absent_index)
            expect(present_context.locator("pre").nth(0)).to_have_text(f"合成问题 {sample_letter}")
            expect(present_context.locator("pre").nth(1)).to_have_text(f"合成参考答案 {sample_letter}")
            coverage_answers = coverage_card.locator(".answer-column")
            expect(coverage_answers.nth(1 - absent_index).locator(".answer-text")).to_have_text(response)
            absent_answer = coverage_answers.nth(absent_index)
            expect(absent_answer.locator(".answer-text")).to_have_text("此实验未运行该样本")
            expect(absent_answer.locator(".score-value")).to_have_text("不适用")
            expect(absent_answer.locator(".answer-meta > span").nth(1)).to_have_text("未运行")
            expect(absent_answer.locator(".failure-categories")).to_have_text("失败类别：未运行")
            expect(absent_answer.locator(".checks")).to_have_text("此实验未运行该样本")
            expect(absent_answer.locator(".sample-detail-link")).to_have_count(0)
            absent_basis = absent_answer.locator(".scoring-basis-details")
            absent_basis.locator("summary").click()
            expect(absent_basis.locator("pre")).to_have_text("此实验未运行该样本")
        page.screenshot(path=str(output / "incomparable.png"), full_page=True)

        summary = {
            "source_fixtures": [str(path.relative_to(ROOT)) for path in original_paths],
            "temporary_fixtures": [path.name for path in fixture_paths],
            "temporary_check_has_detail_and_reason": True,
            "browser_import_count": 2,
            "opened_from_homepage_navigation": True,
            "selected_evaluations": [BASELINE_ID, CANDIDATE_ID],
            "selected_variants": [BASELINE_VARIANT, CANDIDATE_VARIANT],
            "summary_metrics": {label: metrics[label] for label in expected_metrics},
            "union_case_count": len(card_by_id),
            "case_status_counts": status_counts,
            "regressions_only_case_ids": regression_ids,
            "regression_filter_preserved_while_switching_samples": True,
            "details_expand_and_collapse": True,
            "detail_and_reason_visible_in_browser": True,
            "incomparable_missing_score_excluded": True,
            "incomparable_invalid_scoring_basis_excluded": True,
            "invalid_scoring_basis_details_visible": True,
            "removed_case_excluded": True,
            "added_case_excluded": True,
            "absent_side_placeholders_visible": True,
        }
    except Exception as error:
        failures.append(f"{type(error).__name__}: {redact(str(error))}")
        if page is not None:
            try:
                page.screenshot(path=str(output / "failure.png"), full_page=True)
            except Exception:
                pass
    finally:
        if context is not None:
            attempt("关闭浏览器上下文", context.close)
        if playwright is not None:
            attempt("停止 Playwright", playwright.stop)
        if original_tmpdir is None:
            attempt("恢复 TMPDIR", lambda: os.environ.pop("TMPDIR", None))
        else:
            attempt("恢复 TMPDIR", lambda: os.environ.__setitem__("TMPDIR", original_tmpdir))
        attempt("恢复 tempfile 临时目录", lambda: setattr(tempfile, "tempdir", original_tempfile_dir))
        if playwright_profile is not None:
            attempt("删除 Playwright 用户配置目录", lambda: shutil.rmtree(playwright_profile))
        if browser_tmpdir_fd is not None:
            attempt("关闭 Chromium 临时目录句柄", lambda: os.close(browser_tmpdir_fd))
        if server_process is not None:
            try:
                process_running = server_process.poll() is None
            except Exception as error:
                record_failure("检查本地应用状态", error)
                process_running = True
            if process_running:
                attempt("停止本地应用", server_process.terminate)
                try:
                    server_process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    attempt("强制停止本地应用", server_process.kill)
                    try:
                        server_process.wait(timeout=5)
                    except Exception as error:
                        record_failure("等待本地应用退出", error)
                except Exception as error:
                    record_failure("等待本地应用退出", error)
        if server_log_handle is not None:
            attempt("关闭本地应用日志", server_log_handle.close)

        raw_text = ""
        raw_log_exists = attempt("检查原始本地应用日志", raw_server_log.exists)
        if raw_log_exists:
            try:
                raw_text = raw_server_log.read_text(encoding="utf-8", errors="replace")
            except Exception as error:
                record_failure("读取本地应用日志", error)
        safe_text = redact(raw_text).replace(str(workspace), "$TMPDIR/regression-case-inspector")
        attempt("保存本地应用日志", lambda: server_log.write_text(safe_text, encoding="utf-8"))
        attempt("删除原始本地应用日志", lambda: raw_server_log.unlink(missing_ok=True))
        if model_sentinel is not None:
            attempt("停止模型请求哨兵", model_sentinel.shutdown)
            attempt("关闭模型请求哨兵", model_sentinel.server_close)

        if browser_events:
            failures.append(f"浏览器报告了 {len(browser_events)} 个错误事件")
        if blocked_requests:
            failures.append(f"浏览器拦截了 {len(blocked_requests)} 个非本地请求")

        model_request_count = None
        if model_sentinel is not None:
            try:
                with model_sentinel.count_lock:
                    model_request_count = model_sentinel.request_count
            except Exception as error:
                record_failure("读取模型请求计数", error)
            if model_request_count not in (None, 0):
                failures.append(f"模型请求哨兵收到 {model_request_count} 个请求")

        source_fixture_status = {}
        for index, path in enumerate(original_paths):
            fixture_name = str(path.relative_to(ROOT))
            if index >= len(original_hashes):
                source_fixture_status[fixture_name] = None
                continue
            try:
                unchanged = sha256(path) == original_hashes[index]
            except Exception as error:
                unchanged = False
                record_failure(f"校验源 fixture {fixture_name}", error)
            source_fixture_status[fixture_name] = unchanged
            if not unchanged:
                failures.append(f"源 fixture 在烟测期间发生变化：{fixture_name}")

        summary["browser_events"] = redact_value(browser_events)
        summary["blocked_requests"] = redact_value(blocked_requests)
        summary["model_request_count"] = model_request_count
        summary["source_fixtures_unchanged"] = source_fixture_status
        attempt(
            "保存浏览器事件",
            lambda: (output / "browser-events.json").write_text(
                json.dumps(redact_value({"events": browser_events, "blocked_requests": blocked_requests}),
                           ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            ),
        )

        try:
            artifact_names = {path.name for path in output.iterdir() if path.is_file()}
        except Exception as error:
            record_failure("枚举烟测产物", error)
            artifact_names = set()
        summary["artifacts"] = sorted(
            artifact_names | {"browser-events.json", "summary.json", "exit-code.txt"}
        )

        def write_exit_code() -> bool:
            (output / "exit-code.txt").write_text(f"{result}\n", encoding="utf-8")
            return True

        result = int(bool(failures))
        if attempt("保存退出码", write_exit_code) is None:
            result = 1
            attempt("重试保存退出码", write_exit_code)

        def write_summary() -> bool:
            summary["failures"] = list(failures)
            summary["exit_code"] = result
            (output / "summary.json").write_text(
                json.dumps(redact_value(summary), ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            return True

        if attempt("保存烟测摘要", write_summary) is None:
            result = 1
            attempt("更新失败退出码", write_exit_code)
            attempt("重试保存烟测摘要", write_summary)
    return result


def run_smoke(args, output: Path) -> int:
    temporary_root = Path(os.environ.get("TMPDIR", tempfile.gettempdir())).expanduser().resolve()
    temporary_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="regression-case-inspector-", dir=temporary_root) as temporary:
        return run_smoke_in_workspace(args, output, Path(temporary))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--timeout", type=int, default=30, help="等待本地网页和浏览器元素的秒数")
    parser.add_argument("--output", type=Path, default=os.environ.get("REGRESSION_CASE_INSPECTOR_OUTPUT"),
                        help="保留脱敏截图、摘要和运行日志的目录")
    parser.add_argument("--browser-path", type=Path, default=(
        Path(os.environ["CHROMIUM_EXECUTABLE_PATH"]) if os.environ.get("CHROMIUM_EXECUTABLE_PATH") else None
    ), help="可选的本机 Chromium 可执行文件路径")
    args = parser.parse_args()
    try:
        import playwright.sync_api  # noqa: F401
    except ModuleNotFoundError:
        parser.error("缺少 Playwright；请通过 uv run --with playwright 安装后重试")
    if args.timeout < 1:
        parser.error("--timeout 必须大于 0")
    output = args.output.expanduser().resolve() if args.output else Path(
        tempfile.mkdtemp(prefix="regression-case-inspector-")
    )
    output.mkdir(parents=True, exist_ok=True)
    result = run_smoke(args, output)
    print(json.dumps({"exit_code": result, "artifact_directory": str(output)}, ensure_ascii=False))
    return result


if __name__ == "__main__":
    raise SystemExit(main())
