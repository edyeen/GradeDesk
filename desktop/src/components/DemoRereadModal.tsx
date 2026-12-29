import { useRef, useState } from 'react';
import { api, subscribeTask } from '../api';
import { demoConsent, demoSelection } from '../demoReread';
import type { DemoPreview, DemoProposal, WorkspaceState } from '../types';
import { Modal } from './Modal';

interface Props {
  preview: DemoPreview;
  onClose: () => void;
  onApplied: (state: WorkspaceState, count: number) => void;
}

export function DemoRereadModal({ preview, onClose, onApplied }: Props) {
  const [seen, setSeen] = useState(new Set<number>());
  const [consent, setConsent] = useState(false);
  const [proposal, setProposal] = useState<DemoProposal | null>(null);
  const [selected, setSelected] = useState(new Set<string>());
  const [replace, setReplace] = useState(false);
  const [status, setStatus] = useState('');
  const [error, setError] = useState('');
  const [task, setTask] = useState('');
  const [side, setSide] = useState(preview.sides[0]);
  const cancelling = useRef(false);
  const consentBody = demoConsent(preview, seen, consent);
  const application = proposal && demoSelection(proposal, selected, replace);
  const existing = proposal?.changes.filter(c => selected.has(c.id) && (c.before || c.confirmed)).length ?? 0;
  const busy = !!status;
  const readonly = preview.compare_only || proposal?.compare_only;

  async function submit() {
    if (busy || error) return;
    try {
      if (!proposal && consentBody) {
        setStatus('正在提交…');
        const started = await api.rereadDemo(consentBody);
        setTask(started.id);
        const end = await subscribeTask<DemoProposal>(started.id, snap => {
          if (!cancelling.current) setStatus(snap.message || '正在重读示范卡…');
        });
        if (cancelling.current || end.status === 'cancelled') { onClose(); return; }
        if (end.status !== 'done' || !end.result) throw new Error(end.error || '重读失败，已保留原答案。');
        setProposal(end.result);
        setSide(end.result.changes[0]?.page ?? preview.sides[0]);
      } else if (application) {
        setStatus('正在采用…');
        const res = await api.adoptDemo(application);
        onApplied(res.state, res.count);
      }
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setStatus('');
      setTask('');
    }
  }
  async function close() {
    if (!busy) { onClose(); return; }
    if (!task || cancelling.current) return;
    cancelling.current = true;
    setStatus('正在取消…');
    try { await api.cancelTask(task); }
    catch (e) {
      cancelling.current = false;
      setStatus('取消失败，仍在等待任务。' + (e as Error).message);
    }
  }
  return <Modal open title={proposal ? '核对示范卡重读结果' : '用 AI 重读教师示范卡'}
    widthClass="max-w-5xl" onClose={() => void close()} subtitle={[preview.model, preview.host].filter(Boolean).join(' · ')}
    footer={<>
      <div className="mr-auto text-sm">
        {status && <span role="status">{status}</span>}
        {error && <span role="alert" className="text-red-700">{error}</span>}
      </div>
      <button type="button" className="rounded-lg border px-3 py-2 text-sm" onClick={() => void close()}
        disabled={busy && (!task || cancelling.current)}>{task ? '取消任务' : proposal ? '保留原答案' : '返回换模型'}</button>
      {!(readonly && proposal) && <button type="button" className="rounded-lg bg-teal-700 px-3 py-2 text-sm text-white disabled:opacity-40"
        disabled={busy || !!error || !(proposal ? application : consentBody)} onClick={() => void submit()}>
        {proposal ? '采用所选（' + selected.size + '）' : '确认发送并重读'}
      </button>}
    </>}>
    <div className="space-y-3 text-sm">
      {proposal ? <p>共 {proposal.changes.length} 处差异，{proposal.same} 道一致，{proposal.skipped} 道未读清或需单独核对。
        {!readonly && '请逐题勾选，未选项保留原答案。采用后请到第 2 步核对评分规则并确认。'}</p>
        : <p className="text-amber-900">将向所选模型发送下方 {preview.sides.length} 面示范卡整页图片和题目标识，按面请求，可能计费。
          共 {preview.count} 题，含 {preview.bubbles} 道涂卡题。已有答案的题也会重读。不会发送学生卷或已有答案。</p>}
      {readonly && <p className="text-teal-800">已有批改结果，仅供对照。需要修改时，请在第 2 步改答案并重批对应题目。</p>}
      <div className="flex flex-wrap gap-2">
        {preview.sides.map(n => <button type="button" key={n} onClick={() => setSide(n)} aria-pressed={side === n}
          className="rounded border px-3 py-1 aria-pressed:bg-teal-100">第 {n} 面{!seen.has(n) && ' · 待查看'}</button>)}
      </div>
      <div className={proposal ? 'grid gap-4 md:grid-cols-2' : ''}>
        <div className="max-h-[48vh] overflow-auto rounded-lg border">
          <img key={side} className="mx-auto w-full max-w-2xl" alt={'示范卡第 ' + side + ' 面发送预览'}
            src={preview.images[preview.sides.indexOf(side)]} onLoad={() => setSeen(old => new Set(old).add(side))}
            onError={() => setError('示范卡预览失败，请关闭后重试。')} />
        </div>
        {proposal && <div className="max-h-[48vh] divide-y overflow-auto">
          {proposal.changes.map(c => <label key={c.id} className="flex cursor-pointer items-start gap-2 py-2">
            {readonly ? <button type="button" className="shrink-0 text-xs text-teal-800 underline" onClick={()=>setSide(c.page)}>看原图</button>
              : <input type="checkbox" disabled={busy} checked={selected.has(c.id)} className="mt-1" onChange={e => {
              const next = new Set(selected);
              if (e.target.checked) next.add(c.id); else next.delete(c.id);
              setSide(c.page); setSelected(next); setReplace(false);
            }} />}
            <span className="min-w-0 break-words">
              <span className="text-xs text-slate-600">第 {c.page} 面 · {c.label} · {c.question_type}
                {c.confirmed && <strong className="ml-2 text-amber-800">教师已确认</strong>}</span>
              <span className="block">原答案　{c.before || '未填写'}</span>
              <strong className="block text-teal-800">AI 重读　{c.after}</strong>
            </span>
          </label>)}
        </div>}
      </div>
      {!proposal && <label className="flex items-start gap-2">
        <input type="checkbox" className="mt-1" checked={consent} disabled={busy || seen.size !== preview.sides.length}
          onChange={e => setConsent(e.target.checked)} />
        已逐面核对示范卡，确认没有姓名、学号等个人信息，同意发送并承担可能的费用。
      </label>}
      {proposal && existing > 0 && <label className="flex items-start gap-2 text-amber-900">
        <input type="checkbox" className="mt-1" checked={replace} disabled={busy} onChange={e => setReplace(e.target.checked)} />
        确认替换所选 {existing} 道已有或已确认的答案，替换后需要重新确认。
      </label>}
    </div>
  </Modal>;
}
