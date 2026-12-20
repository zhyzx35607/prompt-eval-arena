const $ = (selector) => document.querySelector(selector);
const sides = ["baseline", "candidate"];
const initialQuery = new URLSearchParams(location.search);
const state = { evaluations: [], comparison: null, busy: false, selectedTags: new Set(initialQuery.getAll("tags")) };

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
  $("#compare-button").disabled = state.busy || !ready || Boolean(mismatch) || Boolean(same);
  $("#compare-button").textContent = state.busy ? "正在处理…" : "开始对比";
  $("#import-evaluation").disabled = state.busy;
  for (const side of sides) {
    $(`#${side}-evaluation`).disabled = state.busy || !state.evaluations.length;
    $(`#${side}-variant`).disabled = state.busy || !selection(side)?.variants?.length;
  }
  if (!state.busy) $("#page-status").textContent = mismatch ? "请选择同一数据集上的两次实验。"
    : same ? "请选择两次不同的实验。" : ready ? "已选择两次实验，可以开始对比。"
      : state.evaluations.length ? "请选择基线、候选实验和提示词版本。" : "暂无已保存实验，请先导入评测 JSON 或回到工作台运行评测。";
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
  $("#comparison-result").hidden = true;
  for (const format of ["csv", "markdown", "new-regressions"]) {
    const link = $(`#export-${format}`);
    link.removeAttribute("href");
    link.setAttribute("aria-disabled", "true");
    link.tabIndex = -1;
  }
  $("#page-error").hidden = true;
  updateControls();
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
  const reasons = {
    duplicate_case_id: "样本编号重复，无法安全配对",
    invalid_case_id: "样本编号格式无效",
    invalid_row: "样本记录格式无效",
    missing_case_id: "缺少样本编号",
  };
  for (const record of records) {
    const item = node("article", "unmatched-record");
    const sideLabel = record.side === "candidate" ? "候选" : "基线";
    const heading = node("div", "unmatched-record-heading");
    heading.append(
      node("strong", "", `${sideLabel} · 原始第 ${Number(record.row_index) + 1} 条`),
      node("span", "unmatched-record-id", `样本编号：${display(record.case_id)}`),
    );
    item.append(heading, node("p", "unmatched-record-reason", reasons[record.reason] || display(record.reason)));
    const details = node("details", "unmatched-record-details");
    details.append(node("summary", "", "查看原始记录"), node("pre", "", display(record.row)));
    item.append(details);
    host.append(item);
  }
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
  const filter = $("#change-filter").value;
  const selectedTags = [...state.selectedTags];
  const tagMatch = $("#tag-match").value;
  const samples = state.comparison.samples.filter((sample) => {
    const hasBothSides = Boolean(sample.baseline && sample.candidate);
    const matchesChange = filter === "all"
      || filter === "score" && !incomparable(sample) && sample.score_changed
      || filter === "failure_category" && sample.failure_category_changed
      || filter === "answer" && sample.answer_changed
      || filter === "new_pass" && sample.pass_transition === "失败转通过"
      || filter === "new_failure" && sample.pass_transition === "通过转失败"
      || filter === "execution_error" && hasBothSides
        && Boolean(sample.baseline.error) !== Boolean(sample.candidate.error);
    const tags = sampleTags(sample);
    const matchesTags = !selectedTags.length || (tagMatch === "all"
      ? selectedTags.every((tag) => tags.includes(tag))
      : selectedTags.some((tag) => tags.includes(tag)));
    return matchesChange && matchesTags;
  });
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
  history.replaceState(null, "", `${location.pathname}?${query()}`);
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
$("#change-filter").addEventListener("change", renderCases);
$("#tag-match").addEventListener("change", renderCases);
$("#comparison-tag-filter-clear").addEventListener("click", () => {
  state.selectedTags.clear();
  renderCases();
});
if (["all", "score", "failure_category", "answer", "new_pass", "new_failure", "execution_error"].includes(initialQuery.get("filter"))) $("#change-filter").value = initialQuery.get("filter");
if (["any", "all"].includes(initialQuery.get("tag_match"))) $("#tag-match").value = initialQuery.get("tag_match");
loadEvaluations().then(() => { if (initialQuery.get("baseline_id") && initialQuery.get("candidate_id")) compare(); }).catch(showError);
