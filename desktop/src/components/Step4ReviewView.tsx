import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type MouseEvent } from 'react';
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
import { questionTitle } from '../cardNumbers';
import { dragOrigin, dragPatch, hasMultipleMarks, hitMark, multiMarkNotice, translateMark } from '../markDrag';
import type {
  BackendConfig,
  MarkOptions,
  NormBox,
  ReviewIssueItem,
  ReviewItem,
  ReviewRunDetail,
  ReviewState,
  WorkspaceState,
} from '../types';
import { Modal } from './Modal';
import { PaperScoreEditor, ScorePin } from './PaperScoreEditor';
import { issueKey, markStatus, placementBox, previewCrop } from '../reviewMarks';
import { MarkStyleEditor } from './MarkStyleEditor';
import { reviewClassScope } from '../reviewClasses';
import { changeZoom, scrollCorrection, sheetAnchor, sheetPoint, sheetSize } from '../reviewZoom';
import { fastCursor, fastQueue, questionKey, queueFocusAfterSave, type FastOrder } from '../reviewQueue';
import { StudentAiReview } from './StudentAiReview';
import type { Target } from '../studentAiReview';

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

function renderMarkSvg(item: ReviewItem, box: NormBox | null, selected: boolean, hideCorrect: boolean) {
  const { symbol, risk, missing } = markStatus(item, hideCorrect);
  if (!symbol || !item.mark_box || !box) {
    const anchor = missing ? item.target_box : box;
    if (!selected || !anchor) return null;
    const [l,t,r,b] = anchor.map(v => v * 1000);
    const x = (l+r)/2, y = (t+b)/2;
    return <g fill="none" stroke={risk ? '#b45309' : '#007eaa'}>
      <rect x={l} y={t} width={r-l} height={b-t} strokeDasharray="5 3" strokeWidth={1.6}/>
      {!missing && <path d={`M${x-5} ${y}h10 M${x} ${y-4}v8`} strokeWidth={1.8}/>}
    </g>;
  }
  const [w,h]=symbol.paper, [x,y,u,v]=symbol.box;
  return <svg width={1000} height={1000} viewBox={`0 0 ${w} ${h}`} preserveAspectRatio="none">
    <g transform={`translate(${(box[0]-x)*w} ${(box[1]-y)*h})`} stroke="red" fill="none">
      {selected && <rect x={x*w-.6} y={y*h-.6} width={(u-x)*w+1.2} height={(v-y)*h+1.2} stroke={risk ? '#b45309' : '#007eaa'} strokeWidth={.38} strokeDasharray="1 .6"/>}
      {symbol.circle && (symbol.boxes ?? [symbol.box]).map(([l,t,r,b],k) =>
        <ellipse key={k} cx={(l+r)*w/2} cy={(t+b)*h/2} rx={(r-l)*w/2} ry={(b-t)*h/2} strokeWidth={.4}/>)}
      {symbol.paths.map((path,k)=>path.slice(1).map(([a,b],i)=>
        <line key={k+'-'+i} x1={path[i][0]} y1={path[i][1]} x2={a} y2={b}
          strokeLinecap={path.length===2?'round':'butt'} strokeWidth={path.length===2?.43:.25+.2*Math.sin(Math.PI*i/Math.max(1,path.length-2))}/>))}
    </g>
  </svg>;
}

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
  const [classKey, setClassKey] = useState('');
  const [runChoice, setRunIndex] = useState<number | null>(null);
  const scope = useMemo(() => reviewClassScope(review, classKey, activeBatchId, state.working_class_id),
    [review, classKey, activeBatchId, state.working_class_id]);
  const { runs, byRun } = scope;
  const runIndex = runChoice !== null && byRun.has(runChoice) ? runChoice : scope.first?.run_index ?? null;
  useEffect(() => {
    if (scope.key) setClassKey(scope.key);
    setRunIndex(runIndex);
  }, [scope.key, runIndex]);
  const [loadedRun, setRunDetail] = useState<ReviewRunDetail | null>(null);
  const [side, setSide] = useState(1);
  const [selectedQid, setSelectedQid] = useState('');
  const [batch, setBatch] = useState<string | null>(null);
  const [fastOrder, setFastOrder] = useState<FastOrder>('paper');
  const [questionOrder, setQuestionOrder] = useState<string[]>([]);
  const [fastFocus, setFastFocus] = useState('');
  const fastToken = useRef<string | undefined>(undefined);
  const [stylesOpen, setStylesOpen] = useState(false);
  const [scoring, setScoring] = useState(false);
  useEffect(() => setScoring(false), [state.project.id]);
  const [aiTarget, setAiTarget] = useState<Target | null>(null);
  useEffect(() => setAiTarget(null), [state.project.id, state.project.revision]);
  const [imageReady, setImageReady] = useState(false);
  const editing = useRef(false);
  const requestId = useRef(0);
  const [refresh, setRefresh] = useState(0);
  const working = grading || review?.working;
  const [zoom, setZoom] = useState(1);
  const [placeMode, setPlaceMode] = useState(false);
  const [imgVersion] = useState(() => Date.now());
  const runVersion = byRun.get(runIndex ?? -1)?.run_version;
  const mediaVer = `${state.project.id}:${state.project.revision}:${imgVersion}:${refresh}`;

  const [transDraft, setTransDraft] = useState('');
  const [undoHistory, setUndoStack] = useState<UndoEntry[]>([]);
  const undoStack = useMemo(() => undoHistory.filter(entry => byRun.has(entry.runIndex)), [undoHistory, byRun]);
  const [journalOpen, setJournalOpen] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Smooth 60fps drag state for mark_box repositioning
  const runDetail = loadedRun?.run_index === runIndex ? loadedRun : null;
  const stageRef = useRef<HTMLDivElement | null>(null);
  const viewportRef = useRef<HTMLDivElement>(null);
  const zoomAnchor = useRef<ReturnType<typeof sheetAnchor>>(null);
  const [dragState, setDragState] = useState<{
    qid: string;
    token: string;
    startX: number;
    startY: number;
    origBox: NormBox;
    liveBox: NormBox;
  } | null>(null);

  const dragging = !!dragState;
  const zoomBy = useCallback((delta: number | null, pointer?: WheelEvent) => {
    if (dragging) return;
    const sheet = stageRef.current;
    const view = viewportRef.current;
    zoomAnchor.current = sheet && view ? sheetAnchor(sheet.getBoundingClientRect(), view.getBoundingClientRect(), pointer) : null;
    setZoom(z => delta === null ? 1 : changeZoom(z, delta));
  }, [dragging]);

  useLayoutEffect(() => {
    const anchor = zoomAnchor.current;
    zoomAnchor.current = null;
    if (anchor && stageRef.current && viewportRef.current) {
      viewportRef.current.scrollBy(scrollCorrection(anchor, stageRef.current.getBoundingClientRect()));
    }
  }, [zoom]);

  useEffect(() => {
    const view = viewportRef.current;
    if (!view) return;
    function wheel(e: WheelEvent) {
      if (!e.ctrlKey && !e.metaKey) return;
      e.preventDefault();
      zoomBy(e.deltaY < 0 ? .12 : -.12, e);
    }
    view.addEventListener('wheel', wheel, { passive: false });
    return () => view.removeEventListener('wheel', wheel);
  }, [mode, runIndex, zoomBy]);

  const loadState = useCallback(async () => {
    if (editing.current) return;
    const request = ++requestId.current;
    try {
      const res = await api.getReviewState();
      if (request !== requestId.current) return;
      setReview(res);
    } catch (e) {
      if (request === requestId.current) setError((e as Error).message);
    }
  }, []);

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
        // 切卷加载期间保留左栏题序，不能按剩下的疑点重新推断题序。
        if (!detail.revision_mismatch) setQuestionOrder(detail.items.map(questionKey));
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

  function selectSide(s: number) {
    const items = runDetail?.items.filter(it => it.page === s) ?? [];
    setSelectedQid((items.find(it => it.issue) ?? items[0])?.id ?? '');
    setSide(s);
    setPlaceMode(false);
    setDragState(null);
  }

  const faceName = (s: number) => s === 1 ? '正面' : s === 2 ? '背面' : `第 ${s} 面`;

  const selectedItem = useMemo(
    () => runDetail?.items.find((it) => it.id === selectedQid) ?? null,
    [runDetail, selectedQid],
  );

  useLayoutEffect(() => {
    setTransDraft(selectedItem?.transcription ?? '');
  }, [runIndex, runVersion, selectedItem?.id, selectedItem?.transcription]);

  useLayoutEffect(() => {
    if (selectedItem && runDetail?.sides.includes(selectedItem.page)) setSide(selectedItem.page);
  }, [selectedItem, runDetail]);

  const { batchNames } = scope;
  const activeBatch = mode === 'fast' && batch !== null && batchNames.has(batch) ? batch : '*';
  const issues = useMemo(() => fastQueue(scope, activeBatch, fastOrder, questionOrder),
    [scope, activeBatch, fastOrder, questionOrder]);
  const checkPaper = runs.filter(r => r.paper_warning && (activeBatch === '*' || r.batch_id === activeBatch));
  const { current: currentFastIssue, next: nextFastIssue, sameCount } = useMemo(
    () => fastCursor(issues, fastFocus, fastOrder), [issues, fastFocus, fastOrder]);
  const displayedRun = byRun.get((mode === 'fast' ? currentFastIssue?.run_index : null) ?? runIndex ?? -1);
  const fastTitle = currentFastIssue && `${questionTitle(currentFastIssue)}（第 ${currentFastIssue.page} 面）`;
  const fastPaper = currentFastIssue && `原纸 ${String(currentFastIssue.sheet_no).padStart(3, '0')} · ${currentFastIssue.student_name || currentFastIssue.paper_name}`;
  const fastBatch = displayedRun && batchNames.get(displayedRun.batch_id);
  const fastHeading = (fastOrder === 'question' ? [fastTitle, fastPaper, fastBatch] : [fastBatch, fastPaper, fastTitle])
    .filter(Boolean).join(' · ');
  const aiItem = mode === 'fast' ? currentFastIssue : selectedItem;
  useEffect(() => {
    if (displayedRun) setActiveBatchId(displayedRun.batch_id);
  }, [displayedRun, setActiveBatchId]);

  function switchClass(key: string) {
    const first = reviewClassScope(review, key, '', '').first;
    setClassKey(key);
    setRunIndex(first?.run_index ?? null);
    setRunDetail(null);
    setSelectedQid('');
    setSide(1);
    setBatch(null);
    setFastFocus('');
    setDragState(null);
    setPlaceMode(false);
    setError(null);
  }
  useLayoutEffect(() => {
    fastToken.current = mode === 'fast' ? currentFastIssue?.review_token : undefined;
    return () => { fastToken.current = undefined; };
  }, [mode, currentFastIssue?.review_token]);
  const fastMark = currentFastIssue && markStatus(currentFastIssue, state.marks.hide_correct);
  const wholeMark = selectedItem && markStatus(selectedItem, state.marks.hide_correct);
  const shownFastKey = currentFastIssue ? issueKey(currentFastIssue) : '';
  useEffect(() => { setFastFocus(shownFastKey); }, [shownFastKey]);
  const advanceFast = useCallback(() => {
    if (!editing.current && nextFastIssue && fastToken.current === currentFastIssue?.review_token)
      setFastFocus(issueKey(nextFastIssue));
  }, [currentFastIssue, nextFastIssue]);
  const imageKey = mode === 'fast'
    ? `${currentFastIssue?.run_index}:${currentFastIssue?.page}:${byRun.get(currentFastIssue?.run_index ?? -1)?.run_version}:${refresh}`
    : `${runIndex}:${side}:${runVersion}:${refresh}`;
  useLayoutEffect(() => { setImageReady(false); }, [imageKey, mode]);
  const imageLoaded = useCallback(() => setImageReady(true), []);

  const applyEdit = useCallback(
    async (
      targetRunIdx: number,
      qid: string,
      patch: Parameters<typeof api.updateReviewItem>[2],
      advanceAfter = false,
    ) => {
      if (editing.current || !imageReady) return;
      const item = mode === 'fast' ? currentFastIssue : selectedItem;
      if (!item || item.id !== qid || (mode === 'whole' && item.page !== side)) return;
      if (mode === 'fast' && (targetRunIdx !== currentFastIssue.run_index ||
          !item.review_token || fastToken.current !== item.review_token)) return;
      if (mode === 'whole' && patch.verdict && !patch.is_blank && transDraft !== item.transcription) {
        patch = { ...patch, transcription: transDraft };
      }
      editing.current = true;
      requestId.current += 1;
      setSaving(true);
      setError(null);
      try {
        const res = await api.updateReviewItem(targetRunIdx, qid, { ...patch, review_token: item.review_token });
        if (mode === 'fast') {
          if (fastToken.current !== item.review_token) return;
          const focus = queueFocusAfterSave(currentFastIssue, nextFastIssue, res, fastOrder, scope.key, activeBatch);
          if (focus === null) {
            setError('保存回执与疑点队列不一致，请重新加载复核结果。');
            return;
          }
          if (focus !== issueKey(currentFastIssue)) fastToken.current = undefined;
          setFastFocus(focus);
          if (!nextFastIssue) setRunIndex(targetRunIdx);
        }
        setUndoStack((stack) => [...stack.slice(-39), { runIndex: targetRunIdx, questionId: qid, before: res.before }]);
        setReview(res.review);
        if (targetRunIdx === runIndex) setRunDetail(res.run);
        onStateChange(res.state);
        const updated = res.run.items.find(it => it.id === qid);
        if (mode === 'whole' && advanceAfter && updated && !updated.issue) {
          const nextIssue = res.run.items.find((it) => it.issue && it.id !== qid);
          if (nextIssue) {
            setSelectedQid(nextIssue.id);
            setSide(nextIssue.page);
          }
        }
      } catch (e) {
        setError((e as Error).message);
      } finally {
        editing.current = false;
        setSaving(false);
      }
    },
    [mode, onStateChange, runIndex, imageReady, currentFastIssue, selectedItem, side, transDraft, nextFastIssue,
      fastOrder, scope.key, activeBatch],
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
      setUndoStack((stack) => stack.filter(entry => entry !== last));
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
      if (saving || e.repeat || e.defaultPrevented || document.querySelector('[aria-modal="true"]')) return;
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
          advanceFast();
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
  }, [saving, applyEdit, currentFastIssue, handleUndo, mode, runDetail, runIndex, selectedItem, selectedQid, advanceFast]);

  function stageNorm(e: MouseEvent<HTMLDivElement>): { x: number; y: number } | null {
    const rect = stageRef.current?.getBoundingClientRect();
    return rect ? sheetPoint(rect, e.clientX, e.clientY) : null;
  }

  function handleCanvasMouseDown(e: MouseEvent<HTMLDivElement>) {
    if (saving || !imageReady || e.button !== 0 || !runDetail || runIndex === null) return;
    const pt = stageNorm(e);
    if (!pt) return;

    // Click-to-place mode for selected item
    if (placeMode && selectedItem) {
      setPlaceMode(false);
      if (hasMultipleMarks(selectedItem)) { onNotify(multiMarkNotice); return; }
      void applyEdit(runIndex, selectedItem.id, {
        mark_box: placementBox(selectedItem, pt.x, pt.y), confirm_position: true, action: 'move',
      });
      return;
    }

    // Hit test, preview and clamp the same visible symbol, including placement and size.
    const hit = sideItems.find(it => hitMark(it, pt.x, pt.y));
    const box = hit && dragOrigin(hit);
    if (hit && hit.mark_box && box) {
      e.preventDefault();
      setSelectedQid(hit.id);
      if (hasMultipleMarks(hit)) { onNotify(multiMarkNotice); return; }
      setDragState({
        qid: hit.id,
        token: hit.review_token,
        startX: pt.x,
        startY: pt.y,
        origBox: box,
        liveBox: box,
      });
    }
  }

  function handleCanvasMouseMove(e: MouseEvent<HTMLDivElement>) {
    if (!dragState || editing.current) return;
    const pt = stageNorm(e);
    if (!pt) return;
    const dx = pt.x - dragState.startX;
    const dy = pt.y - dragState.startY;
    setDragState({ ...dragState, liveBox: translateMark(dragState.origBox, dx, dy) });
  }

  async function handleCanvasMouseUp() {
    if (!dragState || runIndex === null || editing.current) return;
    const { qid, token, origBox, liveBox } = dragState;
    try {
      if (!selectedItem || selectedItem.review_token !== token) return;
      const patch = dragPatch(selectedItem, origBox, liveBox);
      if (patch) await applyEdit(runIndex, qid, patch);
    } finally {
      setDragState(null);
    }
  }

  async function handleShiftOffset(dx: number, dy: number) {
    if (!runDetail) return;
    try {
      const res = await api.adjustBatchOffset(runDetail.batch_id, side, dx, dy);
      setRunDetail((prev) =>
        prev?.batch_id === runDetail.batch_id ? { ...prev, offsets: { ...prev.offsets, [String(side)]: res.offset } } : prev,
      );
      onStateChange(res.state);
      onNotify(`本面套印偏移已调至 X ${res.offset[0]} mm, Y ${res.offset[1]} mm`);
    } catch (e) {
      setError((e as Error).message);
    }
  }

  const currentRunIdxInList = runs.findIndex((r) => r.run_index === runIndex);
  const textDraft = mode === 'whole' && !!selectedItem && transDraft !== selectedItem.transcription;

  async function movePaperScore(position: [number,number]) {
    if (!review || working || saving || editing.current || textDraft) return;
    editing.current = true; setSaving(true); setError(null);
    try {
      await api.movePaperScore(review.paper_score_version, position);
      setReview(await api.getReviewState());
      onNotify('成绩位置已同步到本作业的全部试卷。');
    } catch(e) {
      setError((e as Error).message);
    } finally {
      editing.current = false; setSaving(false);
    }
  }


  return (
    <div className={`flex h-full flex-col ${mode === 'whole' ? 'overflow-y-auto' : 'overflow-hidden'}`}>
      {/* Top Bar */}
      <div className={`flex flex-wrap items-center justify-between border-b border-slate-200 bg-white ${mode === 'fast' ? 'gap-2 px-3 py-2' : 'shrink-0 gap-1.5 px-2 py-1.5 max-xl:justify-start xl:gap-3 xl:px-5 xl:py-2.5'}`}>
        <div className={`flex flex-wrap items-center gap-2.5 ${mode === 'whole' ? 'max-xl:contents' : ''}`}>
          <h1 className="text-base font-bold text-slate-900">4 · 核对疑点与批注</h1>
          {scope.options.length > 0 && <label className="flex items-center gap-1 text-xs text-slate-600">
            班级
            <select aria-label="复核班级" value={scope.key} disabled={saving || !!dragState}
              className="max-w-48 rounded-lg border border-teal-300 bg-teal-50 px-2 py-1 font-medium text-teal-900"
              onChange={e => switchClass(e.target.value)}>
              {scope.options.map(c => <option key={c.key} value={c.key}>{c.label} · {c.count} 份 · 疑点 {c.pending}</option>)}
            </select>
          </label>}

          <div className="flex rounded-lg border border-slate-200 bg-slate-100 p-0.5 text-xs">
            <button
              type="button"
              disabled={saving} onClick={() => {
                const first=runs.find(r=>r.batch_id===activeBatch);
                if (mode === 'fast' && currentFastIssue) {
                  setRunIndex(currentFastIssue.run_index);
                  setSelectedQid(currentFastIssue.id);
                  setSide(currentFastIssue.page);
                } else if (mode === 'fast' && first) setRunIndex(first.run_index);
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
                if (mode !== 'fast') setBatch(null);
                setPlaceMode(false);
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

          {mode === 'fast' && (
            <div role="group" aria-label="疑点快刷顺序" className="flex rounded-lg border border-slate-200 bg-slate-100 p-0.5 text-xs">
              {(['paper', 'question'] as const).map(order => (
                <button key={order} type="button" disabled={saving} aria-pressed={fastOrder === order}
                  title={order === 'paper' ? '按原纸逐份核对' : '按整卷题目顺序，先核对同一题的不同作答'}
                  onClick={() => { setFastFocus(shownFastKey); setFastOrder(order); }}
                  className="rounded-md px-2.5 py-1 font-medium text-slate-600 hover:text-slate-900 aria-pressed:bg-teal-700 aria-pressed:text-white disabled:opacity-60">
                  {order === 'paper' ? '原纸顺序' : '同题优先'}
                </button>
              ))}
            </div>
          )}
          {mode === 'fast' && batchNames.size > 1 && (
            <select aria-label="快刷批次" value={activeBatch} disabled={saving}
              className="max-w-52 rounded-lg border border-slate-200 bg-white px-2 py-1 text-xs"
              onChange={e => {
                setBatch(e.target.value);
                setFastFocus('');
                const first = runs.find(r => r.batch_id === e.target.value);
                if (first) setRunIndex(first.run_index);
              }}>
              <option value="*">本班全部批次（{scope.issues.length}）</option>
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
                aria-label="本班学生卷"
                value={runIndex ?? ''}
                disabled={saving} onChange={(e) => setRunIndex(Number(e.target.value))}
                className="max-w-[230px] rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-1 text-xs font-medium text-slate-800 outline-none focus:border-teal-500"
              >
                {runs.map((r) => (
                  <option key={r.run_index} value={r.run_index}>
                    {batchNames.get(r.batch_id)} · {String(r.sheet_no).padStart(3, '0')} · {r.student_name || r.name}（{r.score_pending?'暂计':''}{r.score}/{r.max_score}，疑点 {r.pending}）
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

        <div className={`flex flex-wrap items-center gap-2 ${mode === 'fast' ? 'max-lg:[&>button]:px-2' : 'max-xl:contents max-xl:[&>button]:px-2'}`}>
          <button type="button" disabled={saving || !!dragState || !!working || textDraft || !displayedRun}
            title={textDraft ? '请先保存转录' : '设置分值、分数或等级，拖动成绩可调整打印位置'}
            className="inline-flex items-center gap-1.5 rounded-lg border border-teal-300 bg-white px-2.5 py-1.5 text-xs font-medium text-teal-800 disabled:opacity-50"
            onClick={()=>setScoring(true)}>
            卷面打分
            {displayedRun && <span className="font-semibold text-red-700">
              {displayedRun.score_pending?'暂计 ':''}{displayedRun.score}/{displayedRun.max_score}
              {review?.paper_score.mode==='grade' && (displayedRun.score_text ? ' · '+displayedRun.score_text : displayedRun.rank_pending ? ' · 待排名' : '')}
            </span>}
          </button>
          <button type="button" disabled={saving || !!dragState || !!working || !aiItem || !displayedRun ||
              (mode === 'whole' && transDraft !== aiItem.transcription)}
            title={working ? '请等批改结束' : '可重判本题、本卷或当前批次。请先选题并保存转录修改。'}
            className="rounded-lg border border-teal-300 bg-teal-50 px-2.5 py-1.5 text-xs font-medium text-teal-800 disabled:opacity-50"
            onClick={() => aiItem && displayedRun && setAiTarget({
              run_index: displayedRun.run_index, question_id: aiItem.id, review_token: aiItem.review_token,
              batch: batchNames.get(displayedRun.batch_id) || '未分批', sheet: displayedRun.sheet_no, label: questionTitle(aiItem),
            })}>AI 重判</button>
          <button type="button" disabled={saving || !!dragState || (mode === 'whole' && !!selectedItem && transDraft !== selectedItem.transcription)}
            title="如有转录修改，请先保存"
            onClick={() => setStylesOpen(true)}
            className="rounded-lg border border-teal-300 bg-teal-50 px-2.5 py-1.5 text-xs font-medium text-teal-800">
            批注样式
          </button>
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
            重新加载复核结果
          </button>
        </div>
      )}

      {checkPaper.length > 0 && <details className="max-h-32 shrink-0 overflow-auto border-b border-amber-200 bg-amber-50 px-5 py-2 text-xs text-amber-900">
        <summary className="cursor-pointer">套印前需核对 {checkPaper.length} 张原纸 · 查看编号</summary>
        {checkPaper.map(r => <p className="mt-1" key={r.run_index}>{batchNames.get(r.batch_id)} · {String(r.sheet_no).padStart(3,'0')} · {r.paper_warning}</p>)}
      </details>}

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
        <div className="flex min-h-0 flex-1 overflow-hidden bg-[#F6F8FA] p-2 lg:p-4">
          {!currentFastIssue ? (
            <div className="mx-auto flex max-w-md flex-col items-center justify-center gap-3 text-center">
              <div className="flex h-14 w-14 items-center justify-center rounded-2xl bg-emerald-50 text-emerald-600">
                <Check className="h-7 w-7" />
              </div>
              <h2 className="text-lg font-bold text-slate-900">{working ? '当前结果已核对，正在等待后续试卷' : '所选批次暂无待核对疑点'}</h2>
              <p className="text-sm text-slate-500">{scope.issues.length ? '本班其他批次仍有疑点，请在上方切换批次。'
                : scope.options.some(room => room.pending) ? '其他班级仍有疑点，请在上方切换班级。'
                : working ? '新疑点会自动加入。' : '可以切回整卷抽查，或进入第 5 步导出 PDF。'}</p>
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
            <div className="mx-auto grid w-full max-w-6xl grid-cols-12 gap-2 overflow-hidden lg:gap-4"
              onClickCapture={(e) => { if (e.detail > 1) e.stopPropagation(); }}>
              {/* Left: Focused Local Crop Preview */}
              <div className="col-span-7 flex min-h-0 min-w-0 flex-col overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-xs">
                <div className="flex items-center justify-between gap-2 border-b border-slate-100 px-3 py-2 text-xs">
                  <span className="line-clamp-2 break-all font-semibold text-slate-800" title={fastHeading}>
                    {fastHeading}
                  </span>
                  <button
                    type="button"
                    disabled={saving} onClick={() => {
                      setRunIndex(currentFastIssue.run_index);
                      setSide(currentFastIssue.page);
                      setSelectedQid(currentFastIssue.id);
                      setMode('whole');
                    }}
                    className="inline-flex shrink-0 items-center gap-1 rounded-md border border-slate-200 px-2.5 py-1 text-slate-600 hover:bg-slate-50"
                  >
                    <Maximize2 className="h-3.5 w-3.5" />
                    展开整卷查看
                  </button>
                </div>

                <FastCropPreview
                  key={imageKey}
                  onReady={imageLoaded}
                  src={reviewMediaUrl(backend, currentFastIssue.run_index, currentFastIssue.page, mediaVer + ':' + byRun.get(currentFastIssue.run_index)?.run_version)}
                  item={currentFastIssue}
                  hideCorrect={state.marks.hide_correct}
                  onPlace={saving ? undefined : (x,y) => applyEdit(currentFastIssue.run_index, currentFastIssue.id, {
                    mark_box: placementBox(currentFastIssue, x, y), confirm_position: true, action: 'move',
                  })}
                />
              </div>

              {/* Right: Fast Verdict Decision Card */}
              <div className="col-span-5 flex min-h-0 min-w-0 flex-col justify-between overflow-y-auto rounded-2xl border border-slate-200 bg-white p-2 shadow-xs lg:p-4">
                <div className="min-h-16 space-y-3 overflow-y-auto lg:min-h-24">
                  <div className="top-0 flex flex-wrap items-center justify-between gap-1 bg-white pb-1 lg:sticky">
                    <span className="rounded-full bg-amber-100 px-2.5 py-0.5 text-xs font-semibold text-amber-800">
                      {fastOrder === 'question' ? `本题剩 ${sameCount} 份 · 共 ${issues.length} 道疑点` : `剩余 ${issues.length} 道疑点`}
                    </span>
                    <button type="button" disabled={saving || !nextFastIssue}
                      onClick={advanceFast} title="按空格跳过，仍保留在疑点队列"
                      className="rounded border border-slate-200 px-2 py-1 text-xs text-slate-600 disabled:opacity-40">跳过<span className="hidden lg:inline">（空格）</span></button>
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
                    {currentFastIssue.reading_summary}
                  </div>

                  {currentFastIssue.reason && (
                    <div className="text-xs text-amber-800">模型备注：{currentFastIssue.reason}</div>
                  )}
                </div>

                <fieldset disabled={saving || !imageReady} className="mt-2 grid shrink-0 grid-cols-2 gap-2 border-t border-slate-100 pt-2 disabled:opacity-50 max-lg:[&>button]:py-2">
                  <button
                    type="button"
                    disabled={saving}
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
                    disabled={saving}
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
                    disabled={saving}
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
                    disabled={saving}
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
                  {currentFastIssue.can_keep_grade && !fastMark?.risk && (
                    <button type="button" className="col-span-2 rounded-lg border border-teal-300 py-2 text-sm text-teal-800"
                      onClick={() => void applyEdit(currentFastIssue.run_index, currentFastIssue.id,
                        { reviewed: true, action: 'keep' }, true)}>
                      保留原判
                    </button>
                  )}
                  {fastMark?.canConfirm && !hasMultipleMarks(currentFastIssue) && (
                    <button type="button" className="col-span-2 rounded-lg border border-teal-300 py-2 text-sm text-teal-800"
                      onClick={() => void applyEdit(currentFastIssue.run_index, currentFastIssue.id,
                        { confirm_position: true, action: 'position' }, true)}>
                      确认当前批注位置
                    </button>
                  )}
                </fieldset>
              </div>
            </div>
          )}
        </div>
      ) : (
        /* ── Whole-Sheet Interactive Annotation Canvas Mode ── */
        <div className="flex min-h-56 flex-1 overflow-hidden">
          {/* Left: Questions on current face */}
          <div className="hidden w-40 shrink-0 flex-col border-r border-slate-200 bg-white lg:flex xl:w-52 2xl:w-60">
            <div className="flex items-center justify-between gap-1 border-b border-slate-100 px-2 py-2.5 text-xs">
              <div className="flex gap-1 overflow-x-auto whitespace-nowrap">
                {(runDetail?.sides ?? [1]).map((s) => (
                  <button
                    key={s}
                    type="button"
                    disabled={saving}
                    onClick={() => selectSide(s)}
                    className={`rounded-md px-2.5 py-1 font-medium ${
                      side === s ? 'bg-[#0E232B] text-white' : 'bg-slate-100 text-slate-600 hover:bg-slate-200'
                    }`}
                  >
                    {faceName(s)}
                  </button>
                ))}
              </div>
              <span className="shrink-0 text-[11px] text-slate-400">{sideItems.length} 题</span>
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
                      <div className="truncate font-semibold text-slate-900" title={questionTitle(it)}>{questionTitle(it)}</div>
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
            <div className="flex shrink-0 flex-wrap items-center justify-between gap-1 border-b border-slate-200 bg-slate-50 px-2 py-1.5 text-xs xl:px-4">
              <div className="flex items-center gap-2 text-slate-600">
                <span className={hasMultipleMarks(selectedItem) ? '' : 'hidden xl:inline'}>
                  {hasMultipleMarks(selectedItem) ? multiMarkNotice : '可直接拖动批注调整位置'}
                </span>
                <button
                  type="button"
                  className={`inline-flex shrink-0 items-center gap-1 rounded-md px-2 py-1 font-medium transition ${
                    placeMode ? 'bg-[#0D9488] text-white' : 'bg-white text-slate-700 hover:bg-slate-100'
                  }`}
                  title="可直接拖动批注，或点选试卷上的新位置"
                  aria-pressed={placeMode}
                  disabled={!selectedItem || hasMultipleMarks(selectedItem)}
                  onClick={() => setPlaceMode((v) => !v)}
                >
                  <Crosshair className="h-3.5 w-3.5" />
                  {placeMode ? '点击试卷落点…' : '点选重定位'}
                </button>
              </div>

              <div className="flex items-center gap-1">
                <button
                  type="button"
                  title="缩小" aria-label="缩小" disabled={zoom <= .5 || dragging}
                  onClick={() => zoomBy(-.15)}
                  className="rounded bg-white p-1 text-slate-600 hover:bg-slate-100"
                >
                  <ZoomOut className="h-3.5 w-3.5" />
                </button>
                <span className="w-11 text-center font-mono text-[11px]">{Math.round(zoom * 100)}%</span>
                <button
                  type="button"
                  title="放大" aria-label="放大" disabled={zoom >= 2.6 || dragging}
                  onClick={() => zoomBy(.15)}
                  className="rounded bg-white p-1 text-slate-600 hover:bg-slate-100"
                >
                  <ZoomIn className="h-3.5 w-3.5" />
                </button>
                <button
                  type="button"
                  title="重置缩放" aria-label="重置缩放" disabled={dragging}
                  onClick={() => zoomBy(null)}
                  className="rounded bg-white p-1 text-slate-600 hover:bg-slate-100"
                >
                  <RotateCcw className="h-3.5 w-3.5" />
                </button>
              </div>
            </div>

            <div
              ref={viewportRef}
              className="min-h-0 flex-1 overflow-auto p-2 [overflow-anchor:none] xl:p-5"
            >
              {runIndex !== null && (
                  <div
                    ref={stageRef}
                    onMouseDown={handleCanvasMouseDown}
                    onMouseMove={handleCanvasMouseMove}
                    onMouseUp={() => void handleCanvasMouseUp()}
                    onMouseLeave={() => {
                      if (dragState) void handleCanvasMouseUp();
                    }}
                    style={sheetSize(zoom)}
                    className={`relative mx-auto select-none overflow-hidden rounded-lg bg-white shadow-lg ${
                      placeMode ? 'cursor-crosshair' : dragState ? 'cursor-grabbing' : 'cursor-grab'
                    }`}
                  >
                    <img
                      key={imageKey}
                      src={reviewMediaUrl(backend, runIndex, side, mediaVer + ':' + runVersion)}
                      onLoad={imageLoaded}
                      onError={() => { setImageReady(false); setError('原卷加载失败，请重新选择这份试卷。'); }}
                      alt={`第 ${side} 面`}
                      draggable={false}
                      className="block h-auto w-full"
                    />
                    <svg
                      viewBox="0 0 1000 1000"
                      preserveAspectRatio="none"
                      className="pointer-events-none absolute inset-0 h-full w-full"
                    >
                      {sideItems.map((it) => {
                        const box = dragState?.qid === it.id ? dragState.liveBox : dragOrigin(it);
                        return <g key={it.id}>{renderMarkSvg(it, box, it.id === selectedQid, state.marks.hide_correct)}</g>;
                      })}
                    </svg>
                    {side===1 && displayedRun?.paper_stamp && imageReady &&
                      <ScorePin key={displayedRun.run_index} stamp={displayedRun.paper_stamp}
                        disabled={saving || !!working || !!dragState || placeMode || textDraft}
                        onMove={position=>void movePaperScore(position)}/>}
                  </div>
              )}
            </div>
          </div>

          {/* Right: Selected Item Inspector & Quick Verdict */}
          <div className="flex w-56 shrink-0 flex-col border-l border-slate-200 bg-white p-2 lg:w-64 xl:w-80 xl:p-4">
            <div className="mb-2 flex shrink-0 items-center gap-1 text-xs lg:hidden">
              <select aria-label="查看卷面" value={side} disabled={saving || dragging}
                className="max-w-20 rounded-md border border-slate-200 p-1.5"
                onChange={e => selectSide(Number(e.target.value))}>
                {(runDetail?.sides ?? [1]).map(s => <option key={s} value={s}>{faceName(s)}</option>)}
              </select>
              <select aria-label="查看本面题目" value={selectedQid} disabled={saving || dragging || !sideItems.length}
                className="min-w-0 flex-1 rounded-md border border-teal-300 bg-teal-50 p-1.5 text-teal-900"
                onChange={e => { setPlaceMode(false); setSelectedQid(e.target.value); }}>
                {!sideItems.length && <option value="">本面暂无题目</option>}
                {sideItems.map(it => <option key={it.id} value={it.id}>
                  {questionTitle(it)} · {it.issue ? '疑点' : it.verdict === 'correct' ? '对' : it.verdict === 'partial' ? '半对' : '错'}
                </option>)}
              </select>
            </div>
            {!selectedItem || selectedItem.page !== side || runIndex === null || !imageReady ? (
              <div className="flex flex-1 items-center justify-center text-xs text-slate-400">
                {imageReady ? '请选择题目查看详情与判分' : '等待原卷加载'}
              </div>
            ) : (
              <div className="flex min-h-0 flex-1 flex-col gap-2 overflow-y-auto break-words xl:gap-3.5 [&>*]:shrink-0">
                <div className="flex items-center justify-between">
                  <span className="break-words text-sm font-bold text-slate-900">{questionTitle(selectedItem)}</span>
                  <span className="text-xs text-slate-500">得分 {selectedItem.score}/{selectedItem.points}</span>
                </div>

                <div className="rounded-xl bg-teal-50/70 p-3 text-xs max-lg:flex max-lg:items-baseline max-lg:gap-2 max-lg:p-2">
                  <div className="shrink-0 text-slate-500">参考答案</div>
                  <div className="min-w-0 text-sm font-semibold text-teal-950 lg:mt-0.5">{selectedItem.expected || '—'}</div>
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
                        onClick={() => void applyEdit(runIndex, selectedItem.id, { transcription: transDraft, action: 'transcribe' })}
                        className="rounded-lg bg-slate-800 px-2.5 text-xs text-white"
                      >
                        存
                      </button>
                    )}
                  </div>
                </div>

                {(wholeMark?.note || selectedItem.reading_summary) && (
                  <div className="max-h-56 space-y-2 overflow-auto rounded-xl border border-slate-200 bg-slate-50 p-2 font-mono text-[11px] whitespace-pre-wrap break-words text-slate-700 lg:p-3">
                    {wholeMark?.risk ? <button type="button" disabled={saving || hasMultipleMarks(selectedItem)} onClick={() => setPlaceMode(true)}
                      className="block text-left font-bold text-amber-800 underline">{wholeMark.note}</button>
                      : wholeMark?.note && <p className="text-sky-800">{wholeMark.note}</p>}
                    {selectedItem.reading_summary && <p>{selectedItem.reading_summary}</p>}
                  </div>
                )}

                <div className="grid grid-cols-2 gap-2">
                  <button
                    type="button"
                    disabled={saving}
                    onClick={() =>
                      void applyEdit(runIndex, selectedItem.id, { verdict: 'correct', is_blank: false, reviewed: true, action: 'correct' }, true)
                    }
                    className="rounded-lg bg-emerald-600 py-2 text-xs font-semibold text-white hover:bg-emerald-700"
                  >
                    1 · 判对 ✓
                  </button>
                  <button
                    type="button"
                    disabled={saving}
                    onClick={() =>
                      void applyEdit(runIndex, selectedItem.id, { verdict: 'incorrect', is_blank: false, reviewed: true, action: 'incorrect' }, true)
                    }
                    className="rounded-lg bg-red-600 py-2 text-xs font-semibold text-white hover:bg-red-700"
                  >
                    2 · 判错
                  </button>
                  <button
                    type="button"
                    disabled={saving}
                    onClick={() =>
                      void applyEdit(runIndex, selectedItem.id, { verdict: 'incorrect', is_blank: true, reviewed: true, action: 'blank' }, true)
                    }
                    className="rounded-lg border border-slate-200 bg-white py-2 text-xs font-medium text-slate-700 hover:bg-slate-50"
                  >
                    3 · 未作答
                  </button>
                  <button
                    type="button"
                    disabled={saving}
                    onClick={() =>
                      void applyEdit(runIndex, selectedItem.id, { verdict: 'partial', is_blank: false, reviewed: true, action: 'partial' }, true)
                    }
                    className="rounded-lg border border-amber-300 bg-amber-50 py-2 text-xs font-medium text-amber-900 hover:bg-amber-100"
                  >
                    4 · 半对 ✓/
                  </button>
                </div>

                {selectedItem.can_keep_grade && !wholeMark?.risk && transDraft === selectedItem.transcription && (
                  <button type="button" disabled={saving}
                    onClick={() => void applyEdit(runIndex, selectedItem.id, { reviewed: true, action: 'keep' }, true)}
                    className="w-full rounded-lg border border-teal-400 bg-teal-50 py-1.5 text-xs font-medium text-teal-800 hover:bg-teal-100">
                    保留原判
                  </button>
                )}
                {wholeMark?.canConfirm && !hasMultipleMarks(selectedItem) && (
                  <button
                    type="button"
                    disabled={saving}
                    onClick={() => void applyEdit(runIndex, selectedItem.id, { confirm_position: true, action: 'position' })}
                    className="w-full rounded-lg border border-teal-400 bg-teal-50 py-1.5 text-xs font-medium text-teal-800 hover:bg-teal-100"
                  >
                    确认当前批注位置
                  </button>
                )}

                {/* Batch Offset Micro-adjustment */}
                <div className="mt-auto rounded-xl border border-slate-200 bg-slate-50/80 p-2 text-xs xl:p-3">
                  <div className="flex flex-wrap items-center justify-between gap-1 font-medium text-slate-700">
                    <span>微调整批当前面偏移</span>
                    <span className="font-mono text-[11px] text-slate-500">
                      X {runDetail?.offsets[String(side)]?.[0] ?? 0} / Y {runDetail?.offsets[String(side)]?.[1] ?? 0} mm
                    </span>
                  </div>
                  <div className="mt-2 grid grid-cols-4 gap-1 xl:gap-1.5">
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

      {aiTarget && <StudentAiReview target={aiTarget}
        onClose={() => { setAiTarget(null); setRefresh(n => n + 1); }}
        onApplied={res => {
          requestId.current += 1;
          setUndoStack(stack => [...stack.slice(-39), {
            runIndex: res.run.run_index, questionId: String(res.before.id), before: res.before,
          }]);
          setReview(res.review);
          if (res.run.run_index === runIndex) setRunDetail(res.run);
          if (res.run.run_index === aiTarget.run_index) {
            const anchor = res.run.items.find(item => item.id === aiTarget.question_id);
            if (anchor) setAiTarget({ ...aiTarget, review_token: anchor.review_token });
          }
          onStateChange(res.state);
        }} />}
      {scoring && <PaperScoreEditor initial="rule" onClose={()=>setScoring(false)}
        preview={displayedRun && reviewMediaUrl(backend, displayedRun.run_index, 1, mediaVer + ':' + displayedRun.run_version)}
        onSaved={()=>{
          setScoring(false);
          setRefresh(v=>v+1);
          void api.projectState().then(onStateChange).catch(e=>setError(e.message));
          onNotify('卷面打分已同步，已导出的 PDF 请重新导出。');
        }}/>}
      {stylesOpen && <ReviewStyleModal initial={state.marks} onClose={() => setStylesOpen(false)}
        onSaved={marks => {
          setStylesOpen(false);
          onStateChange({ ...state, marks });
          onNotify('批注样式已保存，已导出的 PDF 请重新导出。');
        }} />}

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

function ReviewStyleModal({ initial, onSaved, onClose }: {
  initial: MarkOptions;
  onSaved: (marks: MarkOptions) => void;
  onClose: () => void;
}) {
  const [marks, setMarks] = useState(initial);
  const [styles, setStyles] = useState<string[]>([]);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  useEffect(() => {
    let active = true;
    api.systemInfo().then(info => { if (active) setStyles(info.check_styles); })
      .catch(e => { if (active) setError(e.message); });
    return () => { active = false; };
  }, []);

  async function save() {
    setSaving(true);
    try { onSaved(await api.saveMarkSettings(marks)); }
    catch (e) { setError((e as Error).message); setSaving(false); }
  }

  return <Modal open title="批注样式" widthClass="max-w-xl" onClose={() => { if (!saving) onClose(); }}
    footer={<>
      {error && <span role="alert" className="mr-auto text-xs text-red-700">{error}</span>}
      <button disabled={saving} onClick={onClose} className="shrink-0 px-3 py-2 text-sm">取消</button>
      <button disabled={saving || !styles.length} onClick={() => void save()}
        className="shrink-0 rounded-lg bg-teal-700 px-4 py-2 text-sm text-white disabled:opacity-50">保存样式</button>
    </>}>
    <fieldset disabled={saving} className="min-w-0">
      <MarkStyleEditor marks={marks} setMarks={setMarks} checkStyles={styles} />
    </fieldset>
  </Modal>;
}

function FastCropPreview({ onReady, src, item, hideCorrect, onPlace }: {
  onReady: () => void;
  src: string;
  item: ReviewIssueItem;
  hideCorrect: boolean;
  onPlace?: (x: number, y: number) => Promise<void>;
}) {
  const [ratio, setRatio] = useState(0);
  const [placing, setPlacing] = useState(false);
  const [point, setPoint] = useState<[number,number] | null>(null);
  const status = markStatus(item, hideCorrect);
  useLayoutEffect(() => { setPlacing(false); }, [item.review_token, status.symbol?.box.join(), hideCorrect]);
  const [x, y, u, v] = previewCrop(item, status.boxes);
  const w = u-x, h = v-y;
  const aspect = ratio > 0 ? ratio*w/h : 1;
  const target = item.target_box;

  return <>
    <div className="flex flex-wrap items-center gap-2 px-3 py-2 text-xs">
      {hasMultipleMarks(item) ? <span className="text-amber-900">{multiMarkNotice}</span> :
      <button type="button" aria-pressed={placing} disabled={!onPlace || ratio <= 0} onClick={() => setPlacing(!placing)}
        className="rounded-lg bg-teal-800 px-3 py-1.5 text-white disabled:opacity-50">
        {point ? '正在保存落点…' : placing ? '请点击落点 · 再按取消' : '点选批注位置'}
      </button>}
      {status.note && <span role="status" className={`max-h-16 min-w-32 flex-1 overflow-auto break-words ${status.risk ? 'font-bold text-amber-900' : 'text-sky-800'}`}>
        {status.note}
      </span>}
    </div>
    <div className="flex min-h-0 flex-1 items-center justify-center bg-[#DCE3E8]/60 [container-type:size]">
      {ratio <= 0 && <p className="text-sm text-slate-600">{ratio < 0 ? '裁图加载失败，请展开整卷查看。' : '正在加载作答原图…'}</p>}
      {/* 只裁视窗。图片和整卷 SVG 共用完整纸面，按实际缩放后的纸面反算落点。 */}
      <div className={ratio > 0 ? 'relative overflow-hidden bg-white shadow-sm' : 'hidden'}
        style={{ width: `min(100cqw, ${aspect * 100}cqh)`, aspectRatio: aspect }}>
        <div className="absolute" style={{ width: `${100/w}%`, height: `${100/h}%`,
          left: `${-100*x/w}%`, top: `${-100*y/h}%` }}>
          <img src={src} alt="局部裁图特写" draggable={false}
            onLoad={e => {
              setRatio(e.currentTarget.naturalWidth / e.currentTarget.naturalHeight);
              onReady();
            }}
            onError={() => setRatio(-1)}
            className={`block h-full w-full select-none ${placing ? 'cursor-crosshair' : ''}`}
            onClick={e => {
              if (!placing || !onPlace || ratio <= 0) return;
              const r = e.currentTarget.getBoundingClientRect();
              if (!r.width || !r.height) return;
              setPlacing(false);
              const px = (e.clientX-r.left)/r.width, py = (e.clientY-r.top)/r.height;
              setPoint([px,py]);
              void onPlace(px,py).finally(() => setPoint(null));
            }} />
          <svg viewBox="0 0 1000 1000" preserveAspectRatio="none" aria-hidden
            className="pointer-events-none absolute inset-0 h-full w-full">
            {target && !status.missing && <rect x={target[0]*1000} y={target[1]*1000}
              width={(target[2]-target[0])*1000} height={(target[3]-target[1])*1000}
              fill="none" stroke="#0D9488" strokeWidth={1.5} strokeDasharray="6 4" vectorEffect="non-scaling-stroke"/>}
            {point ? <circle cx={point[0]*1000} cy={point[1]*1000} r={3} fill="#007eaa"/>
              : renderMarkSvg(item, dragOrigin(item), !status.symbol || status.risk, hideCorrect)}
          </svg>
        </div>
      </div>
    </div>
  </>;
}
