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


def _score(row: dict[str, Any]) -> tuple[float | None, str | None]:
    if row.get("error"):
        return None, "evaluation_error"
    checks = row.get("checks")
    if not isinstance(checks, list) or not checks:
        return None, "missing_checks"
    if any(not isinstance(check, dict) or type(check.get("passed")) is not bool for check in checks):
        return None, "invalid_checks"
    return sum(check["passed"] for check in checks) / len(checks), None


def _passed(row: dict[str, Any] | None) -> bool:
    if not row:
        return False
    checks = row.get("checks")
    if isinstance(checks, list) and checks and all(
        isinstance(check, dict) and type(check.get("passed")) is bool for check in checks
    ):
        return all(check["passed"] for check in checks)
    return row.get("passed") is True


def _scoring_basis(row: dict[str, Any]) -> tuple[list[dict[str, Any]] | None, str | None]:
    case = row.get("case")
    basis = case.get("checks") if isinstance(case, dict) else None
    if not isinstance(basis, list) or not basis:
        return None, "missing_scoring_basis"
    if any(not isinstance(check, dict) for check in basis):
        return None, "invalid_scoring_basis"
    return basis, None


def _configured_value(evaluation: dict[str, Any], variant: dict[str, Any], key: str, alias: str | None = None) -> str | None:
    for source in (evaluation, variant):
        for candidate_key in (key, alias) if alias else (key,):
            value = source.get(candidate_key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return None


def _scoring_configuration_reasons(
    base_eval: dict[str, Any], base: dict[str, Any], candidate_eval: dict[str, Any], candidate: dict[str, Any],
) -> list[str]:
    reasons = []
    for key, alias, reason in (
        ("score_metric", "quality_metric", "score_metric_mismatch"),
        ("score_scale", None, "score_scale_mismatch"),
    ):
        old_value = _configured_value(base_eval, base, key, alias)
        new_value = _configured_value(candidate_eval, candidate, key, alias)
        if old_value and new_value and old_value.casefold() != new_value.casefold():
            reasons.append(reason)
    return reasons


def _reason_message(reason: str) -> str:
    messages = {
        "missing_baseline": "基线缺少该样本",
        "missing_candidate": "候选缺少该样本",
        "scoring_basis_mismatch": "基线与候选的评分依据不同",
        "score_metric_mismatch": "基线与候选的全局评分指标不同",
        "score_scale_mismatch": "基线与候选的全局评分尺度不同",
    }
    for side, label in (("baseline", "基线"), ("candidate", "候选")):
        prefix = f"{side}_"
        if reason.startswith(prefix):
            detail = reason[len(prefix):]
            side_messages = {
                "evaluation_error": "评估出错，无有效评分",
                "missing_checks": "缺少有效评分检查项",
                "invalid_checks": "评分检查项无效",
                "missing_scoring_basis": "缺少评分依据",
                "invalid_scoring_basis": "评分依据无效",
                "check_count_mismatch": "评分结果与评分依据数量不一致",
            }
            if detail in side_messages:
                return f"{label}{side_messages[detail]}"
    return messages.get(reason, reason)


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
        reasons: list[str] = []
        old_score = new_score = None
        if old is None:
            reasons.append("missing_baseline")
        if new is None:
            reasons.append("missing_candidate")
        if old is not None:
            old_score, old_score_reason = _score(old)
            if old_score_reason:
                reasons.append(f"baseline_{old_score_reason}")
        if new is not None:
            new_score, new_score_reason = _score(new)
            if new_score_reason:
                reasons.append(f"candidate_{new_score_reason}")
        if old is not None and new is not None:
            old_basis, old_basis_reason = _scoring_basis(old)
            new_basis, new_basis_reason = _scoring_basis(new)
            if old_basis_reason:
                reasons.append(f"baseline_{old_basis_reason}")
            if new_basis_reason:
                reasons.append(f"candidate_{new_basis_reason}")
            if old_basis is not None and new_basis is not None:
                if old_basis != new_basis:
                    reasons.append("scoring_basis_mismatch")
                if old_score is not None and len(old["checks"]) != len(old_basis):
                    reasons.append("baseline_check_count_mismatch")
                if new_score is not None and len(new["checks"]) != len(new_basis):
                    reasons.append("candidate_check_count_mismatch")
            reasons.extend(_scoring_configuration_reasons(base_eval, base, candidate_eval, candidate))

        comparable = not reasons
        delta = round(new_score - old_score, 4) if comparable else None
        old_passed, new_passed = _passed(old), _passed(new)
        if not comparable:
            status = "incomparable"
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
            "incomparable_reasons": reasons,
            "answer_changed": answer_changed,
            "label_changed": label_changed,
            "base_response": old_response,
            "candidate_response": new_response,
            "base_passed": old_passed,
            "candidate_passed": new_passed,
            "base_score": round(old_score, 4) if old_score is not None else None,
            "candidate_score": round(new_score, 4) if new_score is not None else None,
            "base_checks": old.get("checks", []) if old else [],
            "candidate_checks": new.get("checks", []) if new else [],
        })

    counts = {key: sum(case["status"] == key for case in cases) for key in ("regression", "improvement", "unchanged", "incomparable")}
    comparable_cases = [case for case in cases if case["status"] != "incomparable"]
    old_passed = sum(case["base_passed"] for case in comparable_cases)
    new_passed = sum(case["candidate_passed"] for case in comparable_cases)
    total = len(cases)
    comparable_total = len(comparable_cases)
    base_rate = old_passed / comparable_total if comparable_total else None
    candidate_rate = new_passed / comparable_total if comparable_total else None
    incomparable_reasons: dict[str, int] = {}
    for case in cases:
        for reason in case["incomparable_reasons"]:
            incomparable_reasons[reason] = incomparable_reasons.get(reason, 0) + 1
    summary = {
        "baseline": {"id": base_eval.get("id"), "model": base.get("model", base_eval.get("model", "")), "variant": base.get("name", "")},
        "candidate": {"id": candidate_eval.get("id"), "model": candidate.get("model", candidate_eval.get("model", "")), "variant": candidate.get("name", "")},
        "total_cases": total,
        "counts": {"total": total, "regressions": counts["regression"], "improvements": counts["improvement"],
                   "unchanged": counts["unchanged"], "incomparable": counts["incomparable"]},
        "comparable_cases": comparable_total,
        "baseline_passed_cases": old_passed,
        "candidate_passed_cases": new_passed,
        "baseline_pass_rate": round(base_rate, 4) if base_rate is not None else None,
        "candidate_pass_rate": round(candidate_rate, 4) if candidate_rate is not None else None,
        "pass_rate_delta": round(candidate_rate - base_rate, 4) if base_rate is not None else None,
        "average_score_delta": round(sum(case["score_delta"] for case in comparable_cases) / comparable_total, 4)
        if comparable_total else None,
        "incomparable_reasons": incomparable_reasons,
        "answer_changes": sum(case["answer_changed"] for case in cases),
        "label_changes": sum(case["label_changed"] for case in cases),
        "cases": cases,
    }
    return summary


