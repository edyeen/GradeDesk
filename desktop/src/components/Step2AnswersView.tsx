import { useCallback, useEffect, useMemo, useRef, useState, type MouseEvent, type PointerEvent } from 'react';
import {
  AlertTriangle,
  ArrowRight,
  CheckCheck,
  CheckCircle2,
  ClipboardPaste,
  Crosshair,
  FileText,
  MoreHorizontal,
  MousePointer2,
  Move,
  Plus,
  RotateCcw,
  ShieldCheck,
  Sparkles,
  SquareDashedMousePointer,
  Trash2,
  Undo2,
  ZoomIn,
  ZoomOut,
} from 'lucide-react';
import { api, mediaUrl, subscribeTask } from '../api';
import { boundedOffset, enclosedIds, marquee, origin, pagePoint, toggleId, translated, type Point } from '../questionSelection';
import { Modal } from './Modal';
import type { BackendConfig, NormBox, QuestionDraft, QuestionItem, QuestionsState, QuickAnswerRow, WorkspaceState } from '../types';

interface Step2AnswersViewProps {
  backend: BackendConfig;
  state: WorkspaceState;
  onStateChange: (next: WorkspaceState) => void;
  onNotify: (msg: string) => void;
  onGoStep: (stepIndex: number) => void;
  onTrialFirst: () => void;
  onTaskProgress?: (msg: string | null) => void;
}

type ToolMode = 'select' | 'batch' | 'draw_write' | 'draw_number' | 'draw_new';
type BatchAction = 'move' | 'delete' | 'undo';
type BoxField = 'write_box' | 'number_bbox';
interface MoveTarget { id: string; field: BoxField; box: NormBox }

function pendingReason(q: QuestionItem): string {
  if (q.needs_context) return q.context_note?.trim() || '缺少必要资料';
  if (!q.answer?.trim()) return '缺少参考答案';
  if (!q.rubric?.trim()) return '缺少评分规则';
  if (!q.confirmed) return '待教师确认';
  return '';
}

