const $ = (selector) => document.querySelector(selector);
const state = { evaluations: [], session: null, busy: false };
const sessionKey = "prompt-arena-blind-preference-session";
const initialSessionId = new URLSearchParams(location.search).get("session");

function node(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text != null) element.textContent = text;
  return element;
}

function display(value) {
  if (value == null || value === "") return "（无内容）";
  return typeof value === "string" ? value : JSON.stringify(value, null, 2);
}

function showError(target, error) {
  target.textContent = error.message || String(error);
  target.hidden = false;
}

async function api(url, options = {}) {
  const headers = { ...(options.headers || {}) };
  if (options.body) headers["Content-Type"] = "application/json";
  const response = await fetch(url, { ...options, headers });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || `请求失败（${response.status}）`);
  return data;
}

function evaluation(side) {
  return state.evaluations.find((item) => item.id === $(`#${side}-evaluation`).value);
}

function setVariantOptions(side, desired = "") {
  const select = $(`#${side}-variant`);
  select.replaceChildren(new Option("请选择提示词版本", ""));
  const item = evaluation(side);
  for (const variant of item?.variants || []) {
    const name = variant.name || variant.variant_name;
    if (!name) continue;
    const model = variant.model ? ` · ${variant.model}` : "";
    select.append(new Option(`${name}${model}`, name));
  }
  if ([...select.options].some((option) => option.value === desired)) select.value = desired;
  select.disabled = state.busy || !item?.variants?.length;
}

function updateSetupControls() {
  const left = evaluation("left");
  const right = evaluation("right");
  const leftVariant = $("#left-variant").value;
  const rightVariant = $("#right-variant").value;
  const same = left && right && left.id === right.id && leftVariant === rightVariant;
  const ready = Boolean(left && right && leftVariant && rightVariant && !same);
  $("#start-session").disabled = state.busy || !ready;
  $("#start-session").textContent = state.busy ? "正在创建…" : "开始盲评";
  for (const side of ["left", "right"]) {
    $(`#${side}-evaluation`).disabled = state.busy || !state.evaluations.length;
    $(`#${side}-variant`).disabled = state.busy || !evaluation(side)?.variants?.length;
  }
  if (state.busy) return;
  $("#setup-status").textContent = same ? "请选择两个不同的回答来源。"
    : ready ? "将按共同样本标识对齐两组回答，可开始逐题盲评。"
      : state.evaluations.length ? "请选择两组实验结果和对应的提示词版本。"
        : "暂无已保存实验，请先回到评测工作台运行实验。";
}

function renderEvaluations() {
  for (const side of ["left", "right"]) {
    const select = $(`#${side}-evaluation`);
    const desired = select.value;
    select.replaceChildren(new Option("请选择实验结果", ""));
    for (const item of state.evaluations) {
      const date = item.created_at ? new Date(item.created_at).toLocaleString("zh-CN") : "已保存实验";
      const count = Number(item.case_count || 0);
      const dataset = item.dataset_id ? ` · ${item.dataset_id}` : "";
      select.append(new Option(`${date} · ${count} 题${dataset}`, item.id));
    }
    if ([...select.options].some((option) => option.value === desired)) select.value = desired;
    setVariantOptions(side);
  }
  $("#evaluation-count").textContent = `已保存 ${state.evaluations.length} 组实验结果`;
  updateSetupControls();
}

async function loadEvaluations() {
  const data = await api("/api/blind-preference/evaluations");
  state.evaluations = Array.isArray(data.evaluations) ? data.evaluations : [];
  renderEvaluations();
}

function updateProgress(session) {
  const progress = session.progress || {};
  const total = Number(progress.total ?? session.questions?.length ?? 0);
  const completed = Number(progress.completed ?? 0);
  const remaining = Number(progress.remaining ?? Math.max(0, total - completed));
  const question = session.current_question;
  const number = Number(question?.number || completed + 1);
  $("#question-progress").textContent = total ? `第 ${Math.min(number, total)} / ${total} 题` : "盲评进度";
  $("#answered-progress").textContent = `已完成 ${completed} 题 · 剩余 ${remaining} 题`;
  const percentage = total ? Math.min(100, (completed / total) * 100) : 0;
  $("#progress-fill").style.width = `${percentage}%`;
  $(".review-panel .progress-track").setAttribute("aria-valuenow", String(Math.round(percentage)));
}

