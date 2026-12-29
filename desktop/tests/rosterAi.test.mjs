import { test } from 'node:test';
import assert from 'node:assert/strict';
import { eligibleHeaders, headerActions } from '../src/rosterAi.ts';

const sheet = (index, props={}) => ({ index, sheet_id:'s'+index, student_name:'测试姓名', student_id:'',
  mapping:[2,1], student_match_status:'', student_binding_locked:false, ...props });
const sheets = [
  sheet(1, { student_id:'p', student_match_status:'matched' }), sheet(4),
  sheet(6, { student_binding_locked:true }), sheet(7, { student_match_status:'skipped' }),
  sheet(8, { student_id:'p' }), sheet(9, { student_match_status:'confirmed' }),
  sheet(10, { excluded:true }), sheet(11, { mapping:[2] }), sheet(12, { teacher_scored:true }),
];

test('未锁定范围包含既有本机建议，排除人工确认、保留匿名、旧绑定、缺正面和已排除卷', () => {
  assert.deepEqual(eligibleHeaders(sheets).map(s => s.index),[1,4]);
});

test('预览仅传本批次卷标识与模型，未明确同意不启动，采用仅传选中的建议编号', async t => {
  const priorWindow = globalThis.window;
  globalThis.window = { location:{ hash:'#local=test', origin:'http://local.invalid' } };
  t.after(() => { globalThis.window = priorWindow; });
  const fetch = t.mock.method(globalThis,'fetch',async () => new Response('{}'));
  const api = headerActions('batch/one');
  const model = { vendor:'custom', model:'sample-vl', label:'示例模型' };
  await api.preview('A',model,sheets);
  const [url, init] = fetch.mock.calls[0].arguments;
  assert.ok(url.endsWith('/api/batches/batch%2Fone/ai-headers/preview'));
  assert.deepEqual(JSON.parse(init.body),{ class_id:'A',model,targets:[{index:1,sheet_id:'s1'},{index:4,sheet_id:'s4'}] });
  for (const bad of [undefined,0,1,false,'true']) await assert.rejects(api.start('id',bad));
  await assert.rejects(api.start('',true));
  assert.equal(fetch.mock.callCount(),1);
  await api.start('id',true);
  await api.compare('p');
  await api.apply('p',[4]);
  await api.discard('p');
  assert.deepEqual(fetch.mock.calls.slice(1).map(c => JSON.parse(c.arguments[1].body)),
    [{ preview_id:'id', consent:true },{ proposal_id:'p' },{ proposal_id:'p',indices:[4] },{ id:'p' }]);
});
