// 100% 时适配可见宽度，宽屏沿用 690px 基准。宽度和上限同步放大，允许溢出后滚动。
export function sheetSize(zoom: number) {
  const percent = Math.round(100 * zoom);
  return { width: percent + '%', maxWidth: (690 * percent / 100) + 'px' };
}

export function changeZoom(current: number, delta: number) {
  return Math.max(.5, Math.min(2.6, +(current + delta).toFixed(2)));
}

type Rect = Pick<DOMRect, 'left' | 'top' | 'width' | 'height'>;

// 选中的答题框已滚出视口时，保留老师眼前的区域，不强行跳回去。
export function visibleBoxCenter(sheet: Rect, view: Rect, box?: readonly number[] | null) {
  if (!box || box.length !== 4) return;
  const clientX = sheet.left + (box[0] + box[2]) / 2 * sheet.width;
  const clientY = sheet.top + (box[1] + box[3]) / 2 * sheet.height;
  if (clientX >= view.left && clientX <= view.left + view.width &&
      clientY >= view.top && clientY <= view.top + view.height) return {clientX, clientY};
}

export function sheetPoint(sheet: Rect, x: number, y: number) {
  if (sheet.width <= 0 || sheet.height <= 0) return null;
  return {
    x: Math.max(0, Math.min(1, (x - sheet.left) / sheet.width)),
    y: Math.max(0, Math.min(1, (y - sheet.top) / sheet.height)),
  };
}

// 放大按钮以视口中心为准，滚轮以鼠标为准。页面居中和滚动条引起的偏移用实际渲染尺寸修正。
export function sheetAnchor(sheet: Rect, view: Rect, pointer?: {clientX: number; clientY: number}) {
  const point = sheetPoint(sheet, pointer?.clientX ?? view.left + view.width / 2,
    pointer?.clientY ?? view.top + view.height / 2);
  return point && { ...point, left: sheet.left + point.x * sheet.width, top: sheet.top + point.y * sheet.height };
}

export function scrollCorrection(anchor: NonNullable<ReturnType<typeof sheetAnchor>>, sheet: Rect) {
  return {
    left: sheet.left + anchor.x * sheet.width - anchor.left,
    top: sheet.top + anchor.y * sheet.height - anchor.top,
  };
}
