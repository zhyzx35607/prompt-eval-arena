const $ = (selector) => document.querySelector(selector);
const state = { evaluations: [], evaluationId: '', prices: {}, candidates: [] };

function escapeHTML(value) {
  return String(value ?? '').replace(/[&<>"']/g, (character) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  })[character]);
}

function numberOrNull(value) {
  if (value === null || value === undefined || value === '') return null;
  const number = Number(value);
  return Number.isFinite(number) ? number : null;
}

function displayNumber(value, digits = 1) {
  const number = numberOrNull(value);
  return number === null ? '未知' : new Intl.NumberFormat('zh-CN', { maximumFractionDigits: digits }).format(number);
}

function displayTokens(value) {
  const number = numberOrNull(value);
  return number === null ? '未知' : new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 0 }).format(number);
}

function displayMoney(value) {
  const number = numberOrNull(value);
  if (number === null) return '未知';
  return new Intl.NumberFormat('en-US', {
    style: 'currency', currency: 'USD', minimumFractionDigits: 6, maximumFractionDigits: 6,
  }).format(number);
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
    } catch (_) { /* Use the HTTP status when the error body is not JSON. */ }
    throw new Error(message);
  }
  return response.json();
}

function setError(message = '') {
  const error = $('#value-error');
  error.textContent = message;
  error.hidden = !message;
}

function evaluationLabel(evaluation) {
  const date = evaluation.created_at ? new Date(evaluation.created_at).toLocaleString('zh-CN') : '已保存评测';
  const count = evaluation.case_count == null ? '' : ` · ${evaluation.case_count} 个案例`;
  return `${date}${count}`;
}

function renderEvaluationOptions() {
  const select = $('#evaluation-select');
  if (!state.evaluations.length) {
    select.innerHTML = '<option value="">没有已保存评测</option>';
    select.disabled = true;
    return;
  }
  select.disabled = false;
  select.innerHTML = `<option value="">选择已保存评测…</option>${state.evaluations.map((evaluation) =>
    `<option value="${escapeHTML(evaluation.id)}">${escapeHTML(evaluationLabel(evaluation))}</option>`).join('')}`;
  select.value = state.evaluationId;
}

function syncPageUrl(evaluationId) {
  const url = new URL(location.href);
  url.searchParams.set('evaluation_id', evaluationId);
  url.hash = '';
  history.replaceState({}, '', url);
}

function priceFor(model) {
  return state.prices?.[model] || {};
}

function renderPriceEditors() {
  const host = $('#price-editors');
  const models = [...new Set(state.candidates.map((candidate) => candidate.model).filter(Boolean))];
  if (!models.length) {
    host.innerHTML = '<p class="value-empty">这份评测没有可配置价格的模型。</p>';
    return;
  }
  host.innerHTML = models.map((model) => {
    const price = priceFor(model);
    const inputPrice = numberOrNull(price.input_price_per_million);
    const outputPrice = numberOrNull(price.output_price_per_million);
    return `<div class="price-editor" data-model="${escapeHTML(model)}">
      <div class="price-model"><strong>${escapeHTML(model)}</strong><span>USD / 百万 tokens</span></div>
      <label><span>输入单价</span><div class="price-input-wrap"><span>$</span><input data-price="input" type="number" min="0" step="any" placeholder="未填写" value="${inputPrice === null ? '' : escapeHTML(inputPrice)}" aria-label="${escapeHTML(model)} 输入单价"></div></label>
      <label><span>输出单价</span><div class="price-input-wrap"><span>$</span><input data-price="output" type="number" min="0" step="any" placeholder="未填写" value="${outputPrice === null ? '' : escapeHTML(outputPrice)}" aria-label="${escapeHTML(model)} 输出单价"></div></label>
      <div class="price-actions"><button class="text-button save-price" type="button">保存单价</button><button class="text-button clear-price" type="button">清除单价</button></div>
    </div>`;
  }).join('');
  host.querySelectorAll('.save-price').forEach((button) => button.addEventListener('click', () => saveModelPrice(button.closest('.price-editor'))));
  host.querySelectorAll('.clear-price').forEach((button) => button.addEventListener('click', () => clearModelPrice(button.closest('.price-editor'))));
}

