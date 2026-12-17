"""Persist reusable suites from score regressions in saved evaluations."""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import tempfile
import threading
import uuid
from typing import Any

from prompt_eval_arena.regression_review import build_review


_SUITE_ID = re.compile(r"[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}\Z")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _clone(value: Any) -> Any:
    return deepcopy(value)


def _variant(evaluation: dict[str, Any], name: str | None) -> dict[str, Any]:
    if not isinstance(evaluation, dict):
        raise ValueError("Evaluation format is invalid")
    variants = evaluation.get("variants")
    if not isinstance(variants, list):
        raise ValueError("Evaluation has no prompt variants")
    variants = [item for item in variants if isinstance(item, dict)]
    if not variants:
        raise ValueError("Evaluation has no prompt variants")
    if name is not None:
        selected = next((item for item in variants if item.get("name") == name), None)
        if selected is None:
            raise ValueError(f"Prompt variant not found: {name}")
    elif len(variants) != 1:
        raise ValueError("Choose a prompt variant when the evaluation has more than one")
    else:
        selected = variants[0]
    if not isinstance(selected.get("rows"), list):
        raise ValueError("Evaluation is missing case rows")
    return selected


def _rows_by_id(variant: dict[str, Any]) -> dict[str, dict[str, Any]]:
    rows = variant.get("rows")
    if not isinstance(rows, list):
        raise ValueError("Evaluation is missing case rows")
    result: dict[str, dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("case_id"), str):
            continue
        case_id = row["case_id"]
        if case_id in result:
            raise ValueError(f"Evaluation contains duplicate case id: {case_id}")
        result[case_id] = row
    return result


def _case_snapshot(case_id: str, row: dict[str, Any]) -> dict[str, Any]:
    snapshot = row.get("case")
    if isinstance(snapshot, dict):
        return _clone(snapshot)
    return {
        "id": case_id,
        "input": _clone(row.get("input")),
        "expected": _clone(row.get("expected")),
        "tags": _clone(row.get("tags", [])),
    }


def _case_input(row: dict[str, Any], case: dict[str, Any]) -> Any:
    if "input" in row:
        return _clone(row["input"])
    return _clone(case.get("input"))


def _case_tags(row: dict[str, Any], case: dict[str, Any]) -> list[Any]:
    tags = row.get("tags", case.get("tags", []))
    return _clone(tags) if isinstance(tags, list) else []


def _side_metadata(side: dict[str, Any] | None) -> dict[str, Any]:
    if side is None:
        return {}
    return {
        key: _clone(side.get(key))
        for key in ("evaluation_id", "run_name", "variant_name", "error")
        if key in side
    }


def _suite_parts(
    suite: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any], dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """Validate the persisted fields required to compare a rerun."""
    if not isinstance(suite, dict):
        raise ValueError("Regression suite format is invalid")
    baseline_snapshot = suite.get("baseline_snapshot")
    if not isinstance(baseline_snapshot, dict):
        raise ValueError("Regression suite baseline snapshot is invalid")
    baseline_info = suite.get("baseline")
    if not isinstance(baseline_info, dict):
        raise ValueError("Regression suite baseline metadata is invalid")
    baseline_variant_name = baseline_info.get("variant_name")
    if baseline_variant_name is not None and not isinstance(baseline_variant_name, str):
        raise ValueError("Regression suite baseline variant is invalid")
    baseline_variant = _variant(baseline_snapshot, baseline_variant_name or None)
    baseline_rows = _rows_by_id(baseline_variant)

    cases = suite.get("cases")
    if not isinstance(cases, list) or not cases:
        raise ValueError("Regression suite contains no cases")
    seen: set[str] = set()
    for saved_case in cases:
        if not isinstance(saved_case, dict):
            raise ValueError("Regression suite case format is invalid")
        case_id = saved_case.get("case_id")
        if not isinstance(case_id, str) or not case_id.strip():
            raise ValueError("Regression suite case id is invalid")
        if case_id in seen:
            raise ValueError(f"Regression suite contains duplicate case id: {case_id}")
        seen.add(case_id)
        if case_id not in baseline_rows:
            raise ValueError(f"Regression suite baseline is missing case {case_id!r}")
    return baseline_snapshot, baseline_variant, baseline_rows, cases


