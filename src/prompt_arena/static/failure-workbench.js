const $ = (selector) => document.querySelector(selector);
const categories = [
  ['missing_detail', '缺少细节'],
  ['wrong_format', '格式错误'],
  ['unsupported_claim', '缺乏依据的说法'],
];
const state = {
  evaluations: [], evaluation: null, datasets: [], answers: [], reviews: new Map(),
  errorBuckets: { category_names: [], assignments: [], items: [] }, bucketCategories: new Map(), bucketFailures: new Set(),
  samplingEvaluation: null, samplingPreview: null,
  savingRepairDataset: false, savingCasePack: false,
};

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

function bucketCategory(answer) {
  return state.bucketCategories.get(reviewKey(answer));
}

function sourceBucketCategory(answer) {
  const category = bucketCategory(answer);
  if (category) return category;
  return state.bucketFailures.has(reviewKey(answer)) ? '未分类' : '';
}

function answerScore(answer) {
  if (Number.isFinite(answer.row.score)) return answer.row.score;
  const checks = Array.isArray(answer.row.checks) ? answer.row.checks : [];
  if (!checks.length) return answer.row.passed ? 1 : 0;
  return checks.filter((check) => check.passed).length / checks.length;
}

function hasUsableAnswer(answer) {
  return !answer.row.error && typeof answer.row.response === 'string';
}

function answerFailed(answer) {
  return hasUsableAnswer(answer) && (!Boolean(answer.row.passed) || answerScore(answer) < 1);
}

function answerPassed(answer) {
  return hasUsableAnswer(answer) && Boolean(answer.row.passed) && answerScore(answer) >= 1;
}

function answerInputText(answer) {
  const input = answer.row.input ?? answer.row.case?.input;
  if (input === undefined) return '';
  return typeof input === 'string' ? input : JSON.stringify(input, null, 2);
}

function sourceInput(answer) {
  return answer.row.input ?? answer.row.case?.input;
}

function editedInput(answer, text) {
  const source = sourceInput(answer);
  if (typeof source === 'string' || source === undefined) return text;
  try {
    return JSON.parse(text);
  } catch (_) {
    throw new Error(`${answer.caseId} 的结构化输入必须是有效 JSON。`);
  }
}

function sourceDatasetsFor(answer) {
  const evaluationId = state.evaluation?.id;
  return state.datasets.filter((dataset) => (dataset.processed_sources || dataset.sources || []).some((source) =>
    source.evaluation_id === evaluationId
      && (source.variant === answer.variantName || source.variant_name === answer.variantName)
      && source.case_id === answer.caseId));
}

function labelForCategory(category) {
  return categories.find(([value]) => value === category)?.[1] || category;
}

function reviewFor(answer) {
  const key = reviewKey(answer);
  if (!state.reviews.has(key)) {
    const sourceCase = answer.row.case || {};
    const sourceCategory = bucketCategory(answer);
    state.reviews.set(key, {
      selected: answerFailed(answer),
      input: answerInputText(answer),
      expected: sourceCase.expected ?? answer.row.expected ?? '',
      notes: '',
      categories: sourceCategory ? [sourceCategory] : [],
      tags: Array.isArray(sourceCase.tags) ? sourceCase.tags.join('\n') : '',
    });
  }
  return state.reviews.get(key);
}

function setError(message = '') {
  const host = $('#failure-error');
  host.textContent = message;
  host.hidden = !message;
}

function setCasePackError(message = '') {
  const host = $('#failure-case-pack-error');
  host.textContent = message;
  host.hidden = !message;
}

