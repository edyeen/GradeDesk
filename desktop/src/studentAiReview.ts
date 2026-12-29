import { request, type api } from './api.ts';
import type { ReviewItem, TaskSnapshot } from './types';

export const scopes = {
  item: '本题',
  sheet: '本卷全部题目',
  batch_item: '本批次同一题',
  batch_omr: '本批次本地涂卡题',
};
export type Scope = keyof typeof scopes;
export type Target = {
  run_index: number; question_id: string; review_token: string;
  batch: string; sheet: number; label: string;
};
export type Model = { model: string; vendor: string; label: string };
type Reading = Pick<ReviewItem, 'transcription' | 'verdict' | 'is_blank'>;
export type Preview = {
  host: string; model: string; preview_id: string;
  items: Array<Reading & { id: string; sheet_no: number; label: string; page: number;
    image: string; criteria: string; locked: boolean }>;
};
export type Proposal = { proposal_id: string; results: Record<string, Reading & { reason: string }> };
export type Applied = Awaited<ReturnType<typeof api.updateReviewItem>>;

const post = <T>(path: string, body: object) => request<T>('/api/review/ai' + path,
  { method: 'POST', body: JSON.stringify(body) });
export const studentAi = {
  models: () => request<Model[]>('/api/review/ai/models'),
  preview: ({ run_index, question_id, review_token }: Target, scope: Scope, model: Model) =>
    post<Preview>('/preview', { run_index, question_id, review_token, scope, model }),
  start: async (preview_id: string, consent: boolean) => {
    if (!preview_id || consent !== true) throw new Error('请先预览并确认发送题块。');
    return post<TaskSnapshot>('', { preview_id, consent });
  },
  apply: (proposal_id: string, id: string) => post<Applied>('/apply', { proposal_id, id }),
};
