import type { ReviewIssueItem, ReviewItem, ReviewRunDetail, ReviewState } from './types';
import { reviewClassScope } from './reviewClasses.ts';
import { fastFocusAfterSave, issueKey } from './reviewMarks.ts';

export type FastOrder = 'paper' | 'question';
type Scope = ReturnType<typeof reviewClassScope>;

// 题号文字可能重复。题目身份用于分组，单份作答仍按 issueKey 跟踪。
export function questionKey(item: Pick<ReviewItem, 'page' | 'group' | 'id'>) {
  return JSON.stringify([item.page, item.group ?? '', item.id]);
}

function batchIssues(scope: Scope, batch: string) {
  return batch === '*' ? scope.issues : scope.issues.filter(it => scope.byRun.get(it.run_index)?.batch_id === batch);
}

export function fastQueue(scope: Scope, batch: string, order: FastOrder, questionOrder: string[]) {
  const issues = batchIssues(scope, batch);
  if (order === 'paper') return issues;

  // 沿用服务端原纸序。重批会改变 run_index，不同批次的 sheet_no 也会重新从 1 开始。
  const groups = new Map<string, ReviewIssueItem[]>();
  for (const issue of issues) {
    const key = questionKey(issue);
    const group = groups.get(key);
    if (group) group.push(issue);
    else groups.set(key, [issue]);
  }
  // 整卷左栏先分面、再按项目顺序。旧卷缺项时将未知题保留在该面末尾，按首次出现排序。
  const rank = new Map(questionOrder.map((key, i) => [key, i]));
  return [...groups].sort(([a, rowsA], [b, rowsB]) =>
    rowsA[0].page - rowsB[0].page ||
    (rank.get(a) ?? rank.size) - (rank.get(b) ?? rank.size)
  ).flatMap(([, rows]) => rows);
}

export function fastCursor(issues: ReviewIssueItem[], focus: string, order: FastOrder) {
  const index = Math.max(0, issues.findIndex(it => issueKey(it) === focus));
  const current = issues[index];
  const next = issues.length > 1 ? issues[(index + 1) % issues.length] : undefined;
  const key = current && order === 'question' ? questionKey(current) : '';
  const sameCount = key ? issues.filter(it => questionKey(it) === key).length : 0;
  return { current, next, sameCount };
}

export function queueFocusAfterSave(current: ReviewIssueItem, next: ReviewIssueItem | undefined,
  result: {run: ReviewRunDetail; review: ReviewState}, order: FastOrder, room: string, batch: string) {
  const { run, review } = result;
  if (order === 'question') {
    // 读取保存回执中的同题新结果，兼顾后台刚加入的卷子和切换顺序前尚未处理的卷子。
    // 手动跳过不走此逻辑，仍可逐项走遍整个队列。
    const scope = reviewClassScope(review, room, '', '');
    const key = questionKey(current);
    const same = scope.key === room ? batchIssues(scope, batch).filter(it => questionKey(it) === key) : [];
    next = same.find(it => it.submission > current.submission) ?? same[0] ?? next;
  }
  return fastFocusAfterSave(current, next, run, review);
}
