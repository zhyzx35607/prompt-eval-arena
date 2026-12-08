"""Storage helpers for multi-turn cases in the shared evaluation dataset."""

import json
from pathlib import Path
from typing import Any


def validate_case(case: Any) -> dict[str, Any]:
    if not isinstance(case, dict) or case.get("case_type") != "multiturn":
        raise TypeError("Case must have case_type 'multiturn'")
    for field in ("id", "system_prompt"):
        if not isinstance(case.get(field), str) or not case[field].strip():
            raise ValueError(f"Multi-turn case needs a nonempty string {field}")
    if not any(isinstance(case.get(field), str) and case[field].strip() for field in ("name", "title")):
        raise ValueError("Multi-turn case needs a nonempty string name")
    if "tags" in case and (
        not isinstance(case["tags"], list)
        or any(not isinstance(tag, str) or not tag.strip() for tag in case["tags"])
    ):
        raise ValueError("Multi-turn case tags must be a list of nonempty strings")
    turns = case.get("turns")
    if not isinstance(turns, list) or not turns:
        raise ValueError("Multi-turn case needs at least one user message")
    for index, turn in enumerate(turns, 1):
        if not isinstance(turn, dict) or not isinstance(turn.get("user"), str) or not turn["user"].strip():
            raise ValueError(f"Turn {index} needs a nonempty user message")
        if turn.get("id") is not None and (not isinstance(turn["id"], str) or not turn["id"].strip()):
            raise ValueError(f"Turn {index} id must be a nonempty string")
    return case


def list_cases(path: Path) -> list[dict[str, Any]]:
    from prompt_arena.runner import load_cases

    return [case for case in load_cases(path) if case.get("case_type") == "multiturn"]


def save_case(path: Path, case: Any) -> dict[str, Any]:
    """Add or replace a multi-turn case while preserving the other dataset rows."""
    from prompt_arena.dataset import upsert_case

    saved = dict(validate_case(case))
    return upsert_case(path, saved)


def load_examples() -> list[dict[str, Any]]:
    path = Path(__file__).with_name("examples.json")
    examples = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(examples, list):
        raise ValueError("Multi-turn examples must be a JSON list")
    return [validate_case(example) for example in examples]
