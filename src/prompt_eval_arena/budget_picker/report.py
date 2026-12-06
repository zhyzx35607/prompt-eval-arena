"""已保存评测的自包含 HTML 比较报告。"""

import html
import json
from typing import Any

from .core import rank_configurations


def _e(value: Any) -> str:
    return html.escape(str(value if value is not None else "未知"))


def _money(value: float | None) -> str:
    return f"${value:,.4f}" if value is not None else "未知"


def _pretty(value: Any) -> str:
    return html.escape(json.dumps(value, ensure_ascii=False, indent=2))


def _cohort_label(configuration: dict[str, Any]) -> str:
    cases = ", ".join(configuration.get("case_ids", [])) or "未提供案例编号"
    scale = f"{configuration.get('score_metric', 'unknown')} / {configuration.get('score_scale', 'unknown')}"
    return f"{cases} · 评分尺度：{scale}"


def _case_rows(configuration: dict[str, Any]) -> str:
    rows = []
    for row in configuration.get("rows", []):
        checks = row.get("checks", [])
        checks_html = "".join(
            f"<li class='{ 'pass' if check.get('passed') else 'fail' }'>{'通过' if check.get('passed') else '未通过'} · "
            f"{_e(check.get('type'))}: {_e(check.get('detail'))}</li>"
            for check in checks if isinstance(check, dict)
        )
        outcome = "通过" if row.get("passed") is True else "未通过" if row.get("passed") is False else "未知"
        tags = ", ".join(row.get("tags", [])) or "无标签"
        usage = "未知" if row.get("input_tokens") is None or row.get("output_tokens") is None else (
            f"输入 {_e(row.get('input_tokens'))} 个 · 输出 {_e(row.get('output_tokens'))} 个令牌")
        if usage == "未知" and isinstance(row.get("usage"), dict):
            input_tokens = row["usage"].get("input_tokens", row["usage"].get("prompt_tokens"))
            output_tokens = row["usage"].get("output_tokens", row["usage"].get("completion_tokens"))
            if input_tokens is not None and output_tokens is not None:
                usage = f"输入 {_e(input_tokens)} 个 · 输出 {_e(output_tokens)} 个令牌"
        error = f"<p class='fail'>服务提供方错误：{_e(row.get('error'))}</p>" if row.get("error") else ""
        rows.append(
            f"<details class='case'><summary>{_e(row.get('case_id'))} · {outcome} · {_e(tags)}</summary>"
            f"<p>实测响应时间：{_e(row.get('latency_ms')) if row.get('latency_ms') is not None else '未测量'} 毫秒 · 令牌用量：{usage}</p>{error}"
            f"<div class='grid'><div><h4>输入</h4><pre>{_pretty(row.get('input'))}</pre></div>"
            f"<div><h4>预期答案</h4><pre>{_pretty(row.get('expected'))}</pre></div>"
            f"<div><h4>模型回答</h4><pre>{_e(row.get('response'))}</pre></div></div>"
            f"<ul>{checks_html}</ul>"
            f"<details><summary>渲染后的提示词</summary><pre>{_e(row.get('prompt'))}</pre></details></details>"
        )
    return "".join(rows)


