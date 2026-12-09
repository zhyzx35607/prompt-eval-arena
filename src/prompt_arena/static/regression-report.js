const evaluationSelects = {
  baseline: document.querySelector("#baseline-evaluation"),
  candidate: document.querySelector("#candidate-evaluation"),
};
const variantSelects = {
  baseline: document.querySelector("#baseline-variant"),
  candidate: document.querySelector("#candidate-variant"),
};
const elements = {
  count: document.querySelector("#evaluation-count"),
  status: document.querySelector("#page-status"),
  error: document.querySelector("#page-error"),
  compare: document.querySelector("#compare-button"),
  result: document.querySelector("#comparison-result"),
  meta: document.querySelector("#comparison-meta"),
  summary: document.querySelector("#comparison-summary"),
  cases: document.querySelector("#comparison-cases"),
  caseCount: document.querySelector("#case-count-label"),
  regressionsOnly: document.querySelector("#regressions-only"),
  export: document.querySelector("#export-csv"),
};

let evaluations = [];
let currentReport = null;

function displayValue(value) {
  if (value == null || value === "") return "（无）";
  return typeof value === "string" ? value : JSON.stringify(value, null, 2);
}

function percent(value) {
  return `${(Number(value || 0) * 100).toFixed(1)}%`;
}

function signedPercent(value) {
  const amount = Number(value || 0) * 100;
  return `${amount > 0 ? "+" : ""}${amount.toFixed(1)}%`;
}

function showError(message) {
  elements.error.textContent = message;
  elements.error.hidden = false;
}

async function getJSON(url) {
  const response = await fetch(url);
  const value = await response.json();
  if (!response.ok) throw new Error(value.error || `请求失败（${response.status}）`);
  return value;
}

function selectedEvaluation(side) {
  return evaluations.find((item) => item.id === evaluationSelects[side].value);
}

function clearReport() {
  currentReport = null;
  elements.result.hidden = true;
  elements.compare.disabled = true;
  elements.error.hidden = true;
  elements.export.href = "#";
  updateCompareButton();
}

function optionLabel(evaluation) {
  const date = evaluation.created_at ? new Date(evaluation.created_at).toLocaleString("zh-CN") : "时间未知";
  const model = evaluation.model || "模型未知";
  return `${date} · ${model} · ${evaluation.case_count ?? 0} 个样本`;
}

function updateVariants(side) {
  const evaluation = selectedEvaluation(side);
  const select = variantSelects[side];
  select.replaceChildren();
  if (!evaluation || !evaluation.variants.length) {
    select.disabled = true;
    return;
  }
  for (const variant of evaluation.variants) {
    const option = document.createElement("option");
    option.value = variant.name;
    option.textContent = `${variant.name || "未命名版本"} · ${variant.model || evaluation.model || "模型未知"} · ${percent(variant.pass_rate)} 通过率`;
    select.append(option);
  }
  select.disabled = false;
}

function updateCompareButton() {
  const ready = Object.keys(evaluationSelects).every((side) =>
    evaluationSelects[side].value && variantSelects[side].value,
  );
  elements.compare.disabled = !ready;
  if (ready) {
    elements.status.textContent = "已选择两次评测，可以开始对比。";
  }
}

function metric(label, value, detail, tone = "") {
  const card = document.createElement("article");
  card.className = `metric ${tone}`.trim();
  const title = document.createElement("span");
  title.className = "metric-label";
  title.textContent = label;
  const main = document.createElement("strong");
  main.className = "metric-value";
  main.textContent = value;
  const note = document.createElement("span");
  note.className = "metric-detail";
  note.textContent = detail;
  card.append(title, main, note);
  return card;
}

function contextBox(label, value) {
  const box = document.createElement("div");
  box.className = "context-box";
  const title = document.createElement("strong");
  title.textContent = label;
  const content = document.createElement("pre");
  content.textContent = displayValue(value);
  box.append(title, content);
  return box;
}

function checksList(checks) {
  const list = document.createElement("div");
  list.className = "checks";
  for (const check of checks || []) {
    const item = document.createElement("span");
    item.className = check.passed ? "pass" : "fail";
    item.textContent = `${check.passed ? "✓" : "×"} ${check.detail || check.type || "评分项"}`;
    list.append(item);
  }
  return list;
}

function statusLabel(status) {
  return {
    regression: "退步",
    improvement: "提升",
    unchanged: "不变",
    missing_candidate: "新版未覆盖",
    candidate_only: "新版新增",
  }[status] || status;
}

function answerColumn(label, response, score, passed, checks, missing = false) {
  const column = document.createElement("section");
  column.className = "answer-column";
  const heading = document.createElement("h4");
  const version = document.createElement("span");
  version.textContent = label;
  const scoreText = document.createElement("span");
  scoreText.className = "score-label";
  scoreText.textContent = missing ? "未评分" : `${percent(score)} · ${passed ? "通过" : "未通过"}`;
  heading.append(version, scoreText);
  const answer = document.createElement("pre");
  answer.textContent = displayValue(response);
  column.append(heading, answer, checksList(checks));
  return column;
}

