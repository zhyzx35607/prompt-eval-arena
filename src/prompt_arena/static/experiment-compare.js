const $ = (selector) => document.querySelector(selector);
const sides = ["baseline", "candidate"];
const initialQuery = new URLSearchParams(location.search);
const state = {
  evaluations: [], comparison: null, busy: false, blindPreferenceBusy: false,
  blindPreferencePreview: null, selectedTags: new Set(initialQuery.getAll("tags")),
};
const unmatchedReasonLabels = {
  duplicate_case_id: "样本编号重复，无法安全配对",
  invalid_case_id: "样本编号格式无效",
  invalid_row: "样本记录格式无效",
  missing_case_id: "缺少样本编号",
};

function node(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text != null) element.textContent = text;
  return element;
}

function display(value) {
  return value == null || value === "" ? "（无）" : typeof value === "string" ? value : JSON.stringify(value, null, 2);
}

function score(value) { return value == null ? "未评分" : `${Number(value).toFixed(1)} 分`; }
function average(value) { return value == null ? "暂不可用" : `${Number(value).toFixed(1)} 分`; }
function delta(value) { return value == null ? "不适用" : `${value > 0 ? "+" : ""}${Number(value).toFixed(1)} 分`; }
function incomparable(sample) {
  if (!sample.baseline || !sample.candidate) return false;
  const status = String(sample.status || "").trim().toLowerCase();
  return sample.score_comparable === false || [
    "不可比较", "无法比较", "incomparable", "not_comparable", "not-comparable", "not comparable",
  ].includes(status);
}
function comparisonReason(sample) {
  const reason = sample.comparability_reason || sample.comparison_reason;
  return ({
    scoring_basis_mismatch: "两侧评分依据不同",
    missing_scoring_basis: "至少一侧缺少评分依据",
    missing_baseline: "基线未运行该样本",
    missing_candidate: "候选未运行该样本",
  })[reason] || reason || "评分依据不同或不完整";
}
function showError(error) { $("#page-error").textContent = error.message; $("#page-error").hidden = false; }
function selection(side) { return state.evaluations.find((item) => item.id === $(`#${side}-evaluation`).value); }

async function api(url, options) {
  const response = await fetch(url, options);
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || `请求失败（${response.status}）`);
  return data;
}

function updateControls() {
  const ready = sides.every((side) => $(`#${side}-evaluation`).value && $(`#${side}-variant`).value);
  const baseline = selection("baseline");
  const candidate = selection("candidate");
  const mismatch = baseline?.dataset_id && candidate?.dataset_id && baseline.dataset_id !== candidate.dataset_id;
  const same = baseline && candidate && baseline.id === candidate.id;
  const locked = state.busy || state.blindPreferenceBusy;
  $("#compare-button").disabled = locked || !ready || Boolean(mismatch) || Boolean(same);
  $("#compare-button").textContent = state.busy ? "正在处理…" : "开始对比";
  $("#import-evaluation").disabled = locked;
  for (const side of sides) {
    $(`#${side}-evaluation`).disabled = locked || !state.evaluations.length;
    $(`#${side}-variant`).disabled = locked || !selection(side)?.variants?.length;
  }
  if (!state.busy) $("#page-status").textContent = mismatch ? "请选择同一数据集上的两次实验。"
    : same ? "请选择两次不同的实验。" : ready ? "已选择两次实验，可以开始对比。"
      : state.evaluations.length ? "请选择基线、候选实验和提示词版本。" : "暂无已保存实验，请先导入评测 JSON 或回到工作台运行评测。";
  $("#blind-preference-preview").disabled = !state.comparison || locked;
  $("#blind-preference-preview").textContent = state.blindPreferenceBusy ? "正在计算…" : "重新计算题数";
  $("#blind-preference-start").disabled = !state.comparison || !state.blindPreferencePreview
    || state.blindPreferencePreview.paired_count < 1 || locked;
  $("#blind-preference-start").textContent = state.blindPreferenceBusy && state.blindPreferencePreview
    ? "正在创建…" : "开始盲评";
}

function updateVariants(side, desired = "") {
  const select = $(`#${side}-variant`);
  select.replaceChildren();
  for (const variant of selection(side)?.variants || []) {
    select.append(new Option(`${variant.name} · ${variant.model || "模型未知"}`, variant.name));
  }
  if ([...select.options].some((option) => option.value === desired)) select.value = desired;
}

function clearComparison() {
  state.comparison = null;
  state.blindPreferencePreview = null;
  $("#comparison-result").hidden = true;
  $("#blind-preference-preview-status").textContent = "比较完成后会计算可配对题数。";
  $("#blind-preference-error").hidden = true;
  $("#export-offline-report").disabled = true;
  for (const format of ["csv", "markdown", "new-regressions"]) {
    const link = $(`#export-${format}`);
    link.removeAttribute("href");
    link.setAttribute("aria-disabled", "true");
    link.tabIndex = -1;
  }
  $("#page-error").hidden = true;
  updateControls();
}

