const $ = (selector, root = document) => root.querySelector(selector);
const queueState = { items: [], selectedKey: '', saving: false };

function escapeHTML(value) {
  return String(value ?? '').replace(/[&<>"']/g, (character) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  })[character]);
}

function formatValue(value) {
  if (value == null || value === '') return '（无）';
  return typeof value === 'string' ? value : JSON.stringify(value, null, 2);
}

function itemKey(item) {
  return encodeURIComponent(JSON.stringify([item.evaluation_id, item.case_id]));
}

function itemVariants(item) {
  const answers = Array.isArray(item.answers) ? item.answers : Array.isArray(item.variants) ? item.variants : [];
  const variants = answers.map((variant, index) => {
    const row = variant.row || variant;
    return {
      name: variant.name || variant.variant_name || row.name || row.variant_name || `版本 ${index + 1}`,
      model: variant.model || row.model || '',
      row,
      score: variant.score ?? row.score,
    };
  });
  if (!Array.isArray(item.variant_names) || !item.variant_names.length) return variants;
  return item.variant_names.map((name) => variants.find((variant) => variant.name === name)).filter(Boolean);
}

function rowScore(variant) {
  if (typeof variant.score === 'number') return variant.score > 1 ? `${variant.score.toFixed(0)}%` : `${(variant.score * 100).toFixed(0)}%`;
  const checks = Array.isArray(variant.row.checks) ? variant.row.checks.filter((check) => typeof check?.passed === 'boolean') : [];
  if (checks.length) return `${checks.filter((check) => check.passed).length}/${checks.length} 项通过`;
  if (typeof variant.row.passed === 'boolean') return variant.row.passed ? '通过' : '未通过';
  return '未评分';
}

function evaluationLabel(item) {
  const evaluation = item.evaluation || {};
  const id = item.evaluation_id || evaluation.id || '未知评测';
  const createdAt = evaluation.created_at ? new Date(evaluation.created_at).toLocaleString('zh-CN') : '';
  return createdAt ? `${id} · ${createdAt}` : id;
}

function caseInput(item) {
  if (item.input != null) return item.input;
  if (item.case?.input != null) return item.case.input;
  return itemVariants(item)[0]?.row.input;
}

function caseExpected(item) {
  if (item.expected != null) return item.expected;
  if (item.case?.expected != null) return item.case.expected;
  return itemVariants(item)[0]?.row.expected;
}

function textPreview(value) {
  const text = value == null ? '' : typeof value === 'string' ? value : JSON.stringify(value);
  return text.replace(/\s+/g, ' ').slice(0, 100);
}

function visibleItems() {
  const filter = $('#rq-filter').value;
  return queueState.items.filter((item) => filter === 'all' || item.status === filter);
}

function renderList() {
  const visible = visibleItems();
  const filter = $('#rq-filter').value;
  $('#rq-list-heading').textContent = filter === 'done' ? '已完成记录' : filter === 'all' ? '全部记录' : '待处理样本';
  $('#rq-visible-count').textContent = `${visible.length} 条`;
  if (!visible.length) {
    $('#rq-list').innerHTML = `<div class="rq-no-items"><strong>${filter === 'done' ? '还没有已完成记录' : '当前没有待复核样本'}</strong><p>${filter === 'done' ? '完成复核后，结论会保留在这里。' : '可在实验结果中将有争议的样本加入队列。'}</p></div>`;
    return;
  }
  $('#rq-list').innerHTML = visible.map((item) => {
    const done = item.status === 'done';
    const unavailable = item.available === false;
    const winner = item.winner === 'tie' ? '人工结论：平局' : item.winner ? `人工结论：${item.winner} 胜出` : '';
    const key = itemKey(item);
    return `<button class="rq-item" type="button" data-key="${escapeHTML(key)}" aria-current="${key === queueState.selectedKey}">
      <span class="rq-item-top"><strong>${escapeHTML(item.case_id || '未知样本')}</strong><span class="rq-status" data-status="${unavailable ? 'unavailable' : done ? 'done' : 'pending'}">${unavailable ? '无法查看' : done ? '已完成' : '待处理'}</span></span>
      <small>${escapeHTML(evaluationLabel(item))}</small>
      <span class="rq-item-preview">${escapeHTML(textPreview(caseInput(item)))}</span>
      ${winner ? `<span class="rq-item-winner">${escapeHTML(winner)}</span>` : item.note ? `<span class="rq-item-note">备注：${escapeHTML(textPreview(item.note))}</span>` : ''}
    </button>`;
  }).join('');
}

function renderChecks(checks) {
  if (!Array.isArray(checks) || !checks.length) return '';
  return `<div class="rq-checks">${checks.map((check) => {
    const label = `${check.type || check.criterion || '评分'}：${check.detail || (check.passed === true ? '通过' : check.passed === false ? '未通过' : '未评分')}`;
    return `<span class="rq-check" data-passed="${check.passed === true}">${escapeHTML(label)}</span>`;
  }).join('')}</div>`;
}

function renderVariant(variant, index) {
  const name = variant.name || `版本 ${index + 1}`;
  const response = variant.row.error ? '调用失败，未生成回答。' : variant.row.response || '（空回答）';
  return `<article class="rq-answer-card">
    <header class="rq-answer-head"><div><strong>${escapeHTML(name)}</strong><span>${escapeHTML(variant.model || '未标注模型')}</span></div><b>${escapeHTML(rowScore(variant))}</b></header>
    ${variant.row.error ? `<p class="rq-error">${escapeHTML(variant.row.error)}</p>` : ''}
    <div class="rq-answer-body">${escapeHTML(response)}</div>
    ${renderChecks(variant.row.checks)}
  </article>`;
}

function renderDetail() {
  const selected = visibleItems().find((item) => itemKey(item) === queueState.selectedKey);
  if (!selected) {
    $('#rq-detail').innerHTML = '<section class="panel rq-empty"><p>选择一条样本，查看原输入、候选回答和评分。</p></section>';
    return;
  }
  const variants = itemVariants(selected);
  const done = selected.status === 'done';
  const unavailable = selected.available === false || variants.length < 2;
  const experimentHref = `/#evaluation=${encodeURIComponent(selected.evaluation_id)}&case_id=${encodeURIComponent(selected.case_id)}`;
  const winnerLabel = selected.winner === 'tie' ? '平局' : selected.winner || '';
  const controls = done
    ? `<section class="panel rq-decision rq-decision-done"><p class="eyebrow">最终人工结论</p><h3>${escapeHTML(winnerLabel ? (winnerLabel === '平局' ? '两项回答持平' : `${winnerLabel} 胜出`) : '已完成')}</h3><p>此样本已从待处理队列移出。</p></section>`
    : unavailable
      ? `<section class="panel rq-decision rq-decision-unavailable"><p class="eyebrow">暂时无法复核</p><p>${escapeHTML(selected.error || '这条记录没有足够的候选回答，无法提交最终结论。')}</p></section>`
      : `<section class="panel rq-decision"><div><p class="eyebrow">最终选择</p><h3>哪项回答更符合预期？</h3></div>
      <label class="rq-note-label" for="rq-note">复核备注 <span>可选</span></label>
      <textarea id="rq-note" maxlength="4000" placeholder="补充判断依据或需要跟进的问题">${escapeHTML(selected.note || '')}</textarea>
      <div class="rq-decision-buttons" role="group" aria-label="选择最终结论">
        ${variants.map((variant) => `<button class="primary-button rq-winner-button" data-winner="${escapeHTML(variant.name)}" type="button" ${queueState.saving ? 'disabled' : ''}>${escapeHTML(variant.name)} 胜出</button>`).join('')}
        <button class="secondary-button rq-winner-button" data-winner="tie" type="button" ${queueState.saving ? 'disabled' : ''}>标记平局</button>
      </div>
    </section>`;
  $('#rq-detail').innerHTML = `<section class="panel rq-sample">
    <header class="rq-sample-heading"><div><p class="eyebrow">${escapeHTML(selected.case_id || '样本详情')}</p><h2>${escapeHTML(selected.evaluation?.name || selected.evaluation_id || '评测')}</h2><span>${escapeHTML(evaluationLabel(selected))}</span></div><a class="secondary-button" href="${escapeHTML(experimentHref)}">查看原实验结果</a></header>
    <div class="rq-context-grid"><section class="rq-context-block"><h3>原始输入</h3><pre>${escapeHTML(formatValue(caseInput(selected)))}</pre></section><section class="rq-context-block"><h3>参考答案</h3><pre>${escapeHTML(formatValue(caseExpected(selected)))}</pre></section></div>
    <div class="rq-variants-heading"><h3>候选回答与已有评分</h3><span>${variants.length} 个候选版本</span></div>
    ${variants.length ? `<div class="rq-answer-grid">${variants.map((variant, index) => renderVariant(variant, index)).join('')}</div>` : `<p class="rq-no-answers">${escapeHTML(selected.error || '原评测中没有可显示的候选回答。')}</p>`}
    ${selected.note && done ? `<div class="rq-saved-note"><strong>复核备注</strong><p>${escapeHTML(selected.note)}</p></div>` : ''}
  </section>${controls}`;
}

function render() {
  const pending = queueState.items.filter((item) => item.status === 'pending').length;
  const done = queueState.items.filter((item) => item.status === 'done').length;
  $('#rq-pending-count').textContent = pending;
  $('#rq-done-count').textContent = done;
  renderList();
  renderDetail();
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
  $('#rq-message').textContent = message;
  $('#rq-message').dataset.tone = tone;
}

async function loadQueue(message = '') {
  setMessage('正在读取复核队列…');
  try {
    const data = await api('/api/review-queue');
    queueState.items = Array.isArray(data) ? data : data.items || [];
    if (!visibleItems().some((item) => itemKey(item) === queueState.selectedKey)) {
      queueState.selectedKey = itemKey(visibleItems()[0] || {});
      if (!visibleItems().length) queueState.selectedKey = '';
    }
    render();
    setMessage(message || `队列已更新，共 ${queueState.items.length} 条记录。`);
  } catch (error) {
    setMessage(`无法载入复核队列：${error.message}`, 'error');
    $('#rq-list').innerHTML = '<p class="subtle">载入失败，请检查服务后重试。</p>';
  }
}

async function saveDecision(winner) {
  const item = visibleItems().find((entry) => itemKey(entry) === queueState.selectedKey);
  if (!item || queueState.saving) return;
  const note = $('#rq-note')?.value ?? item.note ?? '';
  queueState.saving = true;
  $('#rq-detail').querySelectorAll('[data-winner]').forEach((button) => { button.disabled = true; });
  setMessage('正在保存人工结论…');
  try {
    const path = `/api/review-queue/evaluations/${encodeURIComponent(item.evaluation_id)}/cases/${encodeURIComponent(item.case_id)}`;
    await api(path, { method: 'PUT', body: JSON.stringify({ winner, note }) });
    queueState.saving = false;
    $('#rq-filter').value = 'pending';
    await loadQueue(`${item.case_id} 的人工结论已保存，并已从待处理队列移出。`);
  } catch (error) {
    queueState.saving = false;
    render();
    const noteField = $('#rq-note');
    if (noteField) noteField.value = note;
    setMessage(`保存人工结论失败：${error.message}`, 'error');
  }
}

$('#rq-filter').addEventListener('change', () => {
  const visible = visibleItems();
  if (!visible.some((item) => itemKey(item) === queueState.selectedKey)) queueState.selectedKey = itemKey(visible[0] || {});
  if (!visible.length) queueState.selectedKey = '';
  render();
});

$('#rq-refresh').addEventListener('click', () => loadQueue('复核队列已刷新。'));

$('#rq-list').addEventListener('click', (event) => {
  const button = event.target.closest('[data-key]');
  if (!button) return;
  queueState.selectedKey = button.dataset.key;
  render();
});

$('#rq-detail').addEventListener('click', (event) => {
  const button = event.target.closest('[data-winner]');
  if (button) saveDecision(button.dataset.winner);
});

loadQueue();
