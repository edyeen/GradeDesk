import type { NormBox, ReviewItem } from './types';

export function dragOrigin(item: ReviewItem) {
  return item.symbol?.box ?? item.mark_box;
}

// Page coordinates are already normalized using the zoomed canvas bounds.
export function translateMark(box: NormBox, dx: number, dy: number): NormBox {
  const [x, y, right, bottom] = box;
  const w = right - x, h = bottom - y;
  const left = dx === 0 ? x : Math.max(.003, Math.min(.997 - w, x + dx));
  const top = dy === 0 ? y : Math.max(.003, Math.min(.997 - h, y + dy));
  return [left, top, left + w, top + h];
}

export function dragPatch(item: ReviewItem, start: NormBox, end: NormBox) {
  if (Math.abs(end[0] - start[0]) <= .002 && Math.abs(end[1] - start[1]) <= .002) return null;
  return { mark_box: end, drag_from: item.symbol ? start : undefined, confirm_position: true, action: 'drag' };
}
