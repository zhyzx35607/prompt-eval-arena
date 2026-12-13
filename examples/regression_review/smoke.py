"""用真实本地服务与 Chromium 验证已保存评测的评分回归审查。"""

import argparse
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import re
import socket
import subprocess
import sys
import tempfile
from threading import Thread
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = ROOT / "examples" / "regression_review"
EXPECTED_IDS = (
    "6f1f08ba-4158-4d1d-9fbf-ea3e2a032101",
    "6f1f08ba-4158-4d1d-9fbf-ea3e2a032102",
)
EXPECTED_BY_STATUS = {
    "退步": ["合成样本-退步-大", "合成样本-退步-小"],
    "改进": ["合成样本-改进"],
    "持平": ["合成样本-持平"],
    "无法比较": ["仅基线存在", "合成样本-缺失评分"],
}
EXPECTED_CASE_IDS = {case_id for ids in EXPECTED_BY_STATUS.values() for case_id in ids}


class RequestSentinel(ThreadingHTTPServer):
    def __init__(self, address):
        super().__init__(address, RequestSentinelHandler)
        self.requests = []


class RequestSentinelHandler(BaseHTTPRequestHandler):
    def _record_model_request(self):
        self.server.requests.append({"method": self.command, "path": self.path})
        body = b"model requests are disabled in this smoke test"
        self.send_response(503)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = _record_model_request
    do_POST = _record_model_request
    do_PUT = _record_model_request
    do_PATCH = _record_model_request
    do_DELETE = _record_model_request
    do_OPTIONS = _record_model_request

    def log_message(self, format_string, *args):
        return


def free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def wait_for_server(url: str, process: subprocess.Popen, log_path: Path, timeout: int) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            log = log_path.read_text(encoding="utf-8", errors="replace")
            raise RuntimeError(f"本地应用提前退出：{log_path}\n{log}")
        try:
            with urlopen(url, timeout=1):
                return
        except (OSError, URLError):
            time.sleep(0.2)
    raise TimeoutError(f"等待本地应用启动超时：{url}")


def start_server(config_path: Path, log_path: Path) -> subprocess.Popen:
    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(ROOT / "src") + (
        os.pathsep + environment["PYTHONPATH"] if environment.get("PYTHONPATH") else ""
    )
    with log_path.open("ab") as log_file:
        return subprocess.Popen(
            [sys.executable, "-m", "prompt_arena.cli", "serve", "--config", str(config_path)],
            cwd=ROOT,
            env=environment,
            stdout=log_file,
            stderr=subprocess.STDOUT,
        )


def stop_server(process: subprocess.Popen | None) -> None:
    if process is None or process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def import_evaluation(base_url: str, evaluation: dict) -> dict:
    body = json.dumps({"evaluation": evaluation}, ensure_ascii=False).encode("utf-8")
    request = Request(
        f"{base_url}/api/experiment-compare/import",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=10) as response:
            assert response.status in (200, 201), response.status
            result = json.loads(response.read())
    except HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"导入评测失败：HTTP {error.code}: {detail}") from error
    assert result["id"] == evaluation["id"], result
    return result


