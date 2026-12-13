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
  caseCount: document.querySelector("#case-count-label"),
  cases: document.querySelector("#comparison-cases"),
  filter: document.querySelector("#status-filter"),
  export: document.querySelector("#export-markdown"),
  previousRegression: document.querySelector("#previous-regression"),
  nextRegression: document.querySelector("#next-regression"),
  regressionPosition: document.querySelector("#regression-position"),
};

const statusNames = {
  regression: "退步",
  improvement: "改进",
  unchanged: "持平",
  incomparable: "无法比较",
};
const statusClasses = {
  退步: "regression",
  改进: "improvement",
  持平: "unchanged",
  无法比较: "incomparable",
};
let evaluations = [];
let currentReview = null;
let regressionIndex = -1;

function displayValue(value) {
  if (value == null || value === "") return "（无）";
  if (typeof value === "string") return value;
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

function formatScore(value) {
  return value == null || !Number.isFinite(Number(value)) ? "无法评分" : `${Number(value).toFixed(1)}%`;
}

function formatDelta(value) {
  if (value == null || !Number.isFinite(Number(value))) return "无法比较";
  const amount = Number(value);
  return `${amount > 0 ? "+" : ""}${amount.toFixed(1)} 个百分点`;
}

function showError(message) {
  elements.error.textContent = message;
  elements.error.hidden = false;
}

async function getJSON(url) {
  const response = await fetch(url);
  let value;
  try {
    value = await response.json();
  } catch {
    value = {};
  }
  if (!response.ok) throw new Error(value.error || `请求失败（${response.status}）`);
  return value;
}

function selectedEvaluation(side) {
  return evaluations.find((item) => item.id === evaluationSelects[side].value);
}

function optionLabel(evaluation) {
  const parsedDate = evaluation.created_at ? new Date(evaluation.created_at) : null;
  const date = parsedDate && Number.isFinite(parsedDate.getTime())
    ? parsedDate.toLocaleString("zh-CN")
    : "时间未知";
  const name = evaluation.name || evaluation.model || evaluation.id || "未命名评测";
  return `${date} · ${name} · ${evaluation.case_count ?? 0} 个样本`;
}

function updateVariants(side, requestedName = "") {
  const evaluation = selectedEvaluation(side);
  const select = variantSelects[side];
  select.replaceChildren(new Option("请选择提示词版本", ""));
  const variants = Array.isArray(evaluation?.variants) ? evaluation.variants : [];
  for (const variant of variants) {
    const name = variant.name ?? "";
    const option = new Option(
      `${name || "未命名版本"} · ${variant.model || evaluation.model || "模型未知"}`,
      name,
    );
    select.append(option);
  }
  select.disabled = variants.length === 0;
  if (variants.length === 1) {
    select.value = variants[0].name ?? "";
  } else if (requestedName && variants.some((variant) => variant.name === requestedName)) {
    select.value = requestedName;
  }
}

function updateCompareButton() {
  const ready = Object.keys(evaluationSelects).every((side) =>
    evaluationSelects[side].value && variantSelects[side].value,
  );
  elements.compare.disabled = !ready;
  if (ready) {
    elements.status.textContent = "已选择基线和候选评测，可以开始审查。";
  } else if (evaluations.length) {
    elements.status.textContent = "请选择两次评测及对应的提示词版本。";
  }
}

function clearReview() {
  currentReview = null;
  regressionIndex = -1;
  elements.result.hidden = true;
  elements.error.hidden = true;
  elements.export.href = "#";
  elements.export.setAttribute("aria-disabled", "true");
  elements.compare.disabled = true;
  updateRegressionNavigation();
}

function requestQuery(status = null) {
  const query = new URLSearchParams({
    baseline_id: evaluationSelects.baseline.value,
    candidate_id: evaluationSelects.candidate.value,
    baseline_variant: variantSelects.baseline.value,
    candidate_variant: variantSelects.candidate.value,
  });
  if (status !== null) query.set("status", status);
  return query;
}

function updateExportLink() {
  if (!currentReview) {
    elements.export.href = "#";
    elements.export.setAttribute("aria-disabled", "true");
    return;
  }
  elements.export.href = `/api/regression-review/export.md?${requestQuery(elements.filter.value)}`;
  elements.export.setAttribute("aria-disabled", "false");
}

function metric(label, value, detail, tone = "") {
  const card = document.createElement("article");
  card.className = `metric ${tone}`.trim();
  const title = document.createElement("span");
  title.className = "metric-label";
  title.textContent = label;
  const main = document.createElement("strong");
  main.className = "metric-value";
  main.textContent = String(value);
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

function renderChecks(checks) {
  const list = document.createElement("div");
  list.className = "checks";
  if (!Array.isArray(checks) || !checks.length) {
    const empty = document.createElement("span");
    empty.className = "check-empty";
    empty.textContent = "没有可展示的评分项";
    list.append(empty);
    return list;
  }
  for (const check of checks) {
    const item = document.createElement("span");
    item.className = check?.passed === true ? "pass" : check?.passed === false ? "fail" : "unknown";
    const mark = check?.passed === true ? "✓" : check?.passed === false ? "×" : "•";
    item.textContent = `${mark} ${check?.detail || check?.type || "评分项"}`;
    list.append(item);
  }
  return list;
}

function renderAnswer(label, side) {
  const column = document.createElement("section");
  column.className = "answer-column";
  const heading = document.createElement("h4");
  const name = document.createElement("span");
  name.textContent = label;
  const score = document.createElement("span");
  score.className = "score-label";
  score.textContent = side ? formatScore(side.score) : "缺少样本";
  heading.append(name, score);

  const answer = document.createElement("pre");
  answer.className = "answer-text";
  answer.textContent = side ? displayValue(side.response) : "此评测中没有该样本。";
  column.append(heading, answer);
  if (side?.error) {
    const error = document.createElement("p");
    error.className = "answer-error";
    error.textContent = `运行错误：${side.error}`;
    column.append(error);
  }
  if (side) column.append(renderChecks(side.checks));
  return column;
}

function renderCase(sample, index) {
  const card = document.createElement("article");
  const className = statusClasses[sample.status] || "incomparable";
  card.className = `comparison-case ${className}${index === selectedRegressionPosition() ? " active-regression" : ""}`;
  card.id = `review-case-${index}`;
  card.tabIndex = -1;

  const header = document.createElement("header");
  header.className = "case-header";
  const title = document.createElement("h3");
  title.className = "case-title";
  const sampleId = document.createElement("span");
  sampleId.textContent = sample.sample_id || sample.case_id || "未命名样本";
  const badge = document.createElement("span");
  badge.className = `badge ${className}`;
  badge.textContent = statusNames[sample.status] || sample.status || "无法比较";
  title.append(sampleId, badge);
  const delta = document.createElement("span");
  delta.className = "case-delta";
  delta.textContent = `评分变化：${formatDelta(sample.score_delta)}`;
  header.append(title, delta);

  const context = document.createElement("div");
  context.className = "case-context";
  context.append(
    contextBox("问题 / 输入", sample.question ?? sample.input),
    contextBox("参考 / 期望", sample.reference ?? sample.expected),
  );
  const answers = document.createElement("div");
  answers.className = "answers";
  answers.append(renderAnswer("基线回答", sample.baseline), renderAnswer("候选回答", sample.candidate));
  card.append(header, context, answers);
  return card;
}

function selectedRegressionPosition() {
  if (!currentReview || regressionIndex < 0) return -1;
  const regressions = currentReview.samples
    .map((sample, index) => ({ ...sample, __index: index }))
    .filter((sample) => sample.status === "退步");
  return regressions[regressionIndex]?.__index ?? -1;
}

function updateRegressionNavigation() {
  const regressions = currentReview?.samples.filter((sample) => sample.status === "退步") || [];
  const hasRegressions = regressions.length > 0;
  elements.previousRegression.disabled = !hasRegressions;
  elements.nextRegression.disabled = !hasRegressions;
  elements.regressionPosition.textContent = !hasRegressions
    ? "暂无退步"
    : regressionIndex < 0
      ? `共 ${regressions.length} 条退步`
      : `${regressionIndex + 1} / ${regressions.length} 条退步`;
}

function renderCases() {
  if (!currentReview) return;
  const samples = currentReview.samples.map((sample, index) => ({ ...sample, __index: index }));
  const regressions = samples.filter((sample) => sample.status === "退步");
  if (regressionIndex >= regressions.length) regressionIndex = -1;
  const filtered = elements.filter.value === "全部"
    ? samples
    : samples.filter((sample) => sample.status === elements.filter.value);
  elements.cases.replaceChildren();
  elements.caseCount.textContent = `显示 ${filtered.length} / ${samples.length} 个样本`;
  if (!filtered.length) {
    const empty = document.createElement("p");
    empty.className = "empty";
    empty.textContent = "当前状态下没有符合条件的样本。";
    elements.cases.append(empty);
  } else {
    elements.cases.append(...filtered.map((sample) => renderCase(sample, sample.__index)));
  }
  updateRegressionNavigation();
  updateExportLink();
}

function renderReview(review) {
  currentReview = review;
  regressionIndex = review.samples.some((sample) => sample.status === "退步") ? 0 : -1;
  const counts = review.summary?.counts || {};
  const baseline = review.baseline || {};
  const candidate = review.candidate || {};
  const runLabel = (run) => `${run.run_name || run.name || run.id || "未命名运行"} / ${run.variant_name || "未命名版本"}（${run.model || "模型未知"}）`;
  elements.meta.textContent = `${runLabel(baseline)} → ${runLabel(candidate)}${review.dataset_id ? ` · 数据集 ${review.dataset_id}` : ""}`;
  elements.summary.replaceChildren(
    metric("样本总数", counts.total ?? review.summary?.total_samples ?? 0, "按样本编号对齐"),
    metric("退步", counts["退步"] ?? 0, "建议优先检查", counts["退步"] ? "delta negative" : ""),
    metric("改进", counts["改进"] ?? 0, "候选评分高于基线", counts["改进"] ? "delta positive" : ""),
    metric("持平", counts["持平"] ?? 0, "两次评分一致"),
    metric("无法比较", counts["无法比较"] ?? 0, "至少一侧无法评分"),
  );
  elements.filter.value = "全部";
  elements.result.hidden = false;
  renderCases();
}

async function compare() {
  clearReview();
  elements.status.textContent = "正在生成逐样本审查结果…";
  elements.compare.disabled = true;
  try {
    const review = await getJSON(`/api/regression-review?${requestQuery()}`);
    renderReview(review);
    elements.status.textContent = "审查完成；可以筛选状态、定位退步样本或导出 Markdown。";
  } catch (error) {
    showError(error.message);
    elements.status.textContent = "无法完成回归审查。";
    updateCompareButton();
  }
}

function navigateRegression(direction) {
  if (!currentReview) return;
  const regressions = currentReview.samples
    .map((sample, index) => ({ ...sample, __index: index }))
    .filter((sample) => sample.status === "退步");
  if (!regressions.length) return;
  if (elements.filter.value !== "退步") elements.filter.value = "退步";
  if (regressionIndex < 0) {
    regressionIndex = direction > 0 ? 0 : regressions.length - 1;
  } else {
    regressionIndex = (regressionIndex + direction + regressions.length) % regressions.length;
  }
  renderCases();
  const target = regressions[regressionIndex];
  const card = document.querySelector(`#review-case-${target.__index}`);
  card?.scrollIntoView({ behavior: "smooth", block: "start" });
  card?.focus({ preventScroll: true });
}

for (const side of Object.keys(evaluationSelects)) {
  evaluationSelects[side].addEventListener("change", () => {
    updateVariants(side);
    clearReview();
    updateCompareButton();
  });
  variantSelects[side].addEventListener("change", () => {
    clearReview();
    updateCompareButton();
  });
}

elements.compare.addEventListener("click", compare);
elements.filter.addEventListener("change", renderCases);
elements.previousRegression.addEventListener("click", () => navigateRegression(-1));
elements.nextRegression.addEventListener("click", () => navigateRegression(1));

async function loadEvaluations() {
  try {
    const result = await getJSON("/api/regression-review/evaluations");
    evaluations = Array.isArray(result) ? result : [];
    for (const side of Object.keys(evaluationSelects)) {
      const select = evaluationSelects[side];
      select.replaceChildren(new Option("请选择评测", ""));
      for (const evaluation of evaluations) select.append(new Option(optionLabel(evaluation), evaluation.id));
      select.disabled = evaluations.length === 0;
    }
    elements.count.textContent = `已保存 ${evaluations.length} 次评测`;
    const requestedBaseline = new URLSearchParams(window.location.search).get("baseline_id");
    if (requestedBaseline && evaluations.some((item) => item.id === requestedBaseline)) {
      evaluationSelects.baseline.value = requestedBaseline;
      updateVariants("baseline");
    }
    elements.status.textContent = evaluations.length ? "请选择基线和候选评测。" : "暂无可审查的已保存评测。";
    updateCompareButton();
  } catch (error) {
    elements.status.textContent = "读取评测列表失败。";
    showError(error.message);
  }
}

loadEvaluations();
