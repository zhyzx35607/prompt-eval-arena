"""Group failed evaluation checks by their normalized check type."""

from collections import defaultdict
from collections.abc import Mapping
from typing import Any


def build_failure_clusters(
    evaluation: Mapping[str, Any],
    *,
    variant_name: str | None = None,
    representative_limit: int = 3,
    include_all_examples: bool = False,
) -> dict[str, Any]:
    """Group failed checks in a saved evaluation by check type.

    Each example retains the source row and its complete checks list, along
    with the failed check that placed it in the cluster. Provider errors form
    their own cluster. Counts represent failure occurrences, rather than
    unique rows.
    """
    if not isinstance(evaluation, Mapping):
        raise TypeError("evaluation must be a mapping")
    if (isinstance(representative_limit, bool) or not isinstance(representative_limit, int)
            or representative_limit < 0):
        raise ValueError("representative_limit must be a non-negative integer")
    if not isinstance(include_all_examples, bool):
        raise TypeError("include_all_examples must be a boolean")

    variants = evaluation.get("variants")
    if not isinstance(variants, list):
        variants = []
    if variant_name is not None and not isinstance(variant_name, str):
        raise TypeError("variant_name must be a string or None")

    clusters: dict[str, list[dict[str, Any]]] = defaultdict(list)
    labels: dict[str, str] = {}
    for variant in variants:
        if not isinstance(variant, Mapping):
            continue
        name = variant.get("name")
        if variant_name is not None and name != variant_name:
            continue
        rows = variant.get("rows")
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, Mapping):
                continue
            checks = row.get("checks")
            if not isinstance(checks, list):
                checks = []
            for check_index, check in enumerate(checks):
                if not isinstance(check, Mapping) or check.get("passed") is not False:
                    continue
                reason, label = _check_reason(check)
                labels[reason] = label
                clusters[reason].append({
                    "variant_name": name,
                    "row": row,
                    "checks": checks,
                    "check_index": check_index,
                    "check": check,
                })
            error = row.get("error")
            if isinstance(error, str) and error.strip():
                reason = "provider_error"
                labels[reason] = "模型调用失败"
                clusters[reason].append({
                    "variant_name": name,
                    "row": row,
                    "checks": checks,
                    "check_index": None,
                    "check": None,
                })

    groups = [
        {
            "reason": reason,
            "label": labels[reason],
            "count": len(examples),
            "examples": examples if include_all_examples else examples[:representative_limit],
        }
        for reason, examples in sorted(clusters.items(), key=lambda item: (-len(item[1]), item[0]))
    ]
    return {
        "evaluation_id": evaluation.get("id"),
        "variant_name": variant_name,
        "failure_count": sum(group["count"] for group in groups),
        "group_count": len(groups),
        "groups": groups,
    }


def _check_reason(check: Mapping[str, Any]) -> tuple[str, str]:
    check_type = check.get("type")
    normalized_type = check_type.strip().lower().replace("-", "_") if isinstance(check_type, str) else ""
    aliases = {
        "exact_match": "exact",
        "json_parse": "json",
        "valid_json": "json",
    }
    reason = aliases.get(normalized_type, normalized_type) or "unknown_check"
    labels = {
        "exact": "精确匹配",
        "contains": "内容包含",
        "regex": "正则匹配",
        "json": "JSON 格式",
        "unknown_check": "未知评分项",
    }
    return reason, labels.get(reason, f"评分项：{normalized_type}")
