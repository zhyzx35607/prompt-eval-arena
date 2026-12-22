const $ = (selector) => document.querySelector(selector);
const state = { config: {}, cases: [], templates: [], evaluations: [], baselines: [], sweepEvaluations: [], conversationRuns: [], selected: new Set(), tagFilter: new Set(), inspectTagFilter: new Set(), inspectTagMatch: 'any', variants: [], result: null, scorecard: null, scorecardDimension: '', scorecardRequest: 0, failureClustersRequest: 0, tagAggregation: null, tagAggregationRequest: 0, tagAggregationEvaluationId: '', tagAggregationBaselineId: '', tagAggregationModel: '', tagAggregationTag: '', promptComparison: null, promptComparisonRequest: 0, sideBySideRequest: 0, reviewNotesFilterRequest: 0, sampleReviewNoteKey: '', sampleReviewNoteRequest: 0, sampleReviewNote: null, casePromptTrial: { key: '', requestId: 0, draftKey: '', savingKey: '', loading: false, saving: false, trials: [], message: '' }, errorBuckets: null, costReport: null, reviewQueueVariants: [], reviewQueueSaving: false, caseReruns: new Set(), promptRevision: { evaluationId: '', revisions: [], selectedCaseIds: new Set(), activeRevisionId: '', defaultRevisionId: '' }, sweepResult: null, sweepDraft: null, sweepPreview: null, sweepSelected: new Set(), sweepSort: { key: 'pass_rate', direction: 'desc' }, conversationResult: null, conversationDraft: null, editingCase: null, editorIsNew: false, datasetId: '', datasetSource: '', budgetData: { cases: [], evaluations: [] }, budgetRuns: new Set(), budgetTags: new Set() };
const draftKey = 'prompt-arena-variants-v1';
const conversationDraftKey = 'prompt-arena-conversation-variants-v1';
const sweepDraftKey = 'prompt-arena-sweep-v1';
const casePromptTrialDraftKey = 'prompt-arena-case-prompt-trial-v1';
const starterPrompt = '从这条记录中提取所需字段，只返回有效 JSON。\n\n记录：\n{{input.text}}';
const starterConversation = {
  candidates: [
    { name: '跨轮记忆', system_prompt: '在整个对话中跟踪用户偏好。后续更正视为当前偏好，并使用所有相关的先前信息。' },
    { name: '逐轮回答', system_prompt: '独立、简洁地回答每条用户消息。' },
  ],
  turns: [
    { user: '我在计划周末旅行。我喜欢安静的地方，每晚预算不超过 150 美元。', checks: [{ type: 'contains', value: '安静' }] },
    { user: '更正：每晚最高预算提高到 220 美元，但继续优先选择安静的地方。', checks: [{ type: 'contains', value: '220' }] },
    { user: '请推荐符合我当前偏好的住宿类型。', checks: [{ type: 'regex', pattern: '安静.*220|220.*安静', ignore_case: true }] },
  ],
};

