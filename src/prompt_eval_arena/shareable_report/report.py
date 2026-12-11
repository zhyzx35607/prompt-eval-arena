"""Self-contained HTML reports for saved prompt evaluation runs."""

import html
import json
import re
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterable


def _e(value: Any) -> str:
    return html.escape(str(value if value is not None else "未知"))


def _pretty(value: Any) -> str:
    return html.escape(json.dumps(value, ensure_ascii=False, indent=2))


def _secret_values(value: Any) -> set[str]:
    secrets = set()
    if isinstance(value, dict):
        for key, item in value.items():
            field = str(key).lower().replace("-", "_")
            secret_fields = ("api_key", "apikey", "token", "secret", "password", "authorization")
            if any(name in field for name in secret_fields):
                if isinstance(item, str) and len(item) >= 4:
                    secrets.add(item)
            secrets.update(_secret_values(item))
    elif isinstance(value, list):
        for item in value:
            secrets.update(_secret_values(item))
    return secrets


def _safe_error(value: Any, secrets: Iterable[str]) -> str:
    message = str(value)
    for secret in sorted(secrets, key=len, reverse=True):
        message = message.replace(secret, "[已隐藏]")
    message = re.sub(
        r"(?i)\bAuthorization\s*[:=]\s*(?:(?:Bearer|Basic)\s+)?(?:\"[^\"]*\"|'[^']*'|[^\s,;]+)",
        "Authorization: [已隐藏]",
        message,
    )
    message = re.sub(
        r"(?i)(\b(?:api[_-]?key|access[_-]?token|refresh[_-]?token|auth|client[_-]?secret|password|secret)\b\s*[:=]\s*)(?P<quote>[\"']?)[^\"'\s,;}\]]+(?P=quote)",
        r"\1\g<quote>[已隐藏]\g<quote>",
        message,
    )
    message = re.sub(
        r"(?i)\bBearer\s+(?:\"[^\"]*\"|'[^']*'|[^\s,;]+)",
        "Bearer [已隐藏]",
        message,
    )
    message = re.sub(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{12,}\b", "[已隐藏]", message)
    return message


def _outcome(row: dict[str, Any]) -> tuple[str, str]:
    if row.get("passed") is True:
        return "通过", "pass"
    if row.get("passed") is False:
        return "未通过", "fail"
    return "未知", "unknown"


def _money(value: Any) -> str:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return "未知"
    # Keep the existing ten-significant-digit precision without exposing
    # scientific notation for the small estimates common in token pricing.
    amount = Decimal(format(value, ".10g"))
    return f"${format(amount, 'f')}"


def _token_count(value: Any) -> str:
    return f"{value:,}" if isinstance(value, int) and not isinstance(value, bool) else "未知"


def _variant_summary(variant: dict[str, Any], cost: dict[str, Any] | None = None) -> str:
    passed = variant.get("passed_cases", 0)
    count = variant.get("case_count", 0)
    rate = variant.get("pass_rate")
    rate_text = f"{rate:.1%}" if isinstance(rate, (int, float)) else "未知"
    latency = variant.get("avg_latency_ms")
    latency_text = f"{latency:.1f} 毫秒" if isinstance(latency, (int, float)) else "未知"
    cost_cells = ""
    if cost is not None:
        input_tokens = _token_count(cost.get("total_input_tokens"))
        output_tokens = _token_count(cost.get("total_output_tokens"))
        input_price = _money(cost.get("input_price_per_million"))
        output_price = _money(cost.get("output_price_per_million"))
        estimated = _money(cost.get("estimated_cost_usd"))
        cost_cells = (
            f"<td>{input_tokens} / {output_tokens}</td>"
            f"<td>{input_price} / {output_price}</td><td>{estimated}</td>"
        )
    return (
        f"<tr><th>{_e(variant.get('name'))}<small>模型：{_e(variant.get('model'))}</small></th>"
        f"<td>{_e(passed)} / {_e(count)}（{rate_text}）</td>"
        f"<td>{latency_text}</td>{cost_cells}</tr>"
    )


def _variant_configuration(variant: dict[str, Any], evaluation: dict[str, Any]) -> str:
    settings = variant.get("generation_settings")
    if not isinstance(settings, dict):
        settings = evaluation.get("generation_settings")
    if not isinstance(settings, dict):
        settings = {}
    provider = settings.get("provider", evaluation.get("provider", "未知"))
    temperature = settings.get("temperature", evaluation.get("temperature", "未知"))
    details = (
        f"<dl><dt>服务方</dt><dd>{_e(provider)}</dd>"
        f"<dt>模型</dt><dd>{_e(settings.get('model', variant.get('model')))}</dd>"
        f"<dt>温度</dt><dd>{_e(temperature)}</dd></dl>"
    )
    template = variant.get("template")
    if template is not None:
        details += f"<h4>提示词模板</h4><pre>{_e(template)}</pre>"
    return f"<details class='configuration'><summary>运行配置</summary>{details}</details>"


def _case_details(
    variant: dict[str, Any],
    variant_index: int,
    cost: dict[str, Any] | None = None,
    secrets: Iterable[str] = (),
) -> str:
    cost_rows = {
        row.get("case_id"): row for row in cost.get("rows", [])
        if isinstance(row, dict)
    } if cost is not None and isinstance(cost.get("rows"), list) else {}
    rows = []
    for row_index, row in enumerate(variant.get("rows", [])):
        if not isinstance(row, dict):
            continue
        outcome, outcome_class = _outcome(row)
        checks = []
        for check in row.get("checks", []):
            if not isinstance(check, dict):
                continue
            check_passed = check.get("passed") is True
            checks.append(
                f"<li class='{'pass' if check_passed else 'fail'}'>"
                f"{'通过' if check_passed else '未通过'} · {_e(check.get('type'))}：{_e(check.get('detail'))}</li>"
            )
        latency = row.get("latency_ms")
        latency_text = f"{_e(latency)} 毫秒" if isinstance(latency, (int, float)) else "未测量"
        error = f"<p class='fail'>错误：{_e(_safe_error(row.get('error'), secrets))}</p>" if row.get("error") else ""
        case = row.get("case") if isinstance(row.get("case"), dict) else {}
        input_value = row.get("input", case.get("input"))
        expected = row.get("expected", case.get("expected"))
        expected_html = (
            f"<div><h4>参考答案</h4><pre>{_pretty(expected)}</pre></div>"
            if expected is not None else ""
        )
        usage_html = ""
        if cost is not None:
            usage = cost_rows.get(row.get("case_id"), {})
            estimated = _money(usage.get("estimated_cost_usd"))
            usage_html = (
                f"<p class='usage'>令牌用量：输入 {_token_count(usage.get('input_tokens'))} / "
                f"输出 {_token_count(usage.get('output_tokens'))} · 费用估算：{estimated}</p>"
            )
        rows.append(
            f"<details class='case' data-case-id='{_e(row.get('case_id'))}' "
            f"data-outcome='{outcome_class}'><summary>{_e(row.get('case_id'))} · "
            f"<span class='{outcome_class}'>{outcome}</span> · {latency_text}</summary>"
            f"{error}{usage_html}<div class='grid'><div><h4>输入</h4><pre>{_pretty(input_value)}</pre></div>"
            f"<div><h4>模型回答</h4><pre>{_e(row.get('response', ''))}</pre></div>{expected_html}</div>"
            f"<ul>{''.join(checks) or '<li>没有评分检查项</li>'}</ul></details>"
        )
    return "".join(rows) or "<p>此变体没有逐题结果。</p>"


def _error_summary(variants: list[dict[str, Any]]) -> str:
    """Summarize failed samples and failed check types before the case details."""
    rows = []
    has_failures = False
    for variant in variants:
        samples = [row for row in variant.get("rows", []) if isinstance(row, dict)]
        failed = [row for row in samples if row.get("passed") is False]
        has_failures = has_failures or bool(failed)
        request_errors = sum(bool(row.get("error")) for row in failed)
        checks_by_type: dict[str, int] = {}
        for row in failed:
            for check in row.get("checks", []):
                if isinstance(check, dict) and check.get("passed") is False:
                    check_type = str(check.get("type") or "未分类")
                    checks_by_type[check_type] = checks_by_type.get(check_type, 0) + 1
        checks = "、".join(
            f"{_e(check_type)}（{count}）"
            for check_type, count in sorted(checks_by_type.items(), key=lambda item: (-item[1], item[0]))
        ) or "无评分项失败"
        rows.append(
            f"<tr><th>{_e(variant.get('name'))}</th><td>{len(failed)} / {len(samples)}</td>"
            f"<td>{request_errors}</td><td>{checks}</td></tr>"
        )
    if not has_failures:
        return "<p>所选版本没有失败样本。</p>"
    return (
        "<div class='table-wrap'><table><thead><tr><th>提示词版本</th><th>失败样本</th>"
        "<th>请求错误</th><th>失败评分项类型（次数）</th></tr></thead><tbody>"
        f"{''.join(rows)}</tbody></table></div>"
    )


def render_report(evaluation: dict[str, Any], variant_names: Iterable[str] | None = None) -> str:
    """Render a complete, dependency-free HTML report for one saved evaluation.

    ``variant_names`` selects prompt variants by their displayed name. The report
    shows each selected variant's run configuration, case scores, expected answers,
    model responses, and measured latency.
    """
    variants = evaluation.get("variants", [])
    if not isinstance(variants, list):
        raise ValueError("评测结果中缺少有效的变体列表")

    if variant_names is not None:
        wanted = list(dict.fromkeys(variant_names))
        known = {item.get("name") for item in variants if isinstance(item, dict)}
        missing = set(wanted) - known
        if missing:
            raise ValueError(f"找不到所选变体：{', '.join(sorted(missing))}")
        variants = [item for item in variants if isinstance(item, dict) and item.get("name") in wanted]
    else:
        variants = [item for item in variants if isinstance(item, dict)]

    if not variants:
        raise ValueError("请选择至少一个可报告的模型变体")

    cost_report = evaluation.get("cost_report")
    secrets = _secret_values(evaluation)
    cost_candidates = cost_report.get("candidates", []) if isinstance(cost_report, dict) else []
    candidates_by_variant = {
        (item.get("variant"), item.get("model")): item
        for item in cost_candidates if isinstance(item, dict)
    } if isinstance(cost_candidates, list) else {}
    show_cost = isinstance(cost_report, dict)

    def variant_cost(variant: dict[str, Any]) -> dict[str, Any] | None:
        return candidates_by_variant.get((variant.get("name"), variant.get("model")))

    summary = "".join(
        _variant_summary(variant, (variant_cost(variant) or {}) if show_cost else None)
        for variant in variants
    )
    sections = "".join(
        f"<section><h2>{_e(variant.get('name'))}</h2>"
        f"<p class='model'>模型：{_e(variant.get('model'))} · 提示词变体：{_e(variant.get('name'))}</p>"
        f"{_variant_configuration(variant, evaluation)}"
        f"{_case_details(variant, variant_index, variant_cost(variant) if show_cost else None, secrets)}</section>"
        for variant_index, variant in enumerate(variants)
    )
    model_names = list(dict.fromkeys(
        variant.get("model") for variant in variants if variant.get("model")
    ))
    experiment_id = evaluation.get("id", "未知")
    created_at = evaluation.get("created_at", "未知")
    case_count = evaluation.get("case_count", "未知")
    selected_tags = evaluation.get("selected_tags")
    experiment_config = []
    if evaluation.get("dataset_id"):
        experiment_config.append(f"<dt>数据集</dt><dd>{_e(evaluation['dataset_id'])}</dd>")
    if evaluation.get("baseline_name") or evaluation.get("baseline_id"):
        experiment_config.append(
            f"<dt>基线</dt><dd>{_e(evaluation.get('baseline_name', evaluation.get('baseline_id')))}</dd>"
        )
    if selected_tags:
        experiment_config.append(f"<dt>筛选标签</dt><dd>{_e('、'.join(map(str, selected_tags)))}</dd>")
        tag_match = evaluation.get("tag_match", "any")
        tag_match_text = "全部标签均需匹配" if tag_match == "all" else "任一标签匹配"
        experiment_config.append(f"<dt>标签匹配方式</dt><dd>{tag_match_text}</dd>")
    if experiment_config:
        experiment_config_html = f"<dl class='experiment-config'>{''.join(experiment_config)}</dl>"
    else:
        experiment_config_html = ""
    cost_table_headers = (
        "<th>输入 / 输出令牌</th><th>输入 / 输出单价（美元 / 百万令牌）</th><th>估算费用（美元）</th>"
        if show_cost else ""
    )
    return (
        "<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'>"
        f"<title>模型评测报告 · {_e(experiment_id)}</title>"
        "<style>body{font:16px/1.55 system-ui,-apple-system,'Segoe UI',sans-serif;max-width:1200px;margin:2rem auto;padding:0 1rem;color:#182230}"
        "h1{margin-bottom:.25rem}p.meta,small{color:#667085}small{display:block;font-size:.85em;font-weight:400}"
        ".report-controls{display:flex;align-items:end;flex-wrap:wrap;gap:.75rem;padding:1rem;background:#f2f4f7;border-radius:8px}"
        ".report-controls label{display:grid;gap:.25rem;font-weight:600}.report-controls input,.report-controls select,.report-controls button{font:inherit;padding:.45rem .6rem;border:1px solid #98a2b3;border-radius:5px;background:#fff;color:inherit}"
        ".report-controls input{min-width:min(24rem,70vw)}.report-controls button{cursor:pointer}.report-status{align-self:center;margin:0;color:#475467}"
        "section{margin:2rem 0;border-top:2px solid #d0d5dd;padding-top:1rem}.table-wrap{overflow-x:auto}"
        "table{border-collapse:collapse;width:100%;min-width:560px}td,th{border:1px solid #d0d5dd;padding:.7rem;text-align:left;vertical-align:top}"
        ".case{border:1px solid #d0d5dd;border-radius:6px;padding:.6rem;margin:.65rem 0}.case[hidden]{display:none}"
        "summary{cursor:pointer;font-weight:600}"
        "pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#f2f4f7;padding:.75rem;border-radius:5px;margin:.3rem 0}"
        ".grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,280px),1fr));gap:.8rem}"
        ".pass{color:#027a48}.fail{color:#b42318}.unknown{color:#667085}ul{padding-left:1.5rem}"
        "dl{display:grid;grid-template-columns:max-content 1fr;gap:.3rem .8rem;margin:.6rem 0}dt{font-weight:600}dd{margin:0;overflow-wrap:anywhere}"
        ".configuration{border:1px solid #d0d5dd;border-radius:6px;padding:.6rem;margin:.8rem 0}"
        "@media print{body{font-size:11px;margin:0;max-width:none}.report-controls{display:none}details:not([open])>:not(summary){display:block!important}"
        "details,section{break-inside:auto}.case{break-inside:avoid}summary{list-style:none;cursor:default}}</style></head><body>"
        "<header><h1>模型评测对比报告</h1>"
        f"<p class='meta'>实验编号：{_e(experiment_id)} · 运行时间：{_e(created_at)} · 案例数：{_e(case_count)}</p>"
        f"<p>参与模型：{_e('、'.join(str(name) for name in model_names) or '未知')} · "
        f"评分口径：{_e(evaluation.get('score_metric', 'case_pass_rate'))} / {_e(evaluation.get('score_scale', '0_to_1'))}</p></header>"
        f"{experiment_config_html}"
        "<h2>整体对比</h2><div class='table-wrap'><table><thead><tr><th>提示词变体 / 模型</th>"
        f"<th>通过案例</th><th>平均响应时间</th>{cost_table_headers}</tr></thead><tbody>{summary}</tbody></table></div>"
        f"<h2>错误概况</h2>{_error_summary(variants)}"
        "<h2>逐题回答与评分</h2><div class='report-controls' aria-label='结果筛选和样本定位'>"
        "<label for='sample-search'>搜索样本<input id='sample-search' type='search' placeholder='输入样本编号、输入内容或回答'></label>"
        "<label for='sample-outcome'>评分结果<select id='sample-outcome'><option value='all'>全部结果</option>"
        "<option value='pass'>通过</option><option value='fail'>未通过</option><option value='unknown'>未知</option></select></label>"
        "<button id='locate-sample' type='button'>定位样本</button><p id='report-status' class='report-status' role='status' aria-live='polite'></p></div>"
        f"{sections}<script>(function(){{"
        "const samples=[...document.querySelectorAll('.case')];"
        "const search=document.getElementById('sample-search');"
        "const outcome=document.getElementById('sample-outcome');"
        "const status=document.getElementById('report-status');"
        "function visibleSamples(){const query=search.value.trim().toLocaleLowerCase();"
        "const selected=outcome.value;let count=0;"
        "for(const sample of samples){const matchesText=!query||sample.textContent.toLocaleLowerCase().includes(query);"
        "const matchesOutcome=selected==='all'||sample.dataset.outcome===selected;"
        "sample.hidden=!(matchesText&&matchesOutcome);if(!sample.hidden)count++;}"
        "status.textContent=`当前显示 ${count} / ${samples.length} 个结果`;return samples.filter(sample=>!sample.hidden);}"
        "search.addEventListener('input',visibleSamples);outcome.addEventListener('change',visibleSamples);"
        "document.getElementById('locate-sample').addEventListener('click',()=>{"
        "const match=visibleSamples()[0];if(!match){status.textContent='没有符合条件的样本';return;}"
        "match.open=true;match.scrollIntoView({behavior:'smooth',block:'center'});});"
        "search.addEventListener('keydown',event=>{if(event.key==='Enter')document.getElementById('locate-sample').click();});"
        "visibleSamples();})();</script></body></html>"
    )


def write_report(
    evaluation: dict[str, Any], destination: str | Path, variant_names: Iterable[str] | None = None,
) -> Path:
    """Write a UTF-8 HTML report and return its path."""
    path = Path(destination)
    path.write_text(render_report(evaluation, variant_names), encoding="utf-8")
    return path
