"""Run the bundled multi-turn example against the configured live model."""

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from prompt_arena.runner import ConversationRunner
from prompt_arena.server import load_config


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", default=os.environ.get("ARENA_TEST_MODEL", ""),
                        help="configured provider model (defaults to ARENA_TEST_MODEL)")
    parser.add_argument("--config", type=Path, default=ROOT / "examples/ollama.yaml",
                        help="provider configuration file")
    args = parser.parse_args()
    if not args.model.strip():
        parser.error("provide --model or set ARENA_TEST_MODEL to a real configured model")
    config_path = args.config.resolve()
    if not config_path.is_file():
        parser.error(f"config file not found: {config_path}; pass --config with a provider config")

    os.chdir(ROOT)
    config, _ = load_config(config_path)
    config["provider"]["model"] = args.model.strip()
    spec_path = Path(__file__).with_name("preference_correction.json")
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    storage_dir = config["storage_path"] / "conversation_runs"
    runner = ConversationRunner(config, storage_dir)
    result = runner.run(spec)

    candidates = result["candidates"]
    if len(candidates) != 2:
        raise RuntimeError(f"Expected two candidate results, got {len(candidates)}")
    if result["turns"] != spec["turns"]:
        raise RuntimeError("Saved conversation turns changed their input order or checks")
    for candidate_index, candidate in enumerate(candidates):
        other = candidates[1 - candidate_index]
        if len(candidate["turns"]) != len(result["turns"]):
            raise RuntimeError(f"{candidate['name']} did not complete every conversation turn")
        prior_assistant = None
        for index, turn in enumerate(candidate["turns"]):
            if turn.get("error") or not turn.get("response", "").strip():
                raise RuntimeError(f"{candidate['name']} turn {index + 1} failed: {turn.get('error', 'empty response')}")
            history = turn["history"]
            if history[0] != {"role": "system", "content": candidate["system_prompt"]}:
                raise RuntimeError(f"{candidate['name']} turn {index + 1} has the wrong system prompt in its history")
            roles = ["system", *(role for _ in range(index + 1) for role in ("user", "assistant"))]
            if [message["role"] for message in history] != roles:
                raise RuntimeError(f"{candidate['name']} turn {index + 1} has an incomplete or misordered history")
            if any(message == {"role": "system", "content": other["system_prompt"]} for message in history):
                raise RuntimeError(f"{candidate['name']} history contains another candidate's system prompt")
            if index:
                expected = {"role": "assistant", "content": prior_assistant}
                if history[-3] != expected:
                    raise RuntimeError(f"{candidate['name']} turn {index + 1} omitted its preceding assistant reply")
            if history[-1] != {"role": "assistant", "content": turn["response"]}:
                raise RuntimeError(f"{candidate['name']} turn {index + 1} history does not end with its actual reply")
            prior_assistant = turn["response"]

    transcript_path = storage_dir / f"{result['id']}.json"
    if not transcript_path.is_file():
        raise RuntimeError(f"Saved transcript not found: {transcript_path}")
    saved = json.loads(transcript_path.read_text(encoding="utf-8"))
    if saved["id"] != result["id"] or saved["candidates"] != candidates:
        raise RuntimeError("Saved transcript did not preserve both candidate conversation histories")
    print(json.dumps({"run_id": result["id"], "model": result["model"],
                      "candidate_count": len(candidates), "turn_count": len(result["turns"]),
                      "transcript": str(transcript_path), "leaderboard": result["leaderboard"]},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
