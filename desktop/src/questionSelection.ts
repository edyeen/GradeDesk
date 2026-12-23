import type { NormBox, QuestionItem } from './types';

export type Point = { x: number; y: number };
export const origin: Point = { x: 0, y: 0 };

export function pagePoint(clientX: number, clientY: number, rect: DOMRect): Point {
  const clamp = (value: number) => Math.max(0, Math.min(1, value));
  return { x: clamp((clientX - rect.left) / rect.width), y: clamp((clientY - rect.top) / rect.height) };
}

export function marquee(a: Point, b: Point): NormBox {
  return [Math.min(a.x, b.x), Math.min(a.y, b.y), Math.max(a.x, b.x), Math.max(a.y, b.y)];
}

export function enclosedIds(items: QuestionItem[], page: number, area: NormBox) {
  // Select by center, so a barely grazed neighboring question is not included.
  return items.filter(q => q.page === page && [q.write_box, q.number_bbox].some(box => {
    if (!box) return false;
    const x = (box[0] + box[2]) / 2;
    const y = (box[1] + box[3]) / 2;
    return x >= area[0] && x <= area[2] && y >= area[1] && y <= area[3];
  })).map(q => q.id);
}

export function toggleId(ids: string[], id: string) {
  return ids.includes(id) ? ids.filter(value => value !== id) : [...ids, id];
}

export function boundedOffset(items: QuestionItem[], desired: Point): Point {
  let { x, y } = desired;
  for (const q of items) {
    const boxes = [q.write_box, q.number_bbox, q.read_region, ...(q.omr_boxes ?? [])];
    if (q.omr_boxes?.length) boxes.push(q.bbox);
    for (const box of boxes) {
      if (!box) continue;
      x = Math.min(1 - box[2], Math.max(-box[0], x));
      y = Math.min(1 - box[3], Math.max(-box[1], y));
    }
  }
  return { x: +x.toFixed(8), y: +y.toFixed(8) };
}

export function translated(q: QuestionItem, delta: Point): QuestionItem {
  const shift = (box: NormBox): NormBox =>
    [box[0] + delta.x, box[1] + delta.y, box[2] + delta.x, box[3] + delta.y];
  return { ...q, write_box: q.write_box && shift(q.write_box),
    number_bbox: q.number_bbox && shift(q.number_bbox), omr_boxes: q.omr_boxes?.map(shift) };
}