function candidateQuality(candidate) {
  const direct = numberOrNull(candidate.average_score ?? candidate.pass_rate);
  if (direct !== null) return direct;
  const passed = numberOrNull(candidate.passed_count);
  const total = numberOrNull(candidate.case_count);
  return passed !== null && total > 0 ? passed / total : null;
}

function candidateFailureCount(candidate) {
  const count = numberOrNull(candidate.failure_count);
  if (count !== null && Number.isInteger(count) && count >= 0) return count;
  if (!Array.isArray(candidate.rows) || candidate.rows.length === 0) return null;
  return candidate.rows.reduce((total, row) => total + (!row || row.passed !== true || Boolean(row.error) ? 1 : 0), 0);
}

function costIsKnown(item) {
  return numberOrNull(item.estimated_cost_usd) !== null
    && item.cost_status === '已估算'
    && !(Array.isArray(item.cost_unknown_reasons) && item.cost_unknown_reasons.length);
}

function filteredCandidates() {
  const minimumScore = numberOrNull($('#minimum-score').value);
  const maximumLatency = numberOrNull($('#maximum-latency').value);
  const maximumBudget = numberOrNull($('#maximum-budget').value);
  const excludeFailures = $('#exclude-failures').checked;
  return state.candidates.filter((candidate) => {
    const successfulCount = numberOrNull(candidate.successful_count);
    const quality = candidateQuality(candidate);
    const latency = numberOrNull(candidate.avg_latency_ms);
    const cost = numberOrNull(candidate.estimated_cost_usd);
    if (successfulCount === null || successfulCount <= 0) return false;
    if (excludeFailures && candidateFailureCount(candidate) !== 0) return false;
    if (minimumScore !== null && (quality === null || quality * 100 < minimumScore)) return false;
    if (maximumLatency !== null && (latency === null || latency > maximumLatency)) return false;
    if (maximumBudget !== null && (!costIsKnown(candidate) || cost > maximumBudget)) return false;
    return true;
  }).sort((left, right) => {
    const qualityDifference = (candidateQuality(right) ?? -1) - (candidateQuality(left) ?? -1);
    if (qualityDifference) return qualityDifference;
    return (numberOrNull(left.avg_latency_ms) ?? Infinity) - (numberOrNull(right.avg_latency_ms) ?? Infinity);
  });
}

function priceDescription(candidate) {
  const input = numberOrNull(candidate.input_price_per_million);
  const output = numberOrNull(candidate.output_price_per_million);
  return `输入 ${input === null ? '未知' : `$${displayNumber(input, 8)}`} / 输出 ${output === null ? '未知' : `$${displayNumber(output, 8)}`} USD/百万 tokens`;
}

function reasonText(reasons) {
  if (!reasons || (Array.isArray(reasons) && !reasons.length)) return '单价或成功调用用量不完整';
  const values = Array.isArray(reasons) ? reasons : [reasons];
  return values.join('、');
}

function candidateLabel(candidate) {
  return candidate.variant || candidate.name || candidate.model || '未命名版本';
}

function displayCost(item) {
  return costIsKnown(item) ? displayMoney(item.estimated_cost_usd) : `未知（${reasonText(item.cost_unknown_reasons)}）`;
}

function renderCandidateTable(candidates) {
  const rows = $('#candidate-rows');
  const details = $('#candidate-details');
  if (!state.candidates.length) {
    rows.innerHTML = '<tr><td colspan="6" class="value-empty">这份评测没有候选模型。</td></tr>';
    details.innerHTML = '';
    return;
  }
  if (!candidates.length) {
    rows.innerHTML = '<tr><td colspan="6" class="value-empty">没有候选模型符合当前筛选条件。</td></tr>';
    details.innerHTML = '';
    return;
  }
  rows.innerHTML = candidates.map((candidate, index) => {
    const quality = candidateQuality(candidate);
    const count = `${displayTokens(candidate.successful_count)} / ${displayTokens(candidate.case_count)}`;
    const failures = candidateFailureCount(candidate);
    const failureLabel = failures === null ? '未知' : `${displayTokens(failures)} / ${displayTokens(candidate.case_count)}`;
    return `<tr><td><strong>${escapeHTML(candidateLabel(candidate))}</strong><small>${escapeHTML(candidate.model || '未知模型')}</small></td>
      <td>${count}</td><td class="${failures > 0 ? 'candidate-failures' : ''}" title="${escapeHTML(candidate.failure_basis || '评分未通过或缺失，或调用记录含错误')}">${failureLabel}</td>
      <td>${quality === null ? '未知' : `${displayNumber(quality * 100)}%`}</td>
      <td>${candidate.avg_latency_ms == null ? '未知' : `${displayNumber(candidate.avg_latency_ms)} 毫秒`}</td>
      <td class="${costIsKnown(candidate) ? '' : 'unknown-cost'}">${displayCost(candidate)}</td></tr>`;
  }).join('');
  details.innerHTML = candidates.map((candidate, index) => renderCandidateDetails(candidate, index)).join('');
}

