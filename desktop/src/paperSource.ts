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
  return !!setup && !setup.card_mode && !setup.student_card_template && setup.blank.length > 0 && !hasExistingWork(setup);
}

export function canStartCardStack(setup: SetupState | null) {
  return !!setup?.card_mode && !setup.student_card_template && !setup.blank.length && !setup.context.length
    && !hasExistingWork(setup);
}

export function cardScanWarning(setup: SetupState | null) {
  return setup?.student_card_template ? setup.card_scan_warning?.trim() || '' : '';
}

export function stackImportOptions(method: 'scan' | 'files' | 'mobile', paths: string[], duplex: boolean,
  answerSource: PaperSource | 'student_card', cardSide?: 'auto') {
  const source = method === 'files' ? (paths.some(path => /\.pdf$/i.test(path)) ? 'pdf' : 'photos') : method;
  return {
    source, paths, duplex, scan_mode: duplex ? 'feeder_duplex' : 'feeder',
    answer_source: answerSource, hanvon_batch_driver: false,
    // 采集两面但每张只入批一面，不能改变逻辑页数或影响文件导入。
    ...(method === 'scan' && answerSource === 'student_card' && !duplex && cardSide === 'auto'
      ? { auto_card_side: true as const } : {}),
  } as const;
}

// 留空跳过核数，格式有误时先让老师更正。
export function expectedCopies(input: string): number | undefined | null {
  const text = input.trim().normalize('NFKC');
  if (!text) return undefined;
  const value = Number(text);
  return /^\d+$/.test(text) && Number.isSafeInteger(value) && value > 0 ? value : null;
}

export function stackWarning(expected: number | undefined, result: { count: number; feed_warnings: string[]; setup?: SetupState }) {
  // 直接使用入批后的学生卷份数，后端已按来源处理首份并配好正背面。
  const { count, feed_warnings } = result;
  const warnings: string[] = [];
  if (expected !== undefined && count !== expected) {
    const difference = count < expected ? '少' : '多';
    const countLabel = cardScanWarning(result.setup ?? null) ? '本次计数' : '已导入';
    warnings.push(`预计学生卷 ${expected} 份，${countLabel} ${count} 份，${difference} ${Math.abs(count - expected)} 份。请先核对原卷和导入顺序，检查是否漏扫或重复。`);
  }
  if (feed_warnings.length) warnings.push('疑似多张一起进纸，请在第 3 步检查第 ' + feed_warnings.join('、') + ' 份。');
  return warnings.join(' ');
}

export function pageLabel(kind: 'blank' | 'context', count: number, index: number) {
  if (kind === 'context') return `第 ${index + 1} 页`;
  if (count === 2) return index === 0 ? '正面' : '背面';
  return `第 ${index + 1} 面`;
}
