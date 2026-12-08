const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
const reviewState = { session: null, evaluations: [] };
const currentSessionKey = 'prompt-arena-blind-review-session-v1';

function escapeHTML(value) {
  return String(value ?? '').replace(/[&<>"']/g, (character) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[character]);
}

async function api(path, options = {}) {
  let response;
  try { response = await fetch(path, { headers: { 'Content-Type': 'application/json' }, ...options }); }
  catch (_) { throw new Error('无法连接评测服务，请检查网络后重试。'); }
  if (!response.ok) {
    let message = `请求失败（HTTP ${response.status}），请稍后重试。`;
    try { message = (await response.json()).error || message; } catch (_) { /* 保留 HTTP 状态码。 */ }
    throw new Error(message);
  }
  try { return await response.json(); }
  catch (_) { throw new Error('服务返回的数据无法解析，请稍后重试。'); }
}

function formatQuestion(question) {
  return typeof question === 'string' ? question : JSON.stringify(question ?? {}, null, 2);
}

function editorPairs() {
  return $$('[data-pair-editor]').map((card) => ({
    question: $('[data-field="question"]', card).value.trim(),
    answer_a: $('[data-field="answer_a"]', card).value.trim(),
    model_a: $('[data-field="model_a"]', card).value.trim(),
    answer_b: $('[data-field="answer_b"]', card).value.trim(),
    model_b: $('[data-field="model_b"]', card).value.trim(),
  }));
}

function renderPairEditors(pairs) {
  const host = $('#pair-list');
  host.innerHTML = pairs.map((pair, index) => `
    <article class="pair-editor" data-pair-editor>
      <div class="pair-editor-head"><strong>问题 ${index + 1}</strong><button class="text-button remove-pair" type="button" ${pairs.length === 1 ? 'disabled' : ''}>移除</button></div>
      <label class="question-field">问题<textarea data-field="question" rows="2" required>${escapeHTML(formatQuestion(pair.question || ''))}</textarea></label>
      <div class="pair-answer-fields">
        <div><label>答案甲对应的模型<input class="pair-model" data-field="model_a" value="${escapeHTML(pair.model_a || '')}" required></label><label>答案甲<textarea data-field="answer_a" rows="5" required>${escapeHTML(pair.answer_a || '')}</textarea></label></div>
        <div><label>答案乙对应的模型<input class="pair-model" data-field="model_b" value="${escapeHTML(pair.model_b || '')}" required></label><label>答案乙<textarea data-field="answer_b" rows="5" required>${escapeHTML(pair.answer_b || '')}</textarea></label></div>
      </div>
    </article>`).join('');
  $$('.remove-pair', host).forEach((button) => button.addEventListener('click', () => {
    const next = editorPairs();
    next.splice($$('.remove-pair', host).indexOf(button), 1);
    renderPairEditors(next);
  }));
}

function parseImportedPairs(value) {
  let parsed;
  try { parsed = JSON.parse(value); }
  catch (_) { throw new Error('JSON 格式有误，请检查引号、逗号和括号。'); }
  const pairs = Array.isArray(parsed) ? parsed : parsed?.pairs;
  if (!Array.isArray(pairs)) throw new Error('JSON 须为答案对数组，或包含 pairs 数组的对象。');
  if (pairs.some((pair) => !pair || typeof pair !== 'object' || Array.isArray(pair))) {
    throw new Error('每组答案对必须是包含问题、答案和模型名称的 JSON 对象。');
  }
  const normalized = pairs.map((pair) => ({
    question: formatQuestion(pair.question ?? pair.input ?? ''), answer_a: pair.answer_a ?? '', model_a: pair.model_a ?? '',
    answer_b: pair.answer_b ?? '', model_b: pair.model_b ?? '',
  }));
  if (!normalized.length) throw new Error('JSON 中至少需要一组答案对。');
  if (!Array.isArray(parsed) && parsed.title) $('#review-title').value = parsed.title;
  renderPairEditors(normalized);
}

function renderEvaluations() {
  const select = $('#review-evaluation');
  if (!reviewState.evaluations.length) {
    select.innerHTML = '<option value="">暂无已保存评测结果</option>';
    $('#create-from-evaluation').disabled = true;
    return;
  }
  select.innerHTML = `<option value="">选择已有评测结果…</option>${reviewState.evaluations.map((item) => {
    const date = item.created_at ? new Date(item.created_at).toLocaleString('zh-CN') : '已保存';
    return `<option value="${escapeHTML(item.id)}">${escapeHTML(date)} · ${Number(item.case_count || 0)} 题</option>`;
  }).join('')}`;
}

async function refreshSessions() {
  const sessions = await api('/api/blind-review/sessions');
  const host = $('#review-sessions');
  if (!sessions.length) {
    host.innerHTML = '<p class="subtle">还没有盲评会话。导入答案对或从评测结果创建后，会自动保存在这里。</p>';
    return;
  }
  host.innerHTML = sessions.map((session) => `
    <article class="review-session-card"><strong>${escapeHTML(session.title || '盲评会话')}</strong>
      <span>${session.progress.voted} / ${session.progress.total} 题已投票${session.revealed ? ' · 已揭晓，未投题不计入统计' : ' · 可继续评审'}</span>
      <button class="text-button resume-review" type="button" data-session-id="${escapeHTML(session.id)}">${session.revealed ? '查看结果' : '继续评审'}</button></article>`).join('');
  $$('.resume-review', host).forEach((button) => button.addEventListener('click', () => openSession(button.dataset.sessionId)));
}

function renderReviewSession(session) {
  reviewState.session = session;
  $('#blind-review').hidden = Boolean(session.revealed);
  $('#review-results').hidden = !session.revealed;
  $('#review-create').hidden = !session.revealed;
  if (!session.revealed) {
    $('#pair-json').value = '';
    renderPairEditors([{ question: '', answer_a: '', model_a: '', answer_b: '', model_b: '' }]);
  }
  $('#session-title').textContent = session.title;
  $('[data-progress]').textContent = `${session.progress.voted} / ${session.progress.total}`;
  const remaining = session.progress.total - session.progress.voted;
  $('#review-status').textContent = remaining === 0
    ? '全部题目已投票，判断已自动保存。揭晓后可查看模型归属与统计。'
    : `投票会自动保存，可刷新后继续；也可现在揭晓，剩余 ${remaining} 题将标为未评审并排除在统计外。`;
  $('#reveal-review').textContent = remaining === 0 ? '揭晓模型并查看结果' : '主动揭晓模型（未投题不计入统计）';
  $('#reveal-review').disabled = false;
  $('#review-questions').innerHTML = session.questions.map((question) => `
    <article class="panel review-question" data-question-id="${escapeHTML(question.id)}" data-current-vote="${escapeHTML(question.vote || '')}">
      <h3><span class="review-question-number">${String(question.number).padStart(2, '0')}</span>${escapeHTML(formatQuestion(question.question))}</h3>
      <p class="review-question-status">${question.vote ? `已保存判断：${{ left: '左侧更好', right: '右侧更好', tie: '两者相当', both_bad: '都不好' }[question.vote]}` : '待评审'}</p>
      <div class="review-answer-grid">
        <div class="review-answer"><h4>左侧答案</h4><pre>${escapeHTML(question.left.answer)}</pre></div>
        <div class="review-answer"><h4>右侧答案</h4><pre>${escapeHTML(question.right.answer)}</pre></div>
      </div>
      <div class="review-vote-actions" role="group" aria-label="第 ${question.number} 题的选择">
        <button type="button" data-vote="left" aria-pressed="${question.vote === 'left'}" class="${question.vote === 'left' ? 'selected' : ''}">左侧更好</button>
        <button type="button" data-vote="tie" aria-pressed="${question.vote === 'tie'}" class="${question.vote === 'tie' ? 'selected' : ''}">两者相当</button>
        <button type="button" data-vote="right" aria-pressed="${question.vote === 'right'}" class="${question.vote === 'right' ? 'selected' : ''}">右侧更好</button>
        <button type="button" data-vote="both_bad" aria-pressed="${question.vote === 'both_bad'}" class="${question.vote === 'both_bad' ? 'selected' : ''}">都不好</button>
      </div>
      <textarea class="review-comment" data-comment maxlength="2000" placeholder="评语（可选；修改后点击下方按钮保存）">${escapeHTML(question.comment || '')}</textarea>
      <div class="review-comment-actions"><button type="button" class="text-button" data-save-comment ${question.vote ? '' : 'disabled'}>保存判断与评语</button></div>
    </article>`).join('');
  if (session.revealed) renderReviewResults(session);
}

function renderReviewResults(session) {
  $('#review-result-rows').innerHTML = session.results.map((row) => `<tr><td><strong>${escapeHTML(row.model)}</strong></td><td>${row.wins}</td><td>${row.ties}</td><td>${row.both_bad || 0}</td><td>${row.losses}</td><td>${row.votes || 0}</td><td>${(row.win_rate * 100).toFixed(1)}%</td></tr>`).join('');
  $('#review-recap').innerHTML = session.questions.map((question) => {
    const choice = { left: '左侧更好', right: '右侧更好', tie: '两者相当', both_bad: '都不好' }[question.vote] || '未评审';
    const leftName = question.left_model;
    const rightName = question.right_model;
    const reviewStatus = question.vote ? '已评审' : '未评审，不计入统计';
    const revealStatus = question.revealed ? '已揭晓' : '尚未揭晓';
    return `<article class="review-recap-card"><h4>第 ${question.number} 题 · <span class="review-result-choice">${choice}</span> · ${reviewStatus} · ${revealStatus}</h4>
      <div>${escapeHTML(formatQuestion(question.question))}</div>
      <div class="review-answer-grid">
        <div class="review-answer"><h4>${escapeHTML(leftName)} · 左侧</h4><pre>${escapeHTML(question.left.answer)}</pre></div>
        <div class="review-answer"><h4>${escapeHTML(rightName)} · 右侧</h4><pre>${escapeHTML(question.right.answer)}</pre></div>
      </div>${question.comment ? `<p><strong>评语：</strong>${escapeHTML(question.comment)}</p>` : ''}</article>`;
  }).join('');
  $('#review-export-csv').href = `/api/blind-review/sessions/${encodeURIComponent(session.id)}/export.csv`;
  $('#review-export-html').href = `/api/blind-review/sessions/${encodeURIComponent(session.id)}/report.html`;
}

async function openSession(sessionId, updateUrl = true) {
  const session = await api(`/api/blind-review/sessions/${encodeURIComponent(sessionId)}`);
  localStorage.setItem(currentSessionKey, sessionId);
  if (updateUrl) history.replaceState({}, '', `${location.pathname}?session=${encodeURIComponent(sessionId)}`);
  renderReviewSession(session);
  if (!session.revealed) $('#blind-review').scrollIntoView({ behavior: 'smooth', block: 'start' });
  else $('#review-results').scrollIntoView({ behavior: 'smooth', block: 'start' });
  await refreshSessions();
}

async function createFromEvaluation(evaluationId) {
  if (!evaluationId) throw new Error('请先选择一份已保存的评测结果。');
  const session = await api('/api/blind-review/sessions/from-evaluation', {
    method: 'POST', body: JSON.stringify({ evaluation_id: evaluationId }),
  });
  await openSession(session.id);
}

$('#add-pair').addEventListener('click', () => renderPairEditors([...editorPairs(), { question: '', answer_a: '', model_a: '', answer_b: '', model_b: '' }]));
$('#load-review-example').addEventListener('click', async () => {
  try {
    const pairs = await api('/api/blind-review/example');
    $('#review-title').value = '中文答案盲评示例';
    renderPairEditors(pairs);
    $('#pair-json').value = JSON.stringify(pairs, null, 2);
  } catch (error) { $('#create-error').textContent = error.message; $('#create-error').hidden = false; }
});
$('#import-json').addEventListener('click', () => {
  try { parseImportedPairs($('#pair-json').value); $('#create-error').hidden = true; }
  catch (error) { $('#create-error').textContent = error.message; $('#create-error').hidden = false; }
});
$('#pair-import').addEventListener('change', async (event) => {
  const file = event.target.files?.[0];
  if (!file) return;
  try { $('#pair-json').value = await file.text(); parseImportedPairs($('#pair-json').value); $('#create-error').hidden = true; }
  catch (error) { $('#create-error').textContent = error.message; $('#create-error').hidden = false; }
  event.target.value = '';
});
$('#create-from-evaluation').addEventListener('click', async () => {
  $('#create-error').hidden = true;
  try { await createFromEvaluation($('#review-evaluation').value); }
  catch (error) { $('#create-error').textContent = error.message; $('#create-error').hidden = false; }
});
$('#create-review').addEventListener('click', async () => {
  $('#create-error').hidden = true;
  try {
    const pairs = editorPairs();
    if (pairs.some((pair) => !pair.question || !pair.answer_a || !pair.model_a || !pair.answer_b || !pair.model_b)) {
      throw new Error('请补齐每题的问题、两份答案和对应模型名称。');
    }
    const session = await api('/api/blind-review/sessions', {
      method: 'POST', body: JSON.stringify({ title: $('#review-title').value.trim() || '新建盲评', pairs }),
    });
    $('#pair-json').value = '';
    await openSession(session.id);
  } catch (error) { $('#create-error').textContent = error.message; $('#create-error').hidden = false; }
});
$('#review-questions').addEventListener('click', async (event) => {
  const voteButton = event.target.closest('[data-vote]');
  const saveButton = event.target.closest('[data-save-comment]');
  if ((!voteButton && !saveButton) || !reviewState.session) return;
  const card = event.target.closest('[data-question-id]');
  const choice = voteButton?.dataset.vote || card.dataset.currentVote;
  if (!choice) return;
  const questionId = card.dataset.questionId;
  const comment = $('[data-comment]', card).value;
  $('#review-error').hidden = true;
  $$('button', card).forEach((item) => { item.disabled = true; });
  try {
    const session = await api(`/api/blind-review/sessions/${encodeURIComponent(reviewState.session.id)}/votes`, {
      method: 'POST', body: JSON.stringify({ question_id: questionId, choice, comment }),
    });
    renderReviewSession(session);
    await refreshSessions();
  } catch (error) {
    $('#review-error').textContent = error.message;
    $('#review-error').hidden = false;
    $$('.review-vote-actions button', card).forEach((item) => { item.disabled = false; });
    $('[data-save-comment]', card).disabled = !card.dataset.currentVote;
  }
});
$('#reveal-review').addEventListener('click', async () => {
  if (!reviewState.session) return;
  $('#review-error').hidden = true;
  try {
    const session = await api(`/api/blind-review/sessions/${encodeURIComponent(reviewState.session.id)}/reveal`, { method: 'POST', body: '{}' });
    renderReviewSession(session);
    await refreshSessions();
    $('#review-results').scrollIntoView({ behavior: 'smooth', block: 'start' });
  } catch (error) { $('#review-error').textContent = error.message; $('#review-error').hidden = false; }
});

async function loadPage() {
  renderPairEditors([{ question: '', answer_a: '', model_a: '', answer_b: '', model_b: '' }]);
  try {
    const [evaluations, sessions] = await Promise.all([api('/api/blind-review/evaluations'), api('/api/blind-review/sessions')]);
    reviewState.evaluations = evaluations;
    renderEvaluations();
    $('#review-sessions').innerHTML = sessions.length ? '<p class="subtle">正在加载会话…</p>' : '<p class="subtle">还没有盲评会话。导入答案对或从评测结果创建后，会自动保存在这里。</p>';
    await refreshSessions();
    const query = new URLSearchParams(location.search);
    const sessionId = query.get('session') || (query.has('evaluation_id') ? null : localStorage.getItem(currentSessionKey));
    if (sessionId) {
      try { await openSession(sessionId, !query.has('evaluation_id')); } catch (_) { localStorage.removeItem(currentSessionKey); }
    } else if (query.get('evaluation_id')) {
      $('#review-evaluation').value = query.get('evaluation_id');
      await createFromEvaluation(query.get('evaluation_id'));
    }
  } catch (error) {
    $('#review-sessions').innerHTML = `<p class="review-error">无法连接评测工作台：${escapeHTML(error.message)}</p>`;
  }
}

loadPage();
