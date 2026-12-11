(() => {
  const state = {
    jsonlText: '', headers: [], preview: null, failureObjectUrl: '',
    fileRequestId: 0, previewRequestId: 0,
  };
  const byId = (id) => document.getElementById(id);

  function escapeHTML(value) {
    return String(value ?? '').replace(/[&<>"']/g, (character) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[character]);
  }

  function displayValue(value) {
    if (value == null) return '';
    return typeof value === 'object' ? JSON.stringify(value) : String(value);
  }

  async function api(path, options = {}) {
    const response = await fetch(path, {
      headers: { 'Content-Type': 'application/json', ...(options.headers || {}) },
      ...options,
    });
    const body = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(body.error || `请求失败（${response.status}）`);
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
    const link = byId('failed-rows-link');
    link.hidden = true;
    link.removeAttribute('href');
    link.removeAttribute('download');
  }

  function setFailureDownload(rows, url = '') {
    clearFailureLink();
    const link = byId('failed-rows-link');
    if (url) {
      link.href = url;
      link.download = '导入问题行.jsonl';
    } else if (rows?.length) {
      const lines = rows.map((failure) => {
        let source = failure.record;
        if (failure.raw) {
          try { source = JSON.parse(failure.raw); } catch { source = { _raw: failure.raw }; }
        }
        const row = source && typeof source === 'object' && !Array.isArray(source) ? { ...source } : { _value: source };
        row._row_number = failure.row_number ?? failure.line ?? '';
        row._import_error = failure.reason || failure.error || '无法导入';
        return JSON.stringify(row);
      });
      state.failureObjectUrl = URL.createObjectURL(new Blob([`${lines.join('\n')}\n`], { type: 'application/x-ndjson;charset=utf-8' }));
      link.href = state.failureObjectUrl;
      link.download = '导入问题行.jsonl';
    } else {
      return;
    }
    link.hidden = false;
  }

  function suggestHeader(headers, role) {
    const names = {
      id: ['id', 'sample_id', 'case_id', 'question_id', '样本id', '样本编号', '样本标识', '编号'],
      input: ['input', 'question', 'prompt', 'query', '问题', '题目', '问句', '输入'],
      expected: ['expected', 'answer', 'reference', 'reference_answer', 'ground_truth', '标准答案', '参考答案', '期望答案', '答案'],
    }[role];
    const normalize = (value) => String(value).trim().toLowerCase().replace(/[\s_-]+/g, '');
    return headers.find((header) => names.some((name) => normalize(header) === normalize(name))) || '';
  }

  function fillColumns(headers) {
    state.headers = headers;
    const fields = [
      ['id-column', 'id', '自动生成（按 JSONL 行号）'],
      ['question-column', 'input', '选择输入字段'],
      ['expected-column', 'expected', '选择期望答案字段'],
    ];
    for (const [elementId, role, blankLabel] of fields) {
      const select = byId(elementId);
      select.innerHTML = `<option value="">${blankLabel}</option>${headers.map((header) => `<option value="${escapeHTML(header)}">${escapeHTML(header)}</option>`).join('')}`;
      select.disabled = headers.length === 0;
      select.value = suggestHeader(headers, role);
    }
  }

  function mappingFromForm() {
    return {
      id: byId('id-column').value,
      input: byId('question-column').value,
      expected: byId('expected-column').value,
    };
  }

  function mappingIsComplete(mapping) {
    const fields = [mapping.id, mapping.input, mapping.expected].filter(Boolean);
    return Boolean(mapping.input && mapping.expected) && new Set(fields).size === fields.length;
  }

  function updateSaveButton() {
    byId('save-import-button').disabled = !state.preview?.cases?.length;
  }

  function renderMappedPreview(data) {
    state.preview = data;
    const cases = Array.isArray(data.cases) ? data.cases : [];
    const failures = Array.isArray(data.failures) ? data.failures : [];
    const validCount = Number(data.valid_count ?? cases.length);
    const failureCount = Number(data.failure_count ?? failures.length);
    const rowCount = Number(data.row_count ?? validCount + failureCount);
    byId('import-preview').hidden = false;
    byId('import-preview-summary').textContent = `${validCount} 条可导入 · ${failureCount} 行有问题 · JSONL 共 ${rowCount} 行`;
    byId('import-preview-table').innerHTML = cases.slice(0, 8).map((item, index) => {
      const input = item.input ?? item.question;
      const rowNumber = item.source_row_number ?? item.row_number ?? index + 1;
      return `<tr><td>${escapeHTML(rowNumber)}</td><td>${escapeHTML(item.id)}</td><td>${escapeHTML(displayValue(input))}</td><td>${escapeHTML(displayValue(item.expected))}</td></tr>`;
    }).join('') || '<tr><td colspan="4">没有可导入的样本，请检查字段映射和问题行。</td></tr>';
    byId('import-failures').hidden = failureCount === 0;
    byId('import-failure-summary').textContent = `${failureCount} 行有问题${failureCount > failures.length ? '，仅显示前 8 行' : ''}`;
    byId('import-failure-table').innerHTML = failures.slice(0, 8).map((failure) => {
      const source = failure.raw || JSON.stringify(failure.record ?? {});
      return `<tr><td>${escapeHTML(failure.row_number ?? failure.line ?? '')}</td><td>${escapeHTML(source)}</td><td>${escapeHTML(failure.reason || failure.error || '无法导入')}</td></tr>`;
    }).join('');
    setFailureDownload(failures);
    updateSaveButton();
  }

  function renderDatasets(datasets) {
    const host = byId('imported-datasets');
    const list = Array.isArray(datasets) ? datasets : [];
    const sampleCount = list.reduce((total, item) => total + Number(item.imported_count || 0), 0);
    byId('dataset-import-status').textContent = `${list.length} 个数据集 · 共 ${sampleCount} 条样本`;
    if (!list.length) {
      host.innerHTML = '<p class="empty-inline">暂无导入数据集。上传 JSONL 并确认保存后，可在这里载入评测。</p>';
      return;
    }
    host.innerHTML = list.map((item) => {
      const date = item.created_at ? new Date(item.created_at).toLocaleString() : '导入时间未知';
      return `<article class="imported-dataset-item"><div><strong>${Number(item.imported_count) || 0} 条样本</strong><small>${escapeHTML(date)}</small></div><button class="secondary-button" type="button" data-dataset-id="${escapeHTML(item.id)}">载入工作台并评测</button></article>`;
    }).join('');
    host.querySelectorAll('button[data-dataset-id]').forEach((button) => button.addEventListener('click', () => {
      location.href = `/?dataset_import=${encodeURIComponent(button.dataset.datasetId)}#setup`;
    }));
  }

  async function loadDatasets() {
    try {
      renderDatasets(await api('/api/dataset-import/datasets'));
    } catch (error) {
      byId('dataset-import-status').textContent = `无法载入数据集：${error.message}`;
    }
  }

  byId('jsonl-file').addEventListener('change', async (event) => {
    const requestId = ++state.fileRequestId;
    state.previewRequestId += 1;
    clearError();
    const file = event.target.files?.[0];
    state.jsonlText = '';
    state.preview = null;
    fillColumns([]);
    clearFailureLink();
    clearImportResult();
    byId('import-preview').hidden = true;
    byId('save-import-button').disabled = true;
    byId('preview-import-button').disabled = true;
    if (!file) {
      byId('import-file-summary').textContent = 'JSONL 对象中的字段会在此处显示。';
      return;
    }
    byId('import-file-summary').textContent = '正在读取 JSONL 文件…';
    try {
      const jsonlText = await file.text();
      if (requestId !== state.fileRequestId) return;
      state.jsonlText = jsonlText;
      const data = await api('/api/dataset-import/preview', {
        method: 'POST', body: JSON.stringify({ jsonl_text: state.jsonlText }),
      });
      if (requestId !== state.fileRequestId) return;
      fillColumns(Array.isArray(data.headers) ? data.headers : []);
      byId('import-file-summary').textContent = `${file.name} · ${(file.size / 1024).toFixed(1)} KB · ${data.row_count ?? data.preview?.length ?? 0} 行`;
      byId('preview-import-button').disabled = !state.headers.length;
      if (!state.headers.length) showError('JSONL 中没有可映射的对象字段。');
    } catch (error) {
      if (requestId !== state.fileRequestId) return;
      byId('import-file-summary').textContent = '无法读取所选 JSONL 文件。';
      showError(`读取 JSONL 失败：${error.message}`);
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
      updateSaveButton();
    });
  }

  byId('preview-import-button').addEventListener('click', async () => {
    clearError();
    const mapping = mappingFromForm();
    if (!mappingIsComplete(mapping)) return showError('请选择不同字段对应输入和期望答案；样本标识可以留空。');
    const requestId = ++state.previewRequestId;
    byId('preview-import-button').disabled = true;
    try {
      const data = await api('/api/dataset-import/preview', {
        method: 'POST', body: JSON.stringify({ jsonl_text: state.jsonlText, mapping }),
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

  byId('save-import-button').addEventListener('click', async () => {
    clearError();
    if (!state.preview?.cases?.length) return showError('请先预览至少一条可导入样本。');
    const button = byId('save-import-button');
    button.disabled = true;
    byId('import-progress').hidden = false;
    byId('import-results').hidden = true;
    try {
      const response = await api('/api/dataset-import', {
        method: 'POST', body: JSON.stringify({ jsonl_text: state.jsonlText, mapping: mappingFromForm() }),
      });
      const imported = Number(response.imported_count || 0);
      const failed = Number(response.failed_count || 0);
      byId('import-result-title').textContent = '数据集已保存';
      byId('import-result-summary').textContent = `已保存 ${imported} 条样本${failed ? `，${failed} 行因数据不完整未导入` : ''}。载入工作台后可调整提示词并启动现有评测。`;
      byId('results-link').href = `/?dataset_import=${encodeURIComponent(response.dataset_id)}#setup`;
      byId('import-results').hidden = false;
      setFailureDownload(response.failed_rows || [], response.failed_jsonl_url || '');
      state.preview = null;
      await loadDatasets();
    } catch (error) {
      showError(`保存数据集失败：${error.message}`);
    } finally {
      byId('import-progress').hidden = true;
      updateSaveButton();
    }
  });

  loadDatasets();
})();
