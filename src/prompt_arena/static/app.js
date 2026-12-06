const $ = (selector) => document.querySelector(selector);
const state = { config: {}, cases: [], templates: [], evaluations: [], sweepEvaluations: [], conversationRuns: [], selected: new Set(), tagFilter: new Set(), variants: [], result: null, promptRevision: { evaluationId: '', revisions: [], selectedCaseIds: new Set(), activeRevisionId: '', defaultRevisionId: '' }, sweepResult: null, sweepDraft: null, sweepPreview: null, sweepSelected: new Set(), sweepSort: { key: 'pass_rate', direction: 'desc' }, conversationResult: null, conversationDraft: null, editingCase: null, editorIsNew: false, datasetId: '', budgetData: { cases: [], evaluations: [] }, budgetRuns: new Set(), budgetTags: new Set() };
const draftKey = 'prompt-arena-variants-v1';
const conversationDraftKey = 'prompt-arena-conversation-variants-v1';
const sweepDraftKey = 'prompt-arena-sweep-v1';
const starterPrompt = 'Extract the requested fields from this record. Return only valid JSON.\n\nRecord:\n{{input.text}}';
const starterConversation = {
  candidates: [
    { name: 'Conversation aware', system_prompt: 'Track the user’s preferences across the conversation. Treat later corrections as the current preference, and use all relevant earlier details.' },
    { name: 'Turn by turn', system_prompt: 'Answer each user message independently and concisely.' },
  ],
  turns: [
    { user: 'I am planning a weekend trip. I prefer quiet places and a nightly budget up to $150.', checks: [{ type: 'contains', value: 'quiet' }] },
    { user: 'Correction: raise my maximum to $220 per night, but keep the quiet preference.', checks: [{ type: 'contains', value: '220' }] },
    { user: 'Suggest a kind of place that fits my current preferences.', checks: [{ type: 'regex', pattern: 'quiet.*220|220.*quiet', ignore_case: true }] },
  ],
};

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

function defaultSweepSlots() {
  return [{
    name: 'tone',
    candidates: [
      { label: 'Direct', value: 'Use a concise, direct tone.' },
      { label: 'Warm', value: 'Use a warm, conversational tone.' },
    ],
  }];
}

function defaultSweepTemplate() {
  const template = state.templates[0]?.template || starterPrompt;
  return replaceSweepSlotMarker(template, 'tone', '') !== template ? template : `{{slot.tone}}\n\n${template}`;
}

function loadSweepDraft() {
  try {
    const draft = JSON.parse(localStorage.getItem(sweepDraftKey) || 'null');
    if (draft && typeof draft.template === 'string' && Array.isArray(draft.slots)) {
      const slotNames = draft.slots.map((slot) => slot.name);
      draft.template = draft.template.replace(/\{\{\s*([A-Za-z_][A-Za-z0-9_-]*)\s*\}\}/g, (marker, name) => (
        slotNames.includes(name) ? `{{slot.${name}}}` : marker
      ));
      return draft;
    }
  } catch (_) { /* Use the starter wording grid. */ }
  return { template: defaultSweepTemplate(), slots: defaultSweepSlots() };
}

function replaceSweepSlotMarker(template, name, replacement) {
  const escapedName = name.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const marker = new RegExp(`\\{\\{\\s*slot\\.${escapedName}\\s*\\}\\}`, 'g');
  return template.replace(marker, replacement);
}

function baselineSourceEvaluationId(baseline) {
  return baseline?.source_evaluation_id || baseline?.evaluation?.id || baseline?.evaluation_id || '';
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
  refreshBaselineControls();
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
  $('#blind-saved-evaluation').hidden = !select.value;
  const reviewLink = $('#blind-review-saved');
  reviewLink.hidden = !select.value;
  if (select.value) reviewLink.href = `/blind-review.html?evaluation_id=${encodeURIComponent(select.value)}`;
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
    if (state.activeBaseline && result.id !== baselineSourceEvaluationId(state.activeBaseline)) {
      await loadBaselineComparison(result.id);
    }
    $('#results-section').scrollIntoView({ behavior: 'smooth', block: 'start' });
  } catch (error) {
    showError(`Could not open the saved evaluation: ${error.message}`);
  }
}

function renderBaselineList(selectedId = '') {
  const active = state.baselines.filter((baseline) => !baseline.archived);
  const host = $('#baseline-controls');
  const select = $('#saved-baseline');
  host.hidden = active.length === 0;
  select.innerHTML = `<option value="">Choose a baseline…</option>${active.map((baseline) => {
    const date = baseline.created_at ? new Date(baseline.created_at).toLocaleDateString() : 'saved';
    return `<option value="${escapeHTML(baseline.id)}">${escapeHTML(baseline.name)} · ${date}</option>`;
  }).join('')}`;
  select.value = active.some((baseline) => baseline.id === selectedId) ? selectedId : '';
}

async function refreshBaselines(selectedId = $('#saved-baseline').value) {
  state.baselines = await api('/api/baselines');
  renderBaselineList(selectedId);
}

function refreshBaselineControls() {
  const create = $('#baseline-create');
  const sourceSelect = $('#baseline-source-variant');
  const canCreate = state.result && (state.result.variants || []).length;
  create.hidden = !canCreate;
  if (canCreate) {
    const variants = state.result.variants || [];
    sourceSelect.innerHTML = variants.map((variant) => `<option value="${escapeHTML(variant.name)}">${escapeHTML(variant.name)}</option>`).join('');
  }
  const drafts = state.variants.length ? state.variants : loadDraft();
  $('#rerun-variant').innerHTML = drafts.map((variant, index) => `<option value="${index}">${escapeHTML(variant.name || `Variant ${index + 1}`)}</option>`).join('');
  $('#baseline-rerun').hidden = !state.activeBaseline;
  if (state.activeBaseline) {
    $('#baseline-active').textContent = `Active baseline: ${state.activeBaseline.name} · ${state.activeBaseline.case_count ?? state.activeBaseline.cases?.length ?? 0} cases`;
  }
}

function setComparisonExports(baselineId, evaluationId, variantName = '') {
  const suffix = variantName ? `?variant=${encodeURIComponent(variantName)}` : '';
  const route = `/api/baselines/${encodeURIComponent(baselineId)}/compare/${encodeURIComponent(evaluationId)}`;
  $('#export-baseline-md').href = `${route}/export.md${suffix}`;
  $('#export-baseline-json').href = `${route}/export.json${suffix}`;
}

async function openBaseline(baselineId) {
  if (!baselineId) return;
  try {
    state.activeBaseline = await api(`/api/baselines/${encodeURIComponent(baselineId)}`);
    $('#saved-baseline').value = state.activeBaseline.id;
    refreshBaselineControls();
    const isCandidate = state.result && state.result.id !== baselineSourceEvaluationId(state.activeBaseline);
    $('#baseline-comparison').hidden = !isCandidate;
    if (isCandidate) await loadBaselineComparison(state.result.id);
    else {
      state.comparison = null;
      $('#comparison-meta').textContent = 'Rerun this baseline with a prompt or model to create a release comparison.';
    }
    $('#baseline-rerun').scrollIntoView({ behavior: 'smooth', block: 'center' });
  } catch (error) {
    showError(`Could not open the baseline: ${error.message}`);
  }
}

async function createBaseline() {
  if (!state.result) return;
  const name = $('#baseline-name').value.trim();
  const variantName = $('#baseline-source-variant').value;
  if (!name) return showError('Give this baseline a name first.');
  try {
    const baseline = await api('/api/baselines', { method: 'POST', body: JSON.stringify({ name, evaluation_id: state.result.id, variant_name: variantName }) });
    await refreshBaselines(baseline.id);
    await openBaseline(baseline.id);
    $('#baseline-name').value = '';
  } catch (error) {
    showError(`Could not save the baseline: ${error.message}`);
  }
}

async function archiveBaseline() {
  const baselineId = $('#saved-baseline').value;
  if (!baselineId) return;
  try {
    await api(`/api/baselines/${encodeURIComponent(baselineId)}`, { method: 'PATCH', body: JSON.stringify({ archived: true }) });
    if (state.activeBaseline?.id === baselineId) {
      state.activeBaseline = null;
      state.comparison = null;
      $('#baseline-comparison').hidden = true;
    }
    await refreshBaselines();
    refreshBaselineControls();
  } catch (error) {
    showError(`Could not archive the baseline: ${error.message}`);
  }
}

async function rerunBaseline() {
  if (!state.activeBaseline) return;
  const drafts = state.variants.length ? state.variants : loadDraft();
  const variant = drafts[Number($('#rerun-variant').value)] || drafts[0];
  if (!variant?.name || !variant?.template) return showError('Choose a prompt with a name and template for the baseline rerun.');
  const model = $('#rerun-model').value.trim() || null;
  $('#rerun-baseline').disabled = true;
  $('#progress-wrap').hidden = false;
  $('#progress-label').textContent = `Rerunning ${state.activeBaseline.case_count ?? state.activeBaseline.cases?.length ?? 'baseline'} cases with ${variant.name}…`;
  try {
    const result = await api(`/api/baselines/${encodeURIComponent(state.activeBaseline.id)}/rerun`, { method: 'POST', body: JSON.stringify({ variant, model }) });
    renderResult(result);
    await loadBaselineComparison(result.id, variant.name);
    $('#results-section').scrollIntoView({ behavior: 'smooth', block: 'start' });
  } catch (error) {
    showError(`The baseline rerun did not complete: ${error.message}`);
  } finally {
    $('#rerun-baseline').disabled = false;
    $('#progress-wrap').hidden = true;
  }
}

async function loadBaselineComparison(evaluationId, variantName = '') {
  if (!state.activeBaseline) return;
  const suffix = variantName ? `?variant=${encodeURIComponent(variantName)}` : '';
  const route = `/api/baselines/${encodeURIComponent(state.activeBaseline.id)}/compare/${encodeURIComponent(evaluationId)}`;
  try {
    state.comparison = await api(`${route}${suffix}`);
    setComparisonExports(state.activeBaseline.id, evaluationId, variantName);
    $('#baseline-comparison').hidden = false;
    renderBaselineComparison();
  } catch (error) {
    showError(`Could not compare the baseline: ${error.message}`);
  }
}

function scoreDeltaLabel(value) {
  const delta = Number(value || 0);
  const points = Math.abs(delta) <= 1 ? delta * 100 : delta;
  return `${points > 0 ? '+' : ''}${points.toFixed(0)} pp`;
}

function renderBaselineComparison() {
  const comparison = state.comparison;
  if (!comparison) return;
  const counts = comparison.counts || {};
  const total = counts.total ?? comparison.cases?.length ?? 0;
  const passDelta = Number(comparison.pass_rate_delta || 0);
  const sourceName = comparison.baseline?.name || state.activeBaseline?.name || 'Baseline';
  const candidateName = comparison.candidate?.variant_name || comparison.candidate?.variant || 'Candidate run';
  $('#comparison-meta').textContent = `${sourceName} → ${candidateName} · ${total} exact baseline cases`;
  $('#comparison-summary').innerHTML = `
    <div><strong>${counts.regressions ?? 0}</strong><span>regressions</span></div>
    <div><strong>${counts.improvements ?? 0}</strong><span>improvements</span></div>
    <div><strong>${counts.unchanged ?? 0}</strong><span>unchanged</span></div>
    <div><strong>${displayRate(comparison.baseline_pass_rate)}</strong><span>baseline pass rate</span></div>
    <div><strong>${displayRate(comparison.candidate_pass_rate)}</strong><span>candidate pass rate</span></div>
    <div><strong class="${passDelta < 0 ? 'negative' : passDelta > 0 ? 'positive' : ''}">${scoreDeltaLabel(passDelta)}</strong><span>pass-rate delta</span></div>`;
  const statusFilter = $('#comparison-status').value;
  const threshold = Math.max(0, Number($('#comparison-threshold').value || 0));
  const cases = comparison.cases || comparison.rows || [];
  const visible = cases.filter((item) => {
    const status = String(item.status || 'unchanged').toLowerCase();
    const delta = Math.abs(Number(item.score_delta || 0));
    const points = delta <= 1 ? delta * 100 : delta;
    return (statusFilter === 'all' || status === statusFilter) && points >= threshold;
  });
  $('#comparison-cases').innerHTML = visible.length ? visible.map((item) => {
    const status = String(item.status || 'unchanged').toLowerCase();
    const basePassed = Boolean(item.base_passed);
    const candidatePassed = Boolean(item.candidate_passed);
    return `<article class="comparison-case ${escapeHTML(status)}">
      <div class="comparison-case-head"><strong>${escapeHTML(item.case_id)}</strong><span class="change-pill ${escapeHTML(status)}">${escapeHTML(status)}</span><span class="score-change">Score ${scoreDeltaLabel(item.score_delta)} · ${Number(item.base_score ?? 0).toFixed(2)} → ${Number(item.candidate_score ?? 0).toFixed(2)}</span></div>
      <div class="change-labels"><span class="${basePassed ? 'pass-text' : 'fail-text'}">Baseline: ${basePassed ? 'PASS' : 'FAIL'}</span><span class="${candidatePassed ? 'pass-text' : 'fail-text'}">Candidate: ${candidatePassed ? 'PASS' : 'FAIL'}</span><span>${item.answer_changed ? 'Answer changed' : 'Answer unchanged'}</span><span>${item.label_changed ? 'Pass label changed' : 'Pass label unchanged'}</span></div>
      <details><summary>Compare answers</summary><div class="answer-diff"><div><strong>Baseline answer</strong><pre>${escapeHTML(item.base_response ?? '')}</pre></div><div><strong>Candidate answer</strong><pre>${escapeHTML(item.candidate_response ?? '')}</pre></div></div></details>
    </article>`;
  }).join('') : '<p class="empty-inline">No cases match these filters.</p>';
}

