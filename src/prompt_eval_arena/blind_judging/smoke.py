"""Run the credential-free blind-judging browser smoke against the shipped example."""

import argparse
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

import yaml
from playwright.sync_api import expect, sync_playwright


ROOT = Path(__file__).resolve().parents[3]
DEFAULT_SAMPLE = ROOT / "examples/blind_judging/3f91b27a-6d2f-47ce-82f8-1b8dbcc3a641.json"
CRITERIA = ("correctness", "usefulness", "preference")


def free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def wait_for_server(process: subprocess.Popen, base_url: str, log_path: Path) -> None:
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f"Prompt Arena exited during startup. See {log_path}")
        try:
            with urlopen(f"{base_url}/api/evaluations", timeout=1) as response:
                if response.status == 200:
                    return
        except (OSError, URLError):
            time.sleep(0.1)
    raise RuntimeError(f"Prompt Arena did not start at {base_url}. See {log_path}")


def stop_server(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def load_session(page, base_url: str, evaluation_id: str) -> dict:
    response = page.request.get(
        f"{base_url}/api/evaluations/{evaluation_id}/blind-judging"
    )
    assert response.ok, response.text()
    value = response.json()
    assert value.get("available") is True, value
    assert value.get("session"), value
    return value["session"]


def select_saved_evaluation(page, evaluation_id: str) -> None:
    option = page.locator(f'#saved-evaluation option[value="{evaluation_id}"]')
    expect(option).to_be_attached()
    page.locator("#saved-evaluation").select_option(evaluation_id)


def click_vote(page, choice: str) -> None:
    with page.expect_response(
        lambda response: response.request.method == "POST" and "/votes" in response.url
    ) as response_info:
        page.locator(f"#blind-{choice}").click()
    response = response_info.value
    assert response.status == 200, response.text()


def cast_remaining_votes(page, session: dict, criterion: str) -> None:
    total = len(session["comparisons"])
    already_voted = sum(1 for vote in session["votes"] if vote["criterion"] == criterion)
    page.locator("#blind-criterion").select_option(criterion)
    for index in range(total - already_voted):
        if criterion == "usefulness" and index == 0:
            choice = "skip"
        elif criterion == "preference" and index == 0:
            choice = "tie"
        elif criterion == "correctness" and index == 0:
            choice = "right"
        else:
            choice = "left" if index % 2 == 0 else "right"
        click_vote(page, choice)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sample", type=Path, default=DEFAULT_SAMPLE)
    parser.add_argument("--output", type=Path, default=ROOT / ".prompt-arena/blind-judging-smoke")
    args = parser.parse_args()

    sample_path = args.sample.resolve()
    output = args.output.resolve()
    if not sample_path.is_file():
        parser.error(f"Saved-run example not found: {sample_path}")
    sample = json.loads(sample_path.read_text(encoding="utf-8"))
    evaluation_id = sample["id"]
    variant_names = [variant["name"] for variant in sample["variants"]]
    if len(variant_names) < 2:
        parser.error("The saved-run example must contain at least two variants")

    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="runtime-", dir=output) as runtime_name:
        runtime = Path(runtime_name)
        results = runtime / "results"
        results.mkdir()
        (results / f"{evaluation_id}.json").write_text(
            json.dumps(sample, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )

        config_path = runtime / "config.yaml"
        config = {
            "cases": str((ROOT / "examples/cases/extraction.jsonl").resolve()),
            "templates_dir": str((ROOT / "examples/templates").resolve()),
            "storage_dir": str(results.resolve()),
            "provider": {"type": "ollama", "base_url": "http://127.0.0.1:1", "model": "unused-smoke-provider"},
            "server": {"host": "127.0.0.1", "port": free_port()},
        }
        config_path.write_text(yaml.safe_dump(config), encoding="utf-8")
        base_url = f"http://127.0.0.1:{config['server']['port']}"
        log_path = output / "server.log"
        log_file = log_path.open("w", encoding="utf-8")

        def start_server() -> subprocess.Popen:
            process = subprocess.Popen(
                [sys.executable, "-m", "prompt_arena.cli", "serve", "--config", str(config_path)],
                cwd=ROOT,
                env=os.environ.copy(),
                stdout=log_file,
                stderr=subprocess.STDOUT,
            )
            wait_for_server(process, base_url, log_path)
            return process

        process = start_server()
        summary = {"evaluation_id": evaluation_id, "variants": variant_names}
        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                page = browser.new_page(accept_downloads=True)
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(base_url)
                select_saved_evaluation(page, evaluation_id)
                expect(page.locator("#blind-saved-evaluation")).to_be_visible()
                page.locator("#blind-saved-evaluation").click()
                expect(page.locator("#blind-section")).to_be_visible()

                session = load_session(page, base_url, evaluation_id)
                session_id = session["id"]
                comparison_count = len(session["comparisons"])
                assert comparison_count > 0, "No answer comparisons were created"
                before_reveal = page.locator("#blind-section").inner_text()
                hidden_identities = [
                    *variant_names,
                    *(variant.get("template", "") for variant in sample["variants"]),
                    sample.get("model", ""),
                    sample.get("provider", ""),
                ]
                for identity in hidden_identities:
                    if not identity:
                        continue
                    assert identity not in before_reveal, f"Identity leaked before reveal: {identity}"

                page.locator("#blind-criterion").select_option("correctness")
                click_vote(page, "left")
                persisted = load_session(page, base_url, evaluation_id)
                assert persisted["id"] == session_id
                assert any(vote["criterion"] == "correctness" for vote in persisted["votes"])
                summary["votes_before_restart"] = len(persisted["votes"])

                stop_server(process)
                process = start_server()
                page.goto(base_url)
                select_saved_evaluation(page, evaluation_id)
                expect(page.locator("#blind-saved-evaluation")).to_be_visible()
                expect(page.locator("#blind-saved-evaluation")).to_have_text("继续盲审")
                page.locator("#blind-saved-evaluation").click()
                expect(page.locator("#blind-section")).to_be_visible()
                resumed = load_session(page, base_url, evaluation_id)
                assert resumed["id"] == session_id, "The interrupted session did not resume"
                assert len(resumed["votes"]) == summary["votes_before_restart"]
                summary["resumed_after_restart"] = True

                for criterion in CRITERIA:
                    current = load_session(page, base_url, evaluation_id)
                    cast_remaining_votes(page, current, criterion)
                completed = load_session(page, base_url, evaluation_id)
                expected_votes = comparison_count * len(CRITERIA)
                assert len(completed["votes"]) == expected_votes, completed["votes"]
                assert any(vote["choice"] == "tie" for vote in completed["votes"])
                assert any(vote["choice"] == "skip" for vote in completed["votes"])

                page.locator("#blind-reveal").click()
                expect(page.locator("#blind-section")).to_contain_text(variant_names[0])
                revealed = load_session(page, base_url, evaluation_id)
                after_reveal = page.locator("#blind-section").inner_text()
                assert all(identity in after_reveal for identity in variant_names)
                if comparison_count > 1:
                    left_identities = {item["left"]["name"] for item in revealed["comparisons"]}
                    assert len(left_identities) > 1, "Answer placement did not vary across comparisons"
                summary.update(revealed=True, comparisons=comparison_count, votes=len(completed["votes"]))

                with page.expect_download() as vote_download:
                    page.locator("#blind-votes-export").click()
                vote_download.value.save_as(output / "votes.json")
                with page.expect_download() as report_download:
                    page.locator("#blind-report-export").click()
                report_download.value.save_as(output / "report.html")
                vote_export = json.loads((output / "votes.json").read_text(encoding="utf-8"))
                report_html = (output / "report.html").read_text(encoding="utf-8")
                assert len(vote_export["votes"]) == expected_votes
                assert all(identity in report_html for identity in variant_names)
                assert all(label in report_html for label in ("正确性", "实用性", "偏好"))
                assert "比较数" in report_html and "平局" in report_html
                summary["exports"] = [str(output / "votes.json"), str(output / "report.html")]
                assert not errors, errors
                summary["browser_errors"] = errors
                browser.close()
        finally:
            stop_server(process)
            log_file.close()

    (output / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
