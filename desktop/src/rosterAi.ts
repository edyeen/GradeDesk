import { request } from './api.ts';
import type { Model } from './studentAiReview';
import type { BatchesState, SubmissionSummary, TaskSnapshot, WorkspaceState } from './types';

export function eligibleHeaders(sheets: SubmissionSummary[]) {
  return sheets.filter(s => !s.excluded && !s.teacher_scored && !s.student_binding_locked && s.mapping.includes(1)
    && !['confirmed','skipped'].includes(s.student_match_status)
    && (!s.student_id || s.student_match_status === 'matched'));
}

export type HeaderPreview = {
  preview_id: string; classroom: string; host: string; model: string;
  items: { index: number; sheet_no: number; image: string; before: string }[];
};
export type Comparison = Record<string, { after: string; changed: boolean }>;
export type Saved = { batches: BatchesState; state: WorkspaceState };

export function headerActions(batch: string) {
  const post = <T>(action: string, body: object) =>
    request<T>('/api/batches/' + encodeURIComponent(batch) + '/ai-headers/' + action,
      { method:'POST', body:JSON.stringify(body) });
  return {
    preview: (class_id: string, model: Model, sheets: SubmissionSummary[]) => post<HeaderPreview>('preview', {
      class_id, model, targets: eligibleHeaders(sheets).map(s => ({index:s.index, sheet_id:s.sheet_id ?? ''})),
    }),
    start: async (preview_id: string, consent: boolean) => {
      if (consent !== true || !preview_id) throw new Error('请先核对卷头并同意发送。');
      return post<TaskSnapshot>('start', {preview_id, consent});
    },
    compare: (proposal_id: string) => post<Comparison>('compare', {proposal_id}),
    apply: (proposal_id: string, indices: number[]) => post<Saved>('apply', {proposal_id, indices}),
    discard: (id: string) => post('discard', {id}).catch(() => {}),
  };
}
