import { useEffect, useRef, useState } from 'react';
import { api, subscribeTask } from '../api';
import { scopes, studentAi, type Target, type Model, type Scope, type Preview, type Proposal, type Applied } from '../studentAiReview';
import { Modal } from './Modal';

const verdicts = { correct:'对', incorrect:'错', partial:'半对', needs_review:'待核对' };
const button = 'rounded-lg border px-3 py-2 text-sm disabled:opacity-50';
const primary = button + ' bg-teal-800 text-white';
type Props = { target: Target; onClose: () => void; onApplied: (result: Applied) => void };

export function StudentAiReview({ target, onClose, onApplied }: Props) {
  const [models, setModels] = useState<Model[]>([]);
  const [model, setModel] = useState(0);
  const [scope, setScope] = useState<Scope>('item');
  const [preview, setPreview] = useState<Preview>();
  const [consent, setConsent] = useState(false);
  const [busy, setBusy] = useState('');
  const [task, setTask] = useState('');
  const [proposal, setProposal] = useState<Proposal>();
  const [applied, setApplied] = useState<string[]>([]);
  const [error, setError] = useState('');
  const alive = useRef(false);
  const pending = useRef('');
  const cancelled = useRef(false);
  useEffect(() => {
    alive.current = true;
    let current = true;
    studentAi.models().then(list => {
      if (!current) return;
      setModels(list);
      if (!list.length) setError('请先在模型设置中配置可读图的模型。');
    }).catch(e => { if (current) setError(e.message); });
    return () => {
      alive.current = current = false;
      if (pending.current) void api.cancelTask(pending.current).catch(() => {});
    };
  }, []);

  function reset() {
    setConsent(false);
    setPreview(undefined);
    setProposal(undefined);
    setApplied([]);
    setError('');
  }

  async function inspect() {
    if (busy || !models[model]) return;
    reset();
    setBusy('正在本机裁取题块…');
    try {
      setPreview(await studentAi.preview(target, scope, models[model]));
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(''); }
  }

  async function start() {
    if (!preview || !consent || busy || proposal) return;
    setConsent(false);
    setError('');
    setBusy('正在请求重判…');
    cancelled.current = false;
    try {
      const { id } = await studentAi.start(preview.preview_id, consent);
      if (!alive.current) { await api.cancelTask(id); return; }
      pending.current = id;
      setTask(id);
      const result = await subscribeTask<Proposal>(id, s => {
        if (!cancelled.current) setBusy(s.message || '正在重判…');
      });
      if (result.status === 'cancelled' || cancelled.current) {
        reset();
        setError('已停止，原判保留。已发出的请求可能计费。');
      } else if (result.status === 'done' && result.result) {
        setProposal(result.result);
      } else throw new Error(result.error || '未取得重判建议，原判保留。');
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

  async function apply(id: string) {
    if (!proposal || busy || applied.includes(id)) return;
    setBusy('正在保存…');
    setError('');
    try {
      const response = await studentAi.apply(proposal.proposal_id, id);
      if (!alive.current) return;
      onApplied(response);
      setApplied(prev => [...prev, id]);
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(''); }
  }

  const footer = <>
    <span role="status" className="mr-auto text-xs text-slate-600">{busy || (proposal ? '已采用 ' + applied.length + ' 题，可在复核页撤销' : '')}</span>
    {task ? <button className={button} onClick={() => {
      cancelled.current = true;
      setBusy('正在停止…');
      void api.cancelTask(task).catch(e => setError(e.message));
    }}>停止</button> : <>
      <button className={button} disabled={!!busy} onClick={onClose}>{proposal ? '完成' : '关闭'}</button>
      {!preview && <button className={primary} disabled={!!busy || !models.length} onClick={inspect}>本机预览</button>}
      {preview && !proposal && <button className={primary} disabled={!!busy || !consent} onClick={start}>发送 {preview.items.length} 题并重判</button>}
    </>}
  </>;
  return <Modal open title="AI 重判" widthClass="max-w-3xl" onClose={() => { if (!busy) onClose(); }} footer={footer}
    subtitle={target.batch + ' · 原纸 ' + target.sheet + ' · ' + target.label + '　仅逐项采用后改变判分'}>
    <div className="space-y-3 text-sm">
      <div className="flex flex-wrap gap-2">
        <select className="max-w-full rounded-lg border p-2" aria-label="重判范围" disabled={!!busy} value={scope}
          onChange={e => { reset(); setScope(e.target.value as Scope); }}>
          {Object.entries(scopes).map(([k,v]) => <option value={k} key={k}>{v}</option>)}
        </select>
        <select className="min-w-0 max-w-full flex-1 rounded-lg border p-2" aria-label="重判模型" disabled={!!busy} value={model}
          onChange={e => { reset(); setModel(Number(e.target.value)); }}>
          {models.map((m,i) => <option key={i} value={i}>{m.label}</option>)}
        </select>
      </div>
      {error && <p role="alert" className="break-words text-red-700">{error}</p>}
      {!preview ? <p>先在本机核对作答题块和评分依据。重判可能计费，不会更改默认模型。</p> :
        <>
          <p className="break-words">{preview.model} · {preview.host} · 共 {preview.items.length} 题，逐题请求</p>
          {!proposal && <label className="flex items-start gap-2 rounded-lg bg-amber-50 p-3 text-amber-950">
            <input type="checkbox" className="mt-1" checked={consent} disabled={!!busy} onChange={e => setConsent(e.target.checked)} />
            我已核对下列题块及评分依据，无姓名、学号等隐私，同意发送至所选模型。可能计费，停止前已发出的请求也可能计费。
          </label>}
          {preview.items.map(item => {
            const result = proposal?.results[item.id];
            return <article key={item.id} className="space-y-2 rounded-lg border p-3">
              <div className="flex flex-wrap items-center gap-2">
                <strong>原纸 {item.sheet_no} · 第 {item.page} 面 · {item.label}</strong>
                {item.locked && <span className="text-amber-800">已手工判分或转录，仅对照</span>}
              </div>
              <img className="max-h-48 max-w-full object-contain" loading="lazy" src={item.image} alt="实际发送的学生作答题块" />
              <p className="whitespace-pre-wrap break-words text-xs text-slate-600">{item.criteria}</p>
              <p className="break-words">原判　{verdicts[item.verdict]} · {item.is_blank ? '空白' : item.transcription || '未读出'}</p>
              {result && <div className="flex flex-wrap items-center gap-3 rounded-lg bg-teal-50 p-2">
                <div className="min-w-0 flex-1 break-words">
                  <p>重判　{verdicts[result.verdict]} · {result.is_blank ? '空白' : result.transcription || '未读出'}</p>
                  <p className="text-xs text-teal-900">{result.reason}</p>
                </div>
                {!item.locked && result.verdict !== 'needs_review' &&
                  <button className={primary} disabled={!!busy || applied.includes(item.id)} onClick={() => apply(item.id)}>
                    {applied.includes(item.id) ? '已采用' : '采用此题'}
                  </button>}
              </div>}
            </article>;
          })}
        </>}
    </div>
  </Modal>;
}
