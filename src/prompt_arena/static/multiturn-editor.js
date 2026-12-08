const multiturnEditorState = { savedCases: [], examples: [], currentCaseId: '', currentIsExample: false };
const multiturnEscape = (value) => String(value ?? '').replace(/[&<>"']/g, (character) => ({
  '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
})[character]);

async function multiturnRequest(path, options = {}) {
  const response = await fetch(path, {
    headers: { 'Content-Type': 'application/json' },
    ...options,
  });
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new Error(body.detail || body.error || `${response.status} ${response.statusText}`);
  }
  return response.json();
}

function conversationEditorReady() {
  return document.querySelector('#conversation-candidates .conversation-candidate');
}

function waitForConversationEditor() {
  if (conversationEditorReady()) return Promise.resolve();
  return new Promise((resolve) => {
    const observer = new MutationObserver(() => {
      if (!conversationEditorReady()) return;
      observer.disconnect();
      resolve();
    });
    observer.observe(document.querySelector('#conversation-workbench'), { childList: true, subtree: true });
  });
}

function currentCandidates() {
  return [...document.querySelectorAll('.conversation-candidate')].map((card, index) => ({
    name: card.querySelector('.conversation-candidate-name').value.trim() || `模型 ${index + 1}`,
    model: card.querySelector('.conversation-candidate-model').value.trim(),
  }));
}

function currentTurns() {
  return [...document.querySelectorAll('.conversation-turn')].map((card, index) => ({
    id: `turn-${index + 1}`,
    user: card.querySelector('.turn-user').value.trim(),
  }));
}

function syncSharedPrompt() {
  const systemPrompt = document.querySelector('#multiturn-system-prompt').value;
  document.querySelectorAll('.conversation-system-prompt').forEach((field) => { field.value = systemPrompt; });
}

function renderSampleOptions() {
  const select = document.querySelector('#multiturn-case-select');
  const saved = multiturnEditorState.savedCases.map((item) =>
    `<option value="saved:${multiturnEscape(item.id)}">${multiturnEscape(item.name || item.title || item.id)}</option>`);
  const examples = multiturnEditorState.examples.map((item) =>
    `<option value="example:${multiturnEscape(item.id)}">${multiturnEscape(item.name || item.title || item.id)}</option>`);
  select.innerHTML = `<option value="">选择样例…</option>${saved.length ? `<optgroup label="已保存样例">${saved.join('')}</optgroup>` : ''}${examples.length ? `<optgroup label="内置示例">${examples.join('')}</optgroup>` : ''}`;
}

function selectedSample() {
  const value = document.querySelector('#multiturn-case-select').value;
  if (!value) return null;
  const [kind, ...rest] = value.split(':');
  const id = rest.join(':');
  const cases = kind === 'saved' ? multiturnEditorState.savedCases : multiturnEditorState.examples;
  return cases.find((item) => item.id === id) || null;
}

function setSampleFields(sample) {
  const current = currentCandidates();
  document.querySelector('#multiturn-case-name').value = sample.name || sample.title || '';
  document.querySelector('#multiturn-case-tags').value = (sample.tags || []).join(', ');
  document.querySelector('#multiturn-system-prompt').value = sample.system_prompt || '';
  const candidates = current.length ? current : [{ name: '已配置模型', model: '' }];
  window.renderConversationEditor({
    candidates: candidates.map((candidate) => ({ ...candidate, system_prompt: sample.system_prompt || '' })),
    turns: (sample.turns || []).map((turn) => ({ user: turn.user || '', checks: [{ type: 'contains', value: '' }] })),
  });
  syncSharedPrompt();
  multiturnEditorState.currentCaseId = sample.id || '';
  multiturnEditorState.currentIsExample = document.querySelector('#multiturn-case-select').value.startsWith('example:');
}

function showMultiturnError(message) {
  const banner = document.querySelector('#conversation-error');
  banner.textContent = message;
  banner.hidden = false;
}

async function reloadMultiturnCases() {
  const [saved, examples] = await Promise.all([
    multiturnRequest('/api/multiturn-cases'),
    multiturnRequest('/api/multiturn-cases/examples'),
  ]);
  multiturnEditorState.savedCases = Array.isArray(saved) ? saved : saved.cases || [];
  multiturnEditorState.examples = Array.isArray(examples) ? examples : examples.examples || examples.cases || [];
  renderSampleOptions();
}

