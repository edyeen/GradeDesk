import type { ReviewRunSummary, ReviewState } from './types';

function distinctLabels(entries: Map<string, string>) {
  const counts = new Map<string, number>();
  const ordinal = new Map<string, number>();
  for (const name of entries.values()) counts.set(name, (counts.get(name) ?? 0) + 1);
  for (const [id, name] of entries) {
    if (counts.get(name)! <= 1) continue;
    const index = (ordinal.get(name) ?? 0) + 1;
    ordinal.set(name, index);
    entries.set(id, name + '（' + index + '）');
  }
  return entries;
}

export function roomKey(run: ReviewRunSummary) {
  if (run.class_id) return 'class:' + run.class_id;
  // 旧项目缺班级 ID 时不能按同名合并；旧版服务端没有班级字段，按批次隔开。
  return run.class_name || run.class_id === undefined ? 'batch:' + run.batch_id : 'unassigned';
}

export function reviewClassScope(review: ReviewState | null, selected: string, batchId: string, workingId: string) {
  const all = review?.runs ?? [];
  const rooms = new Map<string, { key: string; name: string; count: number; pending: number }>();
  for (const run of all) {
    const key = roomKey(run);
    const name = run.class_name || (key === 'unassigned' ? '未归班' : run.batch_name || '未分批');
    const room = rooms.get(key) ?? { key, name, count: 0, pending: 0 };
    room.count++;
    room.pending += run.pending;
    rooms.set(key, room);
  }
  const labels = distinctLabels(new Map(Array.from(rooms, ([key, room]) => [key, room.name])));
  const options = Array.from(rooms.values(), room => ({ ...room, label: labels.get(room.key)! }));
  const initial = (batchId && all.find(r => r.batch_id === batchId)) ||
    (workingId && all.find(r => r.class_id === workingId)) || all.find(r => r.pending) || all[0];
  const key = rooms.has(selected) ? selected : initial ? roomKey(initial) : '';
  const runs = all.filter(r => roomKey(r) === key);
  const batchNames = distinctLabels(new Map(runs.map(r => [r.batch_id, r.batch_name || '未分批'])));
  const byRun = new Map(runs.map(r => [r.run_index, r]));
  const issues = (review?.issues ?? []).filter(i => byRun.get(i.run_index)?.submission === i.submission);
  const preferred = runs.filter(r => batchId && r.batch_id === batchId);
  const first = preferred.find(r => r.pending) ?? preferred[0] ?? runs.find(r => r.pending) ?? runs[0];
  return { key, options, runs, batchNames, byRun, issues, first };
}
