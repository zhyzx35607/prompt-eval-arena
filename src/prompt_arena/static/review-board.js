const $ = (selector, root = document) => root.querySelector(selector);
const reviewState = {
  evaluation: null,
  reviews: new Map(),
  cases: [],
  selectedCaseId: '',
};

const statusLabels = { pending: '待复核', review: '复核中', done: '已复核' };

function escapeHTML(value) {
  return String(value ?? '').replace(/[&<>"']/g, (character) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  })[character]);
}

function formatValue(value) {
  if (value == null || value === '') return '（无）';
  return typeof value === 'string' ? value : JSON.stringify(value, null, 2);
}

async function api(path, options = {}) {
  const response = await fetch(path, {
    headers: { 'Content-Type': 'application/json', ...(options.headers || {}) },
    ...options,
  });
  if (!response.ok) {
    let message = `${response.status} ${response.statusText}`;
    try {
      const body = await response.json();
      message = body.error || body.detail || message;
    } catch (_) { /* Keep the HTTP status message when the response is not JSON. */ }
    throw new Error(message);
  }
  return response.json();
}

function setMessage(message, tone = '') {
  const element = $('#review-message');
  element.textContent = message;
  element.dataset.tone = tone;
}

function reviewFor(caseId) {
  return reviewState.reviews.get(caseId) || { status: 'pending', notes: '' };
}

function rowScore(row) {
  const checks = Array.isArray(row?.checks) ? row.checks.filter((check) => typeof check?.passed === 'boolean') : [];
  if (checks.length) return checks.filter((check) => check.passed).length / checks.length;
  return null;
}

function scoreSpread(item) {
  const scores = item.variants.map(({ row }) => rowScore(row)).filter((score) => score != null);
  if (scores.length < 2) return null;
  return Math.max(...scores) - Math.min(...scores);
}

function scoreLabel(score) {
  return score == null ? '未评分' : `${(score * 100).toFixed(0)}%`;
}

function casePreview(value) {
  const text = typeof value === 'string' ? value : JSON.stringify(value ?? {});
  return text.replace(/\s+/g, ' ').slice(0, 115);
}

function buildCases(evaluation) {
  const cases = new Map();
  for (const variant of evaluation.variants || []) {
    for (const row of variant.rows || []) {
      if (typeof row.case_id !== 'string') continue;
      if (!cases.has(row.case_id)) cases.set(row.case_id, { caseId: row.case_id, variants: [] });
      cases.get(row.case_id).variants.push({ variant, row });
    }
  }
  return [...cases.values()];
}

function renderCaseList() {
  const filter = $('#review-filter').value;
  const scoreFilter = $('#review-score-filter').value;
  const visible = reviewState.cases.filter((item) => {
    const matchesStatus = reviewFor(item.caseId).status === filter || filter === 'all';
    const spread = scoreSpread(item);
    const matchesScore = scoreFilter !== 'different' || (spread != null && spread > 0);
    return matchesStatus && matchesScore;
  });
  $('#review-case-count').textContent = `${visible.length} / ${reviewState.cases.length}`;
  if (!visible.length) {
    $('#review-case-list').innerHTML = '<p class="subtle">没有符合筛选条件的样本。</p>';
    return;
  }
  $('#review-case-list').innerHTML = visible.map((item) => {
    const review = reviewFor(item.caseId);
    const preview = item.variants.find(({ row }) => row.input != null)?.row.input;
    const spread = scoreSpread(item);
    const points = spread == null ? null : Math.round(spread * 100);
    const scoreSummary = spread == null ? '可评分版本不足' : spread ? `版本分差 ${points || '<1'} 分` : '版本评分一致';
    return `<button class="review-case-option" type="button" data-case-id="${escapeHTML(item.caseId)}" aria-current="${item.caseId === reviewState.selectedCaseId}">
      <span class="review-case-option-head"><strong>${escapeHTML(item.caseId)}</strong><span class="review-status-badge" data-status="${review.status}">${statusLabels[review.status]}</span></span>
      <small>${escapeHTML(casePreview(preview))}</small>
      <span class="review-case-score-gap" data-different="${spread > 0}">${scoreSummary}</span>
    </button>`;
  }).join('');
}

function deltaLabel(score, baselineScore, index) {
  if (index === 0 || score == null || baselineScore == null) return index === 0 ? '基准版本' : '分差未知';
  const delta = Math.round((score - baselineScore) * 100);
  return `较首版 ${delta > 0 ? '+' : ''}${delta} 分`;
}

function renderAnswer(item, index, baselineScore) {
  const { variant, row } = item;
  const score = rowScore(row);
  const result = row.error ? 'fail' : row.passed === true ? 'pass' : row.passed === false ? 'fail' : '';
  const checks = (row.checks || []).map((check) => {
    const label = `${check.type || '评分'}：${check.detail || (check.passed ? '通过' : '未通过')}`;
    return `<span class="review-check" data-passed="${check.passed === true}">${escapeHTML(label)}</span>`;
  }).join('');
  const prompt = row.prompt || variant.template || '';
  const response = row.error ? '调用失败，未生成回答。' : row.response || '（空回答）';
  const name = variant.name || `版本 ${index + 1}`;
  const model = row.model || variant.model || '未标注模型';
  return `<article class="review-answer-card">
    <header class="review-answer-head">
      <div class="review-answer-identity"><strong>${escapeHTML(name)}</strong><span>${escapeHTML(model)}${row.latency_ms != null ? ` · ${escapeHTML(row.latency_ms)} 毫秒` : ''}</span></div>
      <div class="review-answer-score" data-result="${result}">${scoreLabel(score)}<span class="review-answer-delta">${deltaLabel(score, baselineScore, index)}</span></div>
    </header>
    ${row.error ? `<div class="review-answer-error">${escapeHTML(row.error)}</div>` : ''}
    <div class="review-answer-body">${escapeHTML(response)}</div>
    ${checks ? `<div class="review-checks">${checks}</div>` : ''}
    ${prompt ? `<details class="review-prompt"><summary>查看此版本使用的提示词</summary><pre>${escapeHTML(prompt)}</pre></details>` : ''}
  </article>`;
}

function renderDetail() {
  const selected = reviewState.cases.find((item) => item.caseId === reviewState.selectedCaseId);
  if (!selected) {
    $('#review-detail').innerHTML = '<section class="panel review-empty"><p>选择左侧样本，查看各版本回答并记录复核结论。</p></section>';
    return;
  }
  const canonicalRow = selected.variants.find(({ row }) => row.input != null)?.row || selected.variants[0].row;
  const baselineScore = rowScore(selected.variants[0]?.row);
  const review = reviewFor(selected.caseId);
  const updatedAt = review.updated_at ? `上次保存：${new Date(review.updated_at).toLocaleString()}` : '尚未保存复核结论';
  $('#review-detail').innerHTML = `<section class="panel review-sample">
    <header class="review-sample-heading"><div><p class="eyebrow">样本详情</p><h2>${escapeHTML(selected.caseId)}</h2></div><span>${selected.variants.length} 个版本</span></header>
    <div class="review-context-grid">
      <section class="review-context-block"><h3>样本输入</h3><pre>${escapeHTML(formatValue(canonicalRow.input))}</pre></section>
      <section class="review-context-block"><h3>参考答案</h3><pre>${escapeHTML(formatValue(canonicalRow.expected))}</pre></section>
    </div>
    <div class="review-variant-heading"><h3>回答与评分对照</h3><span>分数为该样本评分检查的通过比例</span></div>
    <div class="review-answer-grid">${selected.variants.map((item, index) => renderAnswer(item, index, baselineScore)).join('')}</div>
  </section>
  <section class="panel review-annotation">
    <header class="review-annotation-head"><p class="eyebrow">人工复核</p><h3>记录状态和备注</h3></header>
    <div class="review-fields">
      <label for="review-status">复核状态<select id="review-status">
        <option value="pending" ${review.status === 'pending' ? 'selected' : ''}>待复核</option>
        <option value="review" ${review.status === 'review' ? 'selected' : ''}>复核中</option>
        <option value="done" ${review.status === 'done' ? 'selected' : ''}>已复核</option>
      </select></label>
      <label for="review-notes">复核备注<textarea id="review-notes" maxlength="4000" placeholder="记录回答差异、问题原因或后续提示词改进建议">${escapeHTML(review.notes)}</textarea></label>
    </div>
    <div class="review-save-row"><span class="review-updated-at">${escapeHTML(updatedAt)}</span><button class="primary-button" id="save-review" type="button">保存复核记录</button></div>
  </section>`;
}

function render() {
  renderCaseList();
  renderDetail();
}

async function loadEvaluation(evaluationId) {
  if (!evaluationId) return;
  setMessage('正在加载评测样本…');
  $('#export-review').href = `/api/review-board/evaluations/${encodeURIComponent(evaluationId)}/export.csv`;
  $('#export-review').setAttribute('aria-disabled', 'false');
  const data = await api(`/api/review-board/evaluations/${encodeURIComponent(evaluationId)}`);
  reviewState.evaluation = data.evaluation;
  reviewState.reviews = new Map((data.reviews || []).map((item) => [item.case_id, item]));
  reviewState.cases = buildCases(data.evaluation);
  const query = new URLSearchParams(location.search);
  query.set('evaluation_id', evaluationId);
  history.replaceState({}, '', `${location.pathname}?${query}`);
  if (!reviewState.cases.some((item) => item.caseId === reviewState.selectedCaseId)) {
    reviewState.selectedCaseId = reviewState.cases[0]?.caseId || '';
  }
  render();
  setMessage(reviewState.cases.length ? `已载入 ${reviewState.cases.length} 个样本。选择样本查看答案并保存复核记录。` : '这份评测没有可审阅的样本。');
}

async function saveReview() {
  const caseId = reviewState.selectedCaseId;
  if (!caseId || !reviewState.evaluation) return;
  const button = $('#save-review');
  const status = $('#review-status').value;
  const notes = $('#review-notes').value;
  button.disabled = true;
  setMessage('正在保存复核记录…');
  try {
    const review = await api(`/api/review-board/evaluations/${encodeURIComponent(reviewState.evaluation.id)}/reviews/${encodeURIComponent(caseId)}`, {
      method: 'PUT', body: JSON.stringify({ status, notes }),
    });
    reviewState.reviews.set(caseId, review);
    render();
    setMessage(`样本 ${caseId} 的复核记录已保存。`, 'success');
  } catch (error) {
    setMessage(`保存失败：${error.message}`, 'error');
    button.disabled = false;
  }
}

$('#review-evaluation').addEventListener('change', async (event) => {
  reviewState.selectedCaseId = '';
  try { await loadEvaluation(event.target.value); }
  catch (error) { setMessage(`无法载入评测：${error.message}`, 'error'); }
});

function updateCaseFilters() {
  renderCaseList();
  if (!document.querySelector(`#review-case-list [data-case-id="${CSS.escape(reviewState.selectedCaseId)}"]`)) {
    const firstVisible = $('#review-case-list [data-case-id]');
    reviewState.selectedCaseId = firstVisible?.dataset.caseId || '';
    render();
  }
}

$('#review-filter').addEventListener('change', updateCaseFilters);
$('#review-score-filter').addEventListener('change', updateCaseFilters);

$('#review-case-list').addEventListener('click', (event) => {
  const card = event.target.closest('[data-case-id]');
  if (!card) return;
  reviewState.selectedCaseId = card.dataset.caseId;
  render();
});

$('#review-detail').addEventListener('click', (event) => {
  if (event.target.closest('#save-review')) saveReview();
});

async function loadPage() {
  try {
    const evaluations = await api('/api/evaluations');
    const select = $('#review-evaluation');
    if (!evaluations.length) {
      select.innerHTML = '<option value="">暂无已保存评测</option>';
      $('#review-case-list').innerHTML = '<p class="subtle">先在评测工作台运行并保存一次评测。</p>';
      setMessage('暂无已保存评测。运行评测后即可从这里开始复核。');
      return;
    }
    select.innerHTML = evaluations.map((item) => {
      const date = item.created_at ? new Date(item.created_at).toLocaleString() : item.id;
      const variants = (item.leaderboard || []).map((variant) => variant.name).join('、');
      return `<option value="${escapeHTML(item.id)}">${escapeHTML(date)} · ${escapeHTML(variants || `${item.case_count || 0} 个样本`)}</option>`;
    }).join('');
    const requestedId = new URLSearchParams(location.search).get('evaluation_id');
    if (requestedId && evaluations.some((item) => item.id === requestedId)) select.value = requestedId;
    await loadEvaluation(select.value);
  } catch (error) {
    setMessage(`无法读取已保存评测：${error.message}`, 'error');
    $('#review-case-list').innerHTML = '<p class="subtle">请检查评测工作台服务状态后重试。</p>';
  }
}

loadPage();
