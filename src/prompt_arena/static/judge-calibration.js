const $ = (selector, root = document) => root.querySelector(selector);
const calibrationState = {
  evaluations: [],
  evaluation: null,
  variantName: '',
  filter: 'all',
  rows: [],
  criteria: [],
  selectedCaseId: '',
  loadRequest: 0,
};

const criterionTypeLabels = {
  exact: '精确匹配', contains: '包含文本', regex: '正则表达式', json: 'JSON 结构',
  llm_judge: '模型评审', semantic: '语义相似度',
};

function escapeHTML(value) {
  return String(value ?? '').replace(/[&<>"']/g, (character) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  })[character]);
}

function formatValue(value) {
  if (value == null || value === '') return '（无）';
  return typeof value === 'string' ? value : JSON.stringify(value, null, 2);
}

function api(path, options = {}) {
  return fetch(path, {
    headers: { 'Content-Type': 'application/json', ...(options.headers || {}) },
    ...options,
  }).then(async (response) => {
    if (!response.ok) {
      let message = `${response.status} ${response.statusText}`;
      try {
        const body = await response.json();
        message = body.error || body.detail || message;
      } catch (_) { /* Keep the HTTP status when the response is not JSON. */ }
      throw new Error(message);
    }
    return response.json();
  });
}

function setMessage(message, tone = '') {
  const element = $('#calibration-message');
  element.textContent = message;
  element.dataset.tone = tone;
}

function notifyReviewUpdated(evaluationId) {
  try {
    localStorage.setItem('prompt-arena-review-updated', JSON.stringify({
      evaluation_id: evaluationId,
      kind: 'calibration-rating',
      updated_at: Date.now(),
    }));
  } catch (_) {}
}

function criterionLabel(criterion, fallbackIndex = 0) {
  const type = criterion?.type || criterion?.kind || '';
  const description = criterion?.description || criterion?.name || criterion?.prompt || '';
  if (description) return `${criterionTypeLabels[type] || type || '评分标准'}：${description}`;
  if (type) return criterionTypeLabels[type] || type;
  return `评分标准 ${fallbackIndex + 1}`;
}

function criterionDetail(criterion) {
  if (!criterion || typeof criterion !== 'object') return '';
  const detail = { ...criterion };
  delete detail.type;
  delete detail.kind;
  delete detail.name;
  delete detail.description;
  delete detail.prompt;
  return Object.keys(detail).length ? JSON.stringify(detail, null, 2) : '';
}

function preview(value) {
  return formatValue(value).replace(/\s+/g, ' ').slice(0, 105);
}

function percent(value) {
  return value == null ? '暂无数据' : `${(value * 100).toFixed(1)}%`;
}

function groupedRows(rows = calibrationState.rows) {
  const cases = new Map();
  rows.forEach((row) => {
    if (!cases.has(row.case_id)) cases.set(row.case_id, { caseId: row.case_id, rows: [] });
    cases.get(row.case_id).rows.push(row);
  });
  return [...cases.values()];
}

function searchableCases() {
  const query = $('#calibration-search').value.trim().toLocaleLowerCase();
  return groupedRows().filter(({ caseId, rows }) => !query || [
    caseId,
    ...rows.map((row) => criterionLabel(row.criterion, row.check_index)),
    ...rows.map((row) => formatValue(row.input)),
    ...rows.map((row) => formatValue(row.response)),
  ].join(' ').toLocaleLowerCase().includes(query));
}

function renderCriteria() {
  const list = $('#calibration-criteria-list');
  if (!calibrationState.criteria.length) {
    list.innerHTML = '<p class="calibration-empty-inline">还没有可汇总的人工评分标准。</p>';
    return;
  }
  list.innerHTML = calibrationState.criteria.map((item, index) => {
    const label = criterionLabel(item.criterion, index);
    const rate = item.agreement_rate ?? 0;
    return `<article class="calibration-criterion-row">
      <div class="calibration-criterion-name"><strong>${escapeHTML(label)}</strong><small>已评 ${item.reviewed_count} 份 · ${item.disagreement_count} 份分歧</small></div>
      <div class="calibration-criterion-meter" role="img" aria-label="一致率 ${escapeHTML(percent(item.agreement_rate))}"><span style="width:${Math.max(0, Math.min(100, rate * 100))}%"></span></div>
      <strong class="calibration-criterion-rate" data-low="${rate < 0.7}">${escapeHTML(percent(item.agreement_rate))}</strong>
    </article>`;
  }).join('');
}

function renderOverview(data) {
  $('#calibration-agreement-rate').textContent = percent(data.agreement_rate);
  $('#calibration-agreement-count').textContent = data.agreement_count ?? 0;
  $('#calibration-disagreement-count').textContent = data.disagreement_count ?? 0;
  $('#calibration-reviewed-summary').textContent = `${data.reviewed_count ?? 0} 条评分已完成人工判断`;
  $('#calibration-visible-count').textContent = calibrationState.rows.length;
  renderCriteria();
}

function rowStatus(row) {
  if (row.agreed === true) return '一致';
  if (row.agreed === false) return '有分歧';
  return '待评分';
}

function renderCaseList() {
  const visible = searchableCases();
  $('#calibration-case-count').textContent = `${visible.length} / ${groupedRows().length}`;
  if (!visible.length) {
    $('#calibration-case-list').innerHTML = '<p class="calibration-empty-inline">没有符合筛选条件的样本。</p>';
    return;
  }
  $('#calibration-case-list').innerHTML = visible.map((item) => {
    const disagreementCount = item.rows.filter((row) => row.agreed === false).length;
    const pendingCount = item.rows.filter((row) => row.human_passed == null).length;
    const input = item.rows.find((row) => row.input != null)?.input;
    const statusLabel = disagreementCount ? `${disagreementCount} 项分歧` : pendingCount ? `${pendingCount} 项待评分` : '评分已一致';
    const status = disagreementCount ? 'disagreement' : pendingCount ? 'pending' : 'agreement';
    return `<button class="calibration-case-option" type="button" data-case-id="${escapeHTML(item.caseId)}" aria-current="${item.caseId === calibrationState.selectedCaseId}">
      <span class="calibration-case-option-head"><strong>${escapeHTML(item.caseId)}</strong><span class="calibration-status-badge" data-status="${status}">${statusLabel}</span></span>
      <small>${escapeHTML(preview(input))}</small>
      <span class="calibration-case-score">${item.rows.length} 项评分标准</span>
    </button>`;
  }).join('');
}

function statusBadge(row) {
  const status = row.agreed === false ? 'disagreement' : row.agreed === true ? 'agreement' : 'pending';
  return `<span class="calibration-status-badge" data-status="${status}">${rowStatus(row)}</span>`;
}

function renderRating(row, rowIndex) {
  const suffix = `${rowIndex}-${row.check_index}`;
  const selectedHuman = row.human_passed === true ? 'true' : row.human_passed === false ? 'false' : '';
  const detail = row.auto_detail ? `<p class="calibration-auto-detail">${escapeHTML(row.auto_detail)}</p>` : '';
  const definition = criterionDetail(row.criterion);
  return `<article class="calibration-check-card" data-check-index="${row.check_index}" data-variant-name="${escapeHTML(row.variant_name)}">
    <header class="calibration-check-heading"><div><p class="eyebrow">评分标准 ${row.check_index + 1}</p><h3>${escapeHTML(criterionLabel(row.criterion, row.check_index))}</h3></div>${statusBadge(row)}</header>
    ${definition ? `<details class="calibration-criterion-definition"><summary>查看评分条件</summary><pre>${escapeHTML(definition)}</pre></details>` : ''}
    <div class="calibration-judgment-grid">
      <section class="calibration-auto-judgment"><span class="calibration-judgment-label">自动评审</span><strong data-passed="${row.auto_passed}">${row.auto_passed ? '通过' : '未通过'}</strong>${detail}</section>
      <section class="calibration-human-judgment">
        <label class="calibration-judgment-label" for="human-rating-${suffix}">人工判断</label>
        <select id="human-rating-${suffix}" class="calibration-human-rating" aria-label="${escapeHTML(criterionLabel(row.criterion, row.check_index))}的人工判断">
          <option value="" ${selectedHuman === '' ? 'selected' : ''}>选择人工结论</option>
          <option value="true" ${selectedHuman === 'true' ? 'selected' : ''}>通过</option>
          <option value="false" ${selectedHuman === 'false' ? 'selected' : ''}>未通过</option>
        </select>
        <label class="calibration-note-label" for="human-note-${suffix}">复核备注</label>
        <textarea id="human-note-${suffix}" class="calibration-human-note" maxlength="2000" rows="2" placeholder="可记录判断理由或提示词改进方向">${escapeHTML(row.notes || '')}</textarea>
        <div class="calibration-save-row"><small>${row.updated_at ? `上次保存：${escapeHTML(new Date(row.updated_at).toLocaleString())}` : '尚未录入人工判断'}</small><button class="primary-button calibration-save" type="button">保存判断</button></div>
      </section>
    </div>
  </article>`;
}

function renderDetail() {
  const selected = groupedRows().find((item) => item.caseId === calibrationState.selectedCaseId);
  if (!selected) {
    $('#calibration-detail').innerHTML = '<section class="panel calibration-empty"><p>选择左侧样本，查看自动评审依据并录入人工判断。</p></section>';
    return;
  }
  const row = selected.rows[0];
  const tags = Array.isArray(row.tags) ? row.tags : [];
  const variantGroups = new Map();
  selected.rows.forEach((item) => {
    if (!variantGroups.has(item.variant_name)) variantGroups.set(item.variant_name, []);
    variantGroups.get(item.variant_name).push(item);
  });
  let rowIndex = 0;
  const ratings = [...variantGroups.entries()].map(([variantName, rows]) => `<section class="calibration-variant-ratings">
    <header class="calibration-variant-heading"><h3>${escapeHTML(variantName || '未命名版本')}</h3><span>${rows.length} 项评分标准</span></header>
    <div class="calibration-check-list">${rows.map((item) => renderRating(item, rowIndex++)).join('')}</div>
  </section>`).join('');
  $('#calibration-detail').innerHTML = `<section class="panel calibration-sample">
    <header class="calibration-sample-heading"><div><p class="eyebrow">样本详情</p><h2>${escapeHTML(selected.caseId)}</h2></div><span>${selected.rows.length} 项评分标准${tags.length ? ` · ${escapeHTML(tags.join('、'))}` : ''}</span></header>
    <div class="calibration-context-grid">
      <section><h3>样本输入</h3><pre>${escapeHTML(formatValue(row.input))}</pre></section>
      <section><h3>参考答案</h3><pre>${escapeHTML(formatValue(row.expected))}</pre></section>
    </div>
    <section class="calibration-response"><h3>模型回答</h3><pre>${escapeHTML(formatValue(row.response))}</pre></section>
  </section>
  <section class="panel calibration-ratings">
    <header class="calibration-ratings-heading"><div><p class="eyebrow">人工评分</p><h2>逐项对照自动与人工判断</h2></div><span>选择人工结论并保存，分歧会计入一致率</span></header>
    <div class="calibration-all-variants">${ratings}</div>
  </section>`;
}

function render() {
  renderOverview({
    agreement_rate: calibrationState.agreementRate,
    agreement_count: calibrationState.agreementCount,
    disagreement_count: calibrationState.disagreementCount,
    reviewed_count: calibrationState.reviewedCount,
  });
  renderCaseList();
  renderDetail();
}

function updateExportLink() {
  const link = $('#calibration-export');
  if (!calibrationState.evaluation) {
    link.href = '#';
    link.setAttribute('aria-disabled', 'true');
    return;
  }
  const query = new URLSearchParams();
  if (calibrationState.variantName) query.set('variant_name', calibrationState.variantName);
  if (calibrationState.filter !== 'all') query.set('filter', calibrationState.filter);
  const suffix = query.toString();
  link.href = `/api/judge-calibration/evaluations/${encodeURIComponent(calibrationState.evaluation.id)}/export.csv${suffix ? `?${suffix}` : ''}`;
  link.setAttribute('aria-disabled', 'false');
}

async function loadCalibration({ preserveSelection = true, preferredCaseId = '' } = {}) {
  const evaluationId = $('#calibration-evaluation').value;
  if (!evaluationId) return;
  const requestId = ++calibrationState.loadRequest;
  const previousCaseId = preserveSelection ? calibrationState.selectedCaseId : '';
  calibrationState.variantName = $('#calibration-variant').value;
  calibrationState.filter = $('#calibration-filter').value;
  const query = new URLSearchParams();
  if (calibrationState.variantName) query.set('variant_name', calibrationState.variantName);
  if (calibrationState.filter !== 'all') query.set('filter', calibrationState.filter);
  const suffix = query.toString();
  const path = `/api/judge-calibration/evaluations/${encodeURIComponent(evaluationId)}${suffix ? `?${suffix}` : ''}`;
  setMessage('正在读取自动评分与人工判断…');
  updateExportLink();
  try {
    const data = await api(path);
    if (requestId !== calibrationState.loadRequest) return;
    calibrationState.evaluation = calibrationState.evaluations.find((item) => item.id === evaluationId) || { id: evaluationId };
    calibrationState.rows = data.rows || [];
    calibrationState.criteria = data.criteria || [];
    calibrationState.agreementRate = data.agreement_rate;
    calibrationState.agreementCount = data.agreement_count ?? 0;
    calibrationState.disagreementCount = data.disagreement_count ?? 0;
    calibrationState.reviewedCount = data.reviewed_count ?? 0;
    const available = groupedRows();
    const requestedCaseId = preferredCaseId || previousCaseId;
    calibrationState.selectedCaseId = available.some((item) => item.caseId === requestedCaseId)
      ? requestedCaseId : available[0]?.caseId || '';
    const params = new URLSearchParams(location.search);
    params.set('evaluation_id', evaluationId);
    if (calibrationState.variantName) params.set('variant_name', calibrationState.variantName);
    else params.delete('variant_name');
    history.replaceState({}, '', `${location.pathname}?${params}`);
    render();
    setMessage(available.length ? `已载入 ${available.length} 个样本，可逐项记录人工判断。` : '没有符合当前筛选条件的评分样本。');
  } catch (error) {
    if (requestId !== calibrationState.loadRequest) return;
    setMessage(`无法载入校准结果：${error.message}`, 'error');
    calibrationState.rows = [];
    calibrationState.criteria = [];
    render();
  }
}

async function saveRating(button) {
  const card = button.closest('[data-check-index]');
  if (!card || !calibrationState.evaluation) return;
  const checkIndex = Number(card.dataset.checkIndex);
  const rating = $('.calibration-human-rating', card).value;
  if (rating !== 'true' && rating !== 'false') {
    setMessage('请先选择人工判断：通过或未通过。', 'error');
    $('.calibration-human-rating', card).focus();
    return;
  }
  button.disabled = true;
  setMessage('正在保存人工判断…');
  try {
    await api(`/api/judge-calibration/evaluations/${encodeURIComponent(calibrationState.evaluation.id)}`, {
      method: 'POST',
      body: JSON.stringify({
        variant_name: card.dataset.variantName,
        case_id: calibrationState.selectedCaseId,
        check_index: checkIndex,
        human_passed: rating === 'true',
        notes: $('.calibration-human-note', card).value,
      }),
    });
    notifyReviewUpdated(calibrationState.evaluation.id);
    await loadCalibration();
    setMessage(`样本 ${calibrationState.selectedCaseId} 的人工判断已保存。`, 'success');
  } catch (error) {
    setMessage(`保存失败：${error.message}`, 'error');
    button.disabled = false;
  }
}

function renderEvaluationOptions(evaluations, preferredId = '') {
  const select = $('#calibration-evaluation');
  select.innerHTML = evaluations.map((item) => {
    const created = item.created_at ? new Date(item.created_at).toLocaleString() : item.id;
    const variants = (item.variants || []).map((variant) => variant.name).filter(Boolean).join('、');
    return `<option value="${escapeHTML(item.id)}">${escapeHTML(created)} · ${escapeHTML(variants || '已保存评测')}</option>`;
  }).join('');
  if (preferredId && evaluations.some((item) => item.id === preferredId)) select.value = preferredId;
}

function renderVariantOptions(evaluation, preferredName = '') {
  const select = $('#calibration-variant');
  const variants = evaluation?.variants || [];
  select.innerHTML = '<option value="">全部版本</option>' + variants.map((variant) => {
    const name = variant.name || '未命名版本';
    return `<option value="${escapeHTML(name)}">${escapeHTML(name)}</option>`;
  }).join('');
  select.disabled = variants.length === 0;
  if (preferredName && variants.some((variant) => variant.name === preferredName)) select.value = preferredName;
}

function setFiltersEnabled(enabled) {
  $('#calibration-variant').disabled = !enabled || $('#calibration-variant').options.length < 2;
  $('#calibration-filter').disabled = !enabled;
  $('#calibration-search').disabled = !enabled;
}

async function chooseEvaluation(evaluationId, preferredVariant = '') {
  const evaluation = calibrationState.evaluations.find((item) => item.id === evaluationId);
  if (!evaluation) return;
  calibrationState.selectedCaseId = '';
  renderVariantOptions(evaluation, preferredVariant);
  setFiltersEnabled(true);
  await loadCalibration({ preserveSelection: false });
}

$('#calibration-evaluation').addEventListener('change', (event) => {
  chooseEvaluation(event.target.value).catch((error) => setMessage(`无法载入评测：${error.message}`, 'error'));
});

$('#calibration-variant').addEventListener('change', () => loadCalibration({ preserveSelection: false }));
$('#calibration-filter').addEventListener('change', () => loadCalibration({ preserveSelection: true }));
$('#calibration-search').addEventListener('input', () => {
  renderCaseList();
  const visible = searchableCases();
  if (!visible.some((item) => item.caseId === calibrationState.selectedCaseId)) {
    calibrationState.selectedCaseId = visible[0]?.caseId || '';
    renderDetail();
  }
});

$('#calibration-case-list').addEventListener('click', (event) => {
  const option = event.target.closest('[data-case-id]');
  if (!option) return;
  calibrationState.selectedCaseId = option.dataset.caseId;
  renderCaseList();
  renderDetail();
});

$('#calibration-detail').addEventListener('click', (event) => {
  const button = event.target.closest('.calibration-save');
  if (button) saveRating(button);
});

async function loadPage() {
  try {
    const result = await api('/api/judge-calibration/evaluations');
    calibrationState.evaluations = result.evaluations || [];
    if (!calibrationState.evaluations.length) {
      $('#calibration-evaluation').innerHTML = '<option value="">暂无已保存评测</option>';
      setFiltersEnabled(false);
      $('#calibration-case-list').innerHTML = '<p class="calibration-empty-inline">先在评测工作台运行并保存一次评测。</p>';
      $('#calibration-case-count').textContent = '0';
      $('#calibration-visible-count').textContent = '0';
      $('#calibration-criteria-list').innerHTML = '<p class="calibration-empty-inline">暂无可校准评分标准。</p>';
      setMessage('暂无已保存评测。运行评测后即可开始人工校准。');
      return;
    }
    const params = new URLSearchParams(location.search);
    const returnEvaluation = params.get('return_evaluation') || '';
    const returnLink = $('#calibration-return');
    if (returnEvaluation && returnLink) {
      const returnParams = new URLSearchParams({ evaluation: returnEvaluation });
      const returnVariant = params.get('return_variant_name') || '';
      const returnCase = params.get('return_case_id') || '';
      const returnDimension = params.get('return_dimension') || '';
      if (returnVariant) returnParams.set('variant_name', returnVariant);
      if (returnCase) returnParams.set('case_id', returnCase);
      if (returnDimension) returnParams.set('dimension', returnDimension);
      returnLink.href = `/#${returnParams}`;
      returnLink.textContent = '返回能力得分卡';
    }
    const preferredId = params.get('evaluation_id') || '';
    renderEvaluationOptions(calibrationState.evaluations, preferredId);
    const selectedId = $('#calibration-evaluation').value;
    const chosen = calibrationState.evaluations.find((item) => item.id === selectedId);
    renderVariantOptions(chosen, params.get('variant_name') || '');
    setFiltersEnabled(true);
    await loadCalibration({ preserveSelection: false, preferredCaseId: params.get('case_id') || '' });
  } catch (error) {
    setMessage(`无法读取已保存评测：${error.message}`, 'error');
    $('#calibration-case-list').innerHTML = '<p class="calibration-empty-inline">请确认评测服务已启动后重试。</p>';
  }
}

loadPage();