export function Step2AnswersView({
  backend,
  state,
  onStateChange,
  onNotify,
  onGoStep,
  onTrialFirst,
  onTaskProgress,
}: Step2AnswersViewProps) {
  const [data, setData] = useState<QuestionsState | null>(null);
  const [selectedId, setSelectedId] = useState<string>('');
  const [page, setPage] = useState(1);
  const [filter, setFilter] = useState<'all' | 'pending' | 'context'>('all');
  const [search, setSearch] = useState('');
  const [tool, setTool] = useState<ToolMode>('select');
  const [toolBeforeDraw, setToolBeforeDraw] = useState<'select' | 'batch'>('select');
  const batchMode = tool === 'batch';
  const [picked, setPicked] = useState<string[]>([]);
  const [offset, setOffset] = useState(origin);
  const [area, setArea] = useState<NormBox | null>(null);
  const [undo, setUndo] = useState<{ id: string; token: string; label: string } | null>(null);
  const [confirmAction, setConfirmAction] = useState<'move' | 'delete' | null>(null);
  const gesture = useRef<{ pointer: number; start: Point; offset: Point; id?: string; dragged: boolean } | null>(null);
  const suppressClickRef = useRef(false);
  const moved = offset.x !== 0 || offset.y !== 0;
  const graded = state.project.counts.runs > 0;
  const [paperWidth, paperHeight] = state.project.paper;
  const [syncOnly, setSyncOnly] = useState(graded);
  useEffect(() => setSyncOnly(graded), [state.project.id, graded]);
  const [zoom, setZoom] = useState(1);
  const [imgVersion, setImgVersion] = useState(() => Date.now());
  const mediaVer = `${state.project.id}:${state.project.revision}:${imgVersion}`;

  const [draft, setDraft] = useState<QuestionItem | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const moreRef = useRef<HTMLDivElement>(null);
  const [moreOpen, setMoreOpen] = useState(false);
  const [supplementBusy, setSupplementBusy] = useState(false);
  const [recognizeBusy, setRecognizeBusy] = useState(false);
  const [quickOpen, setQuickOpen] = useState(false);
  const [quickPasted, setQuickPasted] = useState('');
  const [quickRows, setQuickRows] = useState<QuickAnswerRow[]>([]);
  const [quickOverwrite, setQuickOverwrite] = useState(false);
  const [quickBusy, setQuickBusy] = useState(false);
  const [quickError, setQuickError] = useState<string | null>(null);
  const [quickStatus, setQuickStatus] = useState('');
  const [draftsOpen, setDraftsOpen] = useState(false);
  const [drafts, setDrafts] = useState<QuestionDraft[]>([]);
  const [draftsBusy, setDraftsBusy] = useState(false);

  useEffect(() => {
    if (tool !== 'draw_new' && tool !== 'draw_write' && tool !== 'draw_number') return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setDrawStart(null);
        setDrawCur(null);
        setTool(toolBeforeDraw);
      }
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [tool, toolBeforeDraw]);

  useEffect(() => {
    if (!moreOpen) return;
    const onDown = (e: globalThis.MouseEvent) => {
      if (moreRef.current && !moreRef.current.contains(e.target as Node)) setMoreOpen(false);
    };
    document.addEventListener('mousedown', onDown);
    return () => document.removeEventListener('mousedown', onDown);
  }, [moreOpen]);

  // Drawing state on image overlay
  const stageRef = useRef<HTMLDivElement | null>(null);
  const [drawStart, setDrawStart] = useState<{ x: number; y: number } | null>(null);
  const [drawCur, setDrawCur] = useState<{ x: number; y: number } | null>(null);
  const [pendingPress, setPendingPress] = useState<{ start: { x: number; y: number }; targets: MoveTarget[]; q: QuestionItem; field: BoxField } | null>(null);
  const [moveDrag, setMoveDrag] = useState<{ start: { x: number; y: number }; targets: MoveTarget[] } | null>(null);
  const [moveCur, setMoveCur] = useState<{ x: number; y: number } | null>(null);
  const [hoverMove, setHoverMove] = useState<BoxField | null>(null);

  useEffect(() => {
    setPicked([]); setOffset(origin); setArea(null); setUndo(null);
    setConfirmAction(null); setTool('select'); gesture.current = null;
  }, [state.project.id]);

  const load = useCallback(async (keepId?: string) => {
    try {
      const res = await api.getQuestions();
      setData(res);
      setImgVersion(Date.now());
      setSelectedId((prev) => {
        const wanted = keepId ?? prev;
        if (wanted && res.items.some((q) => q.id === wanted)) return wanted;
        return res.items[0]?.id ?? '';
      });
    } catch (e) {
      setError((e as Error).message);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load, state.project.id, state.project.revision]);

  const selected = useMemo(
    () => data?.items.find((q) => q.id === selectedId) ?? null,
    [data, selectedId],
  );
  const dirtyDraft = !!draft && !!selected && draft.id === selected.id && JSON.stringify(draft) !== JSON.stringify(selected);

  useEffect(() => {
    if (selected) {
      setDraft({ ...selected });
      if (!batchMode) setPage(selected.page || 1);
    } else {
      setDraft(null);
    }
  }, [selected]);

  const filteredItems = useMemo(() => {
    if (!data) return [];
    const kw = search.trim().toLowerCase();
    return data.items.filter((q) => {
      if (filter === 'pending' && q.confirmed) return false;
      if (filter === 'context' && !q.needs_context) return false;
      if (kw) {
        const hay = `${q.label} ${q.id} ${q.prompt ?? ''} ${q.answer ?? ''}`.toLowerCase();
        if (!hay.includes(kw)) return false;
      }
      return true;
    });
  }, [data, filter, search]);

  const pageQuestions = useMemo(
    () => (data?.items ?? []).filter((q) => (q.page || 1) === page),
    [data, page],
  );
  const chosen = pageQuestions.filter(q => picked.includes(q.id));
  const shown = batchMode && moved ? pageQuestions.map(q => picked.includes(q.id) ? translated(q, offset) : q) : pageQuestions;
  const targets = batchMode ? chosen : selected ? [selected] : [];
  const canUndo = undo && undo.token === data?.layout_token && !moved && !dirtyDraft && !saving;

  const activeIds = picked.length ? picked : selectedId ? [selectedId] : [];

  function inBox(pt: { x: number; y: number }, b?: NormBox | null): boolean {
    return Boolean(b && b.length === 4 && pt.x >= b[0] && pt.x <= b[2] && pt.y >= b[1] && pt.y <= b[3]);
  }

  function sameBox(a?: NormBox | null, b?: NormBox | null, tol = 0.008): boolean {
    return Boolean(a && b && a.length === 4 && b.length === 4 && a.every((v, i) => Math.abs(v - b[i]) < tol));
  }

  function numberPrefix(label?: string): string {
    return (label || '').trim().replace(/第\s*\d+\s*[空格题部分个小问]+\s*$/, '').trim();
  }

  function numberGroupIds(q: QuestionItem): string[] {
    const num = q.number_bbox;
    if (!num || num.length !== 4) return [q.id];
    const prefix = numberPrefix(q.label);
    const qPage = q.page || 1;
    return (data?.items ?? [])
      .filter((other) => (other.page || 1) === qPage
        && (sameBox(other.number_bbox, num)
          || (!other.number_bbox && Boolean(prefix) && numberPrefix(other.label) === prefix)))
      .map((other) => other.id);
  }

  function hitBox(pt: { x: number; y: number }): { q: QuestionItem; field: BoxField } | null {
    for (const q of pageQuestions) {
      if (inBox(pt, q.number_bbox)) return { q, field: 'number_bbox' };
    }
    for (const q of pageQuestions) {
      if (inBox(pt, q.write_box)) return { q, field: 'write_box' };
    }
    return null;
  }

  function collectTargets(ids: string[], field: BoxField): MoveTarget[] {
    const list: MoveTarget[] = [];
    for (const q of pageQuestions) {
      if (!ids.includes(q.id)) continue;
      const box = q[field];
      if (box && box.length === 4) list.push({ id: q.id, field, box });
    }
    return list;
  }

  function hoverFieldAt(pt: { x: number; y: number }): BoxField | null {
    if (tool !== 'select') return null;
    return hitBox(pt)?.field ?? null;
  }

  function clampMoveDelta(targets: MoveTarget[], dx: number, dy: number) {
    const minDx = Math.max(...targets.map((t) => -t.box[0]));
    const maxDx = Math.min(...targets.map((t) => 1 - t.box[2]));
    const minDy = Math.max(...targets.map((t) => -t.box[1]));
    const maxDy = Math.min(...targets.map((t) => 1 - t.box[3]));
    return { dx: Math.max(minDx, Math.min(maxDx, dx)), dy: Math.max(minDy, Math.min(maxDy, dy)) };
  }

  function choose(q: QuestionItem) {
    if (saving || moved || dirtyDraft) return;
    if (batchMode) {
      if (q.page === page) setPicked(ids => toggleId(ids, q.id));
      return;
    }
    setPicked([]);
    setSelectedId(q.id);
    setPage(q.page);
  }

  // A click without dragging enters alpha10's batch adjustment and selects
  // every question sharing this printed number; a direct drag edits positions.
  function openBatchForNumberGroup(q: QuestionItem) {
    if (saving || dirtyDraft || moved) return;
    const group = numberGroupIds(q);
    setTool('batch');
    setPicked(group);
    setSelectedId(q.id);
    setPage(q.page || 1);
    setOffset(origin);
    setArea(null);
    setUndo(null);
    gesture.current = null;
    onNotify(`已进入批量调整，已选中同题号的 ${group.length} 道题`);
  }

  function switchTool(next: ToolMode) {
    if (saving || dirtyDraft || moved) return;
    setHoverMove(null);
    if (next === 'draw_write' || next === 'draw_number' || next === 'draw_new') {
      setToolBeforeDraw(batchMode ? 'batch' : 'select');
    }
    if (batchMode && next !== 'batch' && selected?.page !== page) {
      setSelectedId(chosen[0]?.id ?? pageQuestions[0]?.id ?? '');
    }
    // Keep the multi-selection when redrawing the orange number box so all
    // selected sub-questions can share one printed number location.
    if (next === 'draw_number' && batchMode && picked.length) {
      setTool(next); setError(null);
      return;
    }
    setPicked([]); setArea(null); gesture.current = null;
    setTool(next); setError(null);
  }

  function beginSelection(e: PointerEvent<HTMLDivElement>) {
    suppressClickRef.current = false;
    if (!batchMode || saving || e.button !== 0 || !e.isPrimary) return;
    const start = normPoint(e);
    if (!start) return;
    const id = (e.target as Element).closest('[data-question]')?.getAttribute('data-question') ?? undefined;
    if (moved && (!id || !picked.includes(id))) return;
    e.preventDefault();
    e.currentTarget.setPointerCapture(e.pointerId);
    gesture.current = { pointer: e.pointerId, start, offset, id, dragged: false };
  }

  function trackSelection(e: PointerEvent<HTMLDivElement>, finish = false) {
    const drag = gesture.current;
    const pt = normPoint(e);
    if (!drag || drag.pointer !== e.pointerId || !pt) return;
    const rect = e.currentTarget.getBoundingClientRect();
    const dx = pt.x - drag.start.x, dy = pt.y - drag.start.y;
    if (Math.hypot(dx * rect.width, dy * rect.height) >= 3) drag.dragged = true;
    if (drag.dragged && drag.id && picked.includes(drag.id)) {
      setOffset(boundedOffset(chosen, { x: drag.offset.x + dx, y: drag.offset.y + dy }));
    } else if (!drag.id && drag.dragged) {
      const box = marquee(drag.start, pt);
      if (finish) {
        const ids = enclosedIds(pageQuestions, page, box);
        setPicked(prev => [...new Set([...prev, ...ids])]);
      } else setArea(box);
    } else if (finish && drag.id && !moved) {
      const id = drag.id;
      setPicked(prev => toggleId(prev, id));
    }
    if (finish) { gesture.current = null; setArea(null); }
  }

  function cancelSelection() {
    if (gesture.current) setOffset(gesture.current.offset);
    gesture.current = null;
    setArea(null);
  }

  async function saveBatch(action: BatchAction) {
    if (!data || saving || dirtyDraft || (action === 'undo' && !canUndo)) return;
    setConfirmAction(null); setSaving(true); setError(null);
    try {
      const common = { layout_token: data.layout_token, ids: targets.map(q => q.id), page: targets[0]?.page };
      const res = await api.editQuestionBatch(action === 'undo'
        ? { layout_token: data.layout_token, action, undo_id: undo!.id }
        : action === 'delete' ? { ...common, action, confirm_delete: true }
        : { ...common, action, dx: offset.x, dy: offset.y, sync_marks_only: graded });
      setData(res.questions);
      onStateChange(res.state);
      const label = (action === 'delete' ? '删除 ' : '移动 ') + targets.length + ' 题';
      setUndo(res.undo_id ? { id: res.undo_id, token: res.questions.layout_token, label } : null);
      setOffset(origin);
      if (action !== 'move') {
        setPicked([]);
        setSelectedId(prev => res.questions.items.some(q => q.id === prev) ? prev :
          (res.questions.items.find(q => q.page === page) ?? res.questions.items[0])?.id ?? '');
      }
      onNotify((action === 'undo' ? '已撤销上次操作' : '已' + label) + (graded ? '，判分已保留，请重新导出受影响的 PDF' : ''));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setSaving(false);
    }
  }

  async function regradeOne(batch: NonNullable<QuestionsState['regrade_batches']>[number], q: QuestionItem) {
    if(!window.confirm(`只重批「${batch.name}」中答案已改的「${q.label}」？保留教师手动判分。模型调用可能计费。`))return;
    setSaving(true);setError(null);
    try {
      const started=await api.startGradeBatch(batch.id,{mode:batch.mode,question_id:q.id,preserve_teacher:true});
      const done=await subscribeTask<{failures?:string[],stop_detail?:string}>(started.id,s=>onNotify(s.message || '正在重批本题'));
      await load();
      onStateChange(await api.projectState());
      const problem=done.error||done.result?.stop_detail||done.result?.failures?.join('；');
      if(problem || done.status!=='done')setError(problem||'重批未完成，请查看剩余数量');
      else onNotify('本题已重批，请核对疑点');
    }catch(e){setError((e as Error).message);}finally{setSaving(false);}
  }

  async function handleSaveQuestion(confirmNow: boolean) {
    if (!draft) return;
    setSaving(true);
    setError(null);
    try {
      const res = await api.updateQuestion(draft.id, {
        group: draft.group ?? '',
        page: draft.page || 1,
        label: draft.label,
        type: draft.type ?? '',
        prompt: draft.prompt ?? '',
        answer: draft.answer ?? '',
        rubric: draft.rubric ?? '',
        needs_context: Boolean(draft.needs_context),
        regrade_one: true,
        confirm: confirmNow,
      });
      setData(res.questions);
      onStateChange(res.state);
      onNotify(confirmNow ? `已确认题目「${draft.label || draft.id}」` : '已保存题目修改');
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setSaving(false);
    }
  }

  async function handleAddQuestion() {
    if (!data || data.blank_count === 0) {
      setError('请先在第 1 步导入试题。');
      return;
    }
    setSaving(true);
    setError(null);
    try {
      let nextNum = data.items.length + 1;
      while (data.items.some(q => q.id === `Q${nextNum}`)) nextNum++;
      const res = await api.addQuestion({
        id: `Q${nextNum}`,
        label: `第${nextNum}题`,
        page,
        type: '填空',
        prompt: '',
        answer: '',
        rubric: '按参考答案判分',
        write_box: [0.15, 0.18, 0.55, 0.25],
      });
      setData(res.questions);
      onStateChange(res.state);
      const newest = res.questions.items[res.questions.items.length - 1];
      if (newest) setSelectedId(newest.id);
      onNotify('已新增题目，可在右侧编辑并在画布框选答题区');
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setSaving(false);
    }
  }

  async function handleBulkConfirm() {
    setSaving(true);
    setError(null);
    try {
      const res = await api.bulkConfirmQuestions();
      setData(res.questions);
      onStateChange(res.state);
      onNotify(`批量确认 ${res.confirmed} 题${res.skipped ? `，跳过 ${res.skipped} 题（缺资料或内容不完整）` : ''}`);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setSaving(false);
    }
  }

  async function handleApproveLayout() {
    setSaving(true);
    setError(null);
    try {
      const res = await api.approveLayout();
      setData(res.questions);
      onStateChange(res.state);
      onNotify('全部题框已确认，可以进入第 3 步批改学生作业');
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setSaving(false);
    }
  }

  function startAddQuestionBox() {
    if (!data || data.blank_count === 0) {
      setError('请先在第 1 步导入试题。');
      return;
    }
    setError(null);
    setTool('draw_new');
  }

  async function handleTeacherOverride() {
    const ids = picked.length ? picked : selected ? [selected.id] : [];
    if (!ids.length) {
      setError('请先选择题目（可勾选复选框或按住 Ctrl/Shift 多选）。');
      return;
    }
    if (!window.confirm(`教师裁定并确认选中的 ${ids.length} 道题？\n将解除这些题的「缺少必要资料」标记并确认答案与评分规则；答案或规则为空的题会跳过，已确认内容不会被覆盖。`)) return;
    setSaving(true);
    setError(null);
    try {
      const res = await api.bulkConfirmQuestions(ids);
      setData(res.questions);
      onStateChange(res.state);
      setPicked([]);
      onNotify(`教师裁定完成，确认 ${res.confirmed} 题${res.skipped ? `，跳过 ${res.skipped} 题（答案或评分规则为空）` : ''}`);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setSaving(false);
    }
  }

  async function handleSupplement() {
    const ids = picked.length ? picked : selected ? [selected.id] : [];
    if (!ids.length) {
      setError('请先选择需要补全的题目（可勾选复选框或按住 Ctrl/Shift 多选）。');
      return;
    }
    if (!window.confirm(`仅用第 1 步已追加的参考材料，为选中的 ${ids.length} 道缺答/缺资料题补全参考答案与评分规则？\n此次请求可能计费；不改动其他题目，也不覆盖已有答案。`)) return;
    setSupplementBusy(true);
    setError(null);
    try {
      const started = await api.startSupplement(ids);
      const done = await subscribeTask<{ resolved?: number; total?: number }>(
        started.id,
        (s) => onTaskProgress?.(s.message || '正在补全选中题目的答案…'),
      );
      await load();
      onStateChange(await api.projectState());
      if (done.status === 'done') {
        onNotify(`已补齐 ${done.result?.resolved ?? 0}/${done.result?.total ?? ids.length} 题，请核对后确认`);
      } else {
        setError(done.error || '补答未完成，请查看任务提示');
      }
    } catch (e) {
      setError((e as Error).message);
    } finally {
      onTaskProgress?.(null);
      setSupplementBusy(false);
    }
  }

  async function handleRecognizeQuestions() {
    const ids = picked.length ? picked : selected ? [selected.id] : [];
    if (!ids.length) {
      setError('请先在左侧选中要重新识别的题目（可 Ctrl/Shift 多选）。');
      return;
    }
    if (!window.confirm(`用当前模型重新识别选中的 ${ids.length} 道题的题号、ID、所属大题、题型、题干、参考答案与评分规则？\n将直接更新这 ${ids.length} 道题，其他题目和教师改判保留；应用后请逐题核对并重新确认答案，可能计费。请确认已去除学生个人信息。继续？`)) return;
    setRecognizeBusy(true);
    setError(null);
    try {
      const started = await api.recognizeQuestions(ids);
      const done = await subscribeTask<{ updated?: number; ids?: string[] }>(
        started.id,
        (s) => onTaskProgress?.(s.message || '正在重新识别选中题目…'),
      );
      await load(done.result?.ids?.[0]);
      onStateChange(await api.projectState());
      if (done.status !== 'done') {
        setError(done.error || '重新识别未完成，原有题目保持不变');
      } else {
        onNotify(`已重新识别并更新 ${done.result?.updated ?? ids.length} 道题，请逐题核对并重新确认答案`);
      }
    } catch (e) {
      setError((e as Error).message);
    } finally {
      onTaskProgress?.(null);
      setRecognizeBusy(false);
    }
  }

  async function openQuickAnswers() {
    setQuickOpen(true);
    setQuickError(null);
    setQuickStatus('');
    setQuickOverwrite(false);
    setQuickRows(
      (data?.items ?? []).map((q) => ({
        id: q.id,
        label: q.label || q.id,
        type: q.type ?? '',
        answer: q.answer ?? '',
        rubric: q.rubric ?? '',
      })),
    );
  }

  async function handleQuickParse() {
    if (!quickPasted.trim()) {
      setQuickError('请先粘贴答案文本，例如「1-5 ECABD  6. town  7. parks」。');
      return;
    }
    setQuickBusy(true);
    setQuickError(null);
    try {
      const res = await api.parseQuickAnswers(quickPasted);
      setQuickRows(res.items);
      setQuickStatus(`已自动解析填入 ${res.parsed}/${res.items.length} 题答案，请核对后点右下角保存。`);
    } catch (e) {
      setQuickError((e as Error).message);
    } finally {
      setQuickBusy(false);
    }
  }

  async function handleQuickSave() {
    setQuickBusy(true);
    setQuickError(null);
    try {
      const res = await api.saveQuickAnswers(quickRows, quickOverwrite);
      setData(res.questions);
      onStateChange(res.state);
      setQuickOpen(false);
      onNotify(`已保存并确认 ${res.filled}/${quickRows.length} 题参考答案${res.skipped ? `，跳过 ${res.skipped} 题已有答案` : ''}`);
    } catch (e) {
      setQuickError((e as Error).message);
    } finally {
      setQuickBusy(false);
    }
  }

  async function openDrafts() {
    setDraftsOpen(true);
    setDraftsBusy(true);
    try {
      const res = await api.getQuestionDrafts();
      setDrafts(res.items);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setDraftsBusy(false);
    }
  }

  async function handleTrialFirst() {
    if (!data || totalCount === 0) {
      setError('请先在第 1 步识别题目。');
      return;
    }
    if (!window.confirm('先试批一份？\n将先确认全部可用答案，再跳到第 3 步自动试批第一份未批改的有效作业。\n若题框尚未确认，会先提示确认题框。')) return;
    setSaving(true);
    setError(null);
    try {
      const res = await api.bulkConfirmQuestions();
      setData(res.questions);
      onStateChange(res.state);
      onGoStep(2);
      onTrialFirst();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setSaving(false);
    }
  }

  function normPoint(e: MouseEvent<HTMLDivElement>): { x: number; y: number } | null {
    const rect = stageRef.current?.getBoundingClientRect();
    if (!rect || rect.width <= 0 || rect.height <= 0) return null;
    return pagePoint(e.clientX, e.clientY, rect);
  }

  function onStageMouseDown(e: MouseEvent<HTMLDivElement>) {
    if (saving || dirtyDraft || batchMode || e.button !== 0) return;
    if ((e.target as HTMLElement).closest('[data-question-tag]')) return;
    const pt = normPoint(e);
    if (!pt) return;
    if (tool === 'select') {
      const hit = hitBox(pt);
      if (!hit) return;
      // Yellow number boxes move with every question sharing that printed number;
      // a green answer box moves on its own unless batch adjustment is active.
      const targets = hit.field === 'number_bbox'
        ? collectTargets(numberGroupIds(hit.q), 'number_bbox')
        : collectTargets([hit.q.id], 'write_box');
      if (!targets.length) return;
      e.preventDefault();
      setPendingPress({ start: pt, targets, q: hit.q, field: hit.field });
      setMoveCur(pt);
      return;
    }
    if (tool !== 'draw_new') {
      const hasTarget = tool === 'draw_number' && picked.length
        ? pageQuestions.some(q => picked.includes(q.id))
        : Boolean(selected && selected.page === page);
      if (!hasTarget) return;
    }
    e.preventDefault();
    setDrawStart(pt);
    setDrawCur(pt);
  }

  function onStageMouseMove(e: MouseEvent<HTMLDivElement>) {
    const pt = normPoint(e);
    if (!pt) return;
    if (pendingPress) {
      setMoveCur(pt);
      const rect = stageRef.current?.getBoundingClientRect();
      const distance = rect
        ? Math.hypot((pt.x - pendingPress.start.x) * rect.width, (pt.y - pendingPress.start.y) * rect.height)
        : Math.hypot(pt.x - pendingPress.start.x, pt.y - pendingPress.start.y) * 680;
      if (distance >= 3) {
        setMoveDrag({ start: pendingPress.start, targets: pendingPress.targets });
        setPendingPress(null);
      }
      return;
    }
    if (moveDrag) {
      setMoveCur(pt);
      return;
    }
    if (drawStart) {
      setDrawCur(pt);
      return;
    }
    if (tool === 'select') setHoverMove(hoverFieldAt(pt));
  }

  function applyLocalBoxes(updates: Map<string, { field: BoxField; box: NormBox }>) {
    setData(prev => prev ? {
      ...prev,
      items: prev.items.map(q => {
        const u = updates.get(q.id);
        return u ? { ...q, [u.field]: u.box } : q;
      }),
    } : prev);
  }

  function finishDraw() {
    setDrawStart(null);
    setDrawCur(null);
    setHoverMove(null);
    // The mouseup that finishes a draw is followed by a click on the same
    // target; once batch mode is restored that click must not toggle selection.
    suppressClickRef.current = true;
    if (tool === 'draw_write' || tool === 'draw_number' || tool === 'draw_new') {
      setTool(toolBeforeDraw);
    }
  }

  async function onStageMouseUp() {
    if (pendingPress) {
      const { q, field } = pendingPress;
      setPendingPress(null);
      setMoveCur(null);
      suppressClickRef.current = true;
      if (field === 'number_bbox') {
        openBatchForNumberGroup(q);
      } else {
        setPicked([]);
        setSelectedId(q.id);
        setPage(q.page || 1);
      }
      return;
    }
    if (moveDrag) {
      const cur = moveCur;
      const { start, targets } = moveDrag;
      setMoveDrag(null);
      setMoveCur(null);
      if (!cur) return;
      const { dx, dy } = clampMoveDelta(targets, cur.x - start.x, cur.y - start.y);
      if (Math.abs(dx) < 0.002 && Math.abs(dy) < 0.002) return;
      const sync = syncOnly && graded;
      setSaving(true);
      setError(null);
      applyLocalBoxes(new Map(targets.map(t => [t.id, {
        field: t.field,
        box: [t.box[0] + dx, t.box[1] + dy, t.box[2] + dx, t.box[3] + dy] as NormBox,
      }])));
      try {
        if (targets.length > 1 && targets[0].field === 'number_bbox' && data) {
          const res = await api.editQuestionBatch({
            layout_token: data.layout_token,
            action: 'move_number_boxes',
            page,
            ids: targets.map(t => t.id),
            dx, dy,
          });
          setData(res.questions);
          onStateChange(res.state);
        } else {
          let last = null;
          for (const t of targets) {
            const movedBox: NormBox = [t.box[0] + dx, t.box[1] + dy, t.box[2] + dx, t.box[3] + dy];
            last = await api.updateQuestion(t.id, {
              page,
              [t.field]: movedBox,
              sync_marks_only: t.field === 'write_box' && sync,
            });
          }
          if (last) {
            setData(last.questions);
            onStateChange(last.state);
          }
        }
        const didSync = sync && targets.some((t) => t.field === 'write_box');
        const kind = targets[0].field === 'write_box' ? '书写框' : '题号框';
        const label = data?.items.find((q) => q.id === targets[0].id)?.label || targets[0].id;
        onNotify(didSync
          ? `已同步 ${targets.length} 道题的批注位置，原判分保留，请重新导出 PDF`
          : targets.length === 1
            ? `已移动「${label}」的${kind}`
            : `已一起移动 ${targets.length} 道题的${kind}`);
      } catch (e) {
        setError((e as Error).message);
        await load();
      } finally {
        setSaving(false);
      }
      return;
    }
    const drawIds = tool === 'draw_number' && picked.length
      ? pageQuestions.filter(q => picked.includes(q.id)).map(q => q.id)
      : selected ? [selected.id] : [];
    if (!drawStart || !drawCur || (!drawIds.length && tool !== 'draw_new')) {
      finishDraw();
      return;
    }
    const x0 = Math.min(drawStart.x, drawCur.x);
    const y0 = Math.min(drawStart.y, drawCur.y);
    const x1 = Math.max(drawStart.x, drawCur.x);
    const y1 = Math.max(drawStart.y, drawCur.y);
    finishDraw();
    if (x1 - x0 < 0.012 || y1 - y0 < 0.008) return;

    const box: NormBox = [x0, y0, x1, y1];
    if (tool === 'draw_new') {
      if (!data) return;
      const used = new Set(data.items.map((q) => q.id));
      let n = data.items.length + 1;
      while (used.has(`Q${n}`)) n += 1;
      setError(null);
      try {
        const res = await api.addQuestion({
          id: `Q${n}`,
          label: `第${n}题`,
          page,
          type: '填空',
          prompt: '',
          answer: '',
          rubric: '',
          write_box: box,
          bbox: box,
          needs_context: false,
        });
        const newest = res.questions.items[res.questions.items.length - 1];
        setData(res.questions);
        onStateChange(res.state);
        if (newest) setSelectedId(newest.id);
        onNotify('已按画框新增题目，请在右侧填写参考答案与评分规则');
      } catch (e) {
        setError((e as Error).message);
      }
      return;
    }
    if (!drawIds.length) return;
    const field = tool === 'draw_number' ? 'number_bbox' : 'write_box';
    const sync = field === 'write_box' && syncOnly && graded;
    if (field === 'write_box' && graded && !sync &&
        !window.confirm('所有批次中此题的旧判分将失效，需重批后再打印。若只想移动批注，请取消并勾选「只同步各批批注」。确定重画？')) return;
    setSaving(true);
    setError(null);
    applyLocalBoxes(new Map(drawIds.map(id => [id, { field, box }])));
    try {
      if (drawIds.length > 1 && field === 'number_bbox' && data) {
        const res = await api.editQuestionBatch({
          layout_token: data.layout_token,
          action: 'set_number_box',
          page,
          ids: drawIds,
          box,
        });
        setData(res.questions);
        onStateChange(res.state);
      } else {
        let last = null;
        for (const id of drawIds) {
          last = await api.updateQuestion(id, { page, [field]: box, sync_marks_only: sync });
        }
        if (last) {
          setData(last.questions);
          onStateChange(last.state);
        }
      }
      const label = data?.items.find((q) => q.id === drawIds[0])?.label || drawIds[0];
      onNotify(drawIds.length > 1
        ? `已将 ${drawIds.length} 道题的题号框统一画到同一位置`
        : sync ? `已同步「${label}」的批注位置，原判分保留，请重新导出 PDF`
          : `已更新「${label}」的${field === 'write_box' ? '书写框' : '题号框'}`);
    } catch (e) {
      setError((e as Error).message);
      await load();
    } finally {
      setSaving(false);
      if (tool === 'draw_write' || tool === 'draw_number') setTool(toolBeforeDraw);
    }
  }

  // Finish a drag even when the pointer is released outside the stage.
  useEffect(() => {
    if (!moveDrag && !pendingPress && !drawStart) return;
    const onUp = () => void onStageMouseUp();
    window.addEventListener('mouseup', onUp);
    return () => window.removeEventListener('mouseup', onUp);
  });

  const previewBoxes: { box: NormBox; field: BoxField }[] | null = moveDrag && moveCur
    ? (() => {
        const { dx, dy } = clampMoveDelta(moveDrag.targets, moveCur.x - moveDrag.start.x, moveCur.y - moveDrag.start.y);
        return moveDrag.targets.map((t) => ({
          field: t.field,
          box: [t.box[0] + dx, t.box[1] + dy, t.box[2] + dx, t.box[3] + dy] as NormBox,
        }));
      })()
    : drawStart && drawCur
      ? [{
          field: (tool === 'draw_number' ? 'number_bbox' : 'write_box') as BoxField,
          box: [
            Math.min(drawStart.x, drawCur.x),
            Math.min(drawStart.y, drawCur.y),
            Math.max(drawStart.x, drawCur.x),
            Math.max(drawStart.y, drawCur.y),
          ] as NormBox,
        }]
      : null;

  const totalCount = data?.items.length ?? 0;
  const confirmedCount = data?.confirmed_count ?? 0;

  return (
    <div className="flex h-full flex-col overflow-hidden">
      {/* Top Toolbar */}
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-200 bg-white px-5 py-3">
        <div className="flex flex-wrap items-center gap-3">
          <h1 className="text-base font-bold text-slate-900">2 · 核对答案与题框</h1>
          <span className="rounded-full bg-slate-100 px-2.5 py-0.5 text-xs font-medium text-slate-700">
            答案已确认 {confirmedCount} / {totalCount}
          </span>
          {data?.layout_approved ? (
            <span className="inline-flex items-center gap-1 rounded-full bg-emerald-50 px-2.5 py-0.5 text-xs font-medium text-emerald-700">
              <ShieldCheck className="h-3.5 w-3.5" />
              题框已确认
            </span>
          ) : (
            <span className="inline-flex items-center gap-1 rounded-full bg-amber-50 px-2.5 py-0.5 text-xs font-medium text-amber-700">
              <AlertTriangle className="h-3.5 w-3.5" />
              {data?.layout_issues.length ? `${data.layout_issues.length} 题框待核对` : '题框待确认'}
            </span>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            disabled={saving || dirtyDraft || batchMode || !data?.blank_count}
            onClick={startAddQuestionBox}
            className={`inline-flex items-center gap-1 rounded-lg border px-3 py-1.5 text-xs font-medium disabled:opacity-50 ${
              tool === 'draw_new'
                ? 'border-[#0D9488] bg-teal-50 text-teal-800'
                : 'border-slate-200 bg-white text-slate-700 hover:bg-slate-50'
            }`}
          >
            <Plus className="h-3.5 w-3.5" />
            新增题目
          </button>
          <button
            type="button"
            disabled={saving || dirtyDraft || moved || totalCount === 0}
            onClick={() => void openQuickAnswers()}
            className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
          >
            <ClipboardPaste className="h-3.5 w-3.5 text-teal-600" />
            快速粘贴 / 批量填答案
          </button>
          <button
            type="button"
            disabled={saving || dirtyDraft || moved || totalCount === 0}
            onClick={() => void handleBulkConfirm()}
            className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
          >
            <CheckCheck className="h-3.5 w-3.5 text-teal-600" />
            批量确认答案
          </button>
          <button
            type="button"
            disabled={saving || dirtyDraft || moved || totalCount === 0}
            onClick={() => void handleApproveLayout()}
            className="inline-flex items-center gap-1 rounded-lg bg-[#0D9488] px-3 py-1.5 text-xs font-medium text-white hover:bg-[#0F766E] disabled:opacity-50"
          >
            <ShieldCheck className="h-3.5 w-3.5" />
            确认全部题框
          </button>
          <button
            type="button"
            disabled={saving || dirtyDraft || moved || supplementBusy || totalCount === 0}
            onClick={() => void handleTrialFirst()}
            className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
          >
            <Sparkles className="h-3.5 w-3.5 text-teal-600" />
            先试批一份
          </button>
          <div className="relative" ref={moreRef}>
            <button
              type="button"
              onClick={() => setMoreOpen((v) => !v)}
              className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
            >
              <MoreHorizontal className="h-3.5 w-3.5" />
              更多工具
            </button>
            {moreOpen && (
              <div className="absolute right-0 top-full z-30 mt-1 w-60 rounded-xl border border-slate-200 bg-white py-1 shadow-lg">
                <button
                  type="button"
                  disabled={saving || dirtyDraft || moved || batchMode || !data?.blank_count}
                  onClick={() => { setMoreOpen(false); void handleAddQuestion(); }}
                  className="block w-full px-3 py-2 text-left text-xs text-slate-700 hover:bg-slate-50 disabled:opacity-50"
                >
                  按默认位置新增题目
                </button>
                <button
                  type="button"
                  disabled={saving || dirtyDraft || moved || totalCount === 0}
                  onClick={() => { setMoreOpen(false); void handleTeacherOverride(); }}
                  className="block w-full px-3 py-2 text-left text-xs text-slate-700 hover:bg-slate-50 disabled:opacity-50"
                >
                  教师裁定并确认选中题{picked.length ? `（${picked.length}）` : ''}
                </button>
                <button
                  type="button"
                  disabled={supplementBusy || totalCount === 0}
                  onClick={() => { setMoreOpen(false); void handleSupplement(); }}
                  className="block w-full px-3 py-2 text-left text-xs text-slate-700 hover:bg-slate-50 disabled:opacity-50"
                >
                  AI 补全选中缺答{picked.length ? `（${picked.length}）` : ''}
                </button>
                <button
                  type="button"
                  disabled={recognizeBusy || totalCount === 0}
                  onClick={() => { setMoreOpen(false); void handleRecognizeQuestions(); }}
                  className="block w-full px-3 py-2 text-left text-xs text-slate-700 hover:bg-slate-50 disabled:opacity-50"
                >
                  用 AI 重新识别选中题目（全部信息）{picked.length ? `（${picked.length}）` : ''}
                </button>
                <button
                  type="button"
                  onClick={() => { setMoreOpen(false); void openDrafts(); }}
                  className="flex w-full items-center gap-1.5 px-3 py-2 text-left text-xs text-slate-700 hover:bg-slate-50"
                >
                  <FileText className="h-3.5 w-3.5" />
                  查看模型答案草稿
                </button>
              </div>
            )}
          </div>
          <button
            type="button"
            onClick={() => onGoStep(2)}
            disabled={saving || dirtyDraft || moved}
            className="inline-flex items-center gap-1 rounded-lg bg-[#0E232B] px-3 py-1.5 text-xs font-medium text-white hover:bg-[#163F45]"
          >
            第 3 步批改
            <ArrowRight className="h-3.5 w-3.5" />
          </button>
        </div>
      </div>

      {error && (
        <div className="border-b border-red-200 bg-red-50 px-5 py-2 text-xs text-red-700">{error}</div>
      )}
      {dirtyDraft && <div className="border-b border-amber-200 bg-amber-50 px-5 py-2 text-xs text-amber-900">
        此题有未保存的修改。请先保存草稿再切换题目或调整题框。
        <button type="button" className="ml-3 underline" disabled={saving} onClick={() => setDraft(selected)}>放弃本次修改</button>
      </div>}
      <Modal open={!!confirmAction} onClose={() => setConfirmAction(null)}
        title={confirmAction === 'delete' ? `确认删除这 ${targets.length} 道题？` : `同步第 ${page} 面的 ${targets.length} 道题？`}
        footer={<>
          <button type="button" className="rounded-lg border bg-white px-4 py-2 text-sm" onClick={() => setConfirmAction(null)}>取消</button>
          <button type="button" disabled={saving} onClick={() => confirmAction && void saveBatch(confirmAction)}
            className={`rounded-lg px-4 py-2 text-sm text-white ${confirmAction === 'delete' ? 'bg-red-600' : 'bg-teal-700'}`}>
            {confirmAction === 'delete' ? `确认删除 ${targets.length} 题` : '保存并同步批注'}
          </button>
        </>}>
        <p className="text-sm leading-6 text-slate-700">{confirmAction === 'delete'
          ? '所选题目、参考答案、评分规则和关联题框将一起删除。其余题目保留，删除后请重新确认题框。'
          : '所有批次中这些题目的自动批注将随题框移动。保留判分、教师改判和手动移动的批注，不重新识别作答。请重新确认题框并导出受影响的 PDF。'}</p>
        <ul className="mt-3 space-y-1 text-sm">{targets.map(q => <li key={q.id} className="break-all">
          第 {q.page} 面 · {q.label}（{q.id}）
        </li>)}</ul>
      </Modal>

      {/* 3-Column Workbench */}
      <div className="flex min-h-0 flex-1 overflow-hidden">
        {/* Left: Question List */}
        <div className="flex w-40 shrink-0 flex-col border-r border-slate-200 bg-white xl:w-64">
          <div className="space-y-2 border-b border-slate-100 p-3">
            <input
              type="text"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="搜索题号或答案…"
              className="w-full rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-1.5 text-xs outline-none focus:border-teal-500 focus:bg-white"
            />
            <div className="flex gap-1">
              {[
                ['all', '全部'],
                ['pending', '未确认'],
                ['context', '缺资料'],
              ].map(([key, label]) => (
                <button
                  key={key}
                  type="button"
                  onClick={() => setFilter(key as 'all' | 'pending' | 'context')}
                  className={`flex-1 rounded-md py-1 text-[11px] font-medium transition ${
                    filter === key ? 'bg-[#0E232B] text-white' : 'bg-slate-100 text-slate-600 hover:bg-slate-200'
                  }`}
                >
                  {label}
                </button>
              ))}
            </div>
          </div>

          <div className="flex-1 space-y-1 overflow-y-auto p-2">
            {filteredItems.length === 0 ? (
              <div className="py-10 text-center text-xs text-slate-400">
                {totalCount === 0 ? '暂无题目，请先在第 1 步识别或点击「新增题目」' : '无匹配题目'}
              </div>
            ) : (
              filteredItems.map((q) => {
                const active = batchMode ? picked.includes(q.id) : q.id === selectedId;
                const reason = pendingReason(q);
                return (
                  <button
                    key={q.id}
                    type="button"
                    onClick={() => choose(q)}
                    disabled={saving || moved || dirtyDraft || (batchMode && q.page !== page)}
                    aria-pressed={active}
                    className={`flex w-full flex-col rounded-xl border px-3 py-2 text-left transition disabled:opacity-60 ${
                      active
                        ? 'border-teal-500 bg-teal-50/70 shadow-2xs'
                        : 'border-transparent hover:bg-slate-50'
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="truncate text-xs font-semibold text-slate-900">
                        {q.label || q.id}
                      </span>
                      <div className="flex shrink-0 items-center gap-1.5">
                        <span className="font-mono text-[10px] text-slate-400">P{q.page || 1}</span>
                        {q.confirmed ? (
                          <CheckCircle2 className="h-3.5 w-3.5 text-emerald-600" />
                        ) : q.needs_context ? (
                          <AlertTriangle className="h-3.5 w-3.5 text-red-500" />
                        ) : (
                          <span className="h-2 w-2 rounded-full bg-amber-400" />
                        )}
                      </div>
                    </div>
                    <div className="mt-1 truncate text-[11px] text-slate-500">
                      {q.answer || '（未填参考答案）'}
                    </div>
                    {reason && !q.confirmed && (
                      <div className="truncate text-[10px] text-amber-700">{reason}</div>
                    )}
                  </button>
                );
              })
            )}
          </div>
        </div>

        {/* Center: Interactive Canvas */}
        <div className="flex min-w-0 flex-1 flex-col bg-[#DCE3E8]/70">
          {/* Canvas Sub-toolbar */}
          <div className="flex max-h-[40%] shrink-0 flex-wrap items-center justify-between gap-2 overflow-y-auto border-b border-slate-200 bg-slate-50 px-2 py-2 text-xs xl:px-4">
            <div className="flex max-w-full items-center gap-1.5 overflow-x-auto whitespace-nowrap">
              {Array.from({ length: Math.max(1, data?.blank_count ?? 0) }).map((_, i) => (
                <button
                  key={i}
                  type="button"
                  disabled={saving || moved || dirtyDraft}
                  onClick={() => {
                    if (i + 1 === page) return;
                    setPicked([]); setPage(i + 1);
                    if (!batchMode) setSelectedId(data?.items.find(q => q.page === i + 1)?.id ?? '');
                  }}
                  className={`rounded-md px-2.5 py-1 font-medium transition ${
                    page === i + 1 ? 'bg-[#0E232B] text-white' : 'bg-white text-slate-600 hover:bg-slate-100'
                  }`}
                >
                  第 {i + 1} 面
                </button>
              ))}
            </div>

            <div className="flex flex-wrap items-center gap-1">
              {[
                ['select', '点选题目', MousePointer2],
                ['batch', '批量调整', Move],
                ['draw_write', '重画书写框（绿）', SquareDashedMousePointer],
                ['draw_number', '重画题号框（橙）', Crosshair],
              ].map(([id, label, Icon]) => {
                const IconComp = Icon as typeof MousePointer2;
                return (
                  <button
                    key={id as string}
                    type="button"
                    disabled={saving || dirtyDraft || moved}
                    title={id === 'select' ? '直接拖动绿框只移动本题，拖动橙框联动同题号；单击题号进入批量调整，再点选拖动可多选' : undefined}
                    onClick={() => switchTool(id as ToolMode)}
                    className={`inline-flex items-center gap-1 rounded-md px-2.5 py-1 font-medium transition disabled:opacity-60 ${
                      tool === id
                        ? 'bg-[#0D9488] text-white shadow-2xs'
                        : 'bg-white text-slate-600 hover:bg-slate-100'
                    }`}
                  >
                    <IconComp className="h-3.5 w-3.5" />
                    {label as string}
                  </button>
                );
              })}
            </div>

            {undo && undo.token === data?.layout_token && (
              <button type="button" disabled={!canUndo} onClick={() => void saveBatch('undo')}
                className="inline-flex items-center gap-1 rounded-md border border-teal-300 bg-white px-2 py-1 text-teal-800 disabled:opacity-50">
                <Undo2 className="h-3.5 w-3.5" />撤销{undo.label}
              </button>
            )}
            {!batchMode && !!selected?.omr_boxes?.length && (
              <span className="text-xs text-teal-800">重画绿框时请框住整组选项，蓝色小框将同步调整。</span>
            )}
            {!batchMode && graded && (
              <label className="flex cursor-pointer items-center gap-1 text-xs text-teal-800" title="已逐卷手动调整的批注保持原位。改动答案或需要重新识别时请取消勾选。">
                <input type="checkbox" checked={syncOnly} onChange={(e) => setSyncOnly(e.target.checked)} />
                重画书写框时只同步各批批注，保留判分
              </label>
            )}
            {tool === 'draw_new' && (
              <span className="inline-flex items-center gap-2 text-xs text-teal-800">
                <Plus className="h-3.5 w-3.5" />
                新增题目：在试卷上拖出答题框，松开后自动建题并在右侧填写答案与评分规则（不调用 AI）。
                <button type="button" onClick={() => setTool('select')}
                  className="rounded border border-teal-300 bg-white px-1.5 py-0.5 text-[11px] text-teal-800 hover:bg-teal-50">
                  取消
                </button>
              </span>
            )}
            <div className="flex items-center gap-1">
              <button
                type="button"
                onClick={() => setZoom((z) => Math.max(0.5, +(z - 0.15).toFixed(2)))}
                className="rounded-md bg-white p-1 text-slate-600 hover:bg-slate-100"
                title="缩小"
              >
                <ZoomOut className="h-3.5 w-3.5" />
              </button>
              <span className="w-11 text-center font-mono text-[11px] text-slate-600">
                {Math.round(zoom * 100)}%
              </span>
              <button
                type="button"
                onClick={() => setZoom((z) => Math.min(2.6, +(z + 0.15).toFixed(2)))}
                className="rounded-md bg-white p-1 text-slate-600 hover:bg-slate-100"
                title="放大"
              >
                <ZoomIn className="h-3.5 w-3.5" />
              </button>
              <button
                type="button"
                onClick={() => setZoom(1)}
                className="rounded-md bg-white p-1 text-slate-600 hover:bg-slate-100"
                title="重置缩放"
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
            {!data || data.blank_count === 0 ? (
              <div className="flex h-full items-center justify-center text-sm text-slate-500">
                请先在第 1 步导入试题并识别答案
              </div>
            ) : (
              <div className="flex w-max min-w-full justify-center">
                <div
                  ref={stageRef}
                  onPointerDown={beginSelection}
                  onPointerMove={e => trackSelection(e)}
                  onPointerUp={e => trackSelection(e, true)}
                  onPointerCancel={cancelSelection}
                  onLostPointerCapture={cancelSelection}
                  onMouseDown={onStageMouseDown}
                  onMouseMove={onStageMouseMove}
                  onMouseUp={() => void onStageMouseUp()}
                  onMouseLeave={() => {
                    setHoverMove(null);
                    if (pendingPress) { setPendingPress(null); setMoveCur(null); }
                  }}
                  style={{ width: `${Math.round(680 * zoom)}px`, touchAction: batchMode ? 'none' : 'auto' }}
                  className={`relative select-none overflow-hidden rounded-lg bg-white shadow-lg ${
                    batchMode ? (area ? 'cursor-crosshair' : 'cursor-default')
                      : tool !== 'select' ? 'cursor-crosshair'
                      : moveDrag ? 'cursor-grabbing'
                      : hoverMove ? 'cursor-grab' : 'cursor-default'
                  }`}
                >
                  <img
                    key={`${page}-${mediaVer}`}
                    src={mediaUrl(backend, 'blank', page - 1, mediaVer)}
                    alt={`第 ${page} 面`}
                    draggable={false}
                    className="block w-full h-auto"
                  />

                  {/* SVG Box Overlay */}
                  <svg
                    viewBox="0 0 1000 1000"
                    preserveAspectRatio="none"
                    className="pointer-events-none absolute inset-0 h-full w-full"
                  >
                    {shown.map((q) => {
                      const isSel = batchMode ? picked.includes(q.id) : activeIds.includes(q.id);
                      return (
                        <g key={q.id} data-question={q.id}
                           onClick={() => { if (batchMode && !suppressClickRef.current) choose(q); }}
                           className={batchMode ? (isSel ? 'pointer-events-auto cursor-move' : 'pointer-events-auto cursor-pointer') : ''}>
                          {q.write_box && (
                            <rect
                              x={q.write_box[0] * 1000}
                              y={q.write_box[1] * 1000}
                              width={(q.write_box[2] - q.write_box[0]) * 1000}
                              height={(q.write_box[3] - q.write_box[1]) * 1000}
                              fill={isSel ? 'rgba(13, 148, 136, 0.18)' : 'rgba(13, 148, 136, 0.06)'}
                              stroke={isSel ? '#0D9488' : 'rgba(13, 148, 136, 0.6)'}
                              strokeWidth={isSel ? 3.5 : 1.8}
                              vectorEffect="non-scaling-stroke"
                              className={tool === 'select' ? 'pointer-events-auto cursor-pointer' : ''}
                            />
                          )}
                          {Array.isArray(q.omr_boxes) && q.omr_boxes.map((cell, i) => Array.isArray(cell) && cell.length === 4 && (
                            <rect key={i} x={cell[0] * 1000} y={cell[1] * 1000}
                              width={(cell[2] - cell[0]) * 1000} height={(cell[3] - cell[1]) * 1000}
                              fill="none" stroke={isSel ? '#2563EB' : '#2563EB99'}
                              strokeWidth={isSel ? 1.8 : 1} vectorEffect="non-scaling-stroke" pointerEvents="none" />
                          ))}
                          {q.number_bbox && (
                            <rect
                              x={q.number_bbox[0] * 1000}
                              y={q.number_bbox[1] * 1000}
                              width={(q.number_bbox[2] - q.number_bbox[0]) * 1000}
                              height={(q.number_bbox[3] - q.number_bbox[1]) * 1000}
                              fill={isSel ? 'rgba(217, 119, 6, 0.2)' : 'rgba(217, 119, 6, 0.06)'}
                              stroke={isSel ? '#D97706' : 'rgba(217, 119, 6, 0.65)'}
                              strokeWidth={isSel ? 3 : 1.5}
                              vectorEffect="non-scaling-stroke"
                              className={tool === 'select' ? 'pointer-events-auto cursor-pointer' : ''}
                            />
                          )}
                        </g>
                      );
                    })}

                    {area && <rect x={area[0] * 1000} y={area[1] * 1000} width={(area[2] - area[0]) * 1000}
                      height={(area[3] - area[1]) * 1000} fill="#0D948820" stroke="#0F766E" strokeWidth={2}
                      strokeDasharray="6 4" vectorEffect="non-scaling-stroke" />}
                    {previewBoxes?.map((p, i) => (
                      <rect
                        key={`preview-${i}`}
                        x={p.box[0] * 1000}
                        y={p.box[1] * 1000}
                        width={(p.box[2] - p.box[0]) * 1000}
                        height={(p.box[3] - p.box[1]) * 1000}
                        fill={p.field === 'number_bbox' ? 'rgba(217, 119, 6, 0.25)' : 'rgba(13, 148, 136, 0.25)'}
                        stroke={p.field === 'number_bbox' ? '#D97706' : '#0D9488'}
                        strokeDasharray="6 4"
                        strokeWidth={2.5}
                        vectorEffect="non-scaling-stroke"
                      />
                    ))}
                  </svg>

                  {/* Floating Labels for Selected Box */}
                  {shown.map((q) => {
                    const box = q.write_box || q.number_bbox;
                    if (!box) return null;
                    const isSel = batchMode ? picked.includes(q.id) : activeIds.includes(q.id);
                    return (
                      <button
                        key={`tag-${q.id}`}
                        type="button"
                        data-question={q.id}
                        data-question-tag="1"
                        onClick={() => {
                          if (suppressClickRef.current) return;
                          if (batchMode) choose(q);
                          else if (tool === 'select') openBatchForNumberGroup(q);
                        }}
                        style={{
                          left: `${box[0] * 100}%`,
                          top: `${Math.max(0, box[1] * 100 - 2.4)}%`,
                        }}
                        className={`absolute rounded px-1.5 py-0.5 text-[10px] font-semibold leading-none shadow-2xs transition ${
                          isSel
                            ? 'z-20 bg-[#0D9488] text-white'
                            : 'z-10 bg-slate-800/75 text-white hover:bg-[#0D9488]'
                        } ${batchMode && isSel ? 'cursor-move' : tool !== 'select' && !batchMode ? 'pointer-events-none' : ''}`}
                      >
                        {q.label || q.id}
                      </button>
                    );
                  })}
                </div>
              </div>
            )}
          </div>
        </div>

        {/* Right: Question Editor */}
        <div className="flex w-60 shrink-0 flex-col border-l border-slate-200 bg-white xl:w-80">
          {batchMode ? (
            <div className="flex min-h-0 flex-1 flex-col overflow-y-auto text-xs text-slate-700">
              <div className="space-y-4 p-4">
                <div className="flex items-center justify-between">
                  <h2 className="text-sm font-bold text-slate-900">第 {page} 面 · 已选 {chosen.length} 题</h2>
                  <button type="button" disabled={saving || moved} onClick={() => setPicked([])}
                    className="text-teal-700 disabled:opacity-40">清空选区</button>
                </div>
                <p className="leading-5">从空白处拖框，覆盖书写框或题号框中心即可选中。点题框或左侧列表可增减选择；单击题号会自动进入本模式并选中同题号题目。拖动已选题框可整体移动。</p>
                <div className="flex flex-wrap gap-1">
                  {chosen.map(q => <button key={q.id} disabled={saving || moved} onClick={() => choose(q)}
                    className="rounded bg-teal-50 px-2 py-1 text-teal-800">{q.label || q.id}{!moved && ' ×'}</button>)}
                </div>
                <div className="rounded-lg bg-slate-50 p-3">
                  <p className="mb-2 font-semibold">整体微调 · 每次 0.5 mm</p>
                  <div className="grid grid-cols-4 gap-1">
                    {([['左', -1, 0], ['上', 0, -1], ['下', 0, 1], ['右', 1, 0]] as const).map(([label, x, y]) =>
                      <button type="button" key={label} disabled={!chosen.length || saving}
                        className="rounded border border-slate-200 bg-white py-2 text-slate-800 hover:border-teal-500 disabled:opacity-40"
                        onClick={() => setOffset(prev => boundedOffset(chosen, {
                          x: prev.x + x * .5 / paperWidth, y: prev.y + y * .5 / paperHeight,
                        }))}>{label}</button>)}
                  </div>
                  <p className="mt-2 tabular-nums">向右 {(offset.x * paperWidth).toFixed(2)} · 向下 {(offset.y * paperHeight).toFixed(2)} mm</p>
                </div>
                <p className="leading-5">书写框、题号框和涂卡选项一起移动。{moved ? '当前为预览，保存后生效。' : '保存后可在本页撤销上一次操作。'}点「重画题号框（橙）」可将所选多道题的题号框统一画到同一位置。</p>
                {graded && <p className="rounded-lg bg-amber-50 p-3 leading-5 text-amber-900">已有批改，禁止删除。保存将同步各批次的自动批注，保留教师改判和手动批注位置。</p>}
              </div>
              <div className="sticky bottom-0 mt-auto space-y-2 border-t border-slate-100 bg-white p-3">
                <button type="button" disabled={!moved || saving} onClick={() => graded ? setConfirmAction('move') : void saveBatch('move')}
                  className="w-full rounded-lg bg-teal-700 py-2 font-semibold text-white disabled:opacity-40">
                  {graded ? '保存并同步批注' : '保存移动'}
                </button>
                <div className="flex gap-2">
                  <button type="button" disabled={saving} onClick={() => moved ? setOffset(origin) : switchTool('select')}
                    className="flex-1 rounded-lg border border-slate-200 py-2">{moved ? '撤销移动' : '退出多选'}</button>
                  <button type="button" disabled={graded || !chosen.length || saving || moved} onClick={() => setConfirmAction('delete')}
                    className="flex-1 rounded-lg border border-red-200 py-2 text-red-600 disabled:opacity-40">删除所选</button>
                </div>
              </div>
            </div>
          ) : !draft ? (
            <div className="flex flex-1 items-center justify-center p-6 text-center text-xs text-slate-400">
              {tool === 'draw_new'
                ? '请在中间试卷上拖出新增题目的答题框，画好后即可在这里填写参考答案与评分规则。'
                : '在左侧或画布中选中一道题以编辑参考答案与评分规则'}
            </div>
          ) : (
            <fieldset disabled={saving} className="flex min-h-0 min-w-0 flex-1 flex-col overflow-y-auto px-3 pt-3 space-y-3.5 xl:px-4">
              <div className="flex items-center justify-between">
                <span className="font-mono text-xs text-slate-400">ID: {draft.id}</span>
                <button
                  type="button"
                  disabled={graded || dirtyDraft || saving}
                  title={graded ? '已有批改记录，不能删除题目' : '删除此题'}
                  onClick={() => setConfirmAction('delete')}
                  className="inline-flex items-center gap-1 rounded-md px-2 py-1 text-xs text-red-600 hover:bg-red-50 disabled:opacity-40"
                >
                  <Trash2 className="h-3.5 w-3.5" />
                  删除
                </button>
              </div>

              {(draft.context_note || draft.review_note) && (
                <div className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-900">
                  {draft.context_note && <div>资料提示：{draft.context_note}</div>}
                  {draft.review_note && <div className="mt-1">模型提醒：{draft.review_note}</div>}
                </div>
              )}

              <div className="grid grid-cols-2 gap-2.5">
                <div>
                  <label className="mb-1 block text-xs font-medium text-slate-600">题目编号</label>
                  <input
                    type="text"
                    value={draft.label}
                    onChange={(e) => setDraft({ ...draft, label: e.target.value })}
                    className="w-full rounded-lg border border-slate-200 px-2.5 py-1.5 text-sm outline-none focus:border-teal-500"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-xs font-medium text-slate-600">所在页码</label>
                  <input
                    type="number"
                    min={1}
                    max={Math.max(1, data?.blank_count ?? 1)}
                    value={draft.page || 1}
                    onChange={(e) => setDraft({ ...draft, page: Number(e.target.value) || 1 })}
                    className="w-full rounded-lg border border-slate-200 px-2.5 py-1.5 text-sm outline-none focus:border-teal-500"
                  />
                </div>
              </div>

              <div className="grid grid-cols-2 gap-2.5">
                <div>
                  <label className="mb-1 block text-xs font-medium text-slate-600">题型</label>
                  <input
                    type="text"
                    value={draft.type ?? ''}
                    onChange={(e) => setDraft({ ...draft, type: e.target.value })}
                    placeholder="选择/判断/填空"
                    className="w-full rounded-lg border border-slate-200 px-2.5 py-1.5 text-sm outline-none focus:border-teal-500"
                  />
                </div>
                <div>
                  <label className="mb-1 block text-xs font-medium text-slate-600">所属大题</label>
                  <input
                    type="text"
                    value={draft.group ?? ''}
                    onChange={(e) => setDraft({ ...draft, group: e.target.value })}
                    className="w-full rounded-lg border border-slate-200 px-2.5 py-1.5 text-sm outline-none focus:border-teal-500"
                  />
                </div>
              </div>

              <div>
                <label className="mb-1 block text-xs font-medium text-slate-600">题干 / 上下文</label>
                <textarea
                  rows={2}
                  value={draft.prompt ?? ''}
                  onChange={(e) => setDraft({ ...draft, prompt: e.target.value })}
                  className="w-full rounded-lg border border-slate-200 px-2.5 py-1.5 text-xs outline-none focus:border-teal-500"
                />
              </div>

              <div>
                <label className="mb-1 block text-xs font-medium text-slate-600">参考答案</label>
                <textarea
                  rows={3}
                  value={draft.answer ?? ''}
                  onChange={(e) => setDraft({ ...draft, answer: e.target.value })}
                  placeholder="可填写多种合理答案"
                  className="w-full rounded-lg border border-slate-200 px-2.5 py-1.5 text-sm outline-none focus:border-teal-500"
                />
              </div>

              <div>
                <label className="mb-1 block text-xs font-medium text-slate-600">评分规则</label>
                <textarea
                  rows={3}
                  value={draft.rubric ?? ''}
                  onChange={(e) => setDraft({ ...draft, rubric: e.target.value })}
                  placeholder="例如：拼写完全正确得满分，大小写不敏感"
                  className="w-full rounded-lg border border-slate-200 px-2.5 py-1.5 text-xs outline-none focus:border-teal-500"
                />
              </div>

              <label className="flex cursor-pointer items-center gap-2 text-xs text-slate-700">
                <input
                  type="checkbox"
                  checked={Boolean(draft.needs_context)}
                  onChange={(e) => setDraft({ ...draft, needs_context: e.target.checked })}
                  className="accent-[#0D9488]"
                />
                仍缺少必要资料（勾选时不可确认）
              </label>

              <div className="sticky bottom-0 mt-auto flex shrink-0 flex-col gap-2 border-t border-slate-100 bg-white py-2">
                <button
                  type="button"
                  disabled={saving}
                  onClick={() => void handleSaveQuestion(true)}
                  className="w-full rounded-lg bg-[#0D9488] py-2 text-sm font-medium text-white hover:bg-[#0F766E] disabled:opacity-50"
                >
                  保存并确认此题
                </button>
                {data?.regrade_batches?.filter(b=>b.question_ids.includes(draft.id)).map(b=>
                  <button key={b.id} type="button" disabled={saving||dirtyDraft||!selected?.confirmed||draft.answer!==selected.answer||draft.rubric!==selected.rubric}
                    className="rounded-lg bg-amber-100 p-2 text-sm text-amber-900 disabled:opacity-50" onClick={()=>void regradeOne(b,draft)}>
                    {selected?.confirmed?'仅重批本题':'确认后可重批'} · {b.name}
                  </button> )}
                <button
                  type="button"
                  disabled={saving}
                  onClick={() => void handleSaveQuestion(false)}
                  className="w-full rounded-lg border border-slate-200 bg-white py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
                >
                  仅保存草稿
                </button>
              </div>
            </fieldset>
          )}
        </div>
      </div>

      <Modal
        open={quickOpen}
        title="快速粘贴 / 批量填答案"
        subtitle="免联网。支持「1-5 ECABD」「1.A  2.B  6.town」或逐题填写，留空评分说明时自动生成。"
        widthClass="max-w-4xl"
        onClose={() => { if (!quickBusy) setQuickOpen(false); }}
        footer={
          <>
            <button
              type="button"
              disabled={quickBusy}
              onClick={() => setQuickOpen(false)}
              className="rounded-lg border border-slate-200 bg-white px-4 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
            >
              取消
            </button>
            <button
              type="button"
              disabled={quickBusy || quickRows.length === 0}
              onClick={() => void handleQuickSave()}
              className="rounded-lg bg-[#0D9488] px-4 py-2 text-xs font-medium text-white hover:bg-[#0F766E] disabled:opacity-50"
            >
              保存并确认已填答案
            </button>
          </>
        }
      >
        <div className="space-y-3">
          <div className="flex gap-2">
            <textarea
              rows={3}
              value={quickPasted}
              onChange={(e) => setQuickPasted(e.target.value)}
              placeholder="粘贴微信/文档答案，例如：1-5 ECABD  6. town  7. parks  13-15 BAB  16. 言之有理即可"
              className="min-w-0 flex-1 rounded-lg border border-slate-200 px-3 py-2 text-xs outline-none focus:border-teal-500"
            />
            <button
              type="button"
              disabled={quickBusy}
              onClick={() => void handleQuickParse()}
              className="shrink-0 self-start rounded-lg bg-[#0E232B] px-3 py-2 text-xs font-medium text-white hover:bg-[#163F45] disabled:opacity-50"
            >
              智能解析填入 ↓
            </button>
          </div>
          {(quickError || quickStatus) && (
            <p className={`text-xs ${quickError ? 'text-red-700' : 'text-teal-800'}`}>{quickError || quickStatus}</p>
          )}
          <label className="flex cursor-pointer items-center gap-2 text-xs text-slate-700">
            <input
              type="checkbox"
              checked={quickOverwrite}
              onChange={(e) => setQuickOverwrite(e.target.checked)}
              className="accent-[#0D9488]"
            />
            覆盖已有参考答案（默认不覆盖已填或已确认的答案）
          </label>
          <div className="max-h-[46vh] overflow-auto rounded-lg border border-slate-200">
            <table className="w-full text-left text-xs">
              <thead className="sticky top-0 bg-slate-50 text-slate-600">
                <tr>
                  <th className="w-24 px-2 py-2 font-medium">题号</th>
                  <th className="w-32 px-2 py-2 font-medium">题型</th>
                  <th className="w-44 px-2 py-2 font-medium">参考答案</th>
                  <th className="px-2 py-2 font-medium">评分说明（留空自动生成）</th>
                </tr>
              </thead>
              <tbody>
                {quickRows.map((row, idx) => {
                  const orig = data?.items.find((q) => q.id === row.id);
                  const wouldOverwrite = Boolean(orig?.answer?.trim()) && orig?.answer?.trim() !== row.answer?.trim();
                  return (
                    <tr key={row.id} className="border-t border-slate-100 align-top">
                      <td className="px-2 py-1.5">
                        <input
                          type="text"
                          value={row.label}
                          onChange={(e) => setQuickRows((prev) => prev.map((r, i) => i === idx ? { ...r, label: e.target.value } : r))}
                          className="w-full rounded border border-slate-200 px-1.5 py-1 outline-none focus:border-teal-500"
                        />
                      </td>
                      <td className="px-2 py-1.5">
                        <input
                          type="text"
                          value={row.type ?? ''}
                          onChange={(e) => setQuickRows((prev) => prev.map((r, i) => i === idx ? { ...r, type: e.target.value } : r))}
                          className="w-full rounded border border-slate-200 px-1.5 py-1 outline-none focus:border-teal-500"
                        />
                      </td>
                      <td className="px-2 py-1.5">
                        <input
                          type="text"
                          value={row.answer ?? ''}
                          onChange={(e) => setQuickRows((prev) => prev.map((r, i) => i === idx ? { ...r, answer: e.target.value } : r))}
                          className={`w-full rounded border px-1.5 py-1 outline-none focus:border-teal-500 ${
                            wouldOverwrite && !quickOverwrite ? 'border-amber-300 bg-amber-50' : 'border-slate-200'
                          }`}
                        />
                        {wouldOverwrite && !quickOverwrite && <span className="text-[10px] text-amber-700">已有答案，保存时跳过</span>}
                      </td>
                      <td className="px-2 py-1.5">
                        <input
                          type="text"
                          value={row.rubric ?? ''}
                          onChange={(e) => setQuickRows((prev) => prev.map((r, i) => i === idx ? { ...r, rubric: e.target.value } : r))}
                          className="w-full rounded border border-slate-200 px-1.5 py-1 outline-none focus:border-teal-500"
                        />
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
      </Modal>

      <Modal
        open={draftsOpen}
        title="模型答案草稿"
        subtitle="按识别模型保留的历史答案草稿，仅限查看，不会覆盖当前工作答案。"
        widthClass="max-w-3xl"
        onClose={() => setDraftsOpen(false)}
      >
        {draftsBusy ? (
          <p className="text-xs text-slate-500">正在读取草稿…</p>
        ) : drafts.length === 0 ? (
          <p className="text-xs text-slate-500">暂无模型答案草稿。</p>
        ) : (
          <div className="space-y-2">
            {drafts.map((item, idx) => {
              const qs = Array.isArray((item.data as { questions?: unknown[] }).questions)
                ? (item.data as { questions: unknown[] }).questions.length
                : 0;
              return (
                <details key={idx} className="rounded-lg border border-slate-200">
                  <summary className="cursor-pointer px-3 py-2 text-xs font-medium text-slate-700">
                    第 {drafts.length - idx} 次 · {item.model || '未知模型'} · {qs} 题
                  </summary>
                  <pre className="max-h-80 overflow-auto border-t border-slate-100 bg-slate-50 px-3 py-2 text-[11px] leading-5 text-slate-700">
                    {JSON.stringify(item.data, null, 2)}
                  </pre>
                </details>
              );
            })}
          </div>
        )}
      </Modal>
    </div>
  );
}
