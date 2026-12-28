import type { GradeTrial } from './gradeTrial';

export type GradeResult = {
  trial?: GradeTrial;
  completed?: number;
  fully_completed?: number;
  partial?: number;
  failed?: number;
  unprocessed?: number;
  total?: number;
  remaining?: number;
  current_remaining?: number;
  legacy_remaining?: number;
  incomplete_regrade?: number;
  stop_reason?: string | null;
  stop_detail?: string | null;
  summary_message?: string | null;
  failures?: string[];
};

export function gradeNotification(result: GradeResult | null): string {
  const {
    completed = 0, partial = 0, failed = 0, unprocessed = 0, remaining = 0,
    legacy_remaining: legacy = 0, incomplete_regrade: incomplete = 0,
    stop_reason: stopReason, summary_message: summary,
  } = result ?? {};
  if (stopReason === 'budget_too_low') {
    return summary || '当前预算上限不足以推进下一道工序，请在模型中心调高限额后再继续批改';
  }
  if (partial || unprocessed || stopReason === 'budget_reached') {
    if (summary) return summary;
    const full = result?.fully_completed ?? Math.max(0, completed - partial);
    const counts: string[] = [];
    if (full || !partial) counts.push(`已完成 ${full} 份`);
    if (partial) counts.push(`部分完成 ${partial} 份`);
    if (failed) counts.push(`失败 ${failed} 份`);
    if (unprocessed) counts.push(`剩余 ${unprocessed} 份未批改`);
    if (remaining) counts.push(`待复核 ${remaining} 题`);
    const reason = stopReason === 'budget_reached' ? '已达预算上限暂停' : '批改未完成';
    return `${reason}：${counts.join('，')}，可继续批改`;
  }
  if (failed && !completed) {
    const legacyHint = legacy ? `（旧版本遗留 ${legacy} 题）` : '';
    const regradeHint = incomplete ? `，${incomplete} 份重批未完成` : '';
    const next = remaining ? `待复核疑点 ${remaining} 题${legacyHint}` : '请查看下方错误提示后重试';
    return `批改未完成：失败 ${failed} 份，${next}${regradeHint}`;
  }
  return `批改完成：成功 ${completed} 份${failed ? `，失败 ${failed} 份` : ''}，待复核疑点 ${remaining} 题`;
}
