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
assert.equal(scoreStatus.textContent, '显示 3 / 6 个案例 · 得分 ≥50 ≤75（任一版本）');
assert.equal(inspectCase.value, 'min-bound', 'a still-visible selected case should remain selected');

visible = renderRange('90', '95', 'min-bound');
assert.deepEqual(visible, [], 'a valid range with no matching scores should show no options');
assert.match(scoreStatus.textContent, /显示 0 \/ 6 个案例/);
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
