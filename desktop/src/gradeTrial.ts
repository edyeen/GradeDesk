export interface GradeTrial {
  project_id: string;
  batch_id: string;
  revision: number;
  mode: 'fast' | 'precise';
  submission_index: number;
  sheet_no: number;
  questions: number;
  pending: number;
  remaining_sheets: number;
  complete_sample: boolean;
  known_tokens: number | null;
  cached: number;
  incomplete_usage: boolean;
  estimated_tokens: number | null;
  estimated_pending: number | null;
  token_limit: number | null;
}

export function trialText(sample: GradeTrial) {
  const number = (n: number) => n.toLocaleString('zh-CN');
  const known = sample.known_tokens;
  const reliable = !!known && !sample.incomplete_usage && !sample.cached;
  const usage = known ? (reliable ? '' : '已知 ') + number(known) + ' Token' : '用量未知';
  const details = ['试批第 ' + sample.sheet_no + ' 份', usage, '待核对 ' + sample.pending + ' / ' + sample.questions + ' 题'];
  if (sample.cached) details.push(sample.cached + ' 次命中缓存');
  if (sample.incomplete_usage) details.push('用量记录不完整');
  const remaining = sample.remaining_sheets;
  const forecast = [remaining ? '本批还有 ' + remaining + ' 份未批' : '本批没有可继续初批的作业'];
  const tokens = reliable && sample.complete_sample && remaining ? sample.estimated_tokens : null;
  const limit = sample.token_limit;
  const warning = tokens && limit && tokens >= limit
    ? '预计达到单次任务上限（' + number(limit) + ' Token），可能中途暂停。' : '';
  if (remaining && sample.complete_sample) {
    forecast.push(tokens ? '预计再用约 ' + number(tokens) + ' Token' : '暂不估算 Token');
    if (sample.estimated_pending != null) {
      forecast.push(sample.estimated_pending ? '预计再核对约 ' + number(sample.estimated_pending) + ' 题' : '本份无疑点，整批仍需抽查');
    }
  } else if (remaining) {
    forecast.push('本次为续批或未完整批完，暂不推算整批');
  }
  return {
    details: details.join(' · '), forecast: forecast.join(' · '), warning,
    note: (reliable ? '' : '缓存或缺少用量记录不代表免费。') +
      (remaining && sample.complete_sample ? '仅按这 1 份粗估，不含已批作业重试和需补扫的作业。' : '请以实际调用记录为准。'),
  };
}