function renderCandidateDetails(candidate, index) {
  const quality = candidateQuality(candidate);
  const rows = Array.isArray(candidate.rows) ? candidate.rows : [];
  const recordRows = rows.map((row, rowIndex) => {
    const succeeded = row.call_status === '成功';
    const passed = row.passed === true ? '通过' : row.passed === false ? '未通过' : '—';
    const latency = numberOrNull(row.latency_ms);
    const question = row.case_id ?? row.case_name ?? row.id ?? row.case?.id ?? `第 ${rowIndex + 1} 题`;
    const error = row.error ? `<small class="row-error">${escapeHTML(row.error)}</small>` : '';
    const callStatus = row.call_status || '未知';
    const rowCost = costIsKnown(row) ? displayMoney(row.estimated_cost_usd) : `未知（${reasonText(row.cost_unknown_reasons)}）`;
    return `<tr><td>${escapeHTML(question)}</td><td><span class="${succeeded ? 'row-success' : 'row-failure'}">${escapeHTML(callStatus)}</span>${error}</td>
      <td>${passed}</td><td>${latency === null ? '未知' : `${displayNumber(latency)} 毫秒`}</td>
      <td>${displayTokens(row.input_tokens)} / ${displayTokens(row.output_tokens)}</td><td class="${costIsKnown(row) ? '' : 'unknown-cost'}">${rowCost}</td></tr>`;
  }).join('');
  const emptyRows = '<tr><td colspan="6" class="value-empty">接口未返回逐题明细。</td></tr>';
  const qualityText = quality === null ? '未知' : `${displayNumber(quality * 100)}%`;
  const latencyText = candidate.avg_latency_ms == null ? '未知' : `${displayNumber(candidate.avg_latency_ms)} 毫秒`;
  const failureCount = candidateFailureCount(candidate);
  const failureText = failureCount === null ? '未知' : `${displayTokens(failureCount)} / ${displayTokens(candidate.case_count)}`;
  return `<details class="candidate-detail">
    <summary><span>${escapeHTML(candidateLabel(candidate))}</span><small>${escapeHTML(candidate.model || '未知模型')}</small></summary>
    <div class="candidate-detail-body">
      <dl class="candidate-metrics"><div><dt>成功调用数</dt><dd>${displayTokens(candidate.successful_count)} / ${displayTokens(candidate.case_count)}</dd></div>
        <div><dt>通过题数</dt><dd>${displayTokens(candidate.passed_count)} / ${displayTokens(candidate.case_count)}</dd></div>
        <div><dt>失败 / 未通过题数</dt><dd class="${failureCount > 0 ? 'candidate-failures' : ''}">${failureText}</dd></div>
        <div><dt>平均得分</dt><dd>${qualityText}</dd></div><div><dt>平均耗时</dt><dd>${latencyText}</dd></div>
        <div><dt>估算费用</dt><dd class="${costIsKnown(candidate) ? '' : 'unknown-cost'}">${displayCost(candidate)}</dd></div></dl>
      <p class="candidate-price-basis">${escapeHTML(priceDescription(candidate))} · 汇总用量 ${displayTokens(candidate.total_input_tokens)} 输入 / ${displayTokens(candidate.total_output_tokens)} 输出 tokens</p>
      <div class="value-table-wrap detail-table-wrap"><table class="value-table detail-table"><thead><tr><th>题目</th><th>调用</th><th>评分</th><th>耗时</th><th>输入 / 输出 tokens</th><th>估算费用</th></tr></thead><tbody>${recordRows || emptyRows}</tbody></table></div>
    </div>
  </details>`;
}

