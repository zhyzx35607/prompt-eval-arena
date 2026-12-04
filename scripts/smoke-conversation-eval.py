"""Run the installed prompt-eval command and verify its real saved transcript."""

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from prompt_arena.server import load_config


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=ROOT / "examples/ollama.yaml",
                        help="provider configuration file")
    parser.add_argument("--dataset", type=Path, default=ROOT / "examples/conversation_eval/instruction_following.json",
                        help="conversation dataset")
    parser.add_argument("--model", default=os.environ.get("ARENA_TEST_MODEL", ""),
                        help="real configured provider model; defaults to ARENA_TEST_MODEL or provider.model")
    parser.add_argument("--app-url", default=os.environ.get("PROMPT_ARENA_URL", "http://127.0.0.1:8000"),
                        help="running Prompt Arena URL used to reopen the saved transcript")
    args = parser.parse_args()
    if not args.config.is_file():
        parser.error(f"config file not found: {args.config}")
    config, _ = load_config(args.config.resolve())
    model = args.model.strip() or str(config["provider"].get("model", "")).strip()
    if not model:
        parser.error("provide --model, set ARENA_TEST_MODEL, or configure provider.model")
    executable = shutil.which("prompt-eval")
    if executable:
        command = [executable]
    elif shutil.which("uv"):
        command = [shutil.which("uv"), "run", "prompt-eval"]
    else:
        parser.error("prompt-eval is not installed; install the project or run `uv sync`")

    run = subprocess.run(
        [*command, "conversations", "run", "--config", str(args.config.resolve()),
         "--dataset", str(args.dataset.resolve()), "--model", model],
        cwd=ROOT, check=True, capture_output=True, text=True,
    )
    summary = json.loads(run.stdout)
    if summary["provider_errors"]:
        raise RuntimeError("Configured provider request failed: " + "; ".join(summary["provider_errors"]))
    transcript_path = config["storage_path"] / f"{summary['run_id']}.json"
    transcript = json.loads(transcript_path.read_text(encoding="utf-8"))
    if transcript["id"] != summary["run_id"]:
        raise RuntimeError("Saved transcript id does not match the CLI result")

    for candidate in transcript["candidates"]:
        turns = candidate["turns"]
        if len(turns) != 3:
            raise RuntimeError(f"{candidate['name']} did not save every scripted turn")
        for index, turn in enumerate(turns):
            if turn.get("error") or not turn.get("response", "").strip():
                raise RuntimeError(f"{candidate['name']} turn {index + 1} failed: {turn.get('error', 'empty response')}")
            if index:
                history = turn["history"]
                previous = turns[index - 1]["response"]
                if {"role": "assistant", "content": previous} not in history:
                    raise RuntimeError(f"{candidate['name']} turn {index + 1} omitted the actual prior assistant reply")
                earlier_user = transcript["turns"][0]["user"]
                if not any(message == {"role": "user", "content": earlier_user} for message in history):
                    raise RuntimeError(f"{candidate['name']} turn {index + 1} omitted the fact-introducing request")
        if candidate["name"] == "Remember earlier facts":
            recall = turns[1]
            if not recall["passed"] or "Harbor Station" not in recall["response"]:
                raise RuntimeError("The memory candidate did not recall Harbor Station in its later answer")

    app_url = args.app_url.rstrip("/")
    try:
        with urlopen(f"{app_url}/api/conversation-runs/{summary['run_id']}", timeout=5) as response:
            reopened = json.loads(response.read())
        with urlopen(app_url, timeout=5) as response:
            page = response.read().decode("utf-8")
    except URLError as error:
        raise RuntimeError(f"Could not reopen the saved transcript in Prompt Arena at {app_url}: {error}") from None
    if reopened.get("id") != summary["run_id"] or "Conversation" not in page:
        raise RuntimeError("Prompt Arena did not return the saved conversation and its web workspace")
    print(json.dumps({
        "run_id": summary["run_id"], "model": transcript["model"],
        "candidate_count": transcript["candidate_count"], "turn_count": transcript["turn_count"],
        "transcript": str(transcript_path), "web_app_transcript": f"{app_url}/api/conversation-runs/{summary['run_id']}",
        "leaderboard": transcript["leaderboard"],
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
