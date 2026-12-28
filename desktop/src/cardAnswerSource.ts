import type { CardPaper, SetupPageMeta } from './types';

export type CardChoice = 'demo' | 'key' | 'paste' | CardPaper;
export const cardLabels = {
  demo: '教师示范卡', key: '电子答案', paste: '粘贴答案',
  blank: '空白试题', student: '学生已作答的试题', mixed: '来源不一致的答案文件',
};

export function isCardPaper(choice: CardChoice): choice is CardPaper {
  return choice === 'blank' || choice === 'student';
}

// 只认服务端实际保留的答案页。补充材料可以排在试题前面。
export function cardAnswerFile(context: SetupPageMeta[]) {
  const pages = context.filter(page => page.answer_key);
  if (!pages.length) return null;
  const kind = (page: SetupPageMeta): CardPaper | 'demo' | 'key' =>
    page.card_paper ?? (page.teacher_demo ? 'demo' : 'key');
  const first = kind(pages[0]);
  const mixed = pages.some(page => kind(page) !== first || (page.card_paper && page.teacher_demo));
  const source: typeof first | 'mixed' = mixed ? 'mixed' : first;
  return { source, label: cardLabels[source], count: pages.length, index: context.indexOf(pages[0]) } as const;
}

export function cardAction(choice: CardChoice, file: ReturnType<typeof cardAnswerFile>, hasQuestions: boolean) {
  const paper = isCardPaper(choice);
  return {
    label: paper ? 'AI 解题并匹配答题卡' : choice === 'demo' ? '识别示范卡答案' : '识别参考答案',
    enabled: file?.source === choice && (!paper || hasQuestions),
  };
}

export function cardPaperImport(card_paper: CardPaper, paths: string[], mode?: 'feeder' | 'feeder_duplex') {
  const source = { kind: 'context' as const, answer_key: true, card_paper };
  return mode
    ? { ...source, paths: [], scan: true, scan_mode: mode, duplex: mode === 'feeder_duplex', physical: true }
    : { ...source, paths };
}
