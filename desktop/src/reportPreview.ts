export interface ReportPage {
  id: string;
  number: number;
  total: number;
  image: string;
  fromFile: boolean;
  choiceNotice: string;
}

export function choiceNotice(detail: Record<string, unknown>): string {
  const n = detail.choice_skipped;
  return typeof n === 'number' && Number.isInteger(n) && n > 0
    ? `${n} 道题没有合适的标注位置，已略过选项人数。` : '';
}

export function readReportPage(detail: Record<string, unknown>): ReportPage {
  const { preview_id: id, preview_page: number, pages: total, preview_image: image } = detail;
  if (typeof id !== 'string' || !id || typeof image !== 'string' || !image ||
      typeof number !== 'number' || !Number.isInteger(number) || number < 1 ||
      typeof total !== 'number' || !Number.isInteger(total) || total < number) {
    throw new Error('未能显示讲评卷，请重新预览后逐页确认。');
  }
  return { id, number, total, image, fromFile: detail.background === 'file', choiceNotice: choiceNotice(detail) };
}

export function confirmationId(page: ReportPage, loaded: boolean, confirmed: boolean) {
  return loaded && confirmed ? 'confirmed:' + page.id : undefined;
}
