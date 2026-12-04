"""Read saved evaluations and compare their quality, cost, and latency."""

import json
import math
from pathlib import Path
from typing import Any, Mapping


def load_runs(path: Path | str) -> list[dict[str, Any]]:
    """Load one saved evaluation JSON or every JSON evaluation in a directory."""
    source = Path(path)
    if source.is_dir():
        paths = sorted(source.glob("*.json"))
    elif source.is_file():
        paths = [source]
    else:
        raise ValueError(f"Saved runs path does not exist: {source}")
    if not paths:
        raise ValueError(f"No saved evaluation JSON files found in {source}")

    runs = []
    for run_path in paths:
        try:
            run = json.loads(run_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as error:
            raise ValueError(f"Invalid saved evaluation JSON at {run_path}: {error.msg}") from None
        if not isinstance(run, dict) or not isinstance(run.get("variants"), list):
            raise ValueError(f"Saved evaluation at {run_path} must contain a variants list")
        runs.append(run)
    return runs


def _valid_nonnegative_number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) and number >= 0 else None


def _row_usage(row: dict[str, Any]) -> tuple[float | None, float | None]:
    input_tokens = row.get("input_tokens")
    output_tokens = row.get("output_tokens")
    usage = row.get("usage")
    if isinstance(usage, dict):
        if input_tokens is None:
            input_tokens = usage.get("input_tokens", usage.get("prompt_tokens", usage.get("prompt_eval_count")))
        if output_tokens is None:
            output_tokens = usage.get("output_tokens", usage.get("completion_tokens", usage.get("eval_count")))
    return _valid_nonnegative_number(input_tokens), _valid_nonnegative_number(output_tokens)


def _row_tags(row: dict[str, Any], case_tags: Mapping[str, list[str]] | None) -> list[str]:
    sources = [row.get("tags"), row.get("case_tags")]
    if case_tags is not None:
        sources.append(case_tags.get(str(row.get("case_id", "")), []))
    return sorted({tag.strip() for source in sources if isinstance(source, list)
                   for tag in source if isinstance(tag, str) and tag.strip()})


def filter_rows_by_tags(rows: list[dict[str, Any]], tags: list[str] | None = None,
                        tag_match: str = "any", case_tags: Mapping[str, list[str]] | None = None) -> list[dict[str, Any]]:
    """Select supporting cases by their own tags, enriching old runs from a case map."""
    if tags is not None and (not isinstance(tags, list) or any(not isinstance(tag, str) or not tag.strip() for tag in tags)):
        raise ValueError("tags must be a list of nonempty tag names")
    if tag_match not in {"any", "all"}:
        raise ValueError("tag_match must be 'any' or 'all'")
    wanted = {tag.strip() for tag in (tags or []) if isinstance(tag, str) and tag.strip()}
    selected = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        normalized = dict(row)
        normalized["tags"] = _row_tags(row, case_tags)
        if wanted:
            actual = set(normalized["tags"])
            matches = bool(wanted & actual) if tag_match == "any" else wanted.issubset(actual)
            if not matches:
                continue
        selected.append(normalized)
    return selected


def _mean(values: list[float | None]) -> float | None:
    present = [value for value in values if value is not None]
    return sum(present) / len(present) if present else None