function blindPreferencePayload() {
  return {
    evaluation_a_id: $("#baseline-evaluation").value,
    variant_a: $("#baseline-variant").value,
    evaluation_b_id: $("#candidate-evaluation").value,
    variant_b: $("#candidate-variant").value,
  };
}

async function previewBlindPreference() {
  if (!state.comparison || state.blindPreferenceBusy) return;
  state.blindPreferencePreview = null;
  state.blindPreferenceBusy = true;
  $("#blind-preference-error").hidden = true;
  $("#blind-preference-preview-status").textContent = "正在计算可配对题数…";
  updateControls();
  try {
    const result = await api("/api/blind-preference/preview", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(blindPreferencePayload()),
    });
    if (!Number.isInteger(result.paired_count) || result.paired_count < 0
      || !Number.isInteger(result.unmatched_count) || result.unmatched_count < 0) {
      throw new Error("盲评题数预览返回了无效结果，请重试。");
    }
    state.blindPreferencePreview = result;
    $("#blind-preference-preview-status").textContent = result.paired_count
      ? `可配对题数：${result.paired_count} · 未配对记录：${result.unmatched_count}`
      : `可配对题数：0 · 未配对记录：${result.unmatched_count} · 没有可用于盲评的共同回答。`;
  } catch (error) {
    $("#blind-preference-preview-status").textContent = "暂时无法计算盲评题数。";
    $("#blind-preference-error").textContent = error.message;
    $("#blind-preference-error").hidden = false;
  } finally {
    state.blindPreferenceBusy = false;
    updateControls();
  }
}

async function startBlindPreference() {
  if (!state.comparison || !state.blindPreferencePreview?.paired_count || state.blindPreferenceBusy) return;
  state.blindPreferenceBusy = true;
  $("#blind-preference-error").hidden = true;
  updateControls();
  try {
    const session = await api("/api/blind-preference/sessions", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(blindPreferencePayload()),
    });
    if (!session.id) throw new Error("盲评会话创建成功，但未返回会话编号。");
    window.location.href = `/blind-preference?session=${encodeURIComponent(session.id)}`;
  } catch (error) {
    $("#blind-preference-error").textContent = error.message;
    $("#blind-preference-error").hidden = false;
  } finally {
    state.blindPreferenceBusy = false;
    updateControls();
  }
}

async function loadEvaluations(preferred = {}) {
  state.evaluations = await api("/api/experiment-compare/evaluations");
  for (const side of sides) {
    const select = $(`#${side}-evaluation`);
    const desired = preferred[side] || select.value || initialQuery.get(`${side}_id`);
    const variant = $(`#${side}-variant`).value || initialQuery.get(`${side}_variant`);
    select.replaceChildren(new Option("请选择实验", ""));
    for (const item of state.evaluations) {
      const date = item.created_at ? new Date(item.created_at).toLocaleString("zh-CN") : "时间未知";
      select.append(new Option(`${date} · ${item.id} · ${item.case_count} 条${item.dataset_id ? ` · ${item.dataset_id}` : ""}`, item.id));
    }
    if ([...select.options].some((option) => option.value === desired)) select.value = desired;
    updateVariants(side, variant);
  }
  $("#evaluation-count").textContent = `已保存 ${state.evaluations.length} 次实验`;
  updateControls();
}

function query({ includeTagFilters = true } = {}) {
  const params = new URLSearchParams({ baseline_id: $("#baseline-evaluation").value, candidate_id: $("#candidate-evaluation").value,
    baseline_variant: $("#baseline-variant").value, candidate_variant: $("#candidate-variant").value, filter: $("#change-filter").value });
  if (includeTagFilters) {
    for (const tag of state.selectedTags) params.append("tags", tag);
    params.set("tag_match", $("#tag-match").value);
  }
  return params;
}

function metric(label, value, detail, tone = "") {
  const card = node("article", `metric ${tone}`);
  card.append(node("span", "metric-label", label), node("strong", "metric-value", value), node("span", "metric-detail", detail));
  return card;
}

function renderComparisonNotices(result, summary) {
  const notices = [];
  if (result.message) notices.push({ text: result.message, info: false });
  const scoring = result.scoring_configuration;
  if (scoring?.message && scoring.reason !== "matching_score_configuration") {
    notices.push({ text: scoring.message, info: scoring.comparable });
  }
  if (summary.average_score_delta_message) {
    notices.push({ text: summary.average_score_delta_message, info: summary.average_score_delta_status === "available" });
  }
  $("#comparison-notices").replaceChildren(...notices.map((notice) =>
    node("p", `comparison-notice${notice.info ? " is-info" : ""}`, notice.text),
  ));
}

function context(side, label) {
  const box = node("section", "context-box");
  box.append(node("strong", "", `${label}输入`), node("pre", "", side ? display(side.input) : "此实验未运行该样本"));
  if (side && side.expected != null && side.expected !== "") box.append(node("strong", "", "参考答案"), node("pre", "", display(side.expected)));
  return box;
}

