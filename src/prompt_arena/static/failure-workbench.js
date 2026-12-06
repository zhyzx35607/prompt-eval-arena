const $ = (selector) => document.querySelector(selector);
const categories = [
  ['missing_detail', '缺少细节'],
  ['wrong_format', '格式错误'],
  ['unsupported_claim', '缺乏依据的说法'],
];
const state = { evaluations: [], evaluation: null, datasets: [], answers: [], reviews: new Map() };

function escapeHTML(value) {
  return String(value ?? '').replace(/[&<>"']/g, (character) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[character]);
}

async function api(path, options = {}) {
  const response = await fetch(path, { headers: { 'Content-Type': 'application/json', ...(options.headers || {}) }, ...options });
  if (!response.ok) {
    let message = `${response.status} ${response.statusText}`;
    try {
      const body = await response.json();
      message = body.error || message;
    } catch (_) { /* Keep the HTTP status when the response is not JSON. */ }
    throw new Error(message);
  }
  return response.json();
}

function reviewKey(answer) {
  return JSON.stringify([answer.variantName, answer.caseId]);
}

function answerScore(answer) {
  const checks = Array.isArray(answer.row.checks) ? answer.row.checks : [];
  if (!checks.length) return answer.row.passed ? 1 : 0;
  return checks.filter((check) => check.passed).length / checks.length;
}

function answerInputText(answer) {
  const input = answer.row.input ?? answer.row.case?.input ?? {};
  return typeof input === 'string' ? input : JSON.stringify(input);
}

function labelForCategory(category) {
  return categories.find(([value]) => value === category)?.[1] || category;
}

function reviewFor(answer) {
  const key = reviewKey(answer);
  if (!state.reviews.has(key)) {
    const sourceCase = answer.row.case || {};
    state.reviews.set(key, {
      selected: !answer.row.passed || Boolean(answer.row.error),
      expected: sourceCase.expected ?? answer.row.expected ?? '',
      notes: '',
      categories: [],
    });
  }
  return state.reviews.get(key);
}

function setError(message = '') {
  const host = $('#failure-error');
  host.textContent = message;
  host.hidden = !message;
}

function filteredAnswers() {
  const query = $('#filter-case').value.trim().toLowerCase();
  const status = $('#filter-score').value;
  const minimum = $('#filter-min-score').value === '' ? null : Number($('#filter-min-score').value);
  const model = $('#filter-model').value;
  const category = $('#filter-category').value;
  return state.answers.filter((answer) => {
    const sourceCase = answer.row.case || {};
    const searchable = `${answer.caseId} ${sourceCase.name || ''} ${answerInputText(answer)}`.toLowerCase();
    const score = answerScore(answer);
    const passed = Boolean(answer.row.passed) && !answer.row.error;
    const review = reviewFor(answer);
    if (query && !searchable.includes(query)) return false;
    if (status === 'failed' && passed) return false;
    if (status === 'passed' && !passed) return false;
    if (minimum !== null && score < minimum) return false;
    if (model && answer.model !== model) return false;
    if (category === '__unassigned' && review.categories.length) return false;
    if (category && category !== '__unassigned' && !review.categories.includes(category)) return false;
    return true;
  });
}

function renderAnswers() {
  const visible = filteredAnswers();
  const host = $('#failure-answer-list');
  $('#failure-count').textContent = `显示 ${visible.length} / ${state.answers.length} 条回答`;
  const selectedCount = state.answers.filter((answer) => reviewFor(answer).selected).length;
  $('#selected-failure-count').textContent = `已选择 ${selectedCount} 条回答`;
  $('#save-failure-dataset').disabled = selectedCount === 0;
  if (!visible.length) {
    host.innerHTML = '<div class="empty-inline">没有符合这些筛选条件的已保存回答。</div>';
    return;
  }
  host.innerHTML = visible.map((answer) => {
    const review = reviewFor(answer);
    const sourceCase = answer.row.case || {};
    const score = answerScore(answer);
    const passed = Boolean(answer.row.passed) && !answer.row.error;
    const checks = Array.isArray(answer.row.checks) ? answer.row.checks : [];
    const sourceUrl = `/#evaluation=${encodeURIComponent(state.evaluation.id)}&case_id=${encodeURIComponent(answer.caseId)}`;
    const categoryChoices = categories.map(([value, label]) => `<label class="failure-category"><input type="checkbox" data-field="category" value="${value}" ${review.categories.includes(value) ? 'checked' : ''}><span>${label}</span></label>`).join('');
    return `<article class="failure-answer ${passed ? 'pass' : 'fail'}" data-answer-key="${escapeHTML(reviewKey(answer))}">
      <div class="failure-answer-head">
        <label class="failure-select"><input type="checkbox" data-field="selected" ${review.selected ? 'checked' : ''}><span>纳入数据集</span></label>
        <div class="failure-answer-title"><strong>${escapeHTML(sourceCase.name || answer.caseId)}</strong><span>案例 <a href="${sourceUrl}" target="_blank" rel="noopener">${escapeHTML(answer.caseId)}</a> · ${escapeHTML(answer.variantName)}</span></div>
        <div class="failure-answer-score"><span class="status-pill ${passed ? 'pass' : 'fail'}">${passed ? '通过' : answer.row.error ? '错误' : '未通过'}</span><strong>${(score * 100).toFixed(0)}%</strong></div>
      </div>
      ${answer.row.error ? `<p class="failure-provider-error">${escapeHTML(answer.row.error)}</p>` : ''}
      <div class="failure-answer-details">
        <div class="failure-observed"><strong>模型回答</strong><pre>${escapeHTML(answer.row.response || '')}</pre></div>
        <div class="failure-input"><strong>原始输入</strong><pre>${escapeHTML(answerInputText(answer))}</pre></div>
      </div>
      <div class="failure-review-fields">
        <fieldset><legend>失败原因</legend><div class="failure-categories">${categoryChoices}</div></fieldset>
        <label>正确的参考答案<textarea data-field="expected" rows="4" spellcheck="false">${escapeHTML(review.expected)}</textarea></label>
        <label>复盘备注<textarea data-field="notes" rows="2" placeholder="需要改进什么？">${escapeHTML(review.notes)}</textarea></label>
      </div>
      <div class="failure-checks">${checks.length ? checks.map((check) => `<span class="${check.passed ? 'check-pass' : 'check-fail'}">${check.passed ? '✓' : '×'} ${escapeHTML(check.detail || check.type)}</span>`).join('') : '<span class="check-fail">没有记录评分检查项</span>'}</div>
    </article>`;
  }).join('');
}

function renderModelFilter() {
  const models = [...new Set(state.answers.map((answer) => answer.model).filter(Boolean))];
  const select = $('#filter-model');
  const previous = select.value;
  select.innerHTML = `<option value="">全部模型</option>${models.map((model) => `<option value="${escapeHTML(model)}">${escapeHTML(model)}</option>`).join('')}`;
  if (models.includes(previous)) select.value = previous;
}

function renderCategoryFilter() {
  const select = $('#filter-category');
  const previous = select.value;
  const assigned = [...new Set(state.answers.flatMap((answer) => reviewFor(answer).categories))];
  select.innerHTML = `<option value="">全部类别</option><option value="__unassigned">未分类</option>${assigned.map((category) => `<option value="${escapeHTML(category)}">${escapeHTML(labelForCategory(category))}</option>`).join('')}`;
  if ([...select.options].some((option) => option.value === previous)) select.value = previous;
}

function collectAnswers(evaluation) {
  const answers = [];
  for (const variant of evaluation.variants || []) {
    for (const row of variant.rows || []) {
      if (row.error || typeof row.response !== 'string') continue;
      answers.push({
        variantName: variant.name,
        caseId: row.case_id,
        model: row.model || variant.model || evaluation.model || '',
        row,
      });
    }
  }
  state.answers = answers;
  state.reviews = new Map();
  const caseCount = evaluation.case_count || answers.length;
  $('#failure-run-meta').textContent = `${evaluation.model || '配置的模型'} · ${evaluation.provider || '模型服务'} · ${caseCount} 条案例 · ${evaluation.variants?.length || 0} 个提示词版本`;
  renderModelFilter();
  renderCategoryFilter();
  renderAnswers();
}

async function openRun(evaluationId) {
  if (!evaluationId) return;
  setError();
  $('#failure-answer-list').innerHTML = '<div class="loading-line">正在加载已保存的回答…</div>';
  try {
    const evaluation = await api(`/api/evaluations/${encodeURIComponent(evaluationId)}`);
    state.evaluation = evaluation;
    collectAnswers(evaluation);
  } catch (error) {
    $('#failure-answer-list').innerHTML = '<div class="empty-inline">无法加载这项已保存的评测。</div>';
    setError(`无法打开已保存的评测：${error.message}`);
  }
}

async function loadDatasets() {
  try {
    state.datasets = await api('/api/failure-workbench/datasets');
    renderDatasets();
  } catch (error) {
    $('#saved-dataset-list').innerHTML = `<p class="empty-inline">无法加载数据集：${escapeHTML(error.message)}</p>`;
  }
}

function renderDatasets() {
  const host = $('#saved-dataset-list');
  host.innerHTML = state.datasets.length ? state.datasets.map((dataset) => `
    <article class="saved-dataset-row">
      <div><strong>${escapeHTML(dataset.name)}</strong><span>${dataset.case_count} 条案例</span></div>
      <div class="saved-dataset-actions"><a class="secondary-button" href="/api/failure-workbench/datasets/${encodeURIComponent(dataset.id)}.jsonl" download>导出 JSONL</a><a class="primary-button" href="/?dataset=${encodeURIComponent(dataset.id)}">评测此数据集</a></div>
    </article>`).join('') : '<div class="empty-inline">还没有修复数据集。</div>';
}

async function saveDataset() {
  setError();
  const name = $('#dataset-name').value.trim();
  const reviews = state.answers.filter((answer) => reviewFor(answer).selected).map((answer) => ({
    case_id: answer.caseId,
    variant_name: answer.variantName,
    expected: reviewFor(answer).expected,
    categories: reviewFor(answer).categories,
    notes: reviewFor(answer).notes,
  }));
  if (!state.evaluation) return setError('请先打开一项已保存的评测。');
  if (!name) return setError('请填写修复数据集名称。');
  if (!reviews.length) return setError('请至少选择一条回答。');
  if (reviews.some((review) => !review.expected.trim())) return setError('请为每个选中的案例填写参考答案。');
  if (reviews.some((review) => !review.categories.length)) return setError('请为每个选中的案例至少选择一个失败类别。');
  const button = $('#save-failure-dataset');
  button.disabled = true;
  button.textContent = '正在保存…';
  try {
    const dataset = await api('/api/failure-workbench/datasets', {
      method: 'POST',
      body: JSON.stringify({ evaluation_id: state.evaluation.id, name, reviews }),
    });
    const saved = $('#saved-dataset-result');
    saved.hidden = false;
    saved.innerHTML = `<strong>${escapeHTML(dataset.name)}</strong> 已保存，包含 ${dataset.case_count} 条案例。<a href="/api/failure-workbench/datasets/${encodeURIComponent(dataset.id)}.jsonl" download>导出 JSONL</a> <a href="/?dataset=${encodeURIComponent(dataset.id)}">评测此数据集</a>`;
    await loadDatasets();
  } catch (error) {
    setError(`无法保存修复数据集：${error.message}`);
  } finally {
    button.disabled = state.answers.filter((answer) => reviewFor(answer).selected).length === 0;
    button.textContent = '保存修复数据集';
  }
}

function updateReviewsFromCard(card, event) {
  const answer = state.answers.find((item) => reviewKey(item) === card.dataset.answerKey);
  if (!answer) return;
  const review = reviewFor(answer);
  const field = event.target.dataset.field;
  if (field === 'selected') review.selected = event.target.checked;
  if (field === 'expected') review.expected = event.target.value;
  if (field === 'notes') review.notes = event.target.value;
  if (field === 'category') {
    if (event.target.checked && !review.categories.includes(event.target.value)) review.categories.push(event.target.value);
    if (!event.target.checked) review.categories = review.categories.filter((category) => category !== event.target.value);
    renderCategoryFilter();
    renderAnswers();
    return;
  }
  const selectedCount = state.answers.filter((item) => reviewFor(item).selected).length;
  $('#selected-failure-count').textContent = `已选择 ${selectedCount} 条回答`;
  $('#save-failure-dataset').disabled = selectedCount === 0;
}

function handleAnswerEdit(event) {
  const card = event.target.closest('.failure-answer');
  if (card) updateReviewsFromCard(card, event);
}

async function load() {
  try {
    const [config, evaluations] = await Promise.all([api('/api/config'), api('/api/evaluations')]);
    $('#provider-label').textContent = [config.provider, config.model].filter(Boolean).join(' · ') || '运行服务已连接';
    state.evaluations = Array.isArray(evaluations) ? evaluations : [];
    const select = $('#failure-run');
    select.innerHTML = `<option value="">选择一项已保存的评测…</option>${state.evaluations.map((evaluation) => {
      const date = evaluation.created_at ? new Date(evaluation.created_at).toLocaleString('zh-CN') : '已保存的评测';
      return `<option value="${escapeHTML(evaluation.id)}">${escapeHTML(date)} · ${evaluation.case_count || 0} 条案例</option>`;
    }).join('')}`;
    const requestedId = new URLSearchParams(location.search).get('evaluation');
    if (requestedId && state.evaluations.some((evaluation) => evaluation.id === requestedId)) {
      select.value = requestedId;
      await openRun(requestedId);
    }
  } catch (error) {
    setError(`无法连接运行服务：${error.message}`);
  }
  await loadDatasets();
}

$('#open-failure-run').addEventListener('click', () => openRun($('#failure-run').value));
$('#failure-run').addEventListener('change', () => openRun($('#failure-run').value));
$('#save-failure-dataset').addEventListener('click', saveDataset);
$('#failure-answer-list').addEventListener('input', handleAnswerEdit);
$('#failure-answer-list').addEventListener('change', handleAnswerEdit);
for (const selector of ['#filter-case', '#filter-score', '#filter-min-score', '#filter-model', '#filter-category']) {
  $(selector).addEventListener('input', renderAnswers);
  $(selector).addEventListener('change', renderAnswers);
}

load();
