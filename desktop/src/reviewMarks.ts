import type { NormBox, ReviewItem, ReviewIssueItem, ReviewRunSummary } from './types';

function boxValid(box?: NormBox | null): box is NormBox {
  return !!box && box.length === 4 && box.every(Number.isFinite) && box[2] > box[0] && box[3] > box[1];
}

function onPaper(box?: NormBox | null): box is NormBox {
  return boxValid(box) && box.every(n => n >= 0 && n <= 1);
}

// 只用服务端返回的最终批注图形。辅助框不代表已判分或可打印。
export function markStatus(item: ReviewItem, hideCorrect: boolean) {
  const hidden = item.verdict === 'correct' && hideCorrect;
  const undecided = item.verdict === 'needs_review';
  const missing = item.position_pending || !onPaper(item.mark_box);
  const symbol = !hidden && !undecided && !missing && boxValid(item.symbol?.box) ? item.symbol : null;
  const boxes = symbol?.boxes?.length ? symbol.boxes : symbol ? [symbol.box] : [];
  const outside = boxes.some(b => !onPaper(b));
  const noShape = !hidden && !undecided && !(symbol?.circle || symbol?.paths.length);
  const reason = missing ? '请点选批注位置' : outside ? '批注超出纸面，请调整位置或大小'
    : item.geometry_review ? '请核对批注位置' : noShape ? '缺少批注图形，请检查位置或大小' : '';
  const note = reason ? [reason, item.geometry_note].filter(Boolean).join(' · ')
    : undecided ? '蓝色十字为落点，判分后显示批注' : hidden ? '正确题不留痕，蓝框仅作定位' : '';
  return { symbol, boxes, risk: !!reason, note, missing,
    canConfirm: !!item.geometry_review && !missing && !outside && !noShape };
}

// 服务端返回的作答裁图不一定含样式偏移、放大后的符号或多选题的每个红圈。
export function previewCrop(item: ReviewItem, boxes: NormBox[]): NormBox {
  if (!onPaper(item.crop_rect)) return [0, 0, 1, 1];
  let [x, y, u, v] = item.crop_rect;
  const anchor = !item.position_pending && onPaper(item.mark_box) ? item.mark_box : null;
  for (const b of [item.target_box, anchor, ...boxes]) {
    if (!boxValid(b)) continue;
    x = Math.min(x, b[0] - .01);
    y = Math.min(y, b[1] - .008);
    u = Math.max(u, b[2] + .01);
    v = Math.max(v, b[3] + .008);
  }
  return [Math.max(0, x), Math.max(0, y), Math.min(1, u), Math.min(1, v)];
}

export function placementBox(item: ReviewItem, x: number, y: number): NormBox {
  const b = item.mark_box;
  const keep = !item.position_pending && onPaper(b);
  const w = keep ? Math.min(.994, b[2] - b[0]) : .03;
  const h = keep ? Math.min(.994, b[3] - b[1]) : .02;
  const left = Math.max(.003, Math.min(.997 - w, x - w / 2));
  const top = Math.max(.003, Math.min(.997 - h, y - h / 2));
  return [left, top, left + w, top + h];
}

export interface PlacedItem {
  version: string;
  marksKey: string;
  item: ReviewIssueItem;
}

// 定位后即便已从疑点队列移除，也暂留结果供核对。替换整份结果时不能沿用。
export function activePlacement(placed: PlacedItem | null, run: ReviewRunSummary | undefined, batch: string) {
  if (!placed || !run || run.run_index !== placed.item.run_index || run.run_version !== placed.version ||
      run.submission !== placed.item.submission || (batch !== '*' && run.batch_id !== batch)) return null;
  return placed.item;
}