function answer(sample, sideName, label) {
  const side = sample[sideName];
  const column = node("section", "answer-column");
  const heading = node("h4", "", `${label}回答`);
  const meta = node("div", "answer-meta");
  meta.append(node("span", `score-value ${side && !side.passed ? "failed" : ""}`, score(side?.score)), node("span", "", side ? side.passed ? "通过" : "未通过" : "未运行"));
  if (side) {
    const link = node("a", "sample-detail-link", "原始样本详情 ↗");
    link.href = `/#${new URLSearchParams({ evaluation: side.evaluation_id, variant_name: side.variant_name, case_id: sample.case_id })}`;
    link.target = "_blank";
    link.rel = "noopener";
    meta.append(link);
  }
  const response = node("pre", "answer-text");
  for (const part of sample.diff || []) {
    if ((sideName === "baseline" && part.kind === "added") || (sideName === "candidate" && part.kind === "removed")) continue;
    response.append(node(part.kind === "added" ? "ins" : part.kind === "removed" ? "del" : "span", part.kind === "equal" ? "" : `diff-${part.kind}`, part.text));
  }
  if (!response.textContent) response.textContent = side ? "（无回答内容）" : "此实验未运行该样本";
  column.append(heading, meta, response);
  if (side?.error) column.append(node("p", "generation-error", `生成失败：${side.error}`));
  column.append(node("div", "failure-categories", `失败类别：${side ? side.failure_categories.join("、") || "无" : "未运行"}`));
  const checks = node("div", "checks");
  for (const check of side?.checks || []) checks.append(node("span", check.passed ? "pass" : "fail", `${check.passed ? "✓" : "×"} ${display(check.detail || check.type || "评分项")}`));
  column.append(checks);
  const basisDetails = node("details", "scoring-basis-details");
  basisDetails.append(node("summary", "", "评分依据"));
  basisDetails.append(node("pre", "", side?.scoring_basis?.length ? display(side.scoring_basis) : side ? "（缺少评分依据）" : "此实验未运行该样本"));
  column.append(basisDetails);
  return column;
}

function sampleTags(sample) {
  return [...new Set([
    ...(Array.isArray(sample.tags) ? sample.tags : []),
    ...(Array.isArray(sample.baseline?.tags) ? sample.baseline.tags : []),
    ...(Array.isArray(sample.candidate?.tags) ? sample.candidate.tags : []),
    ...(Array.isArray(sample.baseline?.case?.tags) ? sample.baseline.case.tags : []),
    ...(Array.isArray(sample.candidate?.case?.tags) ? sample.candidate.case.tags : []),
  ].filter((tag) => typeof tag === "string" && tag.trim()))];
}

function renderTagFilter() {
  const tags = [...new Set(state.comparison.samples.flatMap(sampleTags))].sort((left, right) => left.localeCompare(right, "zh-CN"));
  for (const tag of state.selectedTags) if (!tags.includes(tag)) state.selectedTags.delete(tag);
  const host = $("#comparison-tag-filter");
  host.replaceChildren();
  if (!tags.length) {
    host.append(node("span", "no-tags", "本次对比没有标签快照"));
  } else {
    for (const tag of tags) {
      const label = node("label", "tag-filter-option");
      const checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.value = tag;
      checkbox.checked = state.selectedTags.has(tag);
      checkbox.addEventListener("change", () => {
        if (checkbox.checked) state.selectedTags.add(tag); else state.selectedTags.delete(tag);
        renderCases();
      });
      label.append(checkbox, node("span", "", tag));
      host.append(label);
    }
  }
  $("#tag-match").disabled = !tags.length;
  $("#comparison-tag-filter-status").textContent = `${tags.length} 个标签${state.selectedTags.size ? ` · 已选 ${state.selectedTags.size} 个` : ""}`;
  $("#comparison-tag-filter-clear").hidden = state.selectedTags.size === 0;
}

function renderUnmatchedRecords(records = []) {
  const panel = $("#unmatched-records-panel");
  const host = $("#unmatched-records-list");
  $("#unmatched-records-count").textContent = records.length ? `${records.length} 条未匹配记录` : "";
  panel.hidden = records.length === 0;
  host.replaceChildren();
  for (const record of records) {
    const item = node("article", "unmatched-record");
    const sideLabel = record.side === "candidate" ? "候选" : "基线";
    const heading = node("div", "unmatched-record-heading");
    heading.append(
      node("strong", "", `${sideLabel} · 原始第 ${Number(record.row_index) + 1} 条`),
      node("span", "unmatched-record-id", `样本编号：${display(record.case_id)}`),
    );
    item.append(heading, node("p", "unmatched-record-reason", unmatchedReasonLabels[record.reason] || display(record.reason)));
    const details = node("details", "unmatched-record-details");
    details.append(node("summary", "", "查看原始记录"), node("pre", "", display(record.row)));
    item.append(details);
    host.append(item);
  }
}

