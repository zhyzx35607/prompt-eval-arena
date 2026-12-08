"""Named evaluation baselines and release comparison summaries."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import re
import uuid
from typing import Any


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _variant(evaluation: dict[str, Any], name: str | None) -> dict[str, Any]:
    variants = evaluation.get("variants", [])
    if not isinstance(variants, list) or not variants:
        raise ValueError("Evaluation has no prompt variants")
    if name:
        variant = next((item for item in variants if item.get("name") == name), None)
        if variant is None:
            raise ValueError(f"Prompt variant not found: {name}")
        return variant
    if len(variants) != 1:
        raise ValueError("Choose a prompt variant when the evaluation has more than one")
    return variants[0]


def _score(row: dict[str, Any] | None) -> float:
    if row is None:
        return 0.0
    checks = row.get("checks") or []
    if checks:
        return sum(bool(check.get("passed")) for check in checks) / len(checks)
    return float(bool(row.get("passed")))


def _passed(row: dict[str, Any] | None) -> bool:
    return bool(row and row.get("passed"))


def compare_evaluations(
    base_eval: dict[str, Any],
    candidate_eval: dict[str, Any],
    base_variant: str | None = None,
    candidate_variant: str | None = None,
) -> dict[str, Any]:
    """Compare one selected prompt from each saved evaluation, case by case."""
    base = _variant(base_eval, base_variant)
    candidate = _variant(candidate_eval, candidate_variant)
    base_rows = {row["case_id"]: row for row in base.get("rows", []) if isinstance(row.get("case_id"), str)}
    candidate_rows = {row["case_id"]: row for row in candidate.get("rows", []) if isinstance(row.get("case_id"), str)}
    case_ids = list(base_rows)
    case_ids.extend(case_id for case_id in candidate_rows if case_id not in base_rows)
    cases = []
    for case_id in case_ids:
        old = base_rows.get(case_id)
        new = candidate_rows.get(case_id)
        old_score, new_score = _score(old), _score(new)
        delta = round(new_score - old_score, 4)
        old_passed, new_passed = _passed(old), _passed(new)
        if old and not new:
            status = "regression" if old_passed else "unchanged"
        elif new and not old:
            status = "improvement" if new_passed else "unchanged"
        elif new_passed != old_passed:
            status = "improvement" if new_passed else "regression"
        elif delta > 0:
            status = "improvement"
        elif delta < 0:
            status = "regression"
        else:
            status = "unchanged"
        old_response = old.get("response", "") if old else ""
        new_response = new.get("response", "") if new else ""
        answer_changed = old_response != new_response
        label_changed = old_passed != new_passed
        cases.append({
            "case_id": case_id,
            "status": status,
            "score_delta": delta,
            "answer_changed": answer_changed,
            "label_changed": label_changed,
            "base_response": old_response,
            "candidate_response": new_response,
            "base_passed": old_passed,
            "candidate_passed": new_passed,
            "base_score": round(old_score, 4),
            "candidate_score": round(new_score, 4),
            "base_checks": old.get("checks", []) if old else [],
            "candidate_checks": new.get("checks", []) if new else [],
        })

    counts = {key: sum(case["status"] == key for case in cases) for key in ("regression", "improvement", "unchanged")}
    old_passed = sum(case["base_passed"] for case in cases)
    new_passed = sum(case["candidate_passed"] for case in cases)
    total = len(cases)
    base_rate = old_passed / total if total else 0.0
    candidate_rate = new_passed / total if total else 0.0
    summary = {
        "baseline": {"id": base_eval.get("id"), "model": base.get("model", base_eval.get("model", "")), "variant": base.get("name", "")},
        "candidate": {"id": candidate_eval.get("id"), "model": candidate.get("model", candidate_eval.get("model", "")), "variant": candidate.get("name", "")},
        "total_cases": total,
        "counts": {"total": total, "regressions": counts["regression"], "improvements": counts["improvement"], "unchanged": counts["unchanged"]},
        "baseline_passed_cases": old_passed,
        "candidate_passed_cases": new_passed,
        "baseline_pass_rate": round(base_rate, 4),
        "candidate_pass_rate": round(candidate_rate, 4),
        "pass_rate_delta": round(candidate_rate - base_rate, 4),
        "average_score_delta": round(sum(case["score_delta"] for case in cases) / total, 4) if total else 0.0,
        "answer_changes": sum(case["answer_changed"] for case in cases),
        "label_changes": sum(case["label_changed"] for case in cases),
        "cases": cases,
    }
    return summary


def render_markdown(summary: dict[str, Any]) -> str:
    baseline, candidate = summary["baseline"], summary["candidate"]
    counts = summary["counts"]
    lines = [
        "# Release regression summary",
        "",
        f"Baseline: **{baseline.get('variant', '')}** on `{baseline.get('model', '')}`  ",
        f"Candidate: **{candidate.get('variant', '')}** on `{candidate.get('model', '')}`",
        "",
        f"Cases: {summary['total_cases']} · Regressions: {counts['regressions']} · Improvements: {counts['improvements']} · Unchanged: {counts['unchanged']}",
        f"Pass rate: {summary['baseline_pass_rate']:.1%} → {summary['candidate_pass_rate']:.1%} ({summary['pass_rate_delta']:+.1%}) · Average score delta: {summary['average_score_delta']:+.1%}",
        "",
        "| Case | Status | Score delta | Pass | Answer changed |",
        "|---|---|---:|---|---|",
    ]
    for case in summary["cases"]:
        old_label = "pass" if case["base_passed"] else "fail"
        new_label = "pass" if case["candidate_passed"] else "fail"
        lines.append(f"| {case['case_id']} | {case['status']} | {case['score_delta']:+.1%} | {old_label} → {new_label} | {'yes' if case['answer_changed'] else 'no'} |")
    lines.extend(["", "## Changed answers", ""])
    changed = [case for case in summary["cases"] if case["answer_changed"]]
    if not changed:
        lines.append("No answer text changed.")
    for case in changed:
        lines.extend([
            f"### {case['case_id']} ({case['status']})",
            "",
            "Baseline:",
            "```text",
            str(case["base_response"]).rstrip(),
            "```",
            "Candidate:",
            "```text",
            str(case["candidate_response"]).rstrip(),
            "```",
            "",
        ])
    return "\n".join(lines).rstrip() + "\n"


def render_json(summary: dict[str, Any]) -> str:
    return json.dumps(summary, ensure_ascii=False, indent=2) + "\n"


class BaselineStore:
    """Persist named baseline snapshots beside saved evaluation results."""

    def __init__(self, storage_dir: Path):
        self.directory = storage_dir / "baselines"
        self.directory.mkdir(parents=True, exist_ok=True)

    def _path(self, baseline_id: str) -> Path:
        if not re.fullmatch(r"[a-f0-9-]{36}", baseline_id):
            raise ValueError(f"Baseline not found: {baseline_id}")
        return self.directory / f"{baseline_id}.json"

    def list(self, include_archived: bool = True) -> list[dict[str, Any]]:
        items = []
        for path in self.directory.glob("*.json"):
            try:
                baseline = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if include_archived or not baseline.get("archived"):
                items.append({key: baseline.get(key) for key in (
                    "id", "name", "created_at", "archived", "archived_at", "source_evaluation_id",
                    "source_variant_name", "model", "case_count",
                )})
        return sorted(items, key=lambda item: item.get("created_at") or "", reverse=True)

    def get(self, baseline_id_or_name: str) -> dict[str, Any] | None:
        if re.fullmatch(r"[a-f0-9-]{36}", baseline_id_or_name):
            path = self._path(baseline_id_or_name)
            if not path.is_file():
                return None
            return json.loads(path.read_text(encoding="utf-8"))
        matches = [item for item in self.list() if item.get("name") == baseline_id_or_name]
        if not matches:
            return None
        if len(matches) > 1:
            raise ValueError(f"Baseline name is ambiguous; use its id: {baseline_id_or_name}")
        return json.loads(self._path(matches[0]["id"]).read_text(encoding="utf-8"))

    def create(self, name: str, evaluation: dict[str, Any], variant_name: str, cases: list[dict[str, Any]]) -> dict[str, Any]:
        name = name.strip() if isinstance(name, str) else ""
        if not name:
            raise ValueError("Baseline name cannot be empty")
        if len(name) > 120:
            raise ValueError("Baseline name must be 120 characters or fewer")
        if any(item["name"] == name for item in self.list()):
            raise ValueError(f"A baseline named {name!r} already exists")
        variant = _variant(evaluation, variant_name)
        case_by_id = {case["id"]: case for case in cases if isinstance(case, dict) and isinstance(case.get("id"), str)}
        selected_ids = evaluation.get("selected_case_ids") or [row.get("case_id") for row in variant.get("rows", [])]
        rows_by_id = {row.get("case_id"): row for row in variant.get("rows", [])}
        snapshots = []
        for case_id in selected_ids:
            row = rows_by_id.get(case_id)
            snapshot = row.get("case") if row else None
            if not isinstance(snapshot, dict):
                snapshot = case_by_id.get(case_id)
            if not isinstance(snapshot, dict):
                raise ValueError(f"Evaluation does not contain the original case definition for {case_id!r}")
            snapshots.append(json.loads(json.dumps(snapshot)))
        selected_variant = json.loads(json.dumps(variant))
        baseline_id = str(uuid.uuid4())
        baseline = {
            "id": baseline_id,
            "name": name,
            "created_at": _now(),
            "archived": False,
            "archived_at": None,
            "source_evaluation_id": evaluation.get("id"),
            "source_variant_name": variant.get("name", ""),
            "model": variant.get("model", evaluation.get("model", "")),
            "case_count": len(snapshots),
            "cases": snapshots,
            "evaluation": {
                "id": evaluation.get("id"),
                "created_at": evaluation.get("created_at"),
                "model": variant.get("model", evaluation.get("model", "")),
                "provider": evaluation.get("provider", ""),
                "selected_case_ids": [case["id"] for case in snapshots],
                "case_count": len(snapshots),
                "variants": [selected_variant],
            },
        }
        self._write(baseline)
        return baseline

    def archive(self, baseline_id_or_name: str) -> dict[str, Any]:
        baseline = self.get(baseline_id_or_name)
        if baseline is None:
            raise ValueError(f"Baseline not found: {baseline_id_or_name}")
        if not baseline.get("archived"):
            baseline["archived"] = True
            baseline["archived_at"] = _now()
            self._write(baseline)
        return baseline

    def _write(self, baseline: dict[str, Any]) -> None:
        path = self._path(baseline["id"])
        pending = path.with_suffix(".tmp")
        pending.write_text(json.dumps(baseline, ensure_ascii=False, indent=2), encoding="utf-8")
        pending.replace(path)