function clearSourceSelections() {
  state.evaluations = [];
  for (const side of ["left", "right"]) {
    $(`#${side}-evaluation`).replaceChildren(new Option("盲评进行中", ""));
    $(`#${side}-variant`).replaceChildren(new Option("来源已隐藏", ""));
    $(`#${side}-evaluation`).disabled = true;
    $(`#${side}-variant`).disabled = true;
  }
  $("#evaluation-count").textContent = "";
}

function renderCurrentSession(session) {
  state.session = session;
  clearSourceSelections();
  $("#setup-panel").hidden = true;
  $("#result-panel").hidden = true;
  $("#review-panel").hidden = false;
  $("#review-error").hidden = true;
  $("#question-heading").textContent = "哪份回答更好？";
  updateProgress(session);

  const question = session.current_question;
  const complete = Boolean(session.revealed || !question || Number(session.progress?.remaining) === 0);
  $("#question-content").hidden = complete;
  $("#question-actions").hidden = complete;
  $("#complete-panel").hidden = !complete;
  if (complete) {
    $("#review-status").textContent = "所有题目已保存，可以揭晓来源并查看结果。";
    $("#reveal-results").disabled = state.busy;
    $("#reveal-results").textContent = state.busy ? "正在整理结果…" : "揭晓来源与偏好结果";
    return;
  }

  const prompt = question.question ?? question.input ?? "";
  const promptElement = $("#question-prompt");
  promptElement.hidden = prompt === "";
  promptElement.textContent = display(prompt);
  $("#left-answer").textContent = display(question.left_answer ?? question.left?.answer ?? question.answer_left);
  $("#right-answer").textContent = display(question.right_answer ?? question.right?.answer ?? question.answer_right);
  $("#review-status").textContent = "每次选择都会自动保存，可随时退出后继续。";
  for (const button of $("#question-actions").querySelectorAll("button")) button.disabled = state.busy;
}

async function openSession(sessionId, updateUrl = true) {
  const session = await api(`/api/blind-preference/sessions/${encodeURIComponent(sessionId)}`);
  localStorage.setItem(sessionKey, sessionId);
  if (updateUrl) history.replaceState({}, "", `${location.pathname}?session=${encodeURIComponent(sessionId)}`);
  if (session.revealed) {
    renderResults(session);
    return;
  }
  renderCurrentSession(session);
}

async function loadSessions() {
  const data = await api("/api/blind-preference/sessions");
  const sessions = Array.isArray(data.sessions) ? data.sessions : [];
  const host = $("#saved-sessions");
  host.replaceChildren();
  if (!sessions.length) {
    host.append(node("p", "session-empty", "还没有盲评记录。创建盲评后，可从这里继续尚未完成的题目。"));
    return;
  }
  for (const session of sessions) {
    const progress = session.progress || {};
    const total = Number(progress.total ?? session.total ?? 0);
    const completed = Number(progress.completed ?? session.completed ?? 0);
    const remaining = Number(progress.remaining ?? Math.max(0, total - completed));
    const created = session.created_at ? new Date(session.created_at).toLocaleString("zh-CN") : "已保存盲评";
    const row = node("article", "session-row");
    const info = node("div", "session-info");
    info.append(node("strong", "", `${created} · ${completed} / ${total} 题已完成`));
    info.append(node("span", "", session.revealed ? "已揭晓，可查看逐题结果" : `剩余 ${remaining} 题 · 可继续盲评`));
    const button = node("button", "secondary", session.revealed ? "查看结果" : "继续盲评");
    button.type = "button";
    button.addEventListener("click", () => runBusy(button, () => openSession(session.id)));
    row.append(info, button);
    host.append(row);
  }
}

async function createSession() {
  const payload = {
    left_evaluation_id: $("#left-evaluation").value,
    left_variant_name: $("#left-variant").value,
    right_evaluation_id: $("#right-evaluation").value,
    right_variant_name: $("#right-variant").value,
  };
  const session = await api("/api/blind-preference/sessions", {
    method: "POST",
    body: JSON.stringify(payload),
  });
  await openSession(session.id);
  await loadSessions();
}

async function answerCurrentQuestion(choice) {
  const question = state.session?.current_question;
  if (!question) return;
  const sessionId = state.session.id;
  const response = await api(`/api/blind-preference/sessions/${encodeURIComponent(sessionId)}/votes`, {
    method: "POST",
    body: JSON.stringify({ question_id: question.id, choice }),
  });
  renderCurrentSession(response);
  await loadSessions();
}

