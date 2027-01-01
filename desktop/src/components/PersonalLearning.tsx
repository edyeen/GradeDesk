import { useLayoutEffect, useRef, useState } from 'react';
import { BookOpenCheck, Check, RefreshCw, Sparkles } from 'lucide-react';
import { pickSaveFile } from '../api';
import type { CorrectionPaper, LearningWrongItem, PersonalProfile } from '../types';
import { correctionKeys, outputs, practicePost, practiceRequest, printRequest } from '../personalPractice';
import type { PracticeDraft, PracticeItem, PracticeKind } from '../personalPractice';

interface Props {
  profile: PersonalProfile;
  classId: string;
  studentId: string;
  paper: CorrectionPaper;
  onPaper: (paper: CorrectionPaper) => void;
  rows: LearningWrongItem[];
  disabled: boolean;
  onSelect: (keys: string[]) => void;
  onNotify: (message: string) => void;
}

const field = 'min-w-0 rounded-lg border border-slate-200 bg-white px-2.5 py-2 text-xs text-slate-800 outline-none focus:border-teal-600';
const button = 'inline-flex items-center justify-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-40';
const primary = 'inline-flex items-center justify-center gap-1.5 rounded-lg bg-teal-700 px-3 py-2 text-xs font-semibold text-white hover:bg-teal-800 disabled:opacity-40';
const levels = ['', '小学低年级', '小学中年级', '小学高年级', '初中', '高中'];
const fields = [
  ['type', '题型', 1], ['answer', '参考答案', 1], ['prompt', '题干与选项', 3], ['explanation', '解析', 3],
] as const;

function percent(value: number | null) {
  return value == null ? '未作答' : Number(value.toFixed(1)) + '%';
}