def render_markdown(summary: dict[str, Any]) -> str:
    baseline, candidate = summary["baseline"], summary["candidate"]
    counts = summary["counts"]
    pass_rate = "—" if summary["baseline_pass_rate"] is None else f"{summary['baseline_pass_rate']:.1%}"
    candidate_rate = "—" if summary["candidate_pass_rate"] is None else f"{summary['candidate_pass_rate']:.1%}"
    pass_delta = "—" if summary["pass_rate_delta"] is None else f"{summary['pass_rate_delta']:+.1%}"
    average_delta = "—" if summary["average_score_delta"] is None else f"{summary['average_score_delta']:+.1%}"
    lines = [
        "# 发布回归摘要",
        "",
        f"基线：**{baseline.get('variant', '')}**（模型 `{baseline.get('model', '')}`）  ",
        f"候选：**{candidate.get('variant', '')}**（模型 `{candidate.get('model', '')}`）",
        "",
        f"样本：{summary['total_cases']} · 可比较：{summary['comparable_cases']} · 回归：{counts['regressions']} · 改善：{counts['improvements']} · 未变化：{counts['unchanged']} · 不可比较：{counts['incomparable']}",
        f"通过率（仅可比较样本）：{pass_rate} → {candidate_rate}（{pass_delta}） · 平均评分变化：{average_delta}",
        "",
        "| 样本 | 状态 | 基线评分 → 候选评分 | 评分变化 | 通过状态 | 答案变化 | 不可比较原因 |",
        "|---|---|---:|---:|---|---|---|",
    ]
    status_labels = {"regression": "回归", "improvement": "改善", "unchanged": "未变化", "incomparable": "不可比较"}
    for case in summary["cases"]:
        old_label = "通过" if case["base_passed"] else "未通过"
        new_label = "通过" if case["candidate_passed"] else "未通过"
        old_score = "缺失" if case["base_score"] is None and "missing_baseline" in case["incomparable_reasons"] else (
            "无有效评分" if case["base_score"] is None else f"{case['base_score']:.1%}"
        )
        new_score = "缺失" if case["candidate_score"] is None and "missing_candidate" in case["incomparable_reasons"] else (
            "无有效评分" if case["candidate_score"] is None else f"{case['candidate_score']:.1%}"
        )
        score_delta = "—" if case["score_delta"] is None else f"{case['score_delta']:+.1%}"
        reason = "；".join(_reason_message(item) for item in case["incomparable_reasons"]) or "—"
        lines.append(
            f"| {case['case_id']} | {status_labels[case['status']]} | {old_score} → {new_score} | {score_delta} | "
            f"{old_label} → {new_label} | {'是' if case['answer_changed'] else '否'} | {reason} |"
        )
    if summary["incomparable_reasons"]:
        reason_summary = "；".join(
            f"{_reason_message(reason)}（{count}）" for reason, count in summary["incomparable_reasons"].items()
        )
        lines.extend(["", f"不可比较原因汇总：{reason_summary}"])
    lines.extend(["", "## 答案变化", ""])
    changed = [case for case in summary["cases"] if case["answer_changed"]]
    if not changed:
        lines.append("没有答案文本变化。")
    for case in changed:
        lines.extend([
            f"### {case['case_id']}（{status_labels[case['status']]}）",
            "",
            "基线答案：",
            "```text",
            str(case["base_response"]).rstrip(),
            "```",
            "候选答案：",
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