function matchesChangeFilter(sample, filter) {
  const hasBothSides = Boolean(sample.baseline && sample.candidate);
  return filter === "all"
    || filter === "score" && !incomparable(sample) && sample.score_changed
    || filter === "failure_category" && sample.failure_category_changed
    || filter === "answer" && sample.answer_changed
    || filter === "new_pass" && sample.pass_transition === "失败转通过"
    || filter === "new_failure" && sample.pass_transition === "通过转失败"
    || filter === "execution_error" && hasBothSides
      && Boolean(sample.baseline.error) !== Boolean(sample.candidate.error);
}

function matchesSelectedTags(tags) {
  const selectedTags = [...state.selectedTags];
  const tagMatch = $("#tag-match").value;
  return !selectedTags.length || (tagMatch === "all"
    ? selectedTags.every((tag) => tags.includes(tag))
    : selectedTags.some((tag) => tags.includes(tag)));
}

function filteredSamples() {
  if (!state.comparison) return [];
  const filter = $("#change-filter").value;
  return state.comparison.samples.filter((sample) =>
    matchesChangeFilter(sample, filter) && matchesSelectedTags(sampleTags(sample)),
  );
}

function filteredUnmatchedRecords() {
  if (!state.comparison || $("#change-filter").value !== "all") return [];
  return (state.comparison.unmatched_records || []).filter((record) => {
    const row = record.row;
    const tags = row?.case && Object.prototype.hasOwnProperty.call(row.case, "tags") ? row.case.tags : row?.tags;
    return matchesSelectedTags(Array.isArray(tags) ? tags : []);
  });
}

function renderSample(sample) {
  const isNotComparable = incomparable(sample);
  const status = isNotComparable ? "不可比较" : ({ 退化: "退步", 无变化: "持平" }[sample.status] || sample.status);
  const tone = isNotComparable ? "incomparable" : sample.status === "退化" ? "regression" : sample.status === "改进" ? "improvement" : "unchanged";
  const card = node("article", `comparison-case is-${tone}`);
  card.dataset.caseId = sample.case_id;
  const header = node("header", "case-header");
  const title = node("div", "comparison-summary");
  title.append(node("h3", "case-title", sample.case_id), node("span", `badge ${tone}`, status));
  if (sample.new_failure && !isNotComparable) title.append(node("span", "badge new-failure", "新增失败"));
  if (!sample.baseline || !sample.candidate) title.append(node("span", "badge coverage", sample.sample_presence));
  header.append(title, node("span", "case-delta", isNotComparable ? "评分变化 不可比较" : `评分变化 ${delta(sample.score_delta)}`));
  if (isNotComparable) {
    const notice = node("section", "comparability-note");
    notice.append(node("strong", "", `不可比较原因：${comparisonReason(sample)}`));
    card.append(header, notice);
  } else {
    card.append(header);
  }
  const inputs = node("div", "case-context");
  inputs.append(context(sample.baseline, "基线"), context(sample.candidate, "候选"));
  const answers = node("div", "answers");
  answers.append(answer(sample, "baseline", "基线"), answer(sample, "candidate", "候选"));
  card.append(inputs, answers);
  const flags = [!isNotComparable && sample.score_changed && "评分变化", sample.failure_category_changed && "失败类别变化", sample.answer_changed && "回答文本变化", sample.input_changed && "输入变化"].filter(Boolean);
  if (flags.length) card.append(node("div", "case-flags", flags.join(" · ")));
  const tags = sampleTags(sample);
  if (tags.length) {
    const tagList = node("div", "case-tag-list");
    for (const tag of tags) tagList.append(node("span", "case-tag", tag));
    card.append(tagList);
  }
  return card;
}

function renderCases() {
  if (!state.comparison) return;
  renderTagFilter();
  renderUnmatchedRecords(state.comparison.unmatched_records || []);
  const selectedTags = [...state.selectedTags];
  const tagMatch = $("#tag-match").value;
  const samples = filteredSamples();
  $("#comparison-cases").replaceChildren(...samples.map(renderSample));
  if (!samples.length) $("#comparison-cases").append(node("p", "empty", "没有符合当前筛选条件的样本。"));
  $("#case-count-label").textContent = `当前显示 ${samples.length} / ${state.comparison.total_cases} 条样本${selectedTags.length ? ` · 标签${tagMatch === "all" ? "全部匹配" : "任一匹配"}` : ""}`;
  const csvLink = $("#export-csv");
  csvLink.href = `/api/experiment-compare/export.csv?${query()}`;
  csvLink.removeAttribute("aria-disabled");
  csvLink.removeAttribute("tabindex");
  const markdownLink = $("#export-markdown");
  markdownLink.href = `/api/experiment-compare/export.md?${query()}`;
  markdownLink.removeAttribute("aria-disabled");
  markdownLink.removeAttribute("tabindex");
  const regressionParams = query({ includeTagFilters: false });
  regressionParams.delete("filter");
  const regressionLink = $("#export-new-regressions");
  regressionLink.href = `/api/experiment-compare/export-new-regressions.jsonl?${regressionParams}`;
  regressionLink.removeAttribute("aria-disabled");
  regressionLink.removeAttribute("tabindex");
  $("#export-offline-report").disabled = false;
  history.replaceState(null, "", `${location.pathname}?${query()}`);
}

