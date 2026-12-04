const $ = (selector) => document.querySelector(selector);
const state = { config: {}, cases: [], templates: [], evaluations: [], scenarios: [], conversations: [], selected: new Set(), tagFilter: new Set(), variants: [], result: null, conversationResult: null, conversationVariants: [], editingCase: null, editorIsNew: false };
const draftKey = 'prompt-arena-variants-v1';
const conversationDraftKey = 'prompt-arena-conversation-variants-v1';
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

function matchesTagFilter(item) {
  if (!state.tagFilter.size) return true;
  const tags = new Set(Array.isArray(item.tags) ? item.tags : []);
  return [...state.tagFilter].some((tag) => tags.has(tag));
}

function renderTagFilter() {
  const tags = [...new Set(state.cases.flatMap((item) => Array.isArray(item.tags) ? item.tags : []))].sort((a, b) => a.localeCompare(b));
  const available = new Set(tags);
  state.tagFilter = new Set([...state.tagFilter].filter((tag) => available.has(tag)));
  const host = $('#tag-filter');
  if (!tags.length) {
    state.tagFilter.clear();
    host.innerHTML = '<span class="no-tags">No tags yet</span>';
    return;
  }
  host.innerHTML = tags.map((tag) => `<label class="tag-filter-option"><input type="checkbox" value="${escapeHTML(tag)}" ${state.tagFilter.has(tag) ? 'checked' : ''}><span>${escapeHTML(tag)}</span></label>`).join('');
  host.querySelectorAll('input').forEach((input) => input.addEventListener('change', () => {
    if (input.checked) state.tagFilter.add(input.value); else state.tagFilter.delete(input.value);
    renderCases();
  }));
}

