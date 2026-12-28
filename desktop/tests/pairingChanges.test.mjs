import assert from 'node:assert/strict';
import test from 'node:test';
import { pairingEdits, suggestedPairings } from '../src/pairingChanges.ts';

const sheets = [
  { index: 0, student_id: 'a', student_binding_locked: false },
  { index: 2, student_id: 'b', student_binding_locked: false },
  { index: 3, student_id: 'c', student_binding_locked: true },
  { index: 4, student_id: 'd', excluded: true },
  { index: 5, student_id: '' },
];

test('保存缺交、改配或解除时只提交改动的卷', () => {
  const draft = { 0: 'a', 2: 'b', 3: 'c' };
  assert.deepEqual(pairingEdits(sheets, draft), {});
  assert.deepEqual(pairingEdits(sheets, { ...draft, 0: 'e' }), { 0: 'e' });
  assert.deepEqual(pairingEdits(sheets, { 2: 'b', 3: 'c' }), { 0: '' });
});

test('整批确认只包含尚未确认的有效建议', () => {
  assert.deepEqual(suggestedPairings(sheets), { 0: 'a', 2: 'b' });
});