function reportCategory(sample) {
  if (!sample.baseline || !sample.candidate) return "unmatched";
  if (incomparable(sample)) return "incomparable";
  return ({
    改进: "improvement", 提升: "improvement", improvement: "improvement",
    退步: "regression", 退化: "regression", regression: "regression",
    无变化: "unchanged", 持平: "unchanged", unchanged: "unchanged",
  })[sample.status] || "incomparable";
}

function selectedUnmatchedFields(row) {
  if (!row || typeof row !== "object" || Array.isArray(row)) return {};
  const fields = ["input", "expected", "response", "model_response", "answer", "output", "score", "passed", "error", "checks", "scoring_basis", "failure_categories", "tags"];
  const selected = Object.fromEntries(fields
    .filter((field) => Object.prototype.hasOwnProperty.call(row, field))
    .map((field) => [field, row[field]]));
  const caseData = row.case && typeof row.case === "object" && !Array.isArray(row.case) ? row.case : {};
  for (const field of ["input", "expected", "tags"]) {
    if (!Object.prototype.hasOwnProperty.call(selected, field) && Object.prototype.hasOwnProperty.call(caseData, field)) selected[field] = caseData[field];
  }
  if (!Object.prototype.hasOwnProperty.call(selected, "scoring_basis") && Object.prototype.hasOwnProperty.call(caseData, "checks")) selected.scoring_basis = caseData.checks;
  return selected;
}

function reportSample(sample) {
  return {
    case_id: sample.case_id,
    category: reportCategory(sample),
    status: sample.status,
    score_delta: sample.score_delta,
    pass_transition: sample.pass_transition,
    sample_presence: sample.sample_presence,
    tags: sampleTags(sample),
    comparison_reason: sample.comparison_reason,
    comparability_reason: sample.comparability_reason,
    score_comparable: sample.score_comparable,
    baseline: sample.baseline ? {
      evaluation_id: sample.baseline.evaluation_id,
      variant_name: sample.baseline.variant_name,
      input: sample.baseline.input,
      expected: sample.baseline.expected,
      response: sample.baseline.response,
      score: sample.baseline.score,
      passed: sample.baseline.passed,
      error: sample.baseline.error,
      checks: sample.baseline.checks,
      scoring_basis: sample.baseline.scoring_basis,
      scoring_results_complete: sample.baseline.scoring_results_complete,
      failure_categories: sample.baseline.failure_categories,
    } : null,
    candidate: sample.candidate ? {
      evaluation_id: sample.candidate.evaluation_id,
      variant_name: sample.candidate.variant_name,
      input: sample.candidate.input,
      expected: sample.candidate.expected,
      response: sample.candidate.response,
      score: sample.candidate.score,
      passed: sample.candidate.passed,
      error: sample.candidate.error,
      checks: sample.candidate.checks,
      scoring_basis: sample.candidate.scoring_basis,
      scoring_results_complete: sample.candidate.scoring_results_complete,
      failure_categories: sample.candidate.failure_categories,
    } : null,
  };
}

function safeInlineJson(value) {
  return JSON.stringify(value).replace(/[<>&\u2028\u2029]/g, (character) => ({
    "<": "\\u003c", ">": "\\u003e", "&": "\\u0026",
    "\u2028": "\\u2028", "\u2029": "\\u2029",
  })[character]);
}

