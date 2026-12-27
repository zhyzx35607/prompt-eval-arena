"""Compare saved prompt experiments one sample at a time."""

from __future__ import annotations

import csv
import difflib
import json
from io import StringIO
from typing import Any

from prompt_eval_arena.experiment_scorecard import build_scorecard


FILTERS = {"all", "score", "failure_category", "answer", "regressions-only"}


def build_comparison(
    baseline_eval: dict[str, Any],
    candidate_eval: dict[str, Any],
    baseline_variant: str | None = None,
    candidate_variant: str | None = None,
    *,
    baseline_categories: dict[str, str] | None = None,
    candidate_categories: dict[str, str] | None = None,
    baseline_ratings: list[dict[str, Any]] | None = None,
    candidate_ratings: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build an aligned comparison for two runs of the same dataset.

    Category maps are optional case-id to category mappings from the existing
    error-bucket store. Evaluation rows remain useful without manual labels and
    failed, unlabelled samples are reported as ``未分类``.

    Rows without a usable case ID, rows with duplicate IDs, and rows whose ID
    conflicts with a duplicate on the other side are returned in the root-level
    ``unmatched_records`` list. Each record contains ``side``, zero-based
    ``row_index``, ``case_id``, ``reason``, and the original ``row``. These rows
    are never paired by position and are excluded from ``samples`` and summary
    counts.
    """
    if not isinstance(baseline_eval, dict) or not isinstance(candidate_eval, dict):
        raise ValueError("请选择有效的两次实验")
    baseline = _select_variant(baseline_eval, baseline_variant, "基线")
    candidate = _select_variant(candidate_eval, candidate_variant, "候选")
    _validate_same_dataset(baseline_eval, candidate_eval, baseline, candidate)
    baseline_scoring = _score_configuration(baseline_eval, baseline)
    candidate_scoring = _score_configuration(candidate_eval, candidate)
    scoring_comparable, scoring_reason = _scoring_configuration_comparability(
        baseline_scoring, candidate_scoring,
    )
    baseline = _apply_ratings(baseline, baseline_ratings or [])
    candidate = _apply_ratings(candidate, candidate_ratings or [])

    baseline_rows, baseline_row_indexes, baseline_unmatched, baseline_duplicates = _rows_by_id_with_unmatched(
        baseline, "baseline",
    )
    candidate_rows, candidate_row_indexes, candidate_unmatched, candidate_duplicates = _rows_by_id_with_unmatched(
        candidate, "candidate",
    )
    unmatched_records = baseline_unmatched + candidate_unmatched
    duplicate_ids = baseline_duplicates | candidate_duplicates
    for case_id in duplicate_ids:
        if case_id in baseline_rows:
            unmatched_records.append({
                "side": "baseline",
                "row_index": baseline_row_indexes[case_id],
                "case_id": case_id,
                "reason": "duplicate_case_id",
                "row": baseline_rows.pop(case_id),
            })
        if case_id in candidate_rows:
            unmatched_records.append({
                "side": "candidate",
                "row_index": candidate_row_indexes[case_id],
                "case_id": case_id,
                "reason": "duplicate_case_id",
                "row": candidate_rows.pop(case_id),
            })
    unmatched_records.sort(key=lambda record: (
        0 if record["side"] == "baseline" else 1,
        record["row_index"],
    ))
    case_ids = list(baseline_rows)
    case_ids.extend(case_id for case_id in candidate_rows if case_id not in baseline_rows)
    samples = [
        _compare_sample(
            case_id,
            baseline_eval,
            candidate_eval,
            baseline,
            candidate,
            baseline_rows.get(case_id),
            candidate_rows.get(case_id),
            baseline_categories or {},
            candidate_categories or {},
            scoring_comparable,
            scoring_reason,
        )
        for case_id in case_ids
    ]
    status_priority = {
        "退化": 0,
        "改进": 2,
        "无变化": 3,
        "不可比较": 4,
        "移除样本": 5,
        "新增样本": 6,
    }
    samples.sort(key=lambda sample: (
        1 if sample["new_failure"] and sample["status"] != "退化" else status_priority[sample["status"]],
        sample["case_id"],
    ))

    baseline_info = _experiment_info(baseline_eval, baseline)
    candidate_info = _experiment_info(candidate_eval, candidate)
    total = len(samples)
    matched_cases = sum(sample["baseline"] is not None and sample["candidate"] is not None for sample in samples)
    comparable_samples = [sample for sample in samples if sample["score_delta"] is not None]
    baseline_scores = [sample["baseline"]["score"] for sample in comparable_samples]
    candidate_scores = [sample["candidate"]["score"] for sample in comparable_samples]
    baseline_run_score, baseline_run_sample_count = _run_scorecard_score(
        baseline_eval, baseline, baseline_ratings or [],
    )
    candidate_run_score, candidate_run_sample_count = _run_scorecard_score(
        candidate_eval, candidate, candidate_ratings or [],
    )
    run_score_delta = (
        round(candidate_run_score - baseline_run_score, 1)
        if scoring_comparable and baseline_run_score is not None and candidate_run_score is not None else None
    )
    run_score_message = (
        "两次评测的全局评分规则不同，总分变化不可比较。"
        if not scoring_comparable else _run_score_message(
            baseline_run_sample_count, candidate_run_sample_count,
        )
    )
    rerun_sides = [
        side
        for side, evaluation in (("基线", baseline_eval), ("候选", candidate_eval))
        if isinstance(evaluation.get("rerun_source"), dict)
    ]
    if len(rerun_sides) == 2:
        run_score_message += "基线评测与候选评测都是独立重跑的样本子集。"
    elif rerun_sides:
        run_score_message += f"{rerun_sides[0]}评测是独立重跑的样本子集。"
    has_shared_samples = matched_cases > 0
    baseline_average_score = _average(baseline_scores)
    candidate_average_score = _average(candidate_scores)
    average_score_delta = (
        round(candidate_average_score - baseline_average_score, 1)
        if baseline_average_score is not None and candidate_average_score is not None else None
    )
    summary = {
        "total_cases": total,
        "matched_cases": matched_cases,
        "shared_cases": matched_cases,
        "added_cases": sum(sample["status"] == "新增样本" for sample in samples),
        "removed_cases": sum(sample["status"] == "移除样本" for sample in samples),
        "improved_cases": sum(sample["status"] == "改进" for sample in samples),
        "regressed_cases": sum(sample["status"] == "退化" for sample in samples),
        "unchanged_cases": sum(sample["status"] == "无变化" for sample in samples),
        "pass_to_fail_cases": sum(sample["pass_transition"] == "通过转失败" for sample in samples),
        "fail_to_pass_cases": sum(sample["pass_transition"] == "失败转通过" for sample in samples),
        "still_passing_cases": sum(
            sample["pass_transition"] == "保持通过" for sample in samples
        ),
        "still_failing_cases": sum(
            sample["pass_transition"] == "保持失败" for sample in samples
        ),
        "incomparable_cases": sum(sample["status"] == "不可比较" for sample in samples),
        "new_failures": sum(sample["new_failure"] for sample in samples),
        "score_changes": sum(sample["score_changed"] for sample in samples),
        "failure_category_changes": sum(sample["failure_category_changed"] for sample in samples),
        "answer_changes": sum(sample["answer_changed"] for sample in samples),
        "input_changes": sum(sample["input_changed"] for sample in samples),
        "baseline_run_score": baseline_run_score,
        "candidate_run_score": candidate_run_score,
        "run_score_delta": run_score_delta,
        "run_score_status": "available" if run_score_delta is not None else (
            "incomparable_scoring_configuration" if not scoring_comparable else "no_valid_samples"
        ),
        "run_score_message": run_score_message,
        "comparable_score_cases": len(comparable_samples),
        "shared_baseline_average_score": baseline_average_score,
        "shared_candidate_average_score": candidate_average_score,
        "average_score_delta": average_score_delta,
        "average_score_delta_status": "available" if comparable_samples else "no_comparable_scores",
        "average_score_delta_message": (
            f"按 {len(comparable_samples)} 个同评分口径样本计算。"
            if comparable_samples else "没有可比较的评分，平均分与变化暂不可用。"
        ),
    }
    return {
        "baseline": baseline_info,
        "candidate": candidate_info,
        "dataset_id": baseline_eval.get("dataset_id") or candidate_eval.get("dataset_id"),
        "comparison_status": "ready" if has_shared_samples else "no_shared_samples",
        "message": None if has_shared_samples else "两次实验没有共同样本，无法进行逐样本评分比较。",
        "scoring_configuration": {
            "baseline": baseline_scoring,
            "candidate": candidate_scoring,
            "comparable": scoring_comparable,
            "reason": scoring_reason,
            "message": _scoring_configuration_message(scoring_reason),
        },
        "total_cases": total,
        "summary": summary,
        "samples": samples,
        "unmatched_records": unmatched_records,
    }


def filter_comparison(
    comparison: dict[str, Any],
    filter_by: str = "all",
    tags: list[str] | None = None,
    tag_match: str = "any",
) -> dict[str, Any]:
    """Return a copy of a comparison containing only the selected changes."""
    if filter_by not in FILTERS:
        raise ValueError("筛选类型必须是 all、score、failure_category、answer 或 regressions-only")
    if tag_match not in {"any", "all"}:
        raise ValueError("tag_match must be 'any' or 'all'")
    if tags is None:
        selected_tags = []
    elif not isinstance(tags, list) or any(not isinstance(tag, str) or not tag.strip() for tag in tags):
        raise ValueError("tags must not be blank")
    else:
        selected_tags = list(dict.fromkeys(tag.strip() for tag in tags))

    result = dict(comparison)
    selected = []
    wanted_tags = set(selected_tags)
    for sample in comparison.get("samples", []):
        if filter_by != "all" and not _matches_filter(sample, filter_by):
            continue
        if wanted_tags:
            sample_tags = set(sample.get("tags", []))
            if tag_match == "any" and not wanted_tags.intersection(sample_tags):
                continue
            if tag_match == "all" and not wanted_tags.issubset(sample_tags):
                continue
        selected.append(sample)
    result["filter"] = filter_by
    result["filter_tags"] = selected_tags
    result["tag_match"] = tag_match
    result["samples"] = selected
    result["filtered_cases"] = len(selected)
    return result


def export_csv(
    comparison: dict[str, Any],
    filter_by: str = "all",
    tags: list[str] | None = None,
    tag_match: str = "any",
) -> str:
    """Render the selected comparison rows as a spreadsheet-friendly CSV."""
    filtered = filter_comparison(comparison, filter_by, tags, tag_match)
    output = StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow((
        "样本编号", "标签", "变化", "基线评分", "候选评分", "评分变化", "基线通过", "候选通过",
        "基线失败类别", "候选失败类别", "回答是否变化", "基线回答", "候选回答",
    ))
    for sample in filtered["samples"]:
        old, new = sample["baseline"], sample["candidate"]
        writer.writerow((
            sample["case_id"], "、".join(sample.get("tags", [])), sample["status"],
            _cell(old, "score"), _cell(new, "score"),
            sample["score_delta"], _passed_label(old), _passed_label(new),
            "、".join(old["failure_categories"]) if old else "",
            "、".join(new["failure_categories"]) if new else "",
            "是" if sample["answer_changed"] else "否",
            _cell(old, "response"), _cell(new, "response"),
        ))
    return output.getvalue()


def export_markdown(
    comparison: dict[str, Any],
    filter_by: str = "all",
    tags: list[str] | None = None,
    tag_match: str = "any",
) -> str:
    """Render a shareable Chinese summary and the selected sample rows."""
    filtered = filter_comparison(comparison, filter_by, tags, tag_match)
    status = comparison.get("status")
    if comparison.get("comparable") is False or status in {
        "not_comparable", "not-comparable", "incomparable", "无法比较",
    }:
        reason = comparison.get("reason") or comparison.get("message") or "两次评测无法比较"
        return "\n".join((
            "# 实验对比报告",
            "",
            "- 对比状态：无法比较",
            f"- 原因：{_markdown_cell(reason)}",
            "",
        ))

    summary = comparison.get("summary", {})
    baseline = comparison.get("baseline", {})
    candidate = comparison.get("candidate", {})
    filter_labels = {
        "all": "全部样本",
        "score": "评分变化",
        "failure_category": "失败类别变化",
        "answer": "回答变化",
        "regressions-only": "仅退化样本",
    }
    shared_cases = summary.get("shared_cases", summary.get("matched_cases", 0))
    added_cases = summary.get("added_cases", 0)
    removed_cases = summary.get("removed_cases", 0)
    average_delta = summary.get("average_score_delta")
    score_summary = (
        f"按 {summary.get('comparable_score_cases', 0)} 个评分口径一致的共同样本计算："
        f"基线均分 {_markdown_score(summary.get('shared_baseline_average_score'))}，"
        f"候选均分 {_markdown_score(summary.get('shared_candidate_average_score'))}，"
        f"平均变化 {_markdown_delta(average_delta)}。"
        if average_delta is not None else
        f"平均评分变化暂不可用：{summary.get('average_score_delta_message', '没有可比较的评分。')}"
    )
    run_score_summary = (
        f"基线运行总分 {_markdown_score(summary.get('baseline_run_score'))}，"
        f"候选运行总分 {_markdown_score(summary.get('candidate_run_score'))}，"
        f"总分变化 {_markdown_delta(summary.get('run_score_delta'))}。"
    )
    if summary.get("run_score_message"):
        run_score_summary += f" {summary['run_score_message']}"
    elif summary.get("run_score_status") != "available":
        run_score_summary += "至少一侧没有有效样本。"

    lines = [
        "# 实验对比报告",
        "",
        f"- 数据集：{_markdown_cell(comparison.get('dataset_id') or '未指定')}",
        f"- 基线：{_markdown_cell(_experiment_label(baseline))}",
        f"- 基线评测 ID：{_markdown_cell(baseline.get('id') or '未记录')}",
        f"- 候选：{_markdown_cell(_experiment_label(candidate))}",
        f"- 候选评测 ID：{_markdown_cell(candidate.get('id') or '未记录')}",
        "",
        "## 总体摘要",
        (
            f"- 样本覆盖：共 {summary.get('total_cases', comparison.get('total_cases', 0))} 个样本，"
            f"共同 {shared_cases} 个、候选新增 {added_cases} 个、候选缺失 {removed_cases} 个。"
        ),
        f"- 全量运行总分（含人工评分覆盖）：{run_score_summary}",
        f"- 评分变化：{score_summary}",
        (
            f"- 对比结果：改进 {summary.get('improved_cases', 0)} 个、"
            f"退化 {summary.get('regressed_cases', 0)} 个、"
            f"无变化 {summary.get('unchanged_cases', 0)} 个、"
            f"不可比较 {summary.get('incomparable_cases', 0)} 个。"
        ),
        (
            f"- 通过状态：通过转失败 {summary.get('pass_to_fail_cases', 0)} 个、"
            f"失败转通过 {summary.get('fail_to_pass_cases', 0)} 个、"
            f"保持通过 {summary.get('still_passing_cases', 0)} 个、"
            f"保持失败 {summary.get('still_failing_cases', 0)} 个。"
        ),
        f"- 新增失败：{summary.get('new_failures', 0)} 个。",
        (
            f"- 明细筛选：{filter_labels[filter_by]}，列出 {len(filtered['samples'])} / "
            f"{len(comparison.get('samples', []))} 个样本。"
        ),
    ]
    if comparison.get("message"):
        lines.append(f"- 提示：{_markdown_cell(comparison['message'])}")

    lines.extend((
        "",
        f"## 逐样本明细（{len(filtered['samples'])}）",
        "",
        "| 样本编号 | 标签 | 样本关系 | 结果 | 基线评分 | 候选评分 | 评分变化 | 基线状态 | 候选状态 | 通过变化 |",
        "| --- | --- | --- | --- | ---: | ---: | ---: | --- | --- | --- |",
    ))
    for sample in filtered["samples"]:
        old, new = sample.get("baseline"), sample.get("candidate")
        if old is None:
            relationship = "候选新增"
        elif new is None:
            relationship = "候选缺失"
        else:
            relationship = "共同样本"
        lines.append("| " + " | ".join((
            _markdown_cell(sample.get("case_id", "")),
            _markdown_cell("、".join(sample.get("tags", []))),
            relationship,
            _markdown_cell(sample.get("status", "")),
            _markdown_score(_cell(old, "score")),
            _markdown_score(_cell(new, "score")),
            _markdown_delta(sample.get("score_delta")),
            _passed_label(old) or "—",
            _passed_label(new) or "—",
            _markdown_cell(sample.get("pass_transition", "")),
        )) + " |")
    if not filtered["samples"]:
        lines.extend(("", "_没有符合筛选条件的样本。_"))
    else:
        lines.extend((
            "",
            "## 样例输入与回答",
            "",
            "| 样本编号 | 基线输入 | 候选输入 | 基线回答 | 候选回答 | 评分可比性/不可比较原因 |",
            "| --- | --- | --- | --- | --- | --- |",
        ))
        for sample in filtered["samples"]:
            old, new = sample.get("baseline"), sample.get("candidate")
            reason = (
                "评分可比较" if sample.get("score_comparable") else
                sample.get("comparability_reason") or "评分不可比较"
            )
            lines.append("| " + " | ".join((
                _markdown_cell(sample.get("case_id", "")),
                _markdown_sample_value(old, "input"),
                _markdown_sample_value(new, "input"),
                _markdown_sample_value(old, "response"),
                _markdown_sample_value(new, "response"),
                _markdown_cell(reason),
            )) + " |")
    return "\n".join(lines) + "\n"


def _experiment_label(experiment: dict[str, Any]) -> str:
    label = experiment.get("variant") or "未命名版本"
    details = []
    if experiment.get("model"):
        details.append(f"模型：{experiment['model']}")
    if experiment.get("id"):
        details.append(f"实验 ID：{experiment['id']}")
    return f"{label}（{'；'.join(details)}）" if details else str(label)


def _markdown_cell(value: Any) -> str:
    text = "" if value is None else str(value)
    text = text.replace("\\", "\\\\").replace("|", "\\|")
    return text.replace("\r\n", "<br>").replace("\r", "<br>").replace("\n", "<br>")


def _markdown_sample_value(side: dict[str, Any] | None, key: str) -> str:
    if side is None:
        return "—（未运行）"
    return _markdown_cell(side.get(key, ""))


def _markdown_score(value: Any) -> str:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return "—"
    return f"{value:g}"


def _markdown_delta(value: Any) -> str:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return "—"
    return f"{value:+g}"


def _compare_sample(
    case_id: str,
    baseline_eval: dict[str, Any],
    candidate_eval: dict[str, Any],
    baseline_variant: dict[str, Any],
    candidate_variant: dict[str, Any],
    old_row: dict[str, Any] | None,
    new_row: dict[str, Any] | None,
    baseline_categories: dict[str, str],
    candidate_categories: dict[str, str],
    scoring_comparable: bool,
    scoring_reason: str,
) -> dict[str, Any]:
    old = _sample_side(old_row, case_id, baseline_eval, baseline_variant, baseline_categories.get(case_id))
    new = _sample_side(new_row, case_id, candidate_eval, candidate_variant, candidate_categories.get(case_id))
    old_response = old["response"] if old else ""
    new_response = new["response"] if new else ""
    answer_changed = old is None or new is None or old_response != new_response
    score_changed = old is not None and new is not None and old["score"] != new["score"]
    input_changed = old is not None and new is not None and old["input"] != new["input"]
    old_categories = old["failure_categories"] if old else []
    new_categories = new["failure_categories"] if new else []
    category_changed = old_categories != new_categories
    comparable, comparison_reason = _scoring_basis_comparability(
        old, new, scoring_comparable, scoring_reason,
    )
    score_delta = (
        round(new["score"] - old["score"], 1)
        if comparable and old is not None and new is not None else None
    )
    score_changed = score_delta is not None and old["score"] != new["score"]

    if old is None:
        status = "新增样本"
        pass_transition = "仅候选"
    elif new is None:
        status = "移除样本"
        pass_transition = "仅基线"
    elif not comparable:
        status = "不可比较"
        pass_transition = "不可比较"
    elif old["passed"] != new["passed"]:
        status = "改进" if new["passed"] else "退化"
        pass_transition = "失败转通过" if new["passed"] else "通过转失败"
    else:
        pass_transition = "保持通过" if new["passed"] else "保持失败"
        if score_delta is not None and score_delta > 0:
            status = "改进"
        elif score_delta is not None and score_delta < 0:
            status = "退化"
        else:
            status = "无变化"

    return {
        "case_id": case_id,
        "tags": _ordered_tag_union(
            old.get("tags", []) if old else [],
            new.get("tags", []) if new else [],
        ),
        "status": status,
        "pass_transition": pass_transition,
        "sample_presence": "两侧均运行" if old is not None and new is not None else (
            "候选缺失" if new is None else "基线缺失"
        ),
        "baseline": old,
        "candidate": new,
        "comparison_reason": comparison_reason,
        "comparability_reason": _scoring_configuration_message(comparison_reason),
        "score_comparable": score_delta is not None,
        "score_delta": score_delta,
        "score_changed": score_changed,
        "failure_category_changed": category_changed,
        "answer_changed": answer_changed,
        "input_changed": input_changed,
        "new_failure": (
            new is not None and not new["passed"] and (old is None or old["passed"])
            and (old is None or comparable)
        ),
        "diff": _text_diff(old_response, new_response),
    }


def _scoring_basis_comparability(
    old: dict[str, Any] | None,
    new: dict[str, Any] | None,
    scoring_comparable: bool,
    scoring_reason: str,
) -> tuple[bool, str]:
    if old is None:
        return False, "missing_baseline"
    if new is None:
        return False, "missing_candidate"
    if old["error"] or new["error"]:
        return False, "execution_error"
    if not scoring_comparable:
        return False, scoring_reason
    old_basis, new_basis = old["scoring_basis"], new["scoring_basis"]
    if not _has_scoring_basis(old_basis) or not _has_scoring_basis(new_basis):
        return False, "missing_scoring_basis"
    if _canonical_scoring_basis(old_basis) != _canonical_scoring_basis(new_basis):
        return False, "scoring_basis_mismatch"
    if not old["scoring_results_complete"] or not new["scoring_results_complete"]:
        return False, "incomplete_scoring_results"
    return True, "matching_scoring_basis"


def _score_configuration(evaluation: dict[str, Any], variant: dict[str, Any]) -> dict[str, str | None]:
    metric = _configured_value(evaluation, variant, "score_metric", "quality_metric")
    scale = _configured_value(evaluation, variant, "score_scale")
    return {"score_metric": metric, "score_scale": scale}


def _configured_value(
    evaluation: dict[str, Any], variant: dict[str, Any], key: str, alias: str | None = None,
) -> str | None:
    for source in (evaluation, variant):
        for candidate_key in (key, alias) if alias else (key,):
            value = source.get(candidate_key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return None


def _scoring_configuration_comparability(
    baseline: dict[str, str | None], candidate: dict[str, str | None],
) -> tuple[bool, str]:
    baseline_metric, candidate_metric = baseline["score_metric"], candidate["score_metric"]
    baseline_scale, candidate_scale = baseline["score_scale"], candidate["score_scale"]
    if baseline_metric and candidate_metric and (
        _canonical_score_metric(baseline_metric) != _canonical_score_metric(candidate_metric)
    ):
        return False, "score_metric_mismatch"
    if baseline_scale and candidate_scale and (
        _canonical_score_scale(baseline_scale) != _canonical_score_scale(candidate_scale)
    ):
        return False, "score_scale_mismatch"
    if baseline_metric and candidate_metric and baseline_scale and candidate_scale:
        return True, "matching_score_configuration"
    return True, "incomplete_score_configuration"


def _average(values: list[float]) -> float | None:
    return round(sum(values) / len(values), 1) if values else None


def _run_scorecard_score(
    evaluation: dict[str, Any],
    variant: dict[str, Any],
    ratings: list[dict[str, Any]],
) -> tuple[float | None, int]:
    scorecard_evaluation = evaluation
    if not isinstance(evaluation.get("id"), str):
        scorecard_evaluation = {**evaluation, "id": ""}
    scorecard = build_scorecard(
        scorecard_evaluation,
        ratings,
        variant_name=variant.get("name") if isinstance(variant.get("name"), str) else None,
    )
    overall = scorecard["overall"]
    sample_count = overall["sample_count"]
    return (overall["score"] if sample_count else None), sample_count


def _run_score_message(baseline_sample_count: int, candidate_sample_count: int) -> str:
    missing = []
    if not baseline_sample_count:
        missing.append("基线运行")
    if not candidate_sample_count:
        missing.append("候选运行")
    if not missing:
        return "按两次运行各自的全部有效样本计算，已应用人工评分覆盖。"
    return f"{'、'.join(missing)}没有有效样本，全量运行总分变化暂不可用。"


def _canonical_score_metric(metric: str) -> str:
    return metric.strip().casefold()


def _canonical_score_scale(scale: str) -> str:
    normalized = scale.strip().casefold()
    return "0_to_1" if normalized == "0-1" else normalized


def _scoring_configuration_message(reason: str) -> str:
    return {
        "matching_scoring_basis": "评分依据一致",
        "scoring_basis_mismatch": "两侧评分依据不同",
        "missing_scoring_basis": "至少一侧缺少评分依据",
        "incomplete_scoring_results": "至少一侧评分结果不完整",
        "missing_baseline": "基线未运行该样本",
        "missing_candidate": "候选未运行该样本",
        "missing_score_metric": "至少一侧缺少全局评分指标",
        "missing_score_scale": "至少一侧缺少全局评分尺度",
        "execution_error": "至少一侧请求执行出错",
        "incomplete_score_configuration": "全局评分口径未完整记录，将依据逐案例评分条件判断",
        "score_metric_mismatch": "两侧全局评分指标不同",
        "score_scale_mismatch": "两侧全局评分尺度不同",
        "matching_score_configuration": "全局评分指标和尺度一致",
    }.get(reason, reason)


def _has_scoring_basis(basis: Any) -> bool:
    return isinstance(basis, list) and bool(basis) and all(isinstance(item, dict) for item in basis)


def _canonical_scoring_basis(basis: list[dict[str, Any]]) -> str:
    return json.dumps(basis, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _sample_side(
    row: dict[str, Any] | None,
    case_id: str,
    evaluation: dict[str, Any],
    variant: dict[str, Any],
    assigned_category: str | None,
) -> dict[str, Any] | None:
    if row is None:
        return None
    checks = row.get("checks") if isinstance(row.get("checks"), list) else []
    checks = [check for check in checks if isinstance(check, dict)]
    error = row.get("error") if isinstance(row.get("error"), str) else ""
    passed = False if error else (
        all(check.get("passed") is True for check in checks) if checks else row.get("passed") is True
    )
    score = 0.0 if error else (
        round(100 * sum(check.get("passed") is True for check in checks) / len(checks), 1)
        if checks else (100.0 if passed else 0.0)
    )
    case = row.get("case") if isinstance(row.get("case"), dict) else {}
    scoring_basis = case.get("checks") if isinstance(case.get("checks"), list) else None
    raw_checks = row.get("checks")
    scoring_results_complete = (
        isinstance(raw_checks, list) and bool(raw_checks)
        and isinstance(scoring_basis, list) and len(raw_checks) == len(scoring_basis)
        and all(isinstance(check, dict) and isinstance(check.get("passed"), bool) for check in raw_checks)
    )
    raw_input = row.get("input", case.get("input"))
    raw_expected = row.get("expected", case.get("expected"))
    response = row.get("response", "")
    if not isinstance(response, str):
        response = str(response)
    categories = _failure_categories(row, case, checks, passed, error, assigned_category)
    return {
        "evaluation_id": evaluation.get("id"),
        "variant_name": variant.get("name", ""),
        "tags": _historical_tags(row, case),
        "input": raw_input,
        "case": case,
        "expected": raw_expected,
        "response": response,
        "score": score,
        "passed": passed,
        "error": error,
        "checks": checks,
        "scoring_basis": scoring_basis,
        "scoring_results_complete": scoring_results_complete,
        "failure_categories": categories,
    }


def _historical_tags(row: dict[str, Any], case: dict[str, Any]) -> list[str]:
    tags = case.get("tags", []) if "tags" in case else row.get("tags", [])
    if not isinstance(tags, list):
        return []
    return list(dict.fromkeys(tag for tag in tags if isinstance(tag, str)))


def _ordered_tag_union(*tag_lists: list[str]) -> list[str]:
    return list(dict.fromkeys(tag for tags in tag_lists for tag in tags))


def _failure_categories(
    row: dict[str, Any],
    case: dict[str, Any],
    checks: list[dict[str, Any]],
    passed: bool,
    error: str,
    assigned_category: str | None,
) -> list[str]:
    if passed:
        return []
    if isinstance(assigned_category, str) and assigned_category.strip():
        return [assigned_category.strip()]

    categories: list[str] = []
    for source in (row, case):
        for key in ("failure_categories", "failure_category", "category"):
            value = source.get(key)
            values = value if isinstance(value, list) else [value]
            categories.extend(item.strip() for item in values if isinstance(item, str) and item.strip())
    definitions = case.get("checks") if isinstance(case.get("checks"), list) else []
    for index, check in enumerate(checks):
        if check.get("passed") is True:
            continue
        criterion = definitions[index] if index < len(definitions) else {}
        if isinstance(criterion, dict):
            label = next((criterion.get(key) for key in ("failure_category", "category", "title", "name")
                          if isinstance(criterion.get(key), str) and criterion[key].strip()), None)
            if label:
                categories.append(label.strip())
    if not categories:
        categories.append("运行错误" if error else "未分类")
    return list(dict.fromkeys(categories))


def _text_diff(old: str, new: str) -> list[dict[str, str]]:
    """Return equal/removed/added spans based on individual characters."""
    old_units, new_units = list(old), list(new)
    matcher = difflib.SequenceMatcher(None, old_units, new_units, autojunk=False)
    spans = []
    for tag, old_start, old_end, new_start, new_end in matcher.get_opcodes():
        if tag in {"equal", "delete", "replace"}:
            text = "".join(old_units[old_start:old_end])
            if text:
                spans.append({"kind": "equal" if tag == "equal" else "removed", "text": text})
        if tag in {"insert", "replace"}:
            text = "".join(new_units[new_start:new_end])
            if text:
                spans.append({"kind": "added", "text": text})
    return spans


def _apply_ratings(variant: dict[str, Any], ratings: list[dict[str, Any]]) -> dict[str, Any]:
    overrides = {
        (rating.get("case_id"), rating.get("check_index")): rating["human_passed"]
        for rating in ratings
        if isinstance(rating, dict)
        if rating.get("variant_name") == variant.get("name")
        and isinstance(rating.get("case_id"), str)
        and isinstance(rating.get("check_index"), int)
        and not isinstance(rating.get("check_index"), bool)
        and isinstance(rating.get("human_passed"), bool)
    }
    if not overrides:
        return variant
    rows = []
    for row in variant["rows"]:
        if not isinstance(row, dict) or not isinstance(row.get("checks"), list):
            rows.append(row)
            continue
        checks = [
            {**check, "passed": overrides.get((row.get("case_id"), index), check.get("passed"))}
            if isinstance(check, dict) else check
            for index, check in enumerate(row["checks"])
        ]
        rows.append({**row, "checks": checks})
    return {**variant, "rows": rows}


def _validate_same_dataset(
    old_eval: dict[str, Any], new_eval: dict[str, Any], old_variant: dict[str, Any], new_variant: dict[str, Any]
) -> None:
    old_dataset, new_dataset = old_eval.get("dataset_id"), new_eval.get("dataset_id")
    if old_dataset and new_dataset and old_dataset != new_dataset:
        raise ValueError("只能比较同一数据集上的两次实验")


def _select_variant(evaluation: dict[str, Any], name: str | None, side: str) -> dict[str, Any]:
    variants = evaluation.get("variants")
    if not isinstance(variants, list) or not variants:
        raise ValueError(f"{side}实验没有可比较的提示词版本")
    variants = [item for item in variants if isinstance(item, dict)]
    if name:
        selected = next((item for item in variants if item.get("name") == name), None)
        if selected is None:
            raise ValueError(f"找不到{side}实验的提示词版本")
        return selected
    if len(variants) != 1:
        raise ValueError(f"{side}实验包含多个提示词版本，请先选择版本")
    return variants[0]


def _rows_by_id(variant: dict[str, Any]) -> dict[str, dict[str, Any]]:
    rows = variant.get("rows")
    if not isinstance(rows, list):
        raise ValueError("实验结果缺少样本数据")
    result: dict[str, dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("实验结果包含无效样本，无法按稳定样本编号对齐")
        if not isinstance(row.get("case_id"), str) or not row["case_id"].strip():
            raise ValueError("实验结果缺少非空稳定样本编号，无法可靠对齐；不会按行号配对")
        if row["case_id"] in result:
            raise ValueError(f"样本编号重复：{row['case_id']}")
        result[row["case_id"]] = row
    return result


def _rows_by_id_with_unmatched(
    variant: dict[str, Any], side: str,
) -> tuple[dict[str, dict[str, Any]], dict[str, int], list[dict[str, Any]], set[str]]:
    rows = variant.get("rows")
    if not isinstance(rows, list):
        raise ValueError("实验结果缺少样本数据")
    grouped: dict[str, list[tuple[int, dict[str, Any]]]] = {}
    unmatched: list[dict[str, Any]] = []
    for row_index, row in enumerate(rows):
        if not isinstance(row, dict):
            unmatched.append({
                "side": side,
                "row_index": row_index,
                "case_id": None,
                "reason": "invalid_row",
                "row": row,
            })
            continue
        case_id = row.get("case_id")
        if not isinstance(case_id, str):
            reason = "missing_case_id" if case_id is None else "invalid_case_id"
            unmatched.append({
                "side": side,
                "row_index": row_index,
                "case_id": case_id,
                "reason": reason,
                "row": row,
            })
            continue
        if not case_id.strip():
            unmatched.append({
                "side": side,
                "row_index": row_index,
                "case_id": case_id,
                "reason": "missing_case_id",
                "row": row,
            })
            continue
        grouped.setdefault(case_id, []).append((row_index, row))

    result: dict[str, dict[str, Any]] = {}
    row_indexes: dict[str, int] = {}
    duplicate_ids = set()
    for case_id, entries in grouped.items():
        if len(entries) > 1:
            duplicate_ids.add(case_id)
            unmatched.extend({
                "side": side,
                "row_index": row_index,
                "case_id": case_id,
                "reason": "duplicate_case_id",
                "row": row,
            } for row_index, row in entries)
            continue
        row_indexes[case_id], result[case_id] = entries[0]
    return result, row_indexes, unmatched, duplicate_ids


def _experiment_info(evaluation: dict[str, Any], variant: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": evaluation.get("id"),
        "created_at": evaluation.get("created_at", ""),
        "model": variant.get("model") or evaluation.get("model", ""),
        "variant": variant.get("name", ""),
    }


def _matches_filter(sample: dict[str, Any], filter_by: str) -> bool:
    if filter_by == "regressions-only":
        return sample["status"] == "退化"
    return {
        "score": sample["score_changed"],
        "failure_category": sample["failure_category_changed"],
        "answer": sample["answer_changed"],
    }[filter_by]


def _cell(side: dict[str, Any] | None, key: str) -> Any:
    return side.get(key, "") if side else ""


def _passed_label(side: dict[str, Any] | None) -> str:
    return "" if side is None else ("通过" if side["passed"] else "失败")


__all__ = ["FILTERS", "build_comparison", "filter_comparison", "export_csv", "export_markdown"]