function niceLatencyMaximum(maximum) {
  if (maximum <= 1) return 1;
  const magnitude = 10 ** Math.floor(Math.log10(maximum));
  const normalized = maximum / magnitude;
  const scale = normalized <= 1 ? 1 : normalized <= 2 ? 2 : normalized <= 5 ? 5 : 10;
  return scale * magnitude;
}

function chartColor(index) {
  return ['#176b4c', '#c4772a', '#526eaa', '#a34f61', '#708b38', '#815eaa', '#268b91'][index % 7];
}

function renderChart(candidates) {
  const host = $('#value-chart');
  const plotted = candidates.filter((candidate) => candidateQuality(candidate) !== null && numberOrNull(candidate.avg_latency_ms) !== null);
  const omitted = candidates.length - plotted.length;
  $('#chart-count').textContent = `${plotted.length} 个模型`;
  const omittedNote = omitted ? `${omitted} 个候选模型没有成功调用耗时，未显示在散点图中。` : '';
  $('#chart-note').textContent = `${omittedNote} 圆点面积按估算费用变化，空心点表示费用未知，虚线边框标记含失败或未通过题目的配置；悬停查看失败数和费用。`;
  if (!plotted.length) {
    host.innerHTML = '<div class="chart-empty">暂无同时具备得分和成功调用耗时的候选模型。</div>';
    return;
  }
  const width = 760;
  const height = 350;
  const left = 58;
  const right = 22;
  const top = 18;
  const bottom = 46;
  const plotWidth = width - left - right;
  const plotHeight = height - top - bottom;
  const maxLatency = niceLatencyMaximum(Math.max(...plotted.map((candidate) => numberOrNull(candidate.avg_latency_ms))));
  const knownCosts = plotted
    .filter(costIsKnown)
    .map((candidate) => numberOrNull(candidate.estimated_cost_usd));
  const maxCost = Math.max(0, ...knownCosts);
  const ticks = [0, 0.25, 0.5, 0.75, 1];
  const grid = ticks.map((part) => {
    const y = top + plotHeight * (1 - part);
    const value = Math.round(maxLatency * part);
    return `<line x1="${left}" y1="${y}" x2="${width - right}" y2="${y}" class="chart-grid-line"/><text x="${left - 9}" y="${y + 3}" text-anchor="end" class="chart-tick">${value}</text>`;
  }).join('');
  const xTicks = [0, 25, 50, 75, 100].map((value) => {
    const x = left + plotWidth * (value / 100);
    return `<line x1="${x}" y1="${top + plotHeight}" x2="${x}" y2="${top + plotHeight + 4}" class="chart-axis-line"/><text x="${x}" y="${height - 20}" text-anchor="middle" class="chart-tick">${value}%</text>`;
  }).join('');
  const points = plotted.map((candidate, index) => {
    const quality = Math.max(0, Math.min(1, candidateQuality(candidate)));
    const latency = numberOrNull(candidate.avg_latency_ms);
    const x = left + plotWidth * quality;
    const y = top + plotHeight * (1 - Math.min(1, latency / maxLatency));
    const label = candidateLabel(candidate);
    const color = chartColor(index);
    const labelOffset = index % 2 ? 15 : -10;
    const costKnown = costIsKnown(candidate);
    const cost = costKnown ? numberOrNull(candidate.estimated_cost_usd) : null;
    const failureCount = candidateFailureCount(candidate);
    const radius = costKnown && maxCost > 0
      ? Math.sqrt(25 + (cost / maxCost) * (196 - 25))
      : 6;
    const costText = costKnown ? displayMoney(cost) : `未知（${reasonText(candidate.cost_unknown_reasons)}）`;
    const failureText = failureCount === null ? '未知' : `${displayTokens(failureCount)} / ${displayTokens(candidate.case_count)}`;
    const summary = `${label} · ${candidate.model || '未知模型'} · 得分 ${displayNumber(quality * 100)}% · 成功调用平均耗时 ${displayNumber(latency)} 毫秒 · 失败 / 未通过 ${failureText} · 估算费用 ${costText}`;
    const failureOutline = failureCount > 0 ? ' stroke-dasharray="3 2"' : '';
    const marker = costKnown
      ? `<circle cx="${x}" cy="${y}" r="${radius}" fill="${color}" fill-opacity=".82" stroke="${color}" stroke-width="1.5"${failureOutline}/>`
      : `<circle cx="${x}" cy="${y}" r="${radius}" fill="white" stroke="${color}" stroke-width="2.5"${failureOutline}/>`;
    return `<g class="chart-point"><title>${escapeHTML(summary)}</title>${marker}<text x="${x + 9}" y="${y + labelOffset}" class="chart-label" fill="${color}">${escapeHTML(label.slice(0, 18))}</text></g>`;
  }).join('');
  host.innerHTML = `<svg viewBox="0 0 ${width} ${height}" class="value-chart-svg" role="img" aria-labelledby="chart-title chart-description">
    <title id="chart-title">模型质量、耗时和费用气泡图</title><desc id="chart-description">横轴为平均得分百分比，纵轴为成功调用平均耗时毫秒，圆点面积按估算费用变化，空心点表示费用未知。</desc>
    ${grid}<line x1="${left}" y1="${top}" x2="${left}" y2="${top + plotHeight}" class="chart-axis-line"/><line x1="${left}" y1="${top + plotHeight}" x2="${width - right}" y2="${top + plotHeight}" class="chart-axis-line"/>
    ${xTicks}${points}<text x="${left + plotWidth / 2}" y="${height - 3}" text-anchor="middle" class="chart-axis-title">平均得分</text><text transform="translate(13 ${top + plotHeight / 2}) rotate(-90)" text-anchor="middle" class="chart-axis-title">平均耗时（毫秒）</text>
  </svg>`;
}

