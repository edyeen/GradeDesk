import type { QuestionItem, QuestionsState } from './types';
import type { CardChoice } from './cardAnswerSource';

export function questionTitle(q: Pick<QuestionItem, 'group' | 'label'>) {
  const group = q.group?.trim();
  const label = q.label?.trim() || '未编号';
  if (!group || label.startsWith(group + '·')) return label;
  return `${group}·${label}`;
}

export function cardNumberSummary(items: QuestionItem[]) {
  const pending = pendingNumbers(items).length;
  const grouped = items.some(q => q.group?.trim());
  const answered = items.some(q => q.confirmed || q.answer?.trim());
  const ready = items.filter(q => q.group?.trim() && !q.card_number_pending && !q.confirmed && !q.answer?.trim()).length;
  return { pending, ready, grouped, answered };
}

// 只判断是否值得发起匹配。分组和题号是否可靠由服务端核验。
export function numberAction(source: CardChoice, summary: ReturnType<typeof cardNumberSummary> | null | undefined) {
  if (summary === undefined) return 'loading';
  if (!summary) return 'review';
  if (!summary.pending) return 'match';
  if (source === 'demo' || source === 'paste') return 'blocked';
  // 旧卡没有分组，先引导重新定位或核号，不能按位置猜配。
  if (!summary.grouped) return 'legacy';
  return summary.ready ? 'partial' : 'review';
}

export function redetectRequest(summary: ReturnType<typeof cardNumberSummary> | null | undefined,
  token: string | undefined, runs: number, busy: boolean, allowed?: boolean) {
  // 新服务端可核实未编辑的自动答案来源。旧服务端沿用原有限制。
  if (busy || !token || !summary || runs !== 0 || !(allowed ?? (!!summary.pending && !summary.answered))) return null;
  return { layout_token: token };
}

export type CardRetry = 'solve' | 'locate_solve';

export function cardRetryAction(mode: ReturnType<typeof numberAction>, canLocate: boolean,
  retryAnswers: number, needsBoxes: boolean, ready: number) {
  const blocked = mode === 'review' || mode === 'legacy' || needsBoxes;
  const canSolve = retryAnswers > 0 && !needsBoxes;
  const primary: CardRetry | undefined = blocked && canLocate ? 'locate_solve'
    : (blocked || !ready) && canSolve ? 'solve' : undefined;
  return { primary, combined: canLocate && primary !== 'locate_solve', solve: canSolve && primary !== 'solve' };
}

export function pendingNumbers(items: QuestionItem[]) {
  return items.filter(q => q.card_number_pending === true);
}

// 仅推进到筛选结果里的下一道待核题，不推算序号，也不确认整卡。
export function quickNumber(items: QuestionItem[], selected: QuestionItem | null, draft: QuestionItem | null) {
  if (!selected?.card_number_pending || selected.confirmed || draft?.id !== selected.id || !draft.label.trim()) return null;
  const index = items.findIndex(q => q.id === selected.id);
  if (index < 0 || JSON.stringify({ ...draft, group: selected.group, label: selected.label }) !== JSON.stringify(selected)) return null;
  const next = items.slice(index + 1).find(q => q.card_number_pending && !q.confirmed);
  const changed = draft.label !== selected.label || draft.group !== selected.group;
  return changed || next ? { changed, next: next?.id } : null;
}

export function numberReason(item: QuestionItem) {
  if (!item.card_number_pending) return '';
  return item.card_number_note?.trim() || '请对照原卡的印刷题号和选项框，核对是否漏题、错号或误框示例。';
}

// 核号是整份卡的操作，使用最新保存的完整题单，不能按筛选结果或草稿确认。
export function numberConfirmation(data: QuestionsState | null, editing: boolean) {
  if (editing || !data?.layout_token || !data.items.some(q => q.card_number_pending === true)) return null;
  return { layout_token: data.layout_token };
}
