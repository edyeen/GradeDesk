import { test } from 'node:test';
import assert from 'node:assert/strict';
import { reviewClassScope } from '../src/reviewClasses.ts';

function run(run_index, class_id, batch_id, pending = 1) {
  return { run_index, submission: run_index + 100, batch_id, class_id,
    class_name: class_id ? '同名班' : '', batch_name:'练习', student_name:'同名', pending };
}
const runs = [run(9,'A','a1',0),run(2,'B','b1'),run(16,'A','a2'),run(7,'','none'),run(5,'B','b1')];
const issues = runs.filter(r => r.pending).map(r => ({submission:r.submission, run_index:r.run_index}));
const data = {runs,issues:[...issues,{submission:999,run_index:16},{submission:109,run_index:1000}]};

test('同名班按 ID 区分，当前班与指定批次优先级，保留真实索引和相邻卷顺序', () => {
  const before = structuredClone(data);
  const a = reviewClassScope(data,'','','A');
  assert.equal(a.key,'class:A');
  assert.deepEqual(a.options.map(c=>[c.label,c.count,c.pending]),[['同名班（1）',2,1],['同名班（2）',2,2],['未归班',1,1]]);
  assert.deepEqual(a.runs.map(r=>r.run_index),[9,16]);
  assert.deepEqual([...a.batchNames.values()],['练习（1）','练习（2）']);
  assert.equal(a.first.run_index,16);
  assert.equal(reviewClassScope(data,'','a1','B').first.run_index,9);
  assert.equal(reviewClassScope(data,'','b1','A').first.run_index,2);
  assert.deepEqual(data,before);
});

test('切班后快刷不夹旧卷，刷新保留手选班，未归班独立，空项目可用', () => {
  const b = reviewClassScope(data,'class:B','a2','A');
  assert.deepEqual([...b.byRun.keys()],[2,5]);
  assert.deepEqual([...b.batchNames.values()],['练习']);
  assert.deepEqual(b.issues.map(r=>r.run_index),[2,5]);
  assert.deepEqual(reviewClassScope(data,'class:A','b1','B').issues.map(i=>i.run_index),[16]);
  assert.deepEqual(reviewClassScope(data,'unassigned','a2','A').issues.map(i=>i.run_index),[7]);
  assert.deepEqual(reviewClassScope(null,'class:A','a2','A').runs,[]);
  assert.equal(reviewClassScope(data,'removed','b1','A').key,'class:B');
});

test('旧服务缺少班级 ID 时按批次分开，不凭班名合并', () => {
  const old = {runs:runs.map(({class_id,...r})=>r),issues};
  assert.deepEqual(reviewClassScope(old,'','a2','A').runs.map(r=>r.run_index),[16]);
});
