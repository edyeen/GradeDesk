import assert from 'node:assert/strict';
import test from 'node:test';
import { subscribeTask } from '../src/api.ts';

test('进度连接断开后持续查询原任务，不重复提交批改', async (t) => {
  const { window, EventSource, fetch } = globalThis;
  t.after(() => Object.assign(globalThis, { window, EventSource, fetch }));
  const origin = 'http://localhost';
  globalThis.window = { location: { hash: '#local=test', origin } };
  globalThis.EventSource = class {
    constructor() {
      queueMicrotask(() => this.onerror());
    }
    close() {}
  };
  const calls = [];
  globalThis.fetch = async (url, opts) => {
    calls.push([url, opts.method ?? 'GET']);
    const status = calls.length === 1 ? 'running' : 'done';
    return { ok: true, text: async () => JSON.stringify({ id: 'grade1', status }) };
  };
  const updates = [];
  const result = await subscribeTask('grade1', (snap) => updates.push(snap.status));
  assert.equal(result.status, 'done');
  assert.deepEqual(updates, ['running', 'done']);
  assert.deepEqual(calls, Array(2).fill([origin + '/api/tasks/grade1', 'GET']));
});