function sourceLabel(source, sources) {
  if (source && typeof source === "object") return formatSource(source);
  if (source === "A" || source === "B") return formatSource(sources?.[source], source);
  return source || "来源未知";
}

function formatSource(source, key = "") {
  if (!source || typeof source !== "object") return `来源 ${key}`;
  const parts = [];
  if (source.model) parts.push(source.model);
  if (source.variant || source.variant_name) parts.push(source.variant || source.variant_name);
  if (source.evaluation_id) parts.push(`实验 ${source.evaluation_id}`);
  return parts.join(" · ") || `来源 ${key}`;
}

function metric(label, value, detail) {
  const card = node("article", "metric");
  card.append(node("span", "metric-label", label), node("strong", "metric-value", value), node("span", "metric-detail", detail));
  return card;
}

function percentage(value) {
  const number = Number(value);
  if (!Number.isFinite(number)) return "0.0%";
  return `${(number <= 1 ? number * 100 : number).toFixed(1)}%`;
}

function renderSourceSummary(sources, summary) {
  const host = $("#source-summary");
  host.replaceChildren();
  for (const key of ["A", "B"]) {
    const source = sources?.[key] || {};
    const card = node("article", "source-card");
    card.append(node("h4", "", `来源 ${key}`));
    card.append(node("strong", "", formatSource(source, key)));
    if (source.created_at) card.append(node("span", "", `实验时间 ${new Date(source.created_at).toLocaleString("zh-CN")}`));
    host.append(card);
  }
  const sourceAWins = Number(summary.source_a_wins || 0);
  const sourceBWins = Number(summary.source_b_wins || 0);
  const ties = Number(summary.ties || 0);
  const neither = Number(summary.neither || 0);
  const skipped = Number(summary.skipped || 0);
  const decisive = Number(summary.decisive_votes ?? sourceAWins + sourceBWins);
  $("#result-metrics").replaceChildren(
    metric("来源 A 胜率", percentage(summary.source_a_win_rate ?? (decisive ? sourceAWins / decisive : 0)), `${formatSource(sources?.A, "A")} · ${sourceAWins} / ${decisive} 次明确偏好`),
    metric("来源 B 胜率", percentage(summary.source_b_win_rate ?? (decisive ? sourceBWins / decisive : 0)), `${formatSource(sources?.B, "B")} · ${sourceBWins} / ${decisive} 次明确偏好`),
    metric("平局", String(ties), "两份回答同样好"),
    metric("都不满意", String(neither), "两份回答都不满意"),
    metric("跳过", String(skipped), "不计入胜率"),
  );
  $("#result-meta").textContent = `${Number(summary.completed || 0)} / ${Number(summary.total || 0)} 题已处理 · ${decisive} 次来源偏好参与胜率计算`;
}

function renderDecision(question, sources) {
  const card = node("article", "decision-card");
  const heading = node("div", "decision-heading");
  heading.append(node("strong", "", `第 ${question.number || "—"} 题 · 样本 ${question.case_id || "—"}`));
  const choice = question.selected_source || question.vote;
  const choiceText = choice === "A" ? `${formatSource(sources?.A, "A")} 更受偏好`
    : choice === "B" ? `${formatSource(sources?.B, "B")} 更受偏好`
      : choice === "tie" || choice === "平局" ? "两者相当"
        : choice === "neither" || choice === "都不满意" ? "都不满意"
        : choice === "skip" || choice === "已跳过" ? "已跳过"
          : question.vote === "left" ? "左侧更好"
            : question.vote === "right" ? "右侧更好"
              : question.vote === "tie" ? "两者相当"
                : question.vote === "neither" ? "都不满意"
                  : question.vote === "skip" ? "已跳过" : "未作答";
  const choiceClass = choiceText === "两者相当" ? "decision-choice tie"
    : choiceText === "都不满意" ? "decision-choice neither"
      : choiceText === "已跳过" ? "decision-choice skip" : "decision-choice";
  heading.append(node("span", choiceClass, choiceText));
  card.append(heading);
  const prompt = question.question ?? question.input;
  if (prompt != null && prompt !== "") card.append(node("p", "decision-question", display(prompt)));
  const answers = node("div", "decision-answers");
  for (const side of ["left", "right"]) {
    const answer = node("section", "decision-answer");
    const source = question[`${side}_source`];
    const sideChoice = question.vote === side;
    const title = `${side === "left" ? "左侧" : "右侧"} · ${sourceLabel(source, sources)}${sideChoice ? " · 用户选择" : ""}`;
    answer.append(node("h5", sideChoice ? "source-win" : "", title));
    answer.append(node("pre", "", display(question[`${side}_answer`] ?? question[side]?.answer)));
    answers.append(answer);
  }
  card.append(answers);
  return card;
}

