import test from 'node:test';
import assert from 'node:assert/strict';
import { demoConsent, demoSelection } from '../src/demoReread.ts';

test('查看双面并同意后才能提交重读', () => {
  const p = { preview_id: 'a', model: '模拟', count: 4, sides: [1,2], images: ['a','b'] };
  assert.equal(demoConsent(p, new Set([1]), true), null);
  assert.equal(demoConsent(p, new Set([1,2]), false), null);
  assert.deepEqual(demoConsent(p, new Set([2,1]), true), { preview_id: 'a', consent: true });
});

test('默认不选差异，已有答案需二次确认，只向后端传选题清单', () => {
  const p = { proposal_id: 'p', changes: [
    { id: '1', before: 'B', after: 'A', confirmed: false },
    { id: '2', before: '', after: 'C', confirmed: true },
    { id: '3', before: '', after: 'D', confirmed: false },
  ] };
  for (const ids of [[], ['1'], ['2'], ['1','3'], ['4']]) {
    assert.equal(demoSelection(p, new Set(ids), false), null);
  }
  assert.deepEqual(demoSelection(p, new Set(['1']), true), { proposal_id: 'p', ids: ['1'], replace: true });
  assert.deepEqual(demoSelection(p, new Set(['3']), false), { proposal_id: 'p', ids: ['3'], replace: false });
  assert.equal(demoSelection({...p,compare_only:true},new Set(['3']),true),null);
});