function offlineReportHtml(data) {
  const embeddedData = safeInlineJson(data);
  return `<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="color-scheme" content="light"><title>离线评审报告 · Prompt Arena</title>
<style>
:root{font-family:system-ui,-apple-system,"Segoe UI",sans-serif;color:#233327;background:#f5f7f3}*{box-sizing:border-box}body{margin:0}.page{max-width:1100px;margin:0 auto;padding:28px 18px 60px}.hero,.case,.unmatched{background:#fff;border:1px solid #e2e8df;border-radius:12px;padding:18px;margin-bottom:14px}.eyebrow{margin:0 0 5px;color:#6e806f;font-size:12px}h1{margin:0 0 10px;font-size:25px}.meta,.counts{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:9px}.meta div,.count{padding:10px;border-radius:7px;background:#f6f8f5}.meta strong,.field strong{display:block;margin-bottom:4px;color:#657466;font-size:12px}.meta span{overflow-wrap:anywhere}.filter{display:flex;flex-wrap:wrap;align-items:center;gap:10px;margin:16px 0;color:#526653}.filter select{padding:7px 9px;border:1px solid #cfd9cf;border-radius:6px;background:white}.case h2,.unmatched h2{margin:0;font-size:17px}.case-head{display:flex;flex-wrap:wrap;justify-content:space-between;gap:8px;margin-bottom:12px}.badge{border-radius:99px;padding:3px 9px;background:#edf1ed;color:#536353;font-size:12px}.badge.improvement{background:#e8f4e9;color:#276840}.badge.regression{background:#fae9e7;color:#a13c36}.badge.unmatched{background:#fbf1db;color:#80612a}.sides{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}.side{min-width:0;padding:12px;border:1px solid #e8ece7;border-radius:8px}.side h3{margin:0 0 10px;font-size:14px}.field{margin-top:10px}.field pre{margin:0;padding:9px;border-radius:5px;background:#f7f8f6;white-space:pre-wrap;overflow-wrap:anywhere;font:13px/1.55 ui-monospace,SFMono-Regular,Consolas,monospace}.empty{padding:22px;text-align:center;color:#718071}.muted{color:#718071;font-size:12px}@media(max-width:650px){.page{padding:16px 10px 40px}.sides{grid-template-columns:1fr}.hero,.case,.unmatched{padding:13px}}
</style></head><body><main class="page"><section class="hero"><p class="eyebrow">Prompt Arena · 单文件离线报告</p><h1>模型评测对比报告</h1><div id="report-meta" class="meta"></div><p id="scope-counts" class="muted"></p><div id="counts" class="counts"></div><label class="filter">本地筛选<select id="category-filter"><option value="all">全部类别</option><option value="improvement">改善</option><option value="regression">退步</option><option value="unchanged">不变</option><option value="incomparable">不可比较</option><option value="unmatched">未匹配</option></select><span id="visible-count" class="muted"></span></label></section><section id="records" aria-live="polite"></section></main>
<script>
const reportData = ${embeddedData};
const labels = {improvement:"改善",regression:"退步",unchanged:"不变",incomparable:"不可比较",unmatched:"未匹配"};
function text(value){if(value===null||value===undefined||value==="")return "未记录";if(typeof value==="string")return value;if(typeof value==="object")return JSON.stringify(value,null,2);return String(value)}
function element(tag,className,value){const item=document.createElement(tag);if(className)item.className=className;if(value!==undefined)item.textContent=value;return item}
function field(parent,label,value){const block=element("div","field");block.append(element("strong","",label),element("pre","",text(value)));parent.append(block)}
function appendSide(parent,label,side){const section=element("section","side");section.append(element("h3","",label));if(!side)section.append(element("p","muted","此实验未运行该样本。"));field(section,"运行编号",side?.evaluation_id);field(section,"提示词版本",side?.variant_name);field(section,"输入",side?.input);field(section,"预期内容",side?.expected);field(section,"模型回复",side?.response);field(section,"评分",side?.score);field(section,"通过状态",typeof side?.passed==="boolean"?(side.passed?"通过":"未通过"):side?.passed);field(section,"失败类别",side?.failure_categories);field(section,"评分检查项",side?.checks);field(section,"评分依据",side?.scoring_basis);field(section,"评分结果完整",side?.scoring_results_complete);field(section,"执行错误",side?.error);parent.append(section)}
function renderMeta(){const pairs=[["基线运行",reportData.baseline.id],["基线版本",reportData.baseline.variant],["候选运行",reportData.candidate.id],["候选版本",reportData.candidate.variant],["版本方向",reportData.baseline.variant+" → "+reportData.candidate.variant],["数据集",reportData.dataset_id]];const host=document.getElementById("report-meta");for(const [label,value] of pairs){const item=element("div");item.append(element("strong","",label),element("span","",text(value)));host.append(item)}const filters=element("div");filters.append(element("strong","","导出筛选条件"),element("span","",reportData.filters));host.append(filters)}
function renderCounts(){const counts=reportData.category_counts;const host=document.getElementById("counts");for(const category of ["improvement","regression","unchanged","incomparable","unmatched"]){const item=element("div","count",labels[category]+"："+counts[category]);item.dataset.category=category;host.append(item)}document.getElementById("scope-counts").textContent="所选范围：用例 "+reportData.scope.aligned+" / "+reportData.scope.aligned_total+"（其中单侧未匹配 "+reportData.scope.one_sided+" 条）；异常未匹配记录 "+reportData.scope.unmatched+" / "+reportData.scope.unmatched_total+"（仅在全部样本且符合标签筛选时包含）；报告总条目 "+reportData.scope.total+"。"}
function renderRecords(){const filter=document.getElementById("category-filter").value;const records=[...reportData.samples,...reportData.unmatched_records];const visible=records.filter(item=>filter==="all"||item.category===filter);const host=document.getElementById("records");host.replaceChildren();document.getElementById("visible-count").textContent="当前显示 "+visible.length+" / "+records.length+" 条";if(!visible.length){host.append(element("p","empty","没有符合筛选条件的记录。"));return}for(const item of visible){const rawRecord=item.fields!==undefined;const card=element("article",rawRecord?"unmatched":"case");card.dataset.category=item.category;card.dataset.caseId=text(item.case_id);card.dataset.recordType=rawRecord?"unmatched_record":"sample";if(rawRecord){card.append(element("h2","","未匹配 · "+text(item.side)+" · 原始第 "+text(Number.isInteger(item.row_index)?item.row_index+1:null)+" 条"));field(card,"样本编号",item.case_id);field(card,"运行编号",item.evaluation_id);field(card,"提示词版本",item.variant_name);field(card,"原因",item.reason_description||item.reason);const fieldLabels={input:"输入",expected:"预期内容",response:"模型回复",model_response:"模型回复（model_response）",answer:"模型回复（answer）",output:"模型回复（output）",score:"评分",passed:"通过状态",error:"执行错误",checks:"评分检查项",scoring_basis:"评分依据",failure_categories:"失败类别",tags:"标签"};for(const key of Object.keys(fieldLabels))field(card,fieldLabels[key],item.fields[key]);host.append(card);continue}const head=element("div","case-head");head.append(element("h2","","用例 "+text(item.case_id)),element("span","badge "+item.category,labels[item.category]));card.append(head);const summary=element("p","muted","状态："+text(item.status)+" · 评分变化："+text(item.score_delta)+" · 通过状态变化："+text(item.pass_transition));card.append(summary);field(card,"样本配对",item.sample_presence);field(card,"标签",item.tags);field(card,"可比较性说明",item.comparability_reason||item.comparison_reason);const sides=element("div","sides");appendSide(sides,"基线",item.baseline);appendSide(sides,"候选",item.candidate);card.append(sides);host.append(card)}}
renderMeta();renderCounts();renderRecords();document.getElementById("category-filter").addEventListener("change",renderRecords);
</script></body></html>`;
}