function updateCaseSelection() {
  const visible = state.cases.filter((item) => matchesTagFilter(item));
  const selected = visible.filter((item) => state.selected.has(item.id)).length;
  const tagCount = state.tagFilter.size ? ` matching ${[...state.tagFilter].join(', ')} · ` : ' · ';
  $('#case-selection-hint').textContent = `${selected} selected${tagCount}${visible.length} shown of ${state.cases.length}`;
  $('#toggle-cases').textContent = visible.length && selected === visible.length ? 'Clear shown' : 'Select shown';
  const sweepCaseCount = $('#sweep-case-count');
  if (sweepCaseCount) sweepCaseCount.textContent = `${selected} selected ${selected === 1 ? 'case' : 'cases'} from Prompt shootouts`;
  if (state.sweepPreview) invalidateSweepPreview();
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

function readSweepDraft() {
  const slots = [...$('#sweep-slots').querySelectorAll('.sweep-slot')].map((slot) => ({
    name: slot.querySelector('.sweep-slot-name').value.trim(),
    candidates: [...slot.querySelectorAll('.sweep-candidate')].map((candidate) => ({
      label: candidate.querySelector('.sweep-candidate-label').value.trim(),
      value: candidate.querySelector('.sweep-candidate-value').value,
    })),
  }));
  return { template: $('#sweep-template').value, slots };
}

function saveSweepDraft() {
  state.sweepDraft = readSweepDraft();
  localStorage.setItem(sweepDraftKey, JSON.stringify(state.sweepDraft));
}

function renderSweepTemplateOptions() {
  const select = $('#sweep-template-select');
  const matchingTemplate = state.templates.findIndex((item) => item.template === $('#sweep-template').value);
  select.innerHTML = `<option value="custom">Custom prompt</option>${state.templates.map((item, index) => `<option value="template-${index}">${escapeHTML(item.name)}</option>`).join('')}`;
  select.value = matchingTemplate >= 0 ? `template-${matchingTemplate}` : 'custom';
}

function renderSweepSlots(slots = state.sweepDraft.slots) {
  state.sweepDraft.slots = slots;
  $('#sweep-slots').innerHTML = slots.map((slot, slotIndex) => `
    <article class="sweep-slot" data-slot-index="${slotIndex}" data-marker-name="${escapeHTML(slot.name || '')}">
      <div class="sweep-slot-top"><label for="sweep-slot-name-${slotIndex}">Slot</label><input class="sweep-slot-name" id="sweep-slot-name-${slotIndex}" maxlength="48" placeholder="tone" value="${escapeHTML(slot.name || '')}"><button class="sweep-slot-remove" type="button" data-slot-index="${slotIndex}">Remove</button></div>
      <div class="sweep-candidates">${slot.candidates.map((candidate, candidateIndex) => `
        <div class="sweep-candidate" data-candidate-index="${candidateIndex}">
          <input class="sweep-candidate-label" aria-label="Slot ${slotIndex + 1} candidate ${candidateIndex + 1} label" maxlength="60" placeholder="Choice label" value="${escapeHTML(candidate.label || '')}">
          <textarea class="sweep-candidate-value" aria-label="Slot ${slotIndex + 1} candidate ${candidateIndex + 1} value" spellcheck="false" placeholder="Prompt wording to insert">${escapeHTML(candidate.value || '')}</textarea>
          <button class="sweep-candidate-remove" type="button" data-slot-index="${slotIndex}" data-candidate-index="${candidateIndex}" aria-label="Remove candidate">×</button>
        </div>`).join('')}
      </div>
      <div class="sweep-slot-footer"><button class="text-button add-sweep-candidate" type="button" data-slot-index="${slotIndex}">＋ Add candidate</button></div>
    </article>`).join('');
}

function initializeSweepEditor(draft = loadSweepDraft()) {
  state.sweepDraft = draft;
  $('#sweep-template').value = draft.template;
  renderSweepTemplateOptions();
  renderSweepSlots(draft.slots);
}

function invalidateSweepPreview() {
  state.sweepPreview = null;
  state.sweepSelected.clear();
  $('#sweep-preview').hidden = true;
  $('#sweep-error').hidden = true;
}

function showSweepError(message) {
  $('#sweep-error').textContent = message;
  $('#sweep-error').hidden = false;
}

function validateSweepDraft(draft) {
  if (!draft.template.trim()) return 'Add a base prompt template.';
  if (!draft.slots.length) return 'Add at least one named wording slot.';
  const names = draft.slots.map((slot) => slot.name);
  if (names.some((name) => !/^[A-Za-z_][A-Za-z0-9_-]*$/.test(name))) return 'Slot names must start with a letter or underscore and contain only letters, numbers, underscores, or hyphens.';
  if (new Set(names).size !== names.length) return 'Give each wording slot a unique name.';
  if (draft.slots.some((slot) => !slot.candidates.length || slot.candidates.some((candidate) => !candidate.label || !candidate.value.trim()))) {
    return 'Each slot needs at least one candidate with a label and prompt wording.';
  }
  return '';
}

function renderSweepPreview() {
  const preview = state.sweepPreview;
  if (!preview) return;
  const combinations = preview.combinations || [];
  const caseCount = Number(preview.case_count || 0);
  $('#sweep-preview-meta').textContent = `${combinations.length} combinations · ${caseCount} ${caseCount === 1 ? 'case' : 'cases'} · exact prompts shown below`;
  $('#sweep-combinations').innerHTML = combinations.map((combination) => {
    const index = Number(combination.index);
    const choices = combination.choices || {};
    const values = combination.values || {};
    const choiceChips = Object.entries(choices).map(([name, choice]) => {
      const value = values[name] ?? (typeof choice === 'object' ? choice.value ?? choice.label : choice);
      return `<span class="sweep-choice-chip">${escapeHTML(name)}: ${escapeHTML(value)}</span>`;
    }).join('');
    const prompts = combination.prompts || [];
    return `<article class="sweep-combination">
      <div class="sweep-combination-head">
        <input type="checkbox" class="sweep-combination-check" data-combination-index="${index}" aria-label="Select ${escapeHTML(combination.name)}" ${state.sweepSelected.has(index) ? 'checked' : ''}>
        <div class="sweep-combination-name"><strong>${escapeHTML(combination.name)}</strong><small>Combination ${index + 1}</small></div>
        <div class="sweep-choice-list">${choiceChips}</div>
      </div>
      <details class="sweep-prompt-preview"><summary>Show exact rendered prompts for ${prompts.length} ${prompts.length === 1 ? 'case' : 'cases'}</summary>
        ${prompts.map((item) => `<div class="sweep-prompt-case"><strong>${escapeHTML(caseLabel(findCase(item.case_id) || { id: item.case_id }))}</strong><pre>${escapeHTML(item.prompt)}</pre></div>`).join('')}
      </details>
    </article>`;
  }).join('');
  $('#sweep-preview').hidden = false;
  updateSweepCallCount();
}

function updateSweepCallCount() {
  if (!state.sweepPreview) return;
  const selectedCalls = state.sweepSelected.size * Number(state.sweepPreview.case_count || 0);
  const allCalls = (state.sweepPreview.combinations || []).length * Number(state.sweepPreview.case_count || 0);
  $('#sweep-call-count').textContent = `${selectedCalls} model calls selected · ${allCalls} total`;
  $('#run-sweep').disabled = state.sweepSelected.size === 0;
  const totalCombinations = (state.sweepPreview.combinations || []).length;
  $('#sweep-select-all').textContent = totalCombinations && state.sweepSelected.size === totalCombinations ? 'Clear selection' : 'Select all';
}

async function previewSweep() {
  $('#sweep-error').hidden = true;
  saveSweepDraft();
  const draft = state.sweepDraft;
  const validationMessage = validateSweepDraft(draft);
  if (validationMessage) return showSweepError(validationMessage);
  const caseIds = state.cases.filter((item) => state.selected.has(item.id) && matchesTagFilter(item)).map((item) => item.id);
  if (!caseIds.length) return showSweepError('Select at least one case in Prompt shootouts before previewing.');
  const request = { template: draft.template, slots: draft.slots, case_ids: caseIds };
  if (state.datasetId) request.dataset_id = state.datasetId;
  try {
    const preview = await api('/api/prompt-sweeps/preview', { method: 'POST', body: JSON.stringify(request) });
    state.sweepPreview = preview;
    state.sweepSelected = new Set();
    renderSweepPreview();
  } catch (error) {
    showSweepError(`Could not preview the prompt sweep: ${error.message}`);
  }
}

async function runSweep() {
  if (!state.sweepPreview || !state.sweepSelected.size) return;
  saveSweepDraft();
  $('#sweep-error').hidden = true;
  const caseIds = state.cases.filter((item) => state.selected.has(item.id) && matchesTagFilter(item)).map((item) => item.id);
  const request = {
    template: state.sweepDraft.template,
    slots: state.sweepDraft.slots,
    selected_indices: [...state.sweepSelected].sort((a, b) => a - b),
    case_ids: caseIds,
  };
  if (state.datasetId) request.dataset_id = state.datasetId;
  $('#run-sweep').disabled = true;
  $('#sweep-progress').hidden = false;
  $('#sweep-progress-label').textContent = `Running ${request.selected_indices.length} combinations across ${caseIds.length} cases (${request.selected_indices.length * caseIds.length} model calls)…`;
  try {
    const result = await api('/api/prompt-sweeps', { method: 'POST', body: JSON.stringify(request) });
    renderSweepResult(result);
    await refreshSweepEvaluations(result.id);
    $('#sweep-results').scrollIntoView({ behavior: 'smooth', block: 'start' });
  } catch (error) {
    showSweepError(`The prompt sweep did not complete: ${error.message}`);
  } finally {
    $('#run-sweep').disabled = state.sweepSelected.size === 0;
    $('#sweep-progress').hidden = true;
  }
}

async function refreshSweepEvaluations(selectedId = '') {
  try {
    state.sweepEvaluations = await api('/api/prompt-sweeps');
    renderSweepSavedEvaluations(selectedId);
  } catch (_) {
    renderSweepSavedEvaluations(selectedId);
  }
}

function renderSweepSavedEvaluations(selectedId = '') {
  const select = $('#saved-sweep-evaluation');
  const selected = selectedId || select.value;
  select.innerHTML = `<option value="">Choose a saved sweep…</option>${state.sweepEvaluations.map((item) => {
    const date = item.created_at ? new Date(item.created_at).toLocaleString() : 'saved sweep';
    const count = item.prompt_sweep?.selected_combinations?.length ?? item.prompt_sweep?.combination_count ?? item.combination_count ?? '';
    return `<option value="${escapeHTML(item.id)}">${escapeHTML(date)} · ${item.case_count} cases${count ? ` · ${count} combinations` : ''}</option>`;
  }).join('')}`;
  if (state.sweepEvaluations.some((item) => item.id === selected)) select.value = selected;
  $('#open-sweep-evaluation').disabled = !select.value;
}

async function openSweepEvaluation(evaluationId) {
  if (!evaluationId) return;
  try {
    const result = await api(`/api/prompt-sweeps/${encodeURIComponent(evaluationId)}`);
    renderSweepResult(result);
    $('#sweep-results').scrollIntoView({ behavior: 'smooth', block: 'start' });
  } catch (error) {
    showSweepError(`Could not open the saved prompt sweep: ${error.message}`);
  }
}

function variantUsage(variant) {
  const rows = variant.rows || [];
  const average = (key) => {
    const values = rows.map((row) => row[key]).filter((value) => value !== null && value !== undefined && Number.isFinite(Number(value))).map(Number);
    return values.length ? values.reduce((total, value) => total + value, 0) / values.length : null;
  };
  return { input: average('input_tokens'), output: average('output_tokens') };
}

function displayUsage(usage) {
  if (usage.input == null && usage.output == null) return 'Not reported';
  const input = usage.input == null ? '—' : Math.round(usage.input).toLocaleString();
  const output = usage.output == null ? '—' : Math.round(usage.output).toLocaleString();
  return `${input} / ${output}`;
}

function variantChoiceText(variant) {
  const choices = variant.choices || {};
  return Object.entries(choices).map(([name, choice]) => {
    const value = typeof choice === 'object' ? choice.label ?? choice.value : choice;
    return `${name}: ${value}`;
  }).join(' · ') || '—';
}

function renderSweepAnswers(variant) {
  const rows = variant.rows || [];
  const cards = rows.map((row) => {
    const passed = rowPassed(row);
    const checkLines = (row.checks || []).map((check) => `<div class="check-line ${check.passed ? 'pass' : 'fail'}"><span class="check-mark">${check.passed ? '✓' : '×'}</span><span>${escapeHTML(check.type || 'check')}${check.detail ? `<span class="check-detail"> — ${escapeHTML(check.detail)}</span>` : ''}</span></div>`).join('');
    const usage = displayUsage({ input: row.input_tokens, output: row.output_tokens });
    const prompt = row.prompt ?? variant.template ?? '';
    return `<article class="sweep-answer">
      <div class="sweep-answer-head"><strong>${escapeHTML(caseLabel(findCase(row.case_id) || { id: row.case_id }))}</strong><span class="status-pill ${passed ? 'pass' : 'fail'}">${passed ? '✓ PASS' : '× FAIL'}</span></div>
      <div class="answer-meta"><span>${escapeHTML(displayLatency(row.latency_ms))}</span><span>${escapeHTML(usage)} tokens</span></div>
      <pre>${escapeHTML(row.response || row.error || '(empty response)')}</pre>
      ${checkLines ? `<div class="checks">${checkLines}</div>` : ''}
      ${prompt ? `<details class="sweep-answer-prompt"><summary>Exact prompt</summary><pre>${escapeHTML(prompt)}</pre></details>` : ''}
    </article>`;
  }).join('');
  return `<details class="sweep-answers"><summary>Inspect ${rows.length} ${rows.length === 1 ? 'answer' : 'answers'}</summary><div class="sweep-answer-list">${cards}</div></details>`;
}

function renderSweepScoreTable(result) {
  const variants = [...(result.variants || [])];
  const metric = (variant, key) => {
    if (key === 'usage') {
      const usage = variantUsage(variant);
      return usage.input == null && usage.output == null ? null : (usage.input || 0) + (usage.output || 0);
    }
    if (key === 'name') return variant.name || '';
    return variant[key] ?? null;
  };
  const { key, direction } = state.sweepSort;
  variants.sort((left, right) => {
    const a = metric(left, key);
    const b = metric(right, key);
    if (a == null && b == null) return 0;
    if (a == null) return 1;
    if (b == null) return -1;
    const resultOrder = typeof a === 'string' ? a.localeCompare(b) : Number(a) - Number(b);
    return resultOrder * (direction === 'asc' ? 1 : -1);
  });
  $('#sweep-result-rows').innerHTML = variants.map((variant) => {
    const usage = variantUsage(variant);
    const choiceText = variantChoiceText(variant);
    const caseCount = Number(variant.case_count || 0);
    return `<tr>
      <td><span class="sweep-variant-name">${escapeHTML(variant.name)}</span></td>
      <td><div class="sweep-choice-text">${escapeHTML(choiceText)}</div></td>
      <td>${displayRate(variant.pass_rate ?? (caseCount ? variant.passed_cases / caseCount : 0))}</td>
      <td>${displayRate(variant.check_pass_rate)}</td>
      <td>${displayLatency(variant.avg_latency_ms)}</td>
      <td>${escapeHTML(displayUsage(usage))}</td>
      <td>${renderSweepAnswers(variant)}</td>
      <td><button class="sweep-promote" type="button" data-variant-name="${escapeHTML(variant.name)}">Promote</button></td>
    </tr>`;
  }).join('');
  const sortLabels = { name: 'Variant', pass_rate: 'Pass rate', check_pass_rate: 'Check pass', avg_latency_ms: 'Avg. latency', usage: 'Avg. tokens in / out' };
  document.querySelectorAll('[data-sweep-sort]').forEach((button) => {
    const isActive = button.dataset.sweepSort === key;
    button.textContent = `${sortLabels[button.dataset.sweepSort]}${isActive ? direction === 'asc' ? ' ↑' : ' ↓' : ''}`;
  });
}

function renderSweepResult(result) {
  renderResult(result);
  state.sweepResult = result;
  setWorkflowMode('sweeps');
  const date = result.created_at ? new Date(result.created_at).toLocaleString() : 'just now';
  $('#sweep-result-meta').textContent = `${result.model || state.config.model || 'Configured model'} · ${result.case_count || 0} cases · ${result.variants?.length || 0} combinations · ${date}`;
  $('#sweep-export-link').href = `/api/evaluations/${encodeURIComponent(result.id)}/report.html`;
  $('#sweep-results').hidden = false;
  $('#sweep-empty').hidden = true;
  renderSweepScoreTable(result);
  history.replaceState({}, '', `${location.pathname}${location.search}#sweep=${encodeURIComponent(result.id)}`);
  renderSweepSavedEvaluations(result.id);
}

async function promoteSweepVariant(variantName) {
  if (!state.sweepResult) return;
  try {
    const promoted = await api('/api/prompt-sweeps/promote', {
      method: 'POST',
      body: JSON.stringify({ evaluation_id: state.sweepResult.id, variant_name: variantName }),
    });
    const drafts = state.variants.length ? [...state.variants] : loadDraft();
    drafts[0] = { name: promoted.name, template: promoted.template, templateName: '' };
    state.variants = drafts;
    renderVariants();
    saveDraft();
    setWorkflowMode('shootouts');
    $('#setup').scrollIntoView({ behavior: 'smooth', block: 'start' });
    showError(`“${promoted.name}” is in the prompt editor.`);
  } catch (error) {
    showSweepError(`Could not promote this variant: ${error.message}`);
  }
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

function rowPassed(row) {
  if (typeof row.passed === 'boolean') return row.passed;
  return Array.isArray(row.checks) && row.checks.length > 0 && row.checks.every((check) => check.passed);
}

function findCase(caseId) {
  return state.cases.find((item) => item.id === caseId);
}

function promptRevisionSource() {
  return (state.result?.variants || []).find((variant) => variant.name === $('#revision-source-variant').value) || state.result?.variants?.[0];
}

function renderPromptRevisionCases() {
  const source = promptRevisionSource();
  const rows = source?.rows || [];
  $('#revision-case-list').innerHTML = rows.map((row) => {
    const item = findCase(row.case_id);
    const passed = rowPassed(row);
    return `<label class="revision-case-option"><input type="checkbox" value="${escapeHTML(row.case_id)}" ${state.promptRevision.selectedCaseIds.has(row.case_id) ? 'checked' : ''}><span><strong>${escapeHTML(item ? caseLabel(item) : row.case_id)}</strong><small class="${passed ? 'pass-text' : 'fail-text'}">${passed ? '原评分：通过' : '原评分：未通过'}</small></span></label>`;
  }).join('') || '<p class="empty-inline">本次评测没有可选择的样例。</p>';
  $('#revision-case-list').querySelectorAll('input[type="checkbox"]').forEach((input) => input.addEventListener('change', () => {
    if (input.checked) state.promptRevision.selectedCaseIds.add(input.value);
    else state.promptRevision.selectedCaseIds.delete(input.value);
    renderPromptRevisionSelectionCount();
  }));
  renderPromptRevisionSelectionCount();
}

function renderPromptRevisionSelectionCount() {
  const count = state.promptRevision.selectedCaseIds.size;
  $('#revision-selection-count').textContent = count ? `已选 ${count} 条样例` : '尚未选择样例';
}

function renderPromptRevisionChecks(checks) {
  return (checks || []).map((check) => `<div class="check-line ${check.passed ? 'pass' : 'fail'}"><span class="check-mark">${check.passed ? '✓' : '×'}</span><span>${escapeHTML(check.type || '评分项')}${check.detail ? `<span class="check-detail"> · ${escapeHTML(check.detail)}</span>` : ''}</span></div>`).join('') || '<p class="empty-inline">暂无评分记录</p>';
}

function activePromptRevision() {
  return state.promptRevision.revisions.find((revision) => revision.id === state.promptRevision.activeRevisionId);
}

function renderPromptRevisionHistory() {
  const revision = activePromptRevision();
  const select = $('#revision-saved-version');
  const currentId = state.promptRevision.activeRevisionId;
  select.innerHTML = `<option value="">原始提示词</option>${state.promptRevision.revisions.map((item) => `<option value="${escapeHTML(item.id)}">${escapeHTML(item.name)}${item.id === state.promptRevision.defaultRevisionId ? ' · 默认' : ''}</option>`).join('')}`;
  select.value = state.promptRevision.revisions.some((item) => item.id === currentId) ? currentId : '';
  $('#revision-history').hidden = !revision;
  if (!revision) {
    $('#revision-set-default').disabled = true;
    return;
  }
  $('#revision-source-variant').value = revision.variant_name || $('#revision-source-variant').value;
  $('#revision-name').value = '';
  $('#revision-prompt').value = revision.prompt || '';
  $('#revision-result-title').textContent = `版本对照 · ${revision.name}`;
  $('#revision-set-default').disabled = revision.id === state.promptRevision.defaultRevisionId;
  $('#revision-set-default').textContent = revision.id === state.promptRevision.defaultRevisionId ? '当前为默认版本' : '设为后续评测默认版本';
  $('#revision-export').href = `/api/prompt-revisions/${encodeURIComponent(state.promptRevision.evaluationId)}/${encodeURIComponent(revision.id)}/report.md`;
  const originalPrompt = revision.original_prompt || state.result?.variants?.find((item) => item.name === revision.variant_name)?.template || '';
  $('#revision-prompt-diff').innerHTML = `<div><strong>原提示词模板</strong><pre>${escapeHTML(originalPrompt)}</pre></div><div><strong>${escapeHTML(revision.name)}</strong><pre>${escapeHTML(revision.prompt || '')}</pre></div>`;
  const results = revision.results || [];
  $('#revision-comparisons').innerHTML = results.map((row) => {
    const item = findCase(row.case_id);
    const originalPassed = Boolean(row.original_passed);
    const revisedPassed = Boolean(row.passed);
    return `<article class="revision-comparison"><div class="revision-comparison-heading"><strong>${escapeHTML(item ? caseLabel(item) : row.case_id)}</strong><span class="status-pill ${originalPassed ? 'pass' : 'fail'}">原评分 ${originalPassed ? '通过' : '未通过'}</span><span class="status-pill ${revisedPassed ? 'pass' : 'fail'}">新评分 ${revisedPassed ? '通过' : '未通过'}</span></div><div class="revision-answer-grid"><section><div class="revision-answer-label">原答案 · ${displayLatency(row.original_latency_ms)}</div><pre>${escapeHTML(row.original_response || '(空答案)')}</pre><div class="checks">${renderPromptRevisionChecks(row.original_checks)}</div></section><section><div class="revision-answer-label">新答案 · ${displayLatency(row.latency_ms)}</div><pre>${escapeHTML(row.response || row.error || '(空答案)')}</pre><div class="checks">${renderPromptRevisionChecks(row.checks)}</div></section></div></article>`;
  }).join('') || '<p class="empty-inline">该版本没有保存样例结果。</p>';
}

async function loadPromptRevisions(evaluationId, selectedRevisionId = '') {
  state.promptRevision.evaluationId = evaluationId;
  $('#revision-default-status').hidden = true;
  try {
    const payload = await api(`/api/prompt-revisions/${encodeURIComponent(evaluationId)}`);
    if (state.result?.id !== evaluationId) return;
    state.promptRevision.revisions = payload.revisions || [];
    state.promptRevision.defaultRevisionId = payload.default_revision_id || '';
    const preferred = selectedRevisionId || state.promptRevision.defaultRevisionId || state.promptRevision.revisions.at(-1)?.id || '';
    state.promptRevision.activeRevisionId = state.promptRevision.revisions.some((item) => item.id === preferred) ? preferred : '';
    renderPromptRevisionHistory();
    renderPromptRevisionCases();
    $('#revision-error').hidden = true;
  } catch (error) {
    if (state.result?.id !== evaluationId) return;
    state.promptRevision.revisions = [];
    state.promptRevision.activeRevisionId = '';
    renderPromptRevisionHistory();
    $('#revision-error').textContent = `无法读取提示词版本：${error.message}`;
    $('#revision-error').hidden = false;
  }
}

async function rerunPromptRevision() {
  const caseIds = [...state.promptRevision.selectedCaseIds];
  const name = $('#revision-name').value.trim();
  const prompt = $('#revision-prompt').value;
  const variantName = $('#revision-source-variant').value;
  const error = $('#revision-error');
  error.hidden = true;
  if (!caseIds.length) {
    error.textContent = '请至少勾选一条样例。';
    error.hidden = false;
    return;
  }
  if (!name || !prompt.trim()) {
    error.textContent = '请填写版本名称和提示词。';
    error.hidden = false;
    return;
  }
  const button = $('#revision-rerun');
  button.disabled = true;
  button.textContent = '正在调用模型…';
  try {
    const revision = await api('/api/prompt-revisions', {
      method: 'POST',
      body: JSON.stringify({ evaluation_id: state.result.id, name, prompt, case_ids: caseIds, variant_name: variantName }),
    });
    await loadPromptRevisions(state.result.id, revision.id);
    $('#revision-history').scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  } catch (failure) {
    error.textContent = `重跑失败：${failure.message}`;
    error.hidden = false;
  } finally {
    button.disabled = false;
    button.textContent = '保存新版本并重跑所选样例';
  }
}

async function setPromptRevisionDefault() {
  const revision = activePromptRevision();
  if (!revision) return;
  const button = $('#revision-set-default');
  button.disabled = true;
  try {
    await api(`/api/prompt-revisions/${encodeURIComponent(state.promptRevision.evaluationId)}/default`, {
      method: 'POST', body: JSON.stringify({ revision_id: revision.id }),
    });
    const promotedTemplate = { name: revision.name, template: revision.prompt };
    state.templates = [promotedTemplate, ...state.templates.filter((item) => item.name !== promotedTemplate.name)];
    const drafts = state.variants.length ? [...state.variants] : loadDraft();
    const matchingDraft = drafts.findIndex((item) => item.templateName === promotedTemplate.name);
    const draftIndex = matchingDraft >= 0 ? matchingDraft : 0;
    drafts[draftIndex] = { ...drafts[draftIndex], template: promotedTemplate.template, templateName: promotedTemplate.name };
    state.variants = drafts;
    renderVariants();
    saveDraft();
    await loadPromptRevisions(state.promptRevision.evaluationId, revision.id);
    $('#revision-default-status').textContent = '已更新提示词编辑器，可直接用于后续评测。';
    $('#revision-default-status').hidden = false;
  } catch (error) {
    $('#revision-error').textContent = `设为默认版本失败：${error.message}`;
    $('#revision-error').hidden = false;
  } finally {
    button.disabled = false;
  }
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
  const isNewRevisionEvaluation = state.promptRevision.evaluationId !== result.id;
  state.sweepResult = null;
  state.result = result;
  if (isNewRevisionEvaluation) {
    state.promptRevision.selectedCaseIds.clear();
    state.promptRevision.revisions = [];
    state.promptRevision.activeRevisionId = '';
    state.promptRevision.defaultRevisionId = '';
    $('#revision-default-status').hidden = true;
  }
  state.blindSession = null;
  setWorkflowMode('shootouts');
  $('#blind-section').hidden = true;
  if (!state.evaluations.some((item) => item.id === result.id)) {
    state.evaluations.unshift({ id: result.id, created_at: result.created_at, case_count: result.case_count });
    renderSavedEvaluations();
  }
  $('#saved-evaluation').value = result.id;
  const reviewButton = $('#blind-review-button');
  reviewButton.hidden = (result.variants || []).length < 2;
  reviewButton.href = `/blind-review.html?evaluation_id=${encodeURIComponent(result.id)}`;
  const caseCount = Number(result.case_count || 0);
  const date = result.created_at ? new Date(result.created_at).toLocaleString() : 'just now';
  $('#run-meta').textContent = `${result.model || state.config.model || 'Configured model'} · ${caseCount} ${caseCount === 1 ? 'case' : 'cases'} · ${date}`;
  $('#export-link').href = `/api/evaluations/${encodeURIComponent(result.id)}/report.html`;
  const sourceSelect = $('#revision-source-variant');
  const variants = result.variants || [];
  sourceSelect.innerHTML = variants.map((variant) => `<option value="${escapeHTML(variant.name)}">${escapeHTML(variant.name)}</option>`).join('');
  sourceSelect.disabled = variants.length < 2;
  if (isNewRevisionEvaluation && variants.length) {
    sourceSelect.value = variants[0].name;
    $('#revision-saved-version').value = '';
    $('#revision-name').value = '';
    $('#revision-prompt').value = variants[0].template || '';
  }
  refreshBaselineControls();
  if (state.activeBaseline && result.id === baselineSourceEvaluationId(state.activeBaseline)) {
    state.comparison = null;
    $('#baseline-comparison').hidden = true;
  }
  renderLeaderboard(result);
  renderInspectCases();
  renderPromptRevisionCases();
  loadPromptRevisions(result.id);
  $('#conversation-results').hidden = true;
  history.replaceState({}, '', `${location.pathname}${location.search}#evaluation=${encodeURIComponent(result.id)}`);
  $('#results-section').hidden = false;
  $('#empty-results').hidden = true;
  refreshBlindAction(result.id);
}

async function refreshBlindAction(evaluationId) {
  const button = $('#blind-judge-button');
  const savedButton = $('#blind-saved-evaluation');
  const isActiveResult = state.result?.id === evaluationId;
  const isSelectedRun = $('#saved-evaluation').value === evaluationId;
  if (isSelectedRun) savedButton.hidden = false;
  try {
    const status = await api(`/api/evaluations/${encodeURIComponent(evaluationId)}/blind-judging`);
    if (isActiveResult) button.hidden = !status.available;
    if (isSelectedRun) savedButton.hidden = !status.available;
    if (!status.available) return;
    const session = status.session;
    const label = session?.revealed ? 'View blind results' : session ? 'Resume blind judging' : 'Blind judge answers';
    if (isActiveResult) button.textContent = label;
    if (isSelectedRun) savedButton.textContent = label;
  } catch (_) {
    if (isActiveResult) {
      button.hidden = false;
      button.textContent = 'Blind judge answers';
    }
    if (isSelectedRun) {
      savedButton.hidden = false;
      savedButton.textContent = 'Blind judge';
    }
  }
}

function blindVote(comparisonId, criterion) {
  return (state.blindSession?.votes || []).find((vote) => vote.comparison_id === comparisonId && vote.criterion === criterion);
}

function nextUnvotedComparison(session, criterion) {
  const comparisons = session?.comparisons || [];
  return comparisons.find((comparison) => !blindVote(comparison.id, criterion)) || comparisons[0];
}

function showBlindSession(session) {
  state.blindSession = session;
  state.blindComparisonId = state.blindComparisonId && session.comparisons.some((item) => item.id === state.blindComparisonId)
    ? state.blindComparisonId
    : (nextUnvotedComparison(session, state.blindCriterion)?.id || '');
  $('#setup').hidden = true;
  $('#results-section').hidden = true;
  $('#empty-results').hidden = true;
  $('#blind-section').hidden = false;
  $('#provider-label').textContent = 'Blind judging';
  if (!session.revealed) {
    $('#variants').replaceChildren();
    $('#leaderboard').replaceChildren();
    $('#answer-grid').replaceChildren();
    $('#inspect-context').replaceChildren();
    $('#run-meta').textContent = '';
  }
  $('#blind-title').textContent = session.revealed ? 'Judging results revealed' : 'Compare answers without identities';
  $('#blind-summary').textContent = session.revealed
    ? `Answer identities are visible. Model: ${session.model || 'unknown'}. Counts describe this judging session.`
    : 'Model and prompt identities stay hidden until every comparison has a decision for each criterion.';
  $('#blind-export').hidden = !session.revealed;
  $('#blind-voting').hidden = session.revealed;
  $('#blind-results').hidden = !session.revealed;
  if (session.revealed) {
    $('#blind-votes-export').href = `/api/blind-judging/${encodeURIComponent(session.id)}/votes.json`;
    $('#blind-report-export').href = `/api/blind-judging/${encodeURIComponent(session.id)}/report.html`;
    renderBlindResults(session);
  } else {
    renderBlindVoting(session);
  }
  $('#blind-section').scrollIntoView({ behavior: 'smooth', block: 'start' });
}

function renderBlindVoting(session) {
  const criterionSelect = $('#blind-criterion');
  criterionSelect.value = state.blindCriterion;
  const comparisons = session.comparisons || [];
  const selected = comparisons.find((item) => item.id === state.blindComparisonId) || nextUnvotedComparison(session, state.blindCriterion);
  state.blindComparisonId = selected?.id || '';
  $('#blind-comparison').innerHTML = comparisons.map((item, index) => `<option value="${escapeHTML(item.id)}">${escapeHTML(item.label || `Example ${index + 1}`)} · Pair ${item.number || index + 1}</option>`).join('');
  $('#blind-comparison').value = state.blindComparisonId;
  const progress = session.progress?.by_criterion?.[state.blindCriterion] || { voted: 0, total: comparisons.length };
  $('#blind-progress').textContent = `${progress.voted} of ${progress.total} decided for ${state.blindCriterion} · ${session.progress?.voted || 0} of ${session.progress?.total || 0} overall`;
  const choice = selected && blindVote(selected.id, state.blindCriterion)?.choice;
  if (!selected) {
    $('#blind-pair').innerHTML = '<p class="empty-inline">This run has no answer pairs to compare.</p>';
  } else {
    const caseInput = selected.input === undefined ? '' : `<details class="case-context"><summary>Case input</summary><pre>${escapeHTML(JSON.stringify(selected.input, null, 2))}</pre></details>`;
    $('#blind-pair').innerHTML = `${caseInput}<div class="blind-answer-grid">
      <article class="blind-answer"><div class="blind-answer-label">Answer A</div><pre>${escapeHTML(selected.left?.response || '(empty response)')}</pre><button id="blind-left" class="secondary-button blind-vote ${choice === 'left' ? 'selected' : ''}" data-choice="left" type="button">Choose A</button></article>
      <article class="blind-answer"><div class="blind-answer-label">Answer B</div><pre>${escapeHTML(selected.right?.response || '(empty response)')}</pre><button id="blind-right" class="secondary-button blind-vote ${choice === 'right' ? 'selected' : ''}" data-choice="right" type="button">Choose B</button></article>
    </div><div class="blind-tie-actions"><button id="blind-tie" class="secondary-button blind-vote ${choice === 'tie' ? 'selected' : ''}" data-choice="tie" type="button">Tie</button><button id="blind-skip" class="secondary-button blind-vote ${choice === 'skip' ? 'selected' : ''}" data-choice="skip" type="button">Skip this pair</button></div>`;
    $('#blind-pair').querySelectorAll('.blind-vote').forEach((button) => button.addEventListener('click', () => submitBlindVote(button.dataset.choice)));
  }
  $('#blind-message').textContent = '';
  $('#blind-reveal').disabled = (session.progress?.voted || 0) < (session.progress?.total || 0) || !session.progress?.total;
}

function renderBlindResults(session) {
  const criterion = $('#blind-results-criterion').value || state.blindCriterion;
  state.blindCriterion = criterion;
  const leaderboard = session.leaderboards?.[criterion] || [];
  $('#blind-leaderboard').innerHTML = `<div class="blind-table-wrap"><table class="blind-table"><thead><tr><th>Rank</th><th>Prompt</th><th>Wins</th><th>Ties</th><th>Losses</th><th>Skips</th><th>Votes</th><th>Comparisons</th><th>Points</th></tr></thead><tbody>${leaderboard.map((item) => `<tr><td>${item.place}</td><th scope="row">${escapeHTML(item.name)}</th><td>${item.wins}</td><td>${item.ties}</td><td>${item.losses}</td><td>${item.skips}</td><td>${item.votes}</td><td>${item.comparisons}</td><td>${item.points}</td></tr>`).join('')}</tbody></table></div>`;
  $('#blind-revealed').innerHTML = (session.comparisons || []).map((comparison) => {
    const votes = (session.votes || []).filter((vote) => vote.comparison_id === comparison.id);
    const voteSummary = ['correctness', 'usefulness', 'preference'].map((key) => {
      const vote = votes.find((item) => item.criterion === key);
      const outcome = vote?.choice === 'left' ? comparison.left?.name
        : vote?.choice === 'right' ? comparison.right?.name
          : vote?.choice === 'tie' ? 'Tie' : vote?.choice === 'skip' ? 'Skipped' : '—';
      return `<span><strong>${key}</strong> ${escapeHTML(outcome)}</span>`;
    }).join('');
    return `<article class="revealed-comparison"><div class="revealed-comparison-head"><h4>${escapeHTML(comparison.case_id || comparison.label)}</h4><div class="revealed-votes">${voteSummary}</div></div>
      <div class="blind-answer-grid"><article class="blind-answer"><div class="blind-answer-label">${escapeHTML(comparison.left?.name || 'Answer A')}</div><pre>${escapeHTML(comparison.left?.response || '(empty response)')}</pre><details><summary>Prompt template</summary><pre>${escapeHTML(comparison.left?.template || '')}</pre></details></article>
      <article class="blind-answer"><div class="blind-answer-label">${escapeHTML(comparison.right?.name || 'Answer B')}</div><pre>${escapeHTML(comparison.right?.response || '(empty response)')}</pre><details><summary>Prompt template</summary><pre>${escapeHTML(comparison.right?.template || '')}</pre></details></article></div></article>`;
  }).join('');
}

async function submitBlindVote(choice) {
  const session = state.blindSession;
  if (!session || !state.blindComparisonId) return;
  const currentIndex = session.comparisons.findIndex((item) => item.id === state.blindComparisonId);
  $('#blind-message').textContent = 'Saving vote…';
  try {
    const updated = await api(`/api/blind-judging/${encodeURIComponent(session.id)}/votes`, {
      method: 'POST', body: JSON.stringify({ comparison_id: state.blindComparisonId, criterion: state.blindCriterion, choice }),
    });
    state.blindSession = updated;
    state.blindComparisonId = nextUnvotedComparison(updated, state.blindCriterion)?.id
      || updated.comparisons[Math.min(currentIndex + 1, updated.comparisons.length - 1)]?.id || '';
    renderBlindVoting(updated);
  } catch (error) {
    $('#blind-message').textContent = error.message;
  }
}

async function beginBlindJudging(evaluationId = state.result?.id || $('#saved-evaluation').value) {
  if (!evaluationId) return showError('Choose a saved evaluation to judge.');
  const buttons = [$('#blind-judge-button'), $('#blind-saved-evaluation')];
  buttons.forEach((button) => { button.disabled = true; });
  try {
    const session = await api('/api/blind-judging', { method: 'POST', body: JSON.stringify({ evaluation_id: evaluationId }) });
    state.blindCriterion = 'correctness';
    state.blindComparisonId = '';
    showBlindSession(session);
  } catch (error) {
    showError(`Could not open blind judging: ${error.message}`);
  } finally {
    buttons.forEach((button) => { button.disabled = false; });
  }
}

async function revealBlindResults() {
  const session = state.blindSession;
  if (!session) return;
  $('#blind-reveal').disabled = true;
  try {
    const revealed = await api(`/api/blind-judging/${encodeURIComponent(session.id)}/reveal`, { method: 'POST', body: '{}' });
    showBlindSession(revealed);
  } catch (error) {
    $('#blind-message').textContent = error.message;
    renderBlindVoting(session);
  }
}

function loadConversationDraft() {
  try {
    const saved = JSON.parse(localStorage.getItem(conversationDraftKey) || 'null');
    if (saved && Array.isArray(saved.candidates) && Array.isArray(saved.turns)) return saved;
  } catch (_) { /* Start with the preference and correction example. */ }
  return JSON.parse(JSON.stringify(starterConversation));
}

function readConversationDraft() {
  const candidates = [...document.querySelectorAll('.conversation-candidate')].map((card) => ({
    name: card.querySelector('.conversation-candidate-name').value.trim(),
    model: card.querySelector('.conversation-candidate-model').value.trim(),
    system_prompt: card.querySelector('.conversation-system-prompt').value,
  }));
  const turns = [...document.querySelectorAll('.conversation-turn')].map((card) => {
    const checks = [...card.querySelectorAll('.turn-check-row')].map((row) => {
      const type = row.querySelector('.turn-check-type').value;
      const value = row.querySelector('.turn-check-value').value;
      return type === 'json_parse' ? { type } : type === 'regex' ? { type, pattern: value, ignore_case: true } : { type, value };
    });
    return { user: card.querySelector('.turn-user').value, checks };
  });
  return { candidates, turns };
}

function saveConversationDraft() {
  state.conversationDraft = readConversationDraft();
  localStorage.setItem(conversationDraftKey, JSON.stringify(state.conversationDraft));
}

function renderConversationEditor(draft = state.conversationDraft) {
  state.conversationDraft = draft || loadConversationDraft();
  const candidateHost = $('#conversation-candidates');
  candidateHost.innerHTML = state.conversationDraft.candidates.map((candidate, index) => `
    <article class="conversation-candidate">
      <div class="conversation-candidate-top"><span class="variant-index">${String(index + 1).padStart(2, '0')}</span><input class="conversation-candidate-name" aria-label="Candidate ${index + 1} name" maxlength="80" value="${escapeHTML(candidate.name || `Candidate ${index + 1}`)}"><button class="remove-variant remove-candidate" type="button" aria-label="Remove candidate" title="Remove candidate">×</button></div>
      <label class="conversation-model-label">Model <input class="conversation-candidate-model" aria-label="Model for ${escapeHTML(candidate.name || `candidate ${index + 1}`)}" value="${escapeHTML(candidate.model || state.config.model || '')}" placeholder="Use configured model"></label>
      <label class="template-label">System prompt</label><textarea class="conversation-system-prompt" aria-label="${escapeHTML(candidate.name || `Candidate ${index + 1}`)} system prompt" spellcheck="false">${escapeHTML(candidate.system_prompt || '')}</textarea>
    </article>`).join('');
  const turnHost = $('#conversation-turns');
  turnHost.innerHTML = state.conversationDraft.turns.map((turn, index) => {
    const choices = [['contains', 'Contains'], ['exact', 'Exact match'], ['regex', 'Regular expression'], ['json_parse', 'Valid JSON']]
      .map(([value, label]) => `<option value="${value}">${label}</option>`).join('');
    const checks = Array.isArray(turn.checks) && turn.checks.length ? turn.checks : [{ type: 'contains', value: '' }];
    const checkRows = checks.map((check) => {
      const rawKind = String(check.type || '').toLowerCase().replace('-', '_');
      const kind = ['json', 'valid_json', 'json_parse'].includes(rawKind) ? 'json_parse' : ['exact_match'].includes(rawKind) ? 'exact' : ['exact', 'contains', 'regex'].includes(rawKind) ? rawKind : 'contains';
      const checkValue = kind === 'regex' ? check.pattern || '' : check.expected ?? check.value ?? '';
      const checkChoices = choices.replace(`value="${kind}"`, `value="${kind}" selected`);
      return `<div class="turn-check-row"><select class="turn-check-type" aria-label="Response check type">${checkChoices}</select><input class="turn-check-value" aria-label="Expected response content" placeholder="Expected text or pattern" value="${escapeHTML(checkValue)}" ${kind === 'json_parse' ? 'hidden' : ''}><button type="button" class="text-button remove-turn-check" aria-label="Remove response check" ${checks.length <= 1 ? 'disabled' : ''}>×</button></div>`;
    }).join('');
    return `<article class="conversation-turn">
      <span class="conversation-turn-index">${String(index + 1).padStart(2, '0')}</span>
      <label>User turn<textarea class="turn-user" rows="3" placeholder="What should the user say?">${escapeHTML(turn.user || '')}</textarea></label>
      <div class="turn-check"><div class="turn-check-title">Response checks <button type="button" class="text-button add-turn-check">＋ Add check</button></div><div class="turn-check-list">${checkRows}</div>
        <div class="turn-actions"><button type="button" class="text-button move-turn-up" ${index === 0 ? 'disabled' : ''}>↑ Move up</button><button type="button" class="text-button move-turn-down" ${index === state.conversationDraft.turns.length - 1 ? 'disabled' : ''}>↓ Move down</button><button type="button" class="text-button remove-turn">Remove</button></div>
      </div>
    </article>`;
  }).join('');
  candidateHost.querySelectorAll('.remove-candidate').forEach((button) => button.addEventListener('click', () => {
    const draftNow = readConversationDraft();
    if (draftNow.candidates.length <= 1) return;
    draftNow.candidates.splice([...candidateHost.querySelectorAll('.remove-candidate')].indexOf(button), 1);
    renderConversationEditor(draftNow);
    saveConversationDraft();
  }));
  candidateHost.querySelectorAll('.conversation-candidate-name').forEach((field) => field.addEventListener('input', () => {
    field.closest('.conversation-candidate').querySelector('.conversation-system-prompt').setAttribute('aria-label', `${field.value || 'Candidate'} system prompt`);
    field.closest('.conversation-candidate').querySelector('.conversation-candidate-model').setAttribute('aria-label', `Model for ${field.value || 'candidate'}`);
  }));
  candidateHost.querySelectorAll('input,textarea').forEach((field) => field.addEventListener('input', saveConversationDraft));
  turnHost.querySelectorAll('textarea,input,select').forEach((field) => field.addEventListener('input', saveConversationDraft));
  turnHost.querySelectorAll('.turn-check-row input, .turn-check-row select').forEach((field) => field.addEventListener('input', saveConversationDraft));
  turnHost.querySelectorAll('.turn-check-type').forEach((select) => select.addEventListener('change', () => {
    const value = select.closest('.turn-check-row').querySelector('.turn-check-value');
    value.hidden = select.value === 'json_parse';
    saveConversationDraft();
  }));
  turnHost.querySelectorAll('.add-turn-check').forEach((button) => button.addEventListener('click', () => {
    const draftNow = readConversationDraft();
    const index = [...turnHost.querySelectorAll('.conversation-turn')].indexOf(button.closest('.conversation-turn'));
    draftNow.turns[index].checks.push({ type: 'contains', value: '' });
    renderConversationEditor(draftNow);
    saveConversationDraft();
  }));
  turnHost.querySelectorAll('.remove-turn-check').forEach((button) => button.addEventListener('click', () => {
    const draftNow = readConversationDraft();
    const turnIndex = [...turnHost.querySelectorAll('.conversation-turn')].indexOf(button.closest('.conversation-turn'));
    const checkIndex = [...button.closest('.turn-check-list').querySelectorAll('.remove-turn-check')].indexOf(button);
    if (draftNow.turns[turnIndex].checks.length <= 1) return;
    draftNow.turns[turnIndex].checks.splice(checkIndex, 1);
    renderConversationEditor(draftNow);
    saveConversationDraft();
  }));
  turnHost.querySelectorAll('.remove-turn').forEach((button) => button.addEventListener('click', () => {
    const draftNow = readConversationDraft();
    if (draftNow.turns.length <= 1) return;
    draftNow.turns.splice([...turnHost.querySelectorAll('.remove-turn')].indexOf(button), 1);
    renderConversationEditor(draftNow);
    saveConversationDraft();
  }));
  turnHost.querySelectorAll('.move-turn-up,.move-turn-down').forEach((button) => button.addEventListener('click', () => {
    const draftNow = readConversationDraft();
    const index = [...turnHost.querySelectorAll('.conversation-turn')].indexOf(button.closest('.conversation-turn'));
    const next = button.classList.contains('move-turn-up') ? index - 1 : index + 1;
    [draftNow.turns[index], draftNow.turns[next]] = [draftNow.turns[next], draftNow.turns[index]];
    renderConversationEditor(draftNow);
    saveConversationDraft();
  }));
}

function renderSavedConversationRuns() {
  const select = $('#saved-conversation');
  const rows = [...state.conversationRuns].sort((a, b) => (b.created_at || '').localeCompare(a.created_at || ''));
  select.innerHTML = `<option value="">Choose a saved conversation…</option>${rows.map((item) => {
    const date = item.created_at ? new Date(item.created_at).toLocaleString() : 'saved run';
    return `<option value="${escapeHTML(item.id)}">${escapeHTML(date)} · ${item.candidate_count ?? item.leaderboard?.length ?? 0} candidates · ${item.turn_count ?? 0} turns</option>`;
  }).join('')}`;
}

function conversationTurnsOf(result) {
  if (Array.isArray(result.turns)) return result.turns;
  return result.candidates?.[0]?.turns?.map((turn) => ({ user: turn.user, checks: turn.expected_checks || turn.input_checks || [] })) || [];
}

function conversationTurnFor(candidate, index) {
  const turns = candidate.turns || [];
  return turns.find((turn) => Number(turn.turn_number) === index + 1) || turns[index] || {};
}

function renderConversationResult(result) {
  state.conversationResult = result;
  if (!state.conversationRuns.some((item) => item.id === result.id)) {
    state.conversationRuns.unshift({ id: result.id, created_at: result.created_at, model: result.model, candidate_count: result.candidate_count ?? result.candidates?.length, turn_count: result.turn_count ?? conversationTurnsOf(result).length, leaderboard: result.leaderboard });
    renderSavedConversationRuns();
  }
  $('#saved-conversation').value = result.id;
  const turns = conversationTurnsOf(result);
  const candidates = result.candidates || [];
  const date = result.created_at ? new Date(result.created_at).toLocaleString() : 'just now';
  $('#conversation-run-meta').textContent = `${result.provider || state.config.provider || 'Provider'} / ${result.model || state.config.model || 'Configured model'} · ${candidates.length} ${candidates.length === 1 ? 'candidate' : 'candidates'} · ${turns.length} turns · ${date}`;
  $('#conversation-export').href = `/api/conversation-runs/${encodeURIComponent(result.id)}`;

  const summaries = candidates.map((candidate) => {
    const candidateTurns = turns.map((_, index) => conversationTurnFor(candidate, index));
    const passedTurns = candidateTurns.filter((turn) => turn.passed === true || (turn.passed === undefined && turn.checks?.length && turn.checks.every((check) => check.passed))).length;
    const passed = typeof candidate.passed === 'boolean' ? candidate.passed : passedTurns === turns.length && candidateTurns.every((turn) => !turn.error);
    return { candidate, passed, passedTurns, turnCount: turns.length };
  });
  const ranked = result.leaderboard?.length ? result.leaderboard : summaries.map(({ candidate, passed, passedTurns, turnCount }) => ({ name: candidate.name, passed, passed_turns: passedTurns, turn_count: turnCount }));
  $('#conversation-scoreboard').innerHTML = ranked.map((item, index) => {
    const summary = summaries.find(({ candidate }) => candidate.name === item.name);
    const passed = typeof item.passed === 'boolean' ? item.passed : summary?.passed || false;
    const passedTurns = item.passed_turns ?? summary?.passedTurns ?? 0;
    const count = item.turn_count ?? summary?.turnCount ?? turns.length;
    const finalPassed = typeof item.final_passed === 'boolean' ? item.final_passed : summary?.candidate.final_passed;
    const candidateIndex = candidates.findIndex((candidate) => candidate.name === item.name);
    const finalOutcome = typeof finalPassed === 'boolean' ? ` · Final turn ${finalPassed ? 'passed' : 'failed'}` : '';
    const candidate = summary?.candidate;
    const tokenUsage = candidate?.token_usage;
    const totalTokens = tokenUsage?.total_tokens;
    const timing = candidate?.avg_latency_ms == null ? '' : ` · ${displayLatency(candidate.avg_latency_ms)} avg`;
    const tokens = totalTokens == null ? '' : ` · ${totalTokens} tokens`;
    return `<article class="conversation-score-card ${passed ? 'pass' : 'fail'}"><div><strong>${index === 0 ? '★ ' : ''}${escapeHTML(item.name)}</strong><small>${passedTurns}/${count} turns passed${finalOutcome}${timing}${tokens}</small></div><div class="answer-actions"><span class="status-pill ${passed ? 'pass' : 'fail'}">${passed ? '✓ PASS' : '× FAIL'}</span><button class="conversation-rerun" type="button" data-candidate-index="${candidateIndex}">Edit &amp; rerun</button></div></article>`;
  }).join('');
  $('#conversation-scoreboard').querySelectorAll('.conversation-rerun').forEach((button) => button.addEventListener('click', () => {
    editAndRerunCandidate(Number(button.dataset.candidateIndex));
  }));
  $('#conversation-timeline').innerHTML = turns.map((turn, index) => {
    const replies = candidates.map((candidate) => {
      const row = conversationTurnFor(candidate, index);
      const checks = (row.checks || []).map((check) => `<div class="check-line ${check.passed ? 'pass' : 'fail'}"><span class="check-mark">${check.passed ? '✓' : '×'}</span><span>${escapeHTML(check.type || 'check')}${check.detail ? `<span class="check-detail"> — ${escapeHTML(check.detail)}</span>` : ''}</span></div>`).join('');
      const passed = row.passed === true || (row.passed === undefined && checks && row.checks?.length && row.checks.every((check) => check.passed));
      const judge = row.judge;
      const judgeCard = judge ? `<div class="conversation-judge-outcome ${judge.passed === true ? 'pass' : judge.passed === false || judge.error ? 'fail' : ''}"><strong>Model judge${judge.score == null ? '' : ` · ${escapeHTML(judge.score)}/5`}${typeof judge.passed === 'boolean' ? ` · ${judge.passed ? 'PASS' : 'FAIL'}` : ''}</strong>${judge.model ? `<span>${escapeHTML(judge.model)}</span>` : ''}<p>${escapeHTML(judge.reason || judge.error || 'No judge explanation was recorded.')}</p></div>` : '';
      return `<article class="conversation-reply ${passed ? 'pass' : 'fail'}"><div class="conversation-reply-head"><strong>${escapeHTML(candidate.name)}</strong><span class="status-pill ${passed ? 'pass' : 'fail'}">${passed ? '✓ PASS' : '× FAIL'}</span></div>${row.error ? `<p class="conversation-error">${escapeHTML(row.error)}</p>` : ''}<div class="answer-meta"><span>${escapeHTML(candidate.model || result.model || state.config.model || 'Configured model')} · ACTUAL ASSISTANT RESPONSE</span><span>${displayLatency(row.latency_ms)} · ${escapeHTML(turnTokenSummary(row))}</span></div><pre class="response">${escapeHTML(row.response || '(no response)')}</pre><div class="checks">${checks}</div>${judgeCard}${row.history ? `<details class="case-context"><summary>Conversation history after this reply</summary><pre class="response">${escapeHTML(JSON.stringify(row.history, null, 2))}</pre></details>` : ''}</article>`;
    }).join('');
    return `<section class="panel conversation-turn-result"><div class="conversation-turn-result-head"><span class="conversation-turn-index">${String(index + 1).padStart(2, '0')}</span><h3>Turn ${index + 1}</h3></div><div class="conversation-user-message">${escapeHTML(turn.user || '')}</div><div class="conversation-replies">${replies}</div></section>`;
  }).join('');
  $('#conversation-results').hidden = false;
  $('#conversation-empty').hidden = true;
  history.replaceState({}, '', `${location.pathname}${location.search}#conversation=${encodeURIComponent(result.id)}`);
}

async function openConversationRun(runId) {
  if (!runId) return;
  $('#conversation-error').hidden = true;
  try {
    const result = await api(`/api/conversation-runs/${encodeURIComponent(runId)}`);
    renderConversationResult(result);
    setWorkflowMode('conversation');
    $('#conversation-results').scrollIntoView({ behavior: 'smooth', block: 'start' });
  } catch (error) {
    $('#conversation-error').textContent = `Could not open the saved conversation: ${error.message}`;
    $('#conversation-error').hidden = false;
  }
}

function editAndRerunCandidate(index) {
  const result = state.conversationResult;
  const candidate = result?.candidates?.[index];
  if (!candidate) return;
  const turns = conversationTurnsOf(result).map((turn, turnIndex) => ({
    user: turn.user || conversationTurnFor(candidate, turnIndex).user || '',
    checks: turn.checks || conversationTurnFor(candidate, turnIndex).checks || [],
  }));
  state.conversationDraft = { candidates: [{ name: candidate.name, model: candidate.model || '', system_prompt: candidate.system_prompt || '' }], turns };
  renderConversationEditor(state.conversationDraft);
  saveConversationDraft();
  $('#conversation-run-note').textContent = `Edit “${candidate.name}” above. It will restart from turn 1 with a fresh history.`;
  setWorkflowMode('conversation');
  $('#conversation-workbench').scrollIntoView({ behavior: 'smooth', block: 'start' });
}

function setWorkflowMode(mode) {
  state.workflow = mode;
  const conversations = mode === 'conversation';
  const sweeps = mode === 'sweeps';
  $('#blind-section').hidden = true;
  $('#setup').hidden = conversations || sweeps;
  $('#sweep-workbench').hidden = !sweeps;
  $('#case-editor').hidden = conversations || sweeps || $('#case-editor').hidden;
  $('#results-section').hidden = conversations || sweeps || !state.result;
  $('#sweep-results').hidden = !sweeps || !state.sweepResult;
  $('#empty-results').hidden = conversations || sweeps || Boolean(state.result);
  $('#sweep-empty').hidden = !sweeps || Boolean(state.sweepResult);
  $('#conversation-workbench').hidden = !conversations;
  $('#show-shootouts').classList.toggle('active', !conversations && !sweeps);
  $('#show-sweeps').classList.toggle('active', sweeps);
  $('#show-conversations').classList.toggle('active', conversations);
  $('#hero-title').textContent = conversations ? 'See which prompt remembers.' : sweeps ? 'Find which wording improves answers.' : 'Find the prompt that holds up.';
  $('#hero-intro').textContent = conversations ? 'Run the same sequence of user turns against real models. Inspect each reply, its checks, and the context behind it.' : sweeps ? 'Compare a small grid of wording choices against the same cases and model. Preview every prompt before sending it.' : 'Run your own cases against real model responses. Compare the score, then inspect every answer that passed or failed.';
  $('#case-stat').hidden = conversations;
  $('#provider-label').textContent = [state.config.provider, state.config.model].filter(Boolean).join(' · ') || 'Runner connected';
}

async function runConversation() {
  saveConversationDraft();
  const conversation = state.conversationDraft;
  if (!conversation.candidates.length || conversation.candidates.some((candidate) => !candidate.name || !candidate.system_prompt.trim())) {
    $('#conversation-error').textContent = 'Every candidate needs a name and system prompt.';
    $('#conversation-error').hidden = false;
    return;
  }
  if (!conversation.turns.length || conversation.turns.some((turn) => !turn.user.trim() || !turn.checks?.length || turn.checks.some((check) => !check.type || (check.type === 'regex' ? !check.pattern?.trim() : check.type !== 'json_parse' && !check.value?.trim())))) {
    $('#conversation-error').textContent = 'Add at least one complete user turn and a response check for each turn.';
    $('#conversation-error').hidden = false;
    return;
  }
  $('#conversation-error').hidden = true;
  const button = $('#run-conversation');
  button.disabled = true;
  $('#conversation-progress').hidden = false;
  $('#conversation-progress-label').textContent = `Running ${conversation.candidates.length} candidates across ${conversation.turns.length} turns. Waiting for real model responses…`;
  try {
    const result = await api('/api/conversation-runs', { method: 'POST', body: JSON.stringify(conversation) });
    renderConversationResult(result);
    $('#conversation-results').scrollIntoView({ behavior: 'smooth', block: 'start' });
  } catch (error) {
    $('#conversation-error').textContent = `The conversation did not complete: ${error.message}`;
    $('#conversation-error').hidden = false;
  } finally {
    button.disabled = false;
    $('#conversation-progress').hidden = true;
  }
}

function budgetRunLabel(evaluation) {
  const date = evaluation.created_at ? new Date(evaluation.created_at).toLocaleString() : 'saved run';
  return `${evaluation.provider || state.config.provider || 'Provider'} / ${evaluation.model || state.config.model || 'Model'} · ${date}`;
}

function budgetCaseTags(row) {
  const caseTags = state.budgetData.cases.find((item) => item.id === row.case_id)?.tags;
  return [...new Set([
    ...(Array.isArray(row.tags) ? row.tags : []),
    ...(Array.isArray(row.case_tags) ? row.case_tags : []),
    ...(Array.isArray(caseTags) ? caseTags : []),
  ].filter((tag) => typeof tag === 'string' && tag.trim()))];
}

function renderBudgetPicker() {
  const cases = state.budgetData.cases.length ? state.budgetData.cases : state.cases;
  const evaluations = [...state.budgetData.evaluations].sort((a, b) => String(b.created_at || '').localeCompare(String(a.created_at || '')));
  const caseTags = cases.flatMap((item) => Array.isArray(item.tags) ? item.tags : []);
  const savedResultTags = evaluations.flatMap((evaluation) => (evaluation.variants || []).flatMap((variant) =>
    (variant.rows || []).flatMap((row) => [
      ...(Array.isArray(row.tags) ? row.tags : []),
      ...(Array.isArray(row.case_tags) ? row.case_tags : []),
    ])));
  const tags = [...new Set([...caseTags, ...savedResultTags]
    .filter((tag) => typeof tag === 'string' && tag.trim()).map((tag) => tag.trim()))]
    .sort((a, b) => a.localeCompare(b));
  const knownTags = new Set(tags);
  state.budgetTags = new Set([...state.budgetTags].filter((tag) => knownTags.has(tag)));
  $('#budget-tags').innerHTML = tags.length ? tags.map((tag) => `<label class="tag-filter-option"><input type="checkbox" value="${escapeHTML(tag)}" ${state.budgetTags.has(tag) ? 'checked' : ''}><span>${escapeHTML(tag)}</span></label>`).join('') : '<span class="no-tags">No saved cases have tags</span>';
  $('#budget-tags').querySelectorAll('input').forEach((input) => input.addEventListener('change', () => {
    if (input.checked) state.budgetTags.add(input.value); else state.budgetTags.delete(input.value);
  }));

  $('#budget-runs').innerHTML = evaluations.length ? evaluations.map((evaluation) => {
    const caseCount = evaluation.case_count ?? evaluation.selected_case_ids?.length ?? 0;
    return `<label class="budget-run-option"><input type="checkbox" value="${escapeHTML(evaluation.id)}" ${state.budgetRuns.has(evaluation.id) ? 'checked' : ''}><span><strong>${escapeHTML(budgetRunLabel(evaluation))}</strong><small>${caseCount} ${caseCount === 1 ? 'case' : 'cases'} · ${escapeHTML(evaluation.provider || 'saved result')}</small></span></label>`;
  }).join('') : '<div class="empty-inline">No saved evaluations are available yet. Run an evaluation, then return here.</div>';
  $('#budget-runs').querySelectorAll('input').forEach((input) => input.addEventListener('change', () => {
    if (input.checked) state.budgetRuns.add(input.value); else state.budgetRuns.delete(input.value);
    $('#budget-run-hint').textContent = `${state.budgetRuns.size} ${state.budgetRuns.size === 1 ? 'run' : 'runs'} selected.`;
  }));
  $('#budget-run-hint').textContent = `${state.budgetRuns.size ? `${state.budgetRuns.size} selected` : 'Choose one or more runs to compare.'}`;
}

async function loadBudgetPicker() {
  let payload;
  try {
    payload = await api('/api/budget-picker');
  } catch (_) {
    // Keep the picker usable with the original saved-result API on older servers.
    const evaluations = await Promise.all(state.evaluations.map((item) => api(`/api/evaluations/${encodeURIComponent(item.id)}`).catch(() => null)));
    payload = { cases: state.cases, evaluations: evaluations.filter(Boolean) };
  }
  state.budgetData = {
    cases: Array.isArray(payload.cases) ? payload.cases : state.cases,
    evaluations: Array.isArray(payload.evaluations) ? payload.evaluations : [],
  };
  state.budgetRuns = new Set([...state.budgetRuns].filter((id) => state.budgetData.evaluations.some((item) => item.id === id)));
  renderBudgetPicker();
}

function finiteNumber(value) {
  if (value === '' || value === null || value === undefined) return null;
  const number = Number(value);
  return Number.isFinite(number) && number >= 0 ? number : null;
}

function budgetTokenCount(row, kind) {
  const direct = kind === 'input' ? (row.input_tokens ?? row.prompt_tokens) : (row.output_tokens ?? row.completion_tokens);
  const usage = row.usage || {};
  const fallback = kind === 'input' ? (usage.input_tokens ?? usage.prompt_tokens ?? usage.prompt_eval_count)
    : (usage.output_tokens ?? usage.completion_tokens ?? usage.eval_count);
  return finiteNumber(direct ?? fallback);
}

function budgetFormatCost(value) {
  return value === null || !Number.isFinite(value) ? 'Unknown' : `$${value.toFixed(value < 1 ? 4 : 2)}`;
}

function budgetFormatRate(value) {
  return Number.isFinite(value) ? `${(value * 100).toFixed(1)}%` : 'Unknown';
}

function budgetFormatLatency(value) {
  return value === null || value === undefined || !Number.isFinite(Number(value)) ? 'Unknown' : displayLatency(Number(value));
}

function budgetConfiguration(evaluation, variant, minimumScore, budgetCap, inputPrice, outputPrice) {
  const tagFiltered = state.budgetTags.size > 0;
  const rows = (variant.rows || []).filter((row) => {
    if (!tagFiltered) return true;
    const tags = new Set(budgetCaseTags(row));
    return [...state.budgetTags].some((tag) => tags.has(tag));
  });
  if (!rows.length) return null;
  const caseIds = rows.map((row) => row.case_id).sort();
  const scoredPasses = rows.filter(rowPassed).length;
  const scoreMetric = evaluation.score_metric || evaluation.quality_metric || variant.score_metric || 'case_pass_rate';
  const rawScoreScale = evaluation.score_scale || variant.score_scale || '0_to_1';
  const scoreScale = rawScoreScale === 'case_pass_rate' && scoreMetric === 'case_pass_rate' ? '0_to_1' : rawScoreScale;
  const scale = `${scoreMetric}:${scoreScale}`;
  const compatibleScale = scoreMetric === 'case_pass_rate' && ['0_to_1', '0-1'].includes(scoreScale);
  const score = compatibleScale ? scoredPasses / rows.length : null;
  const latencies = rows.map((row) => row.latency_ms).filter((value) => value !== null && value !== undefined && Number.isFinite(Number(value))).map(Number);
  const avgLatency = latencies.length ? latencies.reduce((sum, value) => sum + value, 0) / latencies.length : null;
  const inputCounts = rows.map((row) => budgetTokenCount(row, 'input'));
  const outputCounts = rows.map((row) => budgetTokenCount(row, 'output'));
  const usageKnown = inputCounts.every((value) => value !== null) && outputCounts.every((value) => value !== null);
  const costKnown = usageKnown && inputPrice !== null && outputPrice !== null;
  const cost = costKnown ? ((inputCounts.reduce((sum, value) => sum + value, 0) / rows.length * 1000 * inputPrice)
    + (outputCounts.reduce((sum, value) => sum + value, 0) / rows.length * 1000 * outputPrice)) / 1_000_000 : null;
  const scoreQualifies = score !== null && score >= minimumScore;
  const budgetQualifies = budgetCap === null || (cost !== null && cost <= budgetCap);
  return {
    id: `${evaluation.id}\t${variant.name}`, evaluation, variant, rows, caseIds, score, scale, compatibleScale,
    avgLatency, cost, usageKnown, minimumScore, budgetCap, inputPrice, outputPrice,
    qualifies: compatibleScale && scoreQualifies && budgetQualifies,
    budgetStatus: cost === null ? 'unknown' : budgetCap !== null && cost > budgetCap ? 'over' : 'within',
  };
}

function compareBudgetConfigurations() {
  const error = $('#budget-error');
  error.hidden = true;
  const minimumScore = finiteNumber($('#budget-min-score').value);
  const budgetCap = finiteNumber($('#budget-cap').value);
  const inputPrice = finiteNumber($('#budget-input-price').value);
  const outputPrice = finiteNumber($('#budget-output-price').value);
  if (minimumScore === null || minimumScore > 1) {
    error.textContent = 'Enter a minimum pass rate from 0 to 1.';
    error.hidden = false;
    return;
  }
  if (['budget-cap', 'budget-input-price', 'budget-output-price'].some((id) => $(`#${id}`).value !== '' && finiteNumber($(`#${id}`).value) === null)) {
    error.textContent = 'Enter non-negative numbers for the budget and token prices, or leave a field blank.';
    error.hidden = false;
    return;
  }
  if (!state.budgetRuns.size) {
    error.textContent = 'Choose at least one saved evaluation.';
    error.hidden = false;
    return;
  }
  const runs = state.budgetData.evaluations.filter((item) => state.budgetRuns.has(item.id));
  const candidates = runs.flatMap((evaluation) => (evaluation.variants || []).map((variant) => budgetConfiguration(evaluation, variant, minimumScore, budgetCap, inputPrice, outputPrice)).filter(Boolean));
  const groups = new Map();
  for (const candidate of candidates) {
    // Case pass rates have the same 0–1 scale only when the scored case cohort is identical.
    const cohort = JSON.stringify([candidate.scale, candidate.caseIds]);
    if (!groups.has(cohort)) groups.set(cohort, []);
    groups.get(cohort).push(candidate);
  }
  const ordered = [];
  for (const group of groups.values()) {
    const comparable = group[0].compatibleScale ? group : [];
    const recommendation = comparable.filter((item) => item.qualifies && item.cost !== null).sort((a, b) => a.cost - b.cost || b.score - a.score || (a.avgLatency ?? Infinity) - (b.avgLatency ?? Infinity))[0];
    const cohortId = JSON.stringify([group[0].scale, group[0].caseIds]);
    ordered.push(...group.map((item) => ({ ...item, cohortId, recommended: item.id === recommendation?.id })));
  }
  ordered.sort((a, b) => a.cohortId.localeCompare(b.cohortId) || Number(b.recommended) - Number(a.recommended) || Number(b.qualifies) - Number(a.qualifies)
    || (a.cost ?? Infinity) - (b.cost ?? Infinity) || b.score - a.score || a.id.localeCompare(b.id));
  state.budgetCandidates = ordered;
  if (state.budgetSelected && !ordered.some((item) => item.id === state.budgetSelected)) state.budgetSelected = null;
  renderBudgetResults();
}

function renderBudgetResults() {
  const host = $('#budget-result-rows');
  const candidates = state.budgetCandidates;
  $('#budget-results').hidden = false;
  $('#budget-empty').hidden = candidates.length > 0;
  $('#budget-result-note').textContent = 'Scores are compared only within identical case sets and the same case pass-rate scale.';
  let lastCohort = '';
  host.innerHTML = candidates.map((item) => {
    const costLabel = budgetFormatCost(item.cost);
    const status = item.cost === null || !item.compatibleScale ? 'unknown' : item.budgetStatus === 'over' || item.score < item.minimumScore ? 'over' : 'within';
    const statusLabel = !item.compatibleScale ? 'Unsupported scoring · not qualified' : item.cost === null ? 'Unknown cost' : item.budgetStatus === 'over' ? 'Over budget' : item.recommended ? 'Cheapest qualifying' : item.score < item.minimumScore ? 'Below score' : item.budgetCap === null ? 'Meets score' : 'Within budget';
    const displayScale = item.scale.replace(/_/g, ' ').replace(':', ' · ');
    const cohortHeading = item.cohortId !== lastCohort ? `<tr class="budget-cohort"><td colspan="6">Same scored cases (${item.caseIds.length}): ${escapeHTML(item.caseIds.join(', '))} · ${escapeHTML(displayScale)}</td></tr>` : '';
    lastCohort = item.cohortId;
    return `${cohortHeading}<tr class="${item.recommended ? 'recommended' : ''}">
      <td class="config-cell"><strong>${escapeHTML(item.variant.name)}</strong><small>${escapeHTML(item.evaluation.provider || 'Provider')} / ${escapeHTML(item.evaluation.model || 'Model')} · ${escapeHTML(budgetRunLabel(item.evaluation))}</small></td>
      <td class="numeric">${budgetFormatRate(item.score)}</td><td class="numeric">${costLabel}<br><span class="budget-state ${status}">${escapeHTML(statusLabel)}</span></td>
      <td class="numeric">${budgetFormatLatency(item.avgLatency)}</td><td class="numeric">${item.rows.length}</td>
      <td><button class="text-button budget-inspect" type="button" data-config-id="${escapeHTML(item.id)}">${state.budgetSelected === item.id ? 'Selected' : 'Inspect'}</button></td>
    </tr>`;
  }).join('');
  host.querySelectorAll('.budget-inspect').forEach((button) => button.addEventListener('click', () => {
    state.budgetSelected = button.dataset.configId;
    renderBudgetResults();
    renderBudgetInspection();
  }));
  renderBudgetInspection();
}

function renderBudgetInspection() {
  const candidate = state.budgetCandidates.find((item) => item.id === state.budgetSelected);
  const caseSelect = $('#budget-inspect-case');
  const exportButton = $('#export-budget');
  if (!candidate) {
    $('#budget-selected-label').textContent = 'Choose a configuration to inspect its recorded results.';
    $('#budget-case-detail').innerHTML = '<p class="empty-inline">The selected configuration’s original scores, token use, and measured latency appear here.</p>';
    caseSelect.innerHTML = '';
    caseSelect.disabled = true;
    exportButton.disabled = true;
    return;
  }
  $('#budget-selected-label').textContent = `${candidate.variant.name} · ${budgetFormatRate(candidate.score)} case pass rate · ${budgetFormatCost(candidate.cost)} per 1,000 requests`;
  caseSelect.innerHTML = candidate.rows.map((row) => `<option value="${escapeHTML(row.case_id)}">${escapeHTML(row.case_id)}${budgetCaseTags(row).length ? ` · ${escapeHTML(budgetCaseTags(row).join(', '))}` : ''}</option>`).join('');
  caseSelect.disabled = !candidate.rows.length;
  exportButton.disabled = false;
  renderBudgetCaseDetail(candidate, candidate.rows.find((row) => row.case_id === caseSelect.value) || candidate.rows[0]);
}

function renderBudgetCaseDetail(candidate, row) {
  if (!row) return;
  const caseData = state.budgetData.cases.find((item) => item.id === row.case_id) || {};
  const inputTokens = budgetTokenCount(row, 'input');
  const outputTokens = budgetTokenCount(row, 'output');
  const passed = rowPassed(row);
  const checks = (row.checks || []).map((check) => `<div class="check-line ${check.passed ? 'pass' : 'fail'}"><span class="check-mark">${check.passed ? '✓' : '×'}</span><span>${escapeHTML(check.type || 'check')}${check.detail ? `<span class="check-detail"> — ${escapeHTML(check.detail)}</span>` : ''}</span></div>`).join('');
  const json = (value) => escapeHTML(JSON.stringify(value ?? null, null, 2));
  $('#budget-case-detail').innerHTML = `<div class="budget-case-metrics"><span>${passed ? 'PASS' : 'FAIL'}</span><span>Latency ${escapeHTML(budgetFormatLatency(row.latency_ms))}</span><span>Input ${inputTokens === null ? 'Unknown' : inputTokens} tokens</span><span>Output ${outputTokens === null ? 'Unknown' : outputTokens} tokens</span><span>Tags ${escapeHTML(budgetCaseTags(row).join(', ') || 'None')}</span></div>
    <details class="case-context" open><summary>Case input and expected result</summary><div class="context-grid"><div><strong>Input</strong><pre>${json(row.input ?? caseData.input)}</pre></div><div><strong>Expected</strong><pre>${json(row.expected ?? caseData.expected)}</pre></div></div></details>
    <details class="case-context"><summary>Recorded model response and checks</summary><pre class="response">${escapeHTML(row.response || row.error || '(empty response)')}</pre><div class="checks">${checks}</div></details>
    ${row.prompt !== undefined ? `<details class="case-context"><summary>Rendered prompt</summary><pre class="response">${escapeHTML(row.prompt)}</pre></details>` : ''}`;
}

function exportBudgetSelection() {
  const candidate = state.budgetCandidates.find((item) => item.id === state.budgetSelected);
  if (!candidate) return;
  const artifact = {
    exported_at: new Date().toISOString(),
    selection: {
      evaluation_id: candidate.evaluation.id, provider: candidate.evaluation.provider, model: candidate.evaluation.model,
      configuration: candidate.variant.name, template: candidate.variant.template,
      case_pass_rate: candidate.score, case_count: candidate.rows.length, average_latency_ms: candidate.avgLatency,
      estimated_cost_per_1000_requests_usd: candidate.cost, input_price_per_million_tokens_usd: candidate.inputPrice,
      output_price_per_million_tokens_usd: candidate.outputPrice, minimum_pass_rate: candidate.minimumScore,
      request_budget_usd: candidate.budgetCap, qualifying: candidate.qualifies, tags: [...state.budgetTags],
    },
    supporting_cases: candidate.rows.map((row) => ({
      ...row, tags: budgetCaseTags(row), input_tokens: budgetTokenCount(row, 'input'), output_tokens: budgetTokenCount(row, 'output'),
    })),
  };
  const url = URL.createObjectURL(new Blob([JSON.stringify(artifact, null, 2)], { type: 'application/json' }));
  const link = document.createElement('a');
  link.href = url;
  link.download = `budget-picker-${candidate.evaluation.id}-${candidate.variant.name.toLowerCase().replace(/[^a-z0-9]+/g, '-')}.json`;
  link.click();
  URL.revokeObjectURL(url);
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
    const [config, cases, templates, evaluations, sweepEvaluations, conversationRuns] = await Promise.all([
      api('/api/config'), api('/api/cases'), api('/api/templates'), api('/api/evaluations'),
      api('/api/prompt-sweeps').catch(() => []),
      api('/api/conversation-runs').catch(() => []),
    ]);
    state.config = config;
    state.cases = Array.isArray(cases) ? cases : cases.cases || [];
    state.templates = Array.isArray(templates) ? templates : templates.templates || [];
    state.evaluations = Array.isArray(evaluations) ? evaluations : [];
    state.sweepEvaluations = Array.isArray(sweepEvaluations) ? sweepEvaluations : [];
    state.conversationRuns = Array.isArray(conversationRuns) ? conversationRuns : [];
    const requestedDatasetId = new URLSearchParams(location.search).get('dataset');
    if (requestedDatasetId) {
      const dataset = await api(`/api/failure-workbench/datasets/${encodeURIComponent(requestedDatasetId)}`);
      state.cases = Array.isArray(dataset.cases) ? dataset.cases : [];
      state.datasetId = dataset.id;
    }
    state.selected = new Set(state.cases.map((item) => item.id));
    const providerName = [config.provider, config.model].filter(Boolean).join(' · ');
    $('#provider-label').textContent = providerName || 'Runner connected';
    const datasetBadge = state.datasetId ? ' · Repair dataset loaded' : '';
    $('#config-summary').innerHTML = `<span class="config-badge">${escapeHTML(config.provider || 'provider')} / ${escapeHTML(config.model || 'model')}${escapeHTML(datasetBadge)}</span>`;
    renderCases();
    renderSavedEvaluations();
    renderSweepSavedEvaluations();
    renderSavedConversationRuns();
    renderConversationEditor(loadConversationDraft());
    await loadBudgetPicker();
    renderBaselineList();
    state.variants = loadDraft();
    renderVariants();
    initializeSweepEditor();
    const savedParams = new URLSearchParams(location.hash.replace(/^#/, ''));
    const conversationId = savedParams.get('conversation');
    const sweepId = savedParams.get('sweep');
    const savedId = savedParams.get('evaluation');
    if (conversationId) await openConversationRun(conversationId);
    else if (sweepId) await openSweepEvaluation(sweepId);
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
$('#saved-evaluation').addEventListener('change', () => {
  const evaluationId = $('#saved-evaluation').value;
  $('#blind-saved-evaluation').hidden = !evaluationId;
  const reviewLink = $('#blind-review-saved');
  reviewLink.hidden = !evaluationId;
  if (evaluationId) reviewLink.href = `/blind-review.html?evaluation_id=${encodeURIComponent(evaluationId)}`;
  if (evaluationId) refreshBlindAction(evaluationId);
});
$('#load-conversation').addEventListener('click', () => openConversationRun($('#saved-conversation').value));
$('#show-shootouts').addEventListener('click', () => setWorkflowMode('shootouts'));
$('#show-sweeps').addEventListener('click', () => setWorkflowMode('sweeps'));
$('#show-conversations').addEventListener('click', () => setWorkflowMode('conversation'));
$('#blind-judge-button').addEventListener('click', () => beginBlindJudging());
$('#blind-saved-evaluation').addEventListener('click', () => beginBlindJudging($('#saved-evaluation').value));
$('#blind-reveal').addEventListener('click', revealBlindResults);
$('#blind-criterion').addEventListener('change', () => {
  state.blindCriterion = $('#blind-criterion').value;
  state.blindComparisonId = nextUnvotedComparison(state.blindSession, state.blindCriterion)?.id || '';
  renderBlindVoting(state.blindSession);
});
$('#blind-comparison').addEventListener('change', () => {
  state.blindComparisonId = $('#blind-comparison').value;
  renderBlindVoting(state.blindSession);
});
$('#blind-results-criterion').addEventListener('change', () => renderBlindResults(state.blindSession));
$('#inspect-failures').addEventListener('change', renderInspectCases);
$('#inspect-case').addEventListener('change', renderAnswers);
$('#revision-source-variant').addEventListener('change', () => {
  const source = promptRevisionSource();
  state.promptRevision.activeRevisionId = '';
  $('#revision-saved-version').value = '';
  $('#revision-name').value = '';
  $('#revision-prompt').value = source?.template || '';
  renderPromptRevisionHistory();
  renderPromptRevisionCases();
});
$('#revision-saved-version').addEventListener('change', () => {
  state.promptRevision.activeRevisionId = $('#revision-saved-version').value;
  const revision = activePromptRevision();
  if (revision) {
    $('#revision-source-variant').value = revision.variant_name || $('#revision-source-variant').value;
    renderPromptRevisionHistory();
    renderPromptRevisionCases();
  } else {
    const source = promptRevisionSource();
    $('#revision-name').value = '';
    $('#revision-prompt').value = source?.template || '';
    renderPromptRevisionHistory();
  }
});
$('#revision-select-failures').addEventListener('click', () => {
  const source = promptRevisionSource();
  state.promptRevision.selectedCaseIds = new Set((source?.rows || []).filter((row) => !rowPassed(row)).map((row) => row.case_id));
  renderPromptRevisionCases();
});
$('#revision-rerun').addEventListener('click', rerunPromptRevision);
$('#revision-set-default').addEventListener('click', setPromptRevisionDefault);
$('#compare-budget').addEventListener('click', compareBudgetConfigurations);
$('#budget-inspect-case').addEventListener('change', () => {
  const candidate = state.budgetCandidates.find((item) => item.id === state.budgetSelected);
  const row = candidate?.rows.find((item) => item.case_id === $('#budget-inspect-case').value);
  if (candidate && row) renderBudgetCaseDetail(candidate, row);
});
$('#export-budget').addEventListener('click', exportBudgetSelection);
$('#load-baseline').addEventListener('click', () => openBaseline($('#saved-baseline').value));
$('#create-baseline').addEventListener('click', createBaseline);
$('#archive-baseline').addEventListener('click', archiveBaseline);
$('#rerun-baseline').addEventListener('click', rerunBaseline);
$('#comparison-status').addEventListener('change', renderBaselineComparison);
$('#comparison-threshold').addEventListener('input', renderBaselineComparison);

$('#sweep-template').addEventListener('input', () => {
  saveSweepDraft();
  renderSweepTemplateOptions();
  invalidateSweepPreview();
});
$('#sweep-template-select').addEventListener('change', () => {
  saveSweepDraft();
  const match = $('#sweep-template-select').value.match(/^template-(\d+)$/);
  if (!match) return;
  const selected = state.templates[Number(match[1])];
  if (!selected) return;
  const slotName = state.sweepDraft.slots[0]?.name;
  const marker = slotName ? `{{slot.${slotName}}}` : '';
  const hasSlot = slotName && replaceSweepSlotMarker(selected.template, slotName, '') !== selected.template;
  $('#sweep-template').value = marker && !hasSlot ? `${marker}\n\n${selected.template}` : selected.template;
  saveSweepDraft();
  renderSweepTemplateOptions();
  invalidateSweepPreview();
});
$('#sweep-slots').addEventListener('input', (event) => {
  const nameField = event.target.closest('.sweep-slot-name');
  if (nameField) {
    const slotCard = nameField.closest('.sweep-slot');
    const previousName = slotCard.dataset.markerName;
    const nextName = nameField.value.trim();
    if (previousName && nextName && previousName !== nextName) {
      $('#sweep-template').value = replaceSweepSlotMarker($('#sweep-template').value, previousName, `{{slot.${nextName}}}`);
      slotCard.dataset.markerName = nextName;
    }
  }
  saveSweepDraft();
  renderSweepTemplateOptions();
  invalidateSweepPreview();
});
$('#sweep-slots').addEventListener('click', (event) => {
  const addCandidate = event.target.closest('.add-sweep-candidate');
  const removeCandidate = event.target.closest('.sweep-candidate-remove');
  const removeSlot = event.target.closest('.sweep-slot-remove');
  if (!addCandidate && !removeCandidate && !removeSlot) return;
  saveSweepDraft();
  if (addCandidate) {
    const slotIndex = Number(addCandidate.dataset.slotIndex);
    const candidates = state.sweepDraft.slots[slotIndex].candidates;
    candidates.push({ label: `Option ${candidates.length + 1}`, value: '' });
  } else if (removeCandidate) {
    const slotIndex = Number(removeCandidate.dataset.slotIndex);
    const candidateIndex = Number(removeCandidate.dataset.candidateIndex);
    state.sweepDraft.slots[slotIndex].candidates.splice(candidateIndex, 1);
  } else {
    const slotIndex = Number(removeSlot.dataset.slotIndex);
    const markerName = removeSlot.closest('.sweep-slot').dataset.markerName;
    if (markerName) $('#sweep-template').value = replaceSweepSlotMarker($('#sweep-template').value, markerName, '');
    state.sweepDraft.slots.splice(slotIndex, 1);
  }
  renderSweepSlots();
  saveSweepDraft();
  renderSweepTemplateOptions();
  invalidateSweepPreview();
});
$('#add-sweep-slot').addEventListener('click', () => {
  saveSweepDraft();
  const names = new Set(state.sweepDraft.slots.map((slot) => slot.name));
  let number = state.sweepDraft.slots.length + 1;
  while (names.has(`slot_${number}`)) number += 1;
  const slotName = `slot_${number}`;
  $('#sweep-template').value = `{{slot.${slotName}}}\n\n${$('#sweep-template').value}`;
  state.sweepDraft.slots.push({ name: slotName, candidates: [{ label: 'Option A', value: '' }, { label: 'Option B', value: '' }] });
  renderSweepSlots();
  saveSweepDraft();
  renderSweepTemplateOptions();
  invalidateSweepPreview();
});
$('#preview-sweep').addEventListener('click', previewSweep);
$('#run-sweep').addEventListener('click', runSweep);
$('#sweep-select-all').addEventListener('click', () => {
  if (!state.sweepPreview) return;
  const combinations = state.sweepPreview.combinations || [];
  if (state.sweepSelected.size === combinations.length) state.sweepSelected.clear();
  else state.sweepSelected = new Set(combinations.map((item) => Number(item.index)));
  renderSweepPreview();
});
$('#sweep-combinations').addEventListener('change', (event) => {
  const input = event.target.closest('.sweep-combination-check');
  if (!input) return;
  const index = Number(input.dataset.combinationIndex);
  if (input.checked) state.sweepSelected.add(index);
  else state.sweepSelected.delete(index);
  updateSweepCallCount();
});
$('#saved-sweep-evaluation').addEventListener('change', () => {
  $('#open-sweep-evaluation').disabled = !$('#saved-sweep-evaluation').value;
});
$('#open-sweep-evaluation').addEventListener('click', () => openSweepEvaluation($('#saved-sweep-evaluation').value));
document.querySelectorAll('[data-sweep-sort]').forEach((button) => button.addEventListener('click', () => {
  const key = button.dataset.sweepSort;
  const sameKey = state.sweepSort.key === key;
  let direction = key === 'name' ? 'asc' : 'desc';
  if (sameKey) direction = state.sweepSort.direction === 'desc' ? 'asc' : 'desc';
  state.sweepSort = { key, direction };
  if (state.sweepResult) renderSweepScoreTable(state.sweepResult);
}));
$('#sweep-result-rows').addEventListener('click', (event) => {
  const button = event.target.closest('.sweep-promote');
  if (button) promoteSweepVariant(button.dataset.variantName);
});

$('#add-conversation-candidate').addEventListener('click', () => {
  const draft = readConversationDraft();
  let next = draft.candidates.length + 1;
  const names = new Set(draft.candidates.map((candidate) => candidate.name.toLowerCase()));
  while (names.has(`candidate ${next}`.toLowerCase())) next += 1;
  draft.candidates.push({
    name: `Candidate ${next}`,
    model: state.config.model || '',
    system_prompt: draft.candidates[0]?.system_prompt || '',
  });
  renderConversationEditor(draft);
  saveConversationDraft();
});
$('#add-conversation-turn').addEventListener('click', () => {
  const draft = readConversationDraft();
  draft.turns.push({ user: '', checks: [{ type: 'contains', value: '' }] });
  renderConversationEditor(draft);
  saveConversationDraft();
});
$('#run-conversation').addEventListener('click', runConversation);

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
    if (state.datasetId) request.dataset_id = state.datasetId;
    if (state.tagFilter.size && !state.datasetId) request.tags = [...state.tagFilter];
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
