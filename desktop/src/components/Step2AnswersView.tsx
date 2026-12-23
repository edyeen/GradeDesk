import { useCallback, useEffect, useMemo, useRef, useState, type MouseEvent } from 'react';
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
  Plus,
  RotateCcw,
  ShieldCheck,
  Sparkles,
  SquareDashedMousePointer,
  Trash2,
  ZoomIn,
  ZoomOut,
} from 'lucide-react';
import { api, mediaUrl, subscribeTask } from '../api';
import type {
  BackendConfig,
  NormBox,
  QuestionDraft,
  QuestionItem,
  QuestionsState,
  QuickAnswerRow,
  WorkspaceState,
} from '../types';
import { Modal } from './Modal';

interface Step2AnswersViewProps {
  backend: BackendConfig;
  state: WorkspaceState;
  onStateChange: (next: WorkspaceState) => void;
  onNotify: (msg: string) => void;
  onGoStep: (stepIndex: number) => void;
  onTrialFirst: () => void;
  onTaskProgress?: (msg: string | null) => void;
}

type ToolMode = 'select' | 'draw_write' | 'draw_number' | 'draw_new';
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
  const [syncOnly, setSyncOnly] = useState(true);
  useEffect(() => setSyncOnly(true), [state.project.id, state.project.revision]);
  const [zoom, setZoom] = useState(1);
  const [imgVersion, setImgVersion] = useState(() => Date.now());
  const mediaVer = `${state.project.id}:${state.project.revision}:${imgVersion}`;

  const [draft, setDraft] = useState<QuestionItem | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [moreOpen, setMoreOpen] = useState(false);
  const moreRef = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    if (!moreOpen) return;
    const onDown = (e: globalThis.MouseEvent) => {
      if (moreRef.current && !moreRef.current.contains(e.target as Node)) setMoreOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setMoreOpen(false);
    };
    document.addEventListener('mousedown', onDown);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('mousedown', onDown);
      document.removeEventListener('keydown', onKey);
    };
  }, [moreOpen]);
  const [supplementBusy, setSupplementBusy] = useState(false);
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
  const [recognizeBusy, setRecognizeBusy] = useState(false);

  useEffect(() => {
    if (tool !== 'draw_new') return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setTool('select');
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [tool]);

  // Drawing state on image overlay
  const stageRef = useRef<HTMLDivElement | null>(null);
  const [drawStart, setDrawStart] = useState<{ x: number; y: number } | null>(null);
  const [drawCur, setDrawCur] = useState<{ x: number; y: number } | null>(null);
  const [moveDrag, setMoveDrag] = useState<{
    start: { x: number; y: number };
    targets: MoveTarget[];
  } | null>(null);
  const [moveCur, setMoveCur] = useState<{ x: number; y: number } | null>(null);
  const [hoverMove, setHoverMove] = useState<BoxField | null>(null);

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
      setSelectedIds((prev) => {
        const valid = new Set(res.items.map((q) => q.id));
        return prev.filter((id) => valid.has(id));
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
  const activeIds = selectedIds;
  useEffect(() => {
    if (selectedId && !selectedIds.includes(selectedId)) {
      setSelectedIds((prev) => [...prev, selectedId]);
    }
  }, [selectedId, selectedIds]);

  useEffect(() => {
    if (selected) {
      setDraft({ ...selected });
      setPage(selected.page || 1);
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

  async function regradeOne(batch: NonNullable<QuestionsState['regrade_batches']>[number], q: QuestionItem) {
    if(!window.confirm(`只重批「${batch.name}」中答案已改的「${q.label}」？保留教师手动判分。模型调用可能计费。`))return;
    setSaving(true);setError(null);
    try {
      const started=await api.startGradeBatch(batch.id,{mode:batch.mode,question_id:q.id,preserve_teacher:true});
      const done=await subscribeTask<{failures?:string[],stop_detail?:string}>(started.id,s=>onTaskProgress?.(s.message || '正在重批本题'));
      await load();
      onStateChange(await api.projectState());
      const problem=done.error||done.result?.stop_detail||done.result?.failures?.join('；');
      if(problem || done.status!=='done')setError(problem||'重批未完成，请查看剩余数量');
      else onNotify('本题已重批，请核对疑点');
    }catch(e){setError((e as Error).message);}finally{onTaskProgress?.(null);setSaving(false);}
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

  function startAddQuestionBox() {
    if (!data || data.blank_count === 0) {
      setError('请先在第 1 步导入试题。');
      return;
    }
    setError(null);
    setTool('draw_new');
  }

  async function handleDeleteSelected() {
    if (!selected) return;
    if (!window.confirm(`确定删除题目「${selected.label || selected.id}」吗？旧批改结果将失效。`)) return;
    setSaving(true);
    setError(null);
    try {
      const res = await api.deleteQuestion(selected.id);
      setData(res.questions);
      onStateChange(res.state);
      setSelectedId(res.questions.items[0]?.id ?? '');
      onNotify('已删除题目');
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

  function applySelection(ids: string[], activeId?: string) {
    const unique = Array.from(new Set(ids));
    setSelectedIds(unique);
    setSelectedId(activeId && unique.includes(activeId) ? activeId : unique[unique.length - 1] ?? '');
    setMoreOpen(false);
  }

  function toggleSelection(id: string, opts: { shift?: boolean; ctrl?: boolean }) {
    const ids = filteredItems.map((i) => i.id);
    const prev = selectedIds.length ? selectedIds : selected ? [selected.id] : [];
    if (opts.shift && selectedId) {
      const a = ids.indexOf(selectedId);
      const b = ids.indexOf(id);
      if (a >= 0 && b >= 0) {
        const range = ids.slice(Math.min(a, b), Math.max(a, b) + 1);
        applySelection([...prev, ...range], id);
        return;
      }
    }
    if (opts.ctrl) {
      applySelection(prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id], id);
      return;
    }
    applySelection([id], id);
  }

  function toggleSelect(q: QuestionItem, e: MouseEvent) {
    toggleSelection(q.id, { shift: e.shiftKey, ctrl: e.ctrlKey || e.metaKey });
  }

  function toggleCheck(id: string) {
    toggleSelection(id, { ctrl: true });
  }

  async function handleTeacherOverride() {
    const ids = selectedIds.length ? selectedIds : selected ? [selected.id] : [];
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
      applySelection([]);
      onNotify(`教师裁定完成，确认 ${res.confirmed} 题${res.skipped ? `，跳过 ${res.skipped} 题（答案或评分规则为空）` : ''}`);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setSaving(false);
    }
  }

  async function handleSupplement() {
    const ids = selectedIds.length ? selectedIds : selected ? [selected.id] : [];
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
    const ids = selectedIds.length ? selectedIds : selected ? [selected.id] : [];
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
    return {
      x: Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width)),
      y: Math.max(0, Math.min(1, (e.clientY - rect.top) / rect.height)),
    };
  }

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
    const page = q.page || 1;
    return (data?.items ?? [])
      .filter((other) => (other.page || 1) === page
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
    const targets: MoveTarget[] = [];
    for (const q of pageQuestions) {
      if (!ids.includes(q.id)) continue;
      const box = q[field];
      if (box && box.length === 4) targets.push({ id: q.id, field, box });
    }
    return targets;
  }

  function hoverFieldAt(pt: { x: number; y: number }): BoxField | null {
    if (tool !== 'select') return null;
    const hit = hitBox(pt);
    if (!hit) return null;
    if (hit.field === 'number_bbox') return 'number_bbox';
    return activeIds.includes(hit.q.id) ? 'write_box' : null;
  }

  function clampMoveDelta(targets: MoveTarget[], dx: number, dy: number) {
    const minDx = Math.max(...targets.map((t) => -t.box[0]));
    const maxDx = Math.min(...targets.map((t) => 1 - t.box[2]));
    const minDy = Math.max(...targets.map((t) => -t.box[1]));
    const maxDy = Math.min(...targets.map((t) => 1 - t.box[3]));
    return {
      dx: Math.max(minDx, Math.min(maxDx, dx)),
      dy: Math.max(minDy, Math.min(maxDy, dy)),
    };
  }

  function onStageMouseDown(e: MouseEvent<HTMLDivElement>) {
    if (e.button !== 0) return;
    const pt = normPoint(e);
    if (!pt) return;
    if (tool === 'select') {
      const hit = hitBox(pt);
      if (!hit) return;
      const group = hit.field === 'number_bbox' ? numberGroupIds(hit.q) : [hit.q.id];
      let nextIds: string[];
      if (e.shiftKey && selectedId) {
        const ids = filteredItems.map((i) => i.id);
        const a = ids.indexOf(selectedId);
        const b = ids.indexOf(hit.q.id);
        const range = a >= 0 && b >= 0 ? ids.slice(Math.min(a, b), Math.max(a, b) + 1) : [hit.q.id];
        nextIds = [...activeIds, ...range, ...group];
      } else if (e.ctrlKey || e.metaKey) {
        if (activeIds.includes(hit.q.id)) {
          const remove = new Set(group);
          applySelection(activeIds.filter((x) => !remove.has(x)), '');
          return;
        }
        nextIds = [...activeIds, ...group];
      } else {
        nextIds = group;
      }
      applySelection(nextIds, hit.q.id);
      if (hit.field === 'number_bbox' && group.length > 1 && nextIds.length === group.length) {
        onNotify(`已同步选中同题号的 ${group.length} 道题`);
      }
      const targets = hit.field === 'number_bbox'
        ? collectTargets(group, 'number_bbox')
        : collectTargets(nextIds, 'write_box');
      if (!targets.length) return;
      e.preventDefault();
      setMoveDrag({ start: pt, targets });
      setMoveCur(pt);
      return;
    }
    if (tool !== 'draw_new' && !selected) return;
    e.preventDefault();
    setDrawStart(pt);
    setDrawCur(pt);
  }

  function onStageMouseMove(e: MouseEvent<HTMLDivElement>) {
    const pt = normPoint(e);
    if (!pt) return;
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

  async function onStageMouseUp() {
    if (moveDrag) {
      const cur = moveCur;
      const { start, targets } = moveDrag;
      setMoveDrag(null);
      setMoveCur(null);
      if (!cur) return;
      const { dx, dy } = clampMoveDelta(targets, cur.x - start.x, cur.y - start.y);
      if (Math.abs(dx) < 0.002 && Math.abs(dy) < 0.002) return;
      const sync = syncOnly && state.project.counts.runs > 0;
      setError(null);
      try {
        let last = null;
        for (const t of targets) {
          const moved: NormBox = [t.box[0] + dx, t.box[1] + dy, t.box[2] + dx, t.box[3] + dy];
          last = await api.updateQuestion(t.id, {
            page,
            [t.field]: moved,
            sync_marks_only: t.field === 'write_box' && sync,
          });
        }
        if (last) {
          setData(last.questions);
          onStateChange(last.state);
        }
        const didSync = sync && targets.some((t) => t.field === 'write_box');
        onNotify(didSync
          ? `已同步 ${targets.length} 道题的批注位置，原判分保留，请重新导出 PDF`
          : `已一起移动 ${targets.length} 道题的${targets[0].field === 'write_box' ? '书写框' : '题号框'}`);
      } catch (e) {
        setError((e as Error).message);
        await load();
      }
      return;
    }
    if (!drawStart || !drawCur) {
      setDrawStart(null);
      setDrawCur(null);
      return;
    }
    const x0 = Math.min(drawStart.x, drawCur.x);
    const y0 = Math.min(drawStart.y, drawCur.y);
    const x1 = Math.max(drawStart.x, drawCur.x);
    const y1 = Math.max(drawStart.y, drawCur.y);
    setDrawStart(null);
    setDrawCur(null);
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
        setTool('select');
        onNotify('已按画框新增题目，请在右侧填写参考答案与评分规则');
      } catch (e) {
        setError((e as Error).message);
      }
      return;
    }
    if (!selected) return;
    setTool('select');
    const field = tool === 'draw_number' ? 'number_bbox' : 'write_box';
    setError(null);
    if (field === 'number_bbox') {
      const group = numberGroupIds(selected);
      try {
        let last = null;
        for (const id of group) {
          last = await api.updateQuestion(id, { page, number_bbox: box });
        }
        if (last) {
          setData(last.questions);
          onStateChange(last.state);
        }
        onNotify(group.length > 1
          ? `已一起重画同题号的 ${group.length} 道题的题号框`
          : `已更新「${selected.label || selected.id}」的题号框`);
      } catch (e) {
        setError((e as Error).message);
      }
      return;
    }
    try {
      const sync = syncOnly && state.project.counts.runs > 0;
      const res = await api.updateQuestion(selected.id, { page, write_box: box, sync_marks_only: sync });
      setData(res.questions);
      onStateChange(res.state);
      onNotify(sync ? `已同步「${selected.label || selected.id}」的批注位置，原判分保留，请重新导出 PDF` : `已更新「${selected.label || selected.id}」的书写框`);
    } catch (e) {
      setError((e as Error).message);
    }
  }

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
            disabled={saving || !data?.blank_count}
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
            disabled={saving || totalCount === 0}
            onClick={() => void openQuickAnswers()}
            className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
          >
            <ClipboardPaste className="h-3.5 w-3.5 text-teal-600" />
            快速粘贴 / 批量填答案
          </button>
          <button
            type="button"
            disabled={saving || totalCount === 0}
            onClick={() => void handleBulkConfirm()}
            className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
          >
            <CheckCheck className="h-3.5 w-3.5 text-teal-600" />
            批量确认答案
          </button>
          <button
            type="button"
            disabled={saving || totalCount === 0}
            onClick={() => void handleApproveLayout()}
            className="inline-flex items-center gap-1 rounded-lg bg-[#0D9488] px-3 py-1.5 text-xs font-medium text-white hover:bg-[#0F766E] disabled:opacity-50"
          >
            <ShieldCheck className="h-3.5 w-3.5" />
            确认全部题框
          </button>
          <button
            type="button"
            disabled={saving || supplementBusy || totalCount === 0}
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
                  disabled={saving || totalCount === 0}
                  onClick={() => { setMoreOpen(false); void handleTeacherOverride(); }}
                  className="block w-full px-3 py-2 text-left text-xs text-slate-700 hover:bg-slate-50 disabled:opacity-50"
                >
                  教师裁定并确认选中题{selectedIds.length ? `（${selectedIds.length}）` : ''}
                </button>
                <button
                  type="button"
                  disabled={supplementBusy || totalCount === 0}
                  onClick={() => { setMoreOpen(false); void handleSupplement(); }}
                  className="block w-full px-3 py-2 text-left text-xs text-slate-700 hover:bg-slate-50 disabled:opacity-50"
                >
                  AI 补全选中缺答{selectedIds.length ? `（${selectedIds.length}）` : ''}
                </button>
                <button
                  type="button"
                  disabled={recognizeBusy || totalCount === 0}
                  onClick={() => { setMoreOpen(false); void handleRecognizeQuestions(); }}
                  className="block w-full px-3 py-2 text-left text-xs text-slate-700 hover:bg-slate-50 disabled:opacity-50"
                >
                  用 AI 重新识别选中题目（全部信息）{selectedIds.length ? `（${selectedIds.length}）` : ''}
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

      {/* 3-Column Workbench */}
      <div className="flex min-h-0 flex-1 overflow-hidden">
        {/* Left: Question List */}
        <div className="flex w-52 shrink-0 flex-col border-r border-slate-200 bg-white xl:w-72">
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
            <div className="flex items-center justify-between text-[11px] text-slate-500">
              <span>已选 {selectedIds.length} 题</span>
              <div className="flex gap-2">
                <button
                  type="button"
                  onClick={() => applySelection(filteredItems.map((q) => q.id), selectedId)}
                  className="text-teal-700 hover:underline"
                >
                  全选
                </button>
                <button
                  type="button"
                  disabled={!selectedIds.length}
                  onClick={() => applySelection([])}
                  className="text-slate-500 hover:underline disabled:opacity-40"
                >
                  清空
                </button>
              </div>
            </div>
          </div>

          <div className="flex-1 space-y-1 overflow-y-auto p-2">
            {filteredItems.length === 0 ? (
              <div className="py-10 text-center text-xs text-slate-400">
                {totalCount === 0 ? '暂无题目，请先在第 1 步识别或点击「新增题目」' : '无匹配题目'}
              </div>
            ) : (
              filteredItems.map((q) => {
                const active = activeIds.includes(q.id);
                const reason = pendingReason(q);
                const blocked = Boolean(q.needs_context) || !q.answer?.trim() || !q.rubric?.trim();
                return (
                  <div
                    key={q.id}
                    role="button"
                    tabIndex={0}
                    onClick={(e) => toggleSelect(q, e)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter' || e.key === ' ') {
                        e.preventDefault();
                        toggleSelect(q, e as unknown as MouseEvent);
                      }
                    }}
                    className={`flex w-full cursor-pointer flex-col rounded-xl border px-2.5 py-2 text-left transition ${
                      active
                        ? 'border-teal-500 bg-teal-50/70 shadow-2xs'
                        : blocked
                          ? 'border-amber-200 bg-amber-50/50 hover:bg-amber-50'
                          : 'border-transparent hover:bg-slate-50'
                    }`}
                  >
                    <div className="flex items-center gap-1.5">
                      <input
                        type="checkbox"
                        checked={selectedIds.includes(q.id)}
                        onClick={(e) => e.stopPropagation()}
                        onChange={() => toggleCheck(q.id)}
                        className="accent-[#0D9488]"
                        aria-label={`选择${q.label || q.id}`}
                      />
                      <span className="min-w-0 flex-1 truncate text-xs font-semibold text-slate-900">
                        {q.label || q.id}
                      </span>
                      <span className="font-mono text-[10px] text-slate-400">P{q.page || 1}</span>
                      {q.confirmed ? (
                        <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-emerald-600" />
                      ) : q.needs_context ? (
                        <AlertTriangle className="h-3.5 w-3.5 shrink-0 text-red-500" />
                      ) : (
                        <span className="h-2 w-2 shrink-0 rounded-full bg-amber-400" />
                      )}
                    </div>
                    <div className="mt-1 flex items-center gap-1.5 truncate text-[11px] text-slate-500">
                      {q.type && <span className="shrink-0 rounded bg-slate-100 px-1 text-[10px] text-slate-600">{q.type}</span>}
                      <span className="truncate">{q.answer || '（未填参考答案）'}</span>
                    </div>
                    {reason && (
                      <div className="mt-1 truncate text-[10px] text-amber-800" title={reason}>
                        待处理：{reason}
                      </div>
                    )}
                    {selectedIds.includes(q.id) && selectedIds.length <= 3 && q.review_note && (
                      <div className="mt-1 text-[10px] text-slate-500" title={q.review_note}>
                        模型提醒：{q.review_note}
                      </div>
                    )}
                  </div>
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
                  onClick={() => setPage(i + 1)}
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
                ['draw_write', '重画书写框（绿）', SquareDashedMousePointer],
                ['draw_number', '重画题号框（橙）', Crosshair],
              ].map(([id, label, Icon]) => {
                const IconComp = Icon as typeof MousePointer2;
                return (
                  <button
                    key={id as string}
                    type="button"
                    onClick={() => setTool(id as ToolMode)}
                    className={`inline-flex items-center gap-1 rounded-md px-2.5 py-1 font-medium transition ${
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

            {tool === 'draw_new' && (
              <span className="inline-flex items-center gap-2 text-xs text-teal-800">
                <Plus className="h-3.5 w-3.5" />
                新增题目：在试卷上拖出这道题的答题框，松开后自动建题并在右侧填写答案与评分规则（不调用 AI）。
                <button
                  type="button"
                  onClick={() => setTool('select')}
                  className="rounded border border-teal-300 bg-white px-1.5 py-0.5 text-[11px] text-teal-800 hover:bg-teal-50"
                >
                  取消画框
                </button>
              </span>
            )}
            {!!selected?.omr_boxes?.length && (
              <span className="text-xs text-teal-800">重画绿框时请框住整组选项，蓝色小框将同步调整。</span>
            )}
            {state.project.counts.runs > 0 && (
              <label className="flex cursor-pointer items-center gap-1 text-xs text-teal-800" title="已逐卷手动调整的批注保持原位。改动答案或需要重新识别时请取消勾选。">
                <input type="checkbox" checked={syncOnly} onChange={(e) => setSyncOnly(e.target.checked)} />
                拖动或重画书写框时只同步各批批注，保留判分
              </label>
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
              <div className="mx-auto flex justify-center">
                <div
                  ref={stageRef}
                  onMouseDown={onStageMouseDown}
                  onMouseMove={onStageMouseMove}
                  onMouseUp={() => void onStageMouseUp()}
                  onMouseLeave={() => {
                    setHoverMove(null);
                    if (drawStart || moveDrag) void onStageMouseUp();
                  }}
                  style={{ width: `${Math.round(680 * zoom)}px` }}
                  className={`relative select-none overflow-hidden rounded-lg bg-white shadow-lg ${
                    tool !== 'select' ? 'cursor-crosshair'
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
                    {pageQuestions.map((q) => {
                      const isSel = activeIds.includes(q.id);
                      return (
                        <g key={q.id}>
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
                              className={tool === 'select' ? 'pointer-events-auto' : ''}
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
                              className={tool === 'select' ? 'pointer-events-auto' : ''}
                            />
                          )}
                        </g>
                      );
                    })}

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
                  {pageQuestions.map((q) => {
                    const box = q.write_box || q.number_bbox;
                    if (!box) return null;
                    const isSel = activeIds.includes(q.id);
                    return (
                      <button
                        key={`tag-${q.id}`}
                        type="button"
                        onClick={(e) => toggleSelect(q, e)}
                        style={{
                          left: `${box[0] * 100}%`,
                          top: `${Math.max(0, box[1] * 100 - 2.4)}%`,
                        }}
                        className={`absolute rounded px-1.5 py-0.5 text-[10px] font-semibold leading-none shadow-2xs transition ${
                          isSel
                            ? 'z-20 bg-[#0D9488] text-white'
                            : 'z-10 bg-slate-800/75 text-white hover:bg-[#0D9488]'
                        } ${tool !== 'select' ? 'pointer-events-none' : ''}`}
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
          {!draft ? (
            <div className="flex flex-1 items-center justify-center p-6 text-center text-xs text-slate-400">
              {tool === 'draw_new'
                ? '请在中间试卷上拖出新增题目的答题框，画好后即可在这里填写参考答案与评分规则。'
                : '在左侧或画布中选中一道题以编辑参考答案与评分规则'}
            </div>
          ) : (
            <div className="flex min-h-0 flex-1 flex-col overflow-y-auto px-3 pt-3 space-y-3.5 xl:px-4">
              <div className="flex items-center justify-between">
                <span className="font-mono text-xs text-slate-400">ID: {draft.id}</span>
                <button
                  type="button"
                  onClick={() => void handleDeleteSelected()}
                  className="inline-flex items-center gap-1 rounded-md px-2 py-1 text-xs text-red-600 hover:bg-red-50"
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
                  <button key={b.id} type="button" disabled={saving||!selected?.confirmed||draft.answer!==selected.answer||draft.rubric!==selected.rubric}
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
            </div>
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
