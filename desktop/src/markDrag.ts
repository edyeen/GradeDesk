import type { NormBox, ReviewItem } from './types';

export const multiMarkNotice = '本题有多个填涂批注，暂不支持单独移位。请核对填涂选项。';

export function hasMultipleMarks(item?: ReviewItem | null) {
  return (item?.symbol?.boxes?.length ?? 0) > 1;
}

export function dragOrigin(item: ReviewItem) {
  return item.symbol?.box ?? item.mark_box;
}

export function hitMark(item: ReviewItem, x: number, y: number) {
  const boxes = item.symbol?.boxes ?? [dragOrigin(item)];
  const pad = .012;
  return boxes.some(b => b && x >= b[0] - pad && x <= b[2] + pad && y >= b[1] - pad && y <= b[3] + pad);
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
  if (hasMultipleMarks(item)) return null;
  if (Math.abs(end[0] - start[0]) <= .002 && Math.abs(end[1] - start[1]) <= .002) return null;
  return { mark_box: end, drag_from: item.symbol ? start : undefined, confirm_position: true, action: 'drag' };
}
