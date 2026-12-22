import shutil
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]


NODE_HARNESS = r"""
const assert = require('node:assert/strict');
const vm = require('node:vm');

const source = require('node:fs').readFileSync(0, 'utf8');
const wiringStart = source.indexOf("$('#load-evaluation').addEventListener");
assert.notEqual(wiringStart, -1, 'app event wiring marker should exist');

class ElementStub {
  constructor() {
    this.value = '';
    this.textContent = '';
    this.disabled = false;
    this.checked = false;
    this.hidden = false;
    this.dataset = {};
    this.href = '';
    this._innerHTML = '';
  }

  get innerHTML() {
    return this._innerHTML;
  }

  set innerHTML(value) {
    this._innerHTML = value;
    const options = [...value.matchAll(/<option value="([^"]*)">/g)].map((match) => match[1]);
    if (options.length && !options.includes(this.value)) this.value = options[0];
    if (!options.length) this.value = '';
  }

  querySelector() {
    return null;
  }

  querySelectorAll() {
    return [];
  }

  addEventListener() {}

  replaceChildren() {
    this.innerHTML = '';
  }
}

const elements = new Map();
const selectors = [
  '#inspect-case', '#inspect-score-min', '#inspect-score-max', '#inspect-failures',
  '#inspect-tag-filter', '#inspect-tag-match', '#inspect-tag-filter-clear',
  '#inspect-tag-filter-status', '#download-evaluation-jsonl-link',
  '#download-evaluation-csv-link', '#answer-grid', '#inspect-context',
  '#inspect-review-note', '#review-queue-variant-a', '#review-queue-variant-b',
  '#review-queue-note', '#add-review-case', '#review-queue-status',
  '#low-score-threshold', '#failed-case-export-variant', '#low-score-case-count',
  '#download-low-score-cases', '#low-score-case-list', '#low-score-export-empty', '#low-score-export-status',
];
for (const selector of selectors) elements.set(selector, new ElementStub());

const context = vm.createContext({
  URLSearchParams,
  document: {
    querySelector: (selector) => {
      if (!elements.has(selector)) elements.set(selector, new ElementStub());
      return elements.get(selector);
    },
  },
});
vm.runInContext(source.slice(0, wiringStart), context);
vm.runInContext(`
  updateReviewQueueControls = () => {};
  renderManualReviewConclusion = () => {};
  renderCasePromptTrial = () => {};
  loadSampleReviewNote = () => {};
`, context);

const makeRow = (caseId, checks, response, extra = {}) => ({
  case_id: caseId,
  case: { id: caseId, input: { text: 'What is <2 + 2>?' }, expected: '4' },
  input: { text: 'What is <2 + 2>?' },
  expected: '4',
  response,
  checks,
  ...extra,
});
const evaluation = {
  id: 'evaluation-1',
  variants: [
    {
      name: '基准版', model: '模型甲',
      rows: [
        makeRow('min-bound', [{ passed: true }, { passed: false }], '<answer>4</answer>', { prompt: 'Return only the answer' }),
        makeRow('max-bound', [{ passed: false }, { passed: false }], 'wrong'),
        makeRow('in-range', [{ passed: true }, { passed: false }, { passed: true }, { passed: false }, { passed: true }], '3'),
        makeRow('below-range', [{ passed: false }, { passed: false }], 'low'),
        makeRow('above-range', Array.from({ length: 100 }, (_, index) => ({ passed: index < 76 })), 'high'),
        makeRow('unscored', [{ passed: 'true' }], 'unscored'),
        makeRow('error-only', [{ passed: false }], '', { error: 'provider failed' }),
      ],
    },
    {
      name: '候选版', model: '模型乙',
      rows: [
        makeRow('min-bound', [{ passed: true }, { passed: true }], '&lt;also escaped&gt;'),
        makeRow('max-bound', [{ passed: true }, { passed: true }, { passed: true }, { passed: false }], '75%'),
        makeRow('in-range', [{ passed: true }, { passed: false }, { passed: true }, { passed: false }, { passed: true }], '3'),
        makeRow('below-range', [{ passed: false }, { passed: false }], 'low'),
        makeRow('above-range', [{ passed: true }, { passed: true }], 'high'),
        makeRow('unscored', [{ passed: null }], 'unscored'),
        makeRow('error-only', [{ passed: false }], '', { error: 'provider failed' }),
      ],
    },
  ],
};

context.evaluation = evaluation;
vm.runInContext(`
  state.result = evaluation;
  state.cases = [
    { id: 'min-bound', name: '最低边界' },
    { id: 'max-bound', name: '最高边界' },
    { id: 'in-range', name: '范围内' },
    { id: 'below-range', name: '低于范围' },
    { id: 'above-range', name: '高于范围' },
    { id: 'unscored', name: '未评分' },
    { id: 'error-only', name: '调用错误' },
  ];
  state.inspectTagFilter.clear();
  state.inspectTagMatch = 'any';
`, context);

const inspectCase = elements.get('#inspect-case');
const minimum = elements.get('#inspect-score-min');
const maximum = elements.get('#inspect-score-max');
const scoreStatus = elements.get('#inspect-tag-filter-status');
const answerGrid = elements.get('#answer-grid');
const inspectContext = elements.get('#inspect-context');

const renderRange = (minimumValue, maximumValue, selected = '') => {
  minimum.value = minimumValue;
  maximum.value = maximumValue;
  inspectCase.value = selected;
  vm.runInContext('renderInspectCases()', context);
  return [...inspectCase.innerHTML.matchAll(/<option value="([^"]*)">/g)].map((match) => match[1]);
};

let visible = renderRange('50', '75', 'min-bound');
assert.deepEqual(visible, ['min-bound', 'max-bound', 'in-range'], 'score bounds are inclusive and any variant may match');
assert.equal(scoreStatus.textContent, '显示 3 / 7 个案例 · 得分 ≥50 ≤75（任一版本）');
assert.equal(inspectCase.value, 'min-bound', 'a still-visible selected case should remain selected');

visible = renderRange('90', '95', 'min-bound');
assert.deepEqual(visible, [], 'a valid range with no matching scores should show no options');
assert.match(scoreStatus.textContent, /显示 0 \/ 7 个案例/);
assert.match(answerGrid.innerHTML, /没有符合当前筛选条件的案例。/);
assert.equal(inspectCase.disabled, true);

visible = renderRange('75', '50');
assert.deepEqual(visible, [], 'reversed score bounds should not match cases');
assert.match(scoreStatus.textContent, /得分范围无效/);
visible = renderRange('', '101');
assert.deepEqual(visible, [], 'score bounds above 100 should not match cases');
assert.match(scoreStatus.textContent, /得分范围无效/);

renderRange('', '', 'min-bound');
assert.ok(inspectContext.innerHTML.includes('What is &lt;2 + 2&gt;?'), 'answer view should show escaped case input');
assert.ok(inspectContext.innerHTML.includes('<strong>输入</strong>'), 'answer view should label full input');
assert.ok(inspectContext.innerHTML.includes('<strong>预期结果</strong>'), 'answer view should label expected output');
assert.ok(inspectContext.innerHTML.includes('&quot;4&quot;'), 'answer view should show expected output content');
assert.ok(answerGrid.innerHTML.includes('&lt;answer&gt;4&lt;/answer&gt;'), 'answer output should be escaped and shown');
assert.ok(answerGrid.innerHTML.includes('得分：50.0 / 100'), 'answer card should display calculated score');
assert.ok(answerGrid.innerHTML.includes('得分：100.0 / 100'), 'answer card should display full score');
assert.ok(answerGrid.innerHTML.includes('Return only the answer'), 'answer card should show the prompt used');

renderRange('', '', 'unscored');
assert.ok(answerGrid.innerHTML.includes('得分：未评分'), 'answer card should label versions without boolean checks as unscored');

const lowScoreThreshold = elements.get('#low-score-threshold');
const lowScoreCount = elements.get('#low-score-case-count');
const lowScoreButton = elements.get('#download-low-score-cases');
const lowScoreList = elements.get('#low-score-case-list');
const lowScoreEmpty = elements.get('#low-score-export-empty');
const lowScoreStatus = elements.get('#low-score-export-status');
const exportVariant = elements.get('#failed-case-export-variant');
lowScoreThreshold.value = '50';
exportVariant.value = '';
vm.runInContext('updateLowScoreExport()', context);
assert.equal(lowScoreCount.textContent, '3', 'low-score export uses inclusive bounds and deduplicates cases across variants');
assert.equal(lowScoreButton.disabled, false);
assert.equal(lowScoreEmpty.hidden, true);
assert.match(lowScoreList.innerHTML, /min-bound/, 'the preview includes cases exactly at the threshold');
assert.match(lowScoreList.innerHTML, /基准版：50%/, 'the preview shows the score and variant that met the threshold');
assert.doesNotMatch(lowScoreList.innerHTML, /unscored|error-only/, 'the preview excludes unscored rows and execution errors');
assert.deepEqual(
  JSON.parse(vm.runInContext('JSON.stringify(lowScoreCaseRecords().map((item) => item.id))', context)),
  ['min-bound', 'max-bound', 'below-range'],
  'any selected variant may put a case at or below the threshold, but provider errors and unscored rows are excluded',
);

exportVariant.value = '候选版';
vm.runInContext('updateFailedCaseExport()', context);
assert.equal(lowScoreCount.textContent, '1', 'changing the selected variant refreshes the low-score count');
lowScoreThreshold.value = '75';
vm.runInContext('updateLowScoreExport()', context);
assert.deepEqual(
  JSON.parse(vm.runInContext('JSON.stringify(lowScoreCaseRecords().map((item) => item.id))', context)),
  ['max-bound', 'in-range', 'below-range'],
  'selecting a variant restricts matching to that variant',
);
assert.equal(lowScoreCount.textContent, '3');

exportVariant.value = '';
lowScoreThreshold.value = '0';
vm.runInContext('updateLowScoreExport()', context);
assert.match(lowScoreList.innerHTML, /max-bound/);
assert.match(lowScoreList.innerHTML, /基准版：0%/, 'the preview includes cases exactly at the zero threshold');
assert.deepEqual(
  JSON.parse(vm.runInContext('JSON.stringify(lowScoreCaseRecords().map((item) => item.id))', context)),
  ['max-bound', 'below-range'],
  'zero-score rows match the inclusive zero threshold',
);

lowScoreThreshold.value = '101';
vm.runInContext('updateLowScoreExport()', context);
assert.equal(lowScoreCount.textContent, '—', 'out-of-range thresholds should be rejected');
assert.equal(lowScoreButton.disabled, true);
assert.match(lowScoreStatus.textContent, /有效阈值/);

lowScoreThreshold.value = '60';
vm.runInContext('updateLowScoreExport()', context);
assert.deepEqual(
  JSON.parse(vm.runInContext('JSON.stringify(lowScoreCaseRecords().map((item) => item.id))', context)),
  ['min-bound', 'max-bound', 'in-range', 'below-range'],
  'download selection uses matching original case snapshots',
);

lowScoreThreshold.value = '0';
evaluation.variants.forEach((variant) => {
  variant.rows = variant.rows.filter((row) => row.case_id === 'above-range');
});
vm.runInContext('updateLowScoreExport()', context);
assert.equal(lowScoreCount.textContent, '0');
assert.equal(lowScoreButton.disabled, true);
assert.equal(lowScoreEmpty.hidden, false, 'empty matches are called out clearly');
assert.equal(lowScoreList.innerHTML, '', 'the preview is cleared when no cases match');
assert.equal(lowScoreStatus.textContent, '', 'the empty-state message is shown instead of an export status');

const invalidLowScoreRow = evaluation.variants[0].rows[0];
invalidLowScoreRow.checks = [{ passed: false }];
invalidLowScoreRow.case.id = 'mismatched-snapshot';
vm.runInContext('updateLowScoreExport()', context);
assert.equal(lowScoreCount.textContent, '0', 'invalid low-score snapshots do not count as exportable cases');
assert.equal(lowScoreButton.disabled, true, 'invalid low-score snapshots disable export');
assert.equal(lowScoreEmpty.hidden, true, 'invalid snapshots do not show the ordinary no-match message');
assert.match(lowScoreStatus.textContent, /格式无效或快照不一致/);
assert.equal(lowScoreList.innerHTML, '', 'invalid snapshot previews are cleared');

invalidLowScoreRow.case.id = invalidLowScoreRow.case_id;
vm.runInContext('updateLowScoreExport()', context);
assert.equal(lowScoreCount.textContent, '1', 'a repaired snapshot becomes exportable again');
assert.equal(lowScoreButton.disabled, false);
assert.equal(lowScoreEmpty.hidden, true);
assert.equal(lowScoreStatus.textContent, '');
"""


def test_eval_case_score_filter_and_answer_display_contract():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is required to exercise the app renderer")

    source = (ROOT / "src/prompt_arena/static/app.js").read_text(encoding="utf-8")
    result = subprocess.run(
        [node, "-e", NODE_HARNESS],
        input=source,
        text=True,
        capture_output=True,
        check=False,
    )

    assert result.returncode == 0, f"app renderer assertions failed:\n{result.stdout}{result.stderr}"
    html = (ROOT / "src/prompt_arena/static/index.html").read_text(encoding="utf-8")
    assert "当前阈值没有匹配的已评分案例；未评分案例不会导出。" in html
