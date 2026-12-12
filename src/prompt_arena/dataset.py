"""JSONL dataset editing helpers used by the browser and command line."""

import json
from pathlib import Path
import tempfile
from threading import RLock
from typing import Any
import uuid

_CASE_DATASET_LOCK = RLock()


def write_cases(path: Path, cases: list[dict[str, Any]]) -> None:
    """Write a validated JSONL dataset atomically."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent,
                                     prefix=f".{path.name}.", suffix=".tmp", delete=False) as pending_file:
        pending = Path(pending_file.name)
        for case in cases:
            pending_file.write(json.dumps(case, ensure_ascii=False) + "\n")
    try:
        from .runner import load_cases

        load_cases(pending)
        pending.replace(path)
    finally:
        pending.unlink(missing_ok=True)


def upsert_case(path: Path, case: dict[str, Any]) -> dict[str, Any]:
    """Append a case or replace the case with the same id, then persist JSONL."""
    if not isinstance(case, dict) or not isinstance(case.get("id"), str) or not case["id"].strip():
        raise ValueError("A case needs a nonempty string id")
    from .runner import load_cases

    with _CASE_DATASET_LOCK:
        cases = load_cases(path) if path.is_file() else []
        replacement = dict(case)
        for index, existing in enumerate(cases):
            if existing["id"] == replacement["id"]:
                cases[index] = replacement
                break
        else:
            cases.append(replacement)
        write_cases(path, cases)
        return replacement


def add_case(path: Path, case: dict[str, Any]) -> dict[str, Any]:
    """Append a new case and refuse to replace an existing id."""
    if not isinstance(case, dict) or not isinstance(case.get("id"), str) or not case["id"].strip():
        raise ValueError("A case needs a nonempty string id")
    from .runner import load_cases

    with _CASE_DATASET_LOCK:
        cases = load_cases(path) if path.is_file() else []
        if any(existing["id"] == case["id"] for existing in cases):
            raise ValueError(f"Case id {case['id']!r} already exists")
        saved = dict(case)
        write_cases(path, [*cases, saved])
        return saved


def add_cases(path: Path, new_cases: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Append multiple cases atomically and refuse to replace existing ids."""
    if not isinstance(new_cases, list):
        raise ValueError("Cases must be a list")
    from .runner import load_cases

    with _CASE_DATASET_LOCK:
        cases = load_cases(path) if path.is_file() else []
        occupied_ids = {case["id"] for case in cases}
        additions = []
        for case in new_cases:
            if not isinstance(case, dict) or not isinstance(case.get("id"), str) or not case["id"].strip():
                raise ValueError("A case needs a nonempty string id")
            if case["id"] in occupied_ids:
                raise ValueError(f"Case id {case['id']!r} already exists")
            occupied_ids.add(case["id"])
            additions.append(dict(case))
        if additions:
            write_cases(path, [*cases, *additions])
        return additions


def clone_result_case(evaluation: dict[str, Any], evaluation_id: str, variant_name: str,
                      row: dict[str, Any], tags: list[str] | None = None) -> dict[str, Any]:
    """Turn one saved model response into a separate editable evaluation case."""
    import copy

    if not isinstance(evaluation, dict):
        raise ValueError("Evaluation not found")
    if evaluation.get("id") and evaluation["id"] != evaluation_id:
        raise ValueError("Evaluation id does not match the saved result")
    saved_variant = next((variant for variant in evaluation.get("variants", [])
                          if variant.get("name") == variant_name), None)
    if saved_variant is None or row not in saved_variant.get("rows", []):
        raise ValueError("Choose a response from the selected saved prompt variant")
    if row.get("error") or not isinstance(row.get("response"), str):
        raise ValueError("Only a saved model response can be added to the dataset")
    if not isinstance(variant_name, str) or not variant_name.strip():
        raise ValueError("Choose a prompt variant for the saved response")
    source_case_id = row.get("case_id")
    if not isinstance(source_case_id, str) or not source_case_id:
        raise ValueError("The saved response has no source case id")
    if not isinstance(evaluation_id, str) or not evaluation_id:
        raise ValueError("The saved response has no evaluation id")
    if tags is None:
        tags = []
    if not isinstance(tags, list) or any(not isinstance(tag, str) or not tag.strip() for tag in tags):
        raise ValueError("tags must be a list of nonempty tag names")
    tags = list(dict.fromkeys(tag.strip() for tag in tags))
    response = row["response"]
    return {
        "id": f"response-{uuid.uuid4().hex[:12]}",
        "input": copy.deepcopy(row.get("input")),
        **({"image": copy.deepcopy(row["case"]["image"])}
           if isinstance(row.get("case"), dict) and row["case"].get("image") else {}),
        "expected": response,
        "checks": [{"type": "exact", "expected": response}],
        "tags": tags,
        "source": {
            "evaluation_id": evaluation_id,
            "variant": variant_name,
            "case_id": source_case_id,
        },
    }
