import { useEffect, useMemo, useRef, useState } from 'react';
import { api, subscribeTask } from '../api';
import { studentAi, type Model } from '../studentAiReview';
import { eligibleHeaders, headerActions, type Comparison, type HeaderPreview, type Saved } from '../rosterAi';
import type { BatchSummary } from '../types';
import { Modal } from './Modal';

const button = 'rounded-lg border px-3 py-2 text-sm disabled:opacity-50';
const primary = button + ' bg-teal-800 text-white';
const toggle = (ids: number[], id: number) => ids.includes(id) ? ids.filter(i => i !== id) : [...ids,id];

export function RosterAiModal({ batch, onClose, onSaved }: {
  batch: BatchSummary; onClose: () => void; onSaved: (result: Saved, count: number) => void;
}) {
  const actions = useMemo(() => headerActions(batch.id), [batch.id]);
  const sheets = eligibleHeaders(batch.submissions);
  const [models, setModels] = useState<Model[]>([]);
  const [model, setModel] = useState(0);
  const [selection, select] = useState<number[]>([]);
  const [preview, setPreview] = useState<HeaderPreview>();
  const [loaded, setLoaded] = useState<number[]>([]);
  const [consent, setConsent] = useState(false);
  const [results, setResults] = useState<Comparison>();
  const [adopt, setAdopt] = useState<number[]>([]);
  const [busy, setBusy] = useState('');
  const [error, setError] = useState('');
  const [task, setTask] = useState('');
  const live = useRef(true);
  const pending = useRef('');
  const session = useRef('');
  const cancelled = useRef(false);
  const ready = !!preview && preview.items.every(i => loaded.includes(i.index));

  useEffect(() => {
    live.current = true;
    let active = true;
    studentAi.models().then(list => {
      if (!active) return;
      setModels(list);
      if (!list.length) setError('请先在模型设置中配置视觉模型。');
    }).catch(e => { if (active) setError(e.message); });
    return () => {
      live.current = active = false;
      if (pending.current) void api.cancelTask(pending.current).catch(() => {});
      if (session.current) void actions.discard(session.current);
    };
  }, [actions]);

  function reset() {
    if (session.current) void actions.discard(session.current);
    session.current = '';
    setPreview(undefined);
    setLoaded([]);
    setConsent(false);
    setAdopt([]);
    setResults(undefined);
    setError('');
  }

  async function inspect() {
    if (busy || !models[model] || !batch.classroom || !selection.length) return;
    reset();
    setBusy('本机裁取卷头…');
    try {
      const data = await actions.preview(batch.classroom.id, models[model], sheets.filter(s => selection.includes(s.index)));
      if (!live.current) { void actions.discard(data.preview_id); return; }
      session.current = data.preview_id;
      setPreview(data);
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(''); }
  }

  async function send() {
    if (busy || !preview || !ready || !consent || results) return;
    setBusy('准备发送…');
    setConsent(false);
    cancelled.current = false;
    setError('');
    try {
      const { id } = await actions.start(preview.preview_id, consent);
      if (!live.current) { await api.cancelTask(id); return; }
      pending.current = id;
      setTask(id);
      const done = await subscribeTask<{proposal_id: string}>(id, s => {
        if (!cancelled.current) setBusy(s.message || '正在重读…');
      });
      pending.current = '';
      setTask('');
      if (done.status === 'done' && done.result) session.current = done.result.proposal_id;
      if (!live.current || cancelled.current || done.status === 'cancelled') {
        reset();
        setError('已停止，原配对保留。已发出的请求可能计费。');
      } else if (done.status === 'done' && done.result) {
        setBusy('正在本机核对名单…');
        setResults(await actions.compare(done.result.proposal_id));
      } else throw new Error(done.error || '未取得重读建议，原配对保留。');
    } catch (e) {
      if (pending.current) void api.cancelTask(pending.current).catch(() => {});
      reset();
      setError((e as Error).message);
    } finally {
      pending.current = '';
      setTask('');
      setBusy('');
    }
  }

  async function save() {
    if (busy || !results || !adopt.length) return;
    setBusy('保存建议…');
    setError('');
    try {
      const saved = await actions.apply(session.current, adopt);
      if (live.current) onSaved(saved, adopt.length);
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(''); }
  }

  const footer = <div className="flex w-full flex-wrap items-center justify-end gap-2">
    <span className="mr-auto text-xs text-slate-600" role="status">{busy || error}</span>
    {task ? <button className={button} onClick={() => {
      cancelled.current = true;
      setBusy('正在停止…');
      void api.cancelTask(task).catch(e => setError(e.message));
    }}>停止</button> : <>
      <button className={button} disabled={!!busy} onClick={onClose}>关闭</button>
      {preview && <button className={button} disabled={!!busy} onClick={reset}>重选</button>}
      {!preview ? <button className={primary} disabled={!!busy || !selection.length || !models.length}
        onClick={inspect}>本机预览 {selection.length} 份</button>
        : results ? <button className={primary} disabled={!!busy || !adopt.length}
          onClick={save}>采用 {adopt.length} 份建议</button>
          : <button className={primary} disabled={!!busy || !ready || !consent}
            onClick={send}>发送 {preview.items.length} 份并重读</button>}
    </>}
  </div>;

  return <Modal open title="AI 重读卷头" subtitle={batch.name + ' · ' + (preview?.classroom || batch.classroom?.name)}
    onClose={() => { if (!busy) onClose(); }} footer={footer}>
    <div className="space-y-3 text-sm">
      {!preview ? <>
        <select aria-label="卷头识别模型" className="w-full rounded-lg border p-2" disabled={!!busy}
          value={model} onChange={e => setModel(Number(e.target.value))}>
          {models.map((m,i) => <option key={i} value={i}>{m.label}</option>)}
        </select>
        <p>仅选本班未锁定的学生卷。先在本机预览，确认后才发送卷头裁图，可能含姓名学号，可能计费。</p>
        <div className="flex flex-wrap gap-2">
          {['全部未锁定','已有建议','未配对','清空'].map((label,k) =>
            <button key={k} className={button} disabled={!!busy}
              onClick={() => select(sheets.filter(s => k === 0 || (k === 1 && s.student_id) || (k === 2 && !s.student_id))
                .map(s => s.index))}>{label}</button>)}
        </div>
        {!sheets.length && <p>本批次没有可重读的卷头。</p>}
        {sheets.map(s => <label key={s.index} className="flex items-center gap-2">
          <input type="checkbox" disabled={!!busy} checked={selection.includes(s.index)}
            onChange={() => select(old => toggle(old,s.index))} />
          原纸 {s.sheet_no} · {s.student_name || '未配对'}
        </label>)}
      </> : <>
        <p className="break-words">{preview.model} · {preview.host} · {preview.items.length} 份</p>
        {results ? <p>勾选要替换的建议。未勾选的配对将保留，采用后仍需确认身份。</p> :
          <p className="rounded-lg bg-amber-50 p-3 text-amber-950">仅发送下列卷头裁图，可能含姓名、学号。逐份请求可能计费，停止前发出的请求也可能计费。名单只在本机匹配。</p>}
        {preview.items.map(item => {
          const result = results?.[item.index];
          return <div key={item.index} className="space-y-2 rounded-lg border p-3">
            <p>原纸 {item.sheet_no} · 当前 {item.before}</p>
            <img src={item.image} alt={'原纸 ' + item.sheet_no + ' 即将发送的卷头裁图'} className="w-full"
              onLoad={() => setLoaded(old => old.includes(item.index) ? old : [...old,item.index])}
              onError={() => setError('卷头加载失败，请重选。')} />
            {result && <label className="flex items-center gap-2 text-teal-900">
              {result.changed && <input type="checkbox" checked={adopt.includes(item.index)} disabled={!!busy}
                onChange={() => setAdopt(old => toggle(old,item.index))} />}
              AI 建议 · {result.after}{result.changed ? '' : '（保留原配对）'}
            </label>}
          </div>;
        })}
        {!results && <label className="flex items-start gap-2 rounded-lg bg-amber-50 p-3 text-amber-950">
          <input type="checkbox" className="mt-1" disabled={!ready || !!busy} checked={consent}
            onChange={e => setConsent(e.target.checked)} />
          我已核对所有裁图并获授权，同意本次发送至所选模型。
        </label>}
      </>}
    </div>
  </Modal>;
}
