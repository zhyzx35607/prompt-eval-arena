(() => {
  const $ = (selector) => document.querySelector(selector);
  const state = {
    csvText: '', headers: [], preview: null, templates: [], model: '',
    failureUrl: '', failureObjectUrl: '', fileRequestId: 0, previewRequestId: 0,
  };
  const byId = (id) => document.getElementById(id);

  function escapeHTML(value) {
    return String(value ?? '').replace(/[&<>"']/g, (character) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[character]);
  }

  async function api(path, options = {}) {
    const response = await fetch(path, {
      headers: { 'Content-Type': 'application/json', ...(options.headers || {}) },
      ...options,
    });
    const body = await response.json().catch(() => ({}));
    if (!response.ok) {
      const error = new Error(body.error || `请求失败（${response.status}）`);
      error.responseBody = body;
      throw error;
    }
    return body;
  }

  function showError(message) {
    const banner = byId('import-error');
    banner.textContent = message;
    banner.hidden = false;
  }

  function clearError() {
    byId('import-error').hidden = true;
  }

  function clearImportResult() {
    byId('import-results').hidden = true;
    byId('import-result-summary').textContent = '';
    byId('results-link').removeAttribute('href');
  }

  function clearFailureLink() {
    if (state.failureObjectUrl) URL.revokeObjectURL(state.failureObjectUrl);
    state.failureObjectUrl = '';
    state.failureUrl = '';
    byId('failed-rows-link').hidden = true;
    byId('failed-rows-link').removeAttribute('href');
  }

  function csvCell(value) {
    let text = String(value ?? '');
    if (/^[\s]*[=+@-]/.test(text)) text = `'${text}`;
    return `"${text.replace(/"/g, '""')}"`;
  }

  function setFailureDownload(rows, url = '') {
    clearFailureLink();
    if (url) {
      state.failureUrl = url;
    } else if (rows?.length) {
      const lines = [['行号', '失败原因', '原始数据'], ...rows.map((row) => [
        row.row_number ?? row.line ?? '', row.reason || row.error || '无法导入', JSON.stringify(row.record ?? row.values ?? ''),
      ])];
      const csv = `\ufeff${lines.map((line) => line.map(csvCell).join(',')).join('\r\n')}`;
      state.failureObjectUrl = URL.createObjectURL(new Blob([csv], { type: 'text/csv;charset=utf-8' }));
      state.failureUrl = state.failureObjectUrl;
    }
    const link = byId('failed-rows-link');
    if (state.failureUrl) {
      link.href = state.failureUrl;
      if (state.failureObjectUrl) link.download = 'csv-import-failed-rows.csv';
      else link.removeAttribute('download');
      link.hidden = false;
    }
  }

  function suggestHeader(headers, role) {
    const names = {
      id: ['id', 'sample_id', 'case_id', 'question_id', '样本id', '样本编号', '样本标识', '编号'],
      question: ['question', 'input', 'prompt', 'query', '问题', '题目', '问句'],
      expected: ['expected', 'answer', 'reference', 'reference_answer', 'ground_truth', '标准答案', '参考答案', '答案'],
    }[role];
    const normalize = (value) => String(value).trim().toLowerCase().replace(/[\s_-]+/g, '');
    return headers.find((header) => names.some((name) => normalize(header) === normalize(name))) || '';
  }

  function fillColumns(headers) {
    state.headers = headers;
    const fields = [
      ['id-column', 'id', '选择样本标识列'],
      ['question-column', 'question', '选择问题列'],
      ['expected-column', 'expected', '选择参考答案列'],
    ];
    for (const [elementId, role, label] of fields) {
      const select = byId(elementId);
      const initialOption = role === 'id'
        ? '<option value="">自动生成（按 CSV 行号）</option>'
        : `<option value="">${label}</option>`;
      select.innerHTML = `${initialOption}${headers.map((header) => `<option value="${escapeHTML(header)}">${escapeHTML(header)}</option>`).join('')}`;
      select.disabled = headers.length === 0;
      select.value = suggestHeader(headers, role);
    }
  }

  function mappingFromForm() {
    return {
      id: byId('id-column').value,
      question: byId('question-column').value,
      expected: byId('expected-column').value,
    };
  }

  function mappingIsComplete(mapping) {
    return Boolean(mapping.question && mapping.expected)
      && mapping.question !== mapping.expected
      && (!mapping.id || (mapping.id !== mapping.question && mapping.id !== mapping.expected));
  }

  function updateRunButton() {
    const prompt = byId('prompt-template').value.trim();
    byId('run-import-button').disabled = !state.preview?.cases?.length || !prompt;
  }

  function renderMappedPreview(data) {
    state.preview = data;
    const cases = Array.isArray(data.cases) ? data.cases : [];
    const failures = Array.isArray(data.failures) ? data.failures : [];
    const validCount = Number(data.valid_count ?? cases.length);
    const failureCount = Number(data.failure_count ?? failures.length);
    const rowCount = Number(data.row_count ?? validCount + failureCount);
    byId('import-preview').hidden = false;
    byId('import-preview-summary').textContent = `${validCount} 条可导入 · ${failureCount} 行失败 · CSV 共 ${rowCount} 行`;
    byId('import-preview-table').innerHTML = cases.slice(0, 8).map((item, index) => {
      const input = item.question ?? item.input;
      const question = input && typeof input === 'object' ? input.text ?? JSON.stringify(input) : input;
      const rowNumber = item.source_row_number ?? item.row_number ?? index + 2;
      return `<tr><td>${escapeHTML(rowNumber)}</td><td>${escapeHTML(item.id)}</td><td>${escapeHTML(question)}</td><td>${escapeHTML(item.expected)}</td></tr>`;
    }).join('') || '<tr><td colspan="4">没有可导入的样本，请检查字段映射和失败行。</td></tr>';
    setFailureDownload(failures);
    byId('run-import-button').disabled = true;
    updateRunButton();
  }

  async function loadConfig() {
    try {
      const [config, general] = await Promise.all([
        api('/api/dataset-import/config'),
        api('/api/config').catch(() => ({})),
      ]);
      state.model = config.model || general.model || '';
      state.templates = Array.isArray(config.templates) ? config.templates : [];
      byId('model-input').value = state.model;
      const select = byId('template-select');
      select.innerHTML = `<option value="">自定义提示词</option>${state.templates.map((item, index) => `<option value="${index}">${escapeHTML(item.name || `提示词 ${index + 1}`)}</option>`).join('')}`;
    } catch (error) {
      showError(`无法载入提示词和模型配置：${error.message}`);
    }
  }

  byId('csv-file').addEventListener('change', async (event) => {
    const requestId = ++state.fileRequestId;
    state.previewRequestId += 1;
    clearError();
    const file = event.target.files?.[0];
    state.csvText = '';
    state.headers = [];
    state.preview = null;
    fillColumns([]);
    clearFailureLink();
    clearImportResult();
    byId('import-preview').hidden = true;
    byId('run-import-button').disabled = true;
    byId('preview-import-button').disabled = true;
    if (!file) {
      byId('import-file-summary').textContent = 'CSV 文件中的列名会在此处显示。';
      return;
    }
    byId('import-file-summary').textContent = '正在读取 CSV 文件…';
    try {
      const csvText = await file.text();
      if (requestId !== state.fileRequestId) return;
      state.csvText = csvText;
      const data = await api('/api/dataset-import/preview', {
        method: 'POST', body: JSON.stringify({ csv_text: state.csvText }),
      });
      if (requestId !== state.fileRequestId) return;
      fillColumns(Array.isArray(data.headers) ? data.headers : []);
      byId('import-file-summary').textContent = `${file.name} · ${(file.size / 1024).toFixed(1)} KB · ${data.row_count ?? data.preview?.length ?? 0} 行`;
      byId('preview-import-button').disabled = !state.headers.length;
      if (!state.headers.length) showError('CSV 中没有可映射的列标题。');
    } catch (error) {
      if (requestId !== state.fileRequestId) return;
      byId('import-file-summary').textContent = '无法读取所选 CSV 文件。';
      showError(`读取 CSV 失败：${error.message}`);
    }
  });

  for (const id of ['id-column', 'question-column', 'expected-column']) {
    byId(id).addEventListener('change', () => {
      state.previewRequestId += 1;
      state.preview = null;
      clearError();
      clearImportResult();
      byId('import-preview').hidden = true;
      clearFailureLink();
      byId('preview-import-button').disabled = !state.headers.length;
      updateRunButton();
    });
  }

  byId('preview-import-button').addEventListener('click', async () => {
    clearError();
    const mapping = mappingFromForm();
    if (!mappingIsComplete(mapping)) return showError('请选择不同的列对应问题和参考答案；样本标识列可选。');
    const requestId = ++state.previewRequestId;
    byId('preview-import-button').disabled = true;
    try {
      const data = await api('/api/dataset-import/preview', {
        method: 'POST', body: JSON.stringify({ csv_text: state.csvText, mapping }),
      });
      if (requestId !== state.previewRequestId) return;
      renderMappedPreview(data);
    } catch (error) {
      if (requestId !== state.previewRequestId) return;
      showError(`字段映射预览失败：${error.message}`);
    } finally {
      if (requestId === state.previewRequestId) {
        byId('preview-import-button').disabled = !state.headers.length;
      }
    }
  });

  byId('template-select').addEventListener('change', (event) => {
    const selected = state.templates[Number(event.target.value)];
    if (selected) byId('prompt-template').value = selected.template || '';
    updateRunButton();
  });
  byId('prompt-template').addEventListener('input', updateRunButton);

  byId('run-import-button').addEventListener('click', async () => {
    clearError();
    const name = byId('variant-name').value.trim();
    const template = byId('prompt-template').value.trim();
    const model = byId('model-input').value.trim();
    if (!state.preview?.cases?.length) return showError('请先预览至少一条可导入样本。');
    if (!name || !template) return showError('请填写提示词版本名称和提示词模板。');
    const request = {
      csv_text: state.csvText,
      mapping: mappingFromForm(),
      variants: [{ name, template, ...(model ? { model } : {}) }],
    };
    if (model) request.model = model;
    const button = byId('run-import-button');
    button.disabled = true;
    byId('import-progress').hidden = false;
    byId('import-results').hidden = true;
    try {
      const response = await api('/api/dataset-import', { method: 'POST', body: JSON.stringify(request) });
      const evaluation = response.evaluation || response;
      const failedRows = Array.isArray(response.failed_rows) ? response.failed_rows : [];
      const imported = Number(response.imported_count ?? evaluation.case_count ?? 0);
      const variantRows = Array.isArray(evaluation.variants)
        ? evaluation.variants.flatMap((variant) => Array.isArray(variant.rows) ? variant.rows : [])
        : [];
      const successfulCalls = variantRows.filter((row) => !row.error).length;
      const callSummary = variantRows.length
        ? `；模型调用成功 ${successfulCalls}/${variantRows.length}${successfulCalls < variantRows.length ? `，失败 ${variantRows.length - successfulCalls}` : ''}`
        : '';
      byId('import-result-title').textContent = 'CSV 评测已完成';
      byId('import-result-summary').textContent = `已导入 ${imported} 条样本并保存评测${callSummary}${failedRows.length ? `；${failedRows.length} 行未能导入` : ''}。结果保留原始样本标识，可在现有结果页逐题查看回答与评分。`;
      byId('results-link').href = `/#evaluation=${encodeURIComponent(evaluation.id)}`;
      byId('import-results').hidden = false;
      setFailureDownload(failedRows, response.failed_csv_url || '');
      if (response.failed_csv_url) {
        const link = byId('failed-rows-link');
        link.href = response.failed_csv_url;
        link.textContent = '↧ 下载导入失败行 CSV';
        link.hidden = false;
      }
      byId('import-results').scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    } catch (error) {
      const response = error.responseBody;
      if (response?.failed_csv_url || response?.failed_rows?.length) {
        setFailureDownload(response.failed_rows || [], response.failed_csv_url || '');
      }
      showError(`导入或评测失败：${error.message}`);
    } finally {
      byId('import-progress').hidden = true;
      button.disabled = false;
      updateRunButton();
    }
  });

  loadConfig();
})();
