"""Aggregate saved prompt evaluations for model quality, latency, and cost."""

import csv
import io
import math
from collections.abc import Mapping
from decimal import Decimal
from typing import Any


PRICE_BASIS = "USD / 1,000,000 tokens"
COST_BASIS = "（输入 token × 输入单价 + 输出 token × 输出单价）/ 1,000,000；按已记录的实际 token 用量估算"


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) and number >= 0 else None


def validate_prices(prices: Mapping[str, Mapping[str, Any]] | None) -> dict[str, dict[str, float | None]]:
    """Validate per-model USD prices while allowing either price to be absent."""
    if prices is None:
        return {}
    if not isinstance(prices, Mapping):
        raise ValueError("prices must map model names to price settings")

    validated = {}
    for model, settings in prices.items():
        if not isinstance(model, str) or not model.strip():
            raise ValueError("price model names must be nonempty text")
        if settings is None:
            settings = {}
        if not isinstance(settings, Mapping):
            raise ValueError(f"prices for {model!r} must be a mapping")

        validated_settings = {}
        for key in ("input_price_per_million", "output_price_per_million"):
            value = settings.get(key)
            if value is not None:
                number = _number(value)
                if number is None:
                    raise ValueError(f"{key} for {model!r} must be a finite nonnegative number")
                value = number
            validated_settings[key] = value
        validated[model] = validated_settings
    return validated


def _successful_call(row: Mapping[str, Any]) -> bool:
    return not row.get("error") and _number(row.get("latency_ms")) is not None


def _token_count(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, float) and math.isfinite(value) and value >= 0 and value.is_integer():
        return int(value)
    return None


def _row_usage(row: Mapping[str, Any]) -> tuple[int | None, int | None]:
    input_tokens = _token_count(row.get("input_tokens"))
    output_tokens = _token_count(row.get("output_tokens"))
    usage = row.get("usage")
    if isinstance(usage, Mapping):
        if input_tokens is None:
            input_tokens = _token_count(usage.get("input_tokens", usage.get("prompt_tokens", usage.get("prompt_eval_count"))))
        if output_tokens is None:
            output_tokens = _token_count(usage.get("output_tokens", usage.get("completion_tokens", usage.get("eval_count"))))
    return input_tokens, output_tokens


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def _money_for_row(row: Mapping[str, Any], input_price: float | None,
                   output_price: float | None) -> Decimal | None:
    input_tokens, output_tokens = _row_usage(row)
    if input_price is None or output_price is None or input_tokens is None or output_tokens is None:
        return None
    cost = (
        Decimal(str(input_tokens)) * Decimal(str(input_price))
        + Decimal(str(output_tokens)) * Decimal(str(output_price))
    ) / Decimal(1_000_000)
    return cost