def render_report(configurations: list[dict[str, Any]]) -> str:
    """Render configuration trade-offs and evidence without external assets."""
    ranked = rank_configurations(configurations)
    grouped: dict[str, list[dict[str, Any]]] = {}
    for candidate in ranked:
        grouped.setdefault(candidate.get("cohort_id", "[]"), []).append(candidate)

    cohort_sections = []
    for candidates in grouped.values():
        first = candidates[0]
        choices = [candidate for candidate in candidates
                   if candidate.get("eligible") and candidate.get("estimated_cost_per_1000") is not None]
        recommendation = choices[0] if choices else None
        if recommendation:
            recommendation_html = (
                f"<p class='recommendation'><strong>推荐配置：{_e(recommendation.get('model'))} / "
                f"{_e(recommendation.get('variant'))}</strong> — 案例通过率 {_e(recommendation.get('case_pass_rate'))}，"
                f"每 1,000 次请求预估费用 {_money(recommendation.get('estimated_cost_per_1000'))}，"
                f"平均实测响应时间 {_e(recommendation.get('avg_latency_ms')) if recommendation.get('avg_latency_ms') is not None else '未知'} 毫秒。</p>"
            )
        else:
            has_quality_match = any(candidate.get("qualifies") for candidate in candidates)
            if has_quality_match:
                recommendation_html = "<p class='recommendation'>存在符合质量目标的配置，但费用未知。选择成本最低的配置前，请先填写输入和输出令牌价格，并确保已记录用量。</p>"
            else:
                recommendation_html = "<p class='recommendation'>此组案例中没有配置同时符合所选质量目标和请求预算。</p>"

        table_rows = []
        for index, candidate in enumerate(candidates, 1):
            status = "符合条件" if candidate.get("qualifies") else "低于质量目标"
            if not candidate.get("compatible_score_scale", True):
                status = f"评分尺度不兼容：{candidate.get('score_metric')} / {candidate.get('score_scale')}"
            elif candidate.get("qualifies") and candidate.get("cost_status") == "unknown":
                status = "费用未知，预算尚未验证" if candidate.get("request_budget_per_1000") is not None else "符合质量目标，费用未知"
            elif candidate.get("request_budget_per_1000") is not None and not candidate.get("within_budget"):
                status = "超出预算"
            if candidate.get("case_pass_rate") is None:
                quality = "未知"
            else:
                quality = f"{candidate['case_pass_rate']:.1%}"
            reason_translations = {
                "input token price not entered": "未填写输入令牌价格",
                "output token price not entered": "未填写输出令牌价格",
                "no cases selected": "未选择案例",
            }
            reasons = "；".join(
                reason_translations.get(reason, reason.replace("token usage missing for ", "缺少用量的案例数：").replace(" of ", " / ").replace(" cases", " 个案例"))
                for reason in candidate.get("cost_unknown_reasons", [])
            )
            cost = _money(candidate.get("estimated_cost_per_1000"))
            if reasons:
                cost += f"<small>{_e(reasons)}</small>"
            input_tokens = candidate.get("mean_input_tokens")
            output_tokens = candidate.get("mean_output_tokens")
            usage = "未知" if input_tokens is None or output_tokens is None else f"{input_tokens:.1f} / {output_tokens:.1f}"
            latency = f"{candidate['avg_latency_ms']:.1f} 毫秒" if candidate.get("avg_latency_ms") is not None else "未知"
            table_rows.append(
                f"<tr class={'selected' if candidate is recommendation else ''}><td>{index}</td><td>{_e(candidate.get('model'))}<small>{_e(candidate.get('provider'))} · {_e(candidate.get('variant'))}</small></td>"
                f"<td>{quality}<small>{_e(candidate.get('score_metric', 'case_pass_rate'))} · {candidate.get('passed_cases', 0)}/{candidate.get('case_count', 0)} 个案例</small></td>"
                f"<td>{usage}<small>每次请求的平均输入 / 输出令牌数</small></td><td>{latency}</td><td>{cost}</td><td>{_e(status)}</td></tr>"
            )
        items = []
        for candidate in candidates:
            items.append(
                f"<details class='candidate'><summary>{_e(candidate.get('model'))} / {_e(candidate.get('variant'))} — "
                f"{candidate.get('case_count', 0)} 个相关案例</summary>"
                f"<p>评测编号：{_e(candidate.get('evaluation_id'))} · {_e(candidate.get('created_at'))}</p>"
                f"<details><summary>提示词模板</summary><pre>{_e(candidate.get('template'))}</pre></details>"
                f"{_case_rows(candidate)}</details>"
            )
        cohort_sections.append(
            f"<section><h2>案例组：{_e(_cohort_label(first))}</h2>{recommendation_html}"
            f"<div class='table-wrap'><table><thead><tr><th>排名</th><th>配置</th><th>质量</th><th>令牌用量</th><th>平均响应时间</th><th>预估费用 / 1,000 次请求</th><th>目标状态</th></tr></thead>"
            f"<tbody>{''.join(table_rows)}</tbody></table></div><h3>相关案例结果</h3>{''.join(items)}</section>"
        )

    if not configurations:
        cohort_sections.append("<p>没有找到已保存的配置。</p>")
    first_candidate = configurations[0] if configurations else {}
    min_score = first_candidate.get("min_score", 0)
    input_price = first_candidate.get("input_price_per_million")
    output_price = first_candidate.get("output_price_per_million")
    budget = first_candidate.get("request_budget_per_1000")
    budget_text = f"每 1,000 次请求最高 ${budget:,.4f}" if budget is not None else "未设置请求预算"
    return (
        "<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width'>"
        "<title>预算配置建议</title><style>body{font:16px/1.5 system-ui,sans-serif;max-width:1400px;margin:2rem auto;padding:0 1rem;color:#182230}"
        "section{margin:2.5rem 0;border-top:2px solid #d0d5dd;padding-top:1rem}.recommendation{padding:1rem;background:#ecfdf3;border-left:4px solid #12b76a}"
        ".table-wrap{overflow-x:auto}table{border-collapse:collapse;width:100%;min-width:950px}td,th{border:1px solid #d0d5dd;padding:.65rem;text-align:left;vertical-align:top}"
        "small{display:block;color:#667085;font-size:.85em}tr.selected{background:#f0fdf4}.candidate,.case{border:1px solid #d0d5dd;border-radius:6px;padding:.6rem;margin:.65rem 0}"
        "summary{cursor:pointer;font-weight:600}pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#f2f4f7;padding:.75rem;border-radius:5px;margin:.3rem 0}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,260px),1fr));gap:.8rem}"
        ".pass{color:#027a48}.fail{color:#b42318}ul{padding-left:1.5rem}@media print{body{font-size:11px}details{break-inside:avoid}}</style></head><body>"
        f"<h1>预算评估</h1><p>案例最低通过率：{min_score:.1%} · 请求预算：{_e(budget_text)}。</p>"
        f"<p>已填写价格：输入 {_money(input_price)} / 每百万个令牌，输出 {_money(output_price)} / 每百万个令牌。费用根据已记录的用量估算，并按相同案例构成折算为 1,000 次请求。缺失的用量或价格会标记为未知。</p>"
        "<p>每个分组只比较使用相同案例和评分尺度进行评测的配置。案例通过率表示所有检查项均通过的案例所占比例。</p>"
        f"{''.join(cohort_sections)}</body></html>"
    )