function downloadOfflineReport() {
  if (!state.comparison) return;
  const samples = filteredSamples();
  const unmatchedRecords = filteredUnmatchedRecords().map((record) => ({
    category: "unmatched",
    side: record.side === "candidate" ? "候选" : "基线",
    row_index: record.row_index,
    case_id: record.case_id,
    reason: record.reason,
    reason_description: unmatchedReasonLabels[record.reason] || record.reason,
    evaluation_id: state.comparison[record.side]?.id,
    variant_name: state.comparison[record.side]?.variant,
    fields: selectedUnmatchedFields(record.row),
  }));
  const filterLabels = {
    all: "全部样本", score: "仅评分变化", failure_category: "仅失败类别变化",
    answer: "仅回答文本变化", new_pass: "仅失败转通过（新增通过）",
    new_failure: "仅通过转失败（新增失败）", execution_error: "仅执行错误状态变化",
  };
  const tags = [...state.selectedTags];
  const tagDescription = tags.length
    ? `标签${$("#tag-match").value === "all" ? "全部匹配" : "任一匹配"}：${tags.join("、")}`
    : "未按标签筛选";
  const exportedSamples = samples.map(reportSample);
  const reportRecords = [...exportedSamples, ...unmatchedRecords];
  const categoryCounts = { improvement: 0, regression: 0, unchanged: 0, incomparable: 0, unmatched: unmatchedRecords.length };
  for (const sample of exportedSamples) categoryCounts[sample.category] += 1;
  const payload = {
    baseline: { id: state.comparison.baseline.id, variant: state.comparison.baseline.variant },
    candidate: { id: state.comparison.candidate.id, variant: state.comparison.candidate.variant },
    dataset_id: state.comparison.dataset_id,
    filters: `变化筛选：${filterLabels[$("#change-filter").value] || "全部样本"}；${tagDescription}`,
    scope: {
      aligned: samples.length,
      aligned_total: state.comparison.samples.length,
      one_sided: exportedSamples.filter((sample) => sample.category === "unmatched").length,
      unmatched: unmatchedRecords.length,
      unmatched_total: (state.comparison.unmatched_records || []).length,
      total: reportRecords.length,
    },
    category_counts: categoryCounts,
    samples: exportedSamples,
    unmatched_records: unmatchedRecords,
  };
  const html = offlineReportHtml(payload);
  const blobUrl = URL.createObjectURL(new Blob([html], { type: "text/html;charset=utf-8" }));
  const link = document.createElement("a");
  link.href = blobUrl;
  link.download = "prompt-arena-comparison-report.html";
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(blobUrl), 1000);
}

