"""Filter and sample existing evaluation cases for human review."""

from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import math
from pathlib import Path
import random
from typing import Any

from prompt_eval_arena.failure_workbench import load_dataset, save_dataset

_UNASSIGNED = "__unassigned"


def preview_sample(
    cases: list[dict[str, Any]],
    *,
    filters: dict[str, Any],
    count: int,
    stratify_by: str | None,
) -> dict[str, Any]:
    """Filter cases and return a repeatable random sample with source metadata."""
    if not isinstance(cases, list) or any(not isinstance(case, dict) for case in cases):
        raise TypeError("cases must be a list of objects")
    if not isinstance(filters, dict):
        raise TypeError("filters must be an object")
    if isinstance(count, bool) or not isinstance(count, int) or count < 1:
        raise ValueError("count must be a positive integer")

    labels = _selected_values(filters.get("labels", filters.get("tags", [])), "labels")
    failure_categories = _selected_values(filters.get("failure_categories", []), "failure_categories")
    minimum = _score_limit(filters.get("min_score"), "min_score")
    maximum = _score_limit(filters.get("max_score"), "max_score")
    if minimum is not None and maximum is not None and minimum > maximum:
        raise ValueError("min_score must not exceed max_score")
    stratification = _stratification(stratify_by)

    prepared = [_prepare_case(item) for item in cases]
    eligible = [item for item in prepared if _matches(item, labels, failure_categories, minimum, maximum)]
    actual_count = min(count, len(eligible))
    seed_material = json.dumps(
        {
            "ids": [item["case"]["id"] for item in eligible],
            "filters": {"labels": labels, "failure_categories": failure_categories,
                        "min_score": minimum, "max_score": maximum},
            "count": actual_count,
            "stratify_by": stratification,
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    seed = int.from_bytes(hashlib.sha256(seed_material.encode("utf-8")).digest(), "big")
    rng = random.Random(seed)

    strata: list[dict[str, Any]] = []
    if actual_count == 0:
        sampled = []
    elif stratification is None:
        sampled = rng.sample(eligible, actual_count)
    else:
        sampled, strata = _stratified_sample(eligible, actual_count, stratification, rng)

    sampled_cases = [item["case"] for item in sampled]
    return {
        "cases": sampled_cases,
        "candidate_count": len(cases),
        "eligible_count": len(eligible),
        "requested_count": count,
        "sampled_count": len(sampled_cases),
        "strata": strata,
    }


def save_sampled_dataset(root: Path, name: str, cases: list[dict[str, Any]]) -> dict[str, Any]:
    """Persist sampled cases as a regular JSONL dataset usable by the evaluator."""
    saved = save_dataset(Path(root), name, cases)
    dataset = load_dataset(Path(root), saved["id"])
    return dataset | {"dataset_id": saved["id"]}


def _prepare_case(item: dict[str, Any]) -> dict[str, Any]:
    row = item
    original = item.get("case")
    case = deepcopy(original if isinstance(original, dict) else item)
    case_id = case.get("id")
    if not isinstance(case_id, str) or not case_id.strip():
        case_id = row.get("case_id")
        if isinstance(case_id, str) and case_id.strip():
            case["id"] = case_id
    if not isinstance(case.get("id"), str) or not case["id"].strip():
        raise ValueError("Each sample needs an id or source case_id")

    score = _case_score(row, case)
    categories = _case_categories(row, case)
    variant = _first_text(row.get("variant"), row.get("variant_name"), case.get("variant"))
    evaluation_id = _first_text(row.get("evaluation_id"), case.get("evaluation_id"))
    passed_value = row.get("passed", case.get("passed"))
    passed = passed_value if isinstance(passed_value, bool) else None

    if score is not None:
        case["score"] = score
    if categories:
        case["failure_category"] = categories[0] if len(categories) == 1 else categories
    if variant:
        case["variant"] = variant

    provenance = {
        "case_id": case["id"],
        **({"evaluation_id": evaluation_id} if evaluation_id else {}),
        **({"variant": variant} if variant else {}),
        **({"score": score} if score is not None else {}),
        **({"passed": passed} if passed is not None else {}),
        **({"failure_category": categories[0] if len(categories) == 1 else categories} if categories else {}),
    }
    previous_source = case.get("sampling_source")
    if isinstance(previous_source, dict):
        provenance["previous"] = deepcopy(previous_source)
    case["sampling_source"] = provenance
    return {
        "case": case,
        "labels": _case_labels(row, case),
        "categories": categories,
        "score": score,
        "passed": passed,
    }


def _matches(
    item: dict[str, Any],
    labels: list[str],
    categories: list[str],
    minimum: float | None,
    maximum: float | None,
) -> bool:
    if labels and not set(labels).intersection(item["labels"]):
        return False
    if categories:
        selected = set(categories)
        matched = bool(selected.intersection(item["categories"]))
        if _UNASSIGNED in selected and not item["categories"] and item["passed"] is False:
            matched = True
        if not matched:
            return False
    score = item["score"]
    if minimum is not None and (score is None or score < minimum):
        return False
    if maximum is not None and (score is None or score > maximum):
        return False
    return True


def _stratified_sample(
    cases: list[dict[str, Any]], count: int, by: str, rng: random.Random
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    memberships: dict[str, int] = {}
    for item in cases:
        values = item["labels"] if by == "labels" else item["categories"]
        keys = values or (["未标记"] if by == "labels" else ["未分类"])
        for key in keys:
            memberships[key] = memberships.get(key, 0) + 1

    buckets: dict[str, list[dict[str, Any]]] = {}
    for item in cases:
        values = item["labels"] if by == "labels" else item["categories"]
        keys = values or (["未标记"] if by == "labels" else ["未分类"])
        # Assign multi-label cases to their rarest label so each case consumes one quota.
        key = min(keys, key=lambda value: (memberships[value], value))
        buckets.setdefault(key, []).append(item)

    allocations = _proportional_allocation(count, {key: len(value) for key, value in buckets.items()})
    selected: list[dict[str, Any]] = []
    for key in sorted(buckets):
        selected.extend(rng.sample(buckets[key], allocations.get(key, 0)))
    rng.shuffle(selected)

    counts: dict[str, int] = {}
    for item in selected:
        values = item["labels"] if by == "labels" else item["categories"]
        keys = values or (["未标记"] if by == "labels" else ["未分类"])
        key = min(keys, key=lambda value: (memberships[value], value))
        counts[key] = counts.get(key, 0) + 1
    strata = [
        {"value": key, "eligible_count": len(buckets[key]), "sampled_count": counts.get(key, 0)}
        for key in sorted(buckets)
        if counts.get(key, 0)
    ]
    return selected, strata


def _proportional_allocation(total: int, sizes: dict[str, int]) -> dict[str, int]:
    population = sum(sizes.values())
    if not population:
        return {}
    exact = {key: total * size / population for key, size in sizes.items()}
    allocated = {key: math.floor(value) for key, value in exact.items()}
    remainder = total - sum(allocated.values())
    ordered = sorted(sizes, key=lambda key: (-(exact[key] - allocated[key]), key))
    for key in ordered[:remainder]:
        allocated[key] += 1
    return allocated


def _case_labels(row: dict[str, Any], case: dict[str, Any]) -> list[str]:
    for value in (row.get("labels"), row.get("tags"), case.get("labels"), case.get("tags")):
        normalized = _text_values(value)
        if normalized:
            return normalized
    return []


def _case_categories(row: dict[str, Any], case: dict[str, Any]) -> list[str]:
    source = case.get("source") if isinstance(case.get("source"), dict) else {}
    for value in (
        row.get("failure_categories"), row.get("failure_category"), row.get("category"),
        case.get("failure_categories"), case.get("failure_category"), case.get("category"),
        source.get("error_category"), source.get("failure_category"),
    ):
        normalized = _text_values(value)
        if normalized:
            return normalized
    return []


def _case_score(row: dict[str, Any], case: dict[str, Any]) -> float | None:
    for value in (row.get("score"), case.get("score")):
        score = _score_value(value)
        if score is not None:
            return score
    checks = row.get("checks")
    if isinstance(checks, list):
        outcomes = [check.get("passed") for check in checks if isinstance(check, dict)]
        outcomes = [passed for passed in outcomes if isinstance(passed, bool)]
        if outcomes:
            return sum(outcomes) / len(outcomes)
    if isinstance(row.get("passed"), bool):
        return 1.0 if row["passed"] else 0.0
    return None


def _score_value(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    score = float(value)
    return score if math.isfinite(score) else None


def _score_limit(value: Any, name: str) -> float | None:
    if value is None or value == "":
        return None
    score = _score_value(value)
    if score is None:
        raise ValueError(f"{name} must be a finite number")
    return score


def _selected_values(value: Any, name: str) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if not isinstance(value, list):
        raise TypeError(f"{name} must be a list of nonempty strings")
    if any(not isinstance(item, str) or not item.strip() for item in value):
        raise ValueError(f"{name} must contain nonempty strings")
    return list(dict.fromkeys(item.strip() for item in value))


def _text_values(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if isinstance(value, list):
        return list(dict.fromkeys(
            item.strip() for item in value if isinstance(item, str) and item.strip()
        ))
    return []


def _first_text(*values: Any) -> str | None:
    return next((value.strip() for value in values if isinstance(value, str) and value.strip()), None)


def _stratification(value: str | None) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise TypeError("stratify_by must be a string or None")
    if value in {"", "none"}:
        return None
    if value in {"label", "labels", "tag", "tags"}:
        return "labels"
    if value in {"failure_category", "failure_categories", "category", "categories"}:
        return "failure_categories"
    raise ValueError("stratify_by must be labels, failure_categories, or None")


__all__ = ["preview_sample", "save_sampled_dataset"]
