"""Collect failed evaluation answers into reusable repair datasets."""

import copy
import json
import re
import tempfile
import uuid
from pathlib import Path
from typing import Any

from prompt_arena.dataset import write_cases
from prompt_arena.runner import load_cases

_CATEGORY_LABELS = {
    "missing_detail": "缺少细节",
    "wrong_format": "格式错误",
    "unsupported_claim": "缺乏依据的说法",
}


def build_repair_cases(evaluation: dict[str, Any], reviews: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Build validated Arena cases from reviewed rows in a saved evaluation."""
    if not isinstance(evaluation, dict):
        raise TypeError("Choose a saved evaluation")
    evaluation_id = evaluation.get("id")
    if not isinstance(evaluation_id, str) or not evaluation_id:
        raise ValueError("The saved evaluation has no id")
    if not isinstance(reviews, list) or not reviews:
        raise ValueError("Select at least one reviewed answer")

    cases = []
    seen_rows = set()
    variants = evaluation.get("variants")
    if not isinstance(variants, list):
        raise TypeError("The saved evaluation has no prompt variants")

    for review in reviews:
        if not isinstance(review, dict):
            raise TypeError("Each review must be an object")
        variant_name = review.get("variant_name")
        case_id = review.get("case_id")
        expected = review.get("expected")
        if not isinstance(variant_name, str) or not variant_name.strip():
            raise ValueError("Each review needs a prompt variant")
        if not isinstance(case_id, str) or not case_id:
            raise ValueError("Each review needs an original case id")
        if not isinstance(expected, str) or not expected.strip():
            raise ValueError("Write a corrected reference answer for each review")
        identity = (variant_name, case_id)
        if identity in seen_rows:
            raise ValueError(f"Answer {variant_name!r} / {case_id!r} was reviewed more than once")
        seen_rows.add(identity)

        categories = review.get("categories")
        if (not isinstance(categories, list) or not categories
                or any(not isinstance(category, str) or not category.strip() for category in categories)):
            raise ValueError("Choose at least one nonempty failure category for each review")
        categories = list(dict.fromkeys(
            _CATEGORY_LABELS.get(category.strip(), category.strip()) for category in categories
        ))
        source_category = review.get("source_category")
        if source_category is not None and not isinstance(source_category, str):
            raise TypeError("Original error category must be text")
        source_category = source_category.strip() if isinstance(source_category, str) else ""
        added_tags = review.get("tags", [])
        if (not isinstance(added_tags, list)
                or any(not isinstance(tag, str) or not tag.strip() for tag in added_tags)):
            raise ValueError("Additional tags must be a list of nonempty tag names")
        added_tags = list(dict.fromkeys(tag.strip() for tag in added_tags))
        notes = review.get("notes", "")
        if not isinstance(notes, str):
            raise TypeError("Review notes must be text")

        variant = next((item for item in variants if isinstance(item, dict) and item.get("name") == variant_name), None)
        row = next((item for item in (variant or {}).get("rows", [])
                    if isinstance(item, dict) and item.get("case_id") == case_id), None)
        if row is None:
            raise ValueError(f"Saved answer not found for {variant_name!r} / {case_id!r}")
        if row.get("passed") is True:
            raise ValueError(f"{variant_name!r} / {case_id!r} passed and cannot be added to a repair dataset")
        if row.get("error") or not isinstance(row.get("response"), str):
            raise ValueError(f"{variant_name!r} / {case_id!r} has no saved model answer")

        original_case = row.get("case")
        if not isinstance(original_case, dict):
            original_case = {"input": row.get("input"), "tags": row.get("tags", [])}
        tags = original_case.get("tags", [])
        if not isinstance(tags, list) or any(not isinstance(tag, str) or not tag.strip() for tag in tags):
            tags = []
        category_tags = [f"failure:{_category_slug(category)}" for category in categories]
        input_value = review.get("input", row.get("input", original_case.get("input")))
        cases.append({
            "id": f"repair-{uuid.uuid4().hex[:12]}",
            "input": copy.deepcopy(input_value),
            **({"image": copy.deepcopy(original_case["image"])} if original_case.get("image") else {}),
            "expected": expected,
            "checks": [{"type": "exact", "expected": expected}],
            "tags": list(dict.fromkeys([*tags, *category_tags, *added_tags])),
            "failure_categories": categories,
            "notes": notes,
            "source": {
                "evaluation_id": evaluation_id,
                "variant": variant_name,
                "case_id": case_id,
                "observed_answer": row["response"],
                **({"error_category": source_category} if source_category else {}),
            },
        })
    return cases


def build_failure_case_pack(evaluation: dict[str, Any], selections: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Clone selected failing evaluation cases without replacing their references."""
    if not isinstance(evaluation, dict):
        raise TypeError("Choose a saved evaluation")
    evaluation_id = evaluation.get("id")
    if not isinstance(evaluation_id, str) or not evaluation_id:
        raise ValueError("The saved evaluation has no id")
    if not isinstance(selections, list) or not selections:
        raise ValueError("Select at least one failed answer")

    variants = evaluation.get("variants")
    if not isinstance(variants, list):
        raise TypeError("The saved evaluation has no prompt variants")

    cases = []
    seen_rows = set()
    for selection in selections:
        if not isinstance(selection, dict):
            raise TypeError("Each selection must be an object")
        variant_name = selection.get("variant_name")
        case_id = selection.get("case_id")
        if not isinstance(variant_name, str) or not variant_name.strip():
            raise ValueError("Each selection needs a prompt variant")
        if not isinstance(case_id, str) or not case_id:
            raise ValueError("Each selection needs an original case id")
        identity = (variant_name, case_id)
        if identity in seen_rows:
            raise ValueError(f"Answer {variant_name!r} / {case_id!r} was selected more than once")
        seen_rows.add(identity)

        variant = next((item for item in variants
                        if isinstance(item, dict) and item.get("name") == variant_name), None)
        row = next((item for item in (variant or {}).get("rows", [])
                    if isinstance(item, dict) and item.get("case_id") == case_id), None)
        if row is None:
            raise ValueError(f"Saved answer not found for {variant_name!r} / {case_id!r}")
        if row.get("error") or not isinstance(row.get("response"), str):
            raise ValueError(f"{variant_name!r} / {case_id!r} has no saved model answer")

        check_results = row.get("checks", [])
        if not isinstance(check_results, list):
            check_results = []
        failed_check = any(isinstance(check, dict) and check.get("passed") is False
                           for check in check_results)
        score = row.get("score")
        low_score = isinstance(score, (int, float)) and not isinstance(score, bool) and score < 1
        if row.get("passed") is not False and not failed_check and not low_score:
            continue

        original_case = row.get("case")
        if not isinstance(original_case, dict):
            original_case = {
                "id": case_id,
                "input": copy.deepcopy(row.get("input")),
                "expected": copy.deepcopy(row.get("expected")),
                "tags": copy.deepcopy(row.get("tags", [])),
            }
            if isinstance(original_case.get("expected"), str):
                original_case["checks"] = [{"type": "exact", "expected": original_case["expected"]}]
            else:
                raise ValueError(f"{variant_name!r} / {case_id!r} has no reusable source case")
        case = copy.deepcopy(original_case)
        case["id"] = f"failure-{uuid.uuid4().hex[:12]}"
        case["provenance"] = {
            "evaluation_id": evaluation_id,
            "variant": variant_name,
            "case_id": case_id,
            "observed_answer": row["response"],
            "checks": copy.deepcopy(check_results),
            "score": copy.deepcopy(score),
            "passed": row.get("passed"),
            "failed": True,
        }
        cases.append(case)
    return cases


def processed_lookup(directory: Path, evaluation_id: str) -> dict[tuple[str, str], list[dict[str, str]]]:
    """Index saved repair datasets that already contain a source answer.

    Keys are ``(variant_name, original_case_id)`` pairs for one experiment;
    values identify every repair dataset containing that source sample.
    """
    if not isinstance(evaluation_id, str) or not evaluation_id:
        raise ValueError("The saved evaluation has no id")
    processed: dict[tuple[str, str], list[dict[str, str]]] = {}
    for dataset in list_datasets(directory):
        try:
            saved = load_dataset(directory, dataset["id"])
        except ValueError:
            continue
        for source in saved["processed_sources"]:
            if source["evaluation_id"] != evaluation_id:
                continue
            variant = source["variant"]
            case_id = source["case_id"]
            processed.setdefault((variant, case_id), []).append({
                "dataset_id": dataset["id"],
                "dataset_name": dataset["name"],
            })
    return processed


def save_dataset(directory: Path, name: str, cases: list[dict[str, Any]]) -> dict[str, Any]:
    """Save reviewed cases as a normal JSONL Arena dataset and return its summary."""
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Give the repair dataset a name")
    if not isinstance(cases, list) or not cases:
        raise ValueError("Select at least one case for the repair dataset")

    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    slug = _name_slug(name)
    dataset_id = f"{slug}-{uuid.uuid4().hex[:8]}"
    path = dataset_path(directory, dataset_id)
    write_cases(path, cases)
    metadata = {"id": dataset_id, "name": name.strip(), "case_count": len(cases)}
    _write_metadata(_metadata_path(directory, dataset_id), metadata)
    return metadata


def list_datasets(directory: Path) -> list[dict[str, Any]]:
    """List saved failure-workbench JSONL datasets."""
    directory = Path(directory)
    if not directory.is_dir():
        return []
    datasets = []
    for path in directory.glob("*.jsonl"):
        dataset_id = path.stem
        if not _valid_dataset_id(dataset_id):
            continue
        metadata_path = _metadata_path(directory, dataset_id)
        try:
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            if metadata.get("id") != dataset_id or not isinstance(metadata.get("name"), str):
                continue
            cases = load_cases(path)
        except (OSError, ValueError, json.JSONDecodeError, AttributeError):
            continue
        datasets.append({
            "id": dataset_id,
            "name": metadata["name"],
            "case_count": len(cases),
            "processed_sources": _processed_sources(cases),
        })
    return sorted(datasets, key=lambda item: item["name"].casefold())


def load_dataset(directory: Path, dataset_id: str) -> dict[str, Any]:
    """Load a saved dataset and its cases for review, export, or evaluation."""
    path = dataset_path(directory, dataset_id)
    metadata_path = _metadata_path(Path(directory), dataset_id)
    if not path.is_file() or not metadata_path.is_file():
        raise ValueError(f"Repair dataset not found: {dataset_id}")
    try:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        raise ValueError(f"Repair dataset metadata is invalid: {dataset_id}") from None
    if metadata.get("id") != dataset_id or not isinstance(metadata.get("name"), str):
        raise ValueError(f"Repair dataset metadata is invalid: {dataset_id}")
    cases = load_cases(path)
    return {
        "id": dataset_id,
        "name": metadata["name"],
        "case_count": len(cases),
        "cases": cases,
        "processed_sources": _processed_sources(cases),
    }


def _processed_sources(cases: list[dict[str, Any]]) -> list[dict[str, str]]:
    sources = []
    seen = set()
    for case in cases:
        for field in ("source", "provenance"):
            source = case.get(field)
            if not isinstance(source, dict):
                continue
            evaluation_id = source.get("evaluation_id")
            variant = source.get("variant")
            case_id = source.get("case_id")
            identity = (evaluation_id, variant, case_id)
            if (not all(isinstance(value, str) and value.strip() for value in identity)
                    or identity in seen):
                continue
            seen.add(identity)
            sources.append({
                "evaluation_id": evaluation_id,
                "variant": variant,
                "case_id": case_id,
            })
    return sources


def dataset_path(directory: Path, dataset_id: str) -> Path:
    """Return the JSONL path for a validated failure-workbench dataset id."""
    if not isinstance(dataset_id, str) or not _valid_dataset_id(dataset_id):
        raise ValueError("Invalid repair dataset id")
    return Path(directory) / f"{dataset_id}.jsonl"


def _category_slug(category: str) -> str:
    slug = re.sub(r"[\W_]+", "-", category.casefold(), flags=re.UNICODE).strip("-")
    return slug or "other"


def _name_slug(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.casefold()).strip("-")
    return slug[:48].strip("-") or "repair-dataset"


def _valid_dataset_id(dataset_id: str) -> bool:
    return re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*-[a-f0-9]{8}", dataset_id) is not None


def _metadata_path(directory: Path, dataset_id: str) -> Path:
    return Path(directory) / f"{dataset_id}.meta.json"


def _write_metadata(path: Path, metadata: dict[str, Any]) -> None:
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent,
                                     prefix=f".{path.name}.", suffix=".tmp", delete=False) as pending_file:
        pending = Path(pending_file.name)
        json.dump(metadata, pending_file, ensure_ascii=False)
        pending_file.write("\n")
    try:
        pending.replace(path)
    finally:
        pending.unlink(missing_ok=True)


__all__ = [
    "build_failure_case_pack",
    "build_repair_cases",
    "dataset_path",
    "list_datasets",
    "load_dataset",
    "processed_lookup",
    "save_dataset",
]
