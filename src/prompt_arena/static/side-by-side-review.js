const $ = (selector, root = document) => root.querySelector(selector);
const state = { evaluationId: '', evaluation: null, review: null, current: 0, busy: false };
const query = new URLSearchParams(location.search);

function escapeHTML(value) {
  return String(value ?? '').replace(/[&<>"']/g, (character) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[character]);
}

function display(value) {
  if (value == null || value === '') return '（空）';
  return typeof value === 'string' ? value : JSON.stringify(value, null, 2);
}

async function api(path, options) {
  let response;
  try {
    response = await fetch(path, { headers: { 'Content-Type': 'application/json' }, ...options });
  } catch (_) {
    throw new Error('无法连接评测服务，请检查网络后重试。');
  }
  if (!response.ok) {
    let message = `请求失败（HTTP ${response.status}）。`;
    try { message = (await response.json()).error || message; } catch (_) { /* 使用状态码提示。 */ }
    throw new Error(message);
  }
  return response.json();
}

function showError(error) {
  const host = $('#review-error');
  host.textContent = error?.message || '发生错误，请重试。';
  host.hidden = false;
}

function clearError() {
  $('#review-error').hidden = true;
}

function setOptions(select, variants, selected, placeholder) {
  select.innerHTML = `<option value="">${escapeHTML(placeholder)}</option>${variants.map((variant) =>
    `<option value="${escapeHTML(variant.name)}"${variant.name === selected ? ' selected' : ''}>${escapeHTML(variant.name)}${variant.model ? ` · ${escapeHTML(variant.model)}` : ''}</option>`).join('')}`;
}

function setVariantOptions(evaluation, desiredA = '', desiredB = '') {
  const variants = evaluation?.variants || [];
  const a = $('#variant-a');
  const b = $('#variant-b');
  setOptions(a, variants, desiredA, variants.length ? '选择 A 版本' : '该实验没有提示词版本');
  setOptions(b, variants, desiredB, variants.length ? '选择 B 版本' : '该实验没有提示词版本');
  a.disabled = variants.length < 2;
  b.disabled = variants.length < 2;
  $('#load-review').disabled = variants.length < 2;
}

async function selectEvaluation(evaluationId, desiredA = '', desiredB = '') {
  state.evaluationId = evaluationId;
  state.evaluation = null;
  state.review = null;
  $('#review-workspace').hidden = true;
  $('#variant-a').disabled = true;
  $('#variant-b').disabled = true;
  $('#load-review').disabled = true;
  if (!evaluationId) return;
  clearError();
  try {
    const evaluation = await api(`/api/evaluations/${encodeURIComponent(evaluationId)}`);
    state.evaluation = evaluation;
    setVariantOptions(evaluation, desiredA, desiredB);
    const compatible = (evaluation.variants || []).length >= 2;
    if (!compatible) showError(new Error('该实验至少需要两个提示词版本才能并排审阅。'));
    if (compatible && desiredA && desiredB && desiredA !== desiredB) await loadReview();
  } catch (error) {
    showError(error);
  }
}

function renderSummary() {
  const summary = state.review?.summary || {};
  $('#summary-a').textContent = summary.a ?? 0;
  $('#summary-b').textContent = summary.b ?? 0;
  $('#summary-tie').textContent = summary.tie ?? 0;
  $('#summary-reviewed').textContent = summary.reviewed ?? 0;
  $('#summary-total').textContent = summary.total ?? state.review?.rows?.length ?? 0;
}

function scoreLabel(row) {
  const checks = Array.isArray(row?.checks) ? row.checks : [];
  if (!checks.length) return row?.error ? '生成失败' : '暂无自动评分';
  const passed = checks.filter((check) => check.passed).length;
  return `自动评分 ${passed} / ${checks.length} · ${row.passed ? '通过' : '未通过'}`;
}

function renderChecks(host, row) {
  const checks = Array.isArray(row?.checks) ? row.checks : [];
  host.innerHTML = checks.map((check) => `<span class="check-result ${check.passed ? 'passed' : 'failed'}"><span aria-hidden="true">${check.passed ? '✓' : '×'}</span> ${escapeHTML(check.detail || check.type)}</span>`).join('');
  if (row?.error) host.innerHTML += `<p class="generation-error">生成错误：${escapeHTML(row.error)}</p>`;
}

function updateChoiceButtons(row) {
  const choice = row?.preference?.choice;
  document.querySelectorAll('[data-choice]').forEach((button) => {
    button.setAttribute('aria-pressed', String(button.dataset.choice === choice));
    button.disabled = state.busy;
  });
  $('#preference-hint').textContent = choice
    ? `已选择「${choice === 'tie' ? '两者持平' : `${choice.toUpperCase()} 更好`}」，可改判；再次选择会更新这条样本的结论。`
    : '可随时改判；再次选择会更新这条样本的结论。';
}

function renderSample() {
  const rows = state.review?.rows || [];
  const row = rows[state.current];
  if (!row) return;
  const index = state.current;
  $('#sample-select').value = row.case_id;
  $('#sample-position').textContent = `${index + 1} / ${rows.length}`;
  $('#sample-input').textContent = display(row.input);
  $('#sample-tags').textContent = row.tags?.length ? `标签：${row.tags.join('、')}` : `样本 ${row.case_id}`;
  $('#sample-expected-wrap').hidden = row.expected == null || row.expected === '';
  $('#sample-expected').textContent = display(row.expected);
  $('#answer-a').textContent = row.a?.response || (row.a?.error ? '（生成失败）' : '（没有回答内容）');
  $('#answer-b').textContent = row.b?.response || (row.b?.error ? '（生成失败）' : '（没有回答内容）');
  $('#score-a').textContent = scoreLabel(row.a);
  $('#score-b').textContent = scoreLabel(row.b);
  $('#model-a').textContent = state.review.variant_a?.model || '';
  $('#model-b').textContent = state.review.variant_b?.model || '';
  renderChecks($('#checks-a'), row.a);
  renderChecks($('#checks-b'), row.b);
  $('#previous-sample').disabled = index === 0 || state.busy;
  $('#next-sample').disabled = index >= rows.length - 1 || state.busy;
  const reviewed = state.review.summary?.reviewed || 0;
  const total = state.review.summary?.total || rows.length;
  $('#completion-note').textContent = reviewed === total ? '全部样本已审阅' : `${total - reviewed} 条尚未审阅`;
  $('#save-status').textContent = state.busy ? '正在保存偏好…' : row.preference ? `已保存：${row.preference.choice === 'tie' ? '持平' : `${row.preference.choice.toUpperCase()} 更好`}` : '尚未选择偏好';
  updateChoiceButtons(row);
  renderSummary();
}

function renderReview(data) {
  state.review = data;
  const rows = data.rows || [];
  $('#name-a').textContent = data.variant_a?.name || '版本 A';
  $('#name-b').textContent = data.variant_b?.name || '版本 B';
  $('#sample-select').innerHTML = rows.map((row, index) => {
    const preference = row.preference?.choice;
    const marker = preference ? ` · ${preference === 'tie' ? '持平' : preference.toUpperCase()}` : ' · 待审';
    return `<option value="${escapeHTML(row.case_id)}">${index + 1}. ${escapeHTML(row.case_id)}${marker}</option>`;
  }).join('');
  $('#review-workspace').hidden = rows.length === 0;
  if (!rows.length) {
    showError(new Error('此实验没有可供审阅的样本。'));
    renderSummary();
    return;
  }
  const nextUnreviewed = rows.findIndex((row) => !row.preference);
  state.current = nextUnreviewed < 0 ? rows.length - 1 : nextUnreviewed;
  renderSample();
}

async function loadReview() {
  const evaluationId = $('#review-evaluation').value;
  const a = $('#variant-a').value;
  const b = $('#variant-b').value;
  if (!evaluationId || !a || !b) {
    showError(new Error('请选择实验和 A、B 两个提示词版本。'));
    return;
  }
  if (a === b) {
    showError(new Error('A、B 需要选择两个不同的提示词版本。'));
    return;
  }
  clearError();
  $('#load-review').disabled = true;
  try {
    const params = new URLSearchParams({ variant_a: a, variant_b: b });
    const data = await api(`/api/side-by-side-review/${encodeURIComponent(evaluationId)}?${params}`);
    const nextUrl = new URL(location.href);
    nextUrl.search = new URLSearchParams({ evaluation: evaluationId, variant_a: a, variant_b: b });
    history.replaceState(null, '', nextUrl);
    const link = new URL('/', location.origin);
    link.searchParams.set('evaluation', evaluationId);
    $('#return-evaluation').href = link.pathname + link.search;
    renderReview(data);
  } catch (error) {
    showError(error);
  } finally {
    $('#load-review').disabled = false;
  }
}

function moveTo(index) {
  const rows = state.review?.rows || [];
  if (index < 0 || index >= rows.length) return;
  state.current = index;
  renderSample();
}

async function saveChoice(choice) {
  if (state.busy || !state.review) return;
  const rows = state.review.rows;
  const row = rows[state.current];
  if (!row) return;
  state.busy = true;
  clearError();
  renderSample();
  try {
    const data = await api('/api/side-by-side-review/preferences', {
      method: 'POST', body: JSON.stringify({
        evaluation_id: state.evaluationId,
        variant_a: state.review.variant_a.name,
        variant_b: state.review.variant_b.name,
        case_id: row.case_id,
        choice,
      }),
    });
    state.review = data;
    const next = Math.min(state.current + 1, data.rows.length - 1);
    state.current = next;
    const options = $('#sample-select');
    options.innerHTML = data.rows.map((item, index) => {
      const selected = item.preference?.choice;
      return `<option value="${escapeHTML(item.case_id)}">${index + 1}. ${escapeHTML(item.case_id)}${selected ? ` · ${selected === 'tie' ? '持平' : selected.toUpperCase()}` : ' · 待审'}</option>`;
    }).join('');
    renderSample();
  } catch (error) {
    showError(error);
  } finally {
    state.busy = false;
    if (state.review) renderSample();
  }
}

async function init() {
  const evaluationSelect = $('#review-evaluation');
  try {
    const evaluations = await api('/api/evaluations');
    evaluationSelect.innerHTML = `<option value="">选择已保存的实验</option>${evaluations.map((item) => {
      const date = item.created_at ? new Date(item.created_at).toLocaleString('zh-CN') : '已保存实验';
      return `<option value="${escapeHTML(item.id)}">${escapeHTML(date)} · ${item.case_count} 条样本</option>`;
    }).join('')}`;
  } catch (error) {
    evaluationSelect.innerHTML = '<option value="">无法读取实验</option>';
    showError(error);
    return;
  }
  const requestedId = query.get('evaluation') || '';
  const requestedA = query.get('variant_a') || query.get('a') || '';
  const requestedB = query.get('variant_b') || query.get('b') || '';
  if (requestedId && [...evaluationSelect.options].some((option) => option.value === requestedId)) {
    evaluationSelect.value = requestedId;
    await selectEvaluation(requestedId, requestedA, requestedB);
  }
  evaluationSelect.addEventListener('change', () => selectEvaluation(evaluationSelect.value));
  $('#load-review').addEventListener('click', loadReview);
  document.querySelectorAll('[data-choice]').forEach((button) => button.addEventListener('click', () => saveChoice(button.dataset.choice)));
  $('#previous-sample').addEventListener('click', () => moveTo(state.current - 1));
  $('#next-sample').addEventListener('click', () => moveTo(state.current + 1));
  $('#sample-select').addEventListener('change', (event) => {
    const index = state.review?.rows.findIndex((row) => row.case_id === event.target.value) ?? -1;
    moveTo(index);
  });
  const variantsChanged = () => {
    state.review = null;
    $('#review-workspace').hidden = true;
    $('#load-review').disabled = !$('#variant-a').value || !$('#variant-b').value;
  };
  $('#variant-a').addEventListener('change', variantsChanged);
  $('#variant-b').addEventListener('change', variantsChanged);
}

init();