function renderData() {
  const filtered = filteredCandidates();
  renderCandidateTable(filtered);
  renderChart(filtered);
  if (state.evaluationId) {
    const url = new URL(`/api/evaluations/${encodeURIComponent(state.evaluationId)}/model-value-map.csv`, location.origin);
    const minimumScore = numberOrNull($('#minimum-score').value);
    const maximumLatency = numberOrNull($('#maximum-latency').value);
    const maximumBudget = numberOrNull($('#maximum-budget').value);
    const excludeFailures = $('#exclude-failures').checked;
    if (minimumScore !== null) url.searchParams.set('min_score', String(minimumScore / 100));
    if (maximumLatency !== null) url.searchParams.set('max_latency_ms', String(maximumLatency));
    if (maximumBudget !== null) url.searchParams.set('max_cost', String(maximumBudget));
    if (excludeFailures) url.searchParams.set('exclude_failures', 'true');
    $('#csv-export').href = `${url.pathname}${url.search}`;
  }
}

function applyModelMap(data) {
  state.prices = data.prices || {};
  state.candidates = Array.isArray(data.candidates) ? data.candidates : [];
  renderPriceEditors();
  renderData();
}

async function loadEvaluation(evaluationId) {
  if (!evaluationId) {
    state.evaluationId = '';
    state.prices = {};
    state.candidates = [];
    $('#csv-export').href = '#';
    $('#csv-export').setAttribute('aria-disabled', 'true');
    setError();
    $('#value-message').textContent = '请选择一份已保存评测。';
    renderEvaluationOptions();
    renderPriceEditors();
    renderData();
    const url = new URL(location.href);
    url.searchParams.delete('evaluation_id');
    history.replaceState({}, '', url);
    return;
  }
  setError();
  $('#value-message').textContent = '正在读取评测结果、价格和调用用量…';
  state.evaluationId = evaluationId;
  $('#csv-export').href = `/api/evaluations/${encodeURIComponent(evaluationId)}/model-value-map.csv`;
  $('#csv-export').removeAttribute('aria-disabled');
  state.prices = {};
  state.candidates = [];
  renderPriceEditors();
  renderData();
  renderEvaluationOptions();
  try {
    const data = await api(`/api/evaluations/${encodeURIComponent(evaluationId)}/model-value-map`);
    if (state.evaluationId !== evaluationId) return;
    applyModelMap(data);
    syncPageUrl(evaluationId);
    const selected = state.evaluations.find((evaluation) => evaluation.id === evaluationId);
    $('#value-message').textContent = selected ? evaluationLabel(selected) : `评测 ${evaluationId}`;
  } catch (error) {
    if (state.evaluationId !== evaluationId) return;
    $('#value-message').textContent = '无法读取这份评测。';
    setError(`加载失败：${apiErrorMessage(error)}`);
    $('#candidate-rows').innerHTML = '<tr><td colspan="6" class="value-empty">评测数据暂不可用。</td></tr>';
    $('#candidate-details').innerHTML = '';
  }
}

