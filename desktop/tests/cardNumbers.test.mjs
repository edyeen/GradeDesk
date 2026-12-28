import test from 'node:test';
import assert from 'node:assert/strict';
import { cardNumberSummary, numberAction, numberConfirmation, numberReason, pendingNumbers, questionTitle, redetectRequest, cardRetryAction } from '../src/cardNumbers.ts';

const old = { id: 'old', label: '1', page: 1, confirmed: false };
const pending = { id: 'second', label: '2', page: 2, confirmed: true, card_number_pending: true,
  card_number_note: '印刷题号不清', card_number_source: 'sample' };
const sheet = { layout_token: 'layout-v1', items: [old, pending], layout_approved: false };

const groups = [
  ['一', 5, '填空'], ['二·任务一', 4, 'AB'], ['二·任务二', 6, '填空'],
  ['三·任务一', 4, 'ABCD'], ['三·任务二', 3, 'AB'],
];
const cards = groups.flatMap(([group, length, type], index) =>
  Array.from({ length }, (_, i) => ({
    id: `q-${index}-${i}`, group, label: String(i + 1), type, page: index < 3 ? 1 : 2,
    answer: '', card_number_pending: index === 4,
  })));

test('五组 22 题由组名和小题号区分，重复小题号不重新编号', () => {
  assert.equal(cards.length, 22);
  assert.equal(new Set(cards.map(questionTitle)).size, 22);
  assert.deepEqual(cards.filter(q => q.label === '1').map(questionTitle),
    ['一·1', '二·任务一·1', '二·任务二·1', '三·任务一·1', '三·任务二·1']);
  assert.equal(questionTitle({ group: '二·任务一', label: '二·任务一·1' }), '二·任务一·1');
  assert.equal(questionTitle(old), '1');
});

test('部分待核时两种试题和电子答案可匹配，示范卡与粘贴仍须完整核号', () => {
  const summary = cardNumberSummary(cards);
  assert.deepEqual(summary, { pending: 3, ready: 19, grouped: true, answered: false });
  for (const choice of ['blank', 'student', 'key']) assert.equal(numberAction(choice, summary), 'partial');
  for (const choice of ['demo', 'paste']) assert.equal(numberAction(choice, summary), 'blocked');
});

test('剩余空题全部待核时先跳转核号，已解、已确认题均不计入空题', () => {
  const partial = cards.map((q, i) => ({ ...q, answer: i < 18 ? 'A' : '', confirmed: i === 18 }));
  for (const choice of ['blank', 'student', 'key']) {
    assert.equal(numberAction(choice, cardNumberSummary(partial)), 'review');
    assert.equal(numberAction(choice, cardNumberSummary(cards.map(q => ({ ...q, card_number_pending: true })))), 'review');
    assert.equal(numberAction(choice, null), 'review');
    assert.equal(numberAction(choice, undefined), 'loading');
  }
  const checked = partial.map(q => ({ ...q, card_number_pending: false }));
  assert.deepEqual(cardNumberSummary(checked), { pending: 0, ready: 3, grouped: true, answered: true });
  for (const choice of ['blank', 'student', 'key', 'demo', 'paste']) {
    assert.equal(numberAction(choice, cardNumberSummary(checked)), 'match');
  }
});

test('无分组的旧卡交由服务端提示，混合卡不把无分组题计为可匹配', () => {
  for (const count of [20, 21]) {
    const legacy = cards.slice(0, count).map(q => ({ ...q, group: ' ' }));
    const summary = cardNumberSummary(legacy);
    assert.equal(summary.ready, 0);
    for (const choice of ['blank', 'student', 'key']) assert.equal(numberAction(choice, summary), 'legacy');
    for (const choice of ['demo', 'paste']) assert.equal(numberAction(choice, summary), 'blocked');
    assert.equal(numberAction('blank', cardNumberSummary([...legacy, cards.at(-1)])), 'review');
  }
});

test('旧服务端没有候选来源时仅允许未答未批的待核号卡重新定位', () => {
  const summary = cardNumberSummary(cards);
  assert.deepEqual(redetectRequest(summary, 'current', 0, false), { layout_token: 'current' });
  assert.equal(redetectRequest(summary, 'current', 1, false), null);
  assert.equal(redetectRequest(summary, 'current', 0, true), null);
  assert.equal(redetectRequest(summary, '', 0, false), null);
  assert.equal(redetectRequest(undefined, 'current', 0, false), null);
  for (const items of [[old], [...cards, { answer: 'A' }], [...cards, { confirmed: true }]]) {
    assert.equal(redetectRequest(cardNumberSummary(items), 'current', 0, false), null);
  }
});

test('已填12题、待核7题时可以重新定位并解题，也可单独换模型重解', () => {
  const qs = cards.slice(0,19).map((q,i) => ({...q, answer:i<12?'A':'', card_number_pending:i>=12}));
  const summary = cardNumberSummary(qs);
  const mode = numberAction('blank',summary);
  assert.equal(mode,'review');
  assert.deepEqual(redetectRequest(summary,'current',0,false,true),{layout_token:'current'});
  assert.equal(redetectRequest(summary,'current',0,false,false),null);
  assert.equal(redetectRequest(summary,'current',1,false,true),null);
  assert.deepEqual(cardRetryAction(mode,true,12,false,0),{primary:'locate_solve',solve:true,combined:false});
  assert.equal(cardRetryAction('match',true,0,true,0).primary,'locate_solve');
  assert.equal(cardRetryAction('match',true,22,false,0).primary,'solve');
  assert.equal(cardRetryAction('review',false,12,false,0).primary,'solve');
  assert.equal(cardRetryAction('partial',true,12,false,3).primary,undefined);
});

test('待核号跨页统计，独立于答案确认状态，显示服务端原因或核对提示', () => {
  assert.deepEqual(pendingNumbers(sheet.items), [pending]);
  assert.equal(numberReason(pending), '印刷题号不清');
  assert.match(numberReason({ ...pending, card_number_note: ' ' }), /印刷题号.*漏题.*错号.*示例/);
  assert.equal(numberReason(old), '');
});

test('未保存修改、缺少版面标记和没有待核号的旧项目均不发核号请求', () => {
  assert.equal(numberConfirmation(null, false), null);
  assert.equal(numberConfirmation(sheet, true), null);
  assert.equal(numberConfirmation({ ...sheet, layout_token: '' }, false), null);
  assert.equal(numberConfirmation({ ...sheet, items: [old] }, false), null);
  assert.equal(numberConfirmation({ ...sheet, items: [{ ...pending, card_number_pending: false }] }, false), null);
});

test('核号只提交最后保存的版面标记，不带答案、题框或单题确认操作', () => {
  const saved = { ...sheet, layout_token: 'layout-v2', items: [{ ...pending, label: '3' }] };
  assert.deepEqual(numberConfirmation(saved, false), { layout_token: 'layout-v2' });
  assert.equal(saved.items[0].confirmed, true);
  assert.equal(saved.layout_approved, false);
});
