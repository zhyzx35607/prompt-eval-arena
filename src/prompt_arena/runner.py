"""Loads cases, runs real model calls, and stores inspectable evaluation results."""

import json
from datetime import datetime, timezone
from pathlib import Path
import re
import uuid
from typing import Any

from .providers import Provider, ProviderError
from .scoring import score_response
from .templates import render_template


def load_cases(path: Path) -> list[dict[str, Any]]:
    cases = []
    seen = set()
    with path.open(encoding="utf-8") as source:
        for line_number, line in enumerate(source, 1):
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            try:
                case = json.loads(line)
            except json.JSONDecodeError as error:
                raise ValueError(f"Invalid JSONL at {path}:{line_number}: {error.msg}") from None
            if not isinstance(case, dict) or not isinstance(case.get("id"), str) or not case["id"].strip():
                raise ValueError(f"Each case at {path}:{line_number} needs a nonempty string id")
            if case["id"] in seen:
                raise ValueError(f"Duplicate case id {case['id']!r} at {path}:{line_number}")
            if not isinstance(case.get("checks"), list) or not case["checks"]:
                raise ValueError(f"Case {case['id']!r} needs at least one check")
            try:
                score_response("", case["checks"])
            except (ValueError, KeyError, TypeError, AttributeError, re.error) as error:
                raise ValueError(f"Case {case['id']!r} has an invalid check: {error}") from None
            seen.add(case["id"])
            cases.append(case)
    return cases


class EvaluationRunner:
    def __init__(self, config: dict[str, Any], cases: list[dict[str, Any]], storage_dir: Path):
        self.config = config
        self.cases = cases
        self.storage_dir = storage_dir
        self.provider = Provider(config["provider"])
        self.storage_dir.mkdir(parents=True, exist_ok=True)

    def list_evaluations(self) -> list[dict[str, Any]]:
        summaries = []
        for path in self.storage_dir.glob("*.json"):
            try:
                result = json.loads(path.read_text(encoding="utf-8"))
                summaries.append({key: result[key] for key in ("id", "created_at", "case_count", "leaderboard")})
            except (OSError, KeyError, json.JSONDecodeError):
                continue
        return sorted(summaries, key=lambda item: item["created_at"], reverse=True)

    def get_evaluation(self, evaluation_id: str) -> dict[str, Any] | None:
        if not re.fullmatch(r"[a-f0-9-]{36}", evaluation_id):
            return None
        path = self.storage_dir / f"{evaluation_id}.json"
        if not path.is_file():
            return None
        return json.loads(path.read_text(encoding="utf-8"))

    def run(self, variants: list[dict[str, str]], case_ids: list[str] | None = None) -> dict[str, Any]:
        if not isinstance(variants, list) or not variants:
            raise ValueError("Add at least one prompt variant")
        if any(not isinstance(item, dict) or any(not isinstance(item.get(key), str) or not item[key].strip()
                                               for key in ("name", "template")) for item in variants):
            raise ValueError("Each prompt variant needs a name and template")
        if len({item["name"].strip() for item in variants}) != len(variants):
            raise ValueError("Give each prompt variant a different name")
        cases = self.cases
        if case_ids is not None:
            if not isinstance(case_ids, list) or any(not isinstance(item, str) for item in case_ids):
                raise ValueError("case_ids must be a list of case ids")
            wanted = set(case_ids)
            unknown = wanted - {case["id"] for case in cases}
            if unknown:
                raise ValueError(f"Unknown case ids: {', '.join(sorted(unknown))}")
            cases = [case for case in cases if case["id"] in wanted]
        if not cases:
            raise ValueError("Select at least one case")

        # Resolve every placeholder before spending time or tokens on generation.
        prompts = [[render_template(variant["template"], case) for case in cases] for variant in variants]
        results = []
        for variant, rendered in zip(variants, prompts):
            rows = []
            for case, prompt in zip(cases, rendered):
                row = {"case_id": case["id"], "input": case.get("input"), "expected": case.get("expected"), "prompt": prompt}
                try:
                    response, latency_ms = self.provider.generate(prompt)
                except ProviderError as error:
                    rows.append(row | {"response": "", "latency_ms": None, "checks": [], "passed": False, "error": str(error)})
                    continue
                checks = score_response(response, case["checks"])
                rows.append(row | {"response": response, "latency_ms": round(latency_ms, 1), "checks": checks,
                                   "passed": all(check["passed"] for check in checks)})
            successful = [row for row in rows if row["latency_ms"] is not None]
            passing = sum(row["passed"] for row in rows)
            all_checks = [check for row in rows for check in row["checks"]]
            results.append({
                "name": variant["name"], "template": variant["template"], "rows": rows,
                "passed_cases": passing, "case_count": len(rows), "pass_rate": round(passing / len(rows), 4),
                "check_pass_rate": round(sum(c["passed"] for c in all_checks) / sum(len(case["checks"]) for case in cases), 4),
                "avg_latency_ms": round(sum(row["latency_ms"] for row in successful) / len(successful), 1) if successful else None,
            })
        leaderboard = sorted(
            ({key: variant[key] for key in ("name", "passed_cases", "case_count", "pass_rate", "check_pass_rate", "avg_latency_ms")} for variant in results),
            key=lambda item: (-item["pass_rate"], item["avg_latency_ms"] if item["avg_latency_ms"] is not None else float("inf")),
        )
        evaluation = {"id": str(uuid.uuid4()), "created_at": datetime.now(timezone.utc).isoformat(), "model": self.provider.model,
                      "provider": self.provider.kind, "temperature": self.provider.temperature,
                      "case_count": len(cases), "leaderboard": leaderboard, "variants": results}
        path = self.storage_dir / f"{evaluation['id']}.json"
        pending = path.with_suffix(".tmp")
        pending.write_text(json.dumps(evaluation, ensure_ascii=False, indent=2), encoding="utf-8")
        pending.replace(path)
        return evaluation
