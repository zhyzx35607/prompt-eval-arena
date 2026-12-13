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
const MAX_NOTE_LENGTH = 4000;
let evaluations = [];
let currentReview = null;
let regressionIndex = -1;
let caseNotes = new Map();
let noteDrafts = new Map();
let noteLoadErrors = new Map();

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

async function sendJSON(url, options) {
  const response = await fetch(url, options);
  let value;
  try {
    value = await response.json();
  } catch {
    value = {};
  }
  if (!response.ok) throw new Error(value.error || `请求失败（${response.status}）`);
  return value;
}

function noteKey(evaluationId, caseId) {
  return JSON.stringify([evaluationId, caseId]);
}

function noteFields(note) {
  return {
    failureReason: typeof note?.failure_reason === "string" ? note.failure_reason : "",
    handlingNote: typeof note?.handling_note === "string"
      ? note.handling_note
      : typeof note?.note === "string" ? note.note : "",
  };
}

function hasNote(fields) {
  return Boolean(fields.failureReason.trim() || fields.handlingNote.trim());
}

function noteLength(fields) {
  const failureReason = fields.failureReason.trim();
  const handlingNote = fields.handlingNote.trim();
  return failureReason.length + handlingNote.length + (failureReason && handlingNote ? 1 : 0);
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
  caseNotes = new Map();
  noteDrafts = new Map();
  noteLoadErrors = new Map();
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
  card.append(header, context, answers, renderCaseNote(sample, index));
  return card;
}

function noteOwner(sample) {
  const side = sample.candidate ? "candidate" : sample.baseline ? "baseline" : "";
  const evaluationId = side ? currentReview?.[side]?.id : "";
  const caseId = sample.case_id || sample.sample_id;
  return evaluationId && caseId ? { evaluationId, caseId } : null;
}

