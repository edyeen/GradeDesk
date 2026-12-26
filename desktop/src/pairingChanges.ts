import type { SubmissionSummary } from './types';

type Sheet = Pick<SubmissionSummary, 'index' | 'student_id' | 'student_binding_locked' | 'excluded'>;

// 下拉框会显示自动建议。只保存老师改过的值，空字符串表示主动解除。
export function pairingEdits(sheets: Sheet[], draft: Record<string, string>) {
  const edits: Record<string, string> = {};
  for (const sheet of sheets) {
    const id = draft[sheet.index] ?? '';
    if (!sheet.excluded && id !== sheet.student_id) edits[sheet.index] = id;
  }
  return edits;
}

export function suggestedPairings(sheets: Sheet[]) {
  const suggestions: Record<string, string> = {};
  for (const sheet of sheets) {
    if (!sheet.excluded && sheet.student_id && !sheet.student_binding_locked) {
      suggestions[sheet.index] = sheet.student_id;
    }
  }
  return suggestions;
}
