import { test } from 'node:test';
import assert from 'node:assert/strict';
import { scopes, studentAi } from '../src/studentAiReview.ts';

test('重判预览只传当前卷和题目令牌，四种范围均不含学生身份或配置', async t => {
  const priorWindow = globalThis.window;
  globalThis.window = { location: { hash:'#local=synth', origin:'http://local.invalid' } };
  t.after(() => { globalThis.window = priorWindow; });
  const fetch = t.mock.method(globalThis, 'fetch', async () => new Response('{}'));
  const target = { run_index: 9, question_id: 'q', review_token:'token', sheet: 12, batch: '甲班', label: '2' };
  const model = { vendor: 'custom', model: 'sample-vl', label: '模拟' };
  assert.deepEqual(Object.keys(scopes), ['item','sheet','batch_item','batch_omr']);
  for (const scope of Object.keys(scopes)) {
    await studentAi.preview(target, scope, model);
    const [url, init] = fetch.mock.calls.at(-1).arguments;
    assert.ok(url.endsWith('/api/review/ai/preview'));
    assert.deepEqual(JSON.parse(init.body), { run_index: 9, question_id: 'q', review_token:'token', scope, model });
  }
  await assert.rejects(studentAi.start('id', false));
  await assert.rejects(studentAi.start('id', 1));
  await assert.rejects(studentAi.start('', true));
  assert.equal(fetch.mock.callCount(), 4);
  await studentAi.start('id', true);
  const [url, start] = fetch.mock.calls.at(-1).arguments;
  assert.ok(url.endsWith('/api/review/ai'));
  assert.deepEqual(JSON.parse(start.body), { preview_id: 'id', consent: true });
  await studentAi.apply('suggestion', 'one');
  assert.deepEqual(JSON.parse(fetch.mock.calls.at(-1).arguments[1].body), { proposal_id: 'suggestion', id: 'one' });
});
