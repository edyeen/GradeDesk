export interface ReportPage {
  id: string;
  number: number;
  total: number;
  image: string;
  fromFile: boolean;
}

export function readReportPage(detail: Record<string, unknown>): ReportPage {
  const { preview_id: id, preview_page: number, pages: total, preview_image: image } = detail;
  if (typeof id !== 'string' || !id || typeof image !== 'string' || !image ||
      typeof number !== 'number' || !Number.isInteger(number) || number < 1 ||
      typeof total !== 'number' || !Number.isInteger(total) || total < number) {
    throw new Error('未能显示讲评卷，请重新预览后逐页确认。');
  }
  return { id, number, total, image, fromFile: detail.background === 'file' };
}

export function confirmationId(page: ReportPage, loaded: boolean, confirmed: boolean) {
  return loaded && confirmed ? 'confirmed:' + page.id : undefined;
}