function renderCases() {
  const list = $('#case-list');
  if (!state.cases.length) {
    list.innerHTML = '<div class="empty-inline">No cases were found in the configured JSONL file.</div>';
    $('#case-count').textContent = '0';
    $('#case-selection-hint').textContent = 'Save a response as a case to start building this dataset.';
    renderTagFilter();
    return;
  }
  const visible = state.cases.filter((item) => matchesTagFilter(item));
  if (!visible.length) {
    list.innerHTML = '<div class="empty-inline">No cases match the selected tags.</div>';
    renderTagFilter();
    updateCaseSelection();
    return;
  }
  list.innerHTML = visible.map((item) => `
    <div class="case-option">
      <input id="case-${escapeHTML(item.id)}" type="checkbox" value="${escapeHTML(item.id)}" ${state.selected.has(item.id) ? 'checked' : ''}>
      <label for="case-${escapeHTML(item.id)}" class="case-option-copy"><strong>${escapeHTML(caseLabel(item))}</strong><small>${escapeHTML(casePreview(item))}</small>${item.tags?.length ? `<span class="case-tags">${item.tags.map((tag) => `<span class="tag-chip">${escapeHTML(tag)}</span>`).join('')}</span>` : ''}</label>
      <button class="edit-case text-button" type="button" data-case-id="${escapeHTML(item.id)}">Edit</button>
    </div>`).join('');
  list.querySelectorAll('input[type="checkbox"]').forEach((input) => input.addEventListener('change', () => {
    if (input.checked) state.selected.add(input.value); else state.selected.delete(input.value);
    updateCaseSelection();
  }));
  list.querySelectorAll('.edit-case').forEach((button) => button.addEventListener('click', () => {
    const item = state.cases.find((candidate) => candidate.id === button.dataset.caseId);
    if (item) openCaseEditor(item, false);
  }));
  $('#case-count').textContent = String(state.cases.length);
  renderTagFilter();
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

function renderConversationSavedRuns() {
  const host = $('#conversation-saved-runs');
  const select = $('#saved-conversation');
  if (!state.conversations.length) {
    host.hidden = true;
    return;
  }
  host.hidden = false;
  select.innerHTML = `<option value="">Choose a saved conversation…</option>${[...state.conversations].sort((a, b) => (b.created_at || '').localeCompare(a.created_at || '')).map((item) => {
    const date = item.created_at ? new Date(item.created_at).toLocaleString() : 'saved run';
    const title = item.scenario?.title || item.scenario_title || item.title || 'Conversation';
    const count = item.variant_count || item.variants?.length || item.variant_names?.length || 0;
    return `<option value="${escapeHTML(item.id)}">${escapeHTML(date)} · ${escapeHTML(title)} · ${count} ${count === 1 ? 'variant' : 'variants'}</option>`;
  }).join('')}`;
}

function scenarioById(id) {
  return state.scenarios.find((item) => item.id === id);
}

function conversationDraft(scenario) {
  try {
    const parsed = JSON.parse(localStorage.getItem(`${conversationDraftKey}:${scenario.id}`) || 'null');
    if (Array.isArray(parsed) && parsed.length >= 2) return parsed;
  } catch (_) { /* Use the scenario's starter prompt. */ }
  const prompt = scenario.system_prompt || '';
  return [
    { name: 'Baseline', model: state.config.model || '', system_prompt: prompt },
    { name: 'Variant B', model: state.config.model || '', system_prompt: prompt },
  ];
}

function saveConversationDraft() {
  const scenario = scenarioById($('#scenario-select').value);
  if (!scenario) return;
  state.conversationVariants = [...document.querySelectorAll('.conversation-variant-card')].map((card) => ({
    name: card.querySelector('.conversation-variant-name').value.trim(),
    model: card.querySelector('.conversation-variant-model').value.trim(),
    system_prompt: card.querySelector('.conversation-system-prompt').value,
  }));
  localStorage.setItem(`${conversationDraftKey}:${scenario.id}`, JSON.stringify(state.conversationVariants));
}

function renderConversationVariants(variants = state.conversationVariants) {
  const host = $('#conversation-variants');
  host.innerHTML = variants.map((variant, index) => `
    <article class="conversation-variant-card" data-testid="conversation-variant">
      <div class="variant-top"><span class="variant-index">${String(index + 1).padStart(2, '0')}</span><input class="conversation-variant-name" data-testid="conversation-variant-name" aria-label="Conversation variant ${index + 1} name" maxlength="80" value="${escapeHTML(variant.name || `Variant ${index + 1}`)}"><button class="remove-variant" type="button" aria-label="Remove variant" title="Remove variant">×</button></div>
      <label class="conversation-model-label">Model <input class="conversation-variant-model" data-testid="conversation-variant-model" aria-label="Model for variant ${index + 1}" value="${escapeHTML(variant.model || state.config.model || '')}" placeholder="Use configured model"></label>
      <label class="conversation-label" for="conversation-prompt-${index}">System prompt</label>
      <textarea id="conversation-prompt-${index}" class="conversation-system-prompt" data-testid="conversation-variant-prompt" aria-label="System prompt for variant ${index + 1}" spellcheck="false">${escapeHTML(variant.system_prompt || '')}</textarea>
    </article>`).join('');
  host.querySelectorAll('.conversation-variant-card').forEach((card) => {
    card.querySelector('.remove-variant').addEventListener('click', () => {
      if (host.querySelectorAll('.conversation-variant-card').length <= 2) return;
      card.remove();
      renumberConversationVariants();
      saveConversationDraft();
    });
    card.querySelectorAll('input,textarea').forEach((field) => field.addEventListener('input', saveConversationDraft));
  });
}

function renumberConversationVariants() {
  document.querySelectorAll('.conversation-variant-card').forEach((card, index) => {
    card.querySelector('.variant-index').textContent = String(index + 1).padStart(2, '0');
    card.querySelector('.conversation-variant-name').setAttribute('aria-label', `Conversation variant ${index + 1} name`);
  });
}

function renderScenarioPreview(scenario) {
  const host = $('#scenario-preview');
  if (!scenario) {
    host.innerHTML = '<p class="empty-inline">No conversation scenarios are available.</p>';
    return;
  }
  const turns = Array.isArray(scenario.turns) ? scenario.turns : [];
  host.innerHTML = `<div class="scenario-title"><strong>${escapeHTML(scenario.title || scenario.id)}</strong><span>${turns.length} ${turns.length === 1 ? 'turn' : 'turns'}</span></div>
    <div class="scenario-turns">${turns.map((turn, index) => `<article class="scenario-turn"><span class="turn-index">${String(index + 1).padStart(2, '0')}</span><div><strong>User</strong><p>${escapeHTML(turn.user)}</p><small>${(turn.checks || []).length} scoring ${(turn.checks || []).length === 1 ? 'check' : 'checks'}</small></div></article>`).join('')}</div>`;
}

function renderConversationScenarios() {
  const select = $('#scenario-select');
  const previous = select.value;
  select.innerHTML = state.scenarios.map((scenario) => `<option value="${escapeHTML(scenario.id)}">${escapeHTML(scenario.title || scenario.id)}</option>`).join('');
  if (state.scenarios.some((item) => item.id === previous)) select.value = previous;
  select.disabled = state.scenarios.length === 0;
  $('#run-conversation').disabled = state.scenarios.length === 0;
  const scenario = scenarioById(select.value) || state.scenarios[0];
  if (scenario) {
    select.value = scenario.id;
    renderScenarioPreview(scenario);
    state.conversationVariants = conversationDraft(scenario);
    renderConversationVariants();
  } else {
    renderScenarioPreview(null);
    state.conversationVariants = [];
    renderConversationVariants([]);
  }
}

function switchEvaluationMode(mode) {
  const conversational = mode === 'conversation';
  $('#single-turn-workbench').hidden = conversational;
  $('#conversation-workbench').hidden = !conversational;
  $('#shootout-mode').classList.toggle('active', !conversational);
  $('#conversation-mode').classList.toggle('active', conversational);
  $('#shootout-mode').setAttribute('aria-selected', String(!conversational));
  $('#conversation-mode').setAttribute('aria-selected', String(conversational));
}

async function openEvaluation(evaluationId, caseId = '') {
  if (!evaluationId) return;
  $('#setup-error').hidden = true;
  try {
    const result = await api(`/api/evaluations/${encodeURIComponent(evaluationId)}`);
    renderResult(result);
    if (caseId && [...$('#inspect-case').options].some((option) => option.value === caseId)) {
      $('#inspect-case').value = caseId;
      renderAnswers();
    }
    $('#results-section').scrollIntoView({ behavior: 'smooth', block: 'start' });
  } catch (error) {
    showError(`Could not open the saved evaluation: ${error.message}`);
  }
}

function updateCaseSelection() {
  const visible = state.cases.filter((item) => matchesTagFilter(item));
  const selected = visible.filter((item) => state.selected.has(item.id)).length;
  const tagCount = state.tagFilter.size ? ` matching ${[...state.tagFilter].join(', ')} · ` : ' · ';
  $('#case-selection-hint').textContent = `${selected} selected${tagCount}${visible.length} shown of ${state.cases.length}`;
  $('#toggle-cases').textContent = visible.length && selected === visible.length ? 'Clear shown' : 'Select shown';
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

function turnTokenSummary(turn) {
  const usage = turn.token_usage || turn;
  const prompt = usage.prompt_tokens;
  const completion = usage.completion_tokens;
  const total = usage.total_tokens ?? ((prompt != null && completion != null) ? Number(prompt) + Number(completion) : null);
  if (total == null && prompt == null && completion == null) return 'Tokens not reported';
  const parts = [];
  if (prompt != null) parts.push(`${prompt} in`);
  if (completion != null) parts.push(`${completion} out`);
  if (total != null) parts.push(`${total} total`);
  return `${parts.join(' · ')} tokens`;
}

function renderConversationResult(result) {
  state.conversationResult = result;
  if (!state.conversations.some((item) => item.id === result.id)) {
    state.conversations.unshift({ id: result.id, created_at: result.created_at, scenario: result.scenario, variant_count: result.variants?.length || 0 });
  }
  renderConversationSavedRuns();
  $('#saved-conversation').value = result.id;
  const scenario = result.scenario || {};
  const date = result.created_at ? new Date(result.created_at).toLocaleString() : 'just now';
  $('#conversation-result-title').textContent = scenario.title ? `${scenario.title} transcripts` : 'Transcript comparison';
  $('#conversation-run-meta').textContent = `${result.model || state.config.model || 'Configured model'} · ${result.variants?.length || 0} variants · ${date}`;
  $('#conversation-export-link').href = `/api/conversations/${encodeURIComponent(result.id)}/report.html`;
  const variants = result.variants || [];
  const summaries = variants.map((variant) => {
    const rate = Number(variant.pass_rate ?? (variant.turn_count ? variant.passed_turns / variant.turn_count : 0));
    const turns = variant.turns || [];
    const totalTokens = turns.reduce((total, turn) => total + Number((turn.token_usage || turn).total_tokens || 0), 0);
    const measuredTokens = turns.some((turn) => (turn.token_usage || turn).total_tokens != null);
    const latency = turns.reduce((total, turn) => total + Number(turn.latency_ms || 0), 0);
    return { ...variant, rate, totalTokens, measuredTokens, latency };
  }).sort((a, b) => b.rate - a.rate || a.latency - b.latency);
  $('#conversation-leaderboard').innerHTML = `<div class="conversation-leaderboard-heading"><div><strong>Scenario score</strong><span>Pass rate across all scored turns</span></div><strong>Tokens and time</strong></div>${summaries.map((variant, index) => {
    const passed = Number(variant.passed_turns || 0);
    const count = Number(variant.turn_count || (variant.turns || []).length);
    const percent = Math.max(0, Math.min(100, variant.rate <= 1 ? variant.rate * 100 : variant.rate));
    return `<div class="conversation-score-row"><div class="conversation-score-name"><span class="rank">${index === 0 ? '★' : index + 1}</span><strong>${escapeHTML(variant.name)}</strong><span class="status-pill ${percent === 100 ? 'pass' : 'fail'}">${passed}/${count} turns · ${displayRate(variant.rate)}</span></div><div class="conversation-score-meta"><span>${variant.measuredTokens ? `${variant.totalTokens} tokens` : 'Token usage unavailable'}</span><span>${displayLatency(variant.latency_ms ?? variant.avg_latency_ms ?? variant.latency)}</span></div><div class="score-track"><div class="score-fill" style="width:${percent}%"></div></div></div>`;
  }).join('')}`;
  $('#transcript-grid').innerHTML = variants.map((variant) => {
    const turns = variant.turns || [];
    const count = Number(variant.turn_count || turns.length);
    const passed = Number(variant.passed_turns || turns.filter((turn) => turn.passed).length);
    const pass = count > 0 && passed === count;
    return `<article class="transcript-card ${pass ? 'pass' : 'fail'}" data-testid="transcript-card">
      <header class="transcript-head"><div><strong>${escapeHTML(variant.name)}</strong><span>${escapeHTML(variant.model || result.model || state.config.model || '')}</span></div><span class="status-pill ${pass ? 'pass' : 'fail'}">${passed}/${count} turns passed</span></header>
      <div class="transcript-turns">${turns.map((turn, index) => {
        const turnPass = Boolean(turn.passed);
        const checks = (turn.checks || []).map((check) => `<div class="check-line ${check.passed ? 'pass' : 'fail'}"><span class="check-mark">${check.passed ? '✓' : '×'}</span><span>${escapeHTML(check.type || 'check')}${check.detail ? `<span class="check-detail"> — ${escapeHTML(check.detail)}</span>` : ''}</span></div>`).join('');
        const response = turn.response || turn.error || '(empty response)';
        return `<section class="transcript-turn ${turnPass ? 'pass' : 'fail'}" data-testid="transcript-turn"><div class="transcript-turn-head"><strong>Turn ${index + 1}</strong><span class="status-pill ${turnPass ? 'pass' : 'fail'}">${turnPass ? 'PASS' : 'FAIL'}</span></div>
          <div class="transcript-message user-message"><span>User</span><p>${escapeHTML(turn.user || '')}</p></div>
          <div class="transcript-message assistant-message"><span>Assistant</span><pre data-testid="assistant-answer">${escapeHTML(response)}</pre></div>
          <div class="transcript-metrics"><span>${displayLatency(turn.latency_ms)}</span><span>${escapeHTML(turnTokenSummary(turn))}</span></div><div class="checks">${checks}</div></section>`;
      }).join('')}</div>
    </article>`;
  }).join('');
  $('#results-section').hidden = true;
  $('#conversation-results').hidden = false;
  $('#empty-results').hidden = true;
  history.replaceState({}, '', `${location.pathname}${location.search}#conversation=${encodeURIComponent(result.id)}`);
}

async function openConversation(conversationId) {
  if (!conversationId) return;
  $('#conversation-error').hidden = true;
  try {
    const result = await api(`/api/conversations/${encodeURIComponent(conversationId)}`);
    switchEvaluationMode('conversation');
    renderConversationResult(result);
    $('#conversation-results').scrollIntoView({ behavior: 'smooth', block: 'start' });
  } catch (error) {
    showConversationError(`Could not open the saved conversation: ${error.message}`);
  }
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
    </details>${caseData?.source ? `<p class="source-link">Created from <a href="/#evaluation=${encodeURIComponent(caseData.source.evaluation_id)}&case_id=${encodeURIComponent(caseData.source.case_id)}">${escapeHTML(caseData.source.variant)} · ${escapeHTML(caseData.source.case_id)}</a></p>` : ''}` : '';
  $('#answer-grid').innerHTML = rowsByVariant.map(({ variant, row }) => {
    if (!row) return `<article class="answer-card"><div class="answer-head"><strong>${escapeHTML(variant.name)}</strong></div><p class="empty-inline">No result for this case.</p></article>`;
    const passed = rowPassed(row);
    const checks = (row.checks || []).map((check) => `<div class="check-line ${check.passed ? 'pass' : 'fail'}"><span class="check-mark">${check.passed ? '✓' : '×'}</span><span>${escapeHTML(check.type || 'check')}${check.detail ? `<span class="check-detail"> — ${escapeHTML(check.detail)}</span>` : ''}</span></div>`).join('');
    return `<article class="answer-card ${passed ? 'pass' : 'fail'}">
      <div class="answer-head"><strong title="${escapeHTML(variant.name)}">${escapeHTML(variant.name)}</strong><div class="answer-actions"><span class="status-pill ${passed ? 'pass' : 'fail'}">${passed ? '✓ PASS' : '× FAIL'}</span><button class="add-case-button" type="button" data-variant="${escapeHTML(variant.name)}" data-case-id="${escapeHTML(row.case_id)}" ${row.error || !row.response ? 'disabled title="No model response to save"' : ''}>＋ Add to Dataset</button></div></div>
      <div class="answer-meta"><span>MODEL RESPONSE</span><span>${displayLatency(row.latency_ms)}</span></div>
      <pre class="response">${escapeHTML(row.response || row.error || '(empty response)')}</pre>
      <div class="checks">${checks}</div>
      ${row.prompt !== undefined ? `<details class="case-context"><summary>Rendered prompt</summary><pre class="response">${escapeHTML(row.prompt)}</pre></details>` : ''}
    </article>`;
  }).join('');
  $('#answer-grid').querySelectorAll('.add-case-button:not(:disabled)').forEach((button) => button.addEventListener('click', () => {
    const variant = button.dataset.variant;
    const row = (state.result.variants || []).find((item) => item.name === variant)?.rows.find((item) => item.case_id === button.dataset.caseId);
    if (row) createCaseFromResult(variant, row);
  }));
}

function textOf(value) {
  return typeof value === 'string' ? value : JSON.stringify(value ?? null, null, 2);
}

function parseEditorValue(value, original) {
  if (value === textOf(original)) return original;
  const trimmed = value.trim();
  if (!trimmed.startsWith('{') && !trimmed.startsWith('[') && !trimmed.startsWith('"')) return value;
  try { return JSON.parse(value); } catch (_) { return value; }
}

function openCaseEditor(item, isNew) {
  state.editingCase = JSON.parse(JSON.stringify(item));
  state.editorIsNew = isNew;
  const checks = Array.isArray(item.checks) ? item.checks : [];
  const check = checks[0] || { type: 'exact', value: typeof item.expected === 'string' ? item.expected : JSON.stringify(item.expected ?? '') };
  const kind = String(check.type || 'exact').toLowerCase().replace('-', '_');
  const kindForUI = ['json', 'valid_json', 'json_parse'].includes(kind) ? 'json_parse' : ['regex'].includes(kind) ? 'regex' : kind === 'contains' ? 'contains' : 'exact';
  $('#editor-title').textContent = isNew ? 'Add answer to dataset' : 'Edit evaluation case';
  $('#editor-name').value = item.name || item.title || (isNew ? `${item.source?.case_id || 'response'} — ${item.source?.variant || 'saved answer'}` : item.id);
  $('#editor-tags').value = (item.tags || []).join(', ');
  $('#editor-input').value = textOf(item.input);
  $('#editor-expected').value = textOf(item.expected);
  $('#editor-check-type').value = kindForUI;
  const checkValue = kindForUI === 'regex' ? (check.pattern || '') : (check.expected ?? check.value ?? (typeof item.expected === 'string' ? item.expected : JSON.stringify(item.expected ?? '')));
  $('#editor-check-value').value = typeof checkValue === 'string' ? checkValue : JSON.stringify(checkValue);
  $('#editor-check-value-wrap').hidden = kindForUI === 'json_parse';
  const source = item.source;
  $('#editor-source').innerHTML = source ? `Based on <a href="/#evaluation=${encodeURIComponent(source.evaluation_id)}&case_id=${encodeURIComponent(source.case_id)}">${escapeHTML(source.variant)} · ${escapeHTML(source.case_id)}</a> in the original saved result. The original answer remains unchanged.` : 'Edit the input, expected answer, and scoring check before saving.';
  $('#editor-message').textContent = '';
  $('#save-case').textContent = isNew ? 'Save case' : 'Update case';
  $('#case-editor').hidden = false;
  $('#case-editor').scrollIntoView({ behavior: 'smooth', block: 'center' });
}

async function createCaseFromResult(variantName, row) {
  try {
    const item = await api('/api/cases/from-result', { method: 'POST', body: JSON.stringify({ evaluation_id: state.result.id, variant_name: variantName, case_id: row.case_id }) });
    openCaseEditor(item, true);
  } catch (error) {
    showError(`Could not prepare this answer as a case: ${error.message}`);
  }
}

async function saveCase() {
  const item = state.editingCase;
  if (!item) return;
  const type = $('#editor-check-type').value;
  const checkValue = $('#editor-check-value').value;
  const primaryCheck = type === 'json_parse' ? { type } : type === 'regex' ? { type, pattern: checkValue } : { type, value: checkValue };
  const checks = [primaryCheck, ...(Array.isArray(item.checks) ? item.checks.slice(1) : [])];
  const caseToSave = {
    ...item,
    name: $('#editor-name').value.trim() || item.id,
    tags: [...new Set($('#editor-tags').value.split(',').map((tag) => tag.trim()).filter(Boolean))],
    input: parseEditorValue($('#editor-input').value, item.input),
    expected: parseEditorValue($('#editor-expected').value, item.expected),
    checks,
  };
  $('#save-case').disabled = true;
  $('#editor-message').textContent = 'Saving to the configured JSONL dataset…';
  try {
    const url = state.editorIsNew ? '/api/cases' : `/api/cases/${encodeURIComponent(item.id)}`;
    const saved = await api(url, { method: state.editorIsNew ? 'POST' : 'PUT', body: JSON.stringify(caseToSave) });
    const index = state.cases.findIndex((candidate) => candidate.id === saved.id);
    if (index < 0) state.cases.push(saved); else state.cases[index] = saved;
    state.selected.add(saved.id);
    renderCases();
    $('#editor-message').textContent = 'Saved. This case is ready for the next evaluation.';
    $('#case-editor').hidden = true;
  } catch (error) {
    $('#editor-message').textContent = error.message;
  } finally {
    $('#save-case').disabled = false;
  }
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
  $('#conversation-results').hidden = true;
  switchEvaluationMode('shootout');
  history.replaceState({}, '', `${location.pathname}${location.search}#evaluation=${encodeURIComponent(result.id)}`);
  $('#results-section').hidden = false;
  $('#empty-results').hidden = true;
}

function showError(message) {
  const banner = $('#setup-error');
  banner.textContent = message;
  banner.hidden = false;
}

function showConversationError(message) {
  const banner = $('#conversation-error');
  banner.textContent = message;
  banner.hidden = false;
}

async function load() {
  try {
    const [config, cases, templates, evaluations, scenarios, conversations] = await Promise.all([
      api('/api/config'), api('/api/cases'), api('/api/templates'), api('/api/evaluations'),
      api('/api/conversation-scenarios').catch(() => []), api('/api/conversations').catch(() => []),
    ]);
    state.config = config;
    state.cases = Array.isArray(cases) ? cases : cases.cases || [];
    state.templates = Array.isArray(templates) ? templates : templates.templates || [];
    state.evaluations = Array.isArray(evaluations) ? evaluations : [];
    state.scenarios = Array.isArray(scenarios) ? scenarios : scenarios.scenarios || [];
    state.conversations = Array.isArray(conversations) ? conversations : conversations.conversations || [];
    state.selected = new Set(state.cases.map((item) => item.id));
    const providerName = [config.provider, config.model].filter(Boolean).join(' · ');
    $('#provider-label').textContent = providerName || 'Runner connected';
    $('#config-summary').innerHTML = `<span class="config-badge">${escapeHTML(config.provider || 'provider')} / ${escapeHTML(config.model || 'model')}</span>`;
    renderCases();
    renderSavedEvaluations();
    state.variants = loadDraft();
    renderVariants();
    renderConversationScenarios();
    renderConversationSavedRuns();
    const savedParams = new URLSearchParams(location.hash.replace(/^#/, ''));
    const conversationId = savedParams.get('conversation');
    const savedId = savedParams.get('evaluation');
    if (conversationId) await openConversation(conversationId);
    else if (savedId) await openEvaluation(savedId, savedParams.get('case_id') || '');
  } catch (error) {
    $('#provider-label').textContent = 'Runner unavailable';
    $('#config-summary').textContent = 'Could not load runner configuration';
    $('#case-list').innerHTML = `<div class="empty-inline">${escapeHTML(error.message)}</div>`;
    showError(`Could not connect to the runner: ${error.message}`);
    $('#run-button').disabled = true;
  }
}

$('#load-evaluation').addEventListener('click', () => openEvaluation($('#saved-evaluation').value));
$('#load-conversation').addEventListener('click', () => openConversation($('#saved-conversation').value));
$('#inspect-failures').addEventListener('change', renderInspectCases);
$('#inspect-case').addEventListener('change', renderAnswers);

$('#shootout-mode').addEventListener('click', () => switchEvaluationMode('shootout'));
$('#conversation-mode').addEventListener('click', () => switchEvaluationMode('conversation'));
$('#scenario-select').addEventListener('change', () => {
  const scenario = scenarioById($('#scenario-select').value);
  if (!scenario) return;
  renderScenarioPreview(scenario);
  state.conversationVariants = conversationDraft(scenario);
  renderConversationVariants();
});
$('#add-conversation-variant').addEventListener('click', () => {
  saveConversationDraft();
  const next = document.querySelectorAll('.conversation-variant-card').length + 1;
  const scenario = scenarioById($('#scenario-select').value);
  state.conversationVariants.push({ name: `Variant ${String.fromCharCode(64 + next)}`, model: state.config.model || '', system_prompt: scenario?.system_prompt || '' });
  renderConversationVariants();
  saveConversationDraft();
});

$('#run-conversation').addEventListener('click', async () => {
  $('#conversation-error').hidden = true;
  const scenario = scenarioById($('#scenario-select').value);
  const variants = [...document.querySelectorAll('.conversation-variant-card')].map((card) => {
    const variant = {
      name: card.querySelector('.conversation-variant-name').value.trim(),
      system_prompt: card.querySelector('.conversation-system-prompt').value.trim(),
    };
    const model = card.querySelector('.conversation-variant-model').value.trim();
    if (model) variant.model = model;
    return variant;
  });
  if (!scenario) return showConversationError('Choose a conversation scenario before running it.');
  if (variants.length < 2) return showConversationError('Add at least two variants to compare.');
  if (variants.some((item) => !item.name || !item.system_prompt)) return showConversationError('Every variant needs a name and system prompt.');
  if (new Set(variants.map((item) => item.name)).size !== variants.length) return showConversationError('Give each variant a different name.');
  saveConversationDraft();
  const runButton = $('#run-conversation');
  runButton.disabled = true;
  $('#conversation-progress').hidden = false;
  const totalCalls = variants.length * scenario.turns.length;
  const started = Date.now();
  const updateProgress = () => {
    const elapsed = Math.floor((Date.now() - started) / 1000);
    $('#conversation-progress-label').textContent = `Sending ${totalCalls} ordered model requests across ${variants.length} variants · ${elapsed}s elapsed.`;
  };
  updateProgress();
  const timer = window.setInterval(updateProgress, 1000);
  try {
    const result = await api('/api/conversations', { method: 'POST', body: JSON.stringify({ scenario_id: scenario.id, variants }) });
    renderConversationResult(result);
    $('#conversation-results').scrollIntoView({ behavior: 'smooth', block: 'start' });
  } catch (error) {
    showConversationError(`The conversation evaluation did not complete: ${error.message}`);
  } finally {
    window.clearInterval(timer);
    runButton.disabled = false;
    $('#conversation-progress').hidden = true;
  }
});

$('#close-editor').addEventListener('click', () => { $('#case-editor').hidden = true; });
$('#save-case').addEventListener('click', saveCase);
$('#editor-check-type').addEventListener('change', () => {
  $('#editor-check-value-wrap').hidden = $('#editor-check-type').value === 'json_parse';
});
$('#editor-expected').addEventListener('input', () => {
  const type = $('#editor-check-type').value;
  if (type !== 'exact' && type !== 'contains') return;
  const value = parseEditorValue($('#editor-expected').value);
  $('#editor-check-value').value = typeof value === 'string' ? value : JSON.stringify(value);
});

$('#toggle-cases').addEventListener('click', () => {
  const visible = state.cases.filter((item) => matchesTagFilter(item));
  const selected = visible.filter((item) => state.selected.has(item.id)).length;
  if (visible.length && selected === visible.length) visible.forEach((item) => state.selected.delete(item.id));
  else visible.forEach((item) => state.selected.add(item.id));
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
  const selectedIds = state.cases.filter((item) => state.selected.has(item.id) && matchesTagFilter(item)).map((item) => item.id);
  if (selectedIds.length === 0) return showError('Select at least one case in the current tag filter before running the shootout.');
  if (variants.length < 2) return showError('Add at least two prompt variants to compare.');
  if (variants.some((item) => !item.name || !item.template)) return showError('Every variant needs a name and prompt template.');
  saveDraft();
  $('#run-button').disabled = true;
  $('#progress-wrap').hidden = false;
  $('#progress-label').textContent = `Running ${variants.length} prompts across ${selectedIds.length} cases. Waiting for real model responses…`;
  try {
    const request = { variants, case_ids: selectedIds };
    if (state.tagFilter.size) request.tags = [...state.tagFilter];
    const result = await api('/api/evaluations', { method: 'POST', body: JSON.stringify(request) });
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