function updateSelectionControls() {
  const selectedCount = state.answers.filter((answer) => reviewFor(answer).selected).length;
  $('#selected-failure-count').textContent = `已选择 ${selectedCount} 条回答`;
  $('#selected-case-pack-count').textContent = `已选择 ${selectedCount} 条回答`;
  $('#save-failure-dataset').disabled = selectedCount === 0 || state.savingRepairDataset;
  $('#save-failure-case-pack').disabled = selectedCount === 0 || state.savingCasePack;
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
    const failed = answerFailed(answer);
    const passed = answerPassed(answer);
    const review = reviewFor(answer);
    if (query && !searchable.includes(query)) return false;
    if (status === 'failed' && !failed) return false;
    if (status === 'passed' && !passed) return false;
    if (minimum !== null && score < minimum) return false;
    if (model && answer.model !== model) return false;
    if (category.startsWith('bucket:')) {
      const bucket = category.slice('bucket:'.length);
      const key = reviewKey(answer);
      if (bucket === '__unassigned'
        ? !state.bucketFailures.has(key) || bucketCategory(answer) !== undefined
        : bucketCategory(answer) !== bucket) return false;
    } else if (category.startsWith('review:')) {
      const reviewCategory = category.slice('review:'.length);
      if (reviewCategory === '__unassigned' ? review.categories.length > 0 : !review.categories.includes(reviewCategory)) return false;
    }
    return true;
  });
}

