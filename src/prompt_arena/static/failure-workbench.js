const $ = (selector) => document.querySelector(selector);
const categories = [
  ['missing_detail', 'Missing detail'],
  ['wrong_format', 'Wrong format'],
  ['unsupported_claim', 'Unsupported claim'],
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
  $('#failure-count').textContent = `${visible.length} of ${state.answers.length} answers shown`;
  const selectedCount = state.answers.filter((answer) => reviewFor(answer).selected).length;
  $('#selected-failure-count').textContent = `${selectedCount} ${selectedCount === 1 ? 'answer' : 'answers'} selected`;
  $('#save-failure-dataset').disabled = selectedCount === 0;
  if (!visible.length) {
    host.innerHTML = '<div class="empty-inline">No saved answers match these filters.</div>';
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
        <label class="failure-select"><input type="checkbox" data-field="selected" ${review.selected ? 'checked' : ''}><span>Select for dataset</span></label>
        <div class="failure-answer-title"><strong>${escapeHTML(sourceCase.name || answer.caseId)}</strong><span>Case <a href="${sourceUrl}" target="_blank" rel="noopener">${escapeHTML(answer.caseId)}</a> · ${escapeHTML(answer.variantName)}</span></div>
        <div class="failure-answer-score"><span class="status-pill ${passed ? 'pass' : 'fail'}">${passed ? 'PASS' : answer.row.error ? 'ERROR' : 'FAIL'}</span><strong>${(score * 100).toFixed(0)}%</strong></div>
      </div>
      ${answer.row.error ? `<p class="failure-provider-error">${escapeHTML(answer.row.error)}</p>` : ''}
      <div class="failure-answer-details">
        <div class="failure-observed"><strong>Observed answer</strong><pre>${escapeHTML(answer.row.response || '')}</pre></div>
        <div class="failure-input"><strong>Original input</strong><pre>${escapeHTML(answerInputText(answer))}</pre></div>
      </div>
      <div class="failure-review-fields">
        <fieldset><legend>Why did it fail?</legend><div class="failure-categories">${categoryChoices}</div></fieldset>
        <label>Correct reference answer<textarea data-field="expected" rows="4" spellcheck="false">${escapeHTML(review.expected)}</textarea></label>
        <label>Reviewer notes<textarea data-field="notes" rows="2" placeholder="What needs to change?">${escapeHTML(review.notes)}</textarea></label>
      </div>
      <div class="failure-checks">${checks.length ? checks.map((check) => `<span class="${check.passed ? 'check-pass' : 'check-fail'}">${check.passed ? '✓' : '×'} ${escapeHTML(check.detail || check.type)}</span>`).join('') : '<span class="check-fail">No score checks were recorded</span>'}</div>
    </article>`;
  }).join('');
}

function renderModelFilter() {
  const models = [...new Set(state.answers.map((answer) => answer.model).filter(Boolean))];
  const select = $('#filter-model');
  const previous = select.value;
  select.innerHTML = `<option value="">All models</option>${models.map((model) => `<option value="${escapeHTML(model)}">${escapeHTML(model)}</option>`).join('')}`;
  if (models.includes(previous)) select.value = previous;
}

function renderCategoryFilter() {
  const select = $('#filter-category');
  const previous = select.value;
  const assigned = [...new Set(state.answers.flatMap((answer) => reviewFor(answer).categories))];
  select.innerHTML = `<option value="">All categories</option><option value="__unassigned">Unassigned</option>${assigned.map((category) => `<option value="${escapeHTML(category)}">${escapeHTML(labelForCategory(category))}</option>`).join('')}`;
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
  $('#failure-run-meta').textContent = `${evaluation.model || 'Configured model'} · ${evaluation.provider || 'provider'} · ${evaluation.case_count || answers.length} ${evaluation.case_count === 1 ? 'case' : 'cases'} · ${evaluation.variants?.length || 0} prompt variants`;
  renderModelFilter();
  renderCategoryFilter();
  renderAnswers();
}

async function openRun(evaluationId) {
  if (!evaluationId) return;
  setError();
  $('#failure-answer-list').innerHTML = '<div class="loading-line">Loading saved answers…</div>';
  try {
    const evaluation = await api(`/api/evaluations/${encodeURIComponent(evaluationId)}`);
    state.evaluation = evaluation;
    collectAnswers(evaluation);
  } catch (error) {
    $('#failure-answer-list').innerHTML = '<div class="empty-inline">Could not load this saved run.</div>';
    setError(`Could not open saved run: ${error.message}`);
  }
}

async function loadDatasets() {
  try {
    state.datasets = await api('/api/failure-workbench/datasets');
    renderDatasets();
  } catch (error) {
    $('#saved-dataset-list').innerHTML = `<p class="empty-inline">Could not load datasets: ${escapeHTML(error.message)}</p>`;
  }
}

function renderDatasets() {
  const host = $('#saved-dataset-list');
  host.innerHTML = state.datasets.length ? state.datasets.map((dataset) => `
    <article class="saved-dataset-row">
      <div><strong>${escapeHTML(dataset.name)}</strong><span>${dataset.case_count} ${dataset.case_count === 1 ? 'case' : 'cases'}</span></div>
      <div class="saved-dataset-actions"><a class="secondary-button" href="/api/failure-workbench/datasets/${encodeURIComponent(dataset.id)}.jsonl" download>Export JSONL</a><a class="primary-button" href="/?dataset=${encodeURIComponent(dataset.id)}">Evaluate dataset</a></div>
    </article>`).join('') : '<div class="empty-inline">No repair datasets yet.</div>';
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
  if (!state.evaluation) return setError('Open a saved evaluation first.');
  if (!name) return setError('Give the repair dataset a name.');
  if (!reviews.length) return setError('Select at least one answer.');
  if (reviews.some((review) => !review.expected.trim())) return setError('Write a reference answer for every selected case.');
  if (reviews.some((review) => !review.categories.length)) return setError('Choose at least one failure category for every selected case.');
  const button = $('#save-failure-dataset');
  button.disabled = true;
  button.textContent = 'Saving…';
  try {
    const dataset = await api('/api/failure-workbench/datasets', {
      method: 'POST',
      body: JSON.stringify({ evaluation_id: state.evaluation.id, name, reviews }),
    });
    const saved = $('#saved-dataset-result');
    saved.hidden = false;
    saved.innerHTML = `<strong>${escapeHTML(dataset.name)}</strong> saved with ${dataset.case_count} cases. <a href="/api/failure-workbench/datasets/${encodeURIComponent(dataset.id)}.jsonl" download>Export JSONL</a> <a href="/?dataset=${encodeURIComponent(dataset.id)}">Evaluate this dataset</a>`;
    await loadDatasets();
  } catch (error) {
    setError(`Could not save repair dataset: ${error.message}`);
  } finally {
    button.disabled = state.answers.filter((answer) => reviewFor(answer).selected).length === 0;
    button.textContent = 'Save repair dataset';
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
  $('#selected-failure-count').textContent = `${selectedCount} ${selectedCount === 1 ? 'answer' : 'answers'} selected`;
  $('#save-failure-dataset').disabled = selectedCount === 0;
}

function handleAnswerEdit(event) {
  const card = event.target.closest('.failure-answer');
  if (card) updateReviewsFromCard(card, event);
}

async function load() {
  try {
    const [config, evaluations] = await Promise.all([api('/api/config'), api('/api/evaluations')]);
    $('#provider-label').textContent = [config.provider, config.model].filter(Boolean).join(' · ') || 'Runner connected';
    state.evaluations = Array.isArray(evaluations) ? evaluations : [];
    const select = $('#failure-run');
    select.innerHTML = `<option value="">Choose a saved run…</option>${state.evaluations.map((evaluation) => {
      const date = evaluation.created_at ? new Date(evaluation.created_at).toLocaleString() : 'saved run';
      return `<option value="${escapeHTML(evaluation.id)}">${escapeHTML(date)} · ${evaluation.case_count || 0} cases</option>`;
    }).join('')}`;
    const requestedId = new URLSearchParams(location.search).get('evaluation');
    if (requestedId && state.evaluations.some((evaluation) => evaluation.id === requestedId)) {
      select.value = requestedId;
      await openRun(requestedId);
    }
  } catch (error) {
    setError(`Could not connect to the runner: ${error.message}`);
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