function escapeHTML(value) {
  return String(value ?? '').replace(/[&<>"']/g, (character) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[character]);
}

function checkTypeLabel(type) {
  const labels = { exact: '精确匹配', contains: '包含', regex: '正则表达式', json_parse: '有效 JSON' };
  return labels[type] || type || '检查项';
}

function caseLabel(item) {
  return item.name || item.title || item.id || '案例';
}

function casePreview(item) {
  const text = typeof item.input === 'string' ? item.input : typeof item.input?.text === 'string' ? item.input.text : JSON.stringify(item.input ?? {});
  return text.replace(/\s+/g, ' ').slice(0, 76);
}

function defaultSweepSlots() {
  return [{
    name: 'tone',
    candidates: [
      { label: '简洁直接', value: '使用简洁、直接的语气。' },
      { label: '温和亲切', value: '使用温和、亲切的对话语气。' },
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
    return { name: index === 0 ? '基准' : '版本 B', template: source?.template || starterPrompt, templateName: source?.name || '' };
  });
}

function saveDraft() {
  state.variants = [...document.querySelectorAll('.variant-card')].map((card) => ({
    name: card.querySelector('.variant-name').value.trim(),
    template: card.querySelector('.variant-prompt').value,
    templateName: card.querySelector('.template-select').value,
    model: card.querySelector('.variant-model').value.trim(),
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
    host.innerHTML = '<span class="no-tags">暂无标签</span>';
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
    list.innerHTML = '<div class="empty-inline">配置的 JSONL 文件中没有找到案例。</div>';
    $('#case-count').textContent = '0';
    $('#case-selection-hint').textContent = '将回答保存为案例，开始构建此数据集。';
    renderTagFilter();
    return;
  }
  const visible = state.cases.filter((item) => matchesTagFilter(item));
  if (!visible.length) {
    list.innerHTML = '<div class="empty-inline">没有符合所选标签的案例。</div>';
    renderTagFilter();
    updateCaseSelection();
    return;
  }
  list.innerHTML = visible.map((item) => `
    <div class="case-option">
      <input id="case-${escapeHTML(item.id)}" type="checkbox" value="${escapeHTML(item.id)}" ${state.selected.has(item.id) ? 'checked' : ''}>
      <label for="case-${escapeHTML(item.id)}" class="case-option-copy"><strong>${escapeHTML(caseLabel(item))}${item.image ? ' · 图片题' : ''}</strong><small>${escapeHTML(casePreview(item))}</small>${item.tags?.length ? `<span class="case-tags">${item.tags.map((tag) => `<span class="tag-chip">${escapeHTML(tag)}</span>`).join('')}</span>` : ''}</label>
      <button class="edit-case text-button" type="button" data-case-id="${escapeHTML(item.id)}">编辑</button>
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
  const savedEvaluationId = select.value;
  const compareHost = $('#evaluation-compare-controls');
  const baselineSelect = $('#compare-baseline-evaluation');
  const candidateSelect = $('#compare-candidate-evaluation');
  const baselineId = baselineSelect.value;
  const candidateId = candidateSelect.value;
  const evaluations = [...state.evaluations].sort((a, b) => (b.created_at || '').localeCompare(a.created_at || ''));
  const evaluationOptions = evaluations.map((item) => {
    const date = item.created_at ? new Date(item.created_at).toLocaleString('zh-CN') : '时间未知';
    return `<option value="${escapeHTML(item.id)}">${escapeHTML(item.id)} · ${escapeHTML(date)} · ${Number(item.case_count || 0)} 个案例</option>`;
  }).join('');
  const comparisonOptions = `<option value="">选择运行…</option>${evaluationOptions}`;

  $('#blind-saved-evaluation').hidden = !savedEvaluationId;
  const reviewLink = $('#blind-review-saved');
  reviewLink.hidden = !savedEvaluationId;
  if (savedEvaluationId) reviewLink.href = `/blind-review?evaluation_id=${encodeURIComponent(savedEvaluationId)}`;
  const regressionReviewLink = $('#regression-review-saved');
  regressionReviewLink.hidden = !savedEvaluationId;
  if (savedEvaluationId) regressionReviewLink.href = `/regression-review.html?baseline_id=${encodeURIComponent(savedEvaluationId)}`;
  if (!evaluations.length) {
    host.hidden = true;
    compareHost.hidden = true;
    select.replaceChildren(new Option('选择已保存的评测…', ''));
    baselineSelect.replaceChildren(new Option('选择运行…', ''));
    candidateSelect.replaceChildren(new Option('选择运行…', ''));
    updateSavedEvaluationCompareControls();
    updateResultCompareLink();
    return;
  }
  host.hidden = false;
  select.innerHTML = `<option value="">选择已保存的评测…</option>${evaluationOptions}`;
  select.value = evaluations.some((item) => item.id === savedEvaluationId)
    ? savedEvaluationId
    : state.result?.id || evaluations[0].id;
  compareHost.hidden = false;
  baselineSelect.innerHTML = comparisonOptions;
  candidateSelect.innerHTML = comparisonOptions;
  candidateSelect.value = evaluations.some((item) => item.id === candidateId)
    ? candidateId
    : state.result?.id || select.value;
  baselineSelect.value = evaluations.some((item) => item.id === baselineId)
    ? baselineId
    : evaluations.find((item) => item.id !== candidateSelect.value)?.id || '';
  updateSavedEvaluationCompareControls();
  updateResultCompareLink();
}

function updateSavedEvaluationCompareControls() {
  const baselineId = $('#compare-baseline-evaluation').value;
  const candidateId = $('#compare-candidate-evaluation').value;
  $('#compare-saved-evaluations').disabled = !baselineId || !candidateId || baselineId === candidateId;
}

function updateResultCompareLink(result = state.result) {
  const link = $('#compare-result-link');
  const baselineSelect = $('#compare-baseline-evaluation');
  const baselineId = state.evaluations.some((item) => item.id === baselineSelect.value && item.id !== result?.id)
    ? baselineSelect.value
    : state.evaluations.find((item) => item.id !== result?.id)?.id || '';
  if (!result?.id || !baselineId) {
    link.hidden = true;
    link.href = '/experiment-compare.html';
    return;
  }

  const params = new URLSearchParams();
  params.set('baseline_id', baselineId);
  params.set('candidate_id', result.id);
  const baseline = evaluationForComparison(baselineId);
  const baselineVariant = comparisonVariantName(baseline, '');
  const selectedVariant = $('#scorecard-variant').value;
  const candidateVariant = comparisonVariantName(result, selectedVariant);
  if (baselineVariant) params.set('baseline_variant', baselineVariant);
  if (candidateVariant) params.set('candidate_variant', candidateVariant);
  link.hidden = false;
  link.href = `/experiment-compare.html?${params}`;
}

function evaluationForComparison(evaluationId) {
  if (state.result?.id === evaluationId) return state.result;
  return state.budgetData.evaluations.find((item) => item.id === evaluationId)
    || state.evaluations.find((item) => item.id === evaluationId && Array.isArray(item.variants));
}

function comparisonVariantName(evaluation, preferred = '') {
  const variants = Array.isArray(evaluation?.variants) ? evaluation.variants : [];
  return variants.find((variant) => variant.name === preferred)?.name || variants[0]?.name || '';
}

async function evaluationComparisonUrl(baselineId, candidateId, preferredVariants = {}) {
  if (!baselineId || !candidateId || baselineId === candidateId) throw new Error('请选择两次不同的已保存运行');
  const loadEvaluation = async (evaluationId) => evaluationForComparison(evaluationId)
    || await api(`/api/evaluations/${encodeURIComponent(evaluationId)}`);
  const [baseline, candidate] = await Promise.all([loadEvaluation(baselineId), loadEvaluation(candidateId)]);
  const baselineVariant = comparisonVariantName(baseline, preferredVariants.baseline || '');
  const candidateVariant = comparisonVariantName(candidate, preferredVariants.candidate || '');
  if (!baselineVariant || !candidateVariant) throw new Error('所选运行没有可对比的提示词版本');
  const params = new URLSearchParams({
    baseline_id: baselineId,
    candidate_id: candidateId,
    baseline_variant: baselineVariant,
    candidate_variant: candidateVariant,
  });
  return `/experiment-compare.html?${params}`;
}

function scorecardCalibrationLink(evaluationId, variantName, caseId, dimension) {
  const query = new URLSearchParams({
    evaluation_id: evaluationId,
    variant_name: variantName,
    case_id: caseId,
    return_evaluation: evaluationId,
    return_variant_name: variantName,
    return_case_id: caseId,
    return_dimension: dimension,
  });
  return `/judge-calibration.html?${query}`;
}

function scorecardReturnLink(evaluationId, variantName, caseId, dimension) {
  const params = new URLSearchParams({ evaluation: evaluationId, variant_name: variantName, case_id: caseId, dimension });
  return `/#${params}`;
}

function failureWorkbenchLink(evaluationId, category) {
  const params = new URLSearchParams({ evaluation: evaluationId });
  if (category) params.set('category', category);
  return `/failure-workbench.html?${params}`;
}

function renderErrorBuckets(data) {
  const host = $('#error-buckets-summary');
  const categories = Array.isArray(data?.categories) ? data.categories : [];
  const failureCount = Number(data?.failure_count || 0);
  const unassigned = categories.find((item) => item.name === '未分类');
  $('#error-buckets-meta').textContent = `本次评测共 ${failureCount} 条失败样本。按类型筛选后可直接生成下一轮数据集。`;
  $('#error-buckets-unassigned-link').href = failureWorkbenchLink(data.evaluation_id, '未分类');
  if (!failureCount) {
    host.innerHTML = '<p class="empty-inline">本次评测没有失败样本。</p>';
    return;
  }
  const assignedCategories = categories.filter((item) => item.name !== '未分类' && Number(item.count) > 0);
  host.innerHTML = `
    <p class="empty-inline">未分类 ${Number(unassigned?.count || 0)} 条；已分组 ${failureCount - Number(unassigned?.count || 0)} 条。</p>
    ${assignedCategories.length ? `<ul>${assignedCategories.map((item) => `<li><a class="text-button" href="${escapeHTML(failureWorkbenchLink(data.evaluation_id, item.name))}">${escapeHTML(item.name)} · ${Number(item.count)} 条，进入复盘 ›</a></li>`).join('')}</ul>` : '<p class="empty-inline">暂无已分组的失败样本。</p>'}`;
}

async function loadErrorBuckets(evaluationId) {
  const host = $('#error-buckets-summary');
  host.innerHTML = '<p class="loading-line">正在读取失败样本…</p>';
  $('#error-buckets-meta').textContent = '按失败回答分类，统计范围为本次评测。';
  $('#error-buckets-unassigned-link').href = failureWorkbenchLink(evaluationId, '未分类');
  try {
    const data = await api(`/api/error-buckets/evaluations/${encodeURIComponent(evaluationId)}`);
    if (state.result?.id !== evaluationId) return;
    state.errorBuckets = data;
    renderErrorBuckets(data);
  } catch (error) {
    if (state.result?.id !== evaluationId) return;
    state.errorBuckets = null;
    host.innerHTML = `<p class="empty-inline">无法读取失败问题类型：${escapeHTML(error.message)}</p>`;
  }
}

function renderTagAggregationBaselineOptions() {
  const select = $('#tag-aggregation-baseline');
  const currentId = state.result?.id || '';
  const options = state.evaluations
    .filter((evaluation) => evaluation.id && evaluation.id !== currentId)
    .sort((a, b) => String(b.created_at || '').localeCompare(String(a.created_at || '')));
  if (!options.some((evaluation) => evaluation.id === state.tagAggregationBaselineId)) {
    state.tagAggregationBaselineId = '';
  }
  select.innerHTML = `<option value="">不比较</option>${options.map((evaluation) => {
    const date = evaluation.created_at ? new Date(evaluation.created_at).toLocaleString('zh-CN') : '已保存评测';
    const label = `${date} · ${evaluation.case_count ?? evaluation.selected_case_ids?.length ?? 0} 个案例`;
    return `<option value="${escapeHTML(evaluation.id)}">${escapeHTML(label)}</option>`;
  }).join('')}`;
  select.value = state.tagAggregationBaselineId;
  select.disabled = options.length === 0;
}

function tagAggregationNumber(value, digits = 1) {
  if (value === null || value === undefined || value === '') return '—';
  const number = Number(value);
  return Number.isFinite(number) ? number.toFixed(digits) : '—';
}

function tagAggregationSigned(value, digits = 1) {
  if (value === null || value === undefined || value === '') return '—';
  const number = Number(value);
  if (!Number.isFinite(number)) return '—';
  const rounded = Number(number.toFixed(digits));
  return `${rounded > 0 ? '+' : ''}${rounded.toFixed(digits)}`;
}

function tagAggregationPercent(value) {
  const number = Number(value);
  return Number.isFinite(number) ? `${(number * 100).toFixed(1)}%` : '—';
}

function tagAggregationSummaryValue(summary, key, formatter = tagAggregationNumber) {
  if (!summary || Number(summary.sample_count || 0) <= 0 || summary[key] === null || summary[key] === undefined) return '—';
  return formatter(summary[key]);
}

function tagAggregationFailureCounts(summary) {
  return {
    executionErrors: Number(summary?.execution_error_samples || 0),
    judgmentFailures: Number(summary?.judging_failure_samples || 0),
  };
}

function updateTagAggregationExportLink() {
  const link = $('#tag-aggregation-export-csv');
  const evaluationId = state.tagAggregationEvaluationId;
  if (!evaluationId) {
    link.href = '#';
    link.setAttribute('aria-disabled', 'true');
    return;
  }
  const params = new URLSearchParams();
  if (state.tagAggregationBaselineId) params.set('baseline_id', state.tagAggregationBaselineId);
  if (state.tagAggregationModel) params.set('model', state.tagAggregationModel);
  if (state.tagAggregationTag) params.set('tag', state.tagAggregationTag);
  const query = params.toString();
  link.href = `/api/tagged-summary/evaluations/${encodeURIComponent(evaluationId)}/export.csv${query ? `?${query}` : ''}`;
  link.removeAttribute('aria-disabled');
}

function tagAggregationCaseLink(sample, group, side) {
  const caseId = sample?.case_id;
  if (!caseId) return '';
  const evaluationId = sample.evaluation_id || (side === 'baseline' ? state.tagAggregationBaselineId : state.tagAggregationEvaluationId);
  if (!evaluationId) return '';
  const variantName = sample.variant_name || group.variant_name || '';
  const params = new URLSearchParams({ evaluation: evaluationId, variant_name: variantName, case_id: caseId });
  const resultUrl = `/#${params}`;
  const resultLabel = sample.passed === false ? '失败' : sample.passed === true ? '通过' : '查看';
  const score = sample.score === null || sample.score === undefined ? '' : ` · ${tagAggregationNumber(sample.score)} 分`;
  return `<li><a class="tag-aggregation-inspect" href="${escapeHTML(resultUrl)}" data-case-id="${escapeHTML(caseId)}"><strong>${escapeHTML(caseId)}</strong><span>${resultLabel}${score} ›</span></a></li>`;
}

function renderTagAggregationCaseList(group, side) {
  const cases = Array.isArray(group?.[side]?.cases) ? group[side].cases : [];
  const links = cases.map((sample) => tagAggregationCaseLink(sample, group, side)).filter(Boolean);
  if (!links.length) return '<span class="tag-aggregation-no-cases">暂无案例</span>';
  const label = side === 'baseline' ? '对比评测' : '当前评测';
  return `<details class="tag-aggregation-case-details"><summary>${label} · 查看 ${links.length} 个案例</summary><ul>${links.join('')}</ul></details>`;
}

function tagAggregationDeltaStatus(change) {
  const values = [change?.score_delta, change?.pass_rate_delta, change?.failed_samples_delta]
    .map((value, index) => {
      if (value === null || value === undefined || value === '') return null;
      const number = Number(value);
      return Number.isFinite(number) ? (index === 2 ? -number : number) : null;
    }).filter((value) => value !== null && value !== 0);
  if (!values.length) return 'neutral';
  if (values.some((value) => value > 0) && values.some((value) => value < 0)) return 'mixed';
  return values[0] > 0 ? 'positive' : 'negative';
}

function renderTagAggregation(data = state.tagAggregation) {
  const host = $('#tag-aggregation-content');
  const groups = Array.isArray(data?.groups) ? data.groups : [];
  const models = [...new Set(groups.map((group) => group.model).filter(Boolean))].sort((a, b) => String(a).localeCompare(String(b), 'zh-CN'));
  const tags = [...new Set(groups.map((group) => group.tag).filter(Boolean))].sort((a, b) => String(a).localeCompare(String(b), 'zh-CN'));
  const modelSelect = $('#tag-aggregation-model');
  const tagSelect = $('#tag-aggregation-tag');
  if (!models.includes(state.tagAggregationModel)) state.tagAggregationModel = '';
  if (!tags.includes(state.tagAggregationTag)) state.tagAggregationTag = '';
  modelSelect.innerHTML = `<option value="">全部模型</option>${models.map((model) => `<option value="${escapeHTML(model)}">${escapeHTML(model)}</option>`).join('')}`;
  tagSelect.innerHTML = `<option value="">全部场景</option>${tags.map((tag) => `<option value="${escapeHTML(tag)}">${escapeHTML(tag)}</option>`).join('')}`;
  modelSelect.value = state.tagAggregationModel;
  tagSelect.value = state.tagAggregationTag;
  modelSelect.disabled = models.length === 0;
  tagSelect.disabled = tags.length === 0;
  updateTagAggregationExportLink();

  const unclassifiedFailures = groups
    .filter((group) => group.tag === '未分类')
    .reduce((total, group) => total + Number(group.current?.failed_samples || 0), 0);
  $('#tag-aggregation-notice').innerHTML = unclassifiedFailures
    ? `未分类失败案例 ${unclassifiedFailures} 条，选择“未分类”查看案例。 <button class="tag-aggregation-show-unclassified" type="button" data-tag="未分类">查看未分类 ›</button>`
    : '未发现未分类失败案例。';
  $('#tag-aggregation-notice').classList.toggle('has-unclassified-failures', unclassifiedFailures > 0);
  $('#tag-aggregation-notice').querySelector('.tag-aggregation-show-unclassified')?.addEventListener('click', () => {
    state.tagAggregationModel = '';
    state.tagAggregationTag = '未分类';
    renderTagAggregation(data);
  });

  if (!groups.length) {
    host.innerHTML = '<p class="tag-aggregation-empty">样本尚无业务场景，无法按业务场景汇总。</p>';
    return;
  }
  const visible = groups.filter((group) => (!state.tagAggregationModel || group.model === state.tagAggregationModel)
    && (!state.tagAggregationTag || group.tag === state.tagAggregationTag));
  if (!visible.length) {
    host.innerHTML = '<p class="tag-aggregation-empty">没有符合所选模型和业务场景的汇总。</p>';
    return;
  }
  const hasBaseline = Boolean(state.tagAggregationBaselineId);
  const rows = visible.map((group) => {
    const current = group.current || {};
    const baseline = group.baseline || {};
    const change = group.change || {};
    const status = tagAggregationDeltaStatus(change);
    const currentFailures = tagAggregationFailureCounts(current);
    const baselineFailures = tagAggregationFailureCounts(baseline);
    const passRateDelta = change.pass_rate_delta === null || change.pass_rate_delta === undefined || change.pass_rate_delta === ''
      ? '—' : Number.isFinite(Number(change.pass_rate_delta))
        ? `${tagAggregationSigned(Number(change.pass_rate_delta) * 100)} 个百分点` : '—';
    const changeText = hasBaseline
      ? `<span class="tag-aggregation-delta ${status}"><span>评分 ${tagAggregationSigned(change.score_delta)}</span><span>通过率 ${passRateDelta}</span><span>失败 ${tagAggregationSigned(change.failed_samples_delta, 0)}</span></span>`
      : '<span class="tag-aggregation-unavailable">未选择对比评测</span>';
    return `<tr data-model="${escapeHTML(group.model)}" data-tag="${escapeHTML(group.tag)}">
      <td><strong>${escapeHTML(group.model || '未知模型')}</strong></td>
      <td>${escapeHTML(group.variant_name || '未命名版本')}</td>
      <td><button class="tag-aggregation-tag" type="button" data-tag="${escapeHTML(group.tag || '未分类')}" aria-label="筛选场景：${escapeHTML(group.tag || '未分类')}">${escapeHTML(group.tag || '未分类')}</button></td>
      <td><strong>${tagAggregationSummaryValue(current, 'score')}</strong><small> / 100 分</small></td>
      <td>${tagAggregationSummaryValue(current, 'pass_rate', tagAggregationPercent)}</td>
      <td><strong>${current.sample_count ? Number(current.sample_count) : '—'} 条 · 通过 ${current.sample_count ? Number(current.passed_samples || 0) : '—'}</strong><small>判分失败 ${current.sample_count ? currentFailures.judgmentFailures : '—'} · 执行错误 ${current.sample_count ? currentFailures.executionErrors : '—'}</small></td>
      <td>${hasBaseline ? `<strong>${tagAggregationSummaryValue(baseline, 'score')}</strong><small> / 100 分</small>` : '—'}</td>
      <td>${hasBaseline ? tagAggregationSummaryValue(baseline, 'pass_rate', tagAggregationPercent) : '—'}</td>
      <td>${hasBaseline ? `<strong>${baseline.sample_count ? Number(baseline.sample_count) : '—'} 条 · 通过 ${baseline.sample_count ? Number(baseline.passed_samples || 0) : '—'}</strong><small>判分失败 ${baseline.sample_count ? baselineFailures.judgmentFailures : '—'} · 执行错误 ${baseline.sample_count ? baselineFailures.executionErrors : '—'}</small>` : '—'}</td>
      <td>${changeText}</td>
      <td class="tag-aggregation-cases"><div>${renderTagAggregationCaseList(group, 'current')}${hasBaseline ? renderTagAggregationCaseList(group, 'baseline') : ''}</div></td>
    </tr>`;
  }).join('');
  host.innerHTML = `<div class="tag-aggregation-table-wrap"><table class="tag-aggregation-table"><thead><tr>
    <th>模型</th><th>版本</th><th>业务场景</th><th>当前评分</th><th>当前通过率</th><th>当前案例统计</th><th>对比评分</th><th>对比通过率</th><th>对比案例统计</th><th>变化</th><th>案例</th>
  </tr></thead><tbody id="tag-aggregation-rows">${rows}</tbody></table></div>`;
  host.querySelectorAll('.tag-aggregation-tag').forEach((button) => {
    button.addEventListener('click', () => {
      state.tagAggregationTag = button.dataset.tag || '';
      renderTagAggregation(data);
    });
  });
}

async function loadTagAggregation(evaluationId) {
  state.tagAggregationEvaluationId = evaluationId || '';
  updateTagAggregationExportLink();
  renderTagAggregationBaselineOptions();
  const requestId = ++state.tagAggregationRequest;
  if (!evaluationId) {
    state.tagAggregation = null;
    renderTagAggregation(null);
    return;
  }
  const params = new URLSearchParams();
  if (state.tagAggregationBaselineId) params.set('baseline_id', state.tagAggregationBaselineId);
  $('#tag-aggregation-content').innerHTML = '<p class="loading-line">正在汇总业务场景与模型…</p>';
  try {
    const query = params.toString();
    const data = await api(`/api/tagged-summary/evaluations/${encodeURIComponent(evaluationId)}${query ? `?${query}` : ''}`);
    if (requestId !== state.tagAggregationRequest || state.result?.id !== evaluationId) return;
    state.tagAggregation = data;
    renderTagAggregation(data);
  } catch (error) {
    if (requestId !== state.tagAggregationRequest || state.result?.id !== evaluationId) return;
    state.tagAggregation = null;
    $('#tag-aggregation-content').innerHTML = `<p class="tag-aggregation-error">无法载入业务场景与模型汇总：${escapeHTML(error.message)}</p>`;
  }
}

function renderScorecard(data) {
  const host = $('#scorecard-content');
  if (!data) {
    host.innerHTML = '<p class="scorecard-empty">暂无可汇总的样本评分。</p>';
    return;
  }
  const overall = data.overall || {};
  const dimensions = Array.isArray(data.dimensions) ? data.dimensions : [];
  const samples = Array.isArray(data.samples) ? data.samples : [];
  if (!dimensions.some((item) => item.name === state.scorecardDimension)) {
    state.scorecardDimension = dimensions[0]?.name || '';
  }
  const selectedDimension = dimensions.find((item) => item.name === state.scorecardDimension);
  const percent = (value) => `${(Number(value || 0) * 100).toFixed(1)}%`;
  const dimensionCards = dimensions.map((dimension) => `
    <button class="scorecard-dimension" type="button" data-scorecard-dimension="${escapeHTML(dimension.name)}" aria-pressed="${dimension.name === state.scorecardDimension}">
      <span class="scorecard-dimension-head"><strong>${escapeHTML(dimension.name)}</strong><span>${dimension.sample_count} 个样本</span></span>
      <span class="scorecard-meter" role="img" aria-label="得分 ${dimension.score} 分，共 100 分"><span style="width:${Math.max(0, Math.min(100, Number(dimension.score) || 0))}%"></span></span>
      <span class="scorecard-dimension-meta"><strong>${dimension.score} 分</strong><span>通过 ${percent(dimension.pass_rate)} · ${dimension.passed_samples} 通过 · ${dimension.failed_samples} 失败</span></span>
      <span class="scorecard-dimension-meta"><span>${dimension.reviewed_samples} 个样本含人工结论</span><span>查看样本 ›</span></span>
    </button>`).join('');
  const dimensionSamples = selectedDimension
    ? samples.filter((sample) => (sample.tags || []).includes(selectedDimension.name))
    : [];
  const representative = selectedDimension?.representative_failures || [];
  const representativeIds = new Set(representative.map((sample) => sample.case_id));
  host.innerHTML = `
    <div class="scorecard-overview">
      <div class="scorecard-total"><span>综合得分</span><strong>${overall.score ?? 0}<small> / 100</small></strong><span>${percent(overall.pass_rate)} 通过率</span></div>
      <div class="scorecard-stat"><strong>${overall.sample_count ?? 0}</strong><span>评测样本</span></div>
      <div class="scorecard-stat"><strong>${overall.passed_samples ?? 0} / ${overall.failed_samples ?? 0}</strong><span>通过 / 未通过</span></div>
      <div class="scorecard-stat"><strong>${overall.reviewed_samples ?? 0}</strong><span>已人工复核样本</span></div>
    </div>
    ${dimensions.length ? `<div class="scorecard-dimensions" aria-label="能力维度">${dimensionCards}</div>` : '<p class="scorecard-empty">样本尚无标签，无法汇总能力维度。</p>'}
    ${selectedDimension ? `<section class="scorecard-sample-section" aria-label="${escapeHTML(selectedDimension.name)}维度样本">
      <div class="scorecard-sample-heading"><div><h4>${escapeHTML(selectedDimension.name)} · ${selectedDimension.sample_count} 个样本</h4><p>${representative.length ? `代表性失败项 ${representative.length} 个` : '当前维度没有失败样本'}</p></div><a href="${escapeHTML(scorecardReturnLink(data.evaluation_id, data.variant_name, representative[0]?.case_id || dimensionSamples[0]?.case_id || '', selectedDimension.name))}" class="text-button">打开当前维度与样本</a></div>
      ${dimensionSamples.length ? `<div class="scorecard-samples">${renderScorecardSamples(dimensionSamples, representativeIds, data, selectedDimension.name)}</div>` : '<p class="scorecard-empty">此维度没有关联样本。</p>'}
    </section>` : ''}`;
  host.querySelectorAll('[data-scorecard-dimension]').forEach((button) => button.addEventListener('click', () => {
    state.scorecardDimension = button.dataset.scorecardDimension;
    renderScorecard(state.scorecard);
    const dimension = state.scorecard.dimensions.find((item) => item.name === state.scorecardDimension);
    const sample = dimension?.representative_failures?.[0] || samples.find((item) => (item.tags || []).includes(state.scorecardDimension));
    if (sample) inspectScorecardSample(sample.case_id, state.scorecardDimension);
  }));
  host.querySelectorAll('.scorecard-inspect').forEach((button) => button.addEventListener('click', () => inspectScorecardSample(button.dataset.caseId, selectedDimension?.name || '')));
}

function renderScorecardSamples(samples, representativeIds, data, dimension) {
  return samples.map((sample) => {
    const failedChecks = (sample.failed_checks || []).map((check) => {
      const criterion = check.criterion || {};
      return criterion.description || criterion.name || criterion.prompt || criterion.type || `评分项 ${Number(check.check_index) + 1}`;
    });
    const reviewHref = scorecardCalibrationLink(data.evaluation_id, data.variant_name, sample.case_id, dimension);
    return `<article class="scorecard-sample" data-passed="${sample.passed}">
      <div class="scorecard-sample-copy"><strong>${escapeHTML(sample.case_id)}${representativeIds.has(sample.case_id) ? ' · 代表性失败' : ''}</strong><span>${sample.score} 分 · ${sample.passed ? '通过' : '未通过'}${sample.reviewed_check_count ? ` · 已人工复核 ${sample.reviewed_check_count} 项` : ''}</span>
        ${sample.error_category ? `<a class="scorecard-category" href="${escapeHTML(failureWorkbenchLink(data.evaluation_id, sample.error_category))}">错误分组：${escapeHTML(sample.error_category)} ›</a>` : ''}
        ${failedChecks.length ? `<small>未通过：${failedChecks.map(escapeHTML).join('、')}</small>` : sample.error ? `<small>运行错误：${escapeHTML(sample.error)}</small>` : ''}
      </div>
      <div class="scorecard-sample-actions"><button class="text-button scorecard-inspect" type="button" data-case-id="${escapeHTML(sample.case_id)}">查看回答</button><a class="text-button" href="${escapeHTML(reviewHref)}">人工复核</a></div>
    </article>`;
  }).join('');
}

function inspectScorecardSample(caseId, dimension = '') {
  if (!state.result || !caseId) return;
  if ($('#inspect-failures').checked) $('#inspect-failures').checked = false;
  renderInspectCases();
  if ([...$('#inspect-case').options].some((option) => option.value === caseId)) {
    $('#inspect-case').value = caseId;
    renderAnswers();
  }
  const params = new URLSearchParams({ evaluation: state.result.id, variant_name: $('#scorecard-variant').value, case_id: caseId, dimension });
  history.replaceState({}, '', `${location.pathname}${location.search}#${params}`);
  $('#answer-grid').scrollIntoView({ behavior: 'smooth', block: 'start' });
}

async function loadExperimentScorecard(evaluationId, preferredVariant = '') {
  const select = $('#scorecard-variant');
  const variants = state.result?.variants || [];
  const requestedVariant = preferredVariant && variants.some((variant) => variant.name === preferredVariant)
    ? preferredVariant : select.value && variants.some((variant) => variant.name === select.value) ? select.value : variants[0]?.name || '';
  select.innerHTML = variants.map((variant) => `<option value="${escapeHTML(variant.name)}">${escapeHTML(variant.name || '未命名版本')}</option>`).join('');
  select.disabled = variants.length === 0;
  select.value = requestedVariant;
  updateResultCompareLink();
  loadFailureClusters(evaluationId, requestedVariant);
  const requestId = ++state.scorecardRequest;
  if (!requestedVariant) {
    state.scorecard = null;
    renderScorecard(null);
    return;
  }
  $('#scorecard-content').innerHTML = '<p class="loading-line">正在汇总样本评分…</p>';
  try {
    const data = await api(`/api/experiment-scorecards/evaluations/${encodeURIComponent(evaluationId)}?variant_name=${encodeURIComponent(requestedVariant)}`);
    if (requestId !== state.scorecardRequest || state.result?.id !== evaluationId) return;
    state.scorecard = data;
    renderScorecard(data);
  } catch (error) {
    if (requestId !== state.scorecardRequest) return;
    state.scorecard = null;
    $('#scorecard-content').innerHTML = `<p class="scorecard-error">无法载入得分卡：${escapeHTML(error.message)}</p>`;
  }
}

async function loadFailureClusters(evaluationId, variantName) {
  const host = $('#failure-clusters-content');
  const requestId = ++state.failureClustersRequest;
  if (!evaluationId || !variantName) {
    $('#failure-clusters-variant').textContent = '当前版本';
    host.innerHTML = '<p class="failure-clusters-empty">没有可供分组的提示词版本。</p>';
    return;
  }
  $('#failure-clusters-variant').textContent = variantName;
  host.innerHTML = '<p class="loading-line">正在整理失败原因…</p>';
  host.setAttribute('aria-busy', 'true');
  try {
    const query = new URLSearchParams({ variant_name: variantName });
    const data = await api(`/api/evaluations/${encodeURIComponent(evaluationId)}/failure-clusters?${query}`);
    if (requestId !== state.failureClustersRequest || state.result?.id !== evaluationId || $('#scorecard-variant').value !== variantName) return;
    renderFailureClusters(data, variantName);
  } catch (error) {
    if (requestId !== state.failureClustersRequest || state.result?.id !== evaluationId || $('#scorecard-variant').value !== variantName) return;
    host.innerHTML = `<p class="failure-clusters-error">无法载入失败原因分组：${escapeHTML(error.message)}</p>`;
  } finally {
    if (requestId === state.failureClustersRequest) host.removeAttribute('aria-busy');
  }
}

function renderFailureClusters(data, variantName) {
  const host = $('#failure-clusters-content');
  const groups = Array.isArray(data.groups) ? data.groups : [];
  if (!groups.length) {
    host.innerHTML = '<p class="failure-clusters-empty">此版本没有未通过的检查项或模型调用错误。</p>';
    return;
  }
  host.innerHTML = `<div class="failure-clusters-summary">${Number(data.failure_count || 0)} 次失败 · ${Number(data.group_count || groups.length)} 类原因 · ${escapeHTML(variantName)}</div>
    <div class="failure-cluster-list">${groups.map((group) => {
      const examples = Array.isArray(group.examples) ? group.examples : [];
      const count = Number(group.count || 0);
      return `<details class="failure-cluster-group">
        <summary><strong>${escapeHTML(group.label || group.reason || '未分类')}</strong><span>${count} 次${count > examples.length ? ` · 展示 ${examples.length} 个代表案例` : ''}</span></summary>
        <div class="failure-cluster-examples">${examples.length ? examples.map((example) => {
          const row = example.row && typeof example.row === 'object' ? example.row : {};
          const checks = Array.isArray(example.checks) ? example.checks : Array.isArray(row.checks) ? row.checks : [];
          const failedCheck = example.check && typeof example.check === 'object' ? example.check : null;
          const caseId = row.case_id || '未命名案例';
          const checkDetail = failedCheck?.detail || failedCheck?.reason || '';
          const score = rowScorePercentage(row);
          const input = typeof row.input === 'string' ? row.input : JSON.stringify(row.input ?? null, null, 2);
          return `<article class="failure-cluster-example">
            <div class="failure-cluster-example-heading"><strong>${escapeHTML(caseId)}</strong><span class="failure-cluster-score">评分：${score === null ? '未评分' : `${score.toFixed(1)} / 100`}</span><button class="text-button failure-cluster-inspect" type="button" data-case-id="${escapeHTML(row.case_id || '')}" data-variant="${escapeHTML(example.variant_name || variantName)}" ${row.case_id ? '' : 'disabled'}>打开检查回答</button></div>
            ${failedCheck ? `<p class="failure-cluster-reason">${escapeHTML(checkTypeLabel(failedCheck.type))}${checkDetail ? `：${escapeHTML(checkDetail)}` : ''}</p>` : ''}
            <details class="failure-cluster-raw"><summary>样例输入、回答与完整检查</summary>
              ${row.input !== undefined ? `<div class="failure-cluster-field"><strong>案例输入</strong><pre>${escapeHTML(input)}</pre></div>` : ''}
              ${row.error ? `<div class="failure-cluster-field"><strong>模型调用错误</strong><pre>${escapeHTML(row.error)}</pre></div>` : ''}
              ${row.response !== undefined ? `<div class="failure-cluster-field"><strong>模型回答</strong><pre>${escapeHTML(row.response)}</pre></div>` : ''}
              ${checks.length ? `<div class="failure-cluster-field"><strong>检查结果</strong><ul>${checks.map((check) => `<li class="${check?.passed === false ? 'failed' : ''}">${escapeHTML(checkTypeLabel(check?.type))}${check?.detail || check?.reason ? `：${escapeHTML(check.detail || check.reason)}` : ''}${check?.passed === false ? ' · 未通过' : check?.passed === true ? ' · 通过' : ''}</li>`).join('')}</ul></div>` : ''}
              <details class="failure-cluster-raw-record"><summary>查看完整原始记录</summary><pre>${escapeHTML(JSON.stringify(row, null, 2))}</pre></details>
            </details>
          </article>`;
        }).join('') : '<p class="failure-clusters-empty">此原因暂未返回样例。</p>'}</div>
      </details>`;
    }).join('')}</div>`;
  host.querySelectorAll('.failure-cluster-inspect:not(:disabled)').forEach((button) => button.addEventListener('click', () => {
    inspectFailureClusterSample(button.dataset.caseId, button.dataset.variant);
  }));
}

function inspectFailureClusterSample(caseId, variantName) {
  if (!state.result || !caseId || !variantName) return;
  state.inspectTagFilter.clear();
  state.inspectTagMatch = 'any';
  $('#inspect-tag-match').value = 'any';
  $('#inspect-failures').checked = false;
  $('#inspect-score-min').value = '';
  $('#inspect-score-max').value = '';
  renderInspectCases();
  if (![...$('#inspect-case').options].some((option) => option.value === caseId)) return;
  $('#inspect-case').value = caseId;
  renderAnswers();
  const params = new URLSearchParams(location.hash.replace(/^#/, ''));
  params.set('evaluation', state.result.id);
  params.set('variant_name', variantName);
  params.set('case_id', caseId);
  params.delete('dimension');
  history.replaceState({}, '', `${location.pathname}${location.search}#${params}`);
  $('#answer-grid').scrollIntoView({ behavior: 'smooth', block: 'start' });
}

async function openEvaluation(evaluationId, caseId = '', variantName = '') {
  if (!evaluationId) return;
  $('#setup-error').hidden = true;
  const savedParams = new URLSearchParams(location.hash.replace(/^#/, ''));
  const dimension = savedParams.get('dimension') || '';
  try {
    const result = await api(`/api/evaluations/${encodeURIComponent(evaluationId)}`);
    renderResult(result);
    await loadExperimentScorecard(result.id, variantName);
    if (dimension && state.scorecard?.dimensions?.some((item) => item.name === dimension)) {
      state.scorecardDimension = dimension;
      renderScorecard(state.scorecard);
    }
    if (caseId && [...$('#inspect-case').options].some((option) => option.value === caseId)) {
      $('#inspect-case').value = caseId;
      renderAnswers();
      const params = new URLSearchParams({ evaluation: result.id, ...(variantName ? { variant_name: variantName } : {}), ...(dimension ? { dimension } : {}), ...(savedParams.get('baseline') ? { baseline: savedParams.get('baseline') } : {}), ...(savedParams.get('candidate') ? { candidate: savedParams.get('candidate') } : {}), case_id: caseId });
      copyRerunSourceParams(params, savedParams);
      history.replaceState({}, '', `${location.pathname}${location.search}#${params}`);
    }
    if (state.activeBaseline && result.id !== baselineSourceEvaluationId(state.activeBaseline)) {
      await loadBaselineComparison(result.id);
    }
    $('#results-section').scrollIntoView({ behavior: 'smooth', block: 'start' });
  } catch (error) {
    showError(`无法打开已保存的评测：${error.message}`);
  }
}

function copyRerunSourceParams(target, source) {
  ['source_evaluation_id', 'source_case_id', 'source_variant_name'].forEach((key) => {
    const value = source.get(key);
    if (value) target.set(key, value);
  });
}

function renderBaselineList(selectedId = '') {
  const active = state.baselines.filter((baseline) => !baseline.archived);
  const host = $('#baseline-controls');
  const select = $('#saved-baseline');
  host.hidden = active.length === 0;
  select.innerHTML = `<option value="">选择基准…</option>${active.map((baseline) => {
    const date = baseline.created_at ? new Date(baseline.created_at).toLocaleDateString('zh-CN') : '已保存';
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
  $('#rerun-variant').innerHTML = drafts.map((variant, index) => `<option value="${index}">${escapeHTML(variant.name || `版本 ${index + 1}`)}</option>`).join('');
  $('#baseline-rerun').hidden = !state.activeBaseline;
  if (state.activeBaseline) {
    $('#baseline-active').textContent = `当前基准：${state.activeBaseline.name} · ${state.activeBaseline.case_count ?? state.activeBaseline.cases?.length ?? 0} 个案例`;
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
      $('#comparison-meta').textContent = '使用提示词或模型重新运行此基准，即可创建版本对比。';
    }
    $('#baseline-rerun').scrollIntoView({ behavior: 'smooth', block: 'center' });
  } catch (error) {
    showError(`无法打开基准：${error.message}`);
  }
}

async function createBaseline() {
  if (!state.result) return;
  const name = $('#baseline-name').value.trim();
  const variantName = $('#baseline-source-variant').value;
  if (!name) return showError('请先为此基准命名。');
  try {
    const baseline = await api('/api/baselines', { method: 'POST', body: JSON.stringify({ name, evaluation_id: state.result.id, variant_name: variantName }) });
    await refreshBaselines(baseline.id);
    await openBaseline(baseline.id);
    $('#baseline-name').value = '';
  } catch (error) {
    showError(`无法保存基准：${error.message}`);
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
    showError(`无法归档基准：${error.message}`);
  }
}

async function rerunBaseline() {
  if (!state.activeBaseline) return;
  const drafts = state.variants.length ? state.variants : loadDraft();
  const variant = drafts[Number($('#rerun-variant').value)] || drafts[0];
  if (!variant?.name || !variant?.template) return showError('请选择包含名称和模板的提示词，以重新运行基准。');
  const model = $('#rerun-model').value.trim() || null;
  $('#rerun-baseline').disabled = true;
  $('#progress-wrap').hidden = false;
  $('#progress-label').textContent = `正在使用“${variant.name}”重新运行 ${state.activeBaseline.case_count ?? state.activeBaseline.cases?.length ?? '基准'} 个案例…`;
  try {
    const result = await api(`/api/baselines/${encodeURIComponent(state.activeBaseline.id)}/rerun`, { method: 'POST', body: JSON.stringify({ variant, model }) });
    renderResult(result);
    await loadBaselineComparison(result.id, variant.name);
    $('#results-section').scrollIntoView({ behavior: 'smooth', block: 'start' });
  } catch (error) {
    showError(`基准重新运行未能完成：${error.message}`);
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
    showError(`无法对比基准：${error.message}`);
  }
}

function scoreDeltaLabel(value) {
  const delta = Number(value || 0);
  const points = Math.abs(delta) <= 1 ? delta * 100 : delta;
  return `${points > 0 ? '+' : ''}${points.toFixed(0)} 个百分点`;
}

function renderBaselineComparison() {
  const comparison = state.comparison;
  if (!comparison) return;
  const counts = comparison.counts || {};
  const total = counts.total ?? comparison.cases?.length ?? 0;
  const passDelta = Number(comparison.pass_rate_delta || 0);
  const sourceName = comparison.baseline?.name || state.activeBaseline?.name || '基准';
  const candidateName = comparison.candidate?.variant_name || comparison.candidate?.variant || '候选评测';
  $('#comparison-meta').textContent = `${sourceName} → ${candidateName} · ${total} 个基准案例`;
  $('#comparison-summary').innerHTML = `
    <div><strong>${counts.regressions ?? 0}</strong><span>退步</span></div>
    <div><strong>${counts.improvements ?? 0}</strong><span>提升</span></div>
    <div><strong>${counts.unchanged ?? 0}</strong><span>不变</span></div>
    <div><strong>${displayRate(comparison.baseline_pass_rate)}</strong><span>基准通过率</span></div>
    <div><strong>${displayRate(comparison.candidate_pass_rate)}</strong><span>候选通过率</span></div>
    <div><strong class="${passDelta < 0 ? 'negative' : passDelta > 0 ? 'positive' : ''}">${scoreDeltaLabel(passDelta)}</strong><span>通过率变化</span></div>`;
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
      <div class="comparison-case-head"><strong>${escapeHTML(item.case_id)}</strong><span class="change-pill ${escapeHTML(status)}">${status === 'regression' ? '退步' : status === 'improvement' ? '提升' : '不变'}</span><span class="score-change">得分 ${scoreDeltaLabel(item.score_delta)} · ${Number(item.base_score ?? 0).toFixed(2)} → ${Number(item.candidate_score ?? 0).toFixed(2)}</span></div>
      <div class="change-labels"><span class="${basePassed ? 'pass-text' : 'fail-text'}">基准：${basePassed ? '通过' : '未通过'}</span><span class="${candidatePassed ? 'pass-text' : 'fail-text'}">候选：${candidatePassed ? '通过' : '未通过'}</span><span>${item.answer_changed ? '回答已更改' : '回答未更改'}</span><span>${item.label_changed ? '通过状态已更改' : '通过状态未更改'}</span></div>
      <details><summary>对比回答</summary><div class="answer-diff"><div><strong>基准答案</strong><pre>${escapeHTML(item.base_response ?? '')}</pre></div><div><strong>候选答案</strong><pre>${escapeHTML(item.candidate_response ?? '')}</pre></div></div></details>
    </article>`;
  }).join('') : '<p class="empty-inline">没有符合这些筛选条件的案例。</p>';
}

function updateCaseSelection() {
  const visible = state.cases.filter((item) => matchesTagFilter(item));
  const selected = visible.filter((item) => state.selected.has(item.id)).length;
  const tagCount = state.tagFilter.size ? `（标签：${[...state.tagFilter].join('、')}）` : '';
  $('#case-selection-hint').textContent = `已选 ${selected} 个${tagCount} · 当前显示 ${visible.length} / 共 ${state.cases.length} 个案例`;
  $('#toggle-cases').textContent = visible.length && selected === visible.length ? '取消当前选择' : '选择当前显示项';
  const sweepCaseCount = $('#sweep-case-count');
  if (sweepCaseCount) sweepCaseCount.textContent = `提示词评测中已选 ${selected} 个案例`;
  if (state.sweepPreview) invalidateSweepPreview();
}

function renderVariants(variants = state.variants) {
  const host = $('#variants');
  host.innerHTML = variants.map((variant, index) => {
    const choices = ['<option value="">自定义提示词</option>', ...state.templates.map((item) => `<option value="${escapeHTML(item.name)}" ${variant.templateName === item.name ? 'selected' : ''}>${escapeHTML(item.name)}</option>`)].join('');
    return `<article class="variant-card">
      <div class="variant-top"><span class="variant-index">${String(index + 1).padStart(2, '0')}</span><input class="variant-name" aria-label="版本 ${index + 1} 名称" maxlength="80" value="${escapeHTML(variant.name || `版本 ${index + 1}`)}"><button class="remove-variant" type="button" aria-label="移除版本" title="移除版本">×</button></div>
      <label class="variant-model-label">模型 <input class="variant-model" aria-label="版本 ${index + 1} 使用的模型" value="${escapeHTML(variant.model || '')}" placeholder="默认：${escapeHTML(state.config.model || '配置模型')}"></label>
      <label class="template-label">可复用模板 <select class="template-select" aria-label="选择可复用模板">${choices}</select></label>
      <textarea class="variant-prompt" aria-label="提示词模板" spellcheck="false">${escapeHTML(variant.template || '')}</textarea>
      <p class="prompt-hint">使用 <code>{{input.text}}</code> 插入案例内容。</p>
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
  select.innerHTML = `<option value="custom">自定义提示词</option>${state.templates.map((item, index) => `<option value="template-${index}">${escapeHTML(item.name)}</option>`).join('')}`;
  select.value = matchingTemplate >= 0 ? `template-${matchingTemplate}` : 'custom';
}

function renderSweepSlots(slots = state.sweepDraft.slots) {
  state.sweepDraft.slots = slots;
  $('#sweep-slots').innerHTML = slots.map((slot, slotIndex) => `
    <article class="sweep-slot" data-slot-index="${slotIndex}" data-marker-name="${escapeHTML(slot.name || '')}">
      <div class="sweep-slot-top"><label for="sweep-slot-name-${slotIndex}">槽位</label><input class="sweep-slot-name" id="sweep-slot-name-${slotIndex}" maxlength="48" placeholder="例如：语气" value="${escapeHTML(slot.name || '')}"><button class="sweep-slot-remove" type="button" data-slot-index="${slotIndex}">删除</button></div>
      <div class="sweep-candidates">${slot.candidates.map((candidate, candidateIndex) => `
        <div class="sweep-candidate" data-candidate-index="${candidateIndex}">
          <input class="sweep-candidate-label" aria-label="槽位 ${slotIndex + 1} 候选项 ${candidateIndex + 1} 名称" maxlength="60" placeholder="选项名称" value="${escapeHTML(candidate.label || '')}">
          <textarea class="sweep-candidate-value" aria-label="槽位 ${slotIndex + 1} 候选项 ${candidateIndex + 1} 内容" spellcheck="false" placeholder="要插入提示词的措辞">${escapeHTML(candidate.value || '')}</textarea>
          <button class="sweep-candidate-remove" type="button" data-slot-index="${slotIndex}" data-candidate-index="${candidateIndex}" aria-label="删除候选项">×</button>
        </div>`).join('')}
      </div>
      <div class="sweep-slot-footer"><button class="text-button add-sweep-candidate" type="button" data-slot-index="${slotIndex}">＋ 添加候选项</button></div>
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
  if (!draft.template.trim()) return '请填写基础提示词模板。';
  if (!draft.slots.length) return '请至少添加一个命名槽位。';
  const names = draft.slots.map((slot) => slot.name);
  if (names.some((name) => !/^[A-Za-z_][A-Za-z0-9_-]*$/.test(name))) return '槽位名称须以英文字母或下划线开头，且只能包含字母、数字、下划线和连字符。';
  if (new Set(names).size !== names.length) return '每个措辞槽位都需要使用不同的名称。';
  if (draft.slots.some((slot) => !slot.candidates.length || slot.candidates.some((candidate) => !candidate.label || !candidate.value.trim()))) {
    return '每个槽位至少需要一个填写了名称和提示词内容的候选项。';
  }
  return '';
}

function renderSweepPreview() {
  const preview = state.sweepPreview;
  if (!preview) return;
  const combinations = preview.combinations || [];
  const caseCount = Number(preview.case_count || 0);
  $('#sweep-preview-meta').textContent = `${combinations.length} 个组合 · ${caseCount} 个案例 · 下方展示实际发送的提示词`;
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
        <input type="checkbox" class="sweep-combination-check" data-combination-index="${index}" aria-label="选择 ${escapeHTML(combination.name)}" ${state.sweepSelected.has(index) ? 'checked' : ''}>
        <div class="sweep-combination-name"><strong>${escapeHTML(combination.name)}</strong><small>组合 ${index + 1}</small></div>
        <div class="sweep-choice-list">${choiceChips}</div>
      </div>
      <details class="sweep-prompt-preview"><summary>查看 ${prompts.length} 个案例实际使用的提示词</summary>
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
  $('#sweep-call-count').textContent = `已选 ${selectedCalls} 次模型调用 · 共 ${allCalls} 次`;
  $('#run-sweep').disabled = state.sweepSelected.size === 0;
  const totalCombinations = (state.sweepPreview.combinations || []).length;
  $('#sweep-select-all').textContent = totalCombinations && state.sweepSelected.size === totalCombinations ? '取消全选' : '全选';
}

async function previewSweep() {
  $('#sweep-error').hidden = true;
  saveSweepDraft();
  const draft = state.sweepDraft;
  const validationMessage = validateSweepDraft(draft);
  if (validationMessage) return showSweepError(validationMessage);
  const caseIds = state.cases.filter((item) => state.selected.has(item.id) && matchesTagFilter(item)).map((item) => item.id);
  if (!caseIds.length) return showSweepError('请先在提示词评测中至少选择一个案例。');
  const request = { template: draft.template, slots: draft.slots, case_ids: caseIds };
  if (state.datasetId) request.dataset_id = state.datasetId;
  try {
    const preview = await api('/api/prompt-sweeps/preview', { method: 'POST', body: JSON.stringify(request) });
    state.sweepPreview = preview;
    state.sweepSelected = new Set();
    renderSweepPreview();
  } catch (error) {
    showSweepError(`预览提示词组合失败：${error.message}`);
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
  $('#sweep-progress-label').textContent = `正在对 ${caseIds.length} 个案例运行 ${request.selected_indices.length} 个组合（共 ${request.selected_indices.length * caseIds.length} 次模型调用）…`;
  try {
    const result = await api('/api/prompt-sweeps', { method: 'POST', body: JSON.stringify(request) });
    renderSweepResult(result);
    await refreshSweepEvaluations(result.id);
    $('#sweep-results').scrollIntoView({ behavior: 'smooth', block: 'start' });
  } catch (error) {
    showSweepError(`提示词组合评测未能完成：${error.message}`);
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
  select.innerHTML = `<option value="">选择已保存的组合评测…</option>${state.sweepEvaluations.map((item) => {
    const date = item.created_at ? new Date(item.created_at).toLocaleString('zh-CN') : '已保存的组合评测';
    const count = item.prompt_sweep?.selected_combinations?.length ?? item.prompt_sweep?.combination_count ?? item.combination_count ?? '';
    return `<option value="${escapeHTML(item.id)}">${escapeHTML(date)} · ${item.case_count} 个案例${count ? ` · ${count} 个组合` : ''}</option>`;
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
    showSweepError(`无法打开已保存的提示词组合评测：${error.message}`);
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
  if (usage.input == null && usage.output == null) return '未报告';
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
    const checkLines = (row.checks || []).map((check) => `<div class="check-line ${check.passed ? 'pass' : 'fail'}"><span class="check-mark">${check.passed ? '✓' : '×'}</span><span>${escapeHTML(checkTypeLabel(check.type))}${check.detail ? `<span class="check-detail"> — ${escapeHTML(check.detail)}</span>` : ''}</span></div>`).join('');
    const usage = displayUsage({ input: row.input_tokens, output: row.output_tokens });
    const prompt = row.prompt ?? variant.template ?? '';
    return `<article class="sweep-answer">
      <div class="sweep-answer-head"><strong>${escapeHTML(caseLabel(findCase(row.case_id) || { id: row.case_id }))}</strong><span class="status-pill ${passed ? 'pass' : 'fail'}">${passed ? '✓ 通过' : '× 未通过'}</span></div>
      <div class="answer-meta"><span>${escapeHTML(displayLatency(row.latency_ms))}</span><span>${escapeHTML(usage)} 个令牌</span></div>
      <pre>${escapeHTML(row.response || row.error || '（空回答）')}</pre>
      ${checkLines ? `<div class="checks">${checkLines}</div>` : ''}
      ${prompt ? `<details class="sweep-answer-prompt"><summary>实际使用的提示词</summary><pre>${escapeHTML(prompt)}</pre></details>` : ''}
    </article>`;
  }).join('');
  return `<details class="sweep-answers"><summary>查看 ${rows.length} 条回答</summary><div class="sweep-answer-list">${cards}</div></details>`;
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
      <td><button class="sweep-promote" type="button" data-variant-name="${escapeHTML(variant.name)}">采用此版本</button></td>
    </tr>`;
  }).join('');
  const sortLabels = { name: '版本', pass_rate: '通过率', check_pass_rate: '检查通过率', avg_latency_ms: '平均延迟', usage: '平均输入 / 输出令牌数' };
  document.querySelectorAll('[data-sweep-sort]').forEach((button) => {
    const isActive = button.dataset.sweepSort === key;
    button.textContent = `${sortLabels[button.dataset.sweepSort]}${isActive ? direction === 'asc' ? ' ↑' : ' ↓' : ''}`;
  });
}

function renderSweepResult(result) {
  renderResult(result);
  state.sweepResult = result;
  setWorkflowMode('sweeps');
  const date = result.created_at ? new Date(result.created_at).toLocaleString('zh-CN') : '刚刚';
  $('#sweep-result-meta').textContent = `${result.model || state.config.model || '已配置模型'} · ${result.case_count || 0} 个案例 · ${result.variants?.length || 0} 个组合 · ${date}`;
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
    card.querySelector('.variant-name').setAttribute('aria-label', `版本 ${index + 1} 名称`);
  });
}

function displayLatency(value) {
  if (value === null || value === undefined) return '—';
  const milliseconds = Number(value || 0);
  return milliseconds >= 1000 ? `${(milliseconds / 1000).toFixed(2)} 秒` : `${Math.round(milliseconds)} 毫秒`;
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
  $('#leaderboard').innerHTML = `<div class="leaderboard-head"><span>提示词 / 模型</span><span>通过率</span><span class="latency">平均耗时</span></div>${leaderboard.map((item, index) => {
    const rate = Number(item.pass_rate ?? (item.case_count ? item.passed_cases / item.case_count : 0));
    const percent = rate <= 1 ? rate * 100 : rate;
    return `<div class="leader-row ${index === 0 ? 'winner' : ''}"><div class="leader-name"><span class="rank">${index === 0 ? '★' : index + 1}</span><span><strong title="${escapeHTML(item.name)}">${escapeHTML(item.name)}</strong><small class="leader-model">${escapeHTML(item.model || result.model || state.config.model || '已配置模型')}</small></span></div><div class="score-wrap"><div class="score-track"><div class="score-fill" style="width:${Math.max(0, Math.min(100, percent))}%"></div></div><span class="score">${displayRate(rate)}</span></div><span class="latency">${displayLatency(item.avg_latency_ms)}</span></div>`;
  }).join('')}`;
}

function turnTokenSummary(turn) {
  const usage = turn.token_usage || turn;
  const prompt = usage.prompt_tokens;
  const completion = usage.completion_tokens;
  const total = usage.total_tokens ?? ((prompt != null && completion != null) ? Number(prompt) + Number(completion) : null);
  if (total == null && prompt == null && completion == null) return '未报告令牌用量';
  const parts = [];
  if (prompt != null) parts.push(`输入 ${prompt}`);
  if (completion != null) parts.push(`输出 ${completion}`);
  if (total != null) parts.push(`共 ${total}`);
  return `${parts.join(' · ')} 个令牌`;
}

function rowPassed(row) {
  if (typeof row.passed === 'boolean') return row.passed;
  return Array.isArray(row.checks) && row.checks.length > 0 && row.checks.every((check) => check.passed);
}

function isScoringFailureForExport(row) {
  if (!row || row.error || row.passed !== false) return false;
  const hasScore = typeof row.score === 'number' && Number.isFinite(row.score);
  const hasCheckResult = Array.isArray(row.checks)
    && row.checks.some((check) => check && typeof check.passed === 'boolean');
  return hasScore || hasCheckResult;
}

function failedCaseExportIds(result = state.result, selectedVariant = $('#failed-case-export-variant').value) {
  if (!result) return { scoringFailureIds: new Set(), executionErrorIds: new Set() };
  const variants = (result.variants || []).filter((variant) => !selectedVariant || variant.name === selectedVariant);
  const scoringFailureIds = new Set();
  const executionErrorIds = new Set();
  for (const variant of variants) {
    for (const row of variant.rows || []) {
      const caseId = row?.case?.id ?? row?.case_id;
      if (typeof caseId !== 'string' || !caseId.trim()) continue;
      if (row.error) executionErrorIds.add(caseId);
      else if (isScoringFailureForExport(row)) scoringFailureIds.add(caseId);
    }
  }
  return { scoringFailureIds, executionErrorIds };
}

function lowScoreThreshold(value = $('#low-score-threshold').value) {
  if (typeof value !== 'string' && typeof value !== 'number') return null;
  if (typeof value === 'string' && value.trim() === '') return null;
  const threshold = Number(value);
  return Number.isFinite(threshold) && threshold >= 0 && threshold <= 100 ? threshold : null;
}

function lowScoreCaseSnapshot(row) {
  if (!row || typeof row !== 'object' || typeof row.case_id !== 'string' || !row.case_id.trim()) return null;
  const snapshot = row.case;
  if (!snapshot || typeof snapshot !== 'object' || Array.isArray(snapshot) || snapshot.id !== row.case_id) return null;
  return { caseId: row.case_id, snapshot };
}

function lowScoreSnapshotsEqual(left, right) {
  if (left === right) return true;
  if (left === null || right === null || typeof left !== typeof right) return false;
  if (Array.isArray(left) || Array.isArray(right)) {
    return Array.isArray(left) && Array.isArray(right)
      && left.length === right.length
      && left.every((value, index) => lowScoreSnapshotsEqual(value, right[index]));
  }
  if (typeof left !== 'object') return false;
  const leftKeys = Object.keys(left);
  const rightKeys = Object.keys(right);
  return leftKeys.length === rightKeys.length
    && leftKeys.every((key) => Object.prototype.hasOwnProperty.call(right, key)
      && lowScoreSnapshotsEqual(left[key], right[key]));
}

function collectLowScoreCaseMatches(result = state.result, selectedVariant = $('#failed-case-export-variant').value, threshold = lowScoreThreshold()) {
  if (!result || threshold === null) return { matches: [], invalidCount: 0 };
  const variants = Array.isArray(result.variants) ? result.variants : [];
  const matchesById = new Map();
  let invalidCount = 0;
  for (const variant of variants) {
    if (!variant || typeof variant !== 'object' || (selectedVariant && variant.name !== selectedVariant)) continue;
    const rows = Array.isArray(variant.rows) ? variant.rows : [];
    for (const row of rows) {
      if (!row || typeof row !== 'object' || row.error) continue;
      const score = rowScorePercentage(row);
      if (score === null || score > threshold) continue;
      const snapshotInfo = lowScoreCaseSnapshot(row);
      if (!snapshotInfo) {
        invalidCount += 1;
        continue;
      }
      const { caseId, snapshot } = snapshotInfo;
      const match = matchesById.get(caseId);
      if (match && !lowScoreSnapshotsEqual(match.caseRecord, snapshot)) {
        matchesById.delete(caseId);
        invalidCount += 1;
        continue;
      }
      if (!match) matchesById.set(caseId, { caseRecord: snapshot, scoresByVariant: new Map() });
      const currentMatch = matchesById.get(caseId);
      const previousScore = currentMatch.scoresByVariant.get(variant.name);
      if (previousScore === undefined || score < previousScore) currentMatch.scoresByVariant.set(variant.name, score);
    }
  }
  if (invalidCount) return { matches: [], invalidCount };
  return {
    matches: [...matchesById].map(([caseId, match]) => ({
      caseId,
      caseRecord: match.caseRecord,
      scores: [...match.scoresByVariant],
    })),
    invalidCount: 0,
  };
}

function lowScoreCaseMatches(result = state.result, selectedVariant = $('#failed-case-export-variant').value, threshold = lowScoreThreshold()) {
  return collectLowScoreCaseMatches(result, selectedVariant, threshold).matches;
}

function lowScoreCaseRecords(result = state.result, selectedVariant = $('#failed-case-export-variant').value, threshold = lowScoreThreshold()) {
  return collectLowScoreCaseMatches(result, selectedVariant, threshold).matches.map(({ caseRecord }) => caseRecord);
}

function updateLowScoreExport(result = state.result, selectedVariant = $('#failed-case-export-variant').value) {
  const threshold = lowScoreThreshold();
  const count = $('#low-score-case-count');
  const button = $('#download-low-score-cases');
  const empty = $('#low-score-export-empty');
  const status = $('#low-score-export-status');
  const list = $('#low-score-case-list');
  if (threshold === null) {
    count.textContent = '—';
    button.disabled = true;
    empty.hidden = true;
    list.replaceChildren();
    status.textContent = '请输入 0–100 之间的有效阈值。';
    return;
  }
  const collected = collectLowScoreCaseMatches(result, selectedVariant, threshold);
  const records = collected.matches.map(({ caseRecord }) => caseRecord);
  const matches = collected.matches;
  count.textContent = String(records.length);
  button.disabled = records.length === 0 || collected.invalidCount > 0;
  empty.hidden = records.length > 0 || collected.invalidCount > 0;
  list.innerHTML = matches.map(({ caseId, caseRecord, scores }) => {
    const scoreLabels = scores.map(([variantName, score]) => `${escapeHTML(variantName)}：${Number(score.toFixed(1))}%`).join(' · ');
    const preview = casePreview(caseRecord);
    return `<li class="low-score-case-item"><div class="low-score-case-heading"><strong title="${escapeHTML(caseLabel(caseRecord))}">${escapeHTML(caseLabel(caseRecord))}</strong><span>${scoreLabels}</span></div><small>${escapeHTML(caseId)}</small><p>${escapeHTML(preview)}</p></li>`;
  }).join('');
  status.textContent = collected.invalidCount
    ? '评测中存在格式无效或快照不一致的低分案例，无法导出。'
    : '';
}

function updateFailedCaseExport(result = state.result) {
  if (!result) return;
  const variantSelect = $('#failed-case-export-variant');
  const previousValue = variantSelect.value;
  const variantNames = (result.variants || []).map((variant) => variant.name);
  const selectedValue = variantNames.includes(previousValue) ? previousValue : '';
  variantSelect.innerHTML = '<option value="">全部版本</option>' + (result.variants || []).map((variant) => `<option value="${escapeHTML(variant.name)}">${escapeHTML(variant.name)}</option>`).join('');
  variantSelect.value = selectedValue;
  const { scoringFailureIds, executionErrorIds } = failedCaseExportIds(result, selectedValue);
  $('#failed-case-scoring-count').textContent = String(scoringFailureIds.size);
  $('#failed-case-error-count').textContent = String(executionErrorIds.size);
  $('#failed-case-export-empty').hidden = scoringFailureIds.size + executionErrorIds.size > 0;
  $('#failed-case-export-status').textContent = '';
  updateLowScoreExport(result, selectedValue);
}

async function downloadFailedCases(failureMode) {
  if (!state.result) return;
  const buttonByMode = {
    scoring_failures: '#download-scoring-failures',
    execution_errors: '#download-execution-errors',
    all: '#download-failures-with-errors',
  };
  const filenameByMode = {
    scoring_failures: 'failed-cases.jsonl',
    execution_errors: 'failed-execution-errors.jsonl',
    all: 'failed-cases-with-errors.jsonl',
  };
  const button = $(buttonByMode[failureMode]);
  const status = $('#failed-case-export-status');
  const params = new URLSearchParams({ failure_mode: failureMode });
  const variantName = $('#failed-case-export-variant').value;
  if (variantName) params.set('variant', variantName);
  const url = `/api/evaluations/${encodeURIComponent(state.result.id)}/failed-cases.jsonl?${params}`;
  button.disabled = true;
  status.textContent = '正在准备 JSONL 下载…';
  try {
    const response = await fetch(url);
    if (response.status === 204) {
      status.textContent = '没有符合条件的案例可下载。';
      return;
    }
    if (!response.ok) {
      let message = `${response.status} ${response.statusText}`;
      const bodyText = await response.text();
      if (bodyText) {
        try {
          const body = JSON.parse(bodyText);
          message = body.detail || body.error || bodyText;
        } catch (_) {
          message = bodyText;
        }
      }
      throw new Error(message);
    }
    const blob = await response.blob();
    if (!blob.size) {
      status.textContent = '没有符合条件的案例可下载。';
      return;
    }
    const downloadUrl = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = downloadUrl;
    link.download = filenameByMode[failureMode] || 'failed-cases.jsonl';
    document.body.append(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(downloadUrl);
    status.textContent = 'JSONL 文件已准备下载。';
  } catch (error) {
    status.textContent = `下载失败：${error.message}`;
  } finally {
    button.disabled = false;
  }
}

async function downloadExecutionErrors() {
  return downloadFailedCases('execution_errors');
}

async function downloadLowScoreCases() {
  const threshold = lowScoreThreshold();
  const records = lowScoreCaseRecords(state.result, $('#failed-case-export-variant').value, threshold);
  const button = $('#download-low-score-cases');
  const status = $('#low-score-export-status');
  if (!state.result || threshold === null || !records.length) {
    updateLowScoreExport();
    return;
  }
  const params = new URLSearchParams({ threshold: String(threshold) });
  const variantName = $('#failed-case-export-variant').value;
  if (variantName) params.set('variant', variantName);
  const url = `/api/evaluations/${encodeURIComponent(state.result.id)}/low-score-cases.jsonl?${params}`;
  button.disabled = true;
  status.textContent = '正在准备 JSONL 下载…';
  try {
    const response = await fetch(url);
    if (response.status === 204) {
      status.textContent = '没有符合条件的案例可下载。';
      return;
    }
    if (!response.ok) {
      let message = `${response.status} ${response.statusText}`;
      const bodyText = await response.text();
      if (bodyText) {
        try {
          const body = JSON.parse(bodyText);
          message = body.detail || body.error || bodyText;
        } catch (_) {
          message = bodyText;
        }
      }
      throw new Error(message);
    }
    const blob = await response.blob();
    if (!blob.size) {
      status.textContent = '没有符合条件的案例可下载。';
      return;
    }
    const downloadUrl = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = downloadUrl;
    link.download = `low-score-cases-le-${threshold}.jsonl`;
    document.body.append(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(downloadUrl);
    status.textContent = `已准备 ${records.length} 个案例（得分 ≤${threshold}）的 JSONL 下载。`;
  } catch (error) {
    status.textContent = `下载失败：${error.message}`;
  } finally {
    button.disabled = lowScoreCaseRecords(state.result, $('#failed-case-export-variant').value, lowScoreThreshold()).length === 0;
  }
}

function rowScorePercentage(row) {
  const scoredChecks = Array.isArray(row?.checks)
    ? row.checks.filter((check) => typeof check?.passed === 'boolean')
    : [];
  if (!scoredChecks.length) return null;
  return scoredChecks.filter((check) => check.passed).length / scoredChecks.length * 100;
}

function findCase(caseId) {
  return state.cases.find((item) => item.id === caseId);
}

function casePromptTrialDraftId(evaluationId, caseId, variantName) {
  return JSON.stringify([evaluationId, caseId, variantName]);
}

function getCasePromptTrialDraft(draftId) {
  try {
    const drafts = JSON.parse(localStorage.getItem(casePromptTrialDraftKey) || '{}');
    return typeof drafts[draftId] === 'string' ? drafts[draftId] : null;
  } catch (_) {
    return null;
  }
}

function saveCasePromptTrialDraft(draftId, prompt) {
  try {
    const drafts = JSON.parse(localStorage.getItem(casePromptTrialDraftKey) || '{}');
    drafts[draftId] = prompt;
    localStorage.setItem(casePromptTrialDraftKey, JSON.stringify(drafts));
  } catch (_) { /* Keep the editor usable when local storage is unavailable. */ }
}

function setCasePromptTrialStatus(message, isError = false) {
  const status = $('#case-prompt-trial-status');
  status.textContent = message;
  status.classList.toggle('error-text', isError);
}

function renderCasePromptTrialHistory(trials) {
  const host = $('#case-prompt-trial-history');
  if (!trials.length) {
    host.innerHTML = '<p class="case-prompt-trial-empty">还没有此案例的提示词试跑记录。</p>';
    return;
  }
  const renderChecks = (checks) => checks?.length
    ? `<div class="checks">${checks.map((check) => `<div class="check-line ${check.passed ? 'pass' : 'fail'}"><span class="check-mark">${check.passed ? '✓' : '×'}</span><span>${escapeHTML(checkTypeLabel(check.type))}${check.detail ? `<span class="check-detail"> — ${escapeHTML(check.detail)}</span>` : ''}</span></div>`).join('')}</div>`
    : '<p class="case-prompt-trial-no-checks">没有可显示的检查结果。</p>';
  const renderSide = (answer, label) => {
    const passed = Boolean(answer?.passed);
    const score = answer?.score === null || answer?.score === undefined ? '未评分' : `${(Number(answer.score) * 100).toFixed(1)}%`;
    return `<section class="case-prompt-trial-side">
      <div class="case-prompt-trial-side-heading"><h5>${label}</h5><span class="status-pill ${passed ? 'pass' : 'fail'}">${passed ? '✓ 通过' : '× 未通过'}</span></div>
      <p class="case-prompt-trial-score">检查得分：${escapeHTML(score)}</p>
      <div class="case-prompt-trial-field"><strong>提示词模板</strong><pre>${escapeHTML(answer?.template || '（未保存）')}</pre></div>
      <div class="case-prompt-trial-field"><strong>实际发送的提示词</strong><pre>${escapeHTML(answer?.prompt || '（未保存）')}</pre></div>
      <div class="case-prompt-trial-field"><strong>模型回答</strong><pre>${escapeHTML(answer?.response || answer?.error || '（空回答）')}</pre></div>
      ${renderChecks(answer?.checks)}
    </section>`;
  };
  host.innerHTML = [...trials].reverse().map((trial) => `<article class="case-prompt-trial-record">
    <div class="case-prompt-trial-record-heading"><strong>${escapeHTML(trial.variant_name || trial.source?.variant?.name || '提示词试跑')}</strong><span>${escapeHTML(trial.created_at || '')}</span><small>${escapeHTML(trial.provider || '')} · ${escapeHTML(trial.model || '模型未知')}</small></div>
    <div class="case-prompt-trial-comparison">${renderSide(trial.original, '来源提示词')}${renderSide(trial.trial, '修改后提示词')}</div>
  </article>`).join('');
}

function updateCasePromptTrialControls() {
  const sourceSelect = $('#case-prompt-trial-source');
  const promptInput = $('#case-prompt-trial-prompt');
  const selectedVariant = state.casePromptTrial.eligibleVariants?.find((variant) => variant.name === sourceSelect.value);
  sourceSelect.disabled = !state.casePromptTrial.eligibleVariants?.length || state.casePromptTrial.saving;
  promptInput.disabled = !selectedVariant || state.casePromptTrial.saving;
  const cannotRun = !selectedVariant || state.casePromptTrial.loading || state.casePromptTrial.saving || !promptInput.value.trim();
  $('#case-prompt-trial-run').disabled = cannotRun;
  $('#case-prompt-trial-rerun').disabled = cannotRun;
}

async function loadCasePromptTrialHistory(evaluationId, caseId, key) {
  const requestId = ++state.casePromptTrial.requestId;
  state.casePromptTrial.loading = true;
  state.casePromptTrial.trials = [];
  setCasePromptTrialStatus('正在读取此案例的试跑历史…');
  renderCasePromptTrialHistory([]);
  try {
    const data = await api(`/api/evaluations/${encodeURIComponent(evaluationId)}/cases/${encodeURIComponent(caseId)}/prompt-trials`);
    if (requestId !== state.casePromptTrial.requestId || state.casePromptTrial.key !== key || state.result?.id !== evaluationId || $('#inspect-case').value !== caseId) return;
    state.casePromptTrial.trials = Array.isArray(data.trials) ? data.trials : [];
    renderCasePromptTrialHistory(state.casePromptTrial.trials);
    setCasePromptTrialStatus(!state.casePromptTrial.eligibleVariants?.length
      ? '此失败案例缺少可安全试跑的单轮来源提示词快照。'
      : state.casePromptTrial.message || '编辑提示词后可试跑；草稿会按评测、案例和来源版本分别保留。', !state.casePromptTrial.eligibleVariants?.length);
  } catch (error) {
    if (requestId !== state.casePromptTrial.requestId || state.casePromptTrial.key !== key) return;
    state.casePromptTrial.trials = [];
    renderCasePromptTrialHistory([]);
    setCasePromptTrialStatus(!state.casePromptTrial.eligibleVariants?.length
      ? '此失败案例缺少可安全试跑的单轮来源提示词快照。'
      : `读取试跑历史失败：${error.message}`, true);
  } finally {
    if (requestId === state.casePromptTrial.requestId && state.casePromptTrial.key === key) {
      state.casePromptTrial.loading = false;
      updateCasePromptTrialControls();
    }
  }
}

function renderCasePromptTrial(result, caseId, rowsByVariant) {
  const panel = $('#case-prompt-trial');
  const failures = rowsByVariant.some(({ row }) => row && !rowPassed(row));
  if (!result || !caseId || !failures) {
    panel.hidden = true;
    state.casePromptTrial.key = '';
    state.casePromptTrial.requestId += 1;
    state.casePromptTrial.loading = false;
    state.casePromptTrial.saving = false;
    return;
  }
  panel.hidden = false;
  $('#case-prompt-trial-case').textContent = `案例：${caseId}`;
  const eligibleVariants = (result.variants || []).filter((variant) => {
    const row = (variant.rows || []).find((item) => item.case_id === caseId);
    return typeof variant.template === 'string' && row?.case?.id === caseId && row.case.case_type !== 'multiturn';
  });
  state.casePromptTrial.eligibleVariants = eligibleVariants;
  const sourceSelect = $('#case-prompt-trial-source');
  const previousVariantName = sourceSelect.value;
  sourceSelect.innerHTML = eligibleVariants.map((variant) => `<option value="${escapeHTML(variant.name)}">${escapeHTML(variant.name || '未命名版本')}</option>`).join('');
  sourceSelect.value = eligibleVariants.some((variant) => variant.name === previousVariantName)
    ? previousVariantName : eligibleVariants[0]?.name || '';
  const key = `${result.id}\t${caseId}`;
  if (state.casePromptTrial.key !== key) {
    state.casePromptTrial.key = key;
    state.casePromptTrial.message = '';
    state.casePromptTrial.saving = false;
    loadCasePromptTrialHistory(result.id, caseId, key);
  }
  const variant = eligibleVariants.find((item) => item.name === sourceSelect.value);
  const draftId = variant ? casePromptTrialDraftId(result.id, caseId, variant.name) : '';
  state.casePromptTrial.draftKey = draftId;
  $('#case-prompt-trial-prompt').value = variant ? getCasePromptTrialDraft(draftId) ?? variant.template : '';
  if (!eligibleVariants.length) {
    setCasePromptTrialStatus('此失败案例缺少可安全试跑的单轮来源提示词快照。', true);
  } else if (!state.casePromptTrial.message && !state.casePromptTrial.loading) {
    setCasePromptTrialStatus('编辑提示词后可试跑；草稿会按评测、案例和来源版本分别保留。');
  }
  updateCasePromptTrialControls();
}

async function runCasePromptTrial() {
  const evaluationId = state.result?.id;
  const caseId = $('#inspect-case').value;
  const variantName = $('#case-prompt-trial-source').value;
  const prompt = $('#case-prompt-trial-prompt').value;
  const key = `${evaluationId}\t${caseId}`;
  const variant = state.casePromptTrial.eligibleVariants?.find((item) => item.name === variantName);
  if (!evaluationId || !caseId || !variant || !prompt.trim()) return;
  saveCasePromptTrialDraft(casePromptTrialDraftId(evaluationId, caseId, variantName), prompt);
  state.casePromptTrial.saving = true;
  state.casePromptTrial.message = '';
  setCasePromptTrialStatus('正在使用原评测配置试跑当前案例…');
  updateCasePromptTrialControls();
  try {
    const trial = await api(`/api/evaluations/${encodeURIComponent(evaluationId)}/cases/${encodeURIComponent(caseId)}/prompt-trials`, {
      method: 'POST',
      body: JSON.stringify({ variant_name: variantName, prompt }),
    });
    if (state.casePromptTrial.key !== key || state.result?.id !== evaluationId || $('#inspect-case').value !== caseId) return;
    state.casePromptTrial.requestId += 1;
    state.casePromptTrial.trials = [...state.casePromptTrial.trials, trial];
    renderCasePromptTrialHistory(state.casePromptTrial.trials);
    state.casePromptTrial.message = '试跑已保存。修改后的提示词草稿仍保留，可继续编辑或再次试跑。';
    setCasePromptTrialStatus(state.casePromptTrial.message);
  } catch (error) {
    if (state.casePromptTrial.key !== key || state.result?.id !== evaluationId || $('#inspect-case').value !== caseId) return;
    state.casePromptTrial.message = `试跑失败：${error.message} 已保留编辑内容，可修改后重试。`;
    setCasePromptTrialStatus(state.casePromptTrial.message, true);
  } finally {
    if (state.casePromptTrial.key === key) {
      state.casePromptTrial.saving = false;
      updateCasePromptTrialControls();
    }
  }
}

async function rerunCaseWithEditedPrompt() {
  const evaluationId = state.result?.id;
  const caseId = $('#inspect-case').value;
  const variantName = $('#case-prompt-trial-source').value;
  const prompt = $('#case-prompt-trial-prompt').value;
  const key = `${evaluationId}\t${caseId}`;
  const variant = state.casePromptTrial.eligibleVariants?.find((item) => item.name === variantName);
  if (!evaluationId || !caseId || !variant || !prompt.trim()) return;
  saveCasePromptTrialDraft(casePromptTrialDraftId(evaluationId, caseId, variantName), prompt);
  state.casePromptTrial.saving = true;
  state.casePromptTrial.message = '';
  setCasePromptTrialStatus('正在使用新提示词创建独立评测…');
  updateCasePromptTrialControls();
  try {
    const result = await api(`/api/evaluations/${encodeURIComponent(evaluationId)}/cases/${encodeURIComponent(caseId)}/rerun`, {
      method: 'POST',
      body: JSON.stringify({ variant_name: variantName, prompt }),
    });
    if (!result?.id || !Array.isArray(result.variants)) throw new Error('服务器未返回有效的评测结果');
    renderResult(result, { evaluationId, caseId, variantName });
    await loadExperimentScorecard(result.id, variantName);
    setCaseRerunStatus(`案例「${caseId}」已使用新提示词创建独立评测，原评测保持不变。`);
  } catch (error) {
    if (state.casePromptTrial.key !== key || state.result?.id !== evaluationId || $('#inspect-case').value !== caseId) return;
    state.casePromptTrial.message = `创建独立评测失败：${error.message} 已保留编辑内容，可修改后重试。`;
    setCasePromptTrialStatus(state.casePromptTrial.message, true);
  } finally {
    if (state.casePromptTrial.key === key) {
      state.casePromptTrial.saving = false;
      updateCasePromptTrialControls();
    }
  }
}

function renderReviewNotesFilter(data, error = '') {
  const list = $('#review-notes-filter-list');
  const status = $('#review-notes-filter-status');
  if (error) {
    status.textContent = `备注读取失败：${error}`;
    list.innerHTML = '<p class="review-notes-filter-empty">无法读取审阅备注，请重试。</p>';
    return;
  }
  const items = data?.items || [];
  status.textContent = `找到 ${Number(data?.total || 0)} 个样本`;
  if (!items.length) {
    list.innerHTML = '<p class="review-notes-filter-empty">没有符合条件的样本。</p>';
    return;
  }
  list.innerHTML = items.map((item) => {
    const caseId = String(item.case_id || '');
    const sample = findCase(caseId);
    const name = sample ? caseLabel(sample) : caseId || '未知案例';
    const note = String(item.note || '').trim();
    const params = new URLSearchParams({ evaluation: item.evaluation_id || state.result.id, case_id: caseId });
    const href = `${location.pathname}${location.search}#${params}`;
    return `<article class="review-note-filter-item"><div class="review-note-filter-copy"><div class="review-note-filter-heading"><strong>${escapeHTML(name)}</strong><span class="review-note-filter-badge ${note ? 'has-note' : 'no-note'}">${note ? '有备注' : '无备注'}</span></div><p>${note ? escapeHTML(note) : '暂无审阅备注'}</p></div><a class="secondary-button" href="${escapeHTML(href)}">打开样本</a></article>`;
  }).join('');
}

async function loadReviewNotesFilter(evaluationId = state.result?.id) {
  if (!evaluationId) return;
  const requestId = ++state.reviewNotesFilterRequest;
  const status = $('#review-notes-filter-status');
  const list = $('#review-notes-filter-list');
  const query = new URLSearchParams();
  const hasNote = $('#review-notes-filter-has-note').value;
  const keyword = $('#review-notes-filter-keyword').value.trim();
  if (hasNote) query.set('has_note', hasNote);
  if (keyword) query.set('q', keyword);
  status.textContent = '正在筛选样本…';
  list.setAttribute('aria-busy', 'true');
  try {
    const queryString = query.toString();
    const suffix = queryString ? `?${queryString}` : '';
    const data = await api(`/api/review-notes/evaluations/${encodeURIComponent(evaluationId)}${suffix}`);
    if (requestId !== state.reviewNotesFilterRequest || state.result?.id !== evaluationId) return;
    renderReviewNotesFilter(data);
  } catch (error) {
    if (requestId === state.reviewNotesFilterRequest) renderReviewNotesFilter(null, error.message);
  } finally {
    if (requestId === state.reviewNotesFilterRequest) list.removeAttribute('aria-busy');
  }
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
  return (checks || []).map((check) => `<div class="check-line ${check.passed ? 'pass' : 'fail'}"><span class="check-mark">${check.passed ? '✓' : '×'}</span><span>${escapeHTML(checkTypeLabel(check.type))}${check.detail ? `<span class="check-detail"> · ${escapeHTML(check.detail)}</span>` : ''}</span></div>`).join('') || '<p class="empty-inline">暂无评分记录</p>';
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

function availableReviewVariants(result, caseId) {
  return (result?.variants || []).filter((variant) => {
    const row = (variant.rows || []).find((item) => item.case_id === caseId);
    return row && !row.error && typeof row.response === 'string' && row.response.trim();
  });
}

function updateReviewQueueControls() {
  const caseId = $('#inspect-case').value;
  const variants = availableReviewVariants(state.result, caseId);
  const first = $('#review-queue-variant-a');
  const second = $('#review-queue-variant-b');
  const names = variants.map((variant) => variant.name);
  const nextPair = state.reviewQueueVariants.filter((name) => names.includes(name));
  let nameA = nextPair[0] || names[0] || '';
  let nameB = nextPair.find((name) => name !== nameA) || names.find((name) => name !== nameA) || '';
  first.innerHTML = variants.map((variant) => `<option value="${escapeHTML(variant.name)}">${escapeHTML(variant.name)}</option>`).join('');
  second.innerHTML = first.innerHTML;
  first.value = nameA;
  second.value = nameB;
  state.reviewQueueVariants = [nameA, nameB];
  const hasPair = names.length >= 2;
  const validPair = hasPair && nameA && nameB && nameA !== nameB;
  first.disabled = !hasPair || state.reviewQueueSaving;
  second.disabled = !hasPair || state.reviewQueueSaving;
  $('#review-queue-note').disabled = !hasPair || state.reviewQueueSaving;
  $('#add-review-case').disabled = !validPair || state.reviewQueueSaving;
  const status = $('#review-queue-status');
  if (status.dataset.caseId !== caseId) {
    status.dataset.caseId = caseId;
    status.dataset.tone = '';
  } else if (['pending', 'success', 'error'].includes(status.dataset.tone)) {
    return;
  }
  status.dataset.tone = '';
  if (!caseId || !hasPair) status.textContent = '此样本至少需要两个有回答的版本才能加入复核。';
  else if (!validPair) status.textContent = '请选择两个不同的回答版本。';
  else status.textContent = '已选择本次评测中保存的回答；加入队列不会重新调用模型。';
}

async function addResultCaseToReviewQueue() {
  const caseId = $('#inspect-case').value;
  const variantNames = [$('#review-queue-variant-a').value, $('#review-queue-variant-b').value];
  if (!caseId || !variantNames[0] || !variantNames[1] || variantNames[0] === variantNames[1] || state.reviewQueueSaving) return;
  state.reviewQueueSaving = true;
  $('#review-queue-variant-a').disabled = true;
  $('#review-queue-variant-b').disabled = true;
  $('#review-queue-note').disabled = true;
  $('#add-review-case').disabled = true;
  $('#review-queue-status').dataset.caseId = caseId;
  $('#review-queue-status').dataset.tone = 'pending';
  $('#review-queue-status').textContent = '正在加入复核队列…';
  try {
    await api(`/api/review-queue/evaluations/${encodeURIComponent(state.result.id)}/cases/${encodeURIComponent(caseId)}`, {
      method: 'POST',
      body: JSON.stringify({ variant_names: variantNames, note: $('#review-queue-note').value.trim() }),
    });
    if ($('#inspect-case').value === caseId) {
      $('#review-queue-status').textContent = '已加入人工复核队列，可在复核队列页面查看。';
      $('#review-queue-status').dataset.tone = 'success';
    }
  } catch (error) {
    if ($('#inspect-case').value === caseId) {
      $('#review-queue-status').textContent = `加入复核失败：${error.message}`;
      $('#review-queue-status').dataset.tone = 'error';
    }
  } finally {
    state.reviewQueueSaving = false;
    updateReviewQueueControls();
  }
}

function renderManualReviewConclusion(result, caseId) {
  const container = $('#manual-review-conclusion');
  const review = (result.manual_reviews || []).find((item) => item.case_id === caseId && item.status === 'done');
  if (!review) {
    container.replaceChildren();
    return;
  }
  const winner = review.winner === 'tie' ? '平局' : `${review.winner} 获胜`;
  const variants = (review.variant_names || []).join('、');
  container.innerHTML = `<section class="manual-review-conclusion" aria-label="人工复核结论"><div class="manual-review-conclusion-head"><strong>人工复核结论</strong><span>${escapeHTML(winner)}</span></div><p>比较版本：${escapeHTML(variants || '未知')}</p>${review.note ? `<p>备注：${escapeHTML(review.note)}</p>` : ''}</section>`;
}

function renderSampleReviewNote(item, status = '') {
  const container = $('#inspect-review-note');
  const hasNote = Boolean(item?.note);
  container.innerHTML = `<section class="sample-review-note" aria-label="样本人工复盘备注">
    <div class="sample-review-note-heading"><h4>人工复盘备注</h4><p>备注按当前评测和样本保存，可在回归审阅中继续编辑；失败原因与处理记录合计不超过 4000 字。</p></div>
    <div class="sample-review-note-fields">
      <label for="sample-review-failure-reason">失败原因</label><textarea id="sample-review-failure-reason" maxlength="4000" rows="2" placeholder="例如：回答遗漏了关键限制条件">${escapeHTML(item?.failure_reason || '')}</textarea>
      <label for="sample-review-handling-note">处理记录</label><textarea id="sample-review-handling-note" maxlength="4000" rows="2" placeholder="记录拟采取或已完成的修复">${escapeHTML(item?.handling_note || '')}</textarea>
    </div>
    <div class="sample-review-note-actions"><button class="primary-button" id="save-sample-review-note" type="button">保存复盘备注</button>${hasNote ? '<button class="text-button" id="delete-sample-review-note" type="button">删除备注</button>' : ''}<p class="sample-review-note-status" id="sample-review-note-status" role="status" aria-live="polite">${escapeHTML(status || (hasNote ? '已保存，可修改后再次保存。' : '尚无备注；填写后保存。'))}</p></div>
  </section>`;
  const failureReasonInput = $('#sample-review-failure-reason');
  const handlingNoteInput = $('#sample-review-handling-note');
  const saveButton = $('#save-sample-review-note');
  const noteStatus = $('#sample-review-note-status');
  const updateLengthStatus = () => {
    const failureReason = failureReasonInput.value.trim();
    const handlingNote = handlingNoteInput.value.trim();
    const tooLong = reviewNoteLength(failureReason, handlingNote) > 4000;
    saveButton.disabled = tooLong || (!failureReason && !handlingNote) || saveButton.dataset.saving === 'true';
    if (tooLong) {
      noteStatus.dataset.lengthError = 'true';
      noteStatus.textContent = '失败原因与处理记录合计不能超过 4000 字。';
      noteStatus.classList.add('error-text');
    } else if (noteStatus.dataset.lengthError) {
      delete noteStatus.dataset.lengthError;
      noteStatus.classList.remove('error-text');
      noteStatus.textContent = state.sampleReviewNote?.note
        ? '已保存，可修改后再次保存。'
        : '尚无备注；填写后保存。';
    }
  };
  failureReasonInput.addEventListener('input', updateLengthStatus);
  handlingNoteInput.addEventListener('input', updateLengthStatus);
  updateLengthStatus();
  $('#save-sample-review-note').addEventListener('click', saveSampleReviewNote);
  $('#delete-sample-review-note')?.addEventListener('click', deleteSampleReviewNote);
}

function reviewNoteLength(failureReason, handlingNote) {
  return failureReason.length + handlingNote.length + (failureReason && handlingNote ? 1 : 0);
}

function loadSampleReviewNote(evaluationId, caseId, force = false) {
  const container = $('#inspect-review-note');
  if (!evaluationId || !caseId) {
    state.sampleReviewNoteKey = '';
    state.sampleReviewNote = null;
    state.sampleReviewNoteRequest += 1;
    container.replaceChildren();
    return;
  }
  const key = `${evaluationId}:${caseId}`;
  if (!force && state.sampleReviewNoteKey === key) return;
  state.sampleReviewNoteKey = key;
  const request = ++state.sampleReviewNoteRequest;
  container.innerHTML = '<section class="sample-review-note"><p class="sample-review-note-status" role="status">正在读取复盘备注…</p></section>';
  api(`/api/review-notes/evaluations/${encodeURIComponent(evaluationId)}/cases/${encodeURIComponent(caseId)}`)
    .then((item) => {
      if (request !== state.sampleReviewNoteRequest || state.result?.id !== evaluationId || $('#inspect-case').value !== caseId) return;
      state.sampleReviewNote = item;
      renderSampleReviewNote(item);
    })
    .catch((error) => {
      if (request !== state.sampleReviewNoteRequest || state.result?.id !== evaluationId || $('#inspect-case').value !== caseId) return;
      container.innerHTML = `<section class="sample-review-note"><p class="sample-review-note-status error-text" role="status">读取复盘备注失败：${escapeHTML(error.message)} <button class="text-button" id="retry-sample-review-note" type="button">重试</button></p></section>`;
      $('#retry-sample-review-note').addEventListener('click', () => loadSampleReviewNote(evaluationId, caseId, true));
    });
}

async function saveSampleReviewNote() {
  const evaluationId = state.result?.id;
  const caseId = $('#inspect-case').value;
  if (!evaluationId || !caseId) return;
  const failureReasonInput = $('#sample-review-failure-reason');
  const handlingNoteInput = $('#sample-review-handling-note');
  const failureReason = failureReasonInput.value.trim();
  const handlingNote = handlingNoteInput.value.trim();
  const status = $('#sample-review-note-status');
  const saveButton = $('#save-sample-review-note');
  const deleteButton = $('#delete-sample-review-note');
  if (!failureReason && !handlingNote) {
    status.textContent = '请填写失败原因或处理记录；如需清空已有记录，请使用“删除备注”。';
    status.classList.add('error-text');
    return;
  }
  if (reviewNoteLength(failureReason, handlingNote) > 4000) {
    status.dataset.lengthError = 'true';
    status.textContent = '失败原因与处理记录合计不能超过 4000 字。';
    status.classList.add('error-text');
    saveButton.disabled = true;
    return;
  }
  saveButton.dataset.saving = 'true';
  failureReasonInput.disabled = true;
  handlingNoteInput.disabled = true;
  saveButton.disabled = true;
  if (deleteButton) deleteButton.disabled = true;
  status.classList.remove('error-text');
  status.textContent = '正在保存…';
  try {
    const item = await api(`/api/review-notes/evaluations/${encodeURIComponent(evaluationId)}/cases/${encodeURIComponent(caseId)}`, {
      method: 'PUT',
      body: JSON.stringify({ failure_reason: failureReason, handling_note: handlingNote }),
    });
    if (state.result?.id !== evaluationId || $('#inspect-case').value !== caseId) return;
    state.sampleReviewNote = item;
    renderSampleReviewNote(item, '复盘备注已保存。');
  } catch (error) {
    status.textContent = error.message;
    status.classList.add('error-text');
    delete saveButton.dataset.saving;
    failureReasonInput.disabled = false;
    handlingNoteInput.disabled = false;
    const failureReason = failureReasonInput.value.trim();
    const handlingNote = handlingNoteInput.value.trim();
    saveButton.disabled = (!failureReason && !handlingNote) || reviewNoteLength(failureReason, handlingNote) > 4000;
    if (deleteButton) deleteButton.disabled = false;
  }
}

async function deleteSampleReviewNote() {
  const evaluationId = state.result?.id;
  const caseId = $('#inspect-case').value;
  if (!evaluationId || !caseId) return;
  const status = $('#sample-review-note-status');
  const saveButton = $('#save-sample-review-note');
  const deleteButton = $('#delete-sample-review-note');
  const failureReasonInput = $('#sample-review-failure-reason');
  const handlingNoteInput = $('#sample-review-handling-note');
  saveButton.dataset.saving = 'true';
  failureReasonInput.disabled = true;
  handlingNoteInput.disabled = true;
  saveButton.disabled = true;
  deleteButton.disabled = true;
  status.classList.remove('error-text');
  status.textContent = '正在删除…';
  try {
    await api(`/api/review-notes/evaluations/${encodeURIComponent(evaluationId)}/cases/${encodeURIComponent(caseId)}`, { method: 'DELETE' });
    if (state.result?.id !== evaluationId || $('#inspect-case').value !== caseId) return;
    state.sampleReviewNote = null;
    renderSampleReviewNote(null, '复盘备注已删除。');
  } catch (error) {
    status.textContent = error.message;
    status.classList.add('error-text');
    delete saveButton.dataset.saving;
    failureReasonInput.disabled = false;
    handlingNoteInput.disabled = false;
    const failureReason = failureReasonInput.value.trim();
    const handlingNote = handlingNoteInput.value.trim();
    saveButton.disabled = (!failureReason && !handlingNote) || reviewNoteLength(failureReason, handlingNote) > 4000;
    deleteButton.disabled = false;
  }
}

function renderAnswers() {
  const result = state.result;
  if (!result) return;
  updateReviewQueueControls();
  renderManualReviewConclusion(result, $('#inspect-case').value);
  if (!$('#inspect-case').value) {
    renderCasePromptTrial(result, '', []);
    $('#inspect-context').innerHTML = '';
    $('#answer-grid').innerHTML = '<p class="empty-inline">没有符合当前筛选条件的案例。</p>';
    loadSampleReviewNote(result.id, '');
    return;
  }
  const rowsByVariant = (result.variants || []).map((variant) => ({ variant, row: (variant.rows || []).find((item) => item.case_id === $('#inspect-case').value) }));
  renderCasePromptTrial(result, $('#inspect-case').value, rowsByVariant);
  loadSampleReviewNote(result.id, $('#inspect-case').value);
  const caseData = findCase($('#inspect-case').value);
  const caseRow = rowsByVariant.find(({ row }) => row)?.row;
  const caseTags = resultCaseTags(result, $('#inspect-case').value);
  const caseInput = caseRow?.input ?? caseData?.input;
  const image = caseRow?.case?.image || caseRow?.image || caseData?.image;
  const question = typeof caseInput === 'string' ? caseInput : caseInput?.text;
  const expected = caseRow?.expected ?? caseData?.expected;
  const contextSections = [];
  if (caseTags.length) contextSections.push(`<div class="inspect-case-tags"><strong>案例标签</strong>${caseTags.map((tag) => `<span class="tag-chip">${escapeHTML(tag)}</span>`).join('')}</div>`);
  if (image || question || caseInput !== undefined || expected !== undefined) {
    if (image) contextSections.push(`<section class="visual-question-context"><strong>题目图片</strong><button class="case-image-open" type="button" aria-label="放大查看原图"><img class="case-image" src="${escapeHTML(image.data_url)}" alt="${escapeHTML(image.name || '评测题原图')}"><span>点击放大查看原图</span></button>${question ? `<p class="visual-question"><strong>问题</strong>${escapeHTML(question)}</p>` : ''}</section>`);
    else if (question) contextSections.push(`<p class="visual-question"><strong>问题</strong>${escapeHTML(question)}</p>`);
    contextSections.push(`<details class="case-context">
      <summary>显示完整案例输入和预期输出</summary>
      <div class="context-grid">
        ${caseInput !== undefined ? `<div><strong>输入</strong><pre>${escapeHTML(JSON.stringify(caseInput, null, 2))}</pre></div>` : ''}
        ${expected !== undefined ? `<div><strong>预期结果</strong><pre>${escapeHTML(JSON.stringify(expected, null, 2))}</pre></div>` : ''}
      </div>
    </details>`);
    if (caseData?.source) contextSections.push(`<p class="source-link">来源：<a href="/#evaluation=${encodeURIComponent(caseData.source.evaluation_id)}&case_id=${encodeURIComponent(caseData.source.case_id)}">${escapeHTML(caseData.source.variant)} · ${escapeHTML(caseData.source.case_id)}</a></p>`);
  }
  $('#inspect-context').innerHTML = contextSections.join('');
  $('#answer-grid').innerHTML = rowsByVariant.map(({ variant, row }) => {
    if (!row) return `<article class="answer-card"><div class="answer-head"><strong>${escapeHTML(variant.name)}</strong></div><p class="empty-inline">此案例没有评测结果。</p></article>`;
    const passed = rowPassed(row);
    const score = rowScorePercentage(row);
    const multiturn = row.case?.case_type === 'multiturn';
    const rerunPending = state.caseReruns.has(JSON.stringify([result.id, row.case_id, variant.name]));
    const checks = (row.checks || []).map((check) => `<div class="check-line ${check.passed ? 'pass' : 'fail'}"><span class="check-mark">${check.passed ? '✓' : '×'}</span><span>${escapeHTML(checkTypeLabel(check.type))}${check.detail ? `<span class="check-detail"> — ${escapeHTML(check.detail)}</span>` : ''}</span></div>`).join('');
    return `<article class="answer-card ${passed ? 'pass' : 'fail'}">
      <div class="answer-head"><strong title="${escapeHTML(variant.name)}">${escapeHTML(variant.name)}</strong><div class="answer-actions"><span class="status-pill ${passed ? 'pass' : 'fail'}">${passed ? '✓ 通过' : '× 未通过'}</span><button class="case-rerun-button" type="button" data-variant="${escapeHTML(variant.name)}" data-case-id="${escapeHTML(row.case_id)}" ${passed ? 'disabled title="仅可重新运行未通过的案例"' : multiturn ? 'disabled title="多轮样例请在多轮评测工作区重新运行"' : rerunPending ? 'disabled aria-busy="true"' : ''}>${rerunPending ? '正在重跑…' : '重新运行原提示词'}</button><button class="add-case-button" type="button" data-variant="${escapeHTML(variant.name)}" data-case-id="${escapeHTML(row.case_id)}" ${row.error || !row.response ? 'disabled title="没有可保存的模型回答"' : ''}>＋ 加入数据集</button></div></div>
      <div class="answer-meta"><span>模型：${escapeHTML(row.model || variant.model || state.result.model || state.config.model || '已配置模型')}</span><span>得分：${score === null ? '未评分' : `${score.toFixed(1)} / 100`}</span><span>${displayLatency(row.latency_ms)}</span></div>
      <pre class="response">${escapeHTML(row.response || row.error || '（空回答）')}</pre>
      <div class="checks">${checks}</div>
      ${row.prompt !== undefined ? `<details class="case-context"><summary>实际发送的提示词</summary><pre class="response">${escapeHTML(row.prompt)}</pre></details>` : ''}
    </article>`;
  }).join('');
  $('#answer-grid').querySelectorAll('.add-case-button:not(:disabled)').forEach((button) => button.addEventListener('click', () => {
    const variant = button.dataset.variant;
    const row = (state.result.variants || []).find((item) => item.name === variant)?.rows.find((item) => item.case_id === button.dataset.caseId);
    if (row) createCaseFromResult(variant, row);
  }));
  $('#answer-grid').querySelectorAll('.case-rerun-button:not(:disabled)').forEach((button) => button.addEventListener('click', () => {
    rerunFailedCase(result.id, button.dataset.caseId, button.dataset.variant, button);
  }));
  $('#inspect-context').querySelectorAll('.case-image-open').forEach((button) => button.addEventListener('click', () => {
    const source = button.querySelector('img')?.src;
    if (!source) return;
    $('#image-viewer-content').src = source;
    $('#image-viewer').showModal();
  }));
}

function setCaseRerunStatus(message, tone = '') {
  const status = $('#answer-rerun-status');
  status.textContent = message;
  status.hidden = !message;
  if (tone) status.dataset.tone = tone;
  else delete status.dataset.tone;
}

async function rerunFailedCase(evaluationId, caseId, variantName, button) {
  const requestKey = JSON.stringify([evaluationId, caseId, variantName]);
  if (state.caseReruns.has(requestKey)) return;
  state.caseReruns.add(requestKey);
  button.disabled = true;
  button.setAttribute('aria-busy', 'true');
  button.textContent = '正在重跑…';
  setCaseRerunStatus(`正在使用「${variantName}」的原始提示词重新运行案例「${caseId}」…`);
  try {
    const result = await api(`/api/evaluations/${encodeURIComponent(evaluationId)}/cases/${encodeURIComponent(caseId)}/rerun`, {
      method: 'POST',
      body: JSON.stringify({ variant_name: variantName }),
    });
    if (!result?.id || !Array.isArray(result.variants)) throw new Error('服务器未返回有效的评测结果');
    state.caseReruns.delete(requestKey);
    const source = { evaluationId, caseId, variantName };
    renderResult(result, source);
    if ([...$('#inspect-case').options].some((option) => option.value === caseId)) {
      $('#inspect-case').value = caseId;
      renderAnswers();
    }
    await loadExperimentScorecard(result.id, variantName);
    setCaseRerunStatus(`案例「${caseId}」重跑完成，已显示新评测结果。`);
  } catch (error) {
    state.caseReruns.delete(requestKey);
    setCaseRerunStatus(`案例重跑失败：${error.message}`, 'error');
    if (state.result?.id === evaluationId) renderAnswers();
  }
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
  $('#editor-title').textContent = isNew ? '新建评测案例' : '编辑评测案例';
  $('#editor-name').value = item.name || item.title || (isNew ? item.source ? `${item.source.case_id || '回答'} — ${item.source.variant || '已保存答案'}` : '图片题' : item.id);
  $('#editor-tags').value = (item.tags || []).join(', ');
  $('#editor-input').value = textOf(item.input);
  $('#editor-question').value = typeof item.input === 'string' ? item.input : typeof item.input?.text === 'string' ? item.input.text : '';
  $('#editor-image').value = '';
  renderEditorImage();
  $('#editor-expected').value = textOf(item.expected);
  $('#editor-check-type').value = kindForUI;
  const checkValue = kindForUI === 'regex' ? (check.pattern || '') : (check.expected ?? check.value ?? (typeof item.expected === 'string' ? item.expected : JSON.stringify(item.expected ?? '')));
  $('#editor-check-value').value = typeof checkValue === 'string' ? checkValue : JSON.stringify(checkValue);
  $('#editor-check-value-wrap').hidden = kindForUI === 'json_parse';
  const source = item.source;
  $('#editor-source').innerHTML = source ? `来源于原始已保存评测中的 <a href="/#evaluation=${encodeURIComponent(source.evaluation_id)}&case_id=${encodeURIComponent(source.case_id)}">${escapeHTML(source.variant)} · ${escapeHTML(source.case_id)}</a>。原回答不会更改。` : '编辑问题、参考答案和评分检查项，也可以附上图片。';
  $('#editor-message').textContent = '';
  $('#save-case').textContent = isNew ? '保存案例' : '更新案例';
  $('#case-editor').hidden = false;
  $('#case-editor').scrollIntoView({ behavior: 'smooth', block: 'center' });
}

function renderEditorImage() {
  const image = state.editingCase?.image;
  const wrap = $('#editor-image-preview-wrap');
  wrap.hidden = !image?.data_url;
  if (image?.data_url) {
    $('#editor-image-preview').src = image.data_url;
    $('#editor-image-preview').alt = image.name || '评测题图片预览';
  } else {
    $('#editor-image-preview').removeAttribute('src');
  }
}

async function chooseEditorImage(file) {
  if (!file) return;
  const allowedTypes = new Set(['image/png', 'image/jpeg', 'image/webp']);
  if (!allowedTypes.has(file.type)) {
    $('#editor-message').textContent = '请选择 PNG、JPEG 或 WebP 图片。';
    $('#editor-image').value = '';
    return;
  }
  if (file.size > 8 * 1024 * 1024) {
    $('#editor-message').textContent = '图片大小不能超过 8 MiB。';
    $('#editor-image').value = '';
    return;
  }
  const dataUrl = await new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.addEventListener('load', () => resolve(reader.result));
    reader.addEventListener('error', () => reject(new Error('无法读取所选图片。')));
    reader.readAsDataURL(file);
  });
  state.editingCase.image = { name: file.name, mime_type: file.type, data_url: dataUrl };
  $('#editor-message').textContent = '';
  renderEditorImage();
}

async function createCaseFromResult(variantName, row) {
  try {
    const item = await api('/api/cases/from-result', { method: 'POST', body: JSON.stringify({ evaluation_id: state.result.id, variant_name: variantName, case_id: row.case_id }) });
    openCaseEditor(item, true);
  } catch (error) {
    showError(`无法将此回答设为案例：${error.message}`);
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
    input: (() => {
      const input = parseEditorValue($('#editor-input').value, item.input);
      const question = $('#editor-question').value;
      if (input && typeof input === 'object' && !Array.isArray(input)) {
        return Object.hasOwn(item.input || {}, 'text') || question || state.editorIsNew
          ? { ...input, text: question }
          : input;
      }
      return typeof item.input === 'string' || question || state.editorIsNew ? question : input;
    })(),
    expected: parseEditorValue($('#editor-expected').value, item.expected),
    checks,
  };
  $('#save-case').disabled = true;
  $('#editor-message').textContent = '正在保存到已配置的 JSONL 数据集…';
  try {
    const url = state.editorIsNew ? '/api/cases' : `/api/cases/${encodeURIComponent(item.id)}`;
    const saved = await api(url, { method: state.editorIsNew ? 'POST' : 'PUT', body: JSON.stringify(caseToSave) });
    const index = state.cases.findIndex((candidate) => candidate.id === saved.id);
    if (index < 0) state.cases.push(saved); else state.cases[index] = saved;
    state.selected.add(saved.id);
    renderCases();
    $('#editor-message').textContent = '已保存。此案例可用于下一次评测。';
    $('#case-editor').hidden = true;
  } catch (error) {
    $('#editor-message').textContent = error.message;
  } finally {
    $('#save-case').disabled = false;
  }
}

function resultCaseTags(result, caseId) {
  const tags = (result.variants || []).flatMap((variant) => {
    const row = (variant.rows || []).find((item) => item.case_id === caseId);
    return Array.isArray(row?.tags) ? row.tags : [];
  });
  return [...new Set(tags)];
}

function renderInspectTagFilter(caseIds) {
  const tags = [...new Set(caseIds.flatMap((caseId) => resultCaseTags(state.result, caseId)))].sort((a, b) => a.localeCompare(b, 'zh-CN'));
  for (const tag of [...state.inspectTagFilter]) if (!tags.includes(tag)) state.inspectTagFilter.delete(tag);
  const host = $('#inspect-tag-filter');
  host.innerHTML = tags.length ? tags.map((tag) => `<label class="tag-filter-option"><input type="checkbox" value="${escapeHTML(tag)}" ${state.inspectTagFilter.has(tag) ? 'checked' : ''}><span>${escapeHTML(tag)}</span></label>`).join('') : '<span class="no-tags">本次评测没有标签快照</span>';
  host.querySelectorAll('input').forEach((input) => input.addEventListener('change', () => {
    if (input.checked) state.inspectTagFilter.add(input.value); else state.inspectTagFilter.delete(input.value);
    renderInspectCases();
  }));
  $('#inspect-tag-match').value = state.inspectTagMatch;
  $('#inspect-tag-match').disabled = tags.length === 0;
  $('#inspect-tag-filter-clear').hidden = state.inspectTagFilter.size === 0;
}

function updateEvaluationExportLinks() {
  if (!state.result) return;
  const params = new URLSearchParams();
  for (const tag of state.inspectTagFilter) params.append('tags', tag);
  if (state.inspectTagFilter.size) params.set('tag_match', state.inspectTagMatch);
  const query = params.toString();
  for (const format of ['jsonl', 'csv']) {
    $('#download-evaluation-' + format + '-link').href = `/api/evaluations/${encodeURIComponent(state.result.id)}/export.${format}${query ? `?${query}` : ''}`;
  }
}

function renderInspectCases() {
  const result = state.result;
  if (!result) return;
  const selected = $('#inspect-case').value;
  const minimumScoreValue = $('#inspect-score-min').value;
  const maximumScoreValue = $('#inspect-score-max').value;
  const minimumScore = minimumScoreValue === '' ? null : Number(minimumScoreValue);
  const maximumScore = maximumScoreValue === '' ? null : Number(maximumScoreValue);
  const scoreRangeValid = (minimumScore === null || (Number.isFinite(minimumScore) && minimumScore >= 0 && minimumScore <= 100))
    && (maximumScore === null || (Number.isFinite(maximumScore) && maximumScore >= 0 && maximumScore <= 100))
    && (minimumScore === null || maximumScore === null || minimumScore <= maximumScore);
  const hasScoreFilter = minimumScore !== null || maximumScore !== null;
  const caseIds = [];
  for (const variant of result.variants || []) {
    for (const row of variant.rows || []) if (!caseIds.includes(row.case_id)) caseIds.push(row.case_id);
  }
  renderInspectTagFilter(caseIds);
  const options = caseIds.map((id) => {
    const rows = (result.variants || []).map((variant) => (variant.rows || []).find((row) => row.case_id === id));
    const passed = rows.every((row) => row && rowPassed(row));
    const scores = rows.map((row) => row ? rowScorePercentage(row) : null);
    const matchesScore = !hasScoreFilter || (scoreRangeValid && scores.some((score) => score !== null
      && (minimumScore === null || score >= minimumScore)
      && (maximumScore === null || score <= maximumScore)));
    const tags = resultCaseTags(result, id);
    const matchesTags = !state.inspectTagFilter.size || (state.inspectTagMatch === 'all'
      ? [...state.inspectTagFilter].every((tag) => tags.includes(tag))
      : [...state.inspectTagFilter].some((tag) => tags.includes(tag)));
    return { id, item: findCase(id), passed, matchesTags, matchesScore };
  }).filter(({ passed, matchesTags, matchesScore }) => (!$('#inspect-failures').checked || !passed) && matchesTags && matchesScore);
  const scoreBounds = [
    minimumScore === null ? '' : `≥${minimumScore}`,
    maximumScore === null ? '' : `≤${maximumScore}`,
  ].filter(Boolean).join(' ');
  const scoreFilterStatus = !scoreRangeValid
    ? ' · 得分范围无效（需满足 0–100 且最低分不高于最高分）'
    : hasScoreFilter
      ? ` · 得分 ${scoreBounds}（任一版本）`
      : '';
  $('#inspect-tag-filter-status').textContent = `显示 ${options.length} / ${caseIds.length} 个案例${scoreFilterStatus}${state.inspectTagFilter.size ? ` · ${state.inspectTagFilter.size} 个标签（${state.inspectTagMatch === 'all' ? '全部' : '任一'}）` : ''}`;
  updateEvaluationExportLinks();
  $('#inspect-case').innerHTML = options.map(({ id, item, passed }) => `<option value="${escapeHTML(id)}">${passed ? '✓' : '×'} ${escapeHTML(item ? caseLabel(item) : id)}</option>`).join('');
  if (options.some(({ id }) => id === selected)) $('#inspect-case').value = selected;
  $('#inspect-case').disabled = options.length === 0;
  renderAnswers();
}

function sideBySideUrl(evaluationId, variantA, variantB) {
  const params = new URLSearchParams({ evaluation: evaluationId, variant_a: variantA, variant_b: variantB });
  return `/side-by-side-review?${params}`;
}

function renderSideBySideSummary(summary) {
  const host = $('#side-by-side-summary');
  const reviewed = Number(summary.reviewed || 0);
  const total = Number(summary.total || 0);
  host.innerHTML = `<div class="side-by-side-summary-counts">
    <div><strong>${Number(summary.a || 0)}</strong><span>A 更好</span></div>
    <div><strong>${Number(summary.tie || 0)}</strong><span>持平</span></div>
    <div><strong>${Number(summary.b || 0)}</strong><span>B 更好</span></div>
    <div><strong>${reviewed} / ${total}</strong><span>已审阅</span></div>
  </div><p class="side-by-side-summary-note">${escapeHTML(summary.a_name || $('#side-by-side-a').value)} 对比 ${escapeHTML(summary.b_name || $('#side-by-side-b').value)} · ${Number(summary.remaining || Math.max(total - reviewed, 0))} 条待审</p>`;
  $('#side-by-side-start').textContent = reviewed === total && total > 0 ? '查看或修改人工偏好' : reviewed > 0 ? '继续逐样本审阅' : '开始逐样本审阅';
}

async function loadSideBySideSummary(showLoading = true) {
  const result = state.result;
  const variantA = $('#side-by-side-a').value;
  const variantB = $('#side-by-side-b').value;
  if (!result || !variantA || !variantB || variantA === variantB) return;
  const requestId = ++state.sideBySideRequest;
  const reviewUrl = sideBySideUrl(result.id, variantA, variantB);
  $('#side-by-side-review-link').href = reviewUrl;
  $('#side-by-side-start').href = reviewUrl;
  const savedPair = (result.side_by_side_reviews || []).find((pair) =>
    (pair.variant_a === variantA && pair.variant_b === variantB) || (pair.variant_a === variantB && pair.variant_b === variantA));
  if (savedPair) {
    const summary = savedPair.summary || {};
    renderSideBySideSummary(savedPair.variant_a === variantA ? summary : {
      ...summary, a: summary.b, b: summary.a, a_name: variantA, b_name: variantB,
    });
  } else if (showLoading) {
    $('#side-by-side-summary').innerHTML = '<p class="loading-line">正在读取人工偏好…</p>';
  }
  const params = new URLSearchParams({ variant_a: variantA, variant_b: variantB });
  try {
    const data = await api(`/api/side-by-side-review/${encodeURIComponent(result.id)}?${params}`);
    if (requestId !== state.sideBySideRequest || state.result?.id !== result.id) return;
    result.side_by_side_reviews = (result.side_by_side_reviews || []).filter((pair) =>
      !((pair.variant_a === variantA && pair.variant_b === variantB) || (pair.variant_a === variantB && pair.variant_b === variantA)));
    result.side_by_side_reviews.push({ variant_a: variantA, variant_b: variantB, summary: data.summary });
    renderSideBySideSummary(data.summary || {});
  } catch (error) {
    if (requestId !== state.sideBySideRequest || state.result?.id !== result.id) return;
    $('#side-by-side-summary').innerHTML = `<p class="side-by-side-summary-error">无法读取人工偏好：${escapeHTML(error.message)}</p>`;
  }
}

function setupSideBySideSummary(result) {
  const panel = $('#side-by-side-summary-panel');
  const variants = (result.variants || []).filter((variant) => variant && typeof variant.name === 'string' && variant.name);
  const link = $('#side-by-side-review-link');
  link.hidden = variants.length < 2;
  panel.hidden = variants.length < 2;
  if (variants.length < 2) return;

  const selectA = $('#side-by-side-a');
  const selectB = $('#side-by-side-b');
  const keepPair = panel.dataset.evaluationId === result.id;
  const query = new URLSearchParams(location.search);
  const requestedPair = query.get('evaluation') === result.id || query.get('evaluation_id') === result.id;
  const reviewedPair = (result.side_by_side_reviews || []).find((pair) =>
    Number(pair.summary?.reviewed || 0) > 0
      && variants.some((variant) => variant.name === pair.variant_a)
      && variants.some((variant) => variant.name === pair.variant_b));
  const previousA = keepPair ? selectA.value : requestedPair ? query.get('variant_a') : reviewedPair?.variant_a || '';
  const previousB = keepPair ? selectB.value : requestedPair ? query.get('variant_b') : reviewedPair?.variant_b || '';
  const options = variants.map((variant) => `<option value="${escapeHTML(variant.name)}">${escapeHTML(variant.name)}</option>`).join('');
  selectA.innerHTML = options;
  selectB.innerHTML = options;
  selectA.value = variants.some((variant) => variant.name === previousA) ? previousA : variants[0].name;
  selectB.value = variants.some((variant) => variant.name === previousB && variant.name !== selectA.value)
    ? previousB
    : variants.find((variant) => variant.name !== selectA.value).name;
  panel.dataset.evaluationId = result.id;
  loadSideBySideSummary();
}

function keepSideBySidePairDistinct(changedSelect) {
  const selectA = $('#side-by-side-a');
  const selectB = $('#side-by-side-b');
  if (selectA.value !== selectB.value) return;
  const otherSelect = changedSelect === selectA ? selectB : selectA;
  const alternative = [...otherSelect.options].find((option) => option.value !== changedSelect.value);
  if (alternative) otherSelect.value = alternative.value;
}

function resultUrlParams(evaluationId) {
  const hashParams = new URLSearchParams(location.hash.replace(/^#/, ''));
  if (hashParams.get('evaluation') === evaluationId) return hashParams;
  const searchParams = new URLSearchParams(location.search);
  if (searchParams.get('evaluation') === evaluationId || searchParams.get('evaluation_id') === evaluationId) return searchParams;
  return new URLSearchParams();
}

function updatePromptComparisonUrl() {
  const result = state.result;
  if (!result) return;
  const params = resultUrlParams(result.id);
  params.set('evaluation', result.id);
  params.set('baseline', $('#prompt-baseline').value);
  params.set('candidate', $('#prompt-candidate').value);
  history.replaceState({}, '', `${location.pathname}${location.search}#${params}`);
}

function setupPromptComparison(result, savedParams = new URLSearchParams()) {
  const panel = $('#prompt-comparison');
  const baselineSelect = $('#prompt-baseline');
  const candidateSelect = $('#prompt-candidate');
  const variants = (result.variants || []).filter((variant) => variant && typeof variant.name === 'string' && variant.name);
  panel.hidden = variants.length < 2;
  state.promptComparison = null;
  const requestId = ++state.promptComparisonRequest;
  if (variants.length < 2) {
    panel.dataset.evaluationId = result.id;
    $('#prompt-comparison-summary').replaceChildren();
    $('#prompt-comparison-cases').replaceChildren();
    return;
  }

  const names = variants.map((variant) => variant.name);
  const keepPair = panel.dataset.evaluationId === result.id;
  const previousBaseline = keepPair ? baselineSelect.value : '';
  const previousCandidate = keepPair ? candidateSelect.value : '';
  const requestedBaseline = savedParams.get('baseline') || previousBaseline;
  const requestedCandidate = savedParams.get('candidate') || previousCandidate;
  const baseline = names.includes(requestedBaseline) ? requestedBaseline : names[0];
  const candidate = names.includes(requestedCandidate) && requestedCandidate !== baseline
    ? requestedCandidate : names.find((name) => name !== baseline);
  const options = variants.map((variant) => `<option value="${escapeHTML(variant.name)}">${escapeHTML(variant.name)}</option>`).join('');
  baselineSelect.innerHTML = options;
  candidateSelect.innerHTML = options;
  baselineSelect.value = baseline;
  candidateSelect.value = candidate;
  panel.dataset.evaluationId = result.id;
  $('#prompt-comparison-summary').innerHTML = '<p class="loading-line">正在读取已保存的评分…</p>';
  $('#prompt-comparison-cases').replaceChildren();
  updatePromptComparisonUrl();
  loadPromptComparison(requestId);
}

function keepPromptComparisonPairDistinct(changedSelect) {
  const baselineSelect = $('#prompt-baseline');
  const candidateSelect = $('#prompt-candidate');
  if (baselineSelect.value !== candidateSelect.value) return;
  const otherSelect = changedSelect === baselineSelect ? candidateSelect : baselineSelect;
  const alternative = [...otherSelect.options].find((option) => option.value !== changedSelect.value);
  if (alternative) otherSelect.value = alternative.value;
}

async function loadPromptComparison(requestId = ++state.promptComparisonRequest) {
  const result = state.result;
  if (!result) return;
  const baseline = $('#prompt-baseline').value;
  const candidate = $('#prompt-candidate').value;
  updatePromptComparisonUrl();
  $('#prompt-comparison-summary').innerHTML = '<p class="loading-line">正在读取已保存的评分…</p>';
  $('#prompt-comparison-cases').replaceChildren();
  const query = new URLSearchParams({ baseline, candidate });
  try {
    const comparison = await api(`/api/evaluations/${encodeURIComponent(result.id)}/prompt-comparison?${query}`);
    if (requestId !== state.promptComparisonRequest || state.result?.id !== result.id) return;
    state.promptComparison = comparison;
    renderPromptComparison(comparison);
  } catch (error) {
    if (requestId !== state.promptComparisonRequest || state.result?.id !== result.id) return;
    state.promptComparison = null;
    $('#prompt-comparison-summary').innerHTML = `<p class="prompt-comparison-error">无法读取提示词对比：${escapeHTML(error.message)}</p>`;
    $('#prompt-comparison-cases').replaceChildren();
  }
}

function promptComparisonStatus(status) {
  return ({ regression: '回归', improvement: '改进', unchanged: '持平', unavailable: '不可比较' })[status] || '不可比较';
}

function promptComparisonReason(reason) {
  return ({
    missing_baseline: '缺少基线版本结果',
    missing_candidate: '缺少候选版本结果',
    snapshot_mismatch: '案例内容已变化，无法直接比较',
    evaluation_error: '版本评测时发生错误',
    invalid_checks: '缺少有效评分检查项',
  })[reason] || '分数不可用';
}

function promptComparisonScore(score) {
  return score === null || score === undefined ? '—' : `${Number(score).toFixed(1)}%`;
}

function renderPromptComparison(comparison = state.promptComparison) {
  if (!comparison) return;
  const summary = comparison.summary || {};
  const total = (comparison.cases || []).length;
  $('#prompt-comparison-summary').innerHTML = `<div class="side-by-side-summary-counts">
    <div><strong>${Number(summary.regression || 0)}</strong><span>回归</span></div>
    <div><strong>${Number(summary.improvement || 0)}</strong><span>改进</span></div>
    <div><strong>${Number(summary.unchanged || 0)}</strong><span>持平</span></div>
    <div><strong>${Number(summary.unavailable || 0)}</strong><span>不可比较</span></div>
  </div><p class="side-by-side-summary-note">${escapeHTML(comparison.candidate || $('#prompt-candidate').value)} − ${escapeHTML(comparison.baseline || $('#prompt-baseline').value)} · 共 ${total} 个案例</p>`;
  const regressionsOnly = $('#prompt-regressions-only').checked;
  const cases = (comparison.cases || []).filter((item) => !regressionsOnly || item.status === 'regression');
  if (!cases.length) {
    $('#prompt-comparison-cases').innerHTML = `<p class="empty-inline">${regressionsOnly ? '没有发现回归案例。' : '本次评测没有可比较的案例。'}</p>`;
    return;
  }
  $('#prompt-comparison-cases').innerHTML = cases.map((item) => {
    const caseData = findCase(item.case_id);
    const status = item.status || 'unavailable';
    const change = item.change === null || item.change === undefined ? '—' : `${item.change > 0 ? '+' : ''}${Number(item.change).toFixed(1)} 分`;
    const detail = status === 'unavailable'
      ? promptComparisonReason(item.reason)
      : `${escapeHTML(comparison.baseline || $('#prompt-baseline').value)} ${promptComparisonScore(item.baseline_score)} → ${escapeHTML(comparison.candidate || $('#prompt-candidate').value)} ${promptComparisonScore(item.candidate_score)}`;
    return `<article class="comparison-case ${status}">
      <div class="comparison-case-head"><strong>${escapeHTML(caseData ? caseLabel(caseData) : item.case_id)}</strong><span class="change-pill ${status}">${promptComparisonStatus(status)}</span><span class="score-change">${escapeHTML(change)}</span><button class="text-button prompt-inspect" type="button" data-case-id="${escapeHTML(item.case_id)}">查看回答</button></div>
      <div class="change-labels">${detail}</div>
    </article>`;
  }).join('');
  $('#prompt-comparison-cases').querySelectorAll('.prompt-inspect').forEach((button) => {
    button.addEventListener('click', () => inspectPromptComparisonCase(button.dataset.caseId));
  });
}

function inspectPromptComparisonCase(caseId) {
  const result = state.result;
  const candidate = $('#prompt-candidate').value;
  if (!result || !caseId) return;
  $('#inspect-failures').checked = false;
  renderInspectCases();
  if (![...$('#inspect-case').options].some((option) => option.value === caseId)) return;
  $('#inspect-case').value = caseId;
  renderAnswers();
  const params = new URLSearchParams({
    evaluation: result.id,
    baseline: $('#prompt-baseline').value,
    candidate,
    variant_name: candidate,
    case_id: caseId,
  });
  history.replaceState({}, '', `${location.pathname}${location.search}#${params}`);
  $('#answer-grid').scrollIntoView({ behavior: 'smooth', block: 'start' });
}

function renderResult(result, rerunSource = null) {
  const savedParams = resultUrlParams(result.id);
  const isNewRevisionEvaluation = state.promptRevision.evaluationId !== result.id;
  if (state.result?.id !== result.id) {
    state.inspectTagFilter.clear();
    state.inspectTagMatch = 'any';
  }
  state.sweepResult = null;
  state.result = result;
  state.costReport = null;
  $('#cost-report-status').textContent = '';
  setCaseRerunStatus('');
  renderCostReport(result.cost_report || null);
  loadCostReport(result.id, result.cost_report || null);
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
  $('#compare-candidate-evaluation').value = result.id;
  const compareBaseline = $('#compare-baseline-evaluation');
  if (!state.evaluations.some((item) => item.id === compareBaseline.value && item.id !== result.id)) {
    compareBaseline.value = state.evaluations.find((item) => item.id !== result.id)?.id || '';
  }
  updateSavedEvaluationCompareControls();
  updateResultCompareLink(result);
  $('#regression-review-saved').hidden = false;
  $('#regression-review-saved').href = `/regression-review.html?baseline_id=${encodeURIComponent(result.id)}`;
  $('#model-value-map-link').href = `/model-value-map.html?evaluation_id=${encodeURIComponent(result.id)}`;
  $('#review-board-link').href = `/review-board.html?evaluation_id=${encodeURIComponent(result.id)}`;
  $('#regression-review-link').href = `/regression-review.html?baseline_id=${encodeURIComponent(result.id)}`;
  $('#download-evaluation-jsonl-link').href = `/api/evaluations/${encodeURIComponent(result.id)}/export.jsonl`;
  $('#download-evaluation-csv-link').href = `/api/evaluations/${encodeURIComponent(result.id)}/export.csv`;
  updateFailedCaseExport(result);
  setupSideBySideSummary(result);
  let failureDatasetLink = $('#failure-dataset-link');
  if (!failureDatasetLink) {
    failureDatasetLink = document.createElement('a');
    failureDatasetLink.id = 'failure-dataset-link';
    failureDatasetLink.className = 'secondary-button';
    failureDatasetLink.textContent = '生成下一轮数据集';
    $('#model-value-map-link').parentElement.append(failureDatasetLink);
  }
  failureDatasetLink.href = failureWorkbenchLink(result.id);
  state.errorBuckets = null;
  loadErrorBuckets(result.id);
  loadTagAggregation(result.id);
  const reviewButton = $('#blind-review-button');
  reviewButton.hidden = (result.variants || []).length < 2;
  reviewButton.href = `/blind-review?evaluation_id=${encodeURIComponent(result.id)}`;
  const caseCount = Number(result.case_count || 0);
  const date = result.created_at ? new Date(result.created_at).toLocaleString('zh-CN') : '刚刚';
  $('#run-meta').textContent = `${result.model || state.config.model || '已配置模型'} · ${caseCount} 个案例 · ${date}`;
  renderReportVariants(result);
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
  setupPromptComparison(result, savedParams);
  renderPromptRevisionCases();
  loadPromptRevisions(result.id);
  $('#conversation-results').hidden = true;
  const hashParams = new URLSearchParams({ evaluation: result.id });
  ['baseline', 'candidate', 'variant_name', 'case_id', 'dimension'].forEach((key) => {
    const value = savedParams.get(key);
    if (value) hashParams.set(key, value);
  });
  copyRerunSourceParams(hashParams, savedParams);
  if (rerunSource) {
    hashParams.set('source_evaluation_id', rerunSource.evaluationId);
    hashParams.set('source_case_id', rerunSource.caseId);
    hashParams.set('source_variant_name', rerunSource.variantName);
    hashParams.set('variant_name', rerunSource.variantName);
    hashParams.set('case_id', rerunSource.caseId);
  }
  history.replaceState({}, '', `${location.pathname}${location.search}#${hashParams}`);
  renderRerunSourceTrace(hashParams);
  $('#results-section').hidden = false;
  $('#empty-results').hidden = true;
  loadReviewNotesFilter(result.id);
  refreshBlindAction(result.id);
}

function renderRerunSourceTrace(params) {
  const host = $('#rerun-source-trace');
  const evaluationId = params.get('source_evaluation_id');
  const caseId = params.get('source_case_id');
  const variantName = params.get('source_variant_name');
  if (!evaluationId || !caseId || !variantName) {
    host.hidden = true;
    host.replaceChildren();
    return;
  }
  const sourceParams = new URLSearchParams({ evaluation: evaluationId, case_id: caseId, variant_name: variantName });
  const link = document.createElement('a');
  link.href = `${location.pathname}${location.search}#${sourceParams}`;
  link.textContent = `返回原评测 · ${variantName} · ${caseId}`;
  host.replaceChildren(document.createTextNode(`单案例重跑源自评测 ${evaluationId}。`), link);
  host.hidden = false;
}

function costNumber(value) {
  if (value === null || value === undefined || value === '') return null;
  const number = Number(value);
  return Number.isFinite(number) ? number : null;
}

function costTokens(value) {
  const number = costNumber(value);
  return number === null ? '未知' : new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 0 }).format(number);
}

function costMoney(value) {
  const number = costNumber(value);
  return number === null ? '未知' : new Intl.NumberFormat('en-US', {
    style: 'currency', currency: 'USD', minimumFractionDigits: 6, maximumFractionDigits: 6,
  }).format(number);
}

function renderCostReport(report) {
  const rows = $('#cost-report-rows');
  const editors = $('#cost-price-editors');
  const candidates = Array.isArray(report?.candidates) ? report.candidates : [];
  const prices = report?.prices && typeof report.prices === 'object' ? report.prices : {};
  if (!report) {
    rows.innerHTML = '<tr><td colspan="5" class="cost-report-empty">正在读取令牌用量…</td></tr>';
    editors.innerHTML = '<p class="cost-report-empty">选择评测后可填写单价。</p>';
    return;
  }
  if (!candidates.length) {
    rows.innerHTML = '<tr><td colspan="5" class="cost-report-empty">这份评测没有模型用量记录。</td></tr>';
    editors.innerHTML = '<p class="cost-report-empty">这份评测没有可配置价格的模型。</p>';
    return;
  }
  rows.innerHTML = candidates.map((candidate) => {
    const reasons = Array.isArray(candidate.cost_unknown_reasons) ? candidate.cost_unknown_reasons.join('；') : '';
    return `<tr>
      <td><strong>${escapeHTML(candidate.variant || '未命名版本')}</strong></td>
      <td>${escapeHTML(candidate.model || '未知模型')}</td>
      <td>${costTokens(candidate.total_input_tokens)}</td>
      <td>${costTokens(candidate.total_output_tokens)}</td>
      <td title="${escapeHTML(reasons)}"><strong>${costMoney(candidate.estimated_cost_usd)}</strong>${candidate.cost_status !== '已估算' && reasons ? `<small>${escapeHTML(reasons)}</small>` : ''}</td>
    </tr>`;
  }).join('');
  const models = [...new Set(candidates.map((candidate) => candidate.model).filter(Boolean))];
  editors.innerHTML = models.map((model) => {
    const price = prices[model] || {};
    const inputPrice = costNumber(price.input_price_per_million);
    const outputPrice = costNumber(price.output_price_per_million);
    return `<div class="cost-price-editor" data-model="${escapeHTML(model)}">
      <div class="cost-price-model"><strong>${escapeHTML(model)}</strong><span>USD / 百万 tokens</span></div>
      <label><span>输入单价</span><div class="cost-price-input"><span>$</span><input data-price="input" type="number" min="0" step="any" placeholder="未填写" value="${inputPrice === null ? '' : escapeHTML(inputPrice)}" aria-label="${escapeHTML(model)} 输入单价"></div></label>
      <label><span>输出单价</span><div class="cost-price-input"><span>$</span><input data-price="output" type="number" min="0" step="any" placeholder="未填写" value="${outputPrice === null ? '' : escapeHTML(outputPrice)}" aria-label="${escapeHTML(model)} 输出单价"></div></label>
      <div class="cost-price-actions"><button class="text-button save-cost-price" type="button">保存单价</button><button class="text-button clear-cost-price" type="button">清除单价</button></div>
    </div>`;
  }).join('');
  editors.querySelectorAll('.save-cost-price').forEach((button) => button.addEventListener('click', () => saveCostPrice(button.closest('.cost-price-editor'))));
  editors.querySelectorAll('.clear-cost-price').forEach((button) => button.addEventListener('click', () => clearCostPrice(button.closest('.cost-price-editor'))));
}

function applyCostReport(data) {
  const report = data?.cost_report || data;
  if (!report || !Array.isArray(report.candidates)) throw new Error('费用报告格式无效');
  state.costReport = report;
  renderCostReport(report);
}

async function loadCostReport(evaluationId, report = null) {
  if (report && Array.isArray(report.candidates)) {
    applyCostReport(report);
    return;
  }
  $('#cost-report-status').textContent = '正在读取用量与单价…';
  try {
    const result = await api(`/api/evaluations/${encodeURIComponent(evaluationId)}`);
    if (state.result?.id !== evaluationId) return;
    applyCostReport(result.cost_report);
    $('#cost-report-status').textContent = '';
  } catch (error) {
    if (state.result?.id !== evaluationId) return;
    $('#cost-report-rows').innerHTML = '<tr><td colspan="5" class="cost-report-empty">用量报告暂不可用。</td></tr>';
    $('#cost-report-status').textContent = `读取用量失败：${error.message}`;
  }
}

function costEditorValues(editor) {
  return Object.fromEntries([...editor.querySelectorAll('[data-price]')].map((input) => [input.dataset.price, costNumber(input.value)]));
}

async function saveCostPrice(editor) {
  if (!editor || !state.result) return;
  const evaluationId = state.result.id;
  const model = editor.dataset.model;
  const values = costEditorValues(editor);
  if ([...editor.querySelectorAll('[data-price]')].some((input) => input.value !== '' && (costNumber(input.value) === null || costNumber(input.value) < 0))) {
    $('#cost-report-status').textContent = '请输入有效的非负单价。';
    return;
  }
  const button = editor.querySelector('.save-cost-price');
  button.disabled = true;
  $('#cost-report-status').textContent = `正在保存 ${model} 的单价…`;
  try {
    const data = await api(`/api/evaluations/${encodeURIComponent(evaluationId)}/model-value-map/prices`, {
      method: 'PATCH',
      body: JSON.stringify({ model, price: { input_price_per_million: values.input, output_price_per_million: values.output } }),
    });
    if (state.result?.id !== evaluationId) return;
    applyCostReport(data);
    $('#cost-report-status').textContent = `${model} 的单价已保存，费用估算已更新。`;
  } catch (error) {
    if (state.result?.id !== evaluationId) return;
    $('#cost-report-status').textContent = `保存单价失败：${error.message}`;
  } finally {
    if (state.result?.id === evaluationId) {
      const activeEditor = [...$('#cost-price-editors').querySelectorAll('.cost-price-editor')].find((item) => item.dataset.model === model);
      if (activeEditor) activeEditor.querySelector('.save-cost-price').disabled = false;
    }
  }
}

async function clearCostPrice(editor) {
  if (!editor || !state.result) return;
  const evaluationId = state.result.id;
  const model = editor.dataset.model;
  const button = editor.querySelector('.clear-cost-price');
  button.disabled = true;
  $('#cost-report-status').textContent = `正在清除 ${model} 的单价…`;
  try {
    const data = await api(`/api/evaluations/${encodeURIComponent(evaluationId)}/model-value-map/prices/${encodeURIComponent(model)}`, { method: 'DELETE' });
    if (state.result?.id !== evaluationId) return;
    applyCostReport(data);
    $('#cost-report-status').textContent = `${model} 的单价已清除，相关费用显示为未知。`;
  } catch (error) {
    if (state.result?.id !== evaluationId) return;
    $('#cost-report-status').textContent = `清除单价失败：${error.message}`;
    button.disabled = false;
  }
}

function updateReportLinks() {
  const selected = [...$('#report-variant-options').querySelectorAll('input:checked')]
    .map((input) => state.result?.variants?.[Number(input.value)]?.name)
    .filter(Boolean);
  const summary = $('#report-variant-summary');
  const viewLink = $('#view-report-link');
  const downloadLink = $('#download-report-link');
  summary.textContent = selected.length === 0
    ? '分享报告：尚未选择模型'
    : selected.length === (state.result?.variants || []).length
      ? `分享报告：全部 ${selected.length} 个模型 / 版本`
      : `分享报告：已选 ${selected.length} 个模型 / 版本`;
  const disabled = selected.length === 0;
  const base = `/api/evaluations/${encodeURIComponent(state.result?.id || '')}/report.html`;
  const query = new URLSearchParams();
  selected.forEach((name) => query.append('variant', name));
  const downloadQuery = new URLSearchParams(query);
  downloadQuery.append('download', '1');
  viewLink.href = disabled ? '#' : `${base}?${query}`;
  downloadLink.href = disabled ? '#' : `${base}?${downloadQuery}`;
  for (const link of [viewLink, downloadLink]) {
    link.setAttribute('aria-disabled', String(disabled));
    link.tabIndex = disabled ? -1 : 0;
  }
}

function renderReportVariants(result) {
  const variants = result.variants || [];
  $('#report-picker').hidden = variants.length < 2;
  $('#report-variant-options').innerHTML = variants.map((variant, index) => {
    const name = variant.name || `版本 ${index + 1}`;
    const model = variant.model || result.model || state.config.model || '模型未注明';
    return `<label><input type="checkbox" value="${index}" checked><span>${escapeHTML(name)} · ${escapeHTML(model)}</span></label>`;
  }).join('');
  updateReportLinks();
}

$('#report-variant-options').addEventListener('change', updateReportLinks);
for (const link of [$('#view-report-link'), $('#download-report-link')]) {
  link.addEventListener('click', (event) => {
    if (link.getAttribute('aria-disabled') === 'true') event.preventDefault();
  });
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
    const label = session?.revealed ? '查看盲审结果' : session ? '继续盲审' : '盲审答案';
    if (isActiveResult) button.textContent = label;
    if (isSelectedRun) savedButton.textContent = label;
  } catch (_) {
    if (isActiveResult) {
      button.hidden = false;
      button.textContent = '盲审答案';
    }
    if (isSelectedRun) {
      savedButton.hidden = false;
      savedButton.textContent = '盲审';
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
  $('#provider-label').textContent = '盲审模式';
  if (!session.revealed) {
    $('#variants').replaceChildren();
    $('#leaderboard').replaceChildren();
    $('#answer-grid').replaceChildren();
    $('#inspect-context').replaceChildren();
    $('#run-meta').textContent = '';
  }
  $('#blind-title').textContent = session.revealed ? '盲审结果已揭晓' : '匿名比较答案';
  $('#blind-summary').textContent = session.revealed
    ? `答案身份已显示。模型：${session.model || '未知'}。统计数据仅反映本次盲审。`
    : '在每个评审维度完成所有比较前，模型和提示词身份都会保持隐藏。';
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
  $('#blind-comparison').innerHTML = comparisons.map((item, index) => `<option value="${escapeHTML(item.id)}">${escapeHTML(item.label || `示例 ${index + 1}`)} · 答案对 ${item.number || index + 1}</option>`).join('');
  $('#blind-comparison').value = state.blindComparisonId;
  const progress = session.progress?.by_criterion?.[state.blindCriterion] || { voted: 0, total: comparisons.length };
  const criterionNames = { correctness: '正确性', usefulness: '实用性', preference: '偏好' };
  $('#blind-progress').textContent = `${criterionNames[state.blindCriterion]}：已完成 ${progress.voted}/${progress.total} 项 · 总进度 ${session.progress?.voted || 0}/${session.progress?.total || 0}`;
  const choice = selected && blindVote(selected.id, state.blindCriterion)?.choice;
  if (!selected) {
    $('#blind-pair').innerHTML = '<p class="empty-inline">本次评测没有可比较的答案对。</p>';
  } else {
    const caseInput = selected.input === undefined ? '' : `<details class="case-context"><summary>案例输入</summary><pre>${escapeHTML(JSON.stringify(selected.input, null, 2))}</pre></details>`;
    $('#blind-pair').innerHTML = `${caseInput}<div class="blind-answer-grid">
      <article class="blind-answer"><div class="blind-answer-label">答案甲</div><pre>${escapeHTML(selected.left?.response || '（空回答）')}</pre><button id="blind-left" class="secondary-button blind-vote ${choice === 'left' ? 'selected' : ''}" data-choice="left" type="button">选择甲</button></article>
      <article class="blind-answer"><div class="blind-answer-label">答案乙</div><pre>${escapeHTML(selected.right?.response || '（空回答）')}</pre><button id="blind-right" class="secondary-button blind-vote ${choice === 'right' ? 'selected' : ''}" data-choice="right" type="button">选择乙</button></article>
    </div><div class="blind-tie-actions"><button id="blind-tie" class="secondary-button blind-vote ${choice === 'tie' ? 'selected' : ''}" data-choice="tie" type="button">平局</button><button id="blind-skip" class="secondary-button blind-vote ${choice === 'skip' ? 'selected' : ''}" data-choice="skip" type="button">跳过此答案对</button></div>`;
    $('#blind-pair').querySelectorAll('.blind-vote').forEach((button) => button.addEventListener('click', () => submitBlindVote(button.dataset.choice)));
  }
  $('#blind-message').textContent = '';
  $('#blind-reveal').disabled = (session.progress?.voted || 0) < (session.progress?.total || 0) || !session.progress?.total;
}

function renderBlindResults(session) {
  const criterion = $('#blind-results-criterion').value || state.blindCriterion;
  state.blindCriterion = criterion;
  const leaderboard = session.leaderboards?.[criterion] || [];
  $('#blind-leaderboard').innerHTML = `<div class="blind-table-wrap"><table class="blind-table"><thead><tr><th>排名</th><th>提示词</th><th>胜</th><th>平</th><th>负</th><th>跳过</th><th>投票数</th><th>比较数</th><th>得分</th></tr></thead><tbody>${leaderboard.map((item) => `<tr><td>${item.place}</td><th scope="row">${escapeHTML(item.name)}</th><td>${item.wins}</td><td>${item.ties}</td><td>${item.losses}</td><td>${item.skips}</td><td>${item.votes}</td><td>${item.comparisons}</td><td>${item.points}</td></tr>`).join('')}</tbody></table></div>`;
  $('#blind-revealed').innerHTML = (session.comparisons || []).map((comparison) => {
    const votes = (session.votes || []).filter((vote) => vote.comparison_id === comparison.id);
    const voteSummary = ['correctness', 'usefulness', 'preference'].map((key) => {
      const vote = votes.find((item) => item.criterion === key);
      const outcome = vote?.choice === 'left' ? comparison.left?.name
        : vote?.choice === 'right' ? comparison.right?.name
          : vote?.choice === 'tie' ? '平局' : vote?.choice === 'skip' ? '已跳过' : '—';
      const criterionNames = { correctness: '正确性', usefulness: '实用性', preference: '偏好' };
      return `<span><strong>${criterionNames[key]}</strong> ${escapeHTML(outcome)}</span>`;
    }).join('');
    return `<article class="revealed-comparison"><div class="revealed-comparison-head"><h4>${escapeHTML(comparison.case_id || comparison.label)}</h4><div class="revealed-votes">${voteSummary}</div></div>
      <div class="blind-answer-grid"><article class="blind-answer"><div class="blind-answer-label">${escapeHTML(comparison.left?.name || '答案甲')}</div><pre>${escapeHTML(comparison.left?.response || '（空回答）')}</pre><details><summary>提示词模板</summary><pre>${escapeHTML(comparison.left?.template || '')}</pre></details></article>
      <article class="blind-answer"><div class="blind-answer-label">${escapeHTML(comparison.right?.name || '答案乙')}</div><pre>${escapeHTML(comparison.right?.response || '（空回答）')}</pre><details><summary>提示词模板</summary><pre>${escapeHTML(comparison.right?.template || '')}</pre></details></article></div></article>`;
  }).join('');
}

async function submitBlindVote(choice) {
  const session = state.blindSession;
  if (!session || !state.blindComparisonId) return;
  const currentIndex = session.comparisons.findIndex((item) => item.id === state.blindComparisonId);
  $('#blind-message').textContent = '正在保存投票…';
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
  if (!evaluationId) return showError('请选择要进行盲审的已保存评测。');
  const buttons = [$('#blind-judge-button'), $('#blind-saved-evaluation')];
  buttons.forEach((button) => { button.disabled = true; });
  try {
    const session = await api('/api/blind-judging', { method: 'POST', body: JSON.stringify({ evaluation_id: evaluationId }) });
    state.blindCriterion = 'correctness';
    state.blindComparisonId = '';
    showBlindSession(session);
  } catch (error) {
    showError(`无法打开盲审：${error.message}`);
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
      <div class="conversation-candidate-top"><span class="variant-index">${String(index + 1).padStart(2, '0')}</span><input class="conversation-candidate-name" aria-label="候选项 ${index + 1} 名称" maxlength="80" value="${escapeHTML(candidate.name || `候选项 ${index + 1}`)}"><button class="remove-variant remove-candidate" type="button" aria-label="移除候选项" title="移除候选项">×</button></div>
      <label class="conversation-model-label">模型 <input class="conversation-candidate-model" aria-label="${escapeHTML(candidate.name || `候选项 ${index + 1}`)} 使用的模型" value="${escapeHTML(candidate.model || state.config.model || '')}" placeholder="使用已配置的模型"></label>
      <label class="template-label">系统提示词</label><textarea class="conversation-system-prompt" aria-label="${escapeHTML(candidate.name || `候选项 ${index + 1}`)} 的系统提示词" spellcheck="false">${escapeHTML(candidate.system_prompt || '')}</textarea>
    </article>`).join('');
  const turnHost = $('#conversation-turns');
  turnHost.innerHTML = state.conversationDraft.turns.map((turn, index) => {
    const choices = [['contains', '包含'], ['exact', '完全匹配'], ['regex', '正则表达式'], ['json_parse', '有效 JSON']]
      .map(([value, label]) => `<option value="${value}">${label}</option>`).join('');
    const checks = Array.isArray(turn.checks) && turn.checks.length ? turn.checks : [{ type: 'contains', value: '' }];
    const checkRows = checks.map((check) => {
      const rawKind = String(check.type || '').toLowerCase().replace('-', '_');
      const kind = ['json', 'valid_json', 'json_parse'].includes(rawKind) ? 'json_parse' : ['exact_match'].includes(rawKind) ? 'exact' : ['exact', 'contains', 'regex'].includes(rawKind) ? rawKind : 'contains';
      const checkValue = kind === 'regex' ? check.pattern || '' : check.expected ?? check.value ?? '';
      const checkChoices = choices.replace(`value="${kind}"`, `value="${kind}" selected`);
      return `<div class="turn-check-row"><select class="turn-check-type" aria-label="回答检查类型">${checkChoices}</select><input class="turn-check-value" aria-label="预期回答内容" placeholder="预期文本或匹配模式" value="${escapeHTML(checkValue)}" ${kind === 'json_parse' ? 'hidden' : ''}><button type="button" class="text-button remove-turn-check" aria-label="移除回答检查项" ${checks.length <= 1 ? 'disabled' : ''}>×</button></div>`;
    }).join('');
    return `<article class="conversation-turn">
      <span class="conversation-turn-index">${String(index + 1).padStart(2, '0')}</span>
      <label>用户发言<textarea class="turn-user" rows="3" placeholder="用户应该说什么？">${escapeHTML(turn.user || '')}</textarea></label>
      <div class="turn-check"><div class="turn-check-title">回答检查项 <button type="button" class="text-button add-turn-check">＋ 添加检查项</button></div><div class="turn-check-list">${checkRows}</div>
        <div class="turn-actions"><button type="button" class="text-button move-turn-up" ${index === 0 ? 'disabled' : ''}>↑ 上移</button><button type="button" class="text-button move-turn-down" ${index === state.conversationDraft.turns.length - 1 ? 'disabled' : ''}>↓ 下移</button><button type="button" class="text-button remove-turn">移除</button></div>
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
    field.closest('.conversation-candidate').querySelector('.conversation-system-prompt').setAttribute('aria-label', `${field.value || '候选项'}的系统提示词`);
    field.closest('.conversation-candidate').querySelector('.conversation-candidate-model').setAttribute('aria-label', `${field.value || '候选项'}使用的模型`);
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
  select.innerHTML = `<option value="">选择已保存的对话…</option>${rows.map((item) => {
    const date = item.created_at ? new Date(item.created_at).toLocaleString('zh-CN') : '已保存的评测';
    return `<option value="${escapeHTML(item.id)}">${escapeHTML(date)} · ${item.candidate_count ?? item.leaderboard?.length ?? 0} 个候选项 · ${item.turn_count ?? 0} 轮</option>`;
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
  const date = result.created_at ? new Date(result.created_at).toLocaleString('zh-CN') : '刚刚';
  $('#conversation-run-meta').textContent = `${result.provider || state.config.provider || '服务提供方'} / ${result.model || state.config.model || '已配置模型'} · ${candidates.length} 个候选项 · ${turns.length} 轮 · ${date}`;
  $('#conversation-export').href = `/api/conversation-runs/${encodeURIComponent(result.id)}/export.json`;

  const summaries = candidates.map((candidate, candidateIndex) => {
    const candidateTurns = turns.map((_, index) => conversationTurnFor(candidate, index));
    const manualReviews = result.manual_reviews?.[candidateIndex] || {};
    const manualOnly = candidateTurns.some((turn) => turn.passed == null && !turn.error && !turn.checks?.length);
    const reviewedTurns = candidateTurns.filter((_, index) => manualReviews[index + 1]?.status).length;
    const passedTurns = manualOnly
      ? candidateTurns.filter((_, index) => manualReviews[index + 1]?.status === 'pass').length
      : candidateTurns.filter((turn) => turn.passed === true || (turn.passed === undefined && turn.checks?.length && turn.checks.every((check) => check.passed))).length;
    const passed = manualOnly
      ? reviewedTurns === turns.length && passedTurns === turns.length
      : typeof candidate.passed === 'boolean' ? candidate.passed : passedTurns === turns.length && candidateTurns.every((turn) => !turn.error);
    return { candidate, passed, passedTurns, turnCount: turns.length, manualOnly, reviewedTurns };
  });
  const ranked = result.leaderboard?.length ? result.leaderboard : summaries.map(({ candidate, passed, passedTurns, turnCount }) => ({ name: candidate.name, passed, passed_turns: passedTurns, turn_count: turnCount }));
  $('#conversation-scoreboard').innerHTML = ranked.map((item, index) => {
    const summary = summaries.find(({ candidate }) => candidate.name === item.name);
    const manualOnly = summary?.manualOnly || false;
    const passed = manualOnly ? summary.passed : typeof item.passed === 'boolean' ? item.passed : summary?.passed || false;
    const passedTurns = manualOnly ? summary.passedTurns : item.passed_turns ?? summary?.passedTurns ?? 0;
    const count = item.turn_count ?? summary?.turnCount ?? turns.length;
    const finalPassed = typeof item.final_passed === 'boolean' ? item.final_passed : summary?.candidate.final_passed;
    const candidateIndex = candidates.findIndex((candidate) => candidate.name === item.name);
    const finalOutcome = typeof finalPassed === 'boolean' ? ` · 最后一轮${finalPassed ? '通过' : '未通过'}` : '';
    const candidate = summary?.candidate;
    const tokenUsage = candidate?.token_usage;
    const totalTokens = tokenUsage?.total_tokens;
    const timing = candidate?.avg_latency_ms == null ? '' : ` · 平均 ${displayLatency(candidate.avg_latency_ms)}`;
    const tokens = totalTokens == null ? '' : ` · ${totalTokens} 个令牌`;
    const pending = manualOnly && summary.reviewedTurns < count;
    const progress = manualOnly ? `${summary.reviewedTurns}/${count} 轮已标记 · ${passedTurns} 轮通过` : `${passedTurns}/${count} 轮通过${finalOutcome}`;
    const status = pending ? '待完成人工评审' : passed ? '✓ 通过' : '× 未通过';
    const cardState = pending ? 'pending' : passed ? 'pass' : 'fail';
    return `<article class="conversation-score-card ${cardState}"><div><strong>${index === 0 ? '★ ' : ''}${escapeHTML(item.name)}</strong><small>${progress}${timing}${tokens}</small></div><div class="answer-actions"><span class="status-pill ${cardState}">${status}</span><button class="conversation-rerun" type="button" data-candidate-index="${candidateIndex}">编辑并重跑</button></div></article>`;
  }).join('');
  $('#conversation-scoreboard').querySelectorAll('.conversation-rerun').forEach((button) => button.addEventListener('click', () => {
    editAndRerunCandidate(Number(button.dataset.candidateIndex));
  }));
  $('#conversation-timeline').innerHTML = turns.map((turn, index) => {
    const replies = candidates.map((candidate, candidateIndex) => {
      const row = conversationTurnFor(candidate, index);
      const checks = (row.checks || []).map((check) => `<div class="check-line ${check.passed ? 'pass' : 'fail'}"><span class="check-mark">${check.passed ? '✓' : '×'}</span><span>${escapeHTML(checkTypeLabel(check.type))}${check.detail ? `<span class="check-detail"> — ${escapeHTML(check.detail)}</span>` : ''}</span></div>`).join('');
      const passed = row.passed === true || (row.passed === undefined && checks && row.checks?.length && row.checks.every((check) => check.passed));
      const review = result.manual_reviews?.[candidateIndex]?.[index + 1] || {};
      const reviewPending = !review.status && row.passed == null && !row.error && !row.checks?.length;
      const turnPassed = review.status ? review.status === 'pass' : passed;
      const turnState = review.status ? (turnPassed ? 'pass' : 'fail') : reviewPending ? 'pending' : turnPassed ? 'pass' : 'fail';
      const turnStatus = review.status === 'pass' ? '人工标记通过' : review.status === 'fail' ? '人工标记未通过' : reviewPending ? '待人工判断' : `自动检查${passed ? '通过' : '未通过'}`;
      const judge = row.judge;
      const judgeCard = judge ? `<div class="conversation-judge-outcome ${judge.passed === true ? 'pass' : judge.passed === false || judge.error ? 'fail' : ''}"><strong>模型评分${judge.score == null ? '' : ` · ${escapeHTML(judge.score)}/5`}${typeof judge.passed === 'boolean' ? ` · ${judge.passed ? '通过' : '未通过'}` : ''}</strong>${judge.model ? `<span>${escapeHTML(judge.model)}</span>` : ''}<p>${escapeHTML(judge.reason || judge.error || '没有可显示的评分说明。')}</p></div>` : '';
      return `<article class="conversation-reply ${turnState}"><div class="conversation-reply-head"><strong>${escapeHTML(candidate.name)}</strong><span class="status-pill ${turnState}">${turnStatus}</span></div>${row.error ? `<p class="conversation-error">${escapeHTML(row.error)}</p>` : ''}<div class="answer-meta"><span>${escapeHTML(candidate.model || result.model || state.config.model || '已配置模型')} · 助手实际回答</span><span>${displayLatency(row.latency_ms)} · ${escapeHTML(turnTokenSummary(row))}</span></div><pre class="response">${escapeHTML(row.response || '（无回答）')}</pre>${checks ? `<div class="checks">${checks}</div>` : ''}${judgeCard}${row.history ? `<details class="case-context"><summary>本轮回答后的对话历史</summary><pre class="response">${escapeHTML(JSON.stringify(row.history, null, 2))}</pre></details>` : ''}<div class="conversation-manual-review"><label>人工标记<select class="conversation-review-status" aria-label="${escapeHTML(candidate.name)}第 ${index + 1} 轮人工标记"><option value="" ${review.status ? '' : 'selected'}>待标记</option><option value="pass" ${review.status === 'pass' ? 'selected' : ''}>通过</option><option value="fail" ${review.status === 'fail' ? 'selected' : ''}>未通过</option></select></label><label>备注<textarea class="conversation-review-note" maxlength="4000" rows="2" aria-label="${escapeHTML(candidate.name)}第 ${index + 1} 轮备注">${escapeHTML(review.note || '')}</textarea></label><div class="conversation-review-actions"><button class="text-button save-conversation-review" type="button" data-candidate-index="${candidateIndex}" data-turn-number="${index + 1}">保存标记</button><span class="conversation-review-save-status" role="status" aria-live="polite"></span></div></div></article>`;
    }).join('');
    return `<section class="panel conversation-turn-result"><div class="conversation-turn-result-head"><span class="conversation-turn-index">${String(index + 1).padStart(2, '0')}</span><h3>第 ${index + 1} 轮</h3></div><div class="conversation-user-message">${escapeHTML(turn.user || '')}</div><div class="conversation-replies">${replies}</div></section>`;
  }).join('');
  $('#conversation-results').hidden = false;
  $('#conversation-empty').hidden = true;
  $('#conversation-timeline').querySelectorAll('.save-conversation-review').forEach((button) => {
    button.addEventListener('click', () => saveConversationReview(button));
  });
  history.replaceState({}, '', `${location.pathname}${location.search}#conversation=${encodeURIComponent(result.id)}`);
}

function refreshManualReviewSummary(candidateIndex) {
  const candidate = state.conversationResult?.candidates?.[candidateIndex];
  if (!candidate) return;
  const turns = conversationTurnsOf(state.conversationResult);
  const reviews = state.conversationResult.manual_reviews?.[candidateIndex] || {};
  const reviewed = turns.filter((_, index) => reviews[index + 1]?.status).length;
  const passed = turns.filter((_, index) => reviews[index + 1]?.status === 'pass').length;
  const card = [...$('#conversation-scoreboard').querySelectorAll('.conversation-rerun')]
    .find((button) => Number(button.dataset.candidateIndex) === candidateIndex)?.closest('.conversation-score-card');
  if (!card) return;
  const pending = reviewed < turns.length;
  const stateClass = pending ? 'pending' : passed === turns.length ? 'pass' : 'fail';
  const timing = candidate.avg_latency_ms == null ? '' : ` · 平均 ${displayLatency(candidate.avg_latency_ms)}`;
  const tokens = candidate.token_usage?.total_tokens == null ? '' : ` · ${candidate.token_usage.total_tokens} 个令牌`;
  card.className = `conversation-score-card ${stateClass}`;
  card.querySelector('small').textContent = `${reviewed}/${turns.length} 轮已标记 · ${passed} 轮通过${timing}${tokens}`;
  const badge = card.querySelector('.status-pill');
  badge.className = `status-pill ${stateClass}`;
  badge.textContent = pending ? '待完成人工评审' : passed === turns.length ? '✓ 通过' : '× 未通过';
}

async function saveConversationReview(button) {
  const card = button.closest('.conversation-manual-review');
  const status = card.querySelector('.conversation-review-status').value;
  const note = card.querySelector('.conversation-review-note').value;
  const message = card.querySelector('.conversation-review-save-status');
  const result = state.conversationResult;
  if (!result) return;

  button.disabled = true;
  message.textContent = '正在保存…';
  try {
    const saved = await api(`/api/conversation-runs/${encodeURIComponent(result.id)}/reviews`, {
      method: 'POST',
      body: JSON.stringify({
        candidate_index: Number(button.dataset.candidateIndex),
        turn_number: Number(button.dataset.turnNumber),
        status,
        note,
      }),
    });
    result.manual_reviews = saved.manual_reviews;
    const reviewState = status === 'pass' ? 'pass' : status === 'fail' ? 'fail' : 'pending';
    const reply = button.closest('.conversation-reply');
    reply.classList.remove('pass', 'fail', 'pending');
    reply.classList.add(reviewState);
    const badge = reply.querySelector('.conversation-reply-head .status-pill');
    badge.className = `status-pill ${reviewState}`;
    badge.textContent = status === 'pass' ? '人工标记通过' : status === 'fail' ? '人工标记未通过' : '待人工判断';
    refreshManualReviewSummary(Number(button.dataset.candidateIndex));
    message.textContent = '已保存';
  } catch (error) {
    message.textContent = `保存失败：${error.message}`;
  } finally {
    button.disabled = false;
  }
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
    $('#conversation-error').textContent = `无法打开已保存的对话：${error.message}`;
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
  $('#conversation-run-note').textContent = `在上方编辑“${candidate.name}”，重跑时将从第 1 轮开始并使用全新对话历史。`;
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
  $('#hero-title').textContent = conversations ? '检查模型能否记住前文要求' : sweeps ? 'Find which wording improves answers.' : 'Find the prompt that holds up.';
  $('#hero-intro').textContent = conversations ? '依次发送多轮用户消息，查看各模型的逐轮回答、检查结果与实际对话上下文。' : sweeps ? 'Compare a small grid of wording choices against the same cases and model. Preview every prompt before sending it.' : 'Run your own cases against real model responses. Compare the score, then inspect every answer that passed or failed.';
  $('#case-stat').hidden = conversations;
  $('#provider-label').textContent = [state.config.provider, state.config.model].filter(Boolean).join(' · ') || '评测服务已连接';
}

async function runConversation() {
  saveConversationDraft();
  const conversation = state.conversationDraft;
  if (!conversation.candidates.length || conversation.candidates.some((candidate) => !candidate.name || !candidate.system_prompt.trim())) {
    $('#conversation-error').textContent = '每个候选项都需要填写名称和系统提示词。';
    $('#conversation-error').hidden = false;
    return;
  }
  if (!conversation.turns.length || conversation.turns.some((turn) => !turn.user.trim() || !turn.checks?.length || turn.checks.some((check) => !check.type || (check.type === 'regex' ? !check.pattern?.trim() : check.type !== 'json_parse' && !check.value?.trim())))) {
    $('#conversation-error').textContent = '请至少添加一轮完整的用户发言，并为每轮设置回答检查项。';
    $('#conversation-error').hidden = false;
    return;
  }
  $('#conversation-error').hidden = true;
  const button = $('#run-conversation');
  button.disabled = true;
  $('#conversation-progress').hidden = false;
  $('#conversation-progress-label').textContent = `正在运行 ${conversation.candidates.length} 个候选项，共 ${conversation.turns.length} 轮。正在等待模型实际回答…`;
  try {
    const result = await api('/api/conversation-runs', { method: 'POST', body: JSON.stringify(conversation) });
    renderConversationResult(result);
    $('#conversation-results').scrollIntoView({ behavior: 'smooth', block: 'start' });
  } catch (error) {
    $('#conversation-error').textContent = `对话评测未能完成：${error.message}`;
    $('#conversation-error').hidden = false;
  } finally {
    button.disabled = false;
    $('#conversation-progress').hidden = true;
  }
}

function budgetRunLabel(evaluation) {
  const date = evaluation.created_at ? new Date(evaluation.created_at).toLocaleString() : '已保存评测';
  return `${evaluation.provider || state.config.provider || '服务提供方'} / ${evaluation.model || state.config.model || '模型'} · ${date}`;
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
  $('#budget-tags').innerHTML = tags.length ? tags.map((tag) => `<label class="tag-filter-option"><input type="checkbox" value="${escapeHTML(tag)}" ${state.budgetTags.has(tag) ? 'checked' : ''}><span>${escapeHTML(tag)}</span></label>`).join('') : '<span class="no-tags">已保存案例没有标签</span>';
  $('#budget-tags').querySelectorAll('input').forEach((input) => input.addEventListener('change', () => {
    if (input.checked) state.budgetTags.add(input.value); else state.budgetTags.delete(input.value);
  }));

  $('#budget-runs').innerHTML = evaluations.length ? evaluations.map((evaluation) => {
    const caseCount = evaluation.case_count ?? evaluation.selected_case_ids?.length ?? 0;
    return `<label class="budget-run-option"><input type="checkbox" value="${escapeHTML(evaluation.id)}" ${state.budgetRuns.has(evaluation.id) ? 'checked' : ''}><span><strong>${escapeHTML(budgetRunLabel(evaluation))}</strong><small>${caseCount} 个案例 · ${escapeHTML(evaluation.provider || '已保存结果')}</small></span></label>`;
  }).join('') : '<div class="empty-inline">目前没有已保存的评测。请先运行一次评测，再返回此处。</div>';
  $('#budget-runs').querySelectorAll('input').forEach((input) => input.addEventListener('change', () => {
    if (input.checked) state.budgetRuns.add(input.value); else state.budgetRuns.delete(input.value);
    $('#budget-run-hint').textContent = `已选择 ${state.budgetRuns.size} 个评测。`;
  }));
  $('#budget-run-hint').textContent = state.budgetRuns.size ? `已选择 ${state.budgetRuns.size} 个评测` : '请选择一个或多个评测进行比较。';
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
  return value === null || !Number.isFinite(value) ? '未知' : `$${value.toFixed(value < 1 ? 4 : 2)}`;
}

function budgetFormatRate(value) {
  return Number.isFinite(value) ? `${(value * 100).toFixed(1)}%` : '未知';
}

function budgetFormatLatency(value) {
  return value === null || value === undefined || !Number.isFinite(Number(value)) ? '未知' : displayLatency(Number(value));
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
    error.textContent = '请输入 0 到 1 之间的最低通过率。';
    error.hidden = false;
    return;
  }
  if (['budget-cap', 'budget-input-price', 'budget-output-price'].some((id) => $(`#${id}`).value !== '' && finiteNumber($(`#${id}`).value) === null)) {
    error.textContent = '预算和令牌价格必须为非负数，也可以留空。';
    error.hidden = false;
    return;
  }
  if (!state.budgetRuns.size) {
    error.textContent = '请至少选择一项已保存的评测。';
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
  $('#budget-result-note').textContent = '仅在案例集合和通过率量表相同的评测之间比较得分。';
  let lastCohort = '';
  host.innerHTML = candidates.map((item) => {
    const costLabel = budgetFormatCost(item.cost);
    const status = item.cost === null || !item.compatibleScale ? 'unknown' : item.budgetStatus === 'over' || item.score < item.minimumScore ? 'over' : 'within';
    const statusLabel = !item.compatibleScale ? '评分方式不受支持 · 不符合条件' : item.cost === null ? '费用未知' : item.budgetStatus === 'over' ? '超出预算' : item.recommended ? '符合条件且费用最低' : item.score < item.minimumScore ? '低于最低得分' : item.budgetCap === null ? '达到得分要求' : '符合预算';
    const displayScale = item.scale.replace(/_/g, ' ').replace(':', ' · ');
    const cohortHeading = item.cohortId !== lastCohort ? `<tr class="budget-cohort"><td colspan="6">相同评分案例（${item.caseIds.length} 个）：${escapeHTML(item.caseIds.join('、'))} · ${escapeHTML(displayScale)}</td></tr>` : '';
    lastCohort = item.cohortId;
    return `${cohortHeading}<tr class="${item.recommended ? 'recommended' : ''}">
      <td class="config-cell"><strong>${escapeHTML(item.variant.name)}</strong><small>${escapeHTML(item.evaluation.provider || '服务提供方')} / ${escapeHTML(item.evaluation.model || '模型')} · ${escapeHTML(budgetRunLabel(item.evaluation))}</small></td>
      <td class="numeric">${budgetFormatRate(item.score)}</td><td class="numeric">${costLabel}<br><span class="budget-state ${status}">${escapeHTML(statusLabel)}</span></td>
      <td class="numeric">${budgetFormatLatency(item.avgLatency)}</td><td class="numeric">${item.rows.length}</td>
      <td><button class="text-button budget-inspect" type="button" data-config-id="${escapeHTML(item.id)}">${state.budgetSelected === item.id ? '已选' : '查看'}</button></td>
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
    $('#budget-selected-label').textContent = '请选择配置以查看已记录的结果。';
    $('#budget-case-detail').innerHTML = '<p class="empty-inline">此处将显示所选配置的原始得分、令牌用量和实测延迟。</p>';
    caseSelect.innerHTML = '';
    caseSelect.disabled = true;
    exportButton.disabled = true;
    return;
  }
  $('#budget-selected-label').textContent = `${candidate.variant.name} · 案例通过率 ${budgetFormatRate(candidate.score)} · 每 1,000 次请求 ${budgetFormatCost(candidate.cost)}`;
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
  const checks = (row.checks || []).map((check) => `<div class="check-line ${check.passed ? 'pass' : 'fail'}"><span class="check-mark">${check.passed ? '✓' : '×'}</span><span>${escapeHTML(checkTypeLabel(check.type))}${check.detail ? `<span class="check-detail"> — ${escapeHTML(check.detail)}</span>` : ''}</span></div>`).join('');
  const json = (value) => escapeHTML(JSON.stringify(value ?? null, null, 2));
  $('#budget-case-detail').innerHTML = `<div class="budget-case-metrics"><span>${passed ? '通过' : '未通过'}</span><span>延迟 ${escapeHTML(budgetFormatLatency(row.latency_ms))}</span><span>输入 ${inputTokens === null ? '未知' : inputTokens} 个令牌</span><span>输出 ${outputTokens === null ? '未知' : outputTokens} 个令牌</span><span>标签 ${escapeHTML(budgetCaseTags(row).join('、') || '无')}</span></div>
    <details class="case-context" open><summary>案例输入和预期结果</summary><div class="context-grid"><div><strong>输入</strong><pre>${json(row.input ?? caseData.input)}</pre></div><div><strong>预期结果</strong><pre>${json(row.expected ?? caseData.expected)}</pre></div></div></details>
    <details class="case-context"><summary>模型回答和检查结果</summary><pre class="response">${escapeHTML(row.response || row.error || '（空回答）')}</pre><div class="checks">${checks}</div></details>
    ${row.prompt !== undefined ? `<details class="case-context"><summary>实际发送的提示词</summary><pre class="response">${escapeHTML(row.prompt)}</pre></details>` : ''}`;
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
    const searchParams = new URLSearchParams(location.search);
    const importedDatasetId = searchParams.get('dataset_import');
    const requestedDatasetId = searchParams.get('dataset');
    if (importedDatasetId) {
      const dataset = await api(`/api/dataset-import/datasets/${encodeURIComponent(importedDatasetId)}`);
      state.cases = Array.isArray(dataset.cases) ? dataset.cases : [];
      state.datasetId = dataset.id;
      state.datasetSource = 'dataset_import';
    } else if (requestedDatasetId) {
      const dataset = await api(`/api/failure-workbench/datasets/${encodeURIComponent(requestedDatasetId)}`);
      state.cases = Array.isArray(dataset.cases) ? dataset.cases : [];
      state.datasetId = dataset.id;
      state.datasetSource = 'failure_workbench';
    }
    state.selected = new Set(state.cases.map((item) => item.id));
    const providerName = [config.provider, config.model].filter(Boolean).join(' · ');
    $('#provider-label').textContent = providerName || '评测服务已连接';
    const datasetBadge = state.datasetSource === 'dataset_import'
      ? ` · 已载入导入数据集（${state.cases.length} 条）`
      : state.datasetId ? ' · 已载入复盘数据集' : '';
    $('#config-summary').innerHTML = `<span class="config-badge">${escapeHTML(config.provider || '服务提供方')} / ${escapeHTML(config.model || '模型')}${escapeHTML(datasetBadge)}</span>`;
    $('#vision-model-help').textContent = Array.isArray(config.vision_models) && config.vision_models.length
      ? `图片题支持以下视觉模型：${config.vision_models.join('、')}。可在各提示词版本中指定模型。`
      : '可为每个版本指定模型。图片题需要配置支持图片输入的视觉模型。';
    $('#new-case').hidden = Boolean(state.datasetId);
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
    const queryParams = new URLSearchParams(location.search);
    const conversationId = savedParams.get('conversation');
    const sweepId = savedParams.get('sweep');
    const savedId = savedParams.get('evaluation') || queryParams.get('evaluation');
    if (conversationId) await openConversationRun(conversationId);
    else if (sweepId) await openSweepEvaluation(sweepId);
    else if (savedId) await openEvaluation(savedId, savedParams.get('case_id') || '', savedParams.get('variant_name') || '');
  } catch (error) {
    $('#provider-label').textContent = '评测服务不可用';
    $('#config-summary').textContent = '无法载入评测服务配置';
    $('#case-list').innerHTML = `<div class="empty-inline">${escapeHTML(error.message)}</div>`;
    showError(`无法连接评测服务：${error.message}`);
    $('#run-button').disabled = true;
  }
}

$('#load-evaluation').addEventListener('click', () => openEvaluation($('#saved-evaluation').value));
$('#compare-baseline-evaluation').addEventListener('change', () => {
  updateSavedEvaluationCompareControls();
  updateResultCompareLink();
});
$('#compare-candidate-evaluation').addEventListener('change', updateSavedEvaluationCompareControls);
$('#compare-saved-evaluations').addEventListener('click', async (event) => {
  const button = event.currentTarget;
  const baselineId = $('#compare-baseline-evaluation').value;
  const candidateId = $('#compare-candidate-evaluation').value;
  button.disabled = true;
  button.textContent = '正在准备对比…';
  try {
    const url = await evaluationComparisonUrl(baselineId, candidateId);
    window.location.assign(url);
  } catch (error) {
    showError(`无法开始运行对比：${error.message}`);
    button.textContent = '比较所选运行';
    updateSavedEvaluationCompareControls();
  }
});
$('#compare-result-link').addEventListener('click', async (event) => {
  if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  const params = new URL(event.currentTarget.href).searchParams;
  try {
    const url = await evaluationComparisonUrl(
      params.get('baseline_id'),
      params.get('candidate_id'),
      { baseline: params.get('baseline_variant'), candidate: params.get('candidate_variant') },
    );
    window.location.assign(url);
  } catch (error) {
    showError(`无法开始运行对比：${error.message}`);
  }
});
$('#tag-aggregation-baseline').addEventListener('change', (event) => {
  state.tagAggregationBaselineId = event.currentTarget.value;
  if (state.result?.id) loadTagAggregation(state.result.id);
});
$('#tag-aggregation-model').addEventListener('change', (event) => {
  state.tagAggregationModel = event.currentTarget.value;
  renderTagAggregation();
});
$('#tag-aggregation-tag').addEventListener('change', (event) => {
  state.tagAggregationTag = event.currentTarget.value;
  renderTagAggregation();
});
$('#scorecard-variant').addEventListener('change', async () => {
  if (!state.result) return;
  const evaluationId = state.result.id;
  const variantName = $('#scorecard-variant').value;
  await loadExperimentScorecard(evaluationId, variantName);
  if (state.result?.id !== evaluationId || $('#scorecard-variant').value !== variantName) return;
  const params = new URLSearchParams(location.hash.replace(/^#/, ''));
  params.set('evaluation', evaluationId);
  params.set('variant_name', variantName);
  if (state.scorecardDimension) params.set('dimension', state.scorecardDimension);
  else params.delete('dimension');
  params.delete('case_id');
  history.replaceState({}, '', `${location.pathname}${location.search}#${params}`);
});
$('#failed-case-export-variant').addEventListener('change', () => updateFailedCaseExport());
$('#low-score-threshold').addEventListener('input', () => updateLowScoreExport());
$('#download-scoring-failures').addEventListener('click', () => downloadFailedCases('scoring_failures'));
$('#download-execution-errors').addEventListener('click', () => downloadExecutionErrors());
$('#download-failures-with-errors').addEventListener('click', () => downloadFailedCases('all'));
$('#download-low-score-cases').addEventListener('click', () => downloadLowScoreCases());
$('#side-by-side-a').addEventListener('change', (event) => {
  keepSideBySidePairDistinct(event.currentTarget);
  loadSideBySideSummary();
});
$('#side-by-side-b').addEventListener('change', (event) => {
  keepSideBySidePairDistinct(event.currentTarget);
  loadSideBySideSummary();
});
$('#saved-evaluation').addEventListener('change', () => {
  const evaluationId = $('#saved-evaluation').value;
  $('#blind-saved-evaluation').hidden = !evaluationId;
  const reviewLink = $('#blind-review-saved');
  reviewLink.hidden = !evaluationId;
  if (evaluationId) reviewLink.href = `/blind-review?evaluation_id=${encodeURIComponent(evaluationId)}`;
  const regressionReviewLink = $('#regression-review-saved');
  regressionReviewLink.hidden = !evaluationId;
  if (evaluationId) regressionReviewLink.href = `/regression-review.html?baseline_id=${encodeURIComponent(evaluationId)}`;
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
$('#inspect-score-min').addEventListener('change', renderInspectCases);
$('#inspect-score-max').addEventListener('change', renderInspectCases);
$('#inspect-tag-match').addEventListener('change', () => {
  state.inspectTagMatch = $('#inspect-tag-match').value;
  renderInspectCases();
});
$('#inspect-tag-filter-clear').addEventListener('click', () => {
  state.inspectTagFilter.clear();
  renderInspectCases();
});
$('#case-prompt-trial-source').addEventListener('change', () => {
  const evaluationId = state.result?.id;
  const caseId = $('#inspect-case').value;
  const variantName = $('#case-prompt-trial-source').value;
  const variant = state.casePromptTrial.eligibleVariants?.find((item) => item.name === variantName);
  const draftId = evaluationId && caseId && variant ? casePromptTrialDraftId(evaluationId, caseId, variantName) : '';
  state.casePromptTrial.draftKey = draftId;
  $('#case-prompt-trial-prompt').value = draftId ? getCasePromptTrialDraft(draftId) ?? variant.template : '';
  state.casePromptTrial.message = '';
  setCasePromptTrialStatus(draftId && getCasePromptTrialDraft(draftId) !== null
    ? '已载入此来源版本的本地草稿。'
    : '编辑提示词后可试跑；草稿会按评测、案例和来源版本分别保留。');
  updateCasePromptTrialControls();
});
$('#case-prompt-trial-prompt').addEventListener('input', () => {
  if (state.casePromptTrial.draftKey) saveCasePromptTrialDraft(state.casePromptTrial.draftKey, $('#case-prompt-trial-prompt').value);
  updateCasePromptTrialControls();
});
$('#case-prompt-trial-run').addEventListener('click', runCasePromptTrial);
$('#case-prompt-trial-rerun').addEventListener('click', rerunCaseWithEditedPrompt);
$('#prompt-baseline').addEventListener('change', (event) => {
  keepPromptComparisonPairDistinct(event.currentTarget);
  loadPromptComparison();
});
$('#prompt-candidate').addEventListener('change', (event) => {
  keepPromptComparisonPairDistinct(event.currentTarget);
  loadPromptComparison();
});
$('#prompt-swap').addEventListener('click', () => {
  const baseline = $('#prompt-baseline').value;
  $('#prompt-baseline').value = $('#prompt-candidate').value;
  $('#prompt-candidate').value = baseline;
  loadPromptComparison();
});
$('#prompt-regressions-only').addEventListener('change', () => renderPromptComparison());
$('#review-notes-filter-apply').addEventListener('click', () => loadReviewNotesFilter());
$('#review-notes-filter-reset').addEventListener('click', () => {
  $('#review-notes-filter-has-note').value = '';
  $('#review-notes-filter-keyword').value = '';
  loadReviewNotesFilter();
});
$('#review-notes-filter-keyword').addEventListener('keydown', (event) => {
  if (event.key === 'Enter') loadReviewNotesFilter();
});
$('#review-queue-variant-a').addEventListener('change', () => {
  state.reviewQueueVariants = [$('#review-queue-variant-a').value, $('#review-queue-variant-b').value];
  updateReviewQueueControls();
});
$('#review-queue-variant-b').addEventListener('change', () => {
  state.reviewQueueVariants = [$('#review-queue-variant-a').value, $('#review-queue-variant-b').value];
  updateReviewQueueControls();
});
$('#add-review-case').addEventListener('click', addResultCaseToReviewQueue);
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
  while (names.has(`候选项 ${next}`.toLowerCase())) next += 1;
  draft.candidates.push({
    name: `候选项 ${next}`,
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
$('#run-conversation')?.addEventListener('click', runConversation);

$('#close-editor').addEventListener('click', () => { $('#case-editor').hidden = true; });
$('#new-case').addEventListener('click', () => {
  const id = `vision-${crypto.randomUUID()}`;
  openCaseEditor({
    id,
    name: '',
    input: { text: '' },
    expected: '',
    checks: [{ type: 'exact', value: '' }],
    tags: [],
  }, true);
});
$('#save-case').addEventListener('click', saveCase);
$('#editor-image').addEventListener('change', (event) => {
  chooseEditorImage(event.target.files?.[0]).catch((error) => {
    $('#editor-message').textContent = error.message;
  });
});
$('#remove-editor-image').addEventListener('click', () => {
  if (state.editingCase) delete state.editingCase.image;
  $('#editor-image').value = '';
  renderEditorImage();
});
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
  state.variants.push({ name: `版本 ${String.fromCharCode(64 + next)}`, template: starterPrompt, templateName: '' });
  renderVariants();
  saveDraft();
});

$('#run-button').addEventListener('click', async () => {
  $('#setup-error').hidden = true;
  const cards = [...document.querySelectorAll('.variant-card')];
  const variants = cards.map((card) => ({ name: card.querySelector('.variant-name').value.trim(), template: card.querySelector('.variant-prompt').value.trim() }));
  variants.forEach((variant, index) => {
    variant.model = cards[index].querySelector('.variant-model').value.trim();
  });
  const selectedIds = state.cases.filter((item) => state.selected.has(item.id) && matchesTagFilter(item)).map((item) => item.id);
  if (selectedIds.length === 0) return showError('请在当前标签筛选结果中至少选择一个案例，再开始评测。');
  if (variants.length < 2) return showError('请至少添加两个提示词版本进行比较。');
  if (variants.some((item) => !item.name || !item.template)) return showError('每个版本都需要填写名称和提示词模板。');
  const selectedImages = state.cases.filter((item) => selectedIds.includes(item.id) && item.image);
  if (selectedImages.length) {
    const allowedModels = new Set((state.config.vision_models || []).map((model) => String(model).trim()));
    const unsupported = variants.map((variant) => variant.model || state.config.model).filter((model) => !allowedModels.has(String(model || '').trim()));
    if (unsupported.length) {
      const unique = [...new Set(unsupported)];
      return showError(`所选图片题需要视觉模型。以下模型不支持图片输入：${unique.join('、') || '未配置模型'}。请修改对应版本的模型，或联系管理员配置视觉模型。`);
    }
  }
  saveDraft();
  $('#run-button').disabled = true;
  $('#progress-wrap').hidden = false;
  $('#progress-label').textContent = `正在运行 ${variants.length} 个提示词版本，共 ${selectedIds.length} 个案例。正在等待模型实际回答…`;
  try {
    const request = { variants, case_ids: selectedIds };
    variants.forEach((variant, index) => {
      if (!variant.model) delete variant.model;
    });
    if (state.datasetId) {
      request.dataset_id = state.datasetId;
      if (state.datasetSource) request.dataset_source = state.datasetSource;
    }
    if (state.tagFilter.size && !state.datasetId) request.tags = [...state.tagFilter];
    const result = await api('/api/evaluations', { method: 'POST', body: JSON.stringify(request) });
    renderResult(result);
    await loadExperimentScorecard(result.id, result.variants?.[0]?.name || '');
    $('#results-section').scrollIntoView({ behavior: 'smooth', block: 'start' });
  } catch (error) {
    showError(`评测未能完成：${error.message}`);
  } finally {
    $('#run-button').disabled = false;
    $('#progress-wrap').hidden = true;
  }
});

window.addEventListener('hashchange', () => {
  const params = new URLSearchParams(location.hash.replace(/^#/, ''));
  const evaluationId = params.get('evaluation');
  if (evaluationId) openEvaluation(evaluationId, params.get('case_id') || '', params.get('variant_name') || '');
});

window.addEventListener('pageshow', (event) => {
  const params = new URLSearchParams(location.hash.replace(/^#/, ''));
  const queryParams = new URLSearchParams(location.search);
  const evaluationId = params.get('evaluation') || queryParams.get('evaluation');
  if (event.persisted && evaluationId) openEvaluation(evaluationId, params.get('case_id') || '', params.get('variant_name') || '');
  else if (state.result && !document.hidden) loadSideBySideSummary(false);
});

document.addEventListener('visibilitychange', () => {
  if (document.visibilityState === 'visible' && state.result) loadSideBySideSummary(false);
});

window.addEventListener('storage', (event) => {
  if (event.key !== 'prompt-arena-review-updated' || !event.newValue || !state.result) return;
  try {
    const update = JSON.parse(event.newValue);
    if (update.evaluation_id === state.result.id) {
      loadSideBySideSummary(false);
      loadReviewNotesFilter();
      if (update.kind === 'calibration-rating') {
        loadExperimentScorecard(state.result.id, $('#scorecard-variant').value);
      }
    }
  } catch (_) { /* 忽略其他窗口尚未写完的通知。 */ }
});

load();
