import test from 'node:test';
import assert from 'node:assert/strict';
import { reviewClassScope } from '../src/reviewClasses.ts';
import { issueKey } from '../src/reviewMarks.ts';
import { fastQueue, fastCursor, questionKey, queueFocusAfterSave } from '../src/reviewQueue.ts';

// 项目题序不同于 ID、标签和首份疑点出现顺序。重批卷的 run_index 也不代表原纸序。
const first = { id: 'z', page: 1, group: '一', label: '1' };
const second = { id: 'a', page: 1, group: '二', label: '1' };
const back = { id: 'b', page: 2, group: '二', label: '1' };
const order = [first, second, back].map(questionKey);
const runs = [ [18,'A','a1'], [2,'B','b'], [7,'A','a1'], [4,'A','a2'] ].map(
  ([run_index, class_id, batch_id], submission) => ({
    run_index, submission, class_id, class_name: '同名', batch_id, sheet_no: submission === 2 ? 2 : 1,
  }));
const issue = (i, q) => ({ ...runs[i], ...q, issue: true, reviewed: false, verdict: 'needs_review' });
const issues = [issue(0, second), issue(0, back), issue(1, first), issue(2, first),
  issue(2, second), issue(2, back), issue(3, first), issue(3, second)];
function queue(items, mode = 'question', batch = '*', room = 'class:A', keys = order) {
  return fastQueue(reviewClassScope({ runs, issues: items }, room, '', ''), batch, mode, keys);
}
function save(cursor, items, { mode = 'question', batch = '*', changes = {} } = {}) {
  const { current, next } = cursor;
  const saved = { ...current, issue: false, reviewed: true, verdict: 'correct', mark_box: [.2,.4,.3,.5], ...changes };
  const run = { run_index: current.run_index, submission: current.submission, items: [saved] };
  return queueFocusAfterSave(current, next, { run, review: { runs, issues: items } }, mode, 'class:A', batch);
}

test('默认原纸顺序与同题优先可互切，保留当前作答和原始记录', () => {
  const before = structuredClone(issues);
  const paper = queue(issues, 'paper');
  const grouped = queue(issues);
  assert.deepEqual(paper.map(issueKey), ['18:a','18:b','7:z','7:a','7:b','4:z','4:a']);
  assert.deepEqual(grouped.map(issueKey), ['7:z','4:z','18:a','7:a','4:a','18:b','7:b']);
  const focus = '7:a';
  const a = fastCursor(paper, focus, 'paper');
  const b = fastCursor(grouped, focus, 'question');
  assert.equal(a.current, b.current);
  assert.equal(b.sameCount, 3);
  assert.equal(issueKey(a.next), '7:b');
  assert.equal(issueKey(b.next), '4:a');
  assert.deepEqual(issues, before);
});

test('跨组跨面同号不串题，缺少题序的旧记录不丢失', () => {
  const extra = issue(0, { ...first, id: '旧题' });
  const list = [extra, ...issues];
  assert.deepEqual(queue(list).map(issueKey), ['7:z','4:z','18:a','7:a','4:a','18:旧题','18:b','7:b']);
  assert.equal(queue(list, 'question', '*', 'class:A', []).length, 8);
  assert.notEqual(questionKey(first), questionKey({ ...first, page: 2 }));
  assert.notEqual(questionKey(first), questionKey({ ...first, group: '另一组' }));
});

test('同名班、跨批次、无效卷按现有筛选隔离，最后一题不跳去另一班或批次', () => {
  const stale = { ...issue(0, first), submission: 99 };
  const items = [stale, ...issues];
  assert.deepEqual(queue(items, 'question', 'a1').map(issueKey), ['7:z','18:a','7:a','18:b','7:b']);
  assert.deepEqual(queue(items, 'question', '*', 'class:B').map(issueKey), ['2:z']);
  const remaining = [issue(1, first), issue(3, first)];
  const cur = fastCursor(queue([...remaining, issue(0, first)], 'question', 'a1'), '', 'question');
  assert.equal(cur.next, undefined);
  assert.equal(save(cur, [stale, ...remaining], { batch: 'a1' }), null);
  assert.equal(save(cur, remaining, { batch: 'a1' }), '');
  assert.deepEqual(queue(remaining, 'question', 'a1'), []);
});

test('从组中切入逐份改判，同题处理完再换题，所有疑点恰好一次，最后可撤销回原题', () => {
  let pending = [...issues];
  let focus = '7:a';
  const seen = [];
  for (let i = 0; i < 7; i++) {
    const cursor = fastCursor(queue(pending), focus, 'question');
    seen.push(issueKey(cursor.current));
    const snapshot = pending;
    pending = pending.filter(item => item !== cursor.current);
    focus = save(cursor, pending);
    if (i === 6) {
      assert.equal(focus, '');
      assert.equal(fastCursor(queue(pending), focus, 'question').current, undefined);
      const restored = fastCursor(queue(snapshot), issueKey(cursor.current), 'question');
      assert.equal(restored.current, cursor.current);
      assert.equal(restored.sameCount, 1);
    }
  }
  assert.deepEqual(seen, ['7:a','4:a','18:a','18:b','7:b','7:z','4:z']);
  assert.deepEqual(pending.map(issueKey), ['2:z']);
});

test('跳过按队列循环，后台新增同题先核对，原纸模式保持原下一题', () => {
  const initial = [issue(0, second), issue(0, back), issue(1, second)];
  const cur = fastCursor(queue(initial), '', 'question');
  const later = [...initial.slice(1), issue(2, second)];
  assert.equal(save(cur, later), '7:a');
  assert.equal(save(cur, later, { mode: 'paper' }), '18:b');
  const last = fastCursor(queue(initial), issueKey(cur.next), 'question');
  assert.equal(last.next, cur.current);
  assert.equal(fastCursor([], '', 'question').sameCount, 0);
});

test('仅移动位置、缺少判分或回执不一致时不能将真疑点出队', () => {
  const cur = fastCursor(queue(issues), '7:z', 'question');
  const changes = { issue: true, reviewed: false, position_pending: true };
  assert.equal(save(cur, issues, { changes }), '7:z');
  assert.equal(save(cur, issues.filter(it => it !== cur.current), { changes }), null);
});