def _latest_case_without_sample(saved_case: dict[str, Any]) -> dict[str, Any]:
    """Keep a saved case visible when a rerun did not return that case."""
    baseline_metadata = saved_case.get("baseline_metadata")
    if not isinstance(baseline_metadata, dict):
        baseline_metadata = {}
    return {
        "case_id": saved_case["case_id"],
        "input": _clone(saved_case.get("input")),
        "tags": _clone(saved_case.get("tags", [])),
        "baseline_response": _clone(saved_case.get("baseline_response")),
        "candidate_response": None,
        "baseline_score": saved_case.get("baseline_score"),
        "candidate_score": None,
        "score_delta": None,
        "status": "无法比较",
        "baseline_metadata": _clone(baseline_metadata),
        "candidate_metadata": {},
    }


class RegressionSuiteStore:
    """Persist fixed baseline snapshots and their original regressions."""

    def __init__(self, storage_dir: Path):
        self.directory = Path(storage_dir) / "regression-suites"
        self.directory.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    def create(
        self,
        name: str,
        baseline_eval: dict[str, Any],
        candidate_eval: dict[str, Any],
        case_ids: list[str] | None = None,
        baseline_variant: str | None = None,
        candidate_variant: str | None = None,
    ) -> dict[str, Any]:
        name = name.strip() if isinstance(name, str) else ""
        if not name:
            raise ValueError("Regression suite name cannot be empty")
        if len(name) > 120:
            raise ValueError("Regression suite name must be 120 characters or fewer")
        if case_ids is not None:
            if not isinstance(case_ids, list) or any(not isinstance(item, str) or not item.strip() for item in case_ids):
                raise ValueError("case_ids must be a list of nonempty case ids")
            if not case_ids:
                raise ValueError("Select at least one regression case")
            if len(set(case_ids)) != len(case_ids):
                raise ValueError("case_ids cannot contain duplicates")

        review = build_review(baseline_eval, candidate_eval, baseline_variant, candidate_variant)
        regressions = {sample["case_id"]: sample for sample in review["samples"] if sample["status"] == "退步"}
        if case_ids is None:
            selected_ids = [sample["case_id"] for sample in review["samples"] if sample["status"] == "退步"]
        else:
            invalid_ids = [case_id for case_id in case_ids if case_id not in regressions]
            if invalid_ids:
                raise ValueError(f"Selected cases are not regressions: {', '.join(invalid_ids)}")
            selected_ids = list(case_ids)
        if not selected_ids:
            raise ValueError("The evaluations contain no comparable regression cases")

        baseline_selected = _variant(baseline_eval, baseline_variant)
        _variant(candidate_eval, candidate_variant)
        baseline_rows = _rows_by_id(baseline_selected)
        baseline_snapshot_rows = []
        cases = []
        for case_id in selected_ids:
            sample = regressions[case_id]
            baseline_row = baseline_rows.get(case_id)
            if baseline_row is None:
                raise ValueError(f"Baseline evaluation is missing case {case_id!r}")
            case_snapshot = _case_snapshot(case_id, baseline_row)
            case_input = _case_input(baseline_row, case_snapshot)
            case_tags = _case_tags(baseline_row, case_snapshot)
            baseline_snapshot_rows.append(_clone(baseline_row))
            baseline_side = sample.get("baseline")
            candidate_side = sample.get("candidate")
            cases.append({
                "case_id": case_id,
                "case": case_snapshot,
                "input": case_input,
                "tags": case_tags,
                "baseline_response": _clone(baseline_side.get("response") if baseline_side else None),
                "baseline_score": sample.get("baseline_score"),
                "baseline_metadata": _side_metadata(baseline_side),
                "baseline_checks": _clone(baseline_side.get("checks", []) if baseline_side else []),
                "baseline_error": _clone(baseline_side.get("error") if baseline_side else None),
                "candidate_response": _clone(candidate_side.get("response") if candidate_side else None),
                "candidate_score": sample.get("candidate_score"),
                "candidate_metadata": _side_metadata(candidate_side),
                "candidate_checks": _clone(candidate_side.get("checks", []) if candidate_side else []),
                "candidate_error": _clone(candidate_side.get("error") if candidate_side else None),
                "score_delta": sample.get("score_delta"),
            })

        baseline_info = _clone(review["baseline"])
        candidate_info = _clone(review["candidate"])
        suite = {
            "id": str(uuid.uuid4()),
            "name": name,
            "created_at": _now(),
            "dataset_id": review.get("dataset_id"),
            "baseline": baseline_info,
            "candidate": candidate_info,
            "case_count": len(cases),
            "cases": cases,
            "latest_run": None,
            "baseline_snapshot": {
                "id": baseline_eval.get("id"),
                "name": baseline_eval.get("name"),
                "dataset_id": baseline_eval.get("dataset_id"),
                "model": baseline_selected.get("model", baseline_eval.get("model", "")),
                "variants": [{
                    "name": baseline_selected.get("name", ""),
                    "model": baseline_selected.get("model", baseline_eval.get("model", "")),
                    "rows": baseline_snapshot_rows,
                }],
            },
        }

        with self._lock:
            if any(item.get("name") == name for item in self.list()):
                raise ValueError(f"A regression suite named {name!r} already exists")
            self._write(suite)
        return suite

    def list(self) -> list[dict[str, Any]]:
        items = []
        with self._lock:
            for path in self.directory.glob("*.json"):
                try:
                    suite = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    continue
                if not isinstance(suite, dict):
                    continue
                items.append({key: _clone(suite.get(key)) for key in (
                    "id", "name", "created_at", "dataset_id", "baseline", "candidate", "case_count",
                )})
        return sorted(items, key=lambda item: item.get("created_at") or "", reverse=True)

    def get(self, suite_id: str) -> dict[str, Any] | None:
        path = self._path(suite_id)
        with self._lock:
            if not path.is_file():
                return None
            try:
                suite = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as error:
                raise ValueError("Regression suite cannot be read") from error
            if not isinstance(suite, dict) or suite.get("id") != suite_id:
                raise ValueError("Regression suite format is invalid")
            return _clone(suite)

    def record_run(
        self,
        suite_id: str,
        evaluation: dict[str, Any],
        variant_name: str | None,
    ) -> dict[str, Any]:
        path = self._path(suite_id)
        with self._lock:
            if not path.is_file():
                raise ValueError(f"Regression suite not found: {suite_id}")
            suite = self.get(suite_id)
            if suite is None:
                raise ValueError(f"Regression suite not found: {suite_id}")

            baseline_snapshot, _, _, saved_cases = _suite_parts(suite)

            review = build_review(
                baseline_snapshot,
                evaluation,
                suite["baseline"].get("variant_name") or None,
                variant_name,
            )
            samples_by_id = {sample["case_id"]: sample for sample in review["samples"]}
            latest_cases = []
            for saved_case in saved_cases:
                sample = samples_by_id.get(saved_case["case_id"])
                if sample is None:
                    latest_cases.append(_latest_case_without_sample(saved_case))
                    continue
                baseline_side = sample.get("baseline")
                candidate_side = sample.get("candidate")
                latest_cases.append({
                    "case_id": saved_case["case_id"],
                    "input": _clone(saved_case.get("input")),
                    "tags": _clone(saved_case.get("tags", [])),
                    "baseline_response": _clone(baseline_side.get("response") if baseline_side else None),
                    "candidate_response": _clone(candidate_side.get("response") if candidate_side else None),
                    "baseline_score": sample.get("baseline_score"),
                    "candidate_score": sample.get("candidate_score"),
                    "score_delta": sample.get("score_delta"),
                    "status": sample.get("status"),
                    "baseline_metadata": _side_metadata(baseline_side),
                    "candidate_metadata": _side_metadata(candidate_side),
                })
            suite["latest_run"] = {
                "evaluation_id": review["candidate"].get("id"),
                "variant_name": review["candidate"].get("variant_name"),
                "model": review["candidate"].get("model"),
                "recorded_at": _now(),
                "cases": latest_cases,
            }
            self._write(suite)
            return suite

    def _path(self, suite_id: str) -> Path:
        if not isinstance(suite_id, str) or not _SUITE_ID.fullmatch(suite_id):
            raise ValueError("Regression suite id must be a UUID")
        try:
            if str(uuid.UUID(suite_id)) != suite_id:
                raise ValueError
        except (AttributeError, ValueError):
            raise ValueError("Regression suite id must be a UUID") from None
        return self.directory / f"{suite_id}.json"

    def _write(self, suite: dict[str, Any]) -> None:
        path = self._path(suite.get("id"))
        temporary_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self.directory,
                prefix=f".{path.stem}.",
                suffix=".tmp",
                delete=False,
            ) as temporary_file:
                temporary_path = Path(temporary_file.name)
                json.dump(suite, temporary_file, ensure_ascii=False, indent=2)
                temporary_file.write("\n")
                temporary_file.flush()
                os.fsync(temporary_file.fileno())
            os.replace(temporary_path, path)
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)
