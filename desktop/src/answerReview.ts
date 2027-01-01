import { questionTitle } from './cardNumbers.ts';
import type { NormBox, QuestionItem } from './types';

export type QuestionFilter = 'all' | 'pending' | 'context' | 'numbers';

export function visibleQuestions(items: QuestionItem[], filter: QuestionFilter, search: string) {
  const kw = search.trim().toLowerCase();
  return items.filter(q => {
    if (filter === 'pending' && q.confirmed) return false;
    if (filter === 'context' && !q.needs_context) return false;
    if (filter === 'numbers' && !q.card_number_pending) return false;
    return !kw || [questionTitle(q), q.id, q.prompt, q.answer].join(' ').toLowerCase().includes(kw);
  });
}

// 以点击时的列表为准。确认后本题可能从列表消失，不能用新列表的同一索引再加一。
export function afterConfirmation(before: QuestionItem[], id: string, saved: QuestionItem[],
  filter: QuestionFilter, search: string) {
  const index = before.findIndex(q => q.id === id);
  if (index < 0 || !saved.find(q => q.id === id)?.confirmed) return undefined;
  const remaining = visibleQuestions(saved, filter, search);
  const byId = new Map(remaining.map(q => [q.id, q]));
  for (const q of before.slice(index + 1)) {
    if (byId.has(q.id)) return byId.get(q.id);
  }
  // 末题仍可见就留在原题。末题移出筛选时回到首个剩余项，没有剩余项则清空选择。
  return byId.has(id) ? undefined : remaining[0] ?? null;
}

export function answerStatus(q: QuestionItem) {
  const warning = q.needs_context ? '缺资料' : q.card_number_pending ? '待核号'
    : q.review_note ? '模型提醒' : q.context_note ? '资料提示' : '';
  const label = q.confirmed ? '答案已确认' : '答案未确认';
  return {
    color: q.confirmed ? 'bg-emerald-600' : 'bg-orange-500',
    label: warning ? label + ' · ' + warning : label,
    warning,
  };
}

// 在画面像素中为白边和右下角缩放手柄留空，随题框移动，圆点本身不随缩放变大。
export function dotPosition([, top, right, bottom]: NormBox) {
  return {
    left: `clamp(6px, ${right * 100}%, 100% - 6px)`,
    top: `clamp(6px, min(${top * 100}% + 4px, ${bottom * 100}% - 14px), 100% - 6px)`,
  };
}

export function labelTop(q: QuestionItem) {
  const box = q.write_box ?? q.number_bbox;
  if (!box) return;
  // 矮框的圆点会上移避开缩放手柄，题号标签随之让出位置。
  return q.write_box ? `min(${box[1] * 100}%, ${box[3] * 100}% - 20px)` : box[1] * 100 + '%';
}
