import { request } from './api.ts';
import type { CorrectionPaper, LearningTarget, LearningWrongItem } from './types.ts';

export interface PracticeItem {
  type: string;
  prompt: string;
  answer: string;
  explanation: string;
}

export interface PracticeDraft {
  token: string;
  items: PracticeItem[];
  issues: string[];
}

export type PracticeKind = 'student' | 'teacher' | 'project';
export const outputs = { student: '学生巩固卷', teacher: '教师解析版', project: '回测作业' };

export function correctionKeys(target: LearningTarget, rows: LearningWrongItem[]) {
  const visible = new Set(rows.map(r => r.correction_key).filter(Boolean));
  return [...new Set(target.examples.flatMap(r =>
    r.correction_key && visible.has(r.correction_key) && ['incorrect', 'partial'].includes(r.verdict)
      ? [r.correction_key] : []))];
}

export function practiceRequest(classId: string, studentId: string, target: LearningTarget,
  count: number, level: string, local: boolean, consent: boolean) {
  if (!classId || !studentId || !target.key || (!local && !consent) || (local && !target.local))
    throw new Error('请确认学生、考点和出题方式。');
  return { class_id: classId, student_id: studentId, key: target.key, count, level, local, consent };
}

export function printRequest(classId: string, studentId: string, key: string, draft: PracticeDraft,
  paper: CorrectionPaper, kind: PracticeKind, path: string, confirmed: boolean) {
  if (!confirmed || !draft.token || !draft.items.length || draft.items.some(r =>
    !r.prompt.trim() || !r.answer.trim() || !r.type.trim() || !r.explanation.trim()))
    throw new Error('请完整核对题干、答案与解析。');
  return { class_id: classId, student_id: studentId, key, token: draft.token, paper, kind, path, confirmed,
    items: draft.items.map(({ type, prompt, answer, explanation }) => ({ type, prompt, answer, explanation })) };
}

export function practicePost<T>(action: 'generate' | 'export', body: object) {
  return request<T>('/api/learning/practice/' + action, { method: 'POST', body: JSON.stringify(body) });
}
