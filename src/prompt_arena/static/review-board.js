const $ = (selector, root = document) => root.querySelector(selector);
const reviewState = {
  evaluation: null,
  reviews: new Map(),
  preferences: new Map(),
  sampleNotes: new Map(),
  sampleNoteDrafts: new Map(),
  cases: [],
  selectedCaseId: '',
  savingPreference: false,
  queueVariantNames: [],
  addingToQueue: false,
  savingSampleNote: false,
};

const statusLabels = { pending: '待复核', review: '复核中', done: '已复核' };

function escapeHTML(value) {
  return String(value ?? '').replace(/[&<>"']/g, (character) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  })[character]);
}

function sampleNoteDraftKey(evaluationId, caseId) {
  return `${evaluationId}\u0000${caseId}`;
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

function availableQueueVariants(selected) {
  return selected.variants.filter(({ row }) => !row.error && typeof row.response === 'string' && row.response.trim());
}

function updateQueueEntryControls() {
  const first = $('#queue-variant-a', $('#review-detail'));
  const second = $('#queue-variant-b', $('#review-detail'));
  const button = $('#add-review-case', $('#review-detail'));
  if (!first || !second || !button) return;
  const status = $('#queue-entry-status', $('#review-detail'));
  const caseId = button.dataset.caseId || '';
  if (status.dataset.caseId !== caseId) {
    status.dataset.caseId = caseId;
    status.dataset.tone = '';
  }
  first.disabled = reviewState.addingToQueue || first.options.length < 2;
  second.disabled = reviewState.addingToQueue || second.options.length < 2;
  const names = [first.value, second.value];
  button.disabled = reviewState.addingToQueue || !names[0] || !names[1] || names[0] === names[1];
  if (['pending', 'success', 'error'].includes(status.dataset.tone)) return;
  if (names[0] === names[1]) status.textContent = '请选择两个不同的回答版本。';
  else if (!names[0] || !names[1]) status.textContent = '此样本需要两个已有回答版本才能加入复核。';
  else status.textContent = '加入时会附带上方填写的复核备注，不会重新调用模型。';
}

function preferenceFor(caseId) {
  return reviewState.preferences.get(caseId)?.choice || null;
}

function renderPreferenceSummary() {
  const counts = { a: 0, b: 0, tie: 0, pending: 0 };
  reviewState.cases.forEach(({ caseId }) => {
    const preference = preferenceFor(caseId);
    if (Object.hasOwn(counts, preference)) counts[preference] += 1;
    else counts.pending += 1;
  });
  $('#preference-a-count').textContent = counts.a;
  $('#preference-b-count').textContent = counts.b;
  $('#preference-tie-count').textContent = counts.tie;
  $('#preference-pending-count').textContent = counts.pending;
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
    const hasSampleNote = Boolean(reviewState.sampleNotes.get(item.caseId)?.note);
    const preference = preferenceFor(item.caseId);
    const preview = item.variants.find(({ row }) => row.input != null)?.row.input;
    const spread = scoreSpread(item);
    const points = spread == null ? null : Math.round(spread * 100);
    const scoreSummary = spread == null ? '可评分版本不足' : spread ? `版本分差 ${points || '<1'} 分` : '版本评分一致';
    const badge = preference ? ({ a: 'A 更好', b: 'B 更好', tie: '持平' }[preference]) : statusLabels[review.status];
    return `<button class="review-case-option" type="button" data-case-id="${escapeHTML(item.caseId)}" aria-current="${item.caseId === reviewState.selectedCaseId}">
      <span class="review-case-option-head"><strong>${escapeHTML(item.caseId)}</strong><span class="review-status-badge" data-status="${preference ? 'done' : review.status}">${badge}</span></span>
      <small>${escapeHTML(casePreview(preview))}</small>
      <span class="review-case-score-gap" data-different="${spread > 0}">${scoreSummary}${hasSampleNote ? ' · 有审阅备注' : ''}</span>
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
  const option = index === 0 ? 'A' : index === 1 ? 'B' : `C${index - 1}`;
  return `<article class="review-answer-card">
    <header class="review-answer-head">
      <div class="review-answer-identity"><strong>选项 ${option} · ${escapeHTML(name)}</strong><span>${escapeHTML(model)}${row.latency_ms != null ? ` · ${escapeHTML(row.latency_ms)} 毫秒` : ''}</span></div>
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
  const preference = preferenceFor(selected.caseId);
  const updatedAt = review.updated_at ? `上次保存：${new Date(review.updated_at).toLocaleString()}` : '尚未保存复核结论';
  const selectedIndex = reviewState.cases.findIndex((item) => item.caseId === selected.caseId);
  const hasNext = selectedIndex >= 0 && selectedIndex < reviewState.cases.length - 1;
  const preferenceNames = { a: 'A 更好', b: 'B 更好', tie: '持平' };
  const sampleNote = reviewState.sampleNotes.get(selected.caseId);
  const noteDraftKey = sampleNoteDraftKey(reviewState.evaluation.id, selected.caseId);
  const hasSampleNoteDraft = reviewState.sampleNoteDrafts.has(noteDraftKey);
  const sampleNoteText = reviewState.sampleNoteDrafts.has(noteDraftKey)
    ? reviewState.sampleNoteDrafts.get(noteDraftKey) : sampleNote?.note || '';
  const savedSampleNoteText = sampleNote?.note || '';
  const sampleNoteIsDirty = sampleNoteText.trim() !== savedSampleNoteText;
  const sampleNoteStatus = sampleNoteIsDirty ? '有尚未保存的修改。'
    : hasSampleNoteDraft ? '与已保存的审阅备注一致。'
      : sampleNote?.updated_at ? `上次保存：${new Date(sampleNote.updated_at).toLocaleString('zh-CN')}` : '备注独立保存，不会修改复核状态。';
  const queueVariants = availableQueueVariants(selected);
  const queueNames = queueVariants.map(({ variant }) => variant.name);
  const currentPair = reviewState.queueVariantNames.filter((name) => queueNames.includes(name));
  const queueNameA = currentPair[0] || queueNames[0] || '';
  const queueNameB = currentPair.find((name) => name !== queueNameA) || queueNames.find((name) => name !== queueNameA) || '';
  reviewState.queueVariantNames = [queueNameA, queueNameB];
  const queueOptions = (chosen) => queueVariants.map(({ variant }) => `<option value="${escapeHTML(variant.name)}" ${variant.name === chosen ? 'selected' : ''}>${escapeHTML(variant.name)}</option>`).join('');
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
    <header class="review-annotation-head"><p class="eyebrow">人工偏好</p><h3>哪一个回答更好？</h3><p class="subtle">选择后会保存本条偏好，并自动打开下一条待选样本。</p></header>
    <div class="review-preference-actions" role="group" aria-label="选择更好的回答">
      <button class="preference-button" type="button" data-preference="a" aria-pressed="${preference === 'a'}" ${selected.variants.length < 2 || reviewState.savingPreference ? 'disabled' : ''}>A 更好</button>
      <button class="preference-button" type="button" data-preference="b" aria-pressed="${preference === 'b'}" ${selected.variants.length < 2 || reviewState.savingPreference ? 'disabled' : ''}>B 更好</button>
      <button class="preference-button" type="button" data-preference="tie" aria-pressed="${preference === 'tie'}" ${selected.variants.length < 2 || reviewState.savingPreference ? 'disabled' : ''}>持平</button>
    </div>
    <div class="review-preference-current">当前选择：${escapeHTML(preferenceNames[preference] || '尚未选择')}</div>
    ${selected.variants.length < 2 ? '<p class="subtle">这份评测至少需要两个提示词版本才能记录偏好。</p>' : ''}
    <div class="review-fields">
      <label for="review-status">复核状态<select id="review-status">
        <option value="pending" ${review.status === 'pending' ? 'selected' : ''}>待复核</option>
        <option value="review" ${review.status === 'review' ? 'selected' : ''}>复核中</option>
        <option value="done" ${review.status === 'done' ? 'selected' : ''}>已复核</option>
      </select></label>
      <label for="review-conclusion-notes">复核结论说明<textarea id="review-conclusion-notes" maxlength="4000" placeholder="记录回答差异、问题原因或后续提示词改进建议">${escapeHTML(review.notes)}</textarea></label>
    </div>
    <section class="sample-review-note" aria-label="样本审阅备注">
      <label for="sample-review-note">审阅备注<textarea id="sample-review-note" maxlength="4000" placeholder="例如：事实正确但太啰嗦；需要专家复核">${escapeHTML(sampleNoteText)}</textarea></label>
      <div class="sample-review-note-actions"><span id="sample-review-note-status" role="status" aria-live="polite">${escapeHTML(sampleNoteStatus)}</span><button class="secondary-button" id="save-sample-review-note" type="button">保存备注</button><button class="text-button" id="delete-sample-review-note" type="button" ${sampleNote?.note ? '' : 'disabled'}>删除备注</button></div>
    </section>
    <section class="review-queue-entry" aria-label="加入人工复核队列">
      <div class="review-queue-entry-heading"><h4>加入人工复核队列</h4><p>复用本次评测中已保存的回答；不会重新调用模型。</p></div>
      <div class="review-queue-entry-controls">
        <label for="queue-variant-a">回答版本 A</label><select id="queue-variant-a" ${queueVariants.length < 2 || reviewState.addingToQueue ? 'disabled' : ''}>${queueOptions(queueNameA)}</select>
        <label for="queue-variant-b">回答版本 B</label><select id="queue-variant-b" ${queueVariants.length < 2 || reviewState.addingToQueue ? 'disabled' : ''}>${queueOptions(queueNameB)}</select>
        <button class="secondary-button" id="add-review-case" type="button" data-case-id="${escapeHTML(selected.caseId)}" ${queueVariants.length < 2 || reviewState.addingToQueue ? 'disabled' : ''}>加入复核</button>
      </div>
      <p class="review-queue-entry-status" id="queue-entry-status" data-case-id="${escapeHTML(selected.caseId)}" role="status" aria-live="polite">${queueVariants.length < 2 ? '此样本至少需要两个有回答的版本才能加入复核。' : '加入时会附带上方填写的复核备注，不会重新调用模型。'}</p>
    </section>
    <div class="review-save-row"><span class="review-updated-at">${escapeHTML(updatedAt)}</span><button class="secondary-button" id="save-review" type="button">仅保存备注</button></div>
    <div class="review-next-row"><button class="text-button" id="previous-review" type="button" ${selectedIndex <= 0 ? 'disabled' : ''}>← 上一条</button><span>第 ${selectedIndex + 1} / ${reviewState.cases.length} 条</span><button class="text-button" id="next-review" type="button" ${!hasNext ? 'disabled' : ''}>下一条 →</button></div>
  </section>`;
  $('#queue-variant-a', $('#review-detail')).addEventListener('change', () => {
    reviewState.queueVariantNames = [$('#queue-variant-a', $('#review-detail')).value, $('#queue-variant-b', $('#review-detail')).value];
    updateQueueEntryControls();
  });
  $('#queue-variant-b', $('#review-detail')).addEventListener('change', () => {
    reviewState.queueVariantNames = [$('#queue-variant-a', $('#review-detail')).value, $('#queue-variant-b', $('#review-detail')).value];
    updateQueueEntryControls();
  });
  updateSampleNoteControls();
}

function render() {
  renderPreferenceSummary();
  renderCaseList();
  renderDetail();
}

async function loadEvaluation(evaluationId) {
  if (!evaluationId) return;
  setMessage('正在加载评测样本…');
  $('#export-review').href = `/api/review-board/evaluations/${encodeURIComponent(evaluationId)}/export.csv`;
  $('#export-review').setAttribute('aria-disabled', 'false');
  const [data, noteData] = await Promise.all([
    api(`/api/review-board/evaluations/${encodeURIComponent(evaluationId)}`),
    api(`/api/review-notes/evaluations/${encodeURIComponent(evaluationId)}`),
  ]);
  reviewState.evaluation = data.evaluation;
  reviewState.reviews = new Map((data.reviews || []).map((item) => [item.case_id, item]));
  reviewState.preferences = new Map((data.preferences || []).map((item) => [item.case_id, item]));
  reviewState.sampleNotes = new Map((noteData.items || []).filter((item) => item.note).map((item) => [item.case_id, item]));
  reviewState.cases = buildCases(data.evaluation);
  const query = new URLSearchParams(location.search);
  query.set('evaluation_id', evaluationId);
  history.replaceState({}, '', `${location.pathname}?${query}`);
  if (!reviewState.cases.some((item) => item.caseId === reviewState.selectedCaseId)) {
    reviewState.selectedCaseId = reviewState.cases[0]?.caseId || '';
  }
  render();
  setMessage(reviewState.cases.length ? `已载入 ${reviewState.cases.length} 个样本。选择 A 更好、B 更好或持平，系统会保存并继续下一条。` : '这份评测没有可审阅的样本。');
}

async function saveReview() {
  const caseId = reviewState.selectedCaseId;
  if (!caseId || !reviewState.evaluation) return;
  const button = $('#save-review');
  const status = $('#review-status').value;
  const notes = $('#review-conclusion-notes').value;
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

function notifyReviewNotesUpdated(evaluationId) {
  try {
    localStorage.setItem('prompt-arena-review-updated', JSON.stringify({ evaluation_id: evaluationId, updated_at: Date.now() }));
  } catch (_) { /* 浏览器禁用本地存储时，备注仍会保存在服务端。 */ }
}

function updateSampleNoteControls() {
  const textarea = $('#sample-review-note', $('#review-detail'));
  const saveButton = $('#save-sample-review-note', $('#review-detail'));
  const deleteButton = $('#delete-sample-review-note', $('#review-detail'));
  if (!textarea || !saveButton || !deleteButton) return;
  const selectedId = reviewState.selectedCaseId;
  const savedNote = reviewState.sampleNotes.get(selectedId)?.note || '';
  const hasSavedNote = Boolean(savedNote);
  textarea.disabled = reviewState.savingSampleNote;
  saveButton.disabled = reviewState.savingSampleNote || !textarea.value.trim() || textarea.value.trim() === savedNote;
  deleteButton.disabled = reviewState.savingSampleNote || !hasSavedNote;
}

async function saveSampleReviewNote() {
  const caseId = reviewState.selectedCaseId;
  const evaluationId = reviewState.evaluation?.id;
  const textarea = $('#sample-review-note', $('#review-detail'));
  if (!caseId || !evaluationId || !textarea || reviewState.savingSampleNote) return;
  const note = textarea.value.trim();
  const status = $('#sample-review-note-status', $('#review-detail'));
  if (!note) {
    status.textContent = '请填写备注；如需清除已有备注，请选择删除备注。';
    return;
  }
  reviewState.savingSampleNote = true;
  updateSampleNoteControls();
  status.textContent = '正在保存审阅备注…';
  try {
    const saved = await api(`/api/review-notes/evaluations/${encodeURIComponent(evaluationId)}/cases/${encodeURIComponent(caseId)}`, {
      method: 'PUT', body: JSON.stringify({ note }),
    });
    reviewState.sampleNotes.set(caseId, saved);
    reviewState.sampleNoteDrafts.delete(sampleNoteDraftKey(evaluationId, caseId));
    textarea.value = saved.note;
    status.textContent = `已保存：${new Date(saved.updated_at).toLocaleString('zh-CN')}`;
    notifyReviewNotesUpdated(evaluationId);
    renderCaseList();
  } catch (error) {
    status.textContent = `保存失败：${error.message}`;
  } finally {
    reviewState.savingSampleNote = false;
    updateSampleNoteControls();
  }
}

async function deleteSampleReviewNote() {
  const caseId = reviewState.selectedCaseId;
  const evaluationId = reviewState.evaluation?.id;
  if (!caseId || !evaluationId || reviewState.savingSampleNote || !reviewState.sampleNotes.get(caseId)?.note) return;
  const status = $('#sample-review-note-status', $('#review-detail'));
  reviewState.savingSampleNote = true;
  updateSampleNoteControls();
  status.textContent = '正在删除审阅备注…';
  try {
    await api(`/api/review-notes/evaluations/${encodeURIComponent(evaluationId)}/cases/${encodeURIComponent(caseId)}`, { method: 'DELETE' });
    reviewState.sampleNotes.delete(caseId);
    reviewState.sampleNoteDrafts.delete(sampleNoteDraftKey(evaluationId, caseId));
    $('#sample-review-note', $('#review-detail')).value = '';
    status.textContent = '审阅备注已删除。';
    notifyReviewNotesUpdated(evaluationId);
    renderCaseList();
  } catch (error) {
    status.textContent = `删除失败：${error.message}`;
  } finally {
    reviewState.savingSampleNote = false;
    updateSampleNoteControls();
  }
}

function moveToNextPending() {
  const current = reviewState.cases.findIndex((item) => item.caseId === reviewState.selectedCaseId);
  let next = -1;
  for (let offset = 1; offset < reviewState.cases.length; offset += 1) {
    const index = (current + offset) % reviewState.cases.length;
    if (!preferenceFor(reviewState.cases[index].caseId)) { next = index; break; }
  }
  if (next >= 0) {
    reviewState.selectedCaseId = reviewState.cases[next].caseId;
    render();
    return true;
  }
  return false;
}

async function savePreference(preference) {
  const caseId = reviewState.selectedCaseId;
  const evaluation = reviewState.evaluation;
  if (!caseId || !evaluation || reviewState.savingPreference) return;
  reviewState.savingPreference = true;
  renderDetail();
  setMessage('正在保存人工偏好…');
  try {
    const savedPreference = await api(`/api/review-board/evaluations/${encodeURIComponent(evaluation.id)}/preferences/${encodeURIComponent(caseId)}`, {
      method: 'PUT', body: JSON.stringify({ choice: preference }),
    });
    reviewState.preferences.set(caseId, savedPreference);
    reviewState.savingPreference = false;
    if (moveToNextPending()) {
      setMessage(`已记录 ${caseId} 的人工偏好，已打开下一条待选样本。`, 'success');
    } else {
      render();
      setMessage(`已记录 ${caseId} 的人工偏好；所有样本均已选择。`, 'success');
    }
  } catch (error) {
    reviewState.savingPreference = false;
    renderDetail();
    setMessage(`保存偏好失败：${error.message}`, 'error');
  }
}

async function addSelectedCaseToQueue() {
  const caseId = reviewState.selectedCaseId;
  const evaluation = reviewState.evaluation;
  const variantNames = [$('#queue-variant-a', $('#review-detail')).value, $('#queue-variant-b', $('#review-detail')).value];
  if (!caseId || !evaluation || !variantNames[0] || !variantNames[1] || variantNames[0] === variantNames[1] || reviewState.addingToQueue) return;
  reviewState.addingToQueue = true;
  updateQueueEntryControls();
  const status = $('#queue-entry-status', $('#review-detail'));
  status.dataset.caseId = caseId;
  status.dataset.tone = 'pending';
  status.textContent = '正在加入复核队列…';
  try {
    await api(`/api/review-queue/evaluations/${encodeURIComponent(evaluation.id)}/cases/${encodeURIComponent(caseId)}`, {
      method: 'POST',
      body: JSON.stringify({ variant_names: variantNames, note: $('#review-conclusion-notes', $('#review-detail')).value.trim() }),
    });
    if (reviewState.selectedCaseId === caseId) {
      status.textContent = '已加入人工复核队列，可在复核队列页面查看。';
      status.dataset.tone = 'success';
    }
  } catch (error) {
    if (reviewState.selectedCaseId === caseId) {
      status.textContent = `加入复核失败：${error.message}`;
      status.dataset.tone = 'error';
    }
  } finally {
    reviewState.addingToQueue = false;
    updateQueueEntryControls();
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
  const preferenceButton = event.target.closest('[data-preference]');
  if (preferenceButton) savePreference(preferenceButton.dataset.preference);
  if (event.target.closest('#add-review-case')) addSelectedCaseToQueue();
  if (event.target.closest('#save-review')) saveReview();
  if (event.target.closest('#save-sample-review-note')) saveSampleReviewNote();
  if (event.target.closest('#delete-sample-review-note')) deleteSampleReviewNote();
  if (event.target.closest('#previous-review')) {
    const current = reviewState.cases.findIndex((item) => item.caseId === reviewState.selectedCaseId);
    if (current > 0) { reviewState.selectedCaseId = reviewState.cases[current - 1].caseId; render(); }
  }
  if (event.target.closest('#next-review')) {
    const current = reviewState.cases.findIndex((item) => item.caseId === reviewState.selectedCaseId);
    if (current >= 0 && current < reviewState.cases.length - 1) { reviewState.selectedCaseId = reviewState.cases[current + 1].caseId; render(); }
  }
});

$('#review-detail').addEventListener('input', (event) => {
  if (event.target.id !== 'sample-review-note') return;
  const caseId = reviewState.selectedCaseId;
  const evaluationId = reviewState.evaluation.id;
  const savedNote = reviewState.sampleNotes.get(caseId)?.note || '';
  const currentNote = event.target.value.trim();
  reviewState.sampleNoteDrafts.set(sampleNoteDraftKey(evaluationId, caseId), event.target.value);
  const status = $('#sample-review-note-status', $('#review-detail'));
  if (!currentNote && savedNote) status.textContent = '如需清除已有备注，请选择删除备注。';
  else if (currentNote === savedNote) status.textContent = '与已保存的审阅备注一致。';
  else if (currentNote) status.textContent = '有尚未保存的修改。';
  else status.textContent = '备注独立保存，不会修改复核状态。';
  updateSampleNoteControls();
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
