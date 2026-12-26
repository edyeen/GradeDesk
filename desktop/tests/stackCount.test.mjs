import assert from 'node:assert/strict';
import test from 'node:test';
import { expectedCopies, stackWarning } from '../src/paperSource.ts';

test('整叠预计份数可留空，可输入全角数字，错误值须先改正', () => {
  assert.equal(expectedCopies('  '), undefined);
  assert.equal(expectedCopies(' ０３ '), 3);
  for (const text of ['0', '-1', '1.5', '2e3', '3份', '9007199254740993']) {
    assert.equal(expectedCopies(text), null);
  }
});

test('双面整张漏扫按已入批的学生份数提示，不再扣模板或按面折半', () => {
  const result = { teacher_pages: 2, count: 2, feed_warnings: [] };
  assert.match(stackWarning(3, result), /预计学生卷 3 份，已导入 2 份，少 1 份/);
  assert.equal(stackWarning(2, result), '');
  assert.equal(stackWarning(undefined, result), '');
});

test('多收卷和异常进纸同时提示，未填或份数相符也保留原进纸告警', () => {
  const result = { count: 4, feed_warnings: ['002', '004'] };
  assert.match(stackWarning(3, result), /多 1 份.*第 002、004 份/);
  for (const expected of [undefined, 4]) {
    assert.match(stackWarning(expected, result), /^疑似多张一起进纸.*002、004/);
  }
});
