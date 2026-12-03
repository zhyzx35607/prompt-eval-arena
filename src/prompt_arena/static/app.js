const $ = (selector) => document.querySelector(selector);
const state = { config: {}, cases: [], templates: [], evaluations: [], selected: new Set(), variants: [], result: null };
const draftKey = 'prompt-arena-variants-v1';
const starterPrompt = 'Extract the requested fields from this record. Return only valid JSON.\n\nRecord:\n{{input.text}}';

function escapeHTML(value) {
  return String(value ?? '').replace(/[&<>"']/g, (character) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[character]);
}

function caseLabel(item) {
  return item.name || item.title || item.id || 'Case';
}

function casePreview(item) {
  const text = typeof item.input === 'string' ? item.input : JSON.stringify(item.input ?? {});
  return text.replace(/\s+/g, ' ').slice(0, 76);
}

async function api(path, options = {}) {
  const response = await fetch(path, { headers: { 'Content-Type': 'application/json', ...(options.headers || {}) }, ...options });
  if (!response.ok) {
    let message = `${response.status} ${response.statusText}`;
    try {
      const body = await response.json();
      message = body.detail || body.error || message;
    } catch (_) { /* Use the HTTP status when the error body is not JSON. */ }
    throw new Error(message);
  }
  return response.json();
}

function loadDraft() {
  try {
    const parsed = JSON.parse(localStorage.getItem(draftKey) || 'null');
    if (Array.isArray(parsed) && parsed.length >= 2) return parsed;
  } catch (_) { /* Start from the configured templates. */ }
  const templates = state.templates;
  return [0, 1].map((index) => {
    const source = templates[index] || templates[0];
    return { name: index === 0 ? 'Baseline' : 'Variant B', template: source?.template || starterPrompt, templateName: source?.name || '' };
  });
}

function saveDraft() {
  state.variants = [...document.querySelectorAll('.variant-card')].map((card) => ({
    name: card.querySelector('.variant-name').value.trim(),
    template: card.querySelector('.variant-prompt').value,
    templateName: card.querySelector('.template-select').value,
  }));
  localStorage.setItem(draftKey, JSON.stringify(state.variants));
}

function renderCases() {
  const list = $('#case-list');
  if (!state.cases.length) {
    list.innerHTML = '<div class="empty-inline">No cases were found in the configured JSONL file.</div>';
    $('#case-count').textContent = '0';
    $('#case-selection-hint').textContent = 'Add cases to the configured JSONL file and restart the runner.';
    return;
  }
  list.innerHTML = state.cases.map((item, index) => `
    <label class="case-option">
      <input type="checkbox" value="${escapeHTML(item.id)}" ${state.selected.has(item.id) ? 'checked' : ''}>
      <span><strong>${escapeHTML(caseLabel(item))}</strong><small>${escapeHTML(casePreview(item))}</small></span>
    </label>`).join('');
  list.querySelectorAll('input').forEach((input) => input.addEventListener('change', () => {
    if (input.checked) state.selected.add(input.value); else state.selected.delete(input.value);
    updateCaseSelection();
  }));
  $('#case-count').textContent = String(state.cases.length);
  updateCaseSelection();
}

function renderSavedEvaluations() {
  const host = $('#saved-runs');
  const select = $('#saved-evaluation');
  if (!state.evaluations.length) {
    host.hidden = true;
    return;
  }
  host.hidden = false;
  select.innerHTML = `<option value="">Choose a saved run…</option>${[...state.evaluations].sort((a, b) => b.created_at.localeCompare(a.created_at)).map((item) => {
    const date = item.created_at ? new Date(item.created_at).toLocaleString() : 'saved run';
    return `<option value="${escapeHTML(item.id)}">${escapeHTML(date)} · ${item.case_count} ${item.case_count === 1 ? 'case' : 'cases'}</option>`;
  }).join('')}`;
}

async function openEvaluation(evaluationId) {
  if (!evaluationId) return;
  $('#setup-error').hidden = true;
  try {
    const result = await api(`/api/evaluations/${encodeURIComponent(evaluationId)}`);
    renderResult(result);
    $('#results-section').scrollIntoView({ behavior: 'smooth', block: 'start' });
  } catch (error) {
    showError(`Could not open the saved evaluation: ${error.message}`);
  }
}

function updateCaseSelection() {
  const selected = state.selected.size;
  $('#case-selection-hint').textContent = `${selected} of ${state.cases.length} ${selected === 1 ? 'case' : 'cases'} selected`;
  $('#toggle-cases').textContent = selected === state.cases.length ? 'Clear all' : 'Select all';
}

function renderVariants(variants = state.variants) {
  const host = $('#variants');
  host.innerHTML = variants.map((variant, index) => {
    const choices = ['<option value="">Custom prompt</option>', ...state.templates.map((item) => `<option value="${escapeHTML(item.name)}" ${variant.templateName === item.name ? 'selected' : ''}>${escapeHTML(item.name)}</option>`)].join('');
    return `<article class="variant-card">
      <div class="variant-top"><span class="variant-index">${String(index + 1).padStart(2, '0')}</span><input class="variant-name" aria-label="Variant ${index + 1} name" maxlength="80" value="${escapeHTML(variant.name || `Variant ${index + 1}`)}"><button class="remove-variant" type="button" aria-label="Remove variant" title="Remove variant">×</button></div>
      <label class="template-label">Reusable template <select class="template-select" aria-label="Choose reusable template">${choices}</select></label>
      <textarea class="variant-prompt" aria-label="Prompt template" spellcheck="false">${escapeHTML(variant.template || '')}</textarea>
      <p class="prompt-hint">Use <code>{{input.text}}</code> to insert a case value.</p>
    </article>`;
  }).join('');
  host.querySelectorAll('.variant-card').forEach((card) => {
    card.querySelector('.remove-variant').addEventListener('click', () => {
      if (host.querySelectorAll('.variant-card').length <= 2) return;
      card.remove();
      renumberVariants();
      saveDraft();
    });
    card.querySelector('.template-select').addEventListener('change', (event) => {
      const selected = state.templates.find((item) => item.name === event.target.value);
      if (selected) card.querySelector('.variant-prompt').value = selected.template;
      saveDraft();
    });
    card.querySelectorAll('input,textarea').forEach((field) => field.addEventListener('input', saveDraft));
  });
  renumberVariants();
}

function renumberVariants() {
  document.querySelectorAll('.variant-card').forEach((card, index) => {
    card.querySelector('.variant-index').textContent = String(index + 1).padStart(2, '0');
    card.querySelector('.variant-name').setAttribute('aria-label', `Variant ${index + 1} name`);
  });
}

function displayLatency(value) {
  if (value === null || value === undefined) return '—';
  const milliseconds = Number(value || 0);
  return milliseconds >= 1000 ? `${(milliseconds / 1000).toFixed(2)} s` : `${Math.round(milliseconds)} ms`;
}

function displayRate(value) {
  const rate = Number(value || 0);
  return `${Math.round((rate <= 1 ? rate : rate / 100) * 100)}%`;
}

function renderLeaderboard(result) {
  const leaderboard = [...(result.leaderboard || [])].sort((a, b) => {
    const passA = Number(a.pass_rate ?? (a.case_count ? a.passed_cases / a.case_count : 0));
    const passB = Number(b.pass_rate ?? (b.case_count ? b.passed_cases / b.case_count : 0));
    const latencyA = a.avg_latency_ms == null ? Infinity : Number(a.avg_latency_ms);
    const latencyB = b.avg_latency_ms == null ? Infinity : Number(b.avg_latency_ms);
    return passB - passA || latencyA - latencyB;
  });
  $('#leaderboard').innerHTML = `<div class="leaderboard-head"><span>Prompt</span><span>Pass rate</span><span class="latency">Avg. time</span></div>${leaderboard.map((item, index) => {
    const rate = Number(item.pass_rate ?? (item.case_count ? item.passed_cases / item.case_count : 0));
    const percent = rate <= 1 ? rate * 100 : rate;
    return `<div class="leader-row ${index === 0 ? 'winner' : ''}"><div class="leader-name"><span class="rank">${index === 0 ? '★' : index + 1}</span><strong title="${escapeHTML(item.name)}">${escapeHTML(item.name)}</strong></div><div class="score-wrap"><div class="score-track"><div class="score-fill" style="width:${Math.max(0, Math.min(100, percent))}%"></div></div><span class="score">${displayRate(rate)}</span></div><span class="latency">${displayLatency(item.avg_latency_ms)}</span></div>`;
  }).join('')}`;
}

function rowPassed(row) {
  if (typeof row.passed === 'boolean') return row.passed;
  return Array.isArray(row.checks) && row.checks.length > 0 && row.checks.every((check) => check.passed);
}

function findCase(caseId) {
  return state.cases.find((item) => item.id === caseId);
}

function renderAnswers() {
  const result = state.result;
  if (!result) return;
  if (!$('#inspect-case').value) {
    $('#inspect-context').innerHTML = '';
    $('#answer-grid').innerHTML = '<p class="empty-inline">All variants passed every case.</p>';
    return;
  }
  const rowsByVariant = (result.variants || []).map((variant) => ({ variant, row: (variant.rows || []).find((item) => item.case_id === $('#inspect-case').value) }));
  const caseData = findCase($('#inspect-case').value);
  const caseRow = rowsByVariant.find(({ row }) => row)?.row;
  const caseInput = caseRow?.input ?? caseData?.input;
  const expected = caseRow?.expected ?? caseData?.expected;
  $('#inspect-context').innerHTML = (caseInput !== undefined || expected !== undefined) ? `
    <details class="case-context">
      <summary>Show full case input and expected output</summary>
      <div class="context-grid">
        ${caseInput !== undefined ? `<div><strong>Input</strong><pre>${escapeHTML(JSON.stringify(caseInput, null, 2))}</pre></div>` : ''}
        ${expected !== undefined ? `<div><strong>Expected</strong><pre>${escapeHTML(JSON.stringify(expected, null, 2))}</pre></div>` : ''}
      </div>
    </details>` : '';
  $('#answer-grid').innerHTML = rowsByVariant.map(({ variant, row }) => {
    if (!row) return `<article class="answer-card"><div class="answer-head"><strong>${escapeHTML(variant.name)}</strong></div><p class="empty-inline">No result for this case.</p></article>`;
    const passed = rowPassed(row);
    const checks = (row.checks || []).map((check) => `<div class="check-line ${check.passed ? 'pass' : 'fail'}"><span class="check-mark">${check.passed ? '✓' : '×'}</span><span>${escapeHTML(check.type || 'check')}${check.detail ? `<span class="check-detail"> — ${escapeHTML(check.detail)}</span>` : ''}</span></div>`).join('');
    return `<article class="answer-card ${passed ? 'pass' : 'fail'}">
      <div class="answer-head"><strong title="${escapeHTML(variant.name)}">${escapeHTML(variant.name)}</strong><span class="status-pill ${passed ? 'pass' : 'fail'}">${passed ? '✓ PASS' : '× FAIL'}</span></div>
      <div class="answer-meta"><span>MODEL RESPONSE</span><span>${displayLatency(row.latency_ms)}</span></div>
      <pre class="response">${escapeHTML(row.response || row.error || '(empty response)')}</pre>
      <div class="checks">${checks}</div>
      ${row.prompt !== undefined ? `<details class="case-context"><summary>Rendered prompt</summary><pre class="response">${escapeHTML(row.prompt)}</pre></details>` : ''}
    </article>`;
  }).join('');
}

function renderInspectCases() {
  const result = state.result;
  if (!result) return;
  const selected = $('#inspect-case').value;
  const caseIds = [];
  for (const variant of result.variants || []) {
    for (const row of variant.rows || []) if (!caseIds.includes(row.case_id)) caseIds.push(row.case_id);
  }
  const options = caseIds.map((id) => {
    const rows = (result.variants || []).map((variant) => (variant.rows || []).find((row) => row.case_id === id));
    const passed = rows.every((row) => row && rowPassed(row));
    return { id, item: findCase(id), passed };
  }).filter(({ passed }) => !$('#inspect-failures').checked || !passed);
  $('#inspect-case').innerHTML = options.map(({ id, item, passed }) => `<option value="${escapeHTML(id)}">${passed ? '✓' : '×'} ${escapeHTML(item ? caseLabel(item) : id)}</option>`).join('');
  if (options.some(({ id }) => id === selected)) $('#inspect-case').value = selected;
  $('#inspect-case').disabled = options.length === 0;
  renderAnswers();
}

function renderResult(result) {
  state.result = result;
  if (!state.evaluations.some((item) => item.id === result.id)) {
    state.evaluations.unshift({ id: result.id, created_at: result.created_at, case_count: result.case_count });
    renderSavedEvaluations();
  }
  $('#saved-evaluation').value = result.id;
  const caseCount = Number(result.case_count || 0);
  const date = result.created_at ? new Date(result.created_at).toLocaleString() : 'just now';
  $('#run-meta').textContent = `${result.model || state.config.model || 'Configured model'} · ${caseCount} ${caseCount === 1 ? 'case' : 'cases'} · ${date}`;
  $('#export-link').href = `/api/evaluations/${encodeURIComponent(result.id)}/report.html`;
  renderLeaderboard(result);
  renderInspectCases();
  history.replaceState({}, '', `${location.pathname}${location.search}#evaluation=${encodeURIComponent(result.id)}`);
  $('#results-section').hidden = false;
  $('#empty-results').hidden = true;
}

function showError(message) {
  const banner = $('#setup-error');
  banner.textContent = message;
  banner.hidden = false;
}

async function load() {
  try {
    const [config, cases, templates, evaluations] = await Promise.all([api('/api/config'), api('/api/cases'), api('/api/templates'), api('/api/evaluations')]);
    state.config = config;
    state.cases = Array.isArray(cases) ? cases : cases.cases || [];
    state.templates = Array.isArray(templates) ? templates : templates.templates || [];
    state.evaluations = Array.isArray(evaluations) ? evaluations : [];
    state.selected = new Set(state.cases.map((item) => item.id));
    const providerName = [config.provider, config.model].filter(Boolean).join(' · ');
    $('#provider-label').textContent = providerName || 'Runner connected';
    $('#config-summary').innerHTML = `<span class="config-badge">${escapeHTML(config.provider || 'provider')} / ${escapeHTML(config.model || 'model')}</span>`;
    renderCases();
    renderSavedEvaluations();
    state.variants = loadDraft();
    renderVariants();
    const savedId = new URLSearchParams(location.hash.replace(/^#/, '')).get('evaluation');
    if (savedId) await openEvaluation(savedId);
  } catch (error) {
    $('#provider-label').textContent = 'Runner unavailable';
    $('#config-summary').textContent = 'Could not load runner configuration';
    $('#case-list').innerHTML = `<div class="empty-inline">${escapeHTML(error.message)}</div>`;
    showError(`Could not connect to the runner: ${error.message}`);
    $('#run-button').disabled = true;
  }
}

$('#load-evaluation').addEventListener('click', () => openEvaluation($('#saved-evaluation').value));
$('#inspect-failures').addEventListener('change', renderInspectCases);
$('#inspect-case').addEventListener('change', renderAnswers);

$('#toggle-cases').addEventListener('click', () => {
  if (state.selected.size === state.cases.length) state.selected.clear();
  else state.cases.forEach((item) => state.selected.add(item.id));
  renderCases();
});

$('#add-variant').addEventListener('click', () => {
  saveDraft();
  const next = document.querySelectorAll('.variant-card').length + 1;
  state.variants.push({ name: `Variant ${String.fromCharCode(64 + next)}`, template: starterPrompt, templateName: '' });
  renderVariants();
  saveDraft();
});

$('#run-button').addEventListener('click', async () => {
  $('#setup-error').hidden = true;
  const cards = [...document.querySelectorAll('.variant-card')];
  const variants = cards.map((card) => ({ name: card.querySelector('.variant-name').value.trim(), template: card.querySelector('.variant-prompt').value.trim() }));
  if (state.selected.size === 0) return showError('Select at least one case before running the shootout.');
  if (variants.length < 2) return showError('Add at least two prompt variants to compare.');
  if (variants.some((item) => !item.name || !item.template)) return showError('Every variant needs a name and prompt template.');
  saveDraft();
  $('#run-button').disabled = true;
  $('#progress-wrap').hidden = false;
  $('#progress-label').textContent = `Running ${variants.length} prompts across ${state.selected.size} cases. Waiting for real model responses…`;
  try {
    const result = await api('/api/evaluations', { method: 'POST', body: JSON.stringify({ variants, case_ids: [...state.selected] }) });
    renderResult(result);
    $('#results-section').scrollIntoView({ behavior: 'smooth', block: 'start' });
  } catch (error) {
    showError(`The evaluation did not complete: ${error.message}`);
  } finally {
    $('#run-button').disabled = false;
    $('#progress-wrap').hidden = true;
  }
});

load();