def aggregate_evaluation(evaluation: Mapping[str, Any],
                         prices: Mapping[str, Mapping[str, Any]] | None = None) -> list[dict[str, Any]]:
    """Build a comparable model candidate for each variant in a saved evaluation."""
    if not isinstance(evaluation, Mapping):
        raise ValueError("evaluation must be a saved evaluation object")
    variants = evaluation.get("variants")
    if not isinstance(variants, list):
        raise ValueError("evaluation must contain a variants list")
    model_prices = validate_prices(prices)
    candidates = []

    for variant in variants:
        if not isinstance(variant, Mapping):
            continue
        model = variant.get("model") or evaluation.get("model") or "未知模型"
        selected_prices = model_prices.get(model, {})
        input_price = selected_prices.get("input_price_per_million")
        output_price = selected_prices.get("output_price_per_million")
        source_rows = variant.get("rows", [])
        rows = [dict(row) for row in source_rows if isinstance(row, Mapping)] if isinstance(source_rows, list) else []
        successful_rows = [row for row in rows if _successful_call(row)]
        passed_count = sum(row.get("passed") is True and not row.get("error") for row in rows)
        failure_count = sum(row.get("passed") is not True or bool(row.get("error")) for row in rows)
        case_count = len(rows)
        average_score = passed_count / case_count if case_count else None
        latencies = [float(row["latency_ms"]) for row in successful_rows]
        avg_latency_ms = _mean(latencies)

        # A failed request can still have incurred provider-side usage. Since
        # the runner cannot infer that usage when it was not returned, keep
        # the model total unknown if any attempted case lacks token counts.
        usage_by_row = [_row_usage(row) for row in rows]
        missing_usage_count = sum(input_tokens is None or output_tokens is None
                                  for input_tokens, output_tokens in usage_by_row)
        total_input_tokens = (sum(input_tokens for input_tokens, _ in usage_by_row)
                              if rows and all(input_tokens is not None for input_tokens, _ in usage_by_row)
                              else None)
        total_output_tokens = (sum(output_tokens for _, output_tokens in usage_by_row)
                               if rows and all(output_tokens is not None for _, output_tokens in usage_by_row)
                               else None)

        unknown_reasons = []
        if input_price is None:
            unknown_reasons.append("未填写输入单价")
        if output_price is None:
            unknown_reasons.append("未填写输出单价")
        if not rows:
            unknown_reasons.append("没有调用记录")
        if missing_usage_count:
            unknown_reasons.append(f"{missing_usage_count} 个调用缺少输入或输出 token 用量")

        estimated_cost = None
        if not unknown_reasons:
            row_costs = [_money_for_row(row, input_price, output_price) for row in rows]
            estimated_cost = float(sum(row_costs, Decimal(0)))

        evidence = []
        for row in rows:
            successful = _successful_call(row)
            input_tokens, output_tokens = _row_usage(row)
            row_cost = _money_for_row(row, input_price, output_price)
            evidence.append({
                "case_id": row.get("case_id"),
                "passed": row.get("passed") if isinstance(row.get("passed"), bool) else None,
                "call_status": "成功" if successful else ("失败" if row.get("error") else "未知"),
                "latency_ms": _number(row.get("latency_ms")) if successful else None,
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "estimated_cost_usd": float(row_cost) if row_cost is not None else None,
                "cost_status": "已估算" if row_cost is not None else "未知",
                "error": row.get("error"),
            })

        candidates.append({
            "evaluation_id": evaluation.get("id"),
            "created_at": evaluation.get("created_at"),
            "provider": evaluation.get("provider", "未知服务提供方"),
            "model": model,
            "variant": variant.get("name", "未命名配置"),
            "template": variant.get("template"),
            "successful_count": len(successful_rows),
            "passed_count": passed_count,
            "failure_count": failure_count,
            "failure_basis": "评分未通过或缺失，或调用记录含错误",
            "case_count": case_count,
            "average_score": average_score,
            "pass_rate": average_score,
            "quality_basis": "通过题数 / 全部题数，调用失败计为未通过",
            "avg_latency_ms": avg_latency_ms,
            "total_input_tokens": total_input_tokens,
            "total_output_tokens": total_output_tokens,
            "missing_usage_count": missing_usage_count,
            "input_price_per_million": input_price,
            "output_price_per_million": output_price,
            "price_basis": PRICE_BASIS,
            "estimated_cost_usd": estimated_cost,
            "cost_status": "已估算" if estimated_cost is not None else "未知",
            "cost_basis": COST_BASIS,
            "cost_unknown_reasons": unknown_reasons,
            "rows": evidence,
        })
    return candidates


def _threshold(value: Any, name: str, maximum: float | None = None) -> float | None:
    if value is None:
        return None
    number = _number(value)
    if number is None or (maximum is not None and number > maximum):
        constraint = f" between 0 and {maximum:g}" if maximum is not None else " nonnegative"
        raise ValueError(f"{name} must be a finite{constraint} number")
    return number


def filter_candidates(candidates: list[dict[str, Any]], *, min_score: float | None = None,
                      max_latency_ms: float | None = None,
                      max_cost: float | None = None,
                      exclude_failures: bool = True) -> list[dict[str, Any]]:
    """Return eligible candidates, excluding failed or unscored runs by default."""
    if not isinstance(candidates, list):
        raise ValueError("candidates must be a list")
    if not isinstance(exclude_failures, bool):
        raise ValueError("exclude_failures must be a boolean")
    min_score = _threshold(min_score, "min_score", 1)
    max_latency_ms = _threshold(max_latency_ms, "max_latency_ms")
    max_cost = _threshold(max_cost, "max_cost")
    selected = []
    for candidate in candidates:
        if not isinstance(candidate, Mapping) or candidate.get("successful_count", 0) <= 0:
            continue
        if exclude_failures and _candidate_failure_count(candidate) != 0:
            continue
        score = _number(candidate.get("average_score", candidate.get("pass_rate")))
        latency = _number(candidate.get("avg_latency_ms"))
        cost = _number(candidate.get("estimated_cost_usd"))
        if min_score is not None and (score is None or score < min_score):
            continue
        if max_latency_ms is not None and (latency is None or latency > max_latency_ms):
            continue
        if max_cost is not None and (cost is None or cost > max_cost):
            continue
        selected.append(dict(candidate))
    return selected


