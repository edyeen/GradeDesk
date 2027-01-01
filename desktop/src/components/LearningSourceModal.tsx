import { useLayoutEffect, useRef, useState } from 'react';
import { api, pickOpenFiles } from '../api';
import type { WorkspaceState } from '../types';
import { canSuggest, firstProblem, learningSource, missingPaper, previewSuggestions, supportsSuggestions,
  type EditField, type LearningSource, type ManualEdits, type SourcePrivacy } from '../learningSource';
import { LearningSourceEditor } from './LearningSourceEditor';
import { Modal } from './Modal';

type Props = {
  batchId: string; label: string; projectId: string;
  name: string; setName: (name:string)=>void;
  day: string; setDay: (day:string)=>void;
  onClose: ()=>void; onNotify:(message:string)=>void; onStateChange:(state: WorkspaceState)=>void;
};

const button = 'shrink-0 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:border-teal-500 disabled:opacity-40';
const primary = 'shrink-0 rounded-lg bg-teal-700 px-3 py-2 text-xs font-medium text-white hover:bg-teal-800 disabled:opacity-40';
const input = 'mt-1 block w-full min-w-0 rounded-lg border border-slate-200 px-2 py-1.5 text-sm';
const origins = {none:'缺少完整试题', paper:'已载入对应试题', student:'学生已作答试题', import:'已补传试题', exercise:'普通练习'};
// 确认原题会触发打印页刷新、弹窗重新挂载。窗口内只记禁发，不记发送许可。
const localOnly = new Set<string>();