function renderResults(result) {
  const session = result.session || result;
  const sources = session.sources || {};
  const summary = session.summary || {};
  state.session = session;
  clearSourceSelections();
  $("#setup-panel").hidden = true;
  $("#review-panel").hidden = true;
  $("#result-panel").hidden = false;
  renderSourceSummary(sources, summary);
  const decisions = $("#decision-list");
  decisions.replaceChildren();
  for (const question of session.questions || []) decisions.append(renderDecision(question, sources));
  localStorage.setItem(sessionKey, session.id);
  history.replaceState({}, "", `${location.pathname}?session=${encodeURIComponent(session.id)}`);
}

async function revealResults() {
  const sessionId = state.session?.id;
  if (!sessionId) return;
  const result = await api(`/api/blind-preference/sessions/${encodeURIComponent(sessionId)}/reveal`, { method: "POST" });
  renderResults(result);
  await loadSessions();
}

async function runBusy(button, action) {
  if (state.busy) return;
  state.busy = true;
  $("#leave-review").disabled = true;
  $("#new-session").disabled = true;
  if (button) button.disabled = true;
  $("#review-error").hidden = true;
  $("#setup-error").hidden = true;
  if (button === $("#start-session")) updateSetupControls();
  else if (state.session && !$("#review-panel").hidden) renderCurrentSession(state.session);
  try {
    await action();
  } catch (error) {
    const target = $("#review-panel").hidden ? $("#setup-error") : $("#review-error");
    showError(target, error);
  } finally {
    state.busy = false;
    $("#leave-review").disabled = false;
    $("#new-session").disabled = false;
    if (button) button.disabled = false;
    if (!$("#setup-panel").hidden) updateSetupControls();
    if (!$("#review-panel").hidden && state.session) renderCurrentSession(state.session);
  }
}

$("#left-evaluation").addEventListener("change", () => { setVariantOptions("left"); updateSetupControls(); });
$("#right-evaluation").addEventListener("change", () => { setVariantOptions("right"); updateSetupControls(); });
$("#left-variant").addEventListener("change", updateSetupControls);
$("#right-variant").addEventListener("change", updateSetupControls);
$("#start-session").addEventListener("click", (event) => runBusy(event.currentTarget, createSession));
$("#refresh-sessions").addEventListener("click", (event) => runBusy(event.currentTarget, loadSessions));
$("#leave-review").addEventListener("click", () => {
  if (state.busy) return;
  state.session = null;
  localStorage.removeItem(sessionKey);
  history.replaceState({}, "", location.pathname);
  $("#review-panel").hidden = true;
  $("#result-panel").hidden = true;
  $("#setup-panel").hidden = false;
  runBusy(null, async () => { await loadEvaluations(); await loadSessions(); });
});
$("#question-actions").addEventListener("click", (event) => {
  const button = event.target.closest("[data-choice]");
  if (button) runBusy(null, () => answerCurrentQuestion(button.dataset.choice));
});
$("#reveal-results").addEventListener("click", (event) => runBusy(event.currentTarget, revealResults));
$("#new-session").addEventListener("click", () => {
  if (state.busy) return;
  state.session = null;
  localStorage.removeItem(sessionKey);
  history.replaceState({}, "", location.pathname);
  $("#result-panel").hidden = true;
  $("#setup-panel").hidden = false;
  runBusy(null, async () => { await loadEvaluations(); await loadSessions(); });
});

async function initialize() {
  try {
    const sessionId = initialSessionId || localStorage.getItem(sessionKey);
    if (sessionId) {
      try {
        await Promise.all([loadSessions(), openSession(sessionId, !initialSessionId)]);
        return;
      } catch (error) {
        localStorage.removeItem(sessionKey);
        history.replaceState({}, "", location.pathname);
        await Promise.all([loadEvaluations(), loadSessions()]);
        showError($("#setup-error"), error);
        return;
      }
    }
    await Promise.all([loadEvaluations(), loadSessions()]);
  } catch (error) {
    showError($("#setup-error"), error);
    $("#setup-status").textContent = "无法读取盲评数据，请检查应用服务后重试。";
  }
}

initialize();
