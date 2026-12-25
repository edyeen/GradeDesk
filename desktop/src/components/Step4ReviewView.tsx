import { memo, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type MouseEvent } from 'react';
import {
  AlertCircle,
  ArrowRight,
  BarChart3,
  Check,
  ChevronLeft,
  ChevronRight,
  Crosshair,
  Maximize2,
  RotateCcw,
  Slash,
  Undo2,
  X,
  Zap,
  ZoomIn,
  ZoomOut,
} from 'lucide-react';
import { api, reviewMediaUrl } from '../api';
import type {
  BackendConfig,
  NormBox,
  ReviewIssueItem,
  ReviewItem,
  ReviewRunDetail,
  ReviewState,
  WorkspaceState,
} from '../types';
import { Modal } from './Modal';

interface Step4ReviewViewProps {
  activeBatchId: string;
  setActiveBatchId: React.Dispatch<React.SetStateAction<string>>;
  backend: BackendConfig;
  grading?: boolean;
  state: WorkspaceState;
  onStateChange: (next: WorkspaceState) => void;
  onNotify: (msg: string) => void;
  onGoStep: (stepIndex: number) => void;
}

interface UndoEntry {
  runIndex: number;
  questionId: string;
  before: Record<string, unknown>;
}

function issueKey(issue: ReviewIssueItem) {
  return `${issue.run_index}:${issue.id}`;
}

function renderMarkPaths(item: ReviewItem, box: NormBox) {
  const symbol = item.symbol;
  if (!symbol || !item.mark_box) return null;
  const [w,h]=symbol.paper, [x,y,u,v]=symbol.box;
  return <svg width={1000} height={1000} viewBox={`0 0 ${w} ${h}`} preserveAspectRatio="none">
    <g transform={`translate(${(box[0]-item.mark_box[0])*w} ${(box[1]-item.mark_box[1])*h})`} stroke="red" fill="none">
      {symbol.circle && <ellipse cx={(x+u)*w/2} cy={(y+v)*h/2} rx={(u-x)*w/2} ry={(v-y)*h/2} strokeWidth={.4}/>}
      {symbol.paths.map((path,k)=>path.slice(1).map(([a,b],i)=>
        <line key={k+'-'+i} x1={path[i][0]} y1={path[i][1]} x2={a} y2={b}
          strokeLinecap={path.length===2?'round':'butt'} strokeWidth={path.length===2?.43:.25+.2*Math.sin(Math.PI*i/Math.max(1,path.length-2))}/>))}
    </g>
  </svg>;
}

function renderSelectedOutline(item: ReviewItem, box: NormBox) {
  const symbol = item.symbol;
  if (!symbol || !item.mark_box) return null;
  const [w,h]=symbol.paper, [x,y,u,v]=symbol.box;
  return <svg width={1000} height={1000} viewBox={`0 0 ${w} ${h}`} preserveAspectRatio="none">
    <g transform={`translate(${(box[0]-item.mark_box[0])*w} ${(box[1]-item.mark_box[1])*h})`}>
      <rect x={x*w-.6} y={y*h-.6} width={(u-x)*w+1.2} height={(v-y)*h+1.2} stroke="#007eaa" strokeWidth={.38} strokeDasharray="1 .6" fill="none"/>
    </g>
  </svg>;
}

const MarkPathsLayer = memo(function MarkPathsLayer({
  items,
  dragState,
}: {
  items: ReviewItem[];
  dragState: { qid: string; liveBox: NormBox } | null;
}) {
  return <>{items.map((it) => {
    const box = dragState?.qid === it.id ? dragState.liveBox : it.mark_box;
    if (!box) return null;
    return <g key={it.id}>{renderMarkPaths(it, box)}</g>;
  })}</>;
});