function editorValues(editor) {
  const inputs = [...editor.querySelectorAll('[data-price]')];
  return Object.fromEntries(inputs.map((input) => [input.dataset.price, numberOrNull(input.value)]));
}

async function saveModelPrice(editor) {
  if (!editor || !state.evaluationId) return;
  const evaluationId = state.evaluationId;
  const model = editor.dataset.model;
  const values = editorValues(editor);
  const button = editor.querySelector('.save-price');
  button.disabled = true;
  setError();
  $('#value-message').textContent = `正在保存 ${model} 的单价…`;
  try {
    const data = await api(`/api/evaluations/${encodeURIComponent(evaluationId)}/model-value-map/prices`, {
      method: 'PATCH', body: JSON.stringify({
        model,
        price: {
          input_price_per_million: values.input,
          output_price_per_million: values.output,
        },
      }),
    });
    if (state.evaluationId !== evaluationId) return;
    applyModelMap(data);
    $('#value-message').textContent = `${model} 的单价已保存。`;
  } catch (error) {
    if (state.evaluationId !== evaluationId) return;
    setError(`保存单价失败：${apiErrorMessage(error)}`);
    $('#value-message').textContent = '';
  } finally {
    if (state.evaluationId !== evaluationId) return;
    const activeEditor = [...$('#price-editors').querySelectorAll('.price-editor')].find((item) => item.dataset.model === model);
    if (activeEditor) activeEditor.querySelector('.save-price').disabled = false;
  }
}

async function clearModelPrice(editor) {
  if (!editor || !state.evaluationId) return;
  const evaluationId = state.evaluationId;
  const model = editor.dataset.model;
  const button = editor.querySelector('.clear-price');
  button.disabled = true;
  setError();
  $('#value-message').textContent = `正在清除 ${model} 的单价…`;
  try {
    const data = await api(`/api/evaluations/${encodeURIComponent(evaluationId)}/model-value-map/prices/${encodeURIComponent(model)}`, { method: 'DELETE' });
    if (state.evaluationId !== evaluationId) return;
    applyModelMap(data);
    $('#value-message').textContent = `${model} 的单价已清除，相关费用显示为未知。`;
  } catch (error) {
    if (state.evaluationId !== evaluationId) return;
    setError(`清除单价失败：${apiErrorMessage(error)}`);
    $('#value-message').textContent = '';
    button.disabled = false;
  }
}

async function initialize() {
  $('#minimum-score').addEventListener('input', renderData);
  $('#maximum-latency').addEventListener('input', renderData);
  $('#maximum-budget').addEventListener('input', renderData);
  $('#exclude-failures').addEventListener('change', renderData);
  $('#clear-filters').addEventListener('click', () => {
    $('#minimum-score').value = '';
    $('#maximum-latency').value = '';
    $('#maximum-budget').value = '';
    $('#exclude-failures').checked = false;
    renderData();
  });
  $('#evaluation-select').addEventListener('change', () => loadEvaluation($('#evaluation-select').value));
  $('#csv-export').addEventListener('click', (event) => {
    if (!state.evaluationId) event.preventDefault();
  });

  try {
    const evaluations = await api('/api/evaluations');
    state.evaluations = Array.isArray(evaluations) ? evaluations : [];
    state.evaluations.sort((left, right) => String(right.created_at || '').localeCompare(String(left.created_at || '')));
    renderEvaluationOptions();
    const requestedId = new URLSearchParams(location.search).get('evaluation_id');
    const defaultId = state.evaluations.some((evaluation) => evaluation.id === requestedId)
      ? requestedId : state.evaluations[0]?.id;
    if (defaultId) await loadEvaluation(defaultId);
    else {
      $('#value-message').textContent = '还没有已保存评测。请先在评测工作台运行并保存一份评测。';
      $('#candidate-rows').innerHTML = '<tr><td colspan="6" class="value-empty">没有已保存评测。</td></tr>';
    }
  } catch (error) {
    renderEvaluationOptions();
    $('#value-message').textContent = '无法读取已保存评测。';
    setError(`加载评测列表失败：${apiErrorMessage(error)}`);
  }
}

initialize();