def import_dataset(base_url: str, evaluations: list[dict]) -> dict:
    rows = evaluations[0]["variants"][0]["rows"]
    jsonl_text = "\n".join(
        json.dumps(
            {
                "sample_id": row["case_id"],
                "question": row["input"],
                "reference_answer": row["expected"],
            },
            ensure_ascii=False,
        )
        for row in rows
    )
    body = json.dumps(
        {
            "name": "回归审查脱敏样本",
            "jsonl_text": jsonl_text,
            "mapping": {
                "id": "sample_id",
                "input": "question",
                "expected": "reference_answer",
            },
        },
        ensure_ascii=False,
    ).encode("utf-8")
    request = Request(
        f"{base_url}/api/dataset-import",
        data=body,
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    with urlopen(request, timeout=10) as response:
        assert response.status == 201, response.status
        result = json.loads(response.read())
    assert result["imported_count"] == len(rows), result

    with urlopen(
        f"{base_url}/api/dataset-import/datasets/{result['dataset_id']}", timeout=10
    ) as response:
        dataset = json.loads(response.read())
    cases_by_id = {case["id"]: case for case in dataset["cases"]}
    assert set(cases_by_id) == {row["case_id"] for row in rows}, cases_by_id
    for evaluation in evaluations:
        evaluation["dataset_id"] = result["dataset_id"]
        for row in evaluation["variants"][0]["rows"]:
            case = cases_by_id[row["case_id"]]
            row["case"] = case
            row["input"] = case["input"]
            row["expected"] = case["expected"]
    return {"dataset_id": result["dataset_id"], "imported_count": result["imported_count"]}


def visible_case_ids(page) -> list[str]:
    return page.locator("#comparison-cases .comparison-case").evaluate_all(
        "cards => cards.map(card => card.querySelector('.case-title > span').textContent.trim())"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--timeout", type=int, default=30, help="等待本地网页启动的秒数")
    parser.add_argument(
        "--output",
        type=Path,
        default=ROOT / ".prompt-arena" / "regression-review-smoke",
        help="保留截图、摘要、导出文件和服务日志的仓库内目录",
    )
    args = parser.parse_args()
    try:
        from playwright.sync_api import expect, sync_playwright
    except ModuleNotFoundError:
        parser.error("缺少 Playwright，请先运行 README 中的 Playwright / Chromium 安装命令")

    output = args.output.resolve()
    if not output.is_relative_to(ROOT):
        parser.error("输出目录必须位于仓库工作区内，以保留仓库相对路径产物")
    output.mkdir(parents=True, exist_ok=True)

    evaluation_paths = [EXAMPLES / "baseline.json", EXAMPLES / "candidate.json"]
    for path in evaluation_paths:
        if not path.is_file():
            parser.error(f"找不到示例评测：{path}")
    evaluations = [json.loads(path.read_text(encoding="utf-8")) for path in evaluation_paths]
    if tuple(evaluation["id"] for evaluation in evaluations) != EXPECTED_IDS:
        parser.error("回归审查 fixture 编号与预期不符")

    model_sentinel = RequestSentinel(("127.0.0.1", 0))
    sentinel_thread = Thread(target=model_sentinel.serve_forever, daemon=True)
    sentinel_thread.start()
    server_port = free_port()
    base_url = f"http://127.0.0.1:{server_port}"
    storage = output / "results"
    config_path = output / "config.json"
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
                    "model": "offline-regression-review-smoke",
                },
                "server": {"host": "127.0.0.1", "port": server_port},
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    server_process = None
    summary = None
    try:
        for evaluation_id in EXPECTED_IDS:
            (storage / f"{evaluation_id}.json").unlink(missing_ok=True)
        server_process = start_server(config_path, output / "server-import.log")
        wait_for_server(base_url + "/", server_process, output / "server-import.log", args.timeout)
        dataset_import = import_dataset(base_url, evaluations)
        import_results = [import_evaluation(base_url, evaluation) for evaluation in evaluations]
        assert all((storage / f"{evaluation['id']}.json").is_file() for evaluation in evaluations)

        stop_server(server_process)
        server_process = None
        server_process = start_server(config_path, output / "server-restart.log")
        wait_for_server(base_url + "/", server_process, output / "server-restart.log", args.timeout)
        with urlopen(
            f"{base_url}/api/dataset-import/datasets/{dataset_import['dataset_id']}", timeout=10
        ) as response:
            persisted_dataset = json.loads(response.read())
        assert len(persisted_dataset["cases"]) == dataset_import["imported_count"]
        assert {case["id"] for case in persisted_dataset["cases"]} == EXPECTED_CASE_IDS

        page_errors = []
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            context = browser.new_context(
                viewport={"width": 1440, "height": 1100},
                accept_downloads=True,
            )
            page = context.new_page()
            page.on("pageerror", lambda error: page_errors.append(str(error)))
            page.goto(base_url + "/regression-review.html", wait_until="networkidle")
            expect(page.locator("#evaluation-count")).to_have_text("已保存 2 次评测")
            page.locator("#baseline-evaluation").select_option(EXPECTED_IDS[0])
            page.locator("#candidate-evaluation").select_option(EXPECTED_IDS[1])
            expect(page.locator("#baseline-variant")).to_have_value("基线提示词")
            expect(page.locator("#candidate-variant")).to_have_value("候选提示词")
            page.locator("#compare-button").click()

            expect(page.locator("#comparison-result")).to_be_visible()
            expect(page.locator("#comparison-meta")).to_contain_text(dataset_import["dataset_id"])
            expected_filters = {"全部": EXPECTED_CASE_IDS, **EXPECTED_BY_STATUS}
            metrics = page.locator("#comparison-summary .metric-value")
            expect(metrics).to_have_text([str(len(ids)) for ids in expected_filters.values()])
            cards = page.locator("#comparison-cases .comparison-case")
            expect(cards).to_have_count(len(EXPECTED_CASE_IDS))
            all_case_ids = visible_case_ids(page)
            assert set(all_case_ids) == EXPECTED_CASE_IDS, all_case_ids
            regression_ids = all_case_ids[:2]
            assert regression_ids == EXPECTED_BY_STATUS["退步"], regression_ids
            expect(cards.nth(0)).to_have_class(re.compile(r"\bregression\b"))
            expect(cards.nth(1)).to_have_class(re.compile(r"\bregression\b"))

            for case_id, score, answer in (
                ("仅基线存在", "缺少样本", "此评测中没有该样本。"),
                ("合成样本-缺失评分", "无法评分", "候选回答 F：尚未评分。"),
            ):
                card = cards.nth(all_case_ids.index(case_id))
                expect(card).to_have_class(re.compile(r"\bincomparable\b"))
                candidate = card.locator(".answer-column").nth(1)
                expect(candidate.locator(".score-label")).to_have_text(score)
                expect(candidate.locator(".answer-text")).to_have_text(answer)
            expect(page.locator("#regression-position")).to_have_text("1 / 2 条退步")
            page.locator("#next-regression").click()
            expect(page.locator("#regression-position")).to_have_text("2 / 2 条退步")
            expect(page.locator("#comparison-cases .active-regression .case-title > span:first-child")).to_have_text(
                "合成样本-退步-小"
            )
            page.locator("#previous-regression").click()
            expect(page.locator("#regression-position")).to_have_text("1 / 2 条退步")
            expect(page.locator("#comparison-cases .active-regression .case-title > span:first-child")).to_have_text(
                "合成样本-退步-大"
            )

            page.locator("#status-filter").select_option("全部")
            screenshot_path = output / "regression-review.png"
            page.screenshot(path=str(screenshot_path), full_page=True)
            filter_counts = {}
            for status, expected_ids in expected_filters.items():
                page.locator("#status-filter").select_option(status)
                expect(cards).to_have_count(len(expected_ids))
                ids = visible_case_ids(page)
                assert set(ids) == set(expected_ids), (status, ids)
                filter_counts[status] = len(ids)
                if status == "退步":
                    assert ids == regression_ids, ids

            page.locator("#status-filter").select_option("退步")
            expect(cards).to_have_count(2)
            assert visible_case_ids(page) == regression_ids
            with page.expect_download() as download_info:
                page.locator("#export-markdown").click()
            markdown_path = output / "regressions.md"
            download_info.value.save_as(str(markdown_path))
            markdown = markdown_path.read_text(encoding="utf-8")
            exported_case_ids = re.findall(r"^## .*? · (.+)$", markdown, flags=re.MULTILINE)
            assert exported_case_ids == regression_ids, exported_case_ids
            assert all(case_id not in markdown for case_id in EXPECTED_CASE_IDS - set(regression_ids))
            assert not page_errors, page_errors
            browser.close()

        if model_sentinel.requests:
            raise AssertionError(f"检测到意外模型服务请求：{model_sentinel.requests}")
        relative = lambda path: Path(path).resolve().relative_to(ROOT).as_posix()
        summary = {
            "fixture_ids": [evaluation["id"] for evaluation in evaluations],
            "experiment_results_imported": len(import_results),
            "experiment_results_reloaded_after_restart": True,
            "dataset_import": {
                **dataset_import,
                "reloaded_after_restart": True,
            },
            "server_restarted_with_same_storage": True,
            "comparison_counts": {
                "total": filter_counts["全部"],
                "regressions": filter_counts["退步"],
                "improvements": filter_counts["改进"],
                "unchanged": filter_counts["持平"],
                "incomparable": filter_counts["无法比较"],
            },
            "regression_sort_order": regression_ids,
            "baseline_only_sample_shown_as_missing": "仅基线存在",
            "regression_navigation": "已验证上一条与下一条退步定位",
            "filter_counts": filter_counts,
            "markdown_regression_samples_only": exported_case_ids,
            "model_request_sentinel": {
                "request_count": len(model_sentinel.requests),
                "requests": model_sentinel.requests,
                "zero_model_requests": not model_sentinel.requests,
            },
            "browser_page_errors": page_errors,
            "artifacts": {
                "summary": relative(output / "summary.json"),
                "screenshot": relative(screenshot_path),
                "markdown_export": relative(markdown_path),
                "config": relative(config_path),
                "import_server_log": relative(output / "server-import.log"),
                "restart_server_log": relative(output / "server-restart.log"),
                "stored_evaluations": [relative(storage / f"{evaluation['id']}.json") for evaluation in evaluations],
            },
        }
        (output / "summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    finally:
        stop_server(server_process)
        model_sentinel.shutdown()
        model_sentinel.server_close()
        sentinel_thread.join(timeout=2)

    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
