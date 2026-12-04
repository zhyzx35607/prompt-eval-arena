"""Small self-contained HTML comparison report for saved evaluations."""

import html
import json
from typing import Any

from .core import rank_configurations


def _e(value: Any) -> str:
    return html.escape(str(value if value is not None else "Unknown"))


def _money(value: float | None) -> str:
    return f"${value:,.4f}" if value is not None else "Unknown"


def _pretty(value: Any) -> str:
    return html.escape(json.dumps(value, ensure_ascii=False, indent=2))


def _cohort_label(configuration: dict[str, Any]) -> str:
    cases = ", ".join(configuration.get("case_ids", [])) or "No case IDs"
    scale = f"{configuration.get('score_metric', 'unknown')} / {configuration.get('score_scale', 'unknown')}"
    return f"{cases} · score scale: {scale}"


def _case_rows(configuration: dict[str, Any]) -> str:
    rows = []
    for row in configuration.get("rows", []):
        checks = row.get("checks", [])
        checks_html = "".join(
            f"<li class='{ 'pass' if check.get('passed') else 'fail' }'>{'PASS' if check.get('passed') else 'FAIL'} · "
            f"{_e(check.get('type'))}: {_e(check.get('detail'))}</li>"
            for check in checks if isinstance(check, dict)
        )
        outcome = "PASS" if row.get("passed") is True else "FAIL" if row.get("passed") is False else "Unknown"
        tags = ", ".join(row.get("tags", [])) or "No tags"
        usage = "Unknown" if row.get("input_tokens") is None or row.get("output_tokens") is None else (
            f"{_e(row.get('input_tokens'))} input · {_e(row.get('output_tokens'))} output tokens")
        if usage == "Unknown" and isinstance(row.get("usage"), dict):
            input_tokens = row["usage"].get("input_tokens", row["usage"].get("prompt_tokens"))
            output_tokens = row["usage"].get("output_tokens", row["usage"].get("completion_tokens"))
            if input_tokens is not None and output_tokens is not None:
                usage = f"{_e(input_tokens)} input · {_e(output_tokens)} output tokens"
        error = f"<p class='fail'>Provider error: {_e(row.get('error'))}</p>" if row.get("error") else ""
        rows.append(
            f"<details class='case'><summary>{_e(row.get('case_id'))} · {outcome} · {_e(tags)}</summary>"
            f"<p>Measured latency: {_e(row.get('latency_ms')) if row.get('latency_ms') is not None else 'Not measured'} ms · Token usage: {usage}</p>{error}"
            f"<div class='grid'><div><h4>Input</h4><pre>{_pretty(row.get('input'))}</pre></div>"
            f"<div><h4>Expected</h4><pre>{_pretty(row.get('expected'))}</pre></div>"
            f"<div><h4>Response</h4><pre>{_e(row.get('response'))}</pre></div></div>"
            f"<ul>{checks_html}</ul>"
            f"<details><summary>Rendered prompt</summary><pre>{_e(row.get('prompt'))}</pre></details></details>"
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
                f"<p class='recommendation'><strong>Recommended: {_e(recommendation.get('model'))} / "
                f"{_e(recommendation.get('variant'))}</strong> — quality {_e(recommendation.get('case_pass_rate'))} "
                f"case pass rate, {_money(recommendation.get('estimated_cost_per_1000'))} per 1,000 requests, "
                f"{_e(recommendation.get('avg_latency_ms')) if recommendation.get('avg_latency_ms') is not None else 'Unknown'} ms average measured latency.</p>"
            )
        else:
            has_quality_match = any(candidate.get("qualifies") for candidate in candidates)
            if has_quality_match:
                recommendation_html = "<p class='recommendation'>Quality-qualified configurations exist, but none has a known cost. Enter both token prices and ensure usage is recorded before choosing the cheapest.</p>"
            else:
                recommendation_html = "<p class='recommendation'>No configuration meets the selected quality and request budget in this cohort.</p>"

        table_rows = []
        for index, candidate in enumerate(candidates, 1):
            status = "Qualifies" if candidate.get("qualifies") else "Below quality target"
            if not candidate.get("compatible_score_scale", True):
                status = f"Incompatible score scale: {candidate.get('score_metric')} / {candidate.get('score_scale')}"
            elif candidate.get("qualifies") and candidate.get("cost_status") == "unknown":
                status = "Cost unknown; budget unverified" if candidate.get("request_budget_per_1000") is not None else "Quality qualifies; cost unknown"
            elif candidate.get("request_budget_per_1000") is not None and not candidate.get("within_budget"):
                status = "Over budget"
            if candidate.get("case_pass_rate") is None:
                quality = "Unknown"
            else:
                quality = f"{candidate['case_pass_rate']:.1%}"
            reasons = "; ".join(candidate.get("cost_unknown_reasons", []))
            cost = _money(candidate.get("estimated_cost_per_1000"))
            if reasons:
                cost += f"<small>{_e(reasons)}</small>"
            input_tokens = candidate.get("mean_input_tokens")
            output_tokens = candidate.get("mean_output_tokens")
            usage = "Unknown" if input_tokens is None or output_tokens is None else f"{input_tokens:.1f} / {output_tokens:.1f}"
            latency = f"{candidate['avg_latency_ms']:.1f} ms" if candidate.get("avg_latency_ms") is not None else "Unknown"
            table_rows.append(
                f"<tr class={'selected' if candidate is recommendation else ''}><td>{index}</td><td>{_e(candidate.get('model'))}<small>{_e(candidate.get('provider'))} · {_e(candidate.get('variant'))}</small></td>"
                f"<td>{quality}<small>{_e(candidate.get('score_metric', 'case_pass_rate'))} · {candidate.get('passed_cases', 0)}/{candidate.get('case_count', 0)} cases</small></td>"
                f"<td>{usage}<small>mean input / output tokens per request</small></td><td>{latency}</td><td>{cost}</td><td>{_e(status)}</td></tr>"
            )
        items = []
        for candidate in candidates:
            items.append(
                f"<details class='candidate'><summary>{_e(candidate.get('model'))} / {_e(candidate.get('variant'))} — "
                f"{candidate.get('case_count', 0)} supporting cases</summary>"
                f"<p>Evaluation: {_e(candidate.get('evaluation_id'))} · {_e(candidate.get('created_at'))}</p>"
                f"<details><summary>Prompt template</summary><pre>{_e(candidate.get('template'))}</pre></details>"
                f"{_case_rows(candidate)}</details>"
            )
        cohort_sections.append(
            f"<section><h2>Case cohort: {_e(_cohort_label(first))}</h2>{recommendation_html}"
            f"<div class='table-wrap'><table><thead><tr><th>Rank</th><th>Configuration</th><th>Quality</th><th>Token usage</th><th>Average latency</th><th>Estimated cost / 1,000</th><th>Target status</th></tr></thead>"
            f"<tbody>{''.join(table_rows)}</tbody></table></div><h3>Supporting case results</h3>{''.join(items)}</section>"
        )

    if not configurations:
        cohort_sections.append("<p>No saved configurations were found.</p>")
    first_candidate = configurations[0] if configurations else {}
    min_score = first_candidate.get("min_score", 0)
    input_price = first_candidate.get("input_price_per_million")
    output_price = first_candidate.get("output_price_per_million")
    budget = first_candidate.get("request_budget_per_1000")
    budget_text = f"${budget:,.4f} maximum per 1,000 requests" if budget is not None else "No request budget entered"
    return (
        "<!doctype html><html lang='en'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width'>"
        "<title>Budget Picker recommendations</title><style>body{font:16px/1.5 system-ui,sans-serif;max-width:1400px;margin:2rem auto;padding:0 1rem;color:#182230}"
        "section{margin:2.5rem 0;border-top:2px solid #d0d5dd;padding-top:1rem}.recommendation{padding:1rem;background:#ecfdf3;border-left:4px solid #12b76a}"
        ".table-wrap{overflow-x:auto}table{border-collapse:collapse;width:100%;min-width:950px}td,th{border:1px solid #d0d5dd;padding:.65rem;text-align:left;vertical-align:top}"
        "small{display:block;color:#667085;font-size:.85em}tr.selected{background:#f0fdf4}.candidate,.case{border:1px solid #d0d5dd;border-radius:6px;padding:.6rem;margin:.65rem 0}"
        "summary{cursor:pointer;font-weight:600}pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#f2f4f7;padding:.75rem;border-radius:5px;margin:.3rem 0}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,260px),1fr));gap:.8rem}"
        ".pass{color:#027a48}.fail{color:#b42318}ul{padding-left:1.5rem}@media print{body{font-size:11px}details{break-inside:avoid}}</style></head><body>"
        f"<h1>Budget Picker</h1><p>Quality target: {min_score:.1%} case pass rate · Request budget: {_e(budget_text)}.</p>"
        f"<p>Entered prices: input {_money(input_price)} / 1M tokens; output {_money(output_price)} / 1M tokens. Cost estimates use recorded usage and represent 1,000 requests with the same case mix. Missing usage or prices remain unknown.</p>"
        "<p>Each section compares only configurations evaluated on the same case cohort and scoring scale. For case pass rate, quality is the fraction of supporting cases that passed all checks.</p>"
        f"{''.join(cohort_sections)}</body></html>"
    )
