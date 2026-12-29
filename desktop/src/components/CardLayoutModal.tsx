import { useEffect, useRef, useState } from 'react';
import { api, subscribeTask } from '../api';
import { layoutConsent, layoutSelection, validProposal } from '../cardLayout';
import type { CardLayoutPreview, CardLayoutProposal, NormBox, WorkspaceState } from '../types';
import { Modal } from './Modal';

interface Props {
  preview: CardLayoutPreview;
  token: string;
  model: string;
  current: boolean;
  onClose: () => void;
  onApplied: (state: WorkspaceState, count: number, undo: { token: string; id: string }) => void;
}

function Frame({ box, color, old }: { box: NormBox; color: string; old?: boolean }) {
  return <rect x={box[0]} y={box[1]} width={box[2]-box[0]} height={box[3]-box[1]}
    fill={color} fillOpacity={old ? 0 : .08} stroke={color} strokeDasharray={old ? '5 3' : undefined}
    strokeWidth={2} vectorEffect="non-scaling-stroke" />;
}

const kinds = { number: '核号', box: '调框', add: '补题', keep: '保留' };

export function CardLayoutModal({ preview, token, model, current, onClose, onApplied }: Props) {
  const [page, setPage] = useState(1);
  const [zoom, setZoom] = useState(false);
  const [seen, setSeen] = useState(new Set<number>());
  const [consent, setConsent] = useState(false);
  const [proposal, setProposal] = useState<CardLayoutProposal | null>(null);
  const [selected, setSelected] = useState(new Set<string>());
  const [status, setStatus] = useState('');
  const [error, setError] = useState('');
  const [applyError, setApplyError] = useState('');
  const [taskId, setTaskId] = useState('');
  const cancel = useRef(false);
  const sending = layoutConsent(token, preview, seen, consent);
  const [types, setTypes] = useState<Record<string,string>>({});
  const picked = !preview.read_only && proposal && layoutSelection(token, proposal, selected);
  const added = proposal?.changes.filter(c => c.kind === 'add' && c.omr_boxes?.length && selected.has(c.id)) ?? [];
  const application = picked && added.every(c => types[c.id]) ? {
    ...picked, types: Object.fromEntries(added.map(c => [c.id, types[c.id]])),
  } : null;
  const [inspected, setInspected] = useState('');
  const frames = proposal?.changes.filter(c => c.page === page && (selected.has(c.id) || c.id === inspected)) ?? [];
  const busy = !!status;
  const stale = !current && !busy;
  const canAct = !busy && !error && current;
  const view = useRef<HTMLDivElement>(null);
  const [focus, setFocus] = useState<NormBox | null>(null);
  function centerBox() {
    const el = view.current;
    if (!el) return;
    el.scrollTop = focus ? (focus[1]+focus[3]) * el.scrollHeight / 2 - el.clientHeight / 2 : 0;
    el.scrollLeft = focus ? (focus[0]+focus[2]) * el.scrollWidth / 2 - el.clientWidth / 2 : 0;
  }
  useEffect(centerBox, [page, zoom, focus]);

  async function send() {
    if (!canAct || !sending || proposal) return;
    setStatus('正在提交…');
    try {
      const task = await api.startCardLayout(sending);
      setTaskId(task.id);
      const end = await subscribeTask<CardLayoutProposal>(task.id, snap => {
        if (!cancel.current) setStatus(snap.message || '正在定位…');
      });
      if (cancel.current || end.status === 'cancelled') { onClose(); return; }
      if (end.status !== 'done' || !end.result) throw new Error(end.error || '定位失败，请重新预览。');
      if (!validProposal(end.result, preview.images.length)) throw new Error('建议的题框或页码无效，未更改原卡。');
      setProposal(end.result);
      setInspected(end.result.changes[0]?.id ?? '');
      setPage(end.result.changes[0]?.page ?? 1);
      setZoom(false);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setStatus('');
      setTaskId('');
    }
  }

  async function close() {
    if (!busy) { onClose(); return; }
    if (!taskId || cancel.current) return;
    cancel.current = true;
    setStatus('正在取消…');
    try { await api.cancelTask(taskId); }
    catch (e) {
      cancel.current = false;
      setStatus('取消失败，仍在等待任务。' + (e as Error).message);
    }
  }

  async function apply() {
    if (!canAct || !application) return;
    setApplyError('');
    setStatus('正在应用…');
    try {
      const res = await api.applyCardLayout(application);
      onApplied(res.state, application.ids.length, { id: res.undo_id, token: res.questions.layout_token });
    } catch (e) {
      setApplyError((e as Error).message);
      setStatus('');
    }
  }

  return <Modal open title={preview.redo ? 'AI 重新定位' : 'AI 补定位'} widthClass="max-w-5xl" onClose={() => void close()}
    footer={<>
      <div className="mr-auto max-h-20 overflow-auto break-words text-xs">
        {(error || stale) && <p role="alert" className="text-red-700">{error || '版面或模型已变化，请关闭后重新预览。'}</p>}
        {applyError && <p role="alert" className="text-red-700">{applyError}</p>}
        {busy && <span role="status">{status}</span>}
      </div>
      <button type="button" disabled={busy && (!taskId || cancel.current)} onClick={() => void close()}
        className="shrink-0 rounded-lg border px-3 py-2 text-sm disabled:opacity-50">{taskId ? '取消任务' : proposal ? '关闭' : '取消'}</button>
      {!(proposal && preview.read_only) && <button type="button" disabled={!canAct || !(proposal ? application : sending)}
        onClick={() => void (proposal ? apply() : send())}
        className="shrink-0 rounded-lg bg-teal-700 px-3 py-2 text-sm text-white disabled:opacity-40">
        {proposal ? `应用所选（${selected.size}）` : '确认发送'}
      </button>}
    </>}>
    <div className="space-y-2 text-sm">
      {preview.read_only && <p>题框已确认或已有成绩，只能对照，原题和成绩保留。</p>}
      {proposal ? <p>{!preview.read_only && '只应用勾选项，未匹配的原题保留。'}共 {proposal.changes.length} 项，跳过 {proposal.skipped_count} 项。</p>
        : <p className="break-words text-amber-900">{preview.redo ? '整面独立定位，仅将下方遮挡图' : '将预览图和题框坐标'}发给 <strong>{preview.model || model} {preview.host}</strong>，可能计费。请逐页检查有无姓名、学号或笔迹。可取消后在上方切换拆题模型。</p>}
      <div className="flex flex-wrap items-center gap-2 text-xs">
        {preview.images.map((_, i) => <button key={i} type="button" aria-pressed={page === i+1}
          className="rounded-lg border px-2 py-1.5 aria-pressed:bg-teal-100" onClick={() => { setFocus(null); setPage(i+1); }}>
          第 {i+1} 面{!proposal && !seen.has(i+1) && ' · 待查看'}
        </button>)}
        <button type="button" className="text-teal-800 underline" onClick={() => setZoom(!zoom)}>{zoom ? '还原' : '放大'}</button>
        {proposal && <span>灰色虚线为原框，绿框为答题区，橙框为题号，蓝框为填涂格</span>}
      </div>
      <div className="grid gap-3 md:grid-cols-[minmax(0,1fr)_16rem]">
        <div ref={view} className="min-w-0 overflow-auto rounded-lg border bg-slate-100 h-[44vh]">
          <div className={zoom ? 'relative w-[180%]' : 'relative w-full'}>
            <img key={page} src={preview.images[page-1]} alt={`遮挡后的第 ${page} 面`}
              className={zoom || proposal ? 'block w-full' : 'mx-auto block max-h-[44vh] max-w-full'}
              onLoad={() => { centerBox(); setSeen(prev => new Set(prev).add(page)); }}
              onError={() => setError('预览图加载失败，请关闭后重试。')} />
            {frames.length > 0 && <svg className="pointer-events-none absolute inset-0 h-full w-full" viewBox="0 0 1 1" preserveAspectRatio="none">
              {frames.map(c => <g key={c.id}>
                {c.kind !== 'keep' && <>
                <Frame box={c.write_box} color="#00805b" />
                {c.number_bbox && <Frame box={c.number_bbox} color="#dc6100" />}
                {c.omr_boxes?.map((b,i) => <Frame key={i} box={b} color="#2563eb" />)}
                </>}
                {c.old_write_box && <Frame old box={c.old_write_box} color="#475569" />}
                {c.old_number_bbox && <Frame old box={c.old_number_bbox} color="#475569" />}
                {c.old_omr_boxes?.map((b,i) => <Frame old key={'old'+i} box={b} color="#475569" />)}
              </g>)}
            </svg>}
          </div>
        </div>
        {proposal ? <fieldset disabled={!canAct} className="min-w-0 max-h-[44vh] space-y-1 overflow-auto">
          {!proposal.changes.length && <p>没有可应用的建议。</p>}
          {proposal.changes.map(c => <div key={c.id} className="rounded-lg border p-2 text-xs has-checked:bg-teal-50">
            <label className="flex cursor-pointer items-start gap-2">
            <input type="checkbox" disabled={!!c.locked || preview.read_only || c.kind === 'keep'} className="mt-0.5 accent-teal-700" checked={selected.has(c.id)} onChange={e => {
              const next = new Set(selected);
              if (e.target.checked) next.add(c.id); else next.delete(c.id);
              setSelected(next);
              setApplyError('');
              setInspected(c.id);
              setPage(c.page);
              setFocus(c.kind === 'number' && c.number_bbox ? c.number_bbox : c.write_box);
            }} />
            <span className="break-all">第 {c.page} 面 · {kinds[c.kind]}
              {c.omr_boxes?.length ? ' · ' + (c.old_omr_boxes?.length && c.old_omr_boxes.length !== c.omr_boxes.length
                ? c.old_omr_boxes.length + ' → ' : '') + c.omr_boxes.length + ' 格' : ' · ' + (c.question_type ?? '')}
              <br/>{c.before && c.before !== c.after && `${c.before} → `}{c.after}
            </span></label>
            <button type="button" className="ml-5 text-teal-800 underline" onClick={() => {
              setInspected(c.id); setZoom(true); setPage(c.page); setFocus(c.write_box);
            }}>查看位置</button>
            {c.locked && <span className="ml-2 text-slate-600">{c.locked}</span>}
              {added.includes(c) && <select aria-label={c.after + ' 题型'} className="ml-5 mt-1 rounded border bg-white p-1"
                value={types[c.id] ?? ''} onChange={e => setTypes({ ...types, [c.id]: e.target.value })}>
                <option value="">请选择题型</option><option>涂卡单选</option><option>涂卡多选</option>
              </select>}
          </div>)}
        </fieldset> : <label className="flex items-start gap-2 self-start">
          <input type="checkbox" className="mt-1 accent-teal-700" checked={consent}
            disabled={!canAct || seen.size !== preview.images.length} onChange={e => setConsent(e.target.checked)} />
          已逐页核对，允许发送预览图
        </label>}
      </div>
    </div>
  </Modal>;
}
