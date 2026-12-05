"""Build, preview, and run small grids of prompt wording choices."""

import json
import re
from itertools import product
from pathlib import Path
from typing import Any

from prompt_arena.templates import render_template

_SLOT_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*\Z")
_SLOT_MARKER = re.compile(r"{{\s*slot\.([A-Za-z_][A-Za-z0-9_-]*)\s*}}")


def _validated_slots(slots: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not isinstance(slots, list) or not slots:
        raise ValueError("Add at least one named prompt slot")

    validated = []
    names = set()
    for slot in slots:
        if not isinstance(slot, dict):
            raise ValueError("Each prompt slot needs a name and candidates")
        name = slot.get("name")
        candidates = slot.get("candidates")
        if not isinstance(name, str) or not _SLOT_NAME.fullmatch(name):
            raise ValueError("Slot names must start with a letter or underscore and contain only letters, numbers, underscores, or hyphens")
        if name in names:
            raise ValueError(f"Prompt slot name {name!r} is repeated")
        if not isinstance(candidates, list) or not candidates:
            raise ValueError(f"Prompt slot {name!r} needs at least one candidate")

        choices = []
        labels = set()
        for candidate in candidates:
            if not isinstance(candidate, dict):
                raise ValueError(f"Candidates for prompt slot {name!r} need label and value fields")
            label = candidate.get("label")
            value = candidate.get("value")
            if not isinstance(label, str) or not label.strip() or not isinstance(value, str):
                raise ValueError(f"Candidates for prompt slot {name!r} need a nonempty label and a string value")
            label = label.strip()
            if label in labels:
                raise ValueError(f"Candidate label {label!r} is repeated in prompt slot {name!r}")
            labels.add(label)
            choices.append({"label": label, "value": value})
        names.add(name)
        validated.append({"name": name, "candidates": choices})
    return validated


def _combination_name(slots: list[dict[str, Any]], choices: dict[str, str]) -> str:
    return " · ".join(f"{slot['name']}={choices[slot['name']]}" for slot in slots)


def expand_combinations(slots: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Expand candidate values in slot order with stable zero-based indices."""
    validated = _validated_slots(slots)
    combinations = []
    names = set()
    candidate_lists = [slot["candidates"] for slot in validated]
    for index, selected in enumerate(product(*candidate_lists)):
        choices = {slot["name"]: candidate["label"] for slot, candidate in zip(validated, selected)}
        values = {slot["name"]: candidate["value"] for slot, candidate in zip(validated, selected)}
        name = _combination_name(validated, choices)
        if name in names:
            raise ValueError("Candidate labels produce duplicate combination names; use labels that distinguish each combination")
        names.add(name)
        combinations.append({
            "index": index,
            "name": name,
            "choices": choices,
            "values": values,
        })
    return combinations


def _selected_indices(indices: list[int] | None, combination_count: int) -> list[int]:
    if indices is None:
        return list(range(combination_count))
    if not isinstance(indices, list) or any(type(index) is not int for index in indices):
        raise ValueError("selected_indices must be a list of combination indices")
    if len(set(indices)) != len(indices):
        raise ValueError("selected_indices cannot contain duplicates")
    if any(index < 0 or index >= combination_count for index in indices):
        raise ValueError("selected_indices contains an unknown combination index")
    return sorted(indices)


def _render_slot_template(template: str, values: dict[str, str], slot_names: set[str]) -> str:
    if not isinstance(template, str) or not template.strip():
        raise ValueError("Add a prompt template containing the named slots")
    markers = list(_SLOT_MARKER.finditer(template))
    referenced = {match.group(1) for match in markers}
    unknown = referenced - slot_names
    if unknown:
        raise ValueError(f"Prompt template references unknown slots: {', '.join(sorted(unknown))}")
    unused = slot_names - referenced
    if unused:
        raise ValueError(f"Prompt template does not use these slots: {', '.join(sorted(unused))}")
    return _SLOT_MARKER.sub(lambda match: values[match.group(1)], template)


def preview_sweep(template: str, slots: list[dict[str, Any]], cases: list[dict[str, Any]],
                  selected_indices: list[int] | None = None) -> dict[str, Any]:
    """Return every exact per-case prompt and the model-call count for a selection."""
    validated = _validated_slots(slots)
    if not isinstance(cases, list) or not cases:
        raise ValueError("Select at least one case")
    combinations = expand_combinations(validated)
    selected = _selected_indices(selected_indices, len(combinations))
    slot_names = {slot["name"] for slot in validated}

    previews = []
    for combination in combinations:
        slotted_template = _render_slot_template(template, combination["values"], slot_names)
        prompts = [
            {"case_id": case["id"], "prompt": render_template(slotted_template, case)}
            for case in cases
        ]
        previews.append(combination | {"template": slotted_template, "prompts": prompts})

    return {
        "combinations": previews,
        "selected_indices": selected,
        "case_count": len(cases),
        "call_count": len(selected) * len(cases),
    }


def run_sweep(runner: Any, template: str, slots: list[dict[str, Any]],
              selected_indices: list[int], *, case_ids: list[str] | None = None,
              tags: list[str] | None = None, tag_match: str = "any",
              case_snapshots: list[dict[str, Any]] | None = None,
              dataset_id: str | None = None) -> dict[str, Any]:
    """Run selected combinations through the existing evaluation runner and save attribution."""
    if not isinstance(selected_indices, list) or not selected_indices:
        raise ValueError("Select at least one prompt combination to run")
    if case_snapshots is not None:
        if case_ids is not None or tags is not None:
            raise ValueError("Use saved case snapshots or case filters, not both")
        cases = case_snapshots
    else:
        cases = runner.select_cases(case_ids, tags, tag_match)

    combinations = expand_combinations(slots)
    selected = _selected_indices(selected_indices, len(combinations))
    preview = preview_sweep(template, slots, cases, selected)
    selected_combinations = [preview["combinations"][index] for index in selected]
    variants = [{"name": item["name"], "template": item["template"]} for item in selected_combinations]
    if not variants:
        raise ValueError("Select at least one prompt combination to run")

    evaluation = runner.run(
        variants,
        case_snapshots=case_snapshots,
        case_ids=case_ids,
        tags=tags,
        tag_match=tag_match,
        dataset_id=dataset_id,
    )
    for variant, combination in zip(evaluation["variants"], selected_combinations):
        variant["combination_index"] = combination["index"]
        variant["choices"] = combination["choices"]
    evaluation["prompt_sweep"] = {
        "template": template,
        "slots": _validated_slots(slots),
        "selected_indices": selected,
        "selected_combinations": [
            {key: item[key] for key in ("index", "name", "choices", "values", "template")}
            for item in selected_combinations
        ],
        "case_count": preview["case_count"],
        "call_count": preview["call_count"],
        "dataset_id": dataset_id,
    }

    path = runner.storage_dir / f"{evaluation['id']}.json"
    pending = path.with_suffix(".tmp")
    pending.write_text(json.dumps(evaluation, ensure_ascii=False, indent=2), encoding="utf-8")
    pending.replace(path)
    return evaluation


def promote_variant(evaluation: dict[str, Any], variant_name: str) -> dict[str, str]:
    """Return a saved variant in the ordinary prompt editor's name/template shape."""
    variant = next(
        (item for item in evaluation.get("variants", []) if item.get("name") == variant_name),
        None,
    )
    if variant is None:
        raise ValueError(f"Prompt variant not found: {variant_name}")
    return {"name": variant["name"], "template": variant["template"]}