export function PersonalLearning({profile, classId, studentId, rows, paper, onPaper, disabled, onSelect, onNotify}: Props) {
  const [selected, setSelected] = useState(profile.targets[0]?.key);
  const [count, setCount] = useState(3);
  const [level, setLevel] = useState('');
  const [draft, setDraft] = useState<PracticeDraft | null>(null);
  const [checked, setChecked] = useState(false);
  const [busy, setBusy] = useState('');
  const [error, setError] = useState('');
  const [query, setQuery] = useState('');
  const [localDraft, setLocalDraft] = useState(false);
  const version = useRef(0);
  const pending = useRef(false);
  const target = profile.targets.find(t => t.key === selected);
  const keys = target ? correctionKeys(target, rows) : [];
  const priority = profile.targets.filter(t => t.status === '优先巩固').length;
  const filtered = profile.targets.filter(t =>
    [t.subject, t.domain, t.skill, t.status].join(' ').toLowerCase().includes(query.trim().toLowerCase()));

  useLayoutEffect(() => () => { version.current++; pending.current = false; }, []);

  function select(key: string) {
    if (key === selected || pending.current || (draft && !window.confirm('更换考点会清除当前练习草稿，继续吗？'))) return;
    setSelected(key);
    setChecked(false);
    setDraft(null);
    setError('');
    onSelect([]);
  }

  async function run(title: string, action: (active: () => boolean) => Promise<void>) {
    if (pending.current || disabled) return;
    const id = ++version.current;
    const active = () => version.current === id;
    pending.current = true;
    setBusy(title);
    setError('');
    try { await action(active); }
    catch (e) { if (active()) setError((e as Error).message); }
    finally { if (active()) { setBusy(''); pending.current = false; } }
  }

  function generate(local: boolean) {
    if (!target || disabled || pending.current) return;
    const warning = draft ? '生成成功后将替换当前草稿。' : '';
    if (local && draft && !window.confirm(warning + '继续吗？')) return;
    if (!local && !window.confirm('仅将以下出题条件发给拆题模型，请确认不含个人信息。\n' +
        [target.subject, target.domain, target.skill, level || '按考点选学段', count + ' 题'].join(' · ') +
        '\n不会发送学生记录或原题。调用可能计费。' + warning + '确认出题吗？')) return;
    void run(local ? '本机正在出题…' : 'AI 正在编写练习…', async active => {
      const data = await practicePost<PracticeDraft>('generate',
        practiceRequest(classId, studentId, target, count, level, local, !local));
      if (!active()) return;
      setChecked(false);
      setDraft(data);
      setLocalDraft(local);
    });
  }

  function edit(i: number, name: keyof PracticeItem, value: string) {
    if (!draft || pending.current) return;
    setChecked(false);
    setError('');
    setDraft({ ...draft, items: draft.items.map((old, j) => j === i ? {...old, [name]: value} : old),
      issues: draft.issues.map((old, j) => j === i ? '' : old) });
  }

  function save(kind: PracticeKind) {
    if (!target || !draft || !checked) return;
    void run('正在保存…', async active => {
      const project = kind === 'project';
      const title = outputs[kind];
      const path = await pickSaveFile('导出' + title, title + (project ? '.gradedesk.json' : '.pdf'), [project ? 'json' : 'pdf']);
      if (!path || !active()) return;
      const result = await practicePost<{path: string}>('export',
        printRequest(classId, studentId, target.key, draft, paper, kind, path, checked));
      if (active()) onNotify('已保存' + title + '到 ' + result.path);
    });
  }

  return <section className="rounded-xl border border-slate-200 bg-white text-sm">
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 border-b border-slate-100 px-4 py-3">
      <h3 className="inline-flex items-center gap-2 font-semibold text-slate-900">
        <BookOpenCheck className="h-4 w-4 text-teal-700" />个人能力与巩固
      </h3>
      {priority > 0 && <span className="rounded-full bg-amber-50 px-2.5 py-1 text-xs font-medium text-amber-800">优先巩固 {priority} 项</span>}
      <div className="ml-auto text-xs text-slate-600">已标注 {profile.covered}/{profile.total} 题次 · 未标注 {profile.unmapped} · 空白 {profile.blank}</div>
    </div>
    {!target ? <p className="p-4 text-sm text-slate-600">暂无可归类的考点。请在第 5 步核对原题，补充能力和考点后重新归档。</p> :
      <div className="grid min-w-0 gap-4 p-4 md:grid-cols-[minmax(180px,32%)_minmax(0,1fr)]">
        <div className="min-w-0">
          {profile.targets.length > 5 && <input className={field + ' mb-2 w-full'} aria-label="查找能力或考点"
            placeholder="查找学科、能力或考点" value={query} onChange={e => setQuery(e.target.value)} />}
          <div className="max-h-56 space-y-1 overflow-y-auto pr-1">
            {!filtered.length && <p className="p-2 text-xs text-slate-500">没有匹配的考点</p>}
            {filtered.map(t => <button key={t.key} type="button" disabled={!!busy}
              aria-pressed={t.key === selected} onClick={() => select(t.key)}
              className={'w-full rounded-lg border p-2.5 text-left text-xs ' + (t.key === selected ?
                'border-teal-500 bg-teal-50 text-teal-950' : 'border-transparent text-slate-700 hover:bg-slate-50')}>
              <div className="flex items-start justify-between gap-2">
                <span className="break-words font-semibold [overflow-wrap:anywhere]">{t.skill}</span>
                <span className="shrink-0 font-mono">{percent(t.rate)}</span>
              </div>
              <div className="mt-1.5 flex justify-between gap-2">
                <span className="truncate text-slate-500">{t.subject} · {t.domain}</span>
                <span className={'shrink-0 ' + (t.status === '优先巩固' ? 'text-amber-800' : 'text-teal-700')}>{t.status}</span>
              </div>
            </button>)}
          </div>
        </div>
        <div className="min-w-0 space-y-3">
          <div>
            <div className="font-semibold text-slate-900 [overflow-wrap:anywhere]">{target.subject} · {target.domain} · {target.skill}</div>
            <div className="mt-1.5 text-xs text-slate-600">{target.assignments} 份作业 · 答对 {target.correct} · 半对 {target.partial} · 答错 {target.wrong} · 空白 {target.blank}</div>
          </div>
          <details key={target.key} className="text-xs">
            <summary className="cursor-pointer text-teal-800">查看 {target.examples.length} 条判分记录</summary>
            <div className="mt-1 max-h-40 divide-y overflow-y-auto">
              {target.examples.map((e,i) => <div key={i} className="py-2">
                <div className="flex justify-between gap-2 text-slate-500">
                  <span className="truncate">{e.date} · {e.assignment_name} · 第 {e.ordinal} 题</span>
                  <span className="shrink-0 font-medium">{e.is_blank ? '空白' : e.verdict === 'correct' ? '答对' : e.verdict === 'partial' ? '半对' : '答错'}</span>
                </div>
                <p className="mt-1 whitespace-pre-line text-slate-700 [overflow-wrap:anywhere]">{e.prompt}</p>
              </div>)}
            </div>
          </details>
          <div className="flex flex-wrap items-center gap-2">
            <select className={field} aria-label="巩固题数量" disabled={!!busy} value={count} onChange={e => setCount(+e.target.value)}>
              {[1,3,5,8,10].map(n => <option key={n} value={n}>{n} 题</option>)}
            </select>
            <select className={field} aria-label="AI 出题学段" value={level} disabled={!!busy} onChange={e => setLevel(e.target.value)}>
              {levels.map(l => <option value={l} key={l}>{l || 'AI 自动选学段'}</option>)}
            </select>
            {target.local && <button className={primary} disabled={disabled || !!busy} onClick={() => generate(true)}>
              <RefreshCw className="h-3.5 w-3.5" />{draft ? '本机换题' : '本机出题'}</button>}
            <button className={target.local ? button : primary} disabled={disabled || !!busy} onClick={() => generate(false)}>
              <Sparkles className="h-3.5 w-3.5" />{draft ? 'AI 重新出题' : 'AI 出巩固题'}</button>
          </div>
          {!!keys.length && <button type="button" className="text-xs text-teal-800 underline underline-offset-2 disabled:opacity-40"
            disabled={disabled || !!busy} onClick={() => onSelect(keys)}>勾选本考点的 {keys.length} 道近期错题与半对题，加入订正单</button>}
        </div>
      </div>}
    {busy && <div role="status" className="px-4 pb-3 text-sm text-teal-800">{busy}</div>}
    {error && !draft && <p role="alert" className="px-4 pb-3 text-red-700">{error}</p>}
    {draft && <div className="space-y-3 border-t border-slate-100 bg-slate-50/60 p-4">
      <h4 className="font-semibold">{localDraft ? '本机练习' : 'AI 练习'}草稿 · {draft.items.length} 题</h4>
      {draft.items.map((item,i) => <fieldset key={i} disabled={!!busy} className="rounded-xl border border-slate-200 bg-white px-3 pb-3">
        <legend className="px-1 text-xs font-medium text-slate-600">第 {i+1} 题</legend>
        {draft.issues?.[i] && <p className="mb-2 text-xs font-medium text-amber-800">{draft.issues[i]}</p>}
        <div className="grid gap-2 sm:grid-cols-2">
          {fields.map(([name,title,height]) => <label className="min-w-0 text-xs text-slate-500" key={name}>
            {title}
            <textarea className={field + ' mt-1 block w-full resize-y text-sm leading-5'} rows={height}
              value={item[name]} onChange={e => edit(i,name,e.target.value)} />
          </label>)}
        </div>
      </fieldset>)}
      <label className="inline-flex items-center gap-2 text-xs text-slate-700">
        <input type="checkbox" checked={checked} className="accent-teal-700" onChange={e => setChecked(e.target.checked)} />
        已核对题干、答案与解析，学生卷只含题目
      </label>
      <div className="flex flex-wrap gap-2">
        <select className={field} aria-label="巩固练习纸型" value={paper} disabled={!!busy}
          onChange={e => onPaper(e.target.value as CorrectionPaper)}>
          <option value="A4">A4</option><option value="16K">16K · 195×270 mm</option>
        </select>
        {(['student','teacher','project'] as const).map(kind => <button key={kind} type="button" disabled={!checked || !!busy || disabled}
          onClick={() => save(kind)} className={kind === 'student' ? primary : button}>
          {kind === 'student' && <Check className="h-3.5 w-3.5" />}导出{outputs[kind]}{kind === 'project' ? '' : ' PDF'}
        </button>)}
      </div>
      {error && <p role="alert" className="text-red-700">{error}</p>}
      <p className="text-xs text-slate-600">打开回测作业，确认答案后批改。归档到同一学生即可跟踪该考点。</p>
    </div>}
    <details className="border-t border-slate-100 px-4 py-2.5 text-xs text-slate-500">
      <summary className="cursor-pointer">如何判断薄弱项</summary>
      <p className="mt-2 leading-5">同一考点在两份不同作业中失分，建议优先巩固。连续两份全对后标为近期稳定。得分率按已作答的题次计算，半对计一半，空白和缺交单列或排除。未标注的题不参与能力判断。</p>
    </details>
  </section>;
}
