import { test } from 'node:test';
import assert from 'node:assert/strict';
import { api } from '../src/api.ts';

function offline(t) {
  const old = globalThis.window;
  globalThis.window = {location: {hash: '#local=demo', origin: 'http://local.invalid'}};
  t.after(() => { globalThis.window = old; });
  return t.mock.method(globalThis, 'fetch', async () =>
    Response.json({path: '个人订正单.pdf', count: 2, pages: 1}));
}

test('订正单仅提交班级、个人标识、选中题目的归档键、独立纸型和保存路径', async t => {
  const mock = offline(t);
  for (const paper of ['A4', '16K']) {
    const keys = ['task2:q1', 'task1:q1'];
    const res = await api.exportCorrections('c1', '0001', keys, paper, '个人订正单.pdf');
    const [url, init] = mock.mock.calls.at(-1).arguments;
    assert.ok(url.endsWith('/api/learning/corrections'));
    assert.equal(init.method, 'POST');
    assert.deepEqual(JSON.parse(init.body), {
      class_id: 'c1', student_id: '0001', keys, paper, path: '个人订正单.pdf',
    });
    assert.deepEqual(res, {path: '个人订正单.pdf', count: 2, pages: 1});
  }
});

test('不允许全班、空勾选、缺失归档键或误传整行明细', async t => {
  const mock = offline(t);
  for (const [id, keys] of [['', ['k']], ['student', []], ['student', [undefined]],
    ['student', [' ']], ['student', [{correction_key: 'k', expected: '示例'}]]]) {
    await assert.rejects(api.exportCorrections('class', id, keys, 'A4', '个人订正单.pdf'), /勾选/);
  }
  assert.equal(mock.mock.callCount(), 0);
});

test('学情仍支持全班和个人查询，CSV 继续使用原有范围', async t => {
  const mock = offline(t);
  await api.getClassLearning('c1');
  await api.getClassLearning('c1', 'a/b');
  await api.exportLearningCsv('c1', '统计.csv', 'a/b', '示例范围');
  const calls = mock.mock.calls.map(c => c.arguments);
  assert.ok(calls[0][0].endsWith('/api/learning/classes/c1'));
  assert.ok(calls[1][0].endsWith('/api/learning/classes/c1?student_id=a%2Fb'));
  assert.ok(calls[2][0].endsWith('/api/learning/export-csv'));
  assert.deepEqual(JSON.parse(calls[2][1].body), {
    class_id:'c1', path:'统计.csv', student_id:'a/b', scope:'示例范围',
  });
});