export function LearningSourceModal({batchId, label, projectId, name, setName, day, setDay, onClose, onNotify, onStateChange}: Props) {
  const [source, setSource] = useState<LearningSource | null>(null);
  const [editing, setEditing] = useState(false);
  const [reusable, setReusable] = useState(false);
  const [checked, setChecked] = useState(false);
  const [suggested, setSuggested] = useState(false);
  const scopeKey = (s:LearningSource) => JSON.stringify([projectId, batchId, s.source]);
  const [privacy, setPrivacy] = useState<SourcePrivacy>('unknown');
  const [focusError, setFocusError] = useState(0);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState('');
  const [writing, setWriting] = useState(false);
  const edits = useRef<ManualEdits>(new Map());
  const pending = useRef(false);
  const version = useRef(0);
  const dirty = suggested || edits.current.size > 0;
  const problem = source && firstProblem(source);
  const missing = source && missingPaper(source);

  function reset(next: LearningSource) {
    if (!next.token) throw new Error('归档资料已失效，请重新载入。');
    edits.current.clear();
    setSuggested(false);
    setChecked(false);
    setFocusError(0);
    setSource(next);
    setPrivacy(localOnly.has(scopeKey(next)) ? 'local' : 'unknown');
    const ready = next.confirmed && !missingPaper(next);
    setReusable(ready);
    setEditing(next.card && !ready);
  }

  async function run(title: string, task: (active:()=>boolean)=>Promise<void>, write = false) {
    if (pending.current) return;
    const id = ++version.current;
    const active = () => version.current === id;
    pending.current = true;
    setWriting(write);
    setBusy(title);
    setError('');
    try { await task(active); }
    catch (e) { if (active()) setError((e as Error).message); }
    finally {
      if (active()) { pending.current = false; setBusy(''); setWriting(false); }
    }
  }

  function reload() {
    void run('正在准备原题…', async active => {
      const next = await learningSource.prepare(batchId);
      if (active()) reset(next);
    });
  }

  useLayoutEffect(() => {
    let mounted = true;
    queueMicrotask(() => { if (mounted) reload(); });
    return () => { mounted = false; version.current++; pending.current = false; };
  }, [batchId]);

  function discard() {
    return !dirty || window.confirm('尚未确认的原题和能力修改将丢失，继续吗？');
  }

  function close() {
    if (writing || !discard()) return;
    version.current++;
    onClose();
  }

  function replacePaper() {
    if (!source || !discard()) return;
    void run('正在导入…', async active => {
      const paths = await pickOpenFiles('选择完整试题 PDF 或按顺序选择图片', ['pdf','png','jpg','jpeg']);
      if (!paths.length || !active()) return;
      const next = await learningSource.prepare(batchId, {paths, token:source.token});
      if (active()) reset(next);
    });
  }

  function edit(index: number, field: EditField, value: string | number) {
    if (!source || pending.current) return;
    const row = source.rows[index];
    const fields = edits.current.get(row.id) ?? new Set<EditField>();
    edits.current.set(row.id, fields.add(field));
    setChecked(false);
    setSource({...source, confirmed:false, rows:source.rows.map((r,i) => i === index ? {...r,[field]:value} : r)});
  }

  function suggest() {
    if (!source || pending.current || !canSuggest(source, privacy)) return;
    const scope = source.card ? `${origins[source.source]}的全部 ${source.pages} 页图像、学科、题号和题型` : '当前框中显示的题干、学科、题号和题型';
    if (!window.confirm(`仅发送${scope}给 AI，不发送成绩。若含学生作答、姓名或学号等个人信息，请取消并选“仅本机核对”。\n模型调用可能计费，保留本次手动修改。已核实来源无上述内容，确认发送吗？`)) return;
    void run('AI 正在匹配与标注…', async active => {
      const next = await learningSource.suggest(source, true, privacy);
      if (!active()) return;
      setSource(previewSuggestions(source, next, edits.current));
      setChecked(false);
      setSuggested(true);
    });
  }

  function save() {
    if (!source || !checked || problem) return;
    void run('正在保存…', async active => {
      const saved = await learningSource.confirm(source, checked);
      if (!active()) return;
      if (!saved.confirmed || missingPaper(saved)) throw new Error('原题尚未确认，请核对后重试。');
      reset({...saved, vocabulary:saved.vocabulary ?? source.vocabulary});
      const state = await api.projectState();
      if (!active()) return;
      if (state.project.id !== projectId) throw new Error('已切换项目，请关闭并重新进入。');
      onStateChange(state);
      onNotify('原题与能力已确认，可继续归档。');
    }, true);
  }

  function archive() {
    if (!source || editing) return;
    void run('正在归档…', async active => {
      const result = await learningSource.archive(batchId, name, day, source);
      if (!active()) return;
      onClose();
      const skipped = [result.unbound && `未配对 ${result.unbound} 份`, result.pending && `待核 ${result.pending} 份`].filter(Boolean);
      onNotify(`已归档 ${result.saved_rows} 条做题记录` + (skipped.length ? '，跳过' + skipped.join('、') : ''));
    }, true);
  }

  const showRows = source && editing && !missing;
  return <Modal open title={editing ? '核对原题与能力' : '归档到班级学情库'} subtitle={label}
    onClose={close} widthClass={showRows ? 'max-w-6xl' : 'max-w-xl'} scrollResetKey={String(editing)}
    footer={<div className="flex w-full flex-wrap items-center justify-end gap-2 text-xs">
      {error && <div role="alert" className="flex w-full items-center gap-2 text-red-700">
        <span className="max-h-14 flex-1 overflow-auto break-all">{error}</span>
        <button className={button} disabled={!!busy} onClick={() => {if (discard()) reload();}}>重新载入</button>
      </div>}
      {busy ? <span role="status" className="mr-auto text-teal-700">{busy}</span>
        : showRows && (problem ? <button className="mr-auto text-left font-medium text-amber-800 underline"
            onClick={() => setFocusError(n=>n+1)}>{problem.message}</button>
          : <label className="mr-auto flex items-center gap-1.5">
            <input type="checkbox" checked={checked} onChange={e=>setChecked(e.target.checked)} className="accent-teal-700" />
            {source.card ? '已核对整卷齐全，题号与原题一一对应' : '已逐题核对原题和能力标注'}
          </label>)}
      <button className={button} onClick={close} disabled={writing}>取消</button>
      {showRows ? <button className={primary} disabled={!!busy || !checked || !!problem} onClick={save}>保存并确认原题</button>
        : !editing && <button className={primary} disabled={!!busy || !source} onClick={e=>{if (e.detail < 2) archive();}}>确认归档</button>}
    </div>}>
    {!source ? <div className="text-sm text-slate-500">{error ? '无法准备归档资料' : '正在载入…'}</div>
      : !editing ? <div className="space-y-3 text-xs text-slate-600">
        <div className="grid grid-cols-[1fr_10rem] gap-3">
          <label>作业名称<input value={name} disabled={!!busy} onChange={e=>setName(e.target.value)} className={input} /></label>
          <label>作业日期<input type="date" value={day} disabled={!!busy} onChange={e=>setDay(e.target.value)} className={input} /></label>
        </div>
        <div className="flex items-center justify-between gap-2 rounded-lg bg-teal-50 p-2 text-teal-900">
          <span>{source.confirmed ? '原题已确认，可复用' : '普通练习可直接归档'}</span>
          <button className={button} disabled={!!busy} onClick={() => setEditing(true)}>核对原题与能力</button>
        </div>
        <p>仅归档已核对且已配对的记录，重复归档会更新本批次。</p>
      </div> : <div className="space-y-2 text-xs text-slate-700">
        <div className="flex flex-wrap items-center gap-2">
          <strong className="mr-auto">{[source.subject, origins[source.source], source.rows.length+' 题'].filter(Boolean).join(' · ')}</strong>
          {source.card && <button className={button} disabled={!!busy} onClick={replacePaper}>{missing ? '补传完整试题' : '更换原卷'}</button>}
          {supportsSuggestions(source) && <>
            <select aria-label="原题隐私" disabled={!!busy} value={privacy}
              className="max-w-full rounded-lg border border-slate-200 bg-white px-2 py-1.5"
              onChange={e=>{
                const value = e.target.value as SourcePrivacy;
                if (value === 'local') localOnly.add(scopeKey(source));
                else localOnly.delete(scopeKey(source));
                setPrivacy(value);
              }}>
              <option value="unknown" disabled>{source.source === 'import' ? '使用 AI 前请核对来源' : '原题隐私 · 发送前核对'}</option>
              <option value="local">含学生作答或个人信息，仅本机核对</option>
              <option value="clean">无学生作答及个人信息</option>
            </select>
            <button className={button} onClick={suggest} disabled={!!busy || !canSuggest(source, privacy)}>
              {suggested || reusable ? 'AI 重新匹配与标注' : 'AI 匹配与标注'}
            </button>
          </>}
          {(!source.card || reusable) && <button className={button} disabled={!!busy} onClick={() => {
            if (!discard()) return;
            if (dirty) reload(); else setEditing(false);
          }}>返回归档</button>}
        </div>
        {missing ? <p className="rounded-lg bg-amber-50 p-3 text-amber-900">答题卡缺少完整试题。请补传同版完整试题 PDF 或按页序选择图片，勿上传学生答卷。</p>
          : <>
            <p className="text-slate-600">
              {source.source === 'student' ? '学生已作答试题仅供本机核对。使用 AI 请换成无个人信息的空白原卷。'
                : suggested ? 'AI 建议尚未保存，请核对题干、选项和考点。' : '请保留必要题干和选项。能力领域与具体考点可同时留空。'}
              {!!source.vocabulary?.length && '可复用本班本学科已核对的标签，名称一致便于合并统计。'}
            </p>
            <LearningSourceEditor key={source.token} source={source} disabled={!!busy} onEdit={edit} focusError={focusError}/>
          </>}
      </div>}
  </Modal>;
}
