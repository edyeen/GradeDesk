import { request } from './api.ts';
import { questionTitle } from './cardNumbers.ts';

export interface SourceRow {
  id: string;
  label: string;
  group: string;
  kind: string;
  page: number;
  prompt: string;
  domain: string;
  skill: string;
}
export interface LearningSource {
  token: string;
  card: boolean;
  subject: string;
  source: 'none' | 'paper' | 'student' | 'import' | 'exercise';
  pages: number;
  confirmed: boolean;
  rows: SourceRow[];
  vocabulary?: Pick<SourceRow, 'domain' | 'skill'>[];
}

export type SourcePrivacy = 'unknown' | 'local' | 'clean';
export type EditField = 'page' | 'prompt' | 'domain' | 'skill';
export type ManualEdits = Map<string, Set<EditField>>;

export function vocabularyOptions(vocabulary: LearningSource['vocabulary']) {
  const groups = new Map<string, Set<string>>();
  for (const pair of vocabulary ?? []) {
    const domain = pair.domain.trim(), skill = pair.skill.trim();
    if (!domain || !skill) continue;
    if (!groups.has(domain)) groups.set(domain, new Set());
    groups.get(domain)!.add(skill);
  }
  return groups;
}

export function missingPaper(s: LearningSource) {
  return s.card && (s.source === 'none' || s.pages < 1);
}

export function supportsSuggestions(s: LearningSource) {
  return s.rows.length > 0 && s.source !== 'student' && !missingPaper(s)
    && (s.card ? s.source === 'paper' || s.source === 'import' : s.source === 'exercise');
}

export function canSuggest(s: LearningSource, privacy: SourcePrivacy = 'unknown') {
  return supportsSuggestions(s) && (privacy === 'clean' || (privacy === 'unknown' && s.source !== 'import'));
}

export function rowProblem(s: LearningSource, row: SourceRow) {
  if (s.card && (!Number.isInteger(row.page) || row.page < 1 || row.page > s.pages)) return '请填写原卷页码';
  if (!row.prompt.trim()) return '请补齐题干和必要选项';
  if (!!row.domain.trim() !== !!row.skill.trim()) return '能力领域与具体考点请成对填写或同时留空';
  return '';
}

export function firstProblem(s: LearningSource) {
  if (missingPaper(s)) return { message: '请先补传完整试题', index: -1 };
  if (!s.rows.length) return { message: '没有可核对的题目', index: -1 };
  const index = s.rows.findIndex(row => rowProblem(s, row));
  if (index < 0) return null;
  const row = s.rows[index];
  return { message: questionTitle(row) + ' · ' + rowProblem(s, row), index };
}

// 用题目身份对齐，沿用服务端的新令牌。老师清空的字段也算手动修改。
export function previewSuggestions(current: LearningSource, proposed: LearningSource, edits: ManualEdits): LearningSource {
  const byId = new Map(proposed.rows.map(row => [row.id, row]));
  if (!proposed.token || current.card !== proposed.card || current.source !== proposed.source ||
      current.pages !== proposed.pages || byId.size !== current.rows.length || proposed.rows.length !== byId.size ||
      current.rows.some(row => !byId.has(row.id))) {
    throw new Error('原题或题目列表已变化，请重新载入。');
  }
  return { ...proposed, vocabulary: proposed.vocabulary ?? current.vocabulary, confirmed: false, rows: current.rows.map(row => {
    const suggestion = byId.get(row.id)!;
    const manual = edits.get(row.id);
    const keepSkill = manual?.has('domain') || manual?.has('skill') ||
      (!suggestion.domain.trim() && !suggestion.skill.trim());
    return {
      ...row,
      page: manual?.has('page') || !suggestion.page ? row.page : suggestion.page,
      prompt: manual?.has('prompt') || !suggestion.prompt.trim() ? row.prompt : suggestion.prompt,
      domain: keepSkill ? row.domain : suggestion.domain,
      skill: keepSkill ? row.skill : suggestion.skill,
    };
  }) };
}

function post<T>(path: string, body: unknown) {
  return request<T>('/api/learning/' + path, { method: 'POST', body: JSON.stringify(body) });
}

export const learningSource = {
  prepare: (batch_id: string, replace?: {paths: string[]; token: string}) =>
    post<LearningSource>('source/prepare', replace ? {batch_id, paths: replace.paths, token: replace.token} : {batch_id}),
  page: (token: string, page: number) =>
    request<{image:string}>('/api/learning/source/page?' + new URLSearchParams({token, page:String(page)})),
  async suggest(s: LearningSource, consent: boolean, privacy: SourcePrivacy = 'unknown') {
    if (!canSuggest(s, privacy) || consent !== true || !s.token) throw new Error('请检查原卷并明确同意后再使用 AI。');
    const prompts = s.card ? undefined : s.rows.map(({id, prompt}) => ({id, prompt}));
    return post<LearningSource>('source/suggest', {token: s.token, consent: true, prompts});
  },
  async confirm(s: LearningSource, checked: boolean) {
    const problem = firstProblem(s);
    if (problem || checked !== true || !s.token) throw new Error(problem?.message || '请先逐题核对。');
    const rows = s.rows.map(({id,label,group,kind,page,prompt,domain,skill}) =>
      ({id,label,group,kind,page,prompt:prompt.trim(),domain:domain.trim(),skill:skill.trim()}));
    return post<LearningSource>('source/confirm', {token:s.token, rows, confirmed:true});
  },
  async archive(batch_id: string, name: string, day: string, s: LearningSource) {
    if (!batch_id || (s.card && (!s.confirmed || !s.token || missingPaper(s)))) throw new Error('请先确认本批完整原卷。');
    return post<{saved_rows:number; unbound:number; pending:number}>('archive',
      { batch_id, name, day, ...(s.confirmed ? { source_token:s.token } : {}) });
  },
};
