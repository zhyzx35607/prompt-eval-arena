(() => {
  const state = {
    csvText: '', headers: [], preview: null, failureObjectUrl: '',
    fileRequestId: 0, previewRequestId: 0,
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

  function csvCell(value) {
    let text = String(value ?? '');
    if (/^[\s]*[=+@-]/.test(text)) text = `'${text}`;
    return `"${text.replace(/"/g, '""')}"`;
  }

  function setFailureDownload(rows, url = '') {
    clearFailureLink();
    const link = byId('failed-rows-link');
    if (url) {
      link.href = url;
    } else if (rows?.length) {
      const headers = state.headers;
      const lines = [['CSV 行号', '失败原因', ...headers], ...rows.map((row) => [
        row.row_number ?? row.line ?? '', row.reason || row.error || '无法导入',
        ...headers.map((header) => row.record?.[header] ?? ''),
      ])];
      const csv = `\ufeff${lines.map((line) => line.map(csvCell).join(',')).join('\r\n')}`;
      state.failureObjectUrl = URL.createObjectURL(new Blob([csv], { type: 'text/csv;charset=utf-8' }));
      link.href = state.failureObjectUrl;
      link.download = '导入失败行.csv';
    } else {
      return;
    }
    link.hidden = false;
  }

  function suggestHeader(headers, role) {
    const names = {
      id: ['id', 'sample_id', 'case_id', 'question_id', '样本id', '样本编号', '样本标识', '编号'],
      question: ['question', 'input', 'prompt', 'query', '问题', '题目', '问句'],
      expected: ['expected', 'answer', 'reference', 'reference_answer', 'ground_truth', '标准答案', '参考答案', '答案'],
      tags: ['tag', 'tags', 'label', 'labels', 'category', 'categories', '标签', '分类'],
    }[role];
    const normalize = (value) => String(value).trim().toLowerCase().replace(/[\s_-]+/g, '');
    return headers.find((header) => names.some((name) => normalize(header) === normalize(name))) || '';
  }

  function fillColumns(headers) {
    state.headers = headers;
    const fields = [
      ['id-column', 'id', '选择样本标识列', '自动生成（按 CSV 行号）'],
      ['question-column', 'question', '选择问题列', '选择问题列'],
      ['expected-column', 'expected', '选择参考答案列', '选择参考答案列'],
      ['tags-column', 'tags', '选择标签列', '不导入标签'],
    ];
    for (const [elementId, role, label, blankLabel] of fields) {
      const select = byId(elementId);
      select.innerHTML = `<option value="">${blankLabel}</option>${headers.map((header) => `<option value="${escapeHTML(header)}">${escapeHTML(header)}</option>`).join('')}`;
      select.disabled = headers.length === 0;
      select.value = suggestHeader(headers, role);
    }
  }

  function mappingFromForm() {
    return {
      id: byId('id-column').value,
      question: byId('question-column').value,
      expected: byId('expected-column').value,
      tags: byId('tags-column').value,
    };
  }

  function mappingIsComplete(mapping) {
    const columns = [mapping.id, mapping.question, mapping.expected, mapping.tags].filter(Boolean);
    return Boolean(mapping.question && mapping.expected) && new Set(columns).size === columns.length;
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
    byId('import-preview-summary').textContent = `${validCount} 条可导入 · ${failureCount} 行失败 · CSV 共 ${rowCount} 行`;
    byId('import-preview-table').innerHTML = cases.slice(0, 8).map((item, index) => {
      const input = item.question ?? item.input;
      const question = input && typeof input === 'object' ? input.text ?? JSON.stringify(input) : input;
      const tags = Array.isArray(item.tags) ? item.tags.join('、') : item.tags;
      const rowNumber = item.source_row_number ?? item.row_number ?? index + 2;
      return `<tr><td>${escapeHTML(rowNumber)}</td><td>${escapeHTML(item.id)}</td><td>${escapeHTML(question)}</td><td>${escapeHTML(item.expected)}</td><td>${escapeHTML(tags)}</td></tr>`;
    }).join('') || '<tr><td colspan="5">没有可导入的样本，请检查字段映射和失败行。</td></tr>';
    setFailureDownload(failures);
    updateSaveButton();
  }

  function renderDatasets(datasets) {
    const host = byId('imported-datasets');
    const list = Array.isArray(datasets) ? datasets : [];
    const sampleCount = list.reduce((total, item) => total + Number(item.imported_count || 0), 0);
    byId('dataset-import-status').textContent = `${list.length} 个数据集 · 共 ${sampleCount} 条样本`;
    if (!list.length) {
      host.innerHTML = '<p class="empty-inline">暂无导入数据集。上传 CSV 并确认保存后，可在这里载入评测。</p>';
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

  byId('csv-file').addEventListener('change', async (event) => {
    const requestId = ++state.fileRequestId;
    state.previewRequestId += 1;
    clearError();
    const file = event.target.files?.[0];
    state.csvText = '';
    state.preview = null;
    fillColumns([]);
    clearFailureLink();
    clearImportResult();
    byId('import-preview').hidden = true;
    byId('save-import-button').disabled = true;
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

  for (const id of ['id-column', 'question-column', 'expected-column', 'tags-column']) {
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
    if (!mappingIsComplete(mapping)) return showError('请选择不同的列对应问题、参考答案、样本标识和标签；样本标识与标签可以留空。');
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

  byId('save-import-button').addEventListener('click', async () => {
    clearError();
    if (!state.preview?.cases?.length) return showError('请先预览至少一条可导入样本。');
    const button = byId('save-import-button');
    button.disabled = true;
    byId('import-progress').hidden = false;
    byId('import-results').hidden = true;
    try {
      const response = await api('/api/dataset-import', {
        method: 'POST', body: JSON.stringify({ csv_text: state.csvText, mapping: mappingFromForm() }),
      });
      const imported = Number(response.imported_count || 0);
      const failed = Number(response.failed_count || 0);
      byId('import-result-title').textContent = '数据集已保存';
      byId('import-result-summary').textContent = `已保存 ${imported} 条样本${failed ? `，${failed} 行因数据不完整未导入` : ''}。载入工作台后可调整提示词并启动现有评测。`;
      byId('results-link').href = `/?dataset_import=${encodeURIComponent(response.dataset_id)}#setup`;
      byId('import-results').hidden = false;
      setFailureDownload(response.failed_rows || [], response.failed_csv_url || '');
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