export function Step4ReviewView({
  activeBatchId, setActiveBatchId,
  backend,
  grading = false,
  state,
  onStateChange,
  onNotify,
  onGoStep,
}: Step4ReviewViewProps) {
  const [review, setReview] = useState<ReviewState | null>(null);
  const [mode, setMode] = useState<'whole' | 'fast'>('whole');
  const [runIndex, setRunIndex] = useState<number | null>(null);
  const [loadedRun, setRunDetail] = useState<ReviewRunDetail | null>(null);
  const [side, setSide] = useState(1);
  const [selectedQid, setSelectedQid] = useState('');
  const [batch, setBatch] = useState<string | null>(null);
  const [fastFocus, setFastFocus] = useState('');
  const editing = useRef(false);
  const requestId = useRef(0);
  const [refresh, setRefresh] = useState(0);
  const working = grading || review?.working;
  const [zoom, setZoom] = useState(1);
  const [placeMode, setPlaceMode] = useState(false);
  const [imageFailed, setImageFailed] = useState(false);
  const [loadedImageKey, setLoadedImageKey] = useState('');
  const [imgVersion] = useState(() => Date.now());
  const runVersion = review?.runs.find(r => r.run_index === runIndex)?.run_version;
  const mediaVer = `${state.project.id}:${state.project.revision}:${imgVersion}:${refresh}`;

  const [transDraft, setTransDraft] = useState('');
  const [undoStack, setUndoStack] = useState<UndoEntry[]>([]);
  const [journalOpen, setJournalOpen] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Smooth 60fps drag state for mark_box repositioning
  const runDetail = loadedRun?.run_index === runIndex ? loadedRun : null;
  const stageRef = useRef<HTMLDivElement | null>(null);
  const [dragState, setDragState] = useState<{
    qid: string;
    startX: number;
    startY: number;
    origBox: NormBox;
    liveBox: NormBox;
  } | null>(null);
  const [hoverMark, setHoverMark] = useState(false);

  const loadState = useCallback(async () => {
    if (editing.current) return;
    const request = ++requestId.current;
    try {
      const res = await api.getReviewState();
      if (request !== requestId.current) return;
      setReview(res);
      setRunIndex((prev) => {
        if (prev !== null && res.runs.some((r) => r.run_index === prev)) return prev;
        const chosen=res.runs.filter(r=>r.batch_id===activeBatchId);
        const firstWithIssues = chosen.find(r=>r.pending>0) ?? chosen[0] ?? res.runs.find((r) => r.pending > 0);
        return firstWithIssues?.run_index ?? res.runs[0]?.run_index ?? null;
      });
    } catch (e) {
      if (request === requestId.current) setError((e as Error).message);
    }
  }, [activeBatchId]);

  useEffect(() => {
    void loadState();
    return () => { requestId.current += 1; };
  }, [loadState, state.project.id, state.project.revision, grading, refresh, JSON.stringify(state.marks)]);

  useEffect(() => {
    if (!working || saving) return;
    const timer = window.setTimeout(() => void loadState(), 2500);
    return () => window.clearTimeout(timer);
  }, [working, saving, review, loadState]);

  useEffect(() => {
    if (runIndex === null) {
      setRunDetail(null);
      return;
    }
    let stale=false;
    setDragState(null);
    setPlaceMode(false);
    setRunDetail(null);
    api
      .getReviewRun(runIndex)
      .then((detail) => {
        if(stale)return;
        setRunDetail(detail);
        setSide((prev) => (detail.sides.includes(prev) ? prev : detail.sides[0] ?? 1));
        setSelectedQid((prev) => {
          if (prev && detail.items.some((i) => i.id === prev)) return prev;
          const firstIssue = detail.items.find((i) => i.issue);
          return firstIssue?.id ?? detail.items[0]?.id ?? '';
        });
      })
      .catch((e) => {if(!stale)setError((e as Error).message)});
    return ()=>{stale=true};
  }, [runIndex, runVersion, refresh, JSON.stringify(state.marks)]);

  const sideItems = useMemo(
    () => (runDetail?.items ?? []).filter((it) => it.page === side),
    [runDetail, side],
  );

  const selectedItem = useMemo(
    () => runDetail?.items.find((it) => it.id === selectedQid) ?? null,
    [runDetail, selectedQid],
  );

  useLayoutEffect(() => {
    setTransDraft(selectedItem?.transcription ?? '');
  }, [runIndex, runVersion, selectedItem?.id, selectedItem?.transcription]);

  useLayoutEffect(() => {
    if (selectedItem && side !== selectedItem.page && runDetail?.sides.includes(selectedItem.page)) {
      setSide(selectedItem.page);
    }
  }, [selectedItem, runDetail, side]);

  const runs = review?.runs ?? [];
  const byRun = new Map(runs.map(r => [r.run_index, r]));
  const batchNames = new Map(runs.map(r => [r.batch_id, r.batch_name]));
  const activeBatch = (mode === 'fast' ? batch : null) ?? byRun.get(runIndex ?? -1)?.batch_id ?? '*';
  useEffect(()=>{ if (activeBatch !== '*') setActiveBatchId(activeBatch); },[activeBatch,setActiveBatchId]);
  const issues = (review?.issues ?? []).filter(it => activeBatch === '*' || byRun.get(it.run_index)?.batch_id === activeBatch);
  const fastIdx = Math.max(0, issues.findIndex(it => issueKey(it) === fastFocus));
  const currentFastIssue = issues[fastIdx];
  const nextFastIssue = issues[(fastIdx + 1) % Math.max(issues.length, 1)];
  const nextFastKey = nextFastIssue ? issueKey(nextFastIssue) : '';
  const shownFastKey = currentFastIssue ? issueKey(currentFastIssue) : '';
  useEffect(() => { setFastFocus(shownFastKey); }, [shownFastKey]);
  const imageKey = mode === 'fast' ? `${currentFastIssue?.review_token}:${refresh}` : `${runIndex}:${side}:${runVersion}:${refresh}`;
  // Never confirm a verdict or annotation before the current original scan has loaded.
  const reviewBlocked = saving || imageFailed || loadedImageKey !== imageKey;
  const markImageLoaded = () => {
    setImageFailed(false);
    setLoadedImageKey(imageKey);
  };
  const markImageError = () => {
    setImageFailed(true);
    setError('原卷加载失败，请重新选择这份试卷。');
  };

  const applyEdit = useCallback(
    async (
      targetRunIdx: number,
      qid: string,
      patch: Parameters<typeof api.updateReviewItem>[2],
      advanceAfter = false,
      onFailure?: () => void,
    ) => {
      if (editing.current || reviewBlocked) return;
      const item = mode === 'fast' ? currentFastIssue : selectedItem;
      if (!item || item.id !== qid || (mode === 'whole' && item.page !== side)) return;
      if (mode === 'whole' && patch.verdict && !patch.is_blank && transDraft !== item.transcription) {
        patch = { ...patch, transcription: transDraft };
      }
      editing.current = true;
      requestId.current += 1;
      setSaving(true);
      setError(null);
      try {
        const res = await api.updateReviewItem(targetRunIdx, qid, { ...patch, review_token: item.review_token });
        setUndoStack((stack) => [...stack.slice(-39), { runIndex: targetRunIdx, questionId: qid, before: res.before }]);
        setReview(res.review);
        if (targetRunIdx === runIndex) setRunDetail(res.run);
        onStateChange(res.state);
        if (advanceAfter && !res.run.items.find(it=>it.id===qid)?.issue) {
          if (mode === 'whole') {
            const nextIssue = res.run.items.find((it) => it.issue && it.id !== qid);
            if (nextIssue) {
              setSelectedQid(nextIssue.id);
              setSide(nextIssue.page);
            }
          } else {
            setFastFocus(nextFastKey);
          }
        }
      } catch (e) {
        onFailure?.();
        setError((e as Error).message);
      } finally {
        editing.current = false;
        setSaving(false);
      }
    },
    [mode, onStateChange, runIndex, currentFastIssue, selectedItem, side, transDraft, nextFastKey, reviewBlocked],
  );

  const handleUndo = useCallback(async () => {
    const last = undoStack[undoStack.length - 1];
    if (!last || editing.current) return;
    editing.current = true;
    requestId.current += 1;
    setSaving(true);
    setError(null);
    try {
      const res = await api.restoreReviewItem(last.runIndex, last.questionId, last.before);
      setUndoStack((stack) => stack.slice(0, -1));
      setReview(res.review);
      setRunIndex(last.runIndex);
      setRunDetail(res.run);
      setSelectedQid(last.questionId);
      const restored = res.run.items.find(it => it.id === last.questionId);
      if (restored) setSide(restored.page);
      if (mode === 'fast' && restored?.issue) {
        if (activeBatch !== '*') setBatch(res.run.batch_id);
        setFastFocus(`${last.runIndex}:${last.questionId}`);
      } else setMode('whole');
      onStateChange(res.state);
      onNotify('已撤销上一次复核操作');
    } catch (e) {
      setError((e as Error).message);
    } finally {
      editing.current = false;
      setSaving(false);
    }
  }, [onNotify, onStateChange, mode, activeBatch, undoStack]);

  // Global keyboard shortcuts: 1=correct, 2=incorrect, 3=blank, 4=partial, Space=next, Cmd/Ctrl+Z=undo
  useLayoutEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (reviewBlocked || e.repeat || e.defaultPrevented || document.querySelector('[aria-modal="true"]')) return;
      const tag = (e.target as HTMLElement | null)?.tagName;
      if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return;

      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'z') {
        e.preventDefault();
        void handleUndo();
        return;
      }

      const targetRun = mode === 'fast' ? currentFastIssue?.run_index : runIndex;
      const targetQid = mode === 'fast' ? currentFastIssue?.id : selectedItem?.id;
      if (targetRun === null || targetRun === undefined || !targetQid) return;

      if (e.key === '1') {
        e.preventDefault();
        void applyEdit(targetRun, targetQid, { verdict: 'correct', is_blank: false, reviewed: true, action: 'correct' }, true);
      } else if (e.key === '2') {
        e.preventDefault();
        void applyEdit(targetRun, targetQid, { verdict: 'incorrect', is_blank: false, reviewed: true, action: 'incorrect' }, true);
      } else if (e.key === '3') {
        e.preventDefault();
        void applyEdit(targetRun, targetQid, { verdict: 'incorrect', is_blank: true, reviewed: true, action: 'blank' }, true);
      } else if (e.key === '4') {
        e.preventDefault();
        void applyEdit(targetRun, targetQid, { verdict: 'partial', is_blank: false, reviewed: true, action: 'partial' }, true);
      } else if (e.key === ' ') {
        e.preventDefault();
        if (mode === 'fast') {
          setFastFocus(nextFastKey);
        } else if (runDetail) {
          const issues = runDetail.items.filter((it) => it.issue);
          if (issues.length > 0) {
            const cur = issues.findIndex((it) => it.id === selectedQid);
            const nxt = issues[(cur + 1) % issues.length];
            setSelectedQid(nxt.id);
            setSide(nxt.page);
          }
        }
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [reviewBlocked, applyEdit, currentFastIssue, handleUndo, mode, runDetail, runIndex, selectedItem, selectedQid, nextFastKey]);

  function stageNorm(e: MouseEvent<HTMLDivElement>): { x: number; y: number } | null {
    const rect = stageRef.current?.getBoundingClientRect();
    if (!rect || rect.width <= 0 || rect.height <= 0) return null;
    return {
      x: Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width)),
      y: Math.max(0, Math.min(1, (e.clientY - rect.top) / rect.height)),
    };
  }

  function stageMarkNorm(e: MouseEvent<HTMLDivElement>) {
    const pt = stageNorm(e);
    return pt ? { x: pt.x - offsetShiftX / 1000, y: pt.y - offsetShiftY / 1000 } : null;
  }

  function hitTestMark(pt: { x: number; y: number }) {
    return sideItems.find((it) => {
      const b = it.symbol?.box ?? it.mark_box;
      if (!b) return false;
      const pad = 0.012;
      return pt.x >= b[0] - pad && pt.x <= b[2] + pad && pt.y >= b[1] - pad && pt.y <= b[3] + pad;
    });
  }

  function previewMarkBox(qid: string, box: NormBox | null) {
    setRunDetail((prev) => prev ? {
      ...prev,
      items: prev.items.map((it) => it.id === qid ? { ...it, mark_box: box } : it),
    } : prev);
  }

  function handleCanvasMouseDown(e: MouseEvent<HTMLDivElement>) {
    if (reviewBlocked || e.button !== 0 || !runDetail || runIndex === null) return;
    const pt = stageMarkNorm(e);
    if (!pt) return;

    // Click-to-place mode for selected item
    if (placeMode && selectedItem) {
      const box = selectedItem.mark_box;
      const bw = box ? Math.max(0.03, box[2] - box[0]) : 0.045;
      const bh = box ? Math.max(0.02, box[3] - box[1]) : 0.028;
      const x0 = Math.max(0.005, Math.min(0.995 - bw, pt.x - bw / 2));
      const y0 = Math.max(0.005, Math.min(0.995 - bh, pt.y - bh / 2));
      setPlaceMode(false);
      const origBox = selectedItem.mark_box;
      const nextBox: NormBox = [x0, y0, x0 + bw, y0 + bh];
      previewMarkBox(selectedItem.id, nextBox);
      void applyEdit(runIndex, selectedItem.id, { mark_box: nextBox, confirm_position: true, action: 'move' },
        false, () => previewMarkBox(selectedItem.id, origBox));
      return;
    }

    // Hit-test mark_box to start dragging
    const hit = hitTestMark(pt);
    if (hit && hit.mark_box) {
      e.preventDefault();
      setSelectedQid(hit.id);
      setDragState({
        qid: hit.id,
        startX: pt.x,
        startY: pt.y,
        origBox: [...hit.mark_box] as NormBox,
        liveBox: [...hit.mark_box] as NormBox,
      });
    }
  }

  function handleCanvasMouseMove(e: MouseEvent<HTMLDivElement>) {
    if (!dragState) return;
    const pt = stageMarkNorm(e);
    if (!pt) return;
    const dx = pt.x - dragState.startX;
    const dy = pt.y - dragState.startY;
    const [ox0, oy0, ox1, oy1] = dragState.origBox;
    const w = ox1 - ox0;
    const h = oy1 - oy0;
    const nx0 = Math.max(0.003, Math.min(0.997 - w, ox0 + dx));
    const ny0 = Math.max(0.003, Math.min(0.997 - h, oy0 + dy));
    setDragState({ ...dragState, liveBox: [nx0, ny0, nx0 + w, ny0 + h] });
  }

  async function handleCanvasMouseUp() {
    if (!dragState || runIndex === null) return;
    const { qid, origBox, liveBox } = dragState;
    const moved = Math.abs(liveBox[0] - origBox[0]) > 0.002 || Math.abs(liveBox[1] - origBox[1]) > 0.002;
    if (moved) {
      await applyEdit(runIndex, qid, { mark_box: liveBox, confirm_position: true, action: 'drag' },
        false, () => previewMarkBox(qid, origBox));
    }
    setDragState(null);
  }

  async function handleShiftOffset(dx: number, dy: number) {
    if (!runDetail) return;
    try {
      const res = await api.adjustBatchOffset(runDetail.batch_id, side, dx, dy);
      setRunDetail((prev) =>
        prev ? { ...prev, offsets: { ...prev.offsets, [String(side)]: res.offset } } : prev,
      );
      onStateChange(res.state);
      onNotify(`本面套印偏移已调至 X ${res.offset[0]} mm, Y ${res.offset[1]} mm，画布已同步预览`);
    } catch (e) {
      setError((e as Error).message);
    }
  }

  const faceOffset = runDetail?.offsets[String(side)] ?? [0, 0];
  const hasOffset = faceOffset[0] !== 0 || faceOffset[1] !== 0;
  const paperSize = state.project.paper?.[0] > 10 ? state.project.paper : state.equipment.paper;
  const offsetShiftX = (faceOffset[0] / paperSize[0]) * 1000;
  const offsetShiftY = (faceOffset[1] / paperSize[1]) * 1000;

  const currentRunIdxInList = runs.findIndex((r) => r.run_index === runIndex);


  return (
    <div className="flex h-full flex-col overflow-hidden">
      {/* Top Bar */}
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-200 bg-white px-5 py-2.5">
        <div className="flex flex-wrap items-center gap-2.5">
          <h1 className="text-base font-bold text-slate-900">4 · 核对疑点与批注</h1>

          <div className="flex rounded-lg border border-slate-200 bg-slate-100 p-0.5 text-xs">
            <button
              type="button"
              disabled={saving} onClick={() => {
                const first=runs.find(r=>r.batch_id===activeBatch);
                if(mode==='fast' && first) setRunIndex(currentFastIssue?.run_index ?? first.run_index);
                setMode('whole');
              }}
              className={`rounded-md px-3 py-1 font-medium transition ${
                mode === 'whole' ? 'bg-[#0D9488] text-white shadow-2xs' : 'text-slate-500 hover:text-slate-800'
              }`}
            >
              整卷画布
            </button>
            <button
              type="button"
              disabled={saving} onClick={() => {
                if (mode !== 'fast') setBatch(byRun.get(runIndex ?? -1)?.batch_id ?? null);
                setMode('fast');
              }}
              className={`inline-flex items-center gap-1 rounded-md px-3 py-1 font-medium transition ${
                mode === 'fast' ? 'bg-[#0D9488] text-white shadow-2xs' : 'text-slate-600 hover:text-slate-900'
              }`}
            >
              <Zap className="h-3.5 w-3.5" />
              疑点快刷（{issues.length}）
            </button>
          </div>

          {mode === 'fast' && batchNames.size > 1 && (
            <select aria-label="快刷批次" value={activeBatch} disabled={saving}
              className="max-w-52 rounded-lg border border-slate-200 bg-white px-2 py-1 text-xs"
              onChange={e => { setBatch(e.target.value); setFastFocus(''); }}>
              <option value="*">全部批次（{review?.total_issues}）</option>
              {Array.from(batchNames, ([id, name]) => <option key={id} value={id}>{name}</option>)}
            </select>
          )}
          {mode === 'whole' && runs.length > 0 && (
            <div className="flex items-center gap-1">
              <button
                type="button"
                disabled={saving || currentRunIdxInList <= 0}
                onClick={() => setRunIndex(runs[currentRunIdxInList - 1].run_index)}
                className="rounded-md border border-slate-200 bg-white p-1 text-slate-600 hover:bg-slate-50 disabled:opacity-40"
              >
                <ChevronLeft className="h-4 w-4" />
              </button>
              <select
                value={runIndex ?? ''}
                disabled={saving} onChange={(e) => setRunIndex(Number(e.target.value))}
                className="max-w-[230px] rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-1 text-xs font-medium text-slate-800 outline-none focus:border-teal-500"
              >
                {runs.map((r) => (
                  <option key={r.run_index} value={r.run_index}>
                    {r.batch_name} · {String(r.sheet_no).padStart(3, '0')} · {r.student_name || r.name}（{r.score}/{r.total}，疑点 {r.pending}）
                  </option>
                ))}
              </select>
              <button
                type="button"
                disabled={saving || currentRunIdxInList < 0 || currentRunIdxInList >= runs.length - 1}
                onClick={() => setRunIndex(runs[currentRunIdxInList + 1].run_index)}
                className="rounded-md border border-slate-200 bg-white p-1 text-slate-600 hover:bg-slate-50 disabled:opacity-40"
              >
                <ChevronRight className="h-4 w-4" />
              </button>
            </div>
          )}
        </div>

        <div className="flex items-center gap-2">
          <button
            type="button"
            disabled={undoStack.length === 0 || saving}
            onClick={() => void handleUndo()}
            className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-40"
            title="撤销上一次判分或拖拽（⌘Z）"
          >
            <Undo2 className="h-3.5 w-3.5" />
            撤销（{undoStack.length}）
          </button>
          <button
            type="button"
            onClick={() => setJournalOpen(true)}
            className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
          >
            <BarChart3 className="h-3.5 w-3.5 text-slate-500" />
            本机复核统计
          </button>
          <button
            type="button"
            onClick={() => onGoStep(4)}
            className="inline-flex items-center gap-1 rounded-lg bg-[#0E232B] px-3 py-1.5 text-xs font-medium text-white hover:bg-[#163F45]"
          >
            第 5 步打印与讲评
            <ArrowRight className="h-3.5 w-3.5" />
          </button>
        </div>
      </div>

      {error && (
        <div className="border-b border-red-200 bg-red-50 px-5 py-2 text-xs text-red-700">
          {error}
          <button type="button" disabled={saving} className="ml-3 underline"
            onClick={() => { setError(null); setRefresh(n => n + 1); }}>
            {imageFailed ? '重新加载原卷' : '重新加载复核结果'}
          </button>
        </div>
      )}

      {runs.length === 0 ? (
        <div className="flex flex-1 flex-col items-center justify-center gap-3 p-10 text-center text-slate-500">
          <AlertCircle className="h-9 w-9 text-slate-300" />
          <p className="text-sm font-medium text-slate-700">当前没有可核对的批改结果</p>
          <p className="text-xs text-slate-400">{working ? '正在批改，完成首份后会自动显示。' : '请先在第 3 步导入学生卷并运行批改。'}</p>
          <button
            type="button"
            onClick={() => onGoStep(2)}
            className="mt-1 rounded-lg bg-[#0D9488] px-4 py-2 text-sm font-medium text-white hover:bg-[#0F766E]"
          >
            返回第 3 步批改
          </button>
        </div>
      ) : mode === 'fast' ? (
        /* ── Fast Issue Queue Mode ── */
        <div className="flex min-h-0 flex-1 overflow-hidden bg-[#F6F8FA] p-6">
          {!currentFastIssue ? (
            <div className="mx-auto flex max-w-md flex-col items-center justify-center gap-3 text-center">
              <div className="flex h-14 w-14 items-center justify-center rounded-2xl bg-emerald-50 text-emerald-600">
                <Check className="h-7 w-7" />
              </div>
              <h2 className="text-lg font-bold text-slate-900">{working ? '当前结果已核对，正在等待后续试卷' : '所选批次暂无待核对疑点'}</h2>
              <p className="text-sm text-slate-500">{working ? '新疑点会自动加入。' : review?.total_issues ? '其他批次仍有疑点，请在上方切换批次。' : '可以切回整卷抽查，或进入第 5 步导出 PDF。'}</p>
              <div className="mt-2 flex gap-2.5">
                <button
                  type="button"
                  onClick={() => setMode('whole')}
                  className="rounded-lg border border-slate-300 bg-white px-4 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50"
                >
                  抽查整卷
                </button>
                <button
                  type="button"
                  onClick={() => onGoStep(4)}
                  className="rounded-lg bg-[#0D9488] px-4 py-2 text-sm font-medium text-white hover:bg-[#0F766E]"
                >
                  前往第 5 步打印与讲评
                </button>
              </div>
            </div>
          ) : (
            <div className="mx-auto grid w-full max-w-6xl grid-cols-12 gap-6 overflow-hidden">
              {/* Left: Focused Local Crop Preview */}
              <div className="col-span-7 flex min-h-0 flex-col overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-xs">
                <div className="flex items-center justify-between border-b border-slate-100 px-4 py-3 text-xs">
                  <span className="font-semibold text-slate-800">
                    {byRun.get(currentFastIssue.run_index)?.batch_name} · 原纸 {String(currentFastIssue.sheet_no).padStart(3, '0')} · {currentFastIssue.student_name || currentFastIssue.paper_name} · {currentFastIssue.label}（第 {currentFastIssue.page} 面）
                  </span>
                  <button
                    type="button"
                    disabled={saving} onClick={() => {
                      setRunIndex(currentFastIssue.run_index);
                      setSide(currentFastIssue.page);
                      setSelectedQid(currentFastIssue.id);
                      setMode('whole');
                    }}
                    className="inline-flex items-center gap-1 rounded-md border border-slate-200 px-2.5 py-1 text-slate-600 hover:bg-slate-50"
                  >
                    <Maximize2 className="h-3.5 w-3.5" />
                    展开整卷查看
                  </button>
                </div>

                <div className="relative flex min-h-0 flex-1 items-center justify-center overflow-hidden bg-[#DCE3E8]/60 p-4">
                  <FastCropPreview
                    key={imageKey}
                    src={reviewMediaUrl(backend, currentFastIssue.run_index, currentFastIssue.page, mediaVer + ':' + byRun.get(currentFastIssue.run_index)?.run_version)}
                    crop={currentFastIssue.crop_rect}
                    symbol={currentFastIssue.symbol}
                    onError={markImageError}
                    onLoad={markImageLoaded}
                    onPlace={reviewBlocked ? undefined : (x,y)=>{
                      const b=currentFastIssue.mark_box;
                      const w=b&&!currentFastIssue.position_pending?b[2]-b[0]:.03, h=b&&!currentFastIssue.position_pending?b[3]-b[1]:.02;
                      const left=Math.max(.003,Math.min(.997-w,x-w/2)),top=Math.max(.003,Math.min(.997-h,y-h/2));
                      void applyEdit(currentFastIssue.run_index,currentFastIssue.id,{mark_box:[left,top,left+w,top+h],confirm_position:true,action:'move'},true);
                    }}
                    targetBox={currentFastIssue.target_box}
                  />
                </div>
              </div>

              {/* Right: Fast Verdict Decision Card */}
              <div className="col-span-5 flex min-h-0 flex-col justify-between rounded-2xl border border-slate-200 bg-white p-5 shadow-xs">
                <div className="space-y-4 overflow-y-auto">
                  <div className="flex items-center justify-between">
                    <span className="rounded-full bg-amber-100 px-2.5 py-0.5 text-xs font-semibold text-amber-800">
                      剩余 {issues.length} 道疑点
                    </span>
                    <button type="button" disabled={saving || issues.length < 2}
                      onClick={() => setFastFocus(nextFastKey)}
                      className="rounded border border-slate-200 px-2 py-1 text-xs text-slate-600 disabled:opacity-40">跳过（空格）</button>
                  </div>

                  <div>
                    <div className="text-xs font-medium text-slate-400">参考答案</div>
                    <div className="mt-1 rounded-xl bg-teal-50/70 px-3.5 py-2.5 text-base font-semibold text-teal-950">
                      {currentFastIssue.expected || '（未填参考答案）'}
                    </div>
                  </div>

                  {currentFastIssue.rubric && (
                    <div className="text-xs leading-relaxed text-slate-600">
                      <span className="font-medium text-slate-700">评分规则：</span>
                      {currentFastIssue.rubric}
                    </div>
                  )}

                  <div className="rounded-xl border border-slate-200 bg-slate-50 p-3.5 font-mono text-xs whitespace-pre-wrap break-words max-h-56 overflow-auto text-slate-700">
                    {(currentFastIssue.position_pending||currentFastIssue.geometry_review||!currentFastIssue.mark_box)&&<p className="font-bold text-red-700">批注位置待确认，请点左侧「点选批注位置」后点击落点。{currentFastIssue.geometry_note}</p>}
                    {currentFastIssue.reading_summary}
                  </div>

                  {currentFastIssue.reason && (
                    <div className="text-xs text-amber-800">模型备注：{currentFastIssue.reason}</div>
                  )}
                </div>

                <fieldset disabled={reviewBlocked} className="mt-3 grid shrink-0 grid-cols-2 gap-2.5 pt-3 border-t border-slate-100 disabled:opacity-50">
                  <button
                    type="button"
                    disabled={reviewBlocked}
                    onClick={() =>
                      void applyEdit(
                        currentFastIssue.run_index,
                        currentFastIssue.id,
                        { verdict: 'correct', is_blank: false, reviewed: true, action: 'correct' },
                        true,
                      )
                    }
                    className="flex items-center justify-center gap-1.5 rounded-xl bg-emerald-600 py-3 text-sm font-semibold text-white hover:bg-emerald-700 disabled:opacity-50"
                  >
                    <Check className="h-4 w-4" />
                    1 · 判对 ✓
                  </button>
                  <button
                    type="button"
                    disabled={reviewBlocked}
                    onClick={() =>
                      void applyEdit(
                        currentFastIssue.run_index,
                        currentFastIssue.id,
                        { verdict: 'incorrect', is_blank: false, reviewed: true, action: 'incorrect' },
                        true,
                      )
                    }
                    className="flex items-center justify-center gap-1.5 rounded-xl bg-red-600 py-3 text-sm font-semibold text-white hover:bg-red-700 disabled:opacity-50"
                  >
                    <X className="h-4 w-4" />
                    2 · 判错
                  </button>
                  <button
                    type="button"
                    disabled={reviewBlocked}
                    onClick={() =>
                      void applyEdit(
                        currentFastIssue.run_index,
                        currentFastIssue.id,
                        { verdict: 'incorrect', is_blank: true, reviewed: true, action: 'blank' },
                        true,
                      )
                    }
                    className="flex items-center justify-center gap-1.5 rounded-xl border border-slate-300 bg-white py-2.5 text-sm font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
                  >
                    3 · 未作答
                  </button>
                  <button
                    type="button"
                    disabled={reviewBlocked}
                    onClick={() =>
                      void applyEdit(
                        currentFastIssue.run_index,
                        currentFastIssue.id,
                        { verdict: 'partial', is_blank: false, reviewed: true, action: 'partial' },
                        true,
                      )
                    }
                    className="flex items-center justify-center gap-1.5 rounded-xl border border-amber-300 bg-amber-50 py-2.5 text-sm font-medium text-amber-900 hover:bg-amber-100 disabled:opacity-50"
                  >
                    <Slash className="h-3.5 w-3.5" />
                    4 · 半对
                  </button>
                  {(currentFastIssue.geometry_review || currentFastIssue.position_pending) &&
                    !currentFastIssue.position_pending && currentFastIssue.verdict !== 'needs_review' && currentFastIssue.mark_box && (
                    <button type="button" className="col-span-2 rounded-lg border border-teal-300 py-2 text-sm text-teal-800"
                      onClick={() => void applyEdit(currentFastIssue.run_index, currentFastIssue.id,
                        { confirm_position: true, action: 'position' }, true)}>
                      确认当前位置，保留判分
                    </button>
                  )}
                </fieldset>
              </div>
            </div>
          )}
        </div>
      ) : (
        /* ── Whole-Sheet Interactive Annotation Canvas Mode ── */
        <div className="flex min-h-0 flex-1 overflow-hidden">
          {/* Left: Questions on current face */}
          <div className="flex w-60 shrink-0 flex-col border-r border-slate-200 bg-white">
            <div className="flex items-center justify-between border-b border-slate-100 px-3 py-2.5 text-xs">
              <div className="flex gap-1">
                {(runDetail?.sides ?? [1]).map((s) => (
                  <button
                    key={s}
                    type="button"
                    disabled={saving}
                    onClick={() => {
                      const items = runDetail?.items.filter(it => it.page === s) ?? [];
                      setSelectedQid((items.find(it => it.issue) ?? items[0])?.id ?? '');
                      setSide(s);
                      setPlaceMode(false);
                      setDragState(null);
                    }}
                    className={`rounded-md px-2.5 py-1 font-medium ${
                      side === s ? 'bg-[#0E232B] text-white' : 'bg-slate-100 text-slate-600 hover:bg-slate-200'
                    }`}
                  >
                    {s === 1 ? '正面' : s === 2 ? '背面' : `第 ${s} 面`}
                  </button>
                ))}
              </div>
              <span className="text-[11px] text-slate-400">{sideItems.length} 题</span>
            </div>

            <div className="flex-1 space-y-1 overflow-y-auto p-2">
              {sideItems.map((it) => {
                const active = it.id === selectedQid;
                return (
                  <button
                    key={it.id}
                    type="button"
                    onClick={() => setSelectedQid(it.id)}
                    className={`flex w-full items-center justify-between rounded-xl border px-3 py-2 text-left text-xs transition ${
                      active
                        ? 'border-teal-500 bg-teal-50/70'
                        : it.issue
                          ? 'border-amber-200 bg-amber-50/50 hover:bg-amber-50'
                          : 'border-transparent hover:bg-slate-50'
                    }`}
                  >
                    <div className="min-w-0 pr-2">
                      <div className="truncate font-semibold text-slate-900">{it.label}</div>
                      <div className="mt-0.5 truncate text-[11px] text-slate-500">
                        {it.is_blank ? '未作答' : it.transcription || '—'}
                      </div>
                    </div>
                    <span
                      className={`shrink-0 rounded-full px-1.5 py-0.5 text-[10px] font-bold ${
                        it.issue
                          ? 'bg-amber-100 text-amber-800'
                          : it.verdict === 'correct'
                            ? 'bg-emerald-50 text-emerald-700'
                            : it.verdict === 'partial'
                              ? 'bg-amber-50 text-amber-700'
                              : 'bg-red-50 text-red-700'
                      }`}
                    >
                      {it.issue ? '疑点' : it.verdict === 'correct' ? '✓' : it.verdict === 'partial' ? '✓/' : '×'}
                    </span>
                  </button>
                );
              })}
            </div>
          </div>

          {/* Center: Draggable Annotation Canvas */}
          <div className="flex min-w-0 flex-1 flex-col bg-[#DCE3E8]/70">
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200 bg-slate-50 px-4 py-1.5 text-xs">
              <div className="flex items-center gap-2 text-slate-600">
                <span>提示：可直接拖动红勾/红圈调整批注位置</span>
                <button
                  type="button"
                  disabled={!selectedItem}
                  onClick={() => setPlaceMode((v) => !v)}
                  className={`inline-flex items-center gap-1 rounded-md px-2 py-1 font-medium transition ${
                    placeMode ? 'bg-[#0D9488] text-white' : 'bg-white text-slate-700 hover:bg-slate-100'
                  }`}
                >
                  <Crosshair className="h-3.5 w-3.5" />
                  {placeMode ? '点击试卷落点…' : '点选重定位'}
                </button>
              </div>

              <div className="flex items-center gap-1">
                <button
                  type="button"
                  onClick={() => setZoom((z) => Math.max(0.5, +(z - 0.15).toFixed(2)))}
                  className="rounded bg-white p-1 text-slate-600 hover:bg-slate-100"
                >
                  <ZoomOut className="h-3.5 w-3.5" />
                </button>
                <span className="w-11 text-center font-mono text-[11px]">{Math.round(zoom * 100)}%</span>
                <button
                  type="button"
                  onClick={() => setZoom((z) => Math.min(2.6, +(z + 0.15).toFixed(2)))}
                  className="rounded bg-white p-1 text-slate-600 hover:bg-slate-100"
                >
                  <ZoomIn className="h-3.5 w-3.5" />
                </button>
                <button
                  type="button"
                  onClick={() => setZoom(1)}
                  className="rounded bg-white p-1 text-slate-600 hover:bg-slate-100"
                >
                  <RotateCcw className="h-3.5 w-3.5" />
                </button>
              </div>
            </div>

            <div
              className="flex-1 overflow-auto p-5"
              onWheel={(e) => {
                if (e.ctrlKey || e.metaKey) {
                  e.preventDefault();
                  setZoom((z) => Math.max(0.5, Math.min(2.6, +(z + (e.deltaY < 0 ? 0.12 : -0.12)).toFixed(2))));
                }
              }}
            >
              {runIndex !== null && (
                <div className="mx-auto flex justify-center">
                  <div
                    ref={stageRef}
                    onMouseDown={handleCanvasMouseDown}
                    onMouseMove={(e) => {
                      if (dragState) {
                        handleCanvasMouseMove(e);
                        return;
                      }
                      const pt = stageMarkNorm(e);
                      setHoverMark(Boolean(pt && hitTestMark(pt)));
                    }}
                    onMouseUp={() => void handleCanvasMouseUp()}
                    onMouseLeave={() => {
                      if (dragState) void handleCanvasMouseUp();
                      setHoverMark(false);
                    }}
                    style={{ width: `${Math.round(690 * zoom)}px` }}
                    className={`relative select-none overflow-hidden rounded-lg bg-white shadow-lg ${
                      placeMode ? 'cursor-crosshair' : dragState ? 'cursor-grabbing' : hoverMark ? 'cursor-grab' : 'cursor-default'
                    }`}
                  >
                    <img
                      key={imageKey}
                      src={reviewMediaUrl(backend, runIndex, side, mediaVer + ':' + runVersion)}
                      onLoad={markImageLoaded}
                      onError={markImageError}
                      alt={`第 ${side} 面`}
                      draggable={false}
                      className="block h-auto w-full"
                    />
                    <svg
                      viewBox="0 0 1000 1000"
                      preserveAspectRatio="none"
                      className="pointer-events-none absolute inset-0 h-full w-full"
                    >
                      <g transform={`translate(${offsetShiftX} ${offsetShiftY})`}>
                        <MarkPathsLayer items={sideItems} dragState={dragState} />
                        {selectedItem && selectedItem.page === side && (() => {
                          const box = dragState?.qid === selectedItem.id ? dragState.liveBox : selectedItem.mark_box;
                          return box ? <g key={selectedItem.id}>{renderSelectedOutline(selectedItem, box)}</g> : null;
                        })()}
                      </g>
                    </svg>
                  </div>
                </div>
              )}
            </div>
          </div>

          {/* Right: Selected Item Inspector & Quick Verdict */}
          <div className="flex w-80 shrink-0 flex-col border-l border-slate-200 bg-white p-4">
            {!selectedItem || selectedItem.page !== side || runIndex === null ? (
              <div className="flex flex-1 items-center justify-center text-xs text-slate-400">
                点击左侧或画布中的题目查看详情与判分
              </div>
            ) : (
              <div className="flex flex-1 flex-col gap-3.5 overflow-y-auto">
                <div className="flex items-center justify-between">
                  <span className="text-sm font-bold text-slate-900">{selectedItem.label}</span>
                  <span className="text-xs text-slate-400">得分：{selectedItem.score}</span>
                </div>

                <div className="rounded-xl bg-teal-50/70 p-3 text-xs">
                  <div className="text-slate-500">参考答案</div>
                  <div className="mt-0.5 text-sm font-semibold text-teal-950">{selectedItem.expected || '—'}</div>
                </div>

                <div>
                  <label className="mb-1 block text-xs font-medium text-slate-600">学生作答转录</label>
                  <div className="flex gap-1.5">
                    <input
                      type="text"
                      value={transDraft}
                      onChange={(e) => setTransDraft(e.target.value)}
                      className="min-w-0 flex-1 rounded-lg border border-slate-200 px-2.5 py-1.5 text-sm outline-none focus:border-teal-500"
                    />
                    {transDraft !== selectedItem.transcription && (
                      <button
                        type="button"
                        disabled={reviewBlocked}
                        onClick={() => void applyEdit(runIndex, selectedItem.id, { transcription: transDraft, action: 'transcribe' })}
                        className="rounded-lg bg-slate-800 px-2.5 text-xs text-white disabled:opacity-50"
                      >
                        存
                      </button>
                    )}
                  </div>
                </div>

                <div className="rounded-xl border border-slate-200 bg-slate-50 p-3 font-mono text-[11px] whitespace-pre-wrap break-words max-h-56 overflow-auto text-slate-700">
                  {(selectedItem.position_pending||selectedItem.geometry_review||!selectedItem.mark_box)&&<button disabled={reviewBlocked} className="mb-2 block font-bold text-red-700 disabled:opacity-50" onClick={()=>setPlaceMode(true)}>位置待确认，点此后在原卷选择落点。{selectedItem.geometry_note}</button>}
                  {selectedItem.reading_summary}
                </div>

                <div className="grid grid-cols-2 gap-2">
                  <button
                    type="button"
                    disabled={reviewBlocked}
                    onClick={() =>
                      void applyEdit(runIndex, selectedItem.id, { verdict: 'correct', is_blank: false, reviewed: true, action: 'correct' }, true)
                    }
                    className="rounded-lg bg-emerald-600 py-2 text-xs font-semibold text-white hover:bg-emerald-700"
                  >
                    1 · 判对 ✓
                  </button>
                  <button
                    type="button"
                    disabled={reviewBlocked}
                    onClick={() =>
                      void applyEdit(runIndex, selectedItem.id, { verdict: 'incorrect', is_blank: false, reviewed: true, action: 'incorrect' }, true)
                    }
                    className="rounded-lg bg-red-600 py-2 text-xs font-semibold text-white hover:bg-red-700"
                  >
                    2 · 判错
                  </button>
                  <button
                    type="button"
                    disabled={reviewBlocked}
                    onClick={() =>
                      void applyEdit(runIndex, selectedItem.id, { verdict: 'incorrect', is_blank: true, reviewed: true, action: 'blank' }, true)
                    }
                    className="rounded-lg border border-slate-200 bg-white py-2 text-xs font-medium text-slate-700 hover:bg-slate-50"
                  >
                    3 · 未作答
                  </button>
                  <button
                    type="button"
                    disabled={reviewBlocked}
                    onClick={() =>
                      void applyEdit(runIndex, selectedItem.id, { verdict: 'partial', is_blank: false, reviewed: true, action: 'partial' }, true)
                    }
                    className="rounded-lg border border-amber-300 bg-amber-50 py-2 text-xs font-medium text-amber-900 hover:bg-amber-100"
                  >
                    4 · 半对 ✓/
                  </button>
                </div>

                {!selectedItem.position_pending && selectedItem.mark_box && selectedItem.geometry_review && (
                  <button
                    type="button"
                    disabled={reviewBlocked}
                    onClick={() => void applyEdit(runIndex, selectedItem.id, { confirm_position: true, action: 'position' })}
                    className="w-full rounded-lg border border-teal-400 bg-teal-50 py-1.5 text-xs font-medium text-teal-800 hover:bg-teal-100 disabled:opacity-50"
                  >
                    确认当前批注位置
                  </button>
                )}

                {/* Batch Offset Micro-adjustment */}
                <div className="mt-auto rounded-xl border border-slate-200 bg-slate-50/80 p-3 text-xs">
                  <div className="flex items-center justify-between font-medium text-slate-700">
                    <span className="flex items-center gap-1.5">
                      <svg width="20" height="20" viewBox="-10 -10 20 20" className="shrink-0">
                        <line x1="-9" y1="0" x2="9" y2="0" stroke="#cbd5e1" strokeWidth="1" />
                        <line x1="0" y1="-9" x2="0" y2="9" stroke="#cbd5e1" strokeWidth="1" />
                        <circle cx="0" cy="0" r="1.4" fill="#fff" stroke="#94a3b8" strokeWidth="1" />
                        <circle
                          cx={Math.max(-8, Math.min(8, faceOffset[0] * 2))}
                          cy={Math.max(-8, Math.min(8, faceOffset[1] * 2))}
                          r="2.2"
                          fill="#0D9488"
                        />
                      </svg>
                      微调整批当前面偏移
                    </span>
                    <span className={`font-mono text-[11px] ${hasOffset ? 'font-semibold text-teal-700' : 'text-slate-500'}`}>
                      X {faceOffset[0]} / Y {faceOffset[1]} mm
                    </span>
                  </div>
                  <div className="mt-2 grid grid-cols-4 gap-1.5">
                    {[
                      ['←', -0.5, 0],
                      ['→', 0.5, 0],
                      ['↑', 0, -0.5],
                      ['↓', 0, 0.5],
                    ].map(([lbl, dx, dy]) => (
                      <button
                        key={lbl as string}
                        type="button"
                        onClick={() => void handleShiftOffset(dx as number, dy as number)}
                        className="rounded-md border border-slate-200 bg-white py-1 font-medium text-slate-700 hover:bg-slate-100"
                      >
                        {lbl as string} 0.5
                      </button>
                    ))}
                  </div>
                </div>
              </div>
            )}
          </div>
        </div>
      )}

      {/* Local Review Journal Stats Modal */}
      <Modal
        open={journalOpen}
        title="本机复核统计"
        subtitle="来自本机 review_history.sqlite3，按题型与复判状态汇总（不自动上传）。"
        onClose={() => setJournalOpen(false)}
      >
        {!review?.journal.length ? (
          <div className="py-10 text-center text-sm text-slate-400">暂无复核历史记录</div>
        ) : (
          <table className="w-full border-collapse text-xs">
            <thead className="bg-slate-50 text-left text-slate-500">
              <tr>
                <th className="border-b border-slate-200 px-3 py-2">分类</th>
                <th className="border-b border-slate-200 px-2 py-2 text-right">总数</th>
                <th className="border-b border-slate-200 px-2 py-2 text-right">待核对</th>
                <th className="border-b border-slate-200 px-2 py-2 text-right">对</th>
                <th className="border-b border-slate-200 px-2 py-2 text-right">错</th>
                <th className="border-b border-slate-200 px-2 py-2 text-right">半对</th>
                <th className="border-b border-slate-200 px-2 py-2 text-right">未答</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {review.journal.map((row) => (
                <tr key={row.category}>
                  <td className="px-3 py-2 font-medium text-slate-800">{row.category}</td>
                  <td className="px-2 py-2 text-right font-mono">{row.total}</td>
                  <td className="px-2 py-2 text-right font-mono text-amber-700">{row.pending}</td>
                  <td className="px-2 py-2 text-right font-mono text-emerald-700">{row.correct}</td>
                  <td className="px-2 py-2 text-right font-mono text-red-600">{row.incorrect}</td>
                  <td className="px-2 py-2 text-right font-mono">{row.partial}</td>
                  <td className="px-2 py-2 text-right font-mono text-slate-400">{row.blank}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Modal>
    </div>
  );
}

function FastCropPreview({
  src,
  crop,
  symbol, onPlace, onError, onLoad,
  targetBox,
}: {
  src: string;
  crop: NormBox | null;
  symbol: ReviewItem['symbol'];
  onPlace?: (x:number,y:number)=>void;
  onError?: () => void;
  onLoad?: () => void;
  targetBox: NormBox | null;
}) {
  const [status, setStatus] = useState<'loading' | 'error' | 'ready'>('loading');
  const [placing,setPlacing]=useState(false);
  const extent=useRef([0,0,1,1]);
  const onErrorRef=useRef(onError), onLoadRef=useRef(onLoad);
  onErrorRef.current=onError; onLoadRef.current=onLoad;
  useEffect(()=>setPlacing(false),[src,crop]);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);

  useEffect(() => {
    const img = new Image();
    img.onerror = () => { setStatus('error'); onErrorRef.current?.(); };
    img.onload = () => {
      const canvas = canvasRef.current;
      if (!canvas) return;
      const rect: NormBox = crop ?? [0, 0, 1, 1];
      const sx = Math.max(0, Math.floor(rect[0] * img.naturalWidth));
      const sy = Math.max(0, Math.floor(rect[1] * img.naturalHeight));
      const sw = Math.max(20, Math.ceil((rect[2] - rect[0]) * img.naturalWidth));
      const sh = Math.max(20, Math.ceil((rect[3] - rect[1]) * img.naturalHeight));
      canvas.width = sw;
      canvas.height = sh;
      const ctx = canvas.getContext('2d');
      if (!ctx) return;
      ctx.drawImage(img, sx, sy, sw, sh, 0, 0, sw, sh);

      const drawBox = (box: NormBox | null, color: string, dashed: boolean) => {
        if (!box) return;
        const bx = box[0] * img.naturalWidth - sx;
        const by = box[1] * img.naturalHeight - sy;
        const bw = (box[2] - box[0]) * img.naturalWidth;
        const bh = (box[3] - box[1]) * img.naturalHeight;
        ctx.save();
        ctx.strokeStyle = color;
        ctx.lineWidth = Math.max(2, sw * 0.004);
        if (dashed) ctx.setLineDash([8, 5]);
        ctx.strokeRect(bx, by, bw, bh);
        ctx.restore();
      };
      drawBox(targetBox, '#0D9488', true);
      const iw=img.naturalWidth, ih=img.naturalHeight;
      extent.current=[sx/iw,sy/ih,sw/iw,sh/ih];
      if(symbol){
        const [w,h]=symbol.paper,[x,y,u,v]=symbol.box;
        ctx.save();ctx.translate(-sx,-sy);ctx.scale(iw/w,ih/h);ctx.strokeStyle='red';
        if(symbol.circle){ctx.lineWidth=.4;ctx.beginPath();ctx.ellipse((x+u)*w/2,(y+v)*h/2,(u-x)*w/2,(v-y)*h/2,0,0,2*Math.PI);ctx.stroke();}
        for(const path of symbol.paths) path.slice(1).forEach(([a,b],i)=>{
          ctx.lineWidth=path.length===2?.43:.25+.2*Math.sin(Math.PI*i/Math.max(1,path.length-2));
          ctx.beginPath();ctx.moveTo(path[i][0],path[i][1]);ctx.lineTo(a,b);ctx.stroke();
        });
        ctx.restore();
      }
      setStatus('ready');
      onLoadRef.current?.();
    };
    img.src = src;
    return () => { img.onload = null; img.onerror = null; };
  }, [src, crop, symbol, targetBox]);

  return (
    <>
    {status !== 'ready' && <p className="text-sm text-slate-600">{status === 'error' ? '裁图加载失败，请展开整卷查看。' : '正在加载作答原图…'}</p>}
    <button className="absolute left-2 top-2 z-10 rounded-lg bg-teal-800 px-3 py-2 text-sm text-white" disabled={!onPlace||status!=='ready'} onClick={()=>setPlacing(!placing)}>{placing?'请点击落点 · 再按取消':'点选批注位置'}</button>
    <canvas
      style={{cursor:placing?'crosshair':'default'}}
      onClick={e=>{
        if(!placing||!onPlace)return;
        const r=e.currentTarget.getBoundingClientRect(),[x,y,w,h]=extent.current;
        setPlacing(false);onPlace(x+w*(e.clientX-r.left)/r.width,y+h*(e.clientY-r.top)/r.height);
      }}
      ref={canvasRef}
      className={status === 'ready' ? 'max-h-full max-w-full rounded-lg bg-white shadow-md' : 'hidden'}
      aria-label="局部裁图特写"
    />
    </>
  );
}