async function saveMultiturnCase() {
  const name = document.querySelector('#multiturn-case-name').value.trim();
  const systemPrompt = document.querySelector('#multiturn-system-prompt').value.trim();
  const turns = currentTurns();
  if (!name || !systemPrompt || !turns.length || turns.some((turn) => !turn.user)) {
    showMultiturnError('请填写样例名称、共同系统提示和至少一条完整的用户消息。');
    return;
  }
  const existingId = multiturnEditorState.currentIsExample ? '' : multiturnEditorState.currentCaseId;
  const caseId = existingId || `multiturn-${crypto.randomUUID()}`;
  const sample = {
    id: caseId,
    name,
    tags: [...new Set(document.querySelector('#multiturn-case-tags').value.split(',').map((tag) => tag.trim()).filter(Boolean))],
    case_type: 'multiturn',
    system_prompt: systemPrompt,
    turns,
  };
  const button = document.querySelector('#save-multiturn-case');
  button.disabled = true;
  try {
    const saved = await multiturnRequest('/api/multiturn-cases', { method: 'POST', body: JSON.stringify(sample) });
    multiturnEditorState.savedCases = multiturnEditorState.savedCases.filter((item) => item.id !== saved.id).concat(saved);
    multiturnEditorState.currentCaseId = saved.id;
    multiturnEditorState.currentIsExample = false;
    renderSampleOptions();
    document.querySelector('#multiturn-case-select').value = `saved:${saved.id}`;
    document.querySelector('#conversation-error').hidden = true;
    button.textContent = '已保存';
    window.setTimeout(() => { button.textContent = '保存样例'; }, 1200);
  } catch (error) {
    showMultiturnError(`无法保存样例：${error.message}`);
  } finally {
    button.disabled = false;
  }
}

function newMultiturnCase() {
  multiturnEditorState.currentCaseId = '';
  multiturnEditorState.currentIsExample = false;
  document.querySelector('#multiturn-case-select').value = '';
  document.querySelector('#multiturn-case-name').value = '';
  document.querySelector('#multiturn-case-tags').value = '';
  document.querySelector('#multiturn-system-prompt').value = '在整个对话中记住用户提供的信息，并使用后续更正更新相关内容。';
  const candidates = currentCandidates();
  window.renderConversationEditor({
    candidates: (candidates.length ? candidates : [{ name: '已配置模型', model: '' }])
      .map((candidate) => ({ ...candidate, system_prompt: document.querySelector('#multiturn-system-prompt').value })),
    turns: [{ user: '', checks: [{ type: 'contains', value: '' }] }],
  });
  syncSharedPrompt();
}

async function runMultiturnCase() {
  syncSharedPrompt();
  const name = document.querySelector('#multiturn-case-name').value.trim() || '多轮对话评测';
  const systemPrompt = document.querySelector('#multiturn-system-prompt').value.trim();
  const candidates = currentCandidates();
  const turns = currentTurns();
  if (!systemPrompt || !candidates.length || candidates.some((candidate) => !candidate.name) || !turns.length || turns.some((turn) => !turn.user)) {
    showMultiturnError('请填写共同系统提示，选择至少一个模型，并补全所有用户消息。');
    return;
  }
  const button = document.querySelector('#run-multiturn');
  button.disabled = true;
  document.querySelector('#conversation-error').hidden = true;
  document.querySelector('#conversation-progress').hidden = false;
  document.querySelector('#conversation-progress-label').textContent = `正在运行 ${candidates.length} 个模型，共 ${turns.length} 轮。正在等待实际回答…`;
  try {
    const result = await multiturnRequest('/api/conversation-runs', {
      method: 'POST',
      body: JSON.stringify({
        id: multiturnEditorState.currentCaseId,
        title: name,
        system_prompt: systemPrompt,
        turns,
        candidates: candidates.map((candidate) => ({ ...candidate, system_prompt: systemPrompt })),
      }),
    });
    window.setWorkflowMode('conversation');
    window.renderConversationResult(result);
    document.querySelector('#conversation-results').scrollIntoView({ behavior: 'smooth', block: 'start' });
  } catch (error) {
    showMultiturnError(`多轮评测未能完成：${error.message}`);
  } finally {
    button.disabled = false;
    document.querySelector('#conversation-progress').hidden = true;
  }
}

async function initializeMultiturnEditor() {
  document.querySelector('#conversation-workbench').classList.add('multiturn-editor-active');
  const legacyRunButton = document.querySelector('#run-conversation');
  if (legacyRunButton) legacyRunButton.hidden = true;
  await waitForConversationEditor();
  const candidates = document.querySelector('#conversation-candidates');
  new MutationObserver(() => {
    const prompt = candidates.querySelector('.conversation-system-prompt')?.value;
    if (prompt !== undefined && document.activeElement !== document.querySelector('#multiturn-system-prompt')) {
      document.querySelector('#multiturn-system-prompt').value = prompt;
    }
  }).observe(candidates, { childList: true });
  const initialPrompt = document.querySelector('.conversation-system-prompt')?.value || '';
  document.querySelector('#multiturn-system-prompt').value = initialPrompt;
  await reloadMultiturnCases();
  if (multiturnEditorState.examples.length) {
    const first = multiturnEditorState.examples[0];
    document.querySelector('#multiturn-case-select').value = `example:${first.id}`;
    setSampleFields(first);
  }
}

document.querySelector('#multiturn-system-prompt').addEventListener('input', syncSharedPrompt);
document.querySelector('#load-multiturn-case').addEventListener('click', () => {
  const sample = selectedSample();
  if (sample) setSampleFields(sample);
});
document.querySelector('#new-multiturn-case').addEventListener('click', newMultiturnCase);
document.querySelector('#save-multiturn-case').addEventListener('click', saveMultiturnCase);
document.querySelector('#run-multiturn').addEventListener('click', runMultiturnCase);

initializeMultiturnEditor().catch((error) => showMultiturnError(`无法载入多轮样例：${error.message}`));
