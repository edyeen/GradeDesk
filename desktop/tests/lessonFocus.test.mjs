import test from 'node:test';
import assert from 'node:assert/strict';
import { answerDistribution, focusOrder } from '../src/lessonFocus.ts';

const item = (id, ordinal, wrong, partial = 0, reviewed = 12) =>
  ({ id, ordinal, label: '1', page: 1, reviewed, wrong, partial, pending: 20 - reviewed });

test('同号题分开排序，未核不算错，保留原卷顺序和对象', () => {
  const items = [
    item('a', 1, 0, 0), item('b', 2, 3), item('c', 3, 5),
    item('d', 4, 2, 4), item('e', 5, 0, 4), item('f', 6, 0, 0, 0),
    item('g', 7, 3), item('h', 8, 3, 1),
  ];
  const original = structuredClone(items);
  const result = focusOrder(items);
  assert.deepEqual(result.map(q => q.id), ['c','h','b','g','d','e']);
  assert.equal(result[0], items[2]);
  assert.deepEqual(items, original);
  assert.deepEqual(focusOrder([]), []);
  assert.deepEqual(focusOrder([item('no', 1, 4, 1, 0)]), []);
});

test('正确项热门不当错选，错答并列保留，未答只计一次', () => {
  const counts = {A:6, B:2, C:2, D:0, 未答:1, 不明:1};
  const q = {...item('a', 1, 6), blank:1, choice_counts:counts, wrong_choices:{B:2,C:2}};
  const result = answerDistribution(q);
  assert.deepEqual(result.frequent, ['B','C']);
  assert.equal(result.highest, 2);
  assert.equal(result.answeredWrong, 5);
  assert.equal(result.blank, 1);
  assert.equal(result.unknown, 1);
  assert.equal(result.options.length, 4);
  assert.equal(result.options[0].wrong, 0);
  assert.equal(answerDistribution({...q,wrong_choices:{}}).highest, 0);
});

test('填空、全对与旧记录无选项统计也能显示，不伪造错选', () => {
  const q = {...item('a', 1, 4), blank:3};
  assert.equal(answerDistribution(q).answeredWrong, 1);
  assert.deepEqual(answerDistribution(q).options, []);
  assert.deepEqual(answerDistribution({...q,choice_counts:{A:3,B:4}}).frequent, []);
  assert.equal(answerDistribution(item('b',2,0)).blank, 0);
  assert.deepEqual(focusOrder([item('no',1,0)]),[]);
});

test('多选题把参考项与最常混入的其他选项分开，仍保留实际作答的全部计数', () => {
  const base = {...item('a', 1, 5), choice_counts: {A:9,B:8,C:3,D:1},
    reference_choices: ['A','B'], wrong_choices: {A:5,B:1,C:3,D:1}};
  const result = answerDistribution(base);
  assert.deepEqual(result.frequent, ['C']);
  assert.equal(result.highest, 3);
  assert.equal(result.hasReference, true);
  assert.deepEqual(result.options[0], {key:'A', count:9, wrong:5, reference:true});
  assert.deepEqual(answerDistribution({...base,wrong_choices:{A:4,B:1}}).frequent, []);
  assert.equal(answerDistribution({...base,reference_choices:[]}).hasReference, false);
});