function renderCaseNote(sample, index) {
  const section = document.createElement("section");
  section.className = "case-note";
  const heading = document.createElement("div");
  heading.className = "case-note-heading";
  const title = document.createElement("h4");
  title.textContent = "失败原因与处理备注";
  heading.append(title);

  const owner = noteOwner(sample);
  const key = owner ? noteKey(owner.evaluationId, owner.caseId) : "";
  let saved = key ? caseNotes.get(key) : null;
  const savedFields = noteFields(saved);
  const fields = key && noteDrafts.has(key) ? noteDrafts.get(key) : savedFields;
  const controls = document.createElement("div");
  controls.className = "case-note-fields";

  const failureLabel = document.createElement("label");
  const failureId = `failure-reason-${index}`;
  failureLabel.htmlFor = failureId;
  failureLabel.textContent = "失败原因";
  const failureInput = document.createElement("textarea");
  failureInput.id = failureId;
  failureInput.rows = 2;
  failureInput.maxLength = MAX_NOTE_LENGTH;
  failureInput.placeholder = "说明候选回答退步或失败的原因";
  failureInput.value = fields.failureReason;

  const handlingLabel = document.createElement("label");
  const handlingId = `handling-note-${index}`;
  handlingLabel.htmlFor = handlingId;
  handlingLabel.textContent = "处理备注";
  const handlingInput = document.createElement("textarea");
  handlingInput.id = handlingId;
  handlingInput.rows = 2;
  handlingInput.maxLength = MAX_NOTE_LENGTH;
  handlingInput.placeholder = "记录处理方式、修复方案或后续动作";
  handlingInput.value = fields.handlingNote;

  controls.append(failureLabel, failureInput, handlingLabel, handlingInput);
  const actions = document.createElement("div");
  actions.className = "case-note-actions";
  const status = document.createElement("p");
  status.className = "case-note-status";
  status.setAttribute("role", "status");
  status.setAttribute("aria-live", "polite");
  const saveButton = document.createElement("button");
  saveButton.className = "primary";
  saveButton.type = "button";
  saveButton.textContent = "保存备注";
  const deleteButton = document.createElement("button");
  deleteButton.className = "secondary case-note-delete";
  deleteButton.type = "button";
  deleteButton.textContent = "删除备注";
  actions.append(status, saveButton, deleteButton);
  section.append(heading, controls, actions);

  if (!owner) {
    failureInput.disabled = true;
    handlingInput.disabled = true;
    saveButton.disabled = true;
    deleteButton.disabled = true;
    status.textContent = "当前样本不属于可保存的评测。";
    return section;
  }

  const updateControls = (message = "") => {
    const draft = { failureReason: failureInput.value, handlingNote: handlingInput.value };
    const dirty = draft.failureReason !== savedFields.failureReason || draft.handlingNote !== savedFields.handlingNote;
    const saving = section.dataset.saving === "true";
    const tooLong = noteLength(draft) > MAX_NOTE_LENGTH;
    failureInput.disabled = saving;
    handlingInput.disabled = saving;
    saveButton.disabled = saving || tooLong || !hasNote(draft) || !dirty;
    deleteButton.disabled = saving || !saved?.note;
    if (message) {
      status.textContent = message;
    } else if (tooLong) {
      status.textContent = "失败原因与处理记录合计不能超过 4000 字。";
    } else if (noteLoadErrors.has(owner.evaluationId)) {
      status.textContent = `读取已有备注失败：${noteLoadErrors.get(owner.evaluationId)}`;
    } else if (dirty) {
      status.textContent = "有未保存的修改。";
    } else if (saved?.note) {
      status.textContent = saved.updated_at
        ? `已保存：${new Date(saved.updated_at).toLocaleString("zh-CN")}`
        : "已保存。";
    } else {
      status.textContent = "尚无已保存备注。";
    }
  };

  const updateDraft = () => {
    noteDrafts.set(key, { failureReason: failureInput.value, handlingNote: handlingInput.value });
    updateControls();
  };
  failureInput.addEventListener("input", updateDraft);
  handlingInput.addEventListener("input", updateDraft);
  saveButton.addEventListener("click", async () => {
    const draft = { failureReason: failureInput.value, handlingNote: handlingInput.value };
    if (!hasNote(draft) || section.dataset.saving === "true") return;
    if (noteLength(draft) > MAX_NOTE_LENGTH) {
      updateControls("失败原因与处理记录合计不能超过 4000 字。");
      return;
    }
    section.dataset.saving = "true";
    updateControls("正在保存备注…");
    try {
      const result = await sendJSON(
        `/api/review-notes/evaluations/${encodeURIComponent(owner.evaluationId)}/cases/${encodeURIComponent(owner.caseId)}`,
        {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ failure_reason: draft.failureReason, handling_note: draft.handlingNote }),
        },
      );
      caseNotes.set(key, result);
      noteLoadErrors.delete(owner.evaluationId);
      saved = result;
      noteDrafts.delete(key);
      savedFields.failureReason = result.failure_reason ?? draft.failureReason.trim();
      savedFields.handlingNote = result.handling_note ?? draft.handlingNote.trim();
      failureInput.value = savedFields.failureReason;
      handlingInput.value = savedFields.handlingNote;
      updateControls();
    } catch (error) {
      updateControls(`保存失败：${error.message}`);
    } finally {
      section.dataset.saving = "false";
      updateControls(status.textContent);
    }
  });
  deleteButton.addEventListener("click", async () => {
    if (!saved?.note || section.dataset.saving === "true") return;
    section.dataset.saving = "true";
    updateControls("正在删除备注…");
    try {
      await sendJSON(
        `/api/review-notes/evaluations/${encodeURIComponent(owner.evaluationId)}/cases/${encodeURIComponent(owner.caseId)}`,
        { method: "DELETE" },
      );
      caseNotes.delete(key);
      noteLoadErrors.delete(owner.evaluationId);
      saved = null;
      noteDrafts.delete(key);
      failureInput.value = "";
      handlingInput.value = "";
      savedFields.failureReason = "";
      savedFields.handlingNote = "";
      updateControls("备注已删除。");
    } catch (error) {
      updateControls(`删除失败：${error.message}`);
    } finally {
      section.dataset.saving = "false";
      updateControls(status.textContent);
    }
  });
  updateControls();
  return section;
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

async function loadCaseNotes(review) {
  caseNotes = new Map();
  noteLoadErrors = new Map();
  const evaluationIds = [...new Set([review.baseline?.id, review.candidate?.id].filter(Boolean))];
  const results = await Promise.allSettled(evaluationIds.map(async (evaluationId) => {
    const result = await getJSON(`/api/review-notes/evaluations/${encodeURIComponent(evaluationId)}`);
    return { evaluationId, items: Array.isArray(result.items) ? result.items : [] };
  }));
  for (let index = 0; index < results.length; index += 1) {
    const result = results[index];
    if (result.status === "rejected") {
      noteLoadErrors.set(evaluationIds[index], result.reason?.message || "请求失败");
      continue;
    }
    for (const item of result.value.items) {
      if (typeof item.case_id === "string") {
        caseNotes.set(noteKey(result.value.evaluationId, item.case_id), item);
      }
    }
  }
}

async function compare() {
  clearReview();
  elements.status.textContent = "正在生成逐样本审查结果…";
  elements.compare.disabled = true;
  try {
    const review = await getJSON(`/api/regression-review?${requestQuery()}`);
    await loadCaseNotes(review);
    renderReview(review);
    elements.status.textContent = noteLoadErrors.size
      ? "审查已完成；部分已有备注读取失败，仍可继续审查和编辑。"
      : "审查完成；可以筛选状态、定位退步样本或导出 Markdown。";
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