function renderCase(item) {
  const card = document.createElement("article");
  card.className = `comparison-case ${item.is_regression ? "regression" : ""}`.trim();
  const header = document.createElement("header");
  header.className = "case-header";
  const title = document.createElement("h3");
  title.className = "case-title";
  const id = document.createElement("span");
  id.textContent = item.case_id;
  const badge = document.createElement("span");
  badge.className = `badge ${item.status}`;
  badge.textContent = statusLabel(item.status);
  title.append(id, badge);
  const delta = document.createElement("span");
  delta.className = "case-delta";
  delta.textContent = `评分变化 ${signedPercent(item.score_delta)}`;
  header.append(title, delta);

  const context = document.createElement("div");
  context.className = "case-context";
  context.append(
    contextBox("基线输入", item.base_input),
    contextBox("候选输入", item.candidate_input),
    contextBox("基线期望", item.base_expected),
    contextBox("候选期望", item.candidate_expected),
  );
  const answers = document.createElement("div");
  answers.className = "answers";
  answers.append(
    answerColumn("基线回答", item.base_response, item.base_score, item.base_passed, item.base_checks, item.status === "candidate_only"),
    answerColumn("候选回答", item.candidate_response, item.candidate_score, item.candidate_passed, item.candidate_checks, item.status === "missing_candidate"),
  );
  card.append(header, context, answers);
  return card;
}

function renderReport(report) {
  const counts = report.counts;
  const samples = report.sample_counts;
  elements.meta.textContent = `${report.baseline.variant}（${report.baseline.model}） → ${report.candidate.variant}（${report.candidate.model}）`;
  elements.summary.replaceChildren(
    metric("通过率", `${percent(report.baseline_pass_rate)} → ${percent(report.candidate_pass_rate)}`, `变化 ${signedPercent(report.pass_rate_delta)}`, report.pass_rate_delta < 0 ? "delta negative" : "delta positive"),
    metric("平均评分", `${percent(report.shared_baseline_average_score)} → ${percent(report.shared_candidate_average_score)}`, `共同样本变化 ${signedPercent(report.average_score_delta)}`, report.average_score_delta < 0 ? "delta negative" : "delta positive"),
    metric("共同样本", String(samples.shared), `基线 ${samples.baseline} 条 · 候选 ${samples.candidate} 条`),
    metric("退步样本", String(counts.regressions), `提升 ${counts.improvements} 条 · 不变 ${counts.unchanged} 条`, counts.regressions ? "delta negative" : ""),
    metric("回答有变化", String(report.answer_changes), `标签变化 ${report.label_changes} 条`),
  );
  renderCases();
  elements.result.hidden = false;
}

function renderCases() {
  if (!currentReport) return;
  const cases = currentReport.cases.filter((item) => !elements.regressionsOnly.checked || item.is_regression);
  elements.cases.replaceChildren();
  elements.caseCount.textContent = `显示 ${cases.length} / ${currentReport.cases.length} 条样本`;
  if (!cases.length) {
    const empty = document.createElement("p");
    empty.className = "empty";
    empty.textContent = "没有符合条件的样本。";
    elements.cases.append(empty);
  } else {
    elements.cases.append(...cases.map(renderCase));
  }
  const query = new URLSearchParams({
    baseline_variant: variantSelects.baseline.value,
    candidate_variant: variantSelects.candidate.value,
    regressions_only: String(elements.regressionsOnly.checked),
  });
  elements.export.href = `/api/regression-report/${encodeURIComponent(evaluationSelects.baseline.value)}/${encodeURIComponent(evaluationSelects.candidate.value)}/export.csv?${query}`;
}

async function compare() {
  clearReport();
  elements.error.hidden = true;
  elements.status.textContent = "正在生成对比结果…";
  elements.compare.disabled = true;
  const query = new URLSearchParams({
    baseline_variant: variantSelects.baseline.value,
    candidate_variant: variantSelects.candidate.value,
  });
  try {
    currentReport = await getJSON(`/api/regression-report/${encodeURIComponent(evaluationSelects.baseline.value)}/${encodeURIComponent(evaluationSelects.candidate.value)}?${query}`);
    renderReport(currentReport);
    elements.status.textContent = "对比完成，可以筛选退步样本或导出 CSV。";
    renderCases();
  } catch (error) {
    currentReport = null;
    showError(error.message);
    elements.status.textContent = "无法完成对比。";
    updateCompareButton();
  }
}

for (const side of Object.keys(evaluationSelects)) {
  evaluationSelects[side].addEventListener("change", () => {
    updateVariants(side);
    clearReport();
    updateCompareButton();
  });
  variantSelects[side].addEventListener("change", () => {
    clearReport();
    updateCompareButton();
  });
}

elements.compare.addEventListener("click", compare);
elements.regressionsOnly.addEventListener("change", renderCases);

async function loadEvaluations() {
  try {
    evaluations = await getJSON("/api/regression-report/evaluations");
    for (const side of Object.keys(evaluationSelects)) {
      const select = evaluationSelects[side];
      select.replaceChildren(new Option("请选择评测", ""));
      for (const evaluation of evaluations) {
        const option = new Option(optionLabel(evaluation), evaluation.id);
        select.append(option);
      }
      select.disabled = evaluations.length === 0;
    }
    elements.count.textContent = `已保存 ${evaluations.length} 次评测`;
    elements.status.textContent = evaluations.length ? "请选择基线和候选评测。" : "暂无可对比的已保存评测。";
  } catch (error) {
    elements.status.textContent = "读取评测列表失败。";
    showError(error.message);
  }
}

loadEvaluations();