def build_configurations(runs: list[dict[str, Any]], *, input_price_per_million: float | None = None,
                         output_price_per_million: float | None = None, min_score: float = 0.0,
                         request_budget: float | None = None, tags: list[str] | None = None,
                         tag_match: str = "any", case_tags: Mapping[str, list[str]] | None = None) -> list[dict[str, Any]]:
    """Build one comparable candidate per saved run and prompt variant.

    Quality always uses the saved case-level pass rate, a 0..1 scale. Costs use
    the mean observed tokens per evaluated case, extrapolated to 1,000 requests.
    """
    if not isinstance(min_score, (int, float)) or isinstance(min_score, bool) or not 0 <= min_score <= 1:
        raise ValueError("min_score must be between 0 and 1")
    if request_budget is not None and _valid_nonnegative_number(request_budget) is None:
        raise ValueError("request_budget must be a nonnegative dollar amount")
    for label, price in (("input_price_per_million", input_price_per_million),
                         ("output_price_per_million", output_price_per_million)):
        if price is not None and _valid_nonnegative_number(price) is None:
            raise ValueError(f"{label} must be a nonnegative dollar amount")

    candidates = []
    for run in runs:
        if not isinstance(run, dict):
            continue
        for variant in run.get("variants", []):
            if not isinstance(variant, dict):
                continue
            rows = filter_rows_by_tags(variant.get("rows", []), tags, tag_match, case_tags)
            score_metric = run.get("score_metric") or run.get("quality_metric") or variant.get("score_metric") or "case_pass_rate"
            raw_score_scale = run.get("score_scale") or variant.get("score_scale") or "0_to_1"
            score_scale = "0_to_1" if raw_score_scale == "case_pass_rate" and score_metric == "case_pass_rate" else raw_score_scale
            compatible_scale = score_metric == "case_pass_rate" and score_scale in {"0_to_1", "0-1"}
            outcomes = [row.get("passed") for row in rows]
            case_ids = sorted({row["case_id"] for row in rows if isinstance(row.get("case_id"), str)})
            complete_case_set = bool(rows) and len(case_ids) == len(rows)
            score = (sum(value is True for value in outcomes) / len(outcomes)
                     if compatible_scale and complete_case_set and all(isinstance(value, bool) for value in outcomes) else None)

            input_usages = []
            output_usages = []
            missing_usage = 0
            for row in rows:
                input_tokens, output_tokens = _row_usage(row)
                row["input_tokens"] = input_tokens
                row["output_tokens"] = output_tokens
                input_usages.append(input_tokens)
                output_usages.append(output_tokens)
                if input_tokens is None or output_tokens is None:
                    missing_usage += 1
            mean_input_tokens = _mean(input_usages)
            mean_output_tokens = _mean(output_usages)
            estimated_cost = None
            cost_reasons = []
            if input_price_per_million is None:
                cost_reasons.append("input token price not entered")
            if output_price_per_million is None:
                cost_reasons.append("output token price not entered")
            if missing_usage:
                cost_reasons.append(f"token usage missing for {missing_usage} of {len(rows)} cases")
            if not rows:
                cost_reasons.append("no cases selected")
            if not cost_reasons and mean_input_tokens is not None and mean_output_tokens is not None:
                estimated_cost = (mean_input_tokens * input_price_per_million +
                                  mean_output_tokens * output_price_per_million) / 1_000_000 * 1000

            latencies = [_valid_nonnegative_number(row.get("latency_ms")) for row in rows]
            avg_latency_ms = _mean(latencies)
            if not tags and not rows:
                avg_latency_ms = _valid_nonnegative_number(variant.get("avg_latency_ms"))
            qualifies = score is not None and score >= min_score
            within_budget = request_budget is None or (estimated_cost is not None and estimated_cost <= request_budget)
            candidates.append({
                "evaluation_id": run.get("id"),
                "created_at": run.get("created_at"),
                "model": run.get("model", "Unknown model"),
                "provider": run.get("provider", "Unknown provider"),
                "variant": variant.get("name", "Unnamed configuration"),
                "template": variant.get("template"),
                "case_ids": case_ids,
                "cohort_id": json.dumps([score_metric, score_scale, case_ids], ensure_ascii=False, separators=(",", ":")),
                "case_count": len(rows),
                "passed_cases": sum(row.get("passed") is True for row in rows),
                "case_pass_rate": score,
                "score_metric": score_metric,
                "score_scale": score_scale,
                "compatible_score_scale": compatible_scale,
                "min_score": float(min_score),
                "qualifies": qualifies,
                "within_budget": within_budget,
                "eligible": qualifies and within_budget,
                "avg_latency_ms": avg_latency_ms,
                "mean_input_tokens": mean_input_tokens,
                "mean_output_tokens": mean_output_tokens,
                "estimated_cost_per_1000": estimated_cost,
                "cost_status": "estimated" if estimated_cost is not None else "unknown",
                "cost_unknown_reasons": cost_reasons,
                "request_budget_per_1000": request_budget,
                "input_price_per_million": input_price_per_million,
                "output_price_per_million": output_price_per_million,
                "tags": sorted({tag for row in rows for tag in row["tags"]}),
                "rows": rows,
            })
    return candidates


def rank_configurations(configurations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Rank eligible candidates by known cost, then measured latency."""
    return sorted(configurations, key=lambda item: (
        item.get("cohort_id", ""),
        not item.get("eligible", False),
        item.get("estimated_cost_per_1000") is None,
        item.get("estimated_cost_per_1000") if item.get("estimated_cost_per_1000") is not None else math.inf,
        item.get("avg_latency_ms") if item.get("avg_latency_ms") is not None else math.inf,
        str(item.get("model", "")), str(item.get("variant", "")),
    ))


def export_selection(configuration: dict[str, Any], output_path: Path | str) -> Path:
    """Write a selected configuration and its case-level evidence as JSON."""
    destination = Path(output_path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(configuration, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return destination
