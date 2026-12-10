"""运行真实多样本评测，并通过浏览器保存审阅结论、核对 CSV。"""

import csv
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
import uuid
from urllib.error import URLError
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


def free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def wait_for_server(url: str, process: subprocess.Popen, log_path: Path) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"审阅台服务提前退出，详见 {log_path}")
        try:
            with urlopen(url, timeout=1):
                return
        except (OSError, URLError):
            time.sleep(0.2)
    raise TimeoutError(f"等待审阅台服务启动超时，详见 {log_path}")


def main() -> None:
    from prompt_arena.cli import ChineseArgumentParser

    parser = ChineseArgumentParser(description="真实评测与审阅台浏览器烟测。需要可用的 OpenAI-compatible API 密钥和 Playwright Chromium。")
    parser.add_argument("--output", type=Path, default=ROOT / ".prompt-arena" / "review-board-smoke", help="评测结果与导出文件保存目录")
    parser.add_argument("--case-count", type=int, default=3, help="实际运行的案例数，至少为 2，默认 3")
    parser.add_argument("--model", default="", help="服务支持的模型名称，默认使用 OPENAI_MODEL")
    parser.add_argument("--cli-python", type=Path, default=Path(sys.executable), help="运行评测服务 CLI 的 Python，可与浏览器烟测环境分开")
    args = parser.parse_args()
    if args.case_count < 3:
        parser.error("案例数至少为 3，才能完成 A、B 和持平三种偏好选择")
    if not os.environ.get("OPENAI_API_KEY"):
        parser.error("需要先设置 OPENAI_API_KEY")
    try:
        from playwright.sync_api import expect, sync_playwright
    except ModuleNotFoundError:
        parser.error("缺少 Playwright，请先运行：uv run --with playwright python -m playwright install chromium")

    output = args.output.resolve()
    if ROOT not in output.parents:
        parser.error("烟测输出目录必须位于仓库目录内")
    output.mkdir(parents=True, exist_ok=True)
    cases_path = ROOT / "examples" / "cases" / "extraction.jsonl"
    with cases_path.open(encoding="utf-8") as cases_file:
        cases = [json.loads(line) for line in cases_file if line.strip() and not line.lstrip().startswith("#")]
    cases = cases[:args.case_count]
    if len(cases) < 2:
        parser.error("示例数据集至少需要两个案例")

    run_id = str(uuid.uuid4())
    run_dir = output / run_id
    results_dir = run_dir / "results"
    results_dir.mkdir(parents=True)
    port = free_port()
    config_path = run_dir / "prompt-arena.yaml"
    config_path.write_text(
        "\n".join((
            f"cases: {json.dumps(str(cases_path))}",
            f"templates_dir: {json.dumps(str(ROOT / 'examples' / 'templates'))}",
            f"storage_dir: {json.dumps(str(results_dir))}",
            "provider:",
            "  type: openai-compatible",
            "  base_url: ${OPENAI_BASE_URL:-https://api.openai.com/v1}",
            "  model: ${OPENAI_MODEL:-gpt-4o-mini}",
            "  api_key: ${OPENAI_API_KEY}",
            "  temperature: 0",
            "  timeout: 120",
            "server:",
            "  host: 127.0.0.1",
            f"  port: {port}",
            "",
        )),
        encoding="utf-8",
    )

    env = os.environ.copy()
    if args.model.strip():
        env["OPENAI_MODEL"] = args.model.strip()
    env["PYTHONPATH"] = str(ROOT / "src") + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    cli_python = str(args.cli_python.absolute())
    command = [cli_python, "-m", "prompt_arena.cli", "run", "--config", str(config_path)]
    for template in ("Extract Careful", "Extract Concise"):
        command.extend(("--template", template))
    for case in cases:
        command.extend(("--case-id", case["id"]))
    completed = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True)
    if completed.returncode:
        raise RuntimeError("真实评测未成功。请检查 API 配置和模型可用性。")
    result = json.loads(completed.stdout)
    evaluation_id = result["evaluation_id"]
    evaluation = json.loads((results_dir / f"{evaluation_id}.json").read_text(encoding="utf-8"))
    if result["case_count"] != len(cases) or len(evaluation["variants"]) != 2:
        raise AssertionError("真实评测的案例数或提示词版本数不符合预期")
    for variant in evaluation["variants"]:
        if any(row.get("error") or not row.get("response", "").strip() for row in variant["rows"]):
            raise AssertionError(f"版本 {variant['name']} 存在请求失败或空回答")

    server_log = run_dir / "server.log"
    with server_log.open("wb") as log_file:
        server = subprocess.Popen(
            [cli_python, "-m", "prompt_arena.cli", "serve", "--config", str(config_path)],
            cwd=ROOT,
            env=env,
            stdout=log_file,
            stderr=subprocess.STDOUT,
        )
        try:
            base_url = f"http://127.0.0.1:{port}"
            wait_for_server(base_url + "/", server, server_log)
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                try:
                    page = browser.new_page(accept_downloads=True)
                    page_errors = []
                    page.on("pageerror", lambda error: page_errors.append(str(error)))
                    page.goto(f"{base_url}/review-board.html?evaluation_id={evaluation_id}", wait_until="networkidle")
                    expect(page.locator("body")).to_contain_text("并排审阅")
                    expect(page.locator("#review-evaluation")).to_have_value(evaluation_id)
                    expect(page.locator("#review-case-list [data-case-id]")).to_have_count(len(cases))

                    different_ids = page.locator("#review-case-list [data-case-id]").evaluate_all(
                        "nodes => nodes.filter(node => node.querySelector('.review-case-score-gap')?.dataset.different === 'true').map(node => node.dataset.caseId)"
                    )
                    page.locator("#review-score-filter").select_option("different")
                    filtered_ids = page.locator("#review-case-list [data-case-id]").evaluate_all(
                        "nodes => nodes.map(node => node.dataset.caseId)"
                    )
                    if set(filtered_ids) != set(different_ids):
                        raise AssertionError("评分差异筛选结果与样本列表中的分差标识不一致")
                    page.locator("#review-score-filter").select_option("all")
                    expect(page.locator("#review-case-list [data-case-id]")).to_have_count(len(cases))

                    expect(page.locator("#review-detail .review-context-block")).to_have_count(2)
                    expect(page.locator("#review-detail .review-answer-card")).to_have_count(2)
                    expect(page.locator("#review-detail .review-answer-body").nth(0)).not_to_be_empty()
                    expect(page.locator("#review-detail .review-answer-body").nth(1)).not_to_be_empty()
                    expect(page.locator("#review-detail .review-answer-score")).to_have_count(2)

                    preference_choices = ("a", "b", "tie")
                    preference_case_ids = {}
                    recorded_choices = []
                    for index, choice in enumerate(preference_choices):
                        selected_case = page.locator("#review-detail .review-sample h2").inner_text()
                        preference_case_ids[choice] = selected_case
                        page.locator(f'[data-preference="{choice}"]').click()
                        expect(page.locator("#review-message")).to_contain_text("已记录")
                        recorded_choices.append(choice)
                        expected_counts = {name: recorded_choices.count(name) for name in ("a", "b", "tie")}
                        for key, expected_count in expected_counts.items():
                            expect(page.locator(f"#preference-{key}-count")).to_have_text(str(expected_count))
                        expect(page.locator("#preference-pending-count")).to_have_text(str(len(cases) - index - 1))
                        if index < len(preference_choices) - 1:
                            next_case = page.locator("#review-detail .review-sample h2").inner_text()
                            if next_case == selected_case:
                                raise AssertionError("记录偏好后没有自动打开下一条待选样本")

                    page.reload(wait_until="networkidle")
                    for key, expected_count in {"a": 1, "b": 1, "tie": 1}.items():
                        expect(page.locator(f"#preference-{key}-count")).to_have_text(str(expected_count))
                    expect(page.locator("#preference-pending-count")).to_have_text(str(len(cases) - 3))
                    with urlopen(f"{base_url}/api/review-board/evaluations/{evaluation_id}") as response:
                        saved_review = json.loads(response.read())
                    saved_preferences = {item["case_id"]: item["choice"] for item in saved_review["preferences"]}
                    if any(saved_preferences.get(case_id) != choice for choice, case_id in preference_case_ids.items()):
                        raise AssertionError("刷新后服务端未保留三条人工偏好")
                    if saved_review["preference_summary"] != {"a": 1, "b": 1, "tie": 1, "total": 3}:
                        raise AssertionError("服务端人工偏好汇总与页面统计不一致")

                    export_path = run_dir / "review-board.csv"
                    with page.expect_download() as download_info:
                        page.locator("#export-review").click()
                    download_info.value.save_as(export_path)
                    if page_errors:
                        raise AssertionError(f"页面脚本错误：{page_errors}")
                finally:
                    browser.close()

            with export_path.open(encoding="utf-8-sig", newline="") as csv_file:
                rows = list(csv.DictReader(csv_file))
            if len(rows) != len(cases):
                raise AssertionError(f"CSV 应包含 {len(cases)} 个样本，实际为 {len(rows)} 个")
            expected_ids = {case["id"] for case in cases}
            if {row.get("样本编号") for row in rows} != expected_ids:
                raise AssertionError("CSV 样本编号与本次实际评测不一致")
            answer_columns = [name for name in rows[0] if name.endswith("回答")]
            score_columns = [name for name in rows[0] if name.endswith("得分")]
            delta_columns = [name for name in rows[0] if name.endswith("分差")]
            if len(answer_columns) != 2 or len(score_columns) != 2 or len(delta_columns) != 2:
                raise AssertionError("CSV 未包含两个提示词版本的回答、得分与分差")
            if any(not row.get(column, "").strip() for row in rows for column in answer_columns):
                raise AssertionError("CSV 存在空的模型回答")
            if any(row.get(column, "") == "" for row in rows for column in score_columns + delta_columns):
                raise AssertionError("CSV 存在缺失的评分或分差")
            print(json.dumps({
                "evaluation_id": evaluation_id,
                "model": result["model"],
                "case_count": len(cases),
                "preference_choices": preference_case_ids,
                "csv_path": str(export_path),
                "csv_rows_verified": len(rows),
            }, ensure_ascii=False, indent=2))
            if page_errors:
                raise AssertionError(f"页面脚本错误：{page_errors}")
        finally:
            server.terminate()
            try:
                server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait(timeout=5)


if __name__ == "__main__":
    main()
