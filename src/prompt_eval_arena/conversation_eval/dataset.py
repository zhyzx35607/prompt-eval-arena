"""Read editable JSON or YAML conversation evaluation datasets."""

import re
from pathlib import Path
from typing import Any

import yaml

from prompt_arena.scoring import score_response


def load_dataset(path: Path) -> dict[str, Any]:
    """Load and validate a sequence of user turns, checks, prompt candidates, and rubrics."""
    try:
        with Path(path).open(encoding="utf-8") as source:
            dataset = yaml.safe_load(source)
    except yaml.YAMLError as error:
        raise ValueError(f"Invalid conversation dataset at {path}: {error}") from None
    if not isinstance(dataset, dict):
        raise TypeError("Conversation dataset must be a mapping")
    for field in ("id", "title"):
        if not isinstance(dataset.get(field), str) or not dataset[field].strip():
            raise ValueError(f"Conversation dataset needs a nonempty string {field}")
    if dataset.get("judge_rubric") is not None and (
        not isinstance(dataset["judge_rubric"], str) or not dataset["judge_rubric"].strip()
    ):
        raise ValueError("judge_rubric must be a nonempty string")

    turns = dataset.get("turns")
    if not isinstance(turns, list) or not turns:
        raise ValueError("Conversation dataset needs at least one turn")
    for index, turn in enumerate(turns, 1):
        if not isinstance(turn, dict) or not isinstance(turn.get("user"), str) or not turn["user"].strip():
            raise ValueError(f"Turn {index} needs a nonempty user message")
        if turn.get("id") is not None and (not isinstance(turn["id"], str) or not turn["id"].strip()):
            raise ValueError(f"Turn {index} id must be a nonempty string")
        if turn.get("rubric") is not None and (
            not isinstance(turn["rubric"], str) or not turn["rubric"].strip()
        ):
            raise ValueError(f"Turn {index} rubric must be a nonempty string")
        checks = turn.get("checks")
        if not isinstance(checks, list) or not checks:
            raise ValueError(f"Turn {index} needs at least one objective check")
        try:
            score_response("", checks)
        except (ValueError, KeyError, TypeError, AttributeError, re.error) as error:
            raise ValueError(f"Turn {index} has an invalid check: {error}") from None

    candidates = dataset.get("candidates")
    if not isinstance(candidates, list) or not candidates:
        raise ValueError("Conversation dataset needs at least one candidate")
    for candidate in candidates:
        if not isinstance(candidate, dict) or any(
            not isinstance(candidate.get(field), str) or not candidate[field].strip()
            for field in ("name", "system_prompt")
        ):
            raise ValueError("Each candidate needs a name and system_prompt")
        if candidate.get("model") is not None and (
            not isinstance(candidate["model"], str) or not candidate["model"].strip()
        ):
            raise ValueError(f"Candidate {candidate['name']!r} model must be a nonempty string")
    if len({candidate["name"].strip() for candidate in candidates}) != len(candidates):
        raise ValueError("Give each candidate a different name")
    return dataset