def _candidate_failure_count(candidate: Mapping[str, Any]) -> int | None:
    """Read failure metadata, deriving it from legacy row evidence when possible."""
    count = candidate.get("failure_count")
    numeric_count = _number(count)
    if numeric_count is not None and numeric_count.is_integer():
        return int(numeric_count)

    rows = candidate.get("rows")
    if not isinstance(rows, list) or not rows or not all(isinstance(row, Mapping) for row in rows):
        return None
    return sum(row.get("passed") is not True or bool(row.get("error")) for row in rows)


CSV_COLUMNS = (
    "评测编号", "配置名称", "模型", "题目编号", "调用状态", "评分通过",
    "实际耗时（毫秒）", "输入 token", "输出 token", "单题估算费用（美元）",
    "成功调用数", "通过题数", "评测题数", "平均得分（通过题数 / 全部题数）",
    "成功调用平均耗时（毫秒）", "汇总估算费用（美元）", "费用状态",
    "失败回答数", "失败回答口径", "失败回答排除筛选",
    "输入单价（美元 / 百万 token）", "输出单价（美元 / 百万 token）",
    "价格口径", "费用估算口径", "费用缺失项", "评分口径",
)


def export_csv(candidates: list[dict[str, Any]], *, exclude_failures: bool = True) -> str:
    """Export variant summaries and row-level evidence with unknowns left blank."""
    if not isinstance(exclude_failures, bool):
        raise ValueError("exclude_failures must be a boolean")
    if exclude_failures:
        candidates = [candidate for candidate in candidates
                      if _candidate_failure_count(candidate) == 0]
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=CSV_COLUMNS, extrasaction="ignore")
    writer.writeheader()
    for candidate in candidates:
        rows = candidate.get("rows") or [None]
        for row in rows:
            row = row or {}
            writer.writerow({
                "评测编号": candidate.get("evaluation_id"),
                "配置名称": candidate.get("variant"),
                "模型": candidate.get("model"),
                "题目编号": row.get("case_id"),
                "调用状态": row.get("call_status"),
                "评分通过": row.get("passed"),
                "实际耗时（毫秒）": row.get("latency_ms"),
                "输入 token": row.get("input_tokens"),
                "输出 token": row.get("output_tokens"),
                "单题估算费用（美元）": row.get("estimated_cost_usd"),
                "成功调用数": candidate.get("successful_count"),
                "通过题数": candidate.get("passed_count"),
                "评测题数": candidate.get("case_count"),
                "平均得分（通过题数 / 全部题数）": candidate.get("average_score"),
                "成功调用平均耗时（毫秒）": candidate.get("avg_latency_ms"),
                "汇总估算费用（美元）": candidate.get("estimated_cost_usd"),
                "费用状态": candidate.get("cost_status"),
                "失败回答数": candidate.get("failure_count"),
                "失败回答口径": candidate.get("failure_basis", "评分未通过或缺失，或调用记录含错误"),
                "失败回答排除筛选": "已启用" if exclude_failures else "未启用",
                "输入单价（美元 / 百万 token）": candidate.get("input_price_per_million"),
                "输出单价（美元 / 百万 token）": candidate.get("output_price_per_million"),
                "价格口径": candidate.get("price_basis", PRICE_BASIS),
                "费用估算口径": COST_BASIS,
                "费用缺失项": "；".join(candidate.get("cost_unknown_reasons", [])),
                "评分口径": candidate.get("quality_basis", "通过题数 / 全部题数，调用失败计为未通过"),
            })
    return output.getvalue()
