import shutil
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
NODE_HARNESS = r"""
const assert = require('node:assert/strict');
const vm = require('node:vm');
const source = require('node:fs').readFileSync(0, 'utf8');
const wiringStart = source.indexOf('\n$("#import-evaluation").addEventListener');
assert.notEqual(wiringStart, -1, 'comparison event wiring marker should exist');
const context = vm.createContext({assert, vm, URLSearchParams, location: {search: ''}});
vm.runInContext(source.slice(0, wiringStart), context);
vm.runInContext(process.argv[1], context);
"""


def run_node_assertions(assertions):
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is required to exercise the offline report exporter")

    source = (ROOT / "src/prompt_arena/static/experiment-compare.js").read_text(encoding="utf-8")
    result = subprocess.run(
        [node, "-e", NODE_HARNESS, assertions],
        input=source,
        text=True,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0, f"offline report assertions failed:\n{result.stdout}{result.stderr}"


def test_offline_report_sample_projection_excludes_run_configuration():
    run_node_assertions(r"""
const privateFields = {
  api_key: 'PRIVATE_API_KEY',
  headers: {Authorization: 'PRIVATE_AUTHORIZATION'},
  provider: 'PRIVATE_PROVIDER',
  config: {endpoint: 'PRIVATE_ENDPOINT'},
  raw_row: {response: 'PRIVATE_RAW_ROW'},
};
const baseline = {
  evaluation_id: 'run-before', variant_name: 'before', input: {text: 'question'},
  expected: '', response: '<img src=x onerror=alert(1)>', score: 0, passed: false,
  error: null, checks: [{type: 'exact', passed: false}],
  scoring_basis: [{type: 'exact', expected: 'answer'}],
  scoring_results_complete: false, failure_categories: ['content'], ...privateFields,
};
const candidate = {...baseline, evaluation_id: 'run-after', variant_name: 'after', score: 100, passed: true};
const result = reportSample({
  case_id: 'sample', status: '改进', score_delta: 100, pass_transition: '失败转通过',
  comparison_reason: 'comparable', comparability_reason: '两侧评分依据相同',
  score_comparable: true, tags: ['review'], baseline, candidate, ...privateFields,
});
const expectedSideFields = [
  'evaluation_id', 'variant_name', 'input', 'expected', 'response', 'score', 'passed',
  'error', 'checks', 'scoring_basis', 'scoring_results_complete', 'failure_categories',
].sort();
assert.deepEqual(Object.keys(result.baseline).sort(), expectedSideFields);
assert.deepEqual(Object.keys(result.candidate).sort(), expectedSideFields);
assert.equal(result.category, 'improvement');
assert.equal(result.baseline.score, 0);
assert.equal(result.baseline.passed, false);
assert.equal(result.baseline.expected, '');
assert.equal(result.baseline.scoring_results_complete, false);
assert.deepEqual(result.baseline.checks, baseline.checks);
assert.deepEqual(result.baseline.scoring_basis, baseline.scoring_basis);
assert.equal(result.comparison_reason, 'comparable');
assert.equal(result.comparability_reason, '两侧评分依据相同');
assert.equal(result.candidate.evaluation_id, 'run-after');
assert.equal(result.candidate.variant_name, 'after');
assert.doesNotMatch(JSON.stringify(result), /PRIVATE_/);
assert.equal(reportSample({case_id: 'candidate-only', candidate}).category, 'unmatched');
assert.equal(reportSample({case_id: 'baseline-only', baseline}).category, 'unmatched');
assert.equal(reportSample({case_id: 'candidate-only', candidate}).baseline, null);
assert.equal(reportSample({case_id: 'baseline-only', baseline}).candidate, null);
assert.equal(reportSample({baseline, candidate, score_comparable: false}).category, 'incomparable');
assert.equal(reportSample({baseline, candidate, status: '不可比较'}).category, 'incomparable');
""")


def test_offline_report_unmatched_rows_use_review_field_allowlist():
    run_node_assertions(r"""
const privateFields = {
  api_key: 'PRIVATE_API_KEY', headers: {Authorization: 'PRIVATE_AUTHORIZATION'},
  provider: 'PRIVATE_PROVIDER', config: {endpoint: 'PRIVATE_ENDPOINT'},
};
const row = {
  input: 'question', expected: false, response: '', model_response: 'model response',
  answer: 'answer', output: 'output', score: 0, passed: false, error: null,
  checks: [{passed: false}], scoring_basis: [{type: 'exact', expected: false}],
  failure_categories: [], tags: ['review'], ...privateFields,
};
const selected = selectedUnmatchedFields(row);
assert.deepEqual(Object.keys(selected).sort(), [
  'input', 'expected', 'response', 'model_response', 'answer', 'output', 'score',
  'passed', 'error', 'checks', 'scoring_basis', 'failure_categories', 'tags',
].sort());
assert.equal(selected.score, 0);
assert.equal(selected.passed, false);
assert.equal(selected.expected, false);
assert.equal(selected.response, '');
assert.doesNotMatch(JSON.stringify(selected), /PRIVATE_/);
const inherited = Object.create({response: 'PRIVATE_INHERITED', api_key: 'PRIVATE_INHERITED_KEY'});
inherited.input = 'own input';
assert.deepEqual(selectedUnmatchedFields(inherited), {input: 'own input'});
const fallback = selectedUnmatchedFields({case: {
  input: 'snapshot input', expected: 'snapshot expected', tags: ['snapshot'],
  checks: [{type: 'exact', expected: 'snapshot expected'}], ...privateFields,
}, ...privateFields});
assert.deepEqual(fallback, {
  input: 'snapshot input', expected: 'snapshot expected', tags: ['snapshot'],
  scoring_basis: [{type: 'exact', expected: 'snapshot expected'}],
});
assert.doesNotMatch(JSON.stringify(fallback), /PRIVATE_/);
for (const value of [null, undefined, 0, false, 'text', []]) {
  assert.deepEqual(selectedUnmatchedFields(value), {});
}
""")


def test_offline_report_download_respects_change_and_tag_scope():
    run_node_assertions(r"""
const controls = {'#change-filter': {value: 'score'}, '#tag-match': {value: 'all'}};
let captured;
let clicked = false;
globalThis.document = {
  querySelector: selector => controls[selector],
  createElement: tag => ({click() {clicked = true;}, remove() {}}),
  body: {append() {}},
};
globalThis.Blob = class {constructor(parts) {this.parts = parts;}};
globalThis.URL = {createObjectURL: () => 'blob:offline-report', revokeObjectURL() {}};
globalThis.setTimeout = callback => callback();
offlineReportHtml = payload => {captured = payload; return '<!doctype html>';};
const before = {evaluation_id: 'run-before', variant_name: 'before', response: 'before', score: 0, passed: false};
const after = {evaluation_id: 'run-after', variant_name: 'after', response: 'after', score: 100, passed: true};
const shared = {baseline: before, candidate: after, status: '改进', score_changed: true, tags: ['review', 'public']};
state.selectedTags = new Set(['review', 'public']);
state.comparison = {
  baseline: {id: 'run-before', variant: 'Before & A', api_key: 'PRIVATE_BASELINE_KEY'},
  candidate: {id: 'run-after', variant: 'After <B>', config: {headers: 'PRIVATE_HEADERS'}},
  dataset_id: 'review-dataset',
  samples: [
    {...shared, case_id: 'kept-score'},
    {...shared, case_id: 'other-change', score_changed: false},
    {...shared, case_id: 'private-tag', tags: ['private'], candidate: {...after, response: 'PRIVATE_UNSELECTED_SAMPLE'}},
    {...shared, case_id: 'incomparable', score_comparable: false, comparison_reason: 'scoring_basis_mismatch'},
    {...shared, case_id: 'candidate-only', baseline: null, score_changed: false, status: '新增'},
    {...shared, case_id: 'review-only', tags: ['review']},
  ],
  unmatched_records: [
    {side: 'candidate', row_index: 0, case_id: null, reason: 'missing_case_id', row: {response: 'visible raw', tags: ['review', 'public']}},
    {side: 'baseline', row_index: 1, case_id: null, reason: 'missing_case_id', row: {response: 'PRIVATE_UNSELECTED_RECORD', tags: ['private']}},
    {side: 'candidate', row_index: 2, case_id: null, reason: 'missing_case_id', row: {response: 'review-only raw', case: {tags: ['review']}}},
  ],
};
downloadOfflineReport();
assert.equal(clicked, true);
assert.deepEqual(captured.samples.map(sample => sample.case_id), ['kept-score']);
assert.deepEqual(captured.unmatched_records, []);
assert.equal(captured.scope.total, 1);
assert.equal(captured.scope.unmatched, 0);
assert.equal(captured.scope.unmatched_total, 3);
assert.deepEqual(captured.baseline, {id: 'run-before', variant: 'Before & A'});
assert.deepEqual(captured.candidate, {id: 'run-after', variant: 'After <B>'});
assert.match(captured.filters, /仅评分变化/);
assert.match(captured.filters, /标签全部匹配：review、public/);
assert.doesNotMatch(JSON.stringify(captured), /PRIVATE_/);
controls['#change-filter'].value = 'all';
downloadOfflineReport();
assert.deepEqual(captured.samples.map(sample => sample.case_id), [
  'kept-score', 'other-change', 'incomparable', 'candidate-only',
]);
assert.equal(captured.unmatched_records.length, 1);
assert.equal(captured.unmatched_records[0].fields.response, 'visible raw');
assert.equal(captured.unmatched_records[0].evaluation_id, 'run-after');
assert.equal(captured.unmatched_records[0].variant_name, 'After <B>');
assert.equal(captured.scope.aligned, 4);
assert.equal(captured.scope.aligned_total, 6);
assert.equal(captured.scope.one_sided, 1);
assert.equal(captured.scope.total, 5);
assert.deepEqual(captured.category_counts, {improvement: 2, regression: 0, unchanged: 0, incomparable: 1, unmatched: 2});
assert.doesNotMatch(JSON.stringify(captured), /PRIVATE_/);
controls['#tag-match'].value = 'any';
downloadOfflineReport();
assert.equal(captured.samples.length, 5);
assert.equal(captured.unmatched_records.length, 2);
assert.equal(captured.scope.total, 7);
assert.match(captured.filters, /标签任一匹配/);
assert.doesNotMatch(JSON.stringify(captured), /PRIVATE_/);
state.selectedTags.clear();
downloadOfflineReport();
assert.equal(captured.samples.length, 6);
assert.equal(captured.unmatched_records.length, 3);
assert.equal(captured.scope.total, 9);
assert.match(captured.filters, /未按标签筛选/);
""")


def test_offline_report_inline_json_cannot_end_script_element():
    run_node_assertions(r"""
const payload = {response: '</script><script>globalThis.executed=true</script>', input: '<>&\u2028\u2029'};
payload.input += String.fromCharCode(0x2028, 0x2029);
const encoded = safeInlineJson(payload);
assert.doesNotMatch(encoded, /[<>&\u2028\u2029]/u);
assert.deepEqual(JSON.parse(encoded), payload);
const html = offlineReportHtml(payload);
const scripts = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)];
assert.equal(scripts.length, 1);
const embedded = scripts[0][1].match(/^const reportData = (.*);$/m)[1];
assert.deepEqual(JSON.parse(embedded), payload);
assert.doesNotMatch(html, /<script[^>]+src=/i);
assert.doesNotMatch(html, /<link[^>]+href=/i);
""")


def test_offline_report_renderer_keeps_one_sided_samples_and_missing_fields():
    run_node_assertions(r"""
class TextElement {
  constructor(tag) {this.tagName = tag; this.children = []; this.dataset = {}; this.textContent = ''; this.value = '';}
  append(...children) {this.children.push(...children);}
  replaceChildren(...children) {this.children = children;}
  addEventListener() {}
  set innerHTML(value) {throw new Error('review data must never use innerHTML');}
}
const hosts = Object.fromEntries(['report-meta', 'scope-counts', 'counts', 'category-filter', 'visible-count', 'records']
  .map(identifier => [identifier, new TextElement('div')]));
hosts['category-filter'].value = 'all';
const hostile = '<svg onload="globalThis.executed=true"></svg><img src="https://example.invalid/probe">';
const payload = {
  baseline: {id: 'run-before', variant: 'before'}, candidate: {id: 'run-after', variant: 'after'},
  dataset_id: 'review-dataset', filters: '全部样本',
  scope: {aligned: 2, aligned_total: 2, one_sided: 1, unmatched: 1, unmatched_total: 1, total: 3},
  category_counts: {improvement: 0, regression: 0, unchanged: 0, incomparable: 1, unmatched: 2},
  samples: [
    reportSample({case_id: 'incomparable', status: '不可比较', comparison_reason: 'scoring_basis_mismatch',
      baseline: {evaluation_id: 'run-before', variant_name: 'before', response: hostile, score: 0, passed: false,
        checks: [{passed: false}], scoring_basis: [{type: 'exact', expected: 'answer'}]}, candidate: {}}),
    reportSample({case_id: 'candidate-only', candidate: {response: 'candidate-only response'}}),
  ],
  unmatched_records: [{category: 'unmatched', case_id: null, side: '候选', reason: 'missing_case_id', fields: {score: 0, passed: false}}],
};
const script = [...offlineReportHtml(payload).matchAll(/<script>([\s\S]*?)<\/script>/g)][0][1];
const renderContext = vm.createContext({document: {
  createElement: tag => new TextElement(tag), getElementById: identifier => hosts[identifier],
}});
vm.runInContext(script, renderContext);
const contents = element => element.textContent + element.children.map(contents).join('\n');
assert.equal(renderContext.executed, undefined);
assert.equal(hosts.records.children.length, 3);
const incomparableCard = hosts.records.children.find(card => card.dataset.caseId === 'incomparable');
const oneSidedCard = hosts.records.children.find(card => card.dataset.caseId === 'candidate-only');
assert.equal(oneSidedCard.dataset.recordType, 'sample');
assert.match(contents(oneSidedCard), /candidate-only response/);
assert.match(contents(oneSidedCard), /此实验未运行该样本/);
assert.ok(contents(incomparableCard).includes(hostile));
assert.match(contents(incomparableCard), /scoring_basis_mismatch/);
assert.match(contents(incomparableCard), /run-before/);
assert.match(contents(incomparableCard), /评分依据/);
assert.match(contents(incomparableCard), /未通过/);
assert.match(contents(incomparableCard), /未记录/);
assert.match(contents(hosts['report-meta']), /before → after/);
assert.equal(vm.runInContext('text(0)', renderContext), '0');
assert.equal(vm.runInContext('text(false)', renderContext), 'false');
assert.equal(vm.runInContext('text(undefined)', renderContext), '未记录');
assert.equal(vm.runInContext('text(null)', renderContext), '未记录');
assert.equal(vm.runInContext('text("")', renderContext), '未记录');
hosts['category-filter'].value = 'unmatched';
vm.runInContext('renderRecords()', renderContext);
assert.equal(hosts.records.children.length, 2);
assert.deepEqual(hosts.records.children.map(card => card.dataset.recordType), ['sample', 'unmatched_record']);
assert.doesNotMatch(contents(hosts.records), /NaN|undefined/);
hosts['category-filter'].value = 'incomparable';
vm.runInContext('renderRecords()', renderContext);
assert.equal(hosts.records.children.length, 1);
assert.equal(hosts.records.children[0].dataset.caseId, 'incomparable');
hosts['category-filter'].value = 'improvement';
vm.runInContext('renderRecords()', renderContext);
assert.match(contents(hosts.records), /没有符合筛选条件的记录/);
""")
