import type { SetupState } from './types';

export const paperSources = [
  { id: 'blank', label: '空白卷' },
  { id: 'teacher', label: '教师答案卷' },
  { id: 'student', label: '学生已作答卷' },
] as const;

export type PaperSource = (typeof paperSources)[number]['id'];

type SourceState = Pick<SetupState, 'card_mode' | 'teacher_answers' | 'student_answer_source'>;

export function paperSource(setup: SourceState | null): PaperSource {
  if (!setup || setup.card_mode) return 'blank';
  if (setup.student_answer_source) return 'student';
  return setup.teacher_answers ? 'teacher' : 'blank';
}

export function answerOptions(source: PaperSource) {
  return { teacher_answers: source === 'teacher', student_answer_source: source === 'student' };
}

export function importOptions(source: PaperSource, kind: 'blank' | 'context') {
  if (kind === 'context') return {};
  return { teacher_reference: source === 'teacher', student_answer_source: source === 'student' };
}

export function hasExistingWork(setup: SetupState) {
  return Boolean(setup.has_questions || setup.has_submissions || setup.has_batches);
}

export function canAppend(setup: SetupState | null) {
  return !!setup && !setup.card_mode && setup.blank.length > 0 && !hasExistingWork(setup);
}

export function pageLabel(kind: 'blank' | 'context', count: number, index: number) {
  if (kind === 'context') return `第 ${index + 1} 页`;
  if (count === 2) return index === 0 ? '正面' : '背面';
  return `第 ${index + 1} 面`;
}