async function compare() {
  clearComparison();
  state.busy = true;
  updateControls();
  $("#page-status").textContent = "正在对齐样本并计算回答差异…";
  try {
    const params = query({ includeTagFilters: false });
    params.set("filter", "all");
    const result = await api(`/api/experiment-compare?${params}`);
    state.comparison = result;
    const summary = result.summary;
    const runScoreAvailable = summary.run_score_status === "available";
    const runScoreDelta = runScoreAvailable ? delta(summary.run_score_delta) : "暂不可用";
    const runScoreMessage = summary.run_score_message || (runScoreAvailable
      ? "基于整次运行总分；与仅统计共同样本的平均分不同。"
      : "缺少可比较的整次运行总分数据。"
    );
    $("#comparison-meta").textContent = `${result.baseline.variant} → ${result.candidate.variant} · ${result.dataset_id || "按共同样本对齐"} · 运行总分变化 ${runScoreDelta} · 共同样本平均评分变化 ${delta(summary.average_score_delta)}`;
    renderComparisonNotices(result, summary);
    $("#comparison-summary").replaceChildren(
      metric("对齐样本", summary.matched_cases, `新增 ${summary.added_cases} · 移除 ${summary.removed_cases}`),
      metric("基线运行总分", average(summary.baseline_run_score), "整次运行总分，不限于共同样本"),
      metric("候选运行总分", average(summary.candidate_run_score), "整次运行总分，不限于共同样本"),
      metric("运行总分变化", runScoreDelta, `${runScoreAvailable ? "可用" : "不可用"} · ${runScoreMessage}`,
        runScoreAvailable && summary.run_score_delta != null
          ? summary.run_score_delta > 0 ? "delta positive" : summary.run_score_delta < 0 ? "delta negative" : ""
          : ""),
      metric("基线平均评分", average(summary.shared_baseline_average_score), "仅统计可比较的共同样本"),
      metric("候选平均评分", average(summary.shared_candidate_average_score), "仅统计可比较的共同样本"),
      metric("平均评分变化", delta(summary.average_score_delta), summary.average_score_delta_message,
        summary.average_score_delta == null ? "" : summary.average_score_delta > 0 ? "delta positive" : summary.average_score_delta < 0 ? "delta negative" : ""),
      metric("可比较评分样本", summary.comparable_score_cases, `共同样本 ${summary.matched_cases} 条`),
      metric("改进", summary.improved_cases, "候选评分或通过状态提升", "delta positive"),
      metric("退步", summary.regressed_cases, `其中新增失败 ${summary.new_failures} 条`, "delta negative"),
      metric("持平", summary.unchanged_cases ?? result.samples.filter((sample) => sample.status === "无变化").length, "评分或通过状态未变化"),
      metric("不可比较", summary.incomparable_cases ?? result.samples.filter(incomparable).length, "评分依据缺失或不一致"),
      metric("评分变化", summary.score_changes, "共同样本的评分变化"),
      metric("失败类别变化", summary.failure_category_changes, "两侧失败分类不同"),
      metric("回答文本变化", summary.answer_changes, `输入变化 ${summary.input_changes} 条`),
    );
    renderCases();
    $("#comparison-result").hidden = false;
    await previewBlindPreference();
    const requestedCase = initialQuery.get("case_id");
    if (requestedCase) [...$("#comparison-cases").children].find((item) => item.dataset.caseId === requestedCase)?.scrollIntoView({ block: "center" });
  } catch (error) { showError(error); }
  finally { state.busy = false; updateControls(); }
}

$("#import-evaluation").addEventListener("change", async (event) => {
  const files = [...event.target.files];
  if (!files.length) return;
  clearComparison();
  state.busy = true;
  updateControls();
  const imported = [];
  try {
    for (const file of files) {
      $("#import-status").textContent = `正在导入 ${file.name}…`;
      let evaluation;
      try { evaluation = JSON.parse(await file.text()); }
      catch { throw new Error(`${file.name} 不是有效的评测 JSON 文件。`); }
      imported.push(await api("/api/experiment-compare/import", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ evaluation }) }));
    }
    await loadEvaluations({ baseline: imported[0]?.id, candidate: imported[1]?.id || $("#candidate-evaluation").value });
    $("#import-status").textContent = `已导入 ${imported.length} 次实验，可以选择提示词版本并开始对比。`;
  } catch (error) {
    if (imported.length) await loadEvaluations({ baseline: imported[0].id });
    $("#import-status").textContent = `已导入 ${imported.length} 次实验；其余文件导入失败。`;
    showError(error);
  } finally { state.busy = false; event.target.value = ""; updateControls(); }
});

for (const side of sides) {
  $(`#${side}-evaluation`).addEventListener("change", () => { updateVariants(side); clearComparison(); });
  $(`#${side}-variant`).addEventListener("change", clearComparison);
}
$("#compare-button").addEventListener("click", compare);
$("#blind-preference-preview").addEventListener("click", previewBlindPreference);
$("#blind-preference-start").addEventListener("click", startBlindPreference);
$("#export-offline-report").addEventListener("click", () => {
  if (!state.comparison) return;
  const confirmed = window.confirm("离线评审报告将保存当前筛选命中的用例，以及“全部样本”下符合标签筛选的异常未匹配记录，包含输入、已有预期、模型回复和评分证据。报告可能含敏感或业务数据；分享前请确认接收方权限，并妥善保管此 HTML 文件。继续下载吗？");
  if (confirmed) downloadOfflineReport();
});
$("#change-filter").addEventListener("change", renderCases);
$("#tag-match").addEventListener("change", renderCases);
$("#comparison-tag-filter-clear").addEventListener("click", () => {
  state.selectedTags.clear();
  renderCases();
});
if (["all", "score", "failure_category", "answer", "new_pass", "new_failure", "execution_error"].includes(initialQuery.get("filter"))) $("#change-filter").value = initialQuery.get("filter");
if (["any", "all"].includes(initialQuery.get("tag_match"))) $("#tag-match").value = initialQuery.get("tag_match");
loadEvaluations().then(() => { if (initialQuery.get("baseline_id") && initialQuery.get("candidate_id")) compare(); }).catch(showError);
