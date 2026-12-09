const $ = (selector) => document.querySelector(selector);
const state = { models: [], experiment: null, selectedId: '', pollTimer: null, loadingId: '' };

function escapeHTML(value) {
  return String(value ?? '').replace(/[&<>"']/g, (character) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  })[character]);
}

function formatNumber(value, digits = 1) {
  if (value === null || value === undefined || value === '') return '—';
  const number = Number(value);
  return Number.isFinite(number) ? new Intl.NumberFormat('zh-CN', { maximumFractionDigits: digits }).format(number) : '—';
}

function apiErrorMessage(error) {
  return error instanceof Error ? error.message : String(error);
}

async function api(path, options = {}) {
  const headers = { ...(options.headers || {}) };
  if (options.body) headers['Content-Type'] = 'application/json';
  const response = await fetch(path, { ...options, headers });
  if (!response.ok) {
    let message = `${response.status} ${response.statusText}`;
    try {
      const body = await response.json();
      message = body.detail || body.error || message;
    } catch (_) { /* Keep the HTTP status if the response body isn't JSON. */ }
    throw new Error(message);
  }
  return response.json();
}

function showError(message = '') {
  const error = $('#load-error');
  error.textContent = message;
  error.hidden = !message;
}

function showFormError(message = '') {
  const error = $('#form-error');
  error.textContent = message;
  error.hidden = !message;
}

function statusLabel(status) {
  return ({
    queued: '排队中', running: '生成中', completed: '已完成', completed_with_errors: '部分调用失败',
    interrupted: '服务重启后中断', failed: '执行失败',
  })[status] || status || '状态未知';
}

function renderModelOptions(data) {
  const models = Array.isArray(data.models) && data.models.length
    ? data.models
    : data.model ? [{ id: data.model, provider: data.provider }] : [];
  state.models = models;
  const select = $('#model-select');
  if (!models.length) {
    select.innerHTML = '<option value="">没有可用模型配置</option>';
    select.disabled = true;
    return;
  }
  select.disabled = false;
  select.innerHTML = models.map((model) => `<option value="${escapeHTML(model.id || model.model)}">${escapeHTML(model.id || model.model)} · ${escapeHTML(model.provider || data.provider || '模型')}</option>`).join('');
}

function renderTemperatureRows(groups = [{ temperature: 0.2, repetitions: 2 }, { temperature: 0.8, repetitions: 2 }]) {
  const host = $('#temperature-rows');
  host.innerHTML = groups.map((group, index) => `<div class="temperature-row" data-temperature-row>
    <label><span>温度 ${index + 1}</span><input data-temperature type="number" min="0" max="2" step="0.1" value="${escapeHTML(group.temperature)}" required></label>
    <label><span>重复次数</span><input data-repetitions type="number" min="1" max="20" step="1" value="${escapeHTML(group.repetitions)}" required></label>
    <button class="remove-temperature" type="button" aria-label="移除温度 ${index + 1}" ${groups.length <= 2 ? 'disabled' : ''}>移除</button>
  </div>`).join('');
  host.querySelectorAll('.remove-temperature').forEach((button) => button.addEventListener('click', () => {
    const current = [...host.querySelectorAll('[data-temperature-row]')].map((row) => ({
      temperature: row.querySelector('[data-temperature]').value,
      repetitions: row.querySelector('[data-repetitions]').value,
    }));
    const index = [...host.querySelectorAll('.remove-temperature')].indexOf(button);
    current.splice(index, 1);
    renderTemperatureRows(current);
  }));
  $('#add-temperature').disabled = groups.length >= 3;
}

function collectGroups() {
  const rows = [...$('#temperature-rows').querySelectorAll('[data-temperature-row]')];
  if (rows.length < 2 || rows.length > 3) throw new Error('请设置 2–3 个温度值。');
  const groups = rows.map((row) => ({
    temperature: Number(row.querySelector('[data-temperature]').value),
    repetitions: Number(row.querySelector('[data-repetitions]').value),
  }));
  if (groups.some((group) => !Number.isFinite(group.temperature) || group.temperature < 0 || group.temperature > 2)) {
    throw new Error('温度需在 0 到 2 之间。');
  }
  if (groups.some((group) => !Number.isInteger(group.repetitions) || group.repetitions < 1 || group.repetitions > 20)) {
    throw new Error('每组重复次数需为 1 到 20 的整数。');
  }
  if (new Set(groups.map((group) => group.temperature)).size !== groups.length) throw new Error('每组温度值需要不同。');
  return groups;
}

function syncPageUrl(id) {
  const url = new URL(location.href);
  url.searchParams.set('id', id);
  history.replaceState({}, '', url);
}

function experimentLabel(experiment) {
  const created = experiment.created_at ? new Date(experiment.created_at).toLocaleString('zh-CN') : '已保存实验';
  const temperatures = Array.isArray(experiment.groups) ? experiment.groups.map((group) => group.temperature).join(' / ') : '';
  return `${created}${temperatures ? ` · ${temperatures}°` : ''}`;
}

async function loadSavedExperiments(selectedId = '') {
  const experiments = await api('/api/answer-variation/experiments');
  const select = $('#saved-experiments');
  const items = Array.isArray(experiments) ? experiments : experiments.experiments || [];
  if (selectedId && !items.some((item) => item.id === selectedId) && state.experiment?.id === selectedId) items.unshift(state.experiment);
  if (!items.length) {
    select.innerHTML = '<option value="">暂无已保存实验</option>';
    select.disabled = true;
    return;
  }
  select.disabled = false;
  select.innerHTML = `<option value="">选择已保存实验…</option>${items.map((item) => `<option value="${escapeHTML(item.id)}">${escapeHTML(experimentLabel(item))}</option>`).join('')}`;
  select.value = selectedId;
}

function statsMarkup(group, phrase) {
  const stats = group.statistics || {};
  const latency = stats.latency_ms || {};
  const length = stats.output_length || {};
  const hitCount = stats.phrase_hit_count ?? (group.answers || []).filter((answer) => answer.phrase_hit).length;
  const hitCountText = phrase ? `${escapeHTML(hitCount)} 条回答` : '未设置短语';
  const hitHint = phrase ? '仅统计实际包含短语的回答' : '填写短语后统计实际命中条数';
  return `<div class="group-stats">
    <div><span>耗时范围</span><strong>${formatNumber(latency.min)}–${formatNumber(latency.max)} 毫秒</strong><small>中位数 ${formatNumber(latency.median)} · 平均 ${formatNumber(latency.average)} 毫秒</small></div>
    <div><span>输出长度分布</span><strong>${formatNumber(length.min, 0)}–${formatNumber(length.max, 0)} 字符</strong><small>中位数 ${formatNumber(length.median, 0)} · 平均 ${formatNumber(length.average, 1)} 字符</small></div>
    <div><span>短语命中</span><strong>${hitCountText}</strong><small>${hitHint}</small></div>
  </div>`;
}

function answerMarkup(answer, index) {
  const status = answer.error ? 'error' : answer.status || 'completed';
  const statusText = answer.error ? '调用失败' : ({ queued: '等待调用', running: '生成中', completed: '已完成', error: '调用失败', interrupted: '服务重启后中断' })[status] || status;
  const response = typeof answer.response === 'string' ? `<pre>${escapeHTML(answer.response || '（空回答）')}</pre>` : '';
  const error = answer.error ? `<p class="answer-error">${escapeHTML(answer.error)}</p>` : '';
  const detail = answer.status === 'queued' || answer.status === 'running'
    ? '<p class="answer-pending">回答生成后会显示在这里。</p>'
    : `<div class="answer-meta"><span>${formatNumber(answer.latency_ms)} 毫秒</span><span>${formatNumber(answer.output_length, 0)} 字符</span>${answer.phrase_hit ? '<span class="phrase-hit">包含短语</span>' : ''}</div>`;
  return `<article class="answer-card ${status === 'error' ? 'answer-card-error' : ''}">
    <div class="answer-card-heading"><strong>第 ${index + 1} 次</strong><span class="answer-status answer-status-${escapeHTML(status)}">${escapeHTML(statusText)}</span></div>
    ${response}${error}${detail}
  </article>`;
}

function renderExperiment(experiment) {
  const isDifferentExperiment = state.experiment?.id !== experiment.id;
  state.selectedId = experiment.id;
  state.experiment = experiment;
  if (isDifferentExperiment) $('#phrase-input').value = experiment.phrase || '';
  $('#save-phrase').disabled = false;
  const isActive = ['queued', 'running'].includes(experiment.status);
  $('#result-title').textContent = `${experiment.model || '当前模型'} · ${experiment.groups?.length || 0} 组温度`;
  const status = $('#run-status');
  status.textContent = statusLabel(experiment.status);
  status.className = `run-status run-status-${experiment.status || 'unknown'}`;
  status.hidden = false;
  const answersDone = Number(experiment.completed_count || 0);
  const total = Number(experiment.total_count || (experiment.groups || []).reduce((sum, group) => sum + Number(group.repetitions || 0), 0));
  $('#experiment-meta').textContent = `${experiment.provider || '当前服务商'} · ${answersDone} / ${total} 条回答已完成${experiment.question ? ` · ${experiment.question}` : ''}`;
  $('#experiment-meta').hidden = false;
  $('#export-actions').hidden = false;
  $('#export-csv').href = `/api/answer-variation/experiments/${encodeURIComponent(experiment.id)}.csv`;
  $('#export-json').href = `/api/answer-variation/experiments/${encodeURIComponent(experiment.id)}.json`;
  $('#variation-notice').textContent = experiment.phrase
    ? `短语“${experiment.phrase}”在各组的命中条数以实际回答为准。`
    : '填写希望出现的短语后，可保存并查看各组实际命中条数。';
  const groups = Array.isArray(experiment.groups) ? experiment.groups : [];
  $('#group-results').innerHTML = groups.length ? groups.map((group) => {
    const answers = Array.isArray(group.answers) ? group.answers : [];
    const answerRows = Array.from({ length: Number(group.repetitions || answers.length) }, (_, index) => answers[index]
      ? answerMarkup(answers[index], index)
      : `<article class="answer-card answer-card-waiting"><div class="answer-card-heading"><strong>第 ${index + 1} 次</strong><span class="answer-status answer-status-queued">等待调用</span></div><p class="answer-pending">等待工作者开始本次生成。</p></article>`).join('');
    return `<section class="temperature-result">
      <div class="group-heading"><div><p class="eyebrow">温度 ${formatNumber(group.temperature, 2)}</p><h3>${answers.filter((answer) => answer.status === 'completed').length} / ${group.repetitions} 条回答</h3></div><span class="group-temperature">${formatNumber(group.temperature, 2)}°</span></div>
      ${statsMarkup(group, experiment.phrase)}<div class="answer-list">${answerRows}</div>
    </section>`;
  }).join('') : '<div class="result-empty">实验尚未返回温度分组。</div>';
  $('#saved-experiments').value = experiment.id;
  showError();
  if (isActive) schedulePoll(experiment.id);
  else clearTimeout(state.pollTimer);
}

async function fetchExperiment(id) {
  if (!id || state.loadingId === id) return;
  state.loadingId = id;
  try {
    const experiment = await api(`/api/answer-variation/experiments/${encodeURIComponent(id)}`);
    if (state.selectedId === id) renderExperiment(experiment);
  } catch (error) {
    showError(`无法读取实验：${apiErrorMessage(error)}`);
  } finally {
    state.loadingId = '';
  }
}

function schedulePoll(id) {
  clearTimeout(state.pollTimer);
  state.pollTimer = setTimeout(async () => {
    if (state.experiment?.id !== id) return;
    await fetchExperiment(id);
    if (state.experiment?.id === id && ['queued', 'running'].includes(state.experiment.status)) schedulePoll(id);
  }, 700);
}

async function openExperiment(id) {
  if (!id) return;
  state.selectedId = id;
  clearTimeout(state.pollTimer);
  syncPageUrl(id);
  await fetchExperiment(id);
  await loadSavedExperiments(id).catch(() => {});
}

async function startExperiment(event) {
  event.preventDefault();
  showFormError();
  try {
    const question = $('#question-input').value.trim();
    if (!question) throw new Error('请填写问题。');
    const model = $('#model-select').value;
    if (!model) throw new Error('当前没有可用模型配置。');
    const groups = collectGroups();
    $('#start-experiment').disabled = true;
    $('#start-experiment').textContent = '正在启动…';
    const experiment = await api('/api/answer-variation/experiments', {
      method: 'POST', body: JSON.stringify({ question, model, groups, phrase: $('#phrase-input').value.trim() }),
    });
    syncPageUrl(experiment.id);
    renderExperiment(experiment);
    await loadSavedExperiments(experiment.id);
  } catch (error) {
    showFormError(apiErrorMessage(error));
  } finally {
    $('#start-experiment').disabled = false;
    $('#start-experiment').textContent = '开始生成';
  }
}

async function savePhrase() {
  if (!state.experiment?.id) return;
  const phrase = $('#phrase-input').value.trim();
  $('#save-phrase').disabled = true;
  try {
    const experiment = await api(`/api/answer-variation/experiments/${encodeURIComponent(state.experiment.id)}/phrase`, {
      method: 'POST', body: JSON.stringify({ phrase }),
    });
    renderExperiment(experiment);
  } catch (error) {
    showError(`无法更新短语：${apiErrorMessage(error)}`);
  } finally {
    $('#save-phrase').disabled = false;
  }
}

async function initialize() {
  renderTemperatureRows();
  $('#add-temperature').addEventListener('click', () => {
    const rows = [...$('#temperature-rows').querySelectorAll('[data-temperature-row]')];
    if (rows.length >= 3) return;
    const groups = rows.map((row) => ({ temperature: row.querySelector('[data-temperature]').value, repetitions: row.querySelector('[data-repetitions]').value }));
    groups.push({ temperature: 1.2, repetitions: 2 });
    renderTemperatureRows(groups);
  });
  $('#variation-form').addEventListener('submit', startExperiment);
  $('#saved-experiments').addEventListener('change', (event) => openExperiment(event.target.value));
  $('#save-phrase').addEventListener('click', savePhrase);
  try {
    const [models] = await Promise.all([
      api('/api/answer-variation/models').then(renderModelOptions),
      loadSavedExperiments(),
    ]);
    const requestedId = new URLSearchParams(location.search).get('id');
    if (requestedId) await openExperiment(requestedId);
  } catch (error) {
    showError(`无法加载实验配置：${apiErrorMessage(error)}`);
  }
}

initialize();
