import { test } from 'node:test';
import assert from 'node:assert/strict';
import { afterConfirmation, answerStatus, dotPosition, labelTop, visibleQuestions } from '../src/answerReview.ts';
import { previewSingle } from '../src/questionBoxEdit.ts';
import { translated } from '../src/questionSelection.ts';

const items = [
  { id: 'z', page: 1, group: '一', label: '1', answer: 'ABC' },
  { id: 'a', page: 1, group: '一', label: '2', answer: 'B', confirmed: true },
  { id: 'x', page: 2, group: '二', label: '1', answer: 'Abc', needs_context: true },
  { id: 'w', page: 2, group: '二', label: '2', answer: 'D', needs_context: true },
];
const saved = (id, rows = items) => rows.map(q =>
  q.id === id ? { ...q, confirmed: true, needs_context: false, answer: '新答案' } : q);

test('按显示顺序前进，全部包含已确认题，未确认筛选跳过已确认并跨页到同号题', () => {
  const updated = saved('z');
  assert.equal(afterConfirmation(items, 'z', updated, 'all', '').id, 'a');
  const pending = visibleQuestions(items, 'pending', '');
  assert.deepEqual(pending.map(q => q.id), ['z', 'x', 'w']);
  const next = afterConfirmation(pending, 'z', updated, 'pending', '');
  assert.equal(next.id, 'x');
  assert.equal(next.page, 2);
  assert.equal(afterConfirmation(pending, 'z', saved('x', updated), 'pending', '').id, 'w');
});

test('搜索、缺资料和待核号筛选按保存前顺序定位，移出当前项不跳过后继', () => {
  const search = visibleQuestions(items, 'all', ' AbC ');
  assert.equal(afterConfirmation(search, 'z', saved('z').reverse(), 'all', 'abc').id, 'x');
  const context = visibleQuestions(items, 'context', '');
  assert.equal(afterConfirmation(context, 'x', saved('x'), 'context', '').id, 'w');
  assert.deepEqual(visibleQuestions(items, 'pending', '二·1'), [items[2]]);
  const pending = { ...items[0], card_number_pending: true };
  assert.deepEqual(visibleQuestions([pending, ...items], 'numbers', ''), [pending]);
});

test('确认末项时保留仍可见的本题，移出筛选后转到首个剩余项，全部完成清空选择', () => {
  const pending = visibleQuestions(items, 'pending', '');
  assert.equal(afterConfirmation(items, 'w', saved('w'), 'all', ''), undefined);
  assert.equal(afterConfirmation(pending, 'w', saved('w'), 'pending', '').id, 'z');
  assert.equal(afterConfirmation([items[0]], 'z', saved('z', items.slice(0, 2)), 'pending', ''), null);
});

test('校验失败、返回未确认、题目消失或提交题已在筛选外时不推进', () => {
  assert.equal(afterConfirmation(items, 'z', items, 'all', ''), undefined);
  assert.equal(afterConfirmation(items, 'z', items.slice(1), 'all', ''), undefined);
  assert.equal(afterConfirmation(items.slice(1), 'z', saved('z'), 'all', ''), undefined);
});

test('答案颜色独立于提醒、缺资料、待核号，确认状态来自已保存题单', () => {
  assert.equal(answerStatus(items[0]).color, 'bg-orange-500');
  assert.equal(answerStatus(items[2]).label, '答案未确认 · 缺资料');
  assert.equal(answerStatus({ card_number_pending: true }).label, '答案未确认 · 待核号');
  const reviewed = answerStatus({ confirmed: true, review_note: '请检查' });
  assert.equal(reviewed.color, 'bg-emerald-600');
  assert.equal(reviewed.label, '答案已确认 · 模型提醒');
});

test('状态点跟随书写框拖移、缩放和批量预览，单独调整题号框不影响状态点', () => {
  const q = { ...items[1], write_box: [.1, .25, .5, .5], number_bbox: [.01, .25, .08, .5] };
  const start = dotPosition(q.write_box);
  const shifted = translated(q, { x: .25, y: .25 });
  assert.equal(answerStatus(shifted).color, answerStatus(q).color);
  assert.match(dotPosition(shifted.write_box).left, /75%/);
  assert.match(dotPosition(shifted.write_box).top, /50%/);
  const resized = previewSingle(q, 'write_box', [.1, .25, 1, .5]);
  assert.match(dotPosition(resized.write_box).left, /100%,/);
  assert.deepEqual(dotPosition(previewSingle(q, 'number_bbox', [.1, 0, .2, .1]).write_box), start);
});

test('密集小框给圆点和手柄留出间距，单独的题号框保持原有标签位置', () => {
  const small = { write_box: [.02, .1, .05, .11] };
  assert.match(dotPosition(small.write_box).top, /11% - 14px/);
  assert.match(labelTop(small), /11% - 20px/);
  assert.equal(labelTop({ number_bbox: small.write_box }), '10%');
  assert.equal(labelTop({}), undefined);
});
