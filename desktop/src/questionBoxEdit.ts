import type { NormBox, QuestionItem } from './types';
import type { Point } from './questionSelection';

export type Field = 'write_box' | 'number_bbox';
export type Focus = Field | 'both' | null;
export type BoxDrag = {
  pointer: number; source: QuestionItem; start: Point; field: Field;
  resize: boolean; together: boolean; token: string;
};

export function togetherOnDrag(q: QuestionItem, selectedId: string, focus: Focus, resize: boolean) {
  return !resize && q.id === selectedId && focus === 'both' && !!q.write_box && !!q.number_bbox;
}

// The server maps old cards from the actual cell envelope, even when their outer box is stale.
function fittedCells(cells: NormBox[], target: NormBox): NormBox[] {
  const start = [Math.min(...cells.map(b => b[0])), Math.min(...cells.map(b => b[1]))];
  const end = [Math.max(...cells.map(b => b[2])), Math.max(...cells.map(b => b[3]))];
  if (end.some((v,i) => v <= start[i])) return cells;
  return cells.map(b => b.map((n,i) => {
    const a = i % 2;
    return target[a] + (n - start[a]) / (end[a] - start[a]) * (target[a+2] - target[a]);
  }) as NormBox);
}

export function adjustedBox(q: QuestionItem, field: Field, delta: Point, resize: boolean): NormBox {
  const [x,y,u,v] = q[field]!;
  if (resize) return [x, y,
    Math.min(1, Math.max(x + Math.min(.012, u-x), u + delta.x)),
    Math.min(1, Math.max(y + Math.min(.008, v-y), v + delta.y))];
  const dx = Math.max(-x,Math.min(1-u,delta.x));
  const dy = Math.max(-y,Math.min(1-v,delta.y));
  return [x+dx, y+dy, u+dx, v+dy];
}

export function previewSingle(q: QuestionItem, field: Field, box: NormBox): QuestionItem {
  return field === 'write_box' && q.omr_boxes?.length
    ? { ...q, write_box: box, omr_boxes: fittedCells(q.omr_boxes, box) }
    : { ...q, [field]: box };
}

export function withDraftChanges(saved: QuestionItem, before: QuestionItem, draft: QuestionItem) {
  if (saved.id !== before.id || before.id !== draft.id) return saved;
  const next = { ...saved };
  for (const key of ['label','group','type','prompt','answer','rubric'] as const) {
    if (before[key] !== draft[key]) Object.assign(next, { [key]: draft[key] });
  }
  if (before.page !== draft.page) next.page = draft.page;
  if (before.needs_context !== draft.needs_context) next.needs_context = draft.needs_context;
  return next;
}
