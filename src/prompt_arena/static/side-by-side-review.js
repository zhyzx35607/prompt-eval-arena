const $ = (selector, root = document) => root.querySelector(selector);
const state = { evaluationId: '', evaluation: null, review: null, current: 0, busy: false, loading: false, sampleNotes: new Map(), sampleNoteDrafts: new Map(), savingSampleNote: false };
const query = new URLSearchParams(location.search);

function sampleNoteDraftKey(evaluationId, caseId) {
  return `${evaluationId}\u0000${caseId}`;
}

function escapeHTML(value) {
  return String(value ?? '').replace(/[&<>"']/g, (character) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[character]);
}

function display(value) {
  if (value == null || value === '') return '（空）';
  return typeof value === 'string' ? value : JSON.stringify(value, null, 2);
}

async function api(path, options) {
  let response;
  try {
    response = await fetch(path, { headers: { 'Content-Type': 'application/json' }, ...options });
  } catch (_) {
    throw new Error('无法连接评测服务，请检查网络后重试。');
  }
  if (!response.ok) {
    let message = `请求失败（HTTP ${response.status}）。`;
    try { message = (await response.json()).error || message; } catch (_) { /* 使用状态码提示。 */ }
    throw new Error(message);
  }
  return response.json();
}

function showError(error) {
  const host = $('#review-error');
  host.textContent = error?.message || '发生错误，请重试。';
  host.hidden = false;
}

function clearError() {
  $('#review-error').hidden = true;
}

function updateControls() {
  const locked = state.busy || state.loading || state.savingSampleNote;
  const compatible = (state.evaluation?.variants || []).length >= 2;
  $('#review-evaluation').disabled = locked;
  $('#variant-a').disabled = locked || !compatible;
  $('#variant-b').disabled = locked || !compatible;
  $('#load-review').disabled = locked || !compatible || !$('#variant-a').value || !$('#variant-b').value
    || $('#variant-a').value === $('#variant-b').value;
  $('#load-review').textContent = state.loading ? '正在载入…' : '开始并排审阅';
  $('#sample-select').disabled = locked;
  const rows = state.review?.rows || [];
  $('#previous-sample').disabled = locked || state.current <= 0;
  $('#next-sample').disabled = locked || state.current >= rows.length - 1;
  updateChoiceButtons(rows[state.current]);
  updateSampleNoteControls(rows[state.current]);
}

function clearReview() {
  state.review = null;
  state.sampleNotes = new Map();
  $('#review-workspace').hidden = true;
  renderSummary();
}

function setOptions(select, variants, selected, placeholder) {
  select.innerHTML = `<option value="">${escapeHTML(placeholder)}</option>${variants.map((variant) =>
    `<option value="${escapeHTML(variant.name)}"${variant.name === selected ? ' selected' : ''}>${escapeHTML(variant.name)}${variant.model ? ` · ${escapeHTML(variant.model)}` : ''}</option>`).join('')}`;
}

function setVariantOptions(evaluation, desiredA = '', desiredB = '') {
  const variants = evaluation?.variants || [];
  const a = $('#variant-a');
  const b = $('#variant-b');
  const selectedA = variants.some((variant) => variant.name === desiredA) ? desiredA : variants[0]?.name;
  const selectedB = variants.some((variant) => variant.name === desiredB) ? desiredB
    : variants.find((variant) => variant.name !== selectedA)?.name;
  setOptions(a, variants, selectedA, variants.length ? '选择 A 版本' : '该实验没有提示词版本');
  setOptions(b, variants, selectedB, variants.length ? '选择 B 版本' : '该实验没有提示词版本');
  updateControls();
}

async function selectEvaluation(evaluationId, desiredA = '', desiredB = '') {
  state.evaluationId = evaluationId;
  state.evaluation = null;
  clearReview();
  setVariantOptions(null);
  if (!evaluationId) return;
  clearError();
  state.loading = true;
  updateControls();
  try {
    const evaluation = await api(`/api/evaluations/${encodeURIComponent(evaluationId)}`);
    state.evaluation = evaluation;
    setVariantOptions(evaluation, desiredA, desiredB);
    const compatible = (evaluation.variants || []).length >= 2;
    if (!compatible) showError(new Error('该实验至少需要两个提示词版本才能并排审阅。'));
    if (compatible && $('#variant-a').value !== $('#variant-b').value) await loadReview();
  } catch (error) {
    showError(error);
  } finally {
    state.loading = false;
    updateControls();
  }
}

function renderSummary() {
  const summary = state.review?.summary || {};
  $('#summary-a').textContent = summary.a ?? 0;
  $('#summary-b').textContent = summary.b ?? 0;
  $('#summary-tie').textContent = summary.tie ?? 0;
  $('#summary-reviewed').textContent = summary.reviewed ?? 0;
  $('#summary-total').textContent = summary.total ?? state.review?.rows?.length ?? 0;
}

function scoreLabel(row) {
  const checks = Array.isArray(row?.checks) ? row.checks : [];
  if (!checks.length) return row?.error ? '生成失败' : '暂无自动评分';
  const passed = checks.filter((check) => check.passed).length;
  return `自动评分 ${passed} / ${checks.length} · ${row.passed ? '通过' : '未通过'}`;
}

function renderChecks(host, row) {
  const checks = Array.isArray(row?.checks) ? row.checks : [];
  host.innerHTML = checks.map((check) => `<span class="check-result ${check.passed ? 'passed' : 'failed'}"><span aria-hidden="true">${check.passed ? '✓' : '×'}</span> ${escapeHTML(check.detail || check.type)}</span>`).join('');
  if (row?.error) host.innerHTML += `<p class="generation-error">生成错误：${escapeHTML(row.error)}</p>`;
}

function updateChoiceButtons(row) {
  const choice = row?.preference?.choice;
  document.querySelectorAll('[data-choice]').forEach((button) => {
    button.setAttribute('aria-pressed', String(button.dataset.choice === choice));
    button.disabled = state.busy || state.loading || state.savingSampleNote || !row;
  });
  $('#preference-hint').textContent = choice
    ? `已选择「${choice === 'tie' ? '两者持平' : `${choice.toUpperCase()} 更好`}」，可改判；再次选择会更新这条样本的结论。`
    : '选择后保存并跳到下一条未审阅样本；可返回改判。';
}

function renderSample() {
  const rows = state.review?.rows || [];
  const row = rows[state.current];
  if (!row) return;
  const index = state.current;
  $('#sample-select').value = row.case_id;
  $('#sample-position').textContent = `${index + 1} / ${rows.length}`;
  $('#sample-input').textContent = display(row.input);
  $('#sample-tags').textContent = row.tags?.length ? `标签：${row.tags.join('、')}` : `样本 ${row.case_id}`;
  $('#sample-expected-wrap').hidden = row.expected == null || row.expected === '';
  $('#sample-expected').textContent = display(row.expected);
  $('#answer-a').textContent = row.a?.response || (row.a?.error ? '（生成失败）' : '（没有回答内容）');
  $('#answer-b').textContent = row.b?.response || (row.b?.error ? '（生成失败）' : '（没有回答内容）');
  $('#score-a').textContent = scoreLabel(row.a);
  $('#score-b').textContent = scoreLabel(row.b);
  $('#model-a').textContent = state.review.variant_a?.model || '';
  $('#model-b').textContent = state.review.variant_b?.model || '';
  renderChecks($('#checks-a'), row.a);
  renderChecks($('#checks-b'), row.b);
  const reviewed = state.review.summary?.reviewed || 0;
  const total = state.review.summary?.total || rows.length;
  $('#completion-note').textContent = reviewed === total ? '全部样本已审阅' : `${total - reviewed} 条尚未审阅`;
  $('#save-status').textContent = state.busy ? '正在保存偏好…' : row.preference ? `已保存：${row.preference.choice === 'tie' ? '持平' : `${row.preference.choice.toUpperCase()} 更好`}` : '尚未选择偏好';
  const savedNote = state.sampleNotes.get(row.case_id);
  const noteDraftKey = sampleNoteDraftKey(state.evaluationId, row.case_id);
  const noteText = state.sampleNoteDrafts.has(noteDraftKey) ? state.sampleNoteDrafts.get(noteDraftKey) : savedNote?.note || '';
  $('#sample-review-note').value = noteText;
  const isDraft = state.sampleNoteDrafts.has(noteDraftKey) && noteText !== (savedNote?.note || '');
  $('#sample-review-note-status').textContent = isDraft ? '有尚未保存的修改。'
    : savedNote?.updated_at ? `上次保存：${new Date(savedNote.updated_at).toLocaleString('zh-CN')}` : '尚无审阅备注。';
  updateControls();
  renderSummary();
  const nextUrl = new URL(location.href);
  nextUrl.search = new URLSearchParams({ evaluation: state.evaluationId,
    variant_a: state.review.variant_a.name, variant_b: state.review.variant_b.name, case: row.case_id });
  history.replaceState(null, '', nextUrl);
}

function renderReview(data, selectedCase = '') {
  state.review = data;
  const rows = data.rows || [];
  $('#name-a').textContent = data.variant_a?.name || '版本 A';
  $('#name-b').textContent = data.variant_b?.name || '版本 B';
  $('#sample-select').innerHTML = rows.map((row, index) => {
    const preference = row.preference?.choice;
    const marker = preference ? ` · ${preference === 'tie' ? '持平' : preference.toUpperCase()}` : ' · 待审';
    return `<option value="${escapeHTML(row.case_id)}">${index + 1}. ${escapeHTML(row.case_id)}${marker}</option>`;
  }).join('');
  $('#review-workspace').hidden = rows.length === 0;
  if (!rows.length) {
    showError(new Error('此实验没有可供审阅的样本。'));
    renderSummary();
    return;
  }
  const requestedIndex = rows.findIndex((row) => row.case_id === selectedCase);
  const nextUnreviewed = rows.findIndex((row) => !row.preference);
  state.current = requestedIndex >= 0 ? requestedIndex : nextUnreviewed < 0 ? 0 : nextUnreviewed;
  renderSample();
}

async function loadReview() {
  const evaluationId = $('#review-evaluation').value;
  const a = $('#variant-a').value;
  const b = $('#variant-b').value;
  if (!evaluationId || !a || !b) {
    showError(new Error('请选择实验和 A、B 两个提示词版本。'));
    return;
  }
  if (a === b) {
    showError(new Error('A、B 需要选择两个不同的提示词版本。'));
    return;
  }
  clearError();
  state.loading = true;
  updateControls();
  try {
    const params = new URLSearchParams({ variant_a: a, variant_b: b });
    const [data, noteData] = await Promise.all([
      api(`/api/side-by-side-review/${encodeURIComponent(evaluationId)}?${params}`),
      api(`/api/review-notes/evaluations/${encodeURIComponent(evaluationId)}`),
    ]);
    state.sampleNotes = new Map((noteData.items || []).filter((item) => item.note).map((item) => [item.case_id, item]));
    const currentQuery = new URLSearchParams(location.search);
    const selectedCase = (currentQuery.get('evaluation') || currentQuery.get('evaluation_id')) === evaluationId
      && (currentQuery.get('variant_a') || currentQuery.get('a')) === a
      && (currentQuery.get('variant_b') || currentQuery.get('b')) === b ? currentQuery.get('case') || '' : '';
    const link = new URL('/', location.origin);
    link.searchParams.set('evaluation', evaluationId);
    link.searchParams.set('variant_a', a);
    link.searchParams.set('variant_b', b);
    $('#return-evaluation').href = link.pathname + link.search;
    renderReview(data, selectedCase);
  } catch (error) {
    showError(error);
  } finally {
    state.loading = false;
    updateControls();
  }
}

function moveTo(index) {
  if (state.busy || state.loading || state.savingSampleNote) return;
  const rows = state.review?.rows || [];
  if (index < 0 || index >= rows.length) return;
  state.current = index;
  renderSample();
}

async function saveChoice(choice) {
  if (state.busy || state.loading || state.savingSampleNote || !state.review) return;
  const rows = state.review.rows;
  const row = rows[state.current];
  if (!row) return;
  state.busy = true;
  clearError();
  updateControls();
  renderSample();
  try {
    const data = await api('/api/side-by-side-review/preferences', {
      method: 'POST', body: JSON.stringify({
        evaluation_id: state.evaluationId,
        variant_a: state.review.variant_a.name,
        variant_b: state.review.variant_b.name,
        case_id: row.case_id,
        choice,
      }),
    });
    state.review = data;
    const next = data.rows.findIndex((item, index) => index > state.current && !item.preference);
    const firstUnreviewed = data.rows.findIndex((item) => !item.preference);
    state.current = next >= 0 ? next : firstUnreviewed >= 0 ? firstUnreviewed : state.current;
    try {
      localStorage.setItem('prompt-arena-review-updated', JSON.stringify({
        evaluation_id: state.evaluationId, updated_at: Date.now(),
      }));
    } catch (_) { /* 浏览器禁用本地存储时，服务端仍已保存偏好。 */ }
    const options = $('#sample-select');
    options.innerHTML = data.rows.map((item, index) => {
      const selected = item.preference?.choice;
      return `<option value="${escapeHTML(item.case_id)}">${index + 1}. ${escapeHTML(item.case_id)}${selected ? ` · ${selected === 'tie' ? '持平' : selected.toUpperCase()}` : ' · 待审'}</option>`;
    }).join('');
    renderSample();
  } catch (error) {
    showError(error);
  } finally {
    state.busy = false;
    updateControls();
    if (state.review) renderSample();
  }
}

function updateSampleNoteControls(row = state.review?.rows?.[state.current]) {
  const textarea = $('#sample-review-note');
  const saveButton = $('#save-sample-review-note');
  const deleteButton = $('#delete-sample-review-note');
  if (!textarea || !saveButton || !deleteButton) return;
  const savedNote = row ? state.sampleNotes.get(row.case_id)?.note || '' : '';
  const hasSavedNote = Boolean(savedNote);
  textarea.disabled = state.busy || state.loading || state.savingSampleNote || !row;
  saveButton.disabled = state.busy || state.loading || state.savingSampleNote || !textarea.value.trim()
    || textarea.value.trim() === savedNote;
  deleteButton.disabled = state.busy || state.loading || state.savingSampleNote || !hasSavedNote;
}

function notifyReviewNotesUpdated(evaluationId) {
  try {
    localStorage.setItem('prompt-arena-review-updated', JSON.stringify({ evaluation_id: evaluationId, updated_at: Date.now() }));
  } catch (_) { /* 浏览器禁用本地存储时，备注仍会保存在服务端。 */ }
}

async function saveSampleReviewNote() {
  const row = state.review?.rows?.[state.current];
  if (!row || state.savingSampleNote || state.loading || state.busy) return;
  const note = $('#sample-review-note').value.trim();
  const status = $('#sample-review-note-status');
  if (!note) {
    status.textContent = '请填写备注；如需清除已有备注，请选择删除备注。';
    return;
  }
  state.savingSampleNote = true;
  updateControls();
  status.textContent = '正在保存审阅备注…';
  clearError();
  try {
    const saved = await api(`/api/review-notes/evaluations/${encodeURIComponent(state.evaluationId)}/cases/${encodeURIComponent(row.case_id)}`, {
      method: 'PUT', body: JSON.stringify({ note }),
    });
    state.sampleNotes.set(row.case_id, saved);
    state.sampleNoteDrafts.delete(sampleNoteDraftKey(state.evaluationId, row.case_id));
    $('#sample-review-note').value = saved.note;
    status.textContent = `已保存：${new Date(saved.updated_at).toLocaleString('zh-CN')}`;
    notifyReviewNotesUpdated(state.evaluationId);
  } catch (error) {
    status.textContent = `保存失败：${error.message}`;
  } finally {
    state.savingSampleNote = false;
    updateControls();
  }
}

async function deleteSampleReviewNote() {
  const row = state.review?.rows?.[state.current];
  if (!row || state.savingSampleNote || state.loading || state.busy || !state.sampleNotes.get(row.case_id)?.note) return;
  const status = $('#sample-review-note-status');
  state.savingSampleNote = true;
  updateControls();
  status.textContent = '正在删除审阅备注…';
  clearError();
  try {
    await api(`/api/review-notes/evaluations/${encodeURIComponent(state.evaluationId)}/cases/${encodeURIComponent(row.case_id)}`, { method: 'DELETE' });
    state.sampleNotes.delete(row.case_id);
    state.sampleNoteDrafts.delete(sampleNoteDraftKey(state.evaluationId, row.case_id));
    $('#sample-review-note').value = '';
    status.textContent = '审阅备注已删除。';
    notifyReviewNotesUpdated(state.evaluationId);
  } catch (error) {
    status.textContent = `删除失败：${error.message}`;
  } finally {
    state.savingSampleNote = false;
    updateControls();
  }
}

async function init() {
  const evaluationSelect = $('#review-evaluation');
  try {
    const evaluations = await api('/api/evaluations');
    evaluationSelect.innerHTML = `<option value="">选择已保存的实验</option>${evaluations.map((item) => {
      const date = item.created_at ? new Date(item.created_at).toLocaleString('zh-CN') : '已保存实验';
      return `<option value="${escapeHTML(item.id)}">${escapeHTML(date)} · ${item.case_count} 条样本</option>`;
    }).join('')}`;
    $('#review-empty').hidden = evaluations.length > 0;
    if (!evaluations.length) evaluationSelect.innerHTML = '<option value="">暂无已保存的实验</option>';
  } catch (error) {
    evaluationSelect.innerHTML = '<option value="">无法读取实验</option>';
    showError(error);
    return;
  }
  const requestedId = query.get('evaluation') || query.get('evaluation_id') || '';
  const requestedA = query.get('variant_a') || query.get('a') || '';
  const requestedB = query.get('variant_b') || query.get('b') || '';
  if (requestedId && [...evaluationSelect.options].some((option) => option.value === requestedId)) {
    evaluationSelect.value = requestedId;
    await selectEvaluation(requestedId, requestedA, requestedB);
  }
  evaluationSelect.addEventListener('change', () => selectEvaluation(evaluationSelect.value));
  $('#load-review').addEventListener('click', loadReview);
  document.querySelectorAll('[data-choice]').forEach((button) => button.addEventListener('click', () => saveChoice(button.dataset.choice)));
  $('#save-sample-review-note').addEventListener('click', saveSampleReviewNote);
  $('#delete-sample-review-note').addEventListener('click', deleteSampleReviewNote);
  $('#sample-review-note').addEventListener('input', (event) => {
    const row = state.review?.rows?.[state.current];
    if (!row) return;
    state.sampleNoteDrafts.set(sampleNoteDraftKey(state.evaluationId, row.case_id), event.target.value);
    const savedNote = state.sampleNotes.get(row.case_id)?.note || '';
    const currentNote = event.target.value.trim();
    $('#sample-review-note-status').textContent = !currentNote && savedNote ? '如需清除已有备注，请选择删除备注。'
      : currentNote === savedNote ? '与已保存的审阅备注一致。'
        : currentNote ? '有尚未保存的修改。' : '尚无审阅备注。';
    updateSampleNoteControls(row);
  });
  $('#previous-sample').addEventListener('click', () => moveTo(state.current - 1));
  $('#next-sample').addEventListener('click', () => moveTo(state.current + 1));
  $('#sample-select').addEventListener('change', (event) => {
    const index = state.review?.rows.findIndex((row) => row.case_id === event.target.value) ?? -1;
    moveTo(index);
  });
  const variantsChanged = () => {
    clearReview();
    clearError();
    if ($('#variant-a').value && $('#variant-a').value === $('#variant-b').value) {
      showError(new Error('A、B 需要选择两个不同的提示词版本。'));
    }
    updateControls();
  };
  $('#variant-a').addEventListener('change', variantsChanged);
  $('#variant-b').addEventListener('change', variantsChanged);
}

init();