function renderAnswers() {
  const visible = filteredAnswers();
  const host = $('#failure-answer-list');
  $('#failure-count').textContent = `显示 ${visible.length} / ${state.answers.length} 条回答`;
  updateSelectionControls();
  if (!visible.length) {
    host.innerHTML = '<div class="empty-inline">没有符合这些筛选条件的已保存回答。</div>';
    return;
  }
  host.innerHTML = visible.map((answer) => {
    const review = reviewFor(answer);
    const sourceCase = answer.row.case || {};
    const score = answerScore(answer);
    const passed = answerPassed(answer);
    const checks = Array.isArray(answer.row.checks) ? answer.row.checks : [];
    const sourceUrl = `/#evaluation=${encodeURIComponent(state.evaluation.id)}&case_id=${encodeURIComponent(answer.caseId)}`;
    const sourceCategory = bucketCategory(answer);
    const processedIn = sourceDatasetsFor(answer);
    const categoryOptions = [...categories];
    const originalCategory = bucketCategory(answer);
    if (originalCategory && !categoryOptions.some(([value]) => value === originalCategory)) {
      categoryOptions.unshift([originalCategory, `原实验分组：${originalCategory}`]);
    }
    const categoryChoices = categoryOptions.map(([value, label]) => `<label class="failure-category"><input type="checkbox" data-field="category" value="${escapeHTML(value)}" ${review.categories.includes(value) ? 'checked' : ''}><span>${escapeHTML(label)}</span></label>`).join('');
    return `<article class="failure-answer ${passed ? 'pass' : 'fail'}" data-answer-key="${escapeHTML(reviewKey(answer))}">
      <div class="failure-answer-head">
        <label class="failure-select"><input type="checkbox" data-field="selected" ${review.selected ? 'checked' : ''}><span>纳入数据集</span></label>
        <div class="failure-answer-title"><strong>${escapeHTML(sourceCase.name || answer.caseId)}</strong><span>来源实验 <a href="${sourceUrl}" target="_blank" rel="noopener">${escapeHTML(state.evaluation.id)}</a> · ${escapeHTML(answer.variantName)} · 案例 ${escapeHTML(answer.caseId)} · 原错误分组 ${escapeHTML(sourceCategory || '未分类')}</span><span class="failure-processed ${processedIn.length ? 'is-processed' : ''}">${processedIn.length ? `已纳入 ${processedIn.length} 个数据集` : '尚未纳入数据集'}</span></div>
        <div class="failure-answer-score"><span class="status-pill ${passed ? 'pass' : 'fail'}">${passed ? '通过' : answer.row.error ? '错误' : '未通过'}</span><strong>${(score * 100).toFixed(0)}%</strong></div>
      </div>
      ${answer.row.error ? `<p class="failure-provider-error">${escapeHTML(answer.row.error)}</p>` : ''}
      <div class="failure-answer-details">
        <div class="failure-observed"><strong>模型回答</strong><pre>${escapeHTML(answer.row.response || '')}</pre></div>
        <div class="failure-input"><strong>原始输入</strong><pre>${escapeHTML(answerInputText(answer))}</pre></div>
      </div>
      <div class="failure-review-fields">
        <fieldset><legend>失败原因</legend><div class="failure-categories">${categoryChoices}</div></fieldset>
        <label>下一轮输入<textarea data-field="input" rows="4" spellcheck="false" placeholder="填写此样本的输入；结构化输入请保留 JSON 格式">${escapeHTML(review.input)}</textarea></label>
        <label>正确的参考答案<textarea data-field="expected" rows="4" spellcheck="false">${escapeHTML(review.expected)}</textarea></label>
        <label>补充标签<textarea data-field="tags" rows="2" placeholder="每行一个标签，也可用逗号分隔">${escapeHTML(review.tags)}</textarea></label>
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
  const bucketNames = state.errorBuckets.category_names || [];
  const assigned = [...new Set(state.answers.flatMap((answer) => reviewFor(answer).categories))];
  const bucketOptions = [...bucketNames, '未分类'].map((category) => {
    const value = category === '未分类' ? '__unassigned' : category;
    return `<option value="bucket:${escapeHTML(value)}">实验分组：${escapeHTML(category)}</option>`;
  }).join('');
  const reviewOptions = ['<option value="review:__unassigned">复盘标签：未分类</option>', ...assigned.map((category) => `<option value="review:${escapeHTML(category)}">复盘标签：${escapeHTML(labelForCategory(category))}</option>`)].join('');
  select.innerHTML = `<option value="">全部类别</option><optgroup label="原实验错误分组">${bucketOptions}</optgroup><optgroup label="工作台复盘标签">${reviewOptions}</optgroup>`;
  if ([...select.options].some((option) => option.value === previous)) select.value = previous;
}

function requestedCategory(evaluationId) {
  const params = new URLSearchParams(location.search);
  if (params.get('evaluation') !== evaluationId) return '';
  const value = params.get('category') || '';
  if (['未分类', '__unassigned', 'unassigned'].includes(value)) return 'bucket:__unassigned';
  const match = categories.find(([key, label]) => key === value || label === value);
  if ((state.errorBuckets.category_names || []).includes(value)) return `bucket:${value}`;
  return match ? `review:${match[0]}` : '';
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
    state.errorBuckets = await api(`/api/error-buckets/evaluations/${encodeURIComponent(evaluationId)}`);
    state.bucketCategories = new Map((state.errorBuckets.assignments || []).map((item) => [
      JSON.stringify([item.variant_name, item.case_id]), item.category,
    ]));
    state.bucketFailures = new Set((state.errorBuckets.items || []).map((item) => JSON.stringify([item.variant_name, item.case_id])));
    collectAnswers(evaluation);
    const category = requestedCategory(evaluationId);
    $('#filter-category').value = category;
    renderAnswers();
  } catch (error) {
    $('#failure-answer-list').innerHTML = '<div class="empty-inline">无法加载这项已保存的评测。</div>';
    setError(`无法打开已保存的评测：${error.message}`);
  }
}

async function loadDatasets() {
  try {
    state.datasets = await api('/api/failure-workbench/datasets');
    renderDatasets();
    if (state.evaluation) renderAnswers();
  } catch (error) {
    $('#saved-dataset-list').innerHTML = `<p class="empty-inline">无法加载数据集：${escapeHTML(error.message)}</p>`;
  }
}

function samplingRequest() {
  const minimum = $('#sampling-min-score').value;
  const maximum = $('#sampling-max-score').value;
  const count = Number($('#sampling-count').value);
  const category = $('#sampling-category').value;
  return {
    evaluation_id: $('#sampling-evaluation').value,
    variant_name: $('#sampling-variant').value,
    filters: {
      labels: $('#sampling-labels').value.split(/[\n,，]/).map((label) => label.trim()).filter(Boolean),
      failure_categories: category ? [category] : [],
      min_score: minimum === '' ? null : Number(minimum),
      max_score: maximum === '' ? null : Number(maximum),
    },
    count,
    stratify_by: $('#sampling-stratify').value,
  };
}

function setSamplingError(message = '') {
  const host = $('#sampling-error');
  host.textContent = message;
  host.hidden = !message;
}

function invalidateSamplingPreview() {
  state.samplingPreview = null;
  $('#save-sample').disabled = true;
  $('#sampling-result').hidden = true;
  if ($('#sampling-variant').value) {
    $('#sampling-summary').textContent = '抽样条件已更新，请重新预览。';
    $('#sampling-preview').innerHTML = '<div class="empty-inline">点击“预览抽样”查看符合条件的样本。</div>';
  }
}

function renderSamplingCategories(errorBuckets) {
  const select = $('#sampling-category');
  const categoriesFound = [
    ...(errorBuckets.category_names || []),
    ...(errorBuckets.assignments || []).map((item) => item.category),
  ].filter((category) => typeof category === 'string' && category);
  const categoriesUnique = [...new Set(categoriesFound)];
  select.innerHTML = `<option value="">全部失败类别</option><option value="__unassigned">未分类</option>${categoriesUnique.map((category) => `<option value="${escapeHTML(category)}">${escapeHTML(labelForCategory(category))}</option>`).join('')}`;
  select.disabled = false;
}

async function loadSamplingEvaluation(evaluationId) {
  state.samplingEvaluation = null;
  state.samplingPreview = null;
  $('#sampling-variant').disabled = true;
  $('#sampling-variant').innerHTML = '<option value="">正在加载提示词版本…</option>';
  $('#sampling-category').disabled = true;
  $('#sampling-category').innerHTML = '<option value="">全部失败类别</option>';
  $('#preview-sample').disabled = true;
  $('#save-sample').disabled = true;
  $('#sampling-preview').innerHTML = '<div class="empty-inline">预览样本会显示在这里。</div>';
  $('#sampling-summary').textContent = evaluationId ? '正在加载评测版本…' : '请选择评测及提示词版本。';
  setSamplingError();
  if (!evaluationId) return;
  try {
    const [evaluation, errorBuckets] = await Promise.all([
      api(`/api/evaluations/${encodeURIComponent(evaluationId)}`),
      api(`/api/error-buckets/evaluations/${encodeURIComponent(evaluationId)}`),
    ]);
    state.samplingEvaluation = evaluation;
    const variants = (evaluation.variants || []).filter((variant) => typeof variant.name === 'string' && variant.name);
    const select = $('#sampling-variant');
    select.innerHTML = `<option value="">选择提示词版本</option>${variants.map((variant) => `<option value="${escapeHTML(variant.name)}">${escapeHTML(variant.name)}</option>`).join('')}`;
    select.disabled = variants.length === 0;
    if (variants.length) select.value = variants[0].name;
    renderSamplingCategories(errorBuckets);
    $('#preview-sample').disabled = variants.length === 0;
    $('#sampling-summary').textContent = variants.length ? '设置筛选条件和抽取数量，然后预览结果。' : '这项评测没有可抽样的提示词版本。';
  } catch (error) {
    $('#sampling-variant').innerHTML = '<option value="">无法加载评测版本</option>';
    $('#sampling-summary').textContent = '无法加载这项评测的抽样条件。';
    setSamplingError(`无法加载评测：${error.message}`);
  }
}

function sampleCase(sample) {
  return sample.case && typeof sample.case === 'object' ? sample.case : sample;
}

function renderSamplingPreview(result) {
  const samples = Array.isArray(result.cases) ? result.cases : [];
  const requested = result.requested_count ?? Number($('#sampling-count').value);
  const eligible = result.total_candidates ?? result.eligible_count ?? result.candidate_count ?? samples.length;
  const actual = result.actual_count ?? samples.length;
  const strata = result.strata ?? result.strata_counts;
  const strataSummary = Array.isArray(strata)
    ? strata.length
      ? ` · 分层分布：${strata.map((item) => `${item.value} ${item.sampled_count}`).join('、')}`
      : ''
    : strata && typeof strata === 'object'
      ? ` · 分层分布：${Object.entries(strata).map(([name, amount]) => `${name} ${amount}`).join('、')}`
      : '';
  $('#sampling-summary').textContent = `符合条件 ${eligible} 条 · 计划抽取 ${requested} 条 · 实际抽取 ${actual} 条${strataSummary}`;
  const host = $('#sampling-preview');
  if (!samples.length) {
    host.innerHTML = '<div class="empty-inline">没有符合条件的样本，请调整筛选条件。</div>';
    return;
  }
  host.innerHTML = samples.map((sample, index) => {
    const sourceCase = sampleCase(sample);
    const score = sample.score ?? sample.evaluation_score ?? sample.sampling_score;
    const category = sample.failure_category ?? sample.category ?? (Array.isArray(sample.failure_categories) ? sample.failure_categories.join('、') : '');
    const tags = sourceCase.tags ?? sourceCase.labels ?? sample.tags ?? [];
    const source = sample.sampling_source ?? sample.source ?? sample.source_mark ?? '';
    const content = JSON.stringify(sourceCase, null, 2);
    return `<article class="sampling-sample"><div class="sampling-sample-head"><strong>${escapeHTML(sourceCase.name || sourceCase.id || sample.case_id || `样本 ${index + 1}`)}</strong><span>${score === undefined || score === null ? '未评分' : `得分 ${(Number(score) * 100).toFixed(0)}%`}</span></div><div class="sampling-sample-meta"><span>失败类别 ${escapeHTML(category || '未分类')}</span><span>标签 ${escapeHTML(Array.isArray(tags) ? tags.join('、') || '无' : String(tags || '无'))}</span>${source ? `<span>来源 ${escapeHTML(typeof source === 'string' ? source : JSON.stringify(source))}</span>` : ''}</div><details><summary>查看原样本内容</summary><pre>${escapeHTML(content)}</pre></details></article>`;
  }).join('');
}

async function previewSamples() {
  setSamplingError();
  const request = samplingRequest();
  if (!request.evaluation_id || !request.variant_name) return setSamplingError('请选择评测和提示词版本。');
  if (!Number.isInteger(request.count) || request.count < 1) return setSamplingError('抽取数量必须是大于 0 的整数。');
  if (request.filters.min_score !== null && (request.filters.min_score < 0 || request.filters.min_score > 1)) return setSamplingError('最低得分需在 0 到 1 之间。');
  if (request.filters.max_score !== null && (request.filters.max_score < 0 || request.filters.max_score > 1)) return setSamplingError('最高得分需在 0 到 1 之间。');
  if (request.filters.min_score !== null && request.filters.max_score !== null && request.filters.min_score > request.filters.max_score) return setSamplingError('最低得分不能高于最高得分。');
  const button = $('#preview-sample');
  button.disabled = true;
  button.textContent = '正在抽取…';
  try {
    const result = await api('/api/dataset-sampling/preview', { method: 'POST', body: JSON.stringify(request) });
    state.samplingPreview = { request, result };
    renderSamplingPreview(result);
    $('#save-sample').disabled = !result.cases?.length;
    $('#sampling-result').hidden = true;
  } catch (error) {
    setSamplingError(`无法预览抽样：${error.message}`);
  } finally {
    button.disabled = !state.samplingEvaluation;
    button.textContent = '预览抽样';
  }
}

async function saveSampledDataset() {
  setSamplingError();
  const name = $('#sampling-name').value.trim();
  if (!name) return setSamplingError('请填写新数据集名称。');
  if (!state.samplingPreview?.result?.cases?.length) return setSamplingError('请先预览至少一条样本。');
  const button = $('#save-sample');
  button.disabled = true;
  button.textContent = '正在保存…';
  try {
    const dataset = await api('/api/dataset-sampling/datasets', {
      method: 'POST',
      body: JSON.stringify({
        ...state.samplingPreview.request,
        name,
        sampled_cases: state.samplingPreview.result.cases,
      }),
    });
    const datasetId = dataset.dataset_id || dataset.id;
    if (!datasetId) throw new Error('保存结果缺少数据集编号。');
    const saved = $('#sampling-result');
    saved.hidden = false;
    saved.innerHTML = `<strong>${escapeHTML(dataset.name || name)}</strong> 已保存，包含 ${Number(dataset.case_count ?? dataset.cases?.length ?? 0)} 条样本。<a href="/?dataset=${encodeURIComponent(datasetId)}">评测此数据集</a>`;
    await loadDatasets();
  } catch (error) {
    setSamplingError(`无法保存抽样数据集：${error.message}`);
  } finally {
    button.disabled = !state.samplingPreview?.result?.cases?.length;
    button.textContent = '保存为新数据集';
  }
}

function renderDatasets() {
  const host = $('#saved-dataset-list');
  host.innerHTML = state.datasets.length ? state.datasets.map((dataset) => `
    <article class="saved-dataset-row">
      <div><strong>${escapeHTML(dataset.name)}</strong><span>${dataset.case_count} 条案例</span>${dataset.processed_sources?.length ? `<span>来源 ${[...new Set(dataset.processed_sources.map((source) => source.evaluation_id).filter(Boolean))].map((id) => escapeHTML(id)).join('、')}</span>` : ''}</div>
      <div class="saved-dataset-actions"><a class="secondary-button" href="/api/failure-workbench/datasets/${encodeURIComponent(dataset.id)}.jsonl" download>导出 JSONL</a><a class="primary-button" href="/?dataset=${encodeURIComponent(dataset.id)}">评测此数据集</a></div>
    </article>`).join('') : '<div class="empty-inline">还没有修复数据集。</div>';
}

async function saveDataset() {
  setError();
  const name = $('#dataset-name').value.trim();
  const selectedAnswers = state.answers.filter((answer) => reviewFor(answer).selected);
  let reviews;
  try {
    reviews = selectedAnswers.map((answer) => ({
      case_id: answer.caseId,
      variant_name: answer.variantName,
      source_category: sourceBucketCategory(answer),
      input: editedInput(answer, reviewFor(answer).input),
      expected: reviewFor(answer).expected,
      categories: reviewFor(answer).categories,
      tags: reviewFor(answer).tags.split(/[\n,，]/).map((tag) => tag.trim()).filter(Boolean),
      notes: reviewFor(answer).notes,
    }));
  } catch (error) {
    return setError(error.message);
  }
  if (!state.evaluation) return setError('请先打开一项已保存的评测。');
  if (!name) return setError('请填写修复数据集名称。');
  if (!reviews.length) return setError('请至少选择一条回答。');
  if (reviews.some((review) => !review.expected.trim())) return setError('请为每个选中的案例填写参考答案。');
  if (reviews.some((review) => !review.categories.length)) return setError('请为每个选中的案例至少选择一个失败类别。');
  const button = $('#save-failure-dataset');
  state.savingRepairDataset = true;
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
    state.savingRepairDataset = false;
    updateSelectionControls();
    button.textContent = '生成下一轮数据集';
  }
}

async function saveFailureCasePack() {
  setCasePackError();
  const name = $('#failure-case-pack-name').value.trim();
  const selectedAnswers = state.answers.filter((answer) => reviewFor(answer).selected);
  if (!state.evaluation) return setCasePackError('请先打开一项已保存的评测。');
  if (!name) return setCasePackError('请填写复跑包名称。');
  if (!selectedAnswers.length) return setCasePackError('请至少选择一条回答。');

  const button = $('#save-failure-case-pack');
  state.savingCasePack = true;
  updateSelectionControls();
  button.textContent = '正在保存…';
  try {
    const dataset = await api('/api/failure-workbench/case-packs', {
      method: 'POST',
      body: JSON.stringify({
        evaluation_id: state.evaluation.id,
        name,
        selections: selectedAnswers.map((answer) => ({
          variant_name: answer.variantName,
          case_id: answer.caseId,
        })),
      }),
    });
    if (!dataset.id) throw new Error('保存结果缺少数据集编号。');
    const downloadUrl = `/api/failure-workbench/datasets/${encodeURIComponent(dataset.id)}.jsonl`;
    const evaluationUrl = `/?dataset=${encodeURIComponent(dataset.id)}`;
    const caseCount = Number(dataset.case_count ?? dataset.cases?.length ?? selectedAnswers.length);
    const saved = $('#failure-case-pack-result');
    saved.hidden = false;
    saved.innerHTML = `<strong>${escapeHTML(dataset.name || name)}</strong> 已保存，包含 ${caseCount} 条原始案例。<a href="${downloadUrl}" download>下载 JSONL</a> <a href="${evaluationUrl}">评测此数据集</a>`;
    await loadDatasets();
  } catch (error) {
    setCasePackError(`无法保存原始复跑包：${error.message}`);
  } finally {
    state.savingCasePack = false;
    updateSelectionControls();
    button.textContent = '保存原始复跑包';
  }
}

function updateReviewsFromCard(card, event) {
  const answer = state.answers.find((item) => reviewKey(item) === card.dataset.answerKey);
  if (!answer) return;
  const review = reviewFor(answer);
  const field = event.target.dataset.field;
  if (field === 'selected') review.selected = event.target.checked;
  if (field === 'input') review.input = event.target.value;
  if (field === 'expected') review.expected = event.target.value;
  if (field === 'notes') review.notes = event.target.value;
  if (field === 'tags') review.tags = event.target.value;
  if (field === 'category') {
    if (event.target.checked && !review.categories.includes(event.target.value)) review.categories.push(event.target.value);
    if (!event.target.checked) review.categories = review.categories.filter((category) => category !== event.target.value);
    renderCategoryFilter();
    renderAnswers();
    return;
  }
  updateSelectionControls();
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
    $('#sampling-evaluation').innerHTML = `<option value="">请选择评测</option>${state.evaluations.map((evaluation) => {
      const date = evaluation.created_at ? new Date(evaluation.created_at).toLocaleString('zh-CN') : '已保存的评测';
      return `<option value="${escapeHTML(evaluation.id)}">${escapeHTML(date)} · ${evaluation.case_count || 0} 条案例</option>`;
    }).join('')}`;
    const requestedId = new URLSearchParams(location.search).get('evaluation');
    if (requestedId && state.evaluations.some((evaluation) => evaluation.id === requestedId)) {
      select.value = requestedId;
      await openRun(requestedId);
      $('#sampling-evaluation').value = requestedId;
      await loadSamplingEvaluation(requestedId);
    }
  } catch (error) {
    setError(`无法连接运行服务：${error.message}`);
  }
  await loadDatasets();
}

$('#open-failure-run').addEventListener('click', () => openRun($('#failure-run').value));
$('#failure-run').addEventListener('change', () => openRun($('#failure-run').value));
$('#save-failure-dataset').addEventListener('click', saveDataset);
$('#save-failure-case-pack').addEventListener('click', saveFailureCasePack);
$('#sampling-evaluation').addEventListener('change', () => loadSamplingEvaluation($('#sampling-evaluation').value));
$('#sampling-variant').addEventListener('change', invalidateSamplingPreview);
$('#preview-sample').addEventListener('click', previewSamples);
$('#save-sample').addEventListener('click', saveSampledDataset);
for (const selector of ['#sampling-category', '#sampling-labels', '#sampling-min-score', '#sampling-max-score', '#sampling-count', '#sampling-stratify']) {
  $(selector).addEventListener('input', invalidateSamplingPreview);
  $(selector).addEventListener('change', invalidateSamplingPreview);
}
$('#filter-case').addEventListener('input', renderAnswers);
['#filter-score', '#filter-min-score', '#filter-model', '#filter-category'].forEach((selector) => {
  $(selector).addEventListener('change', renderAnswers);
});
$('#failure-answer-list').addEventListener('input', handleAnswerEdit);
$('#failure-answer-list').addEventListener('change', handleAnswerEdit);
for (const selector of ['#filter-case', '#filter-score', '#filter-min-score', '#filter-model', '#filter-category']) {
  $(selector).addEventListener('input', renderAnswers);
  $(selector).addEventListener('change', renderAnswers);
}

load();
