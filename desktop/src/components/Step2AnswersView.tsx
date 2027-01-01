import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type MouseEvent, type PointerEvent } from 'react';
import {
  AlertTriangle,
  ArrowRight,
  CheckCheck,
  Crosshair,
  MousePointer2,
  Move,
  Plus,
  RotateCcw,
  ShieldCheck,
  SquareDashedMousePointer,
  Trash2,
  Undo2,
  ZoomIn,
  ZoomOut,
} from 'lucide-react';
import { api, mediaUrl, subscribeTask } from '../api';
import { afterConfirmation, answerStatus, dotPosition, labelTop, visibleQuestions, type QuestionFilter } from '../answerReview';
import { numberConfirmation, numberReason, pendingNumbers, questionTitle, quickNumber } from '../cardNumbers';
import { boundedOffset, enclosedIds, marquee, origin, pagePoint, toggleId, translated, type Point } from '../questionSelection';
import { Modal } from './Modal';
import { PaperScoreEditor } from './PaperScoreEditor';
import { totalPoints } from '../paperScore';
import { changeZoom, scrollCorrection, sheetAnchor, sheetSize, visibleBoxCenter } from '../reviewZoom';
import { BoxHandles, QuestionBoxes } from './QuestionBoxes';
import { adjustedBox, previewSingle, togetherOnDrag, withDraftChanges, type BoxDrag, type Focus } from '../questionBoxEdit';
import type { BackendConfig, NormBox, QuestionItem, QuestionsState, WorkspaceState } from '../types';

interface Step2AnswersViewProps {
  backend: BackendConfig;
  state: WorkspaceState;
  onStateChange: (next: WorkspaceState) => void;
  onNotify: (msg: string) => void;
  onGoStep: (stepIndex: number) => void;
}

type ToolMode = 'select' | 'batch' | 'draw_write' | 'draw_number';
type BatchAction = 'move' | 'delete' | 'undo';

export function Step2AnswersView({
  backend,
  state,
  onStateChange,
  onNotify,
  onGoStep,
}: Step2AnswersViewProps) {
  const [data, setData] = useState<QuestionsState | null>(null);
  const [selectedId, setSelectedId] = useState<string>('');
  const [boxFocus, setBoxFocus] = useState<Focus>('both');
  const boxDrag = useRef<BoxDrag | null>(null);
  const [boxPreview, setBoxPreview] = useState<QuestionItem | null>(null);
  const carriedDraft = useRef<QuestionItem | null>(null);
  const [page, setPage] = useState(1);
  const [filter, setFilter] = useState<QuestionFilter>('all');
  const [reviewedNumbers, setReviewedNumbers] = useState(false);
  const [search, setSearch] = useState('');
  const [tool, setTool] = useState<ToolMode>('select');
  const batchMode = tool === 'batch';
  const [picked, setPicked] = useState<string[]>([]);
  const [offset, setOffset] = useState(origin);
  const [area, setArea] = useState<NormBox | null>(null);
  const [undo, setUndo] = useState<{ id: string; token: string; label: string } | null>(null);
  const [confirmAction, setConfirmAction] = useState<'move' | 'delete' | null>(null);
  const gesture = useRef<{ pointer: number; start: Point; offset: Point; id?: string; dragged: boolean } | null>(null);
  const moved = offset.x !== 0 || offset.y !== 0;
  const graded = state.project.counts.runs > 0;
  const [paperWidth, paperHeight] = state.project.paper;
  const [syncOnly, setSyncOnly] = useState(graded);
  useEffect(() => setSyncOnly(graded), [state.project.id, graded]);
  const [zoom, setZoom] = useState(1);
  const zoomAnchor = useRef<ReturnType<typeof sheetAnchor>>(null);
  const [imgVersion, setImgVersion] = useState(() => Date.now());
  const [scoring, setScoring] = useState(false);
  useEffect(() => setScoring(false), [state.project.id]);
  // 修改答案和拖框不会改动底图。外部修订仍会由 load 刷新图片。
  const mediaVer = `${state.project.id}:${imgVersion}`;

  const [draft, setDraft] = useState<QuestionItem | null>(null);
  const numberInput = useRef<HTMLInputElement>(null);
  const focusNumber = useRef('');
  const [saving, setSaving] = useState(false);
  const savingQuestion = useRef(false);
  const loadSequence = useRef(0);
  const savedRevision = useRef<number | null>(null);
  const [advancing, setAdvancing] = useState(false);
  const followId = useRef('');
  const activeRow = useRef<HTMLButtonElement>(null);
  const pageTab = useRef<HTMLButtonElement>(null);
  const editor = useRef<HTMLFieldSetElement>(null);
  const canvas = useRef<HTMLDivElement>(null);
  const image = useRef<HTMLImageElement>(null);
  const [error, setError] = useState<string | null>(null);

  // Drawing state on image overlay
  const stageRef = useRef<HTMLDivElement | null>(null);
  const [drawStart, setDrawStart] = useState<{ x: number; y: number } | null>(null);
  const [drawCur, setDrawCur] = useState<{ x: number; y: number } | null>(null);

  useLayoutEffect(() => {
    setData(null); setSelectedId(''); setDraft(null); setPage(1); setError(null);
    setZoom(1); zoomAnchor.current = null; setDrawStart(null); setDrawCur(null);
    setSaving(false); setAdvancing(false); followId.current = ''; savedRevision.current = null;
    boxDrag.current = null; setBoxPreview(null); setBoxFocus('both'); carriedDraft.current = null;
    setPicked([]); setOffset(origin); setArea(null); setUndo(null);
    setReviewedNumbers(false);
    setFilter('all'); setSearch('');
    setConfirmAction(null); setTool('select'); gesture.current = null;
  }, [state.project.id]);

  const load = useCallback(async (keepId?: string) => {
    const sequence = ++loadSequence.current;
    try {
      const res = await api.getQuestions();
      if (sequence !== loadSequence.current) return;
      setData(res);
      setImgVersion(Date.now());
      setSelectedId((prev) => {
        const wanted = keepId ?? prev;
        if (wanted && res.items.some((q) => q.id === wanted)) return wanted;
        return pendingNumbers(res.items)[0]?.id ?? res.items[0]?.id ?? '';
      });
    } catch (e) {
      if (sequence === loadSequence.current) setError((e as Error).message);
    }
  }, []);

  useLayoutEffect(() => {
    // 保存响应已经包含该修订的完整题单。再次拉取会覆盖下一题刚开始输入的草稿。
    if (savingQuestion.current) {
      savingQuestion.current = false;
      setBoxPreview(null);
      setSaving(false);
    }
    if (savedRevision.current !== state.project.revision) void load();
    savedRevision.current = null;
    return () => { loadSequence.current++; };
  }, [load, state.project.id, state.project.revision]);

  useEffect(() => {
    if (!advancing) return;
    const timer = window.setTimeout(() => setAdvancing(false), 350);
    return () => window.clearTimeout(timer);
  }, [advancing]);

  const selected = useMemo(
    () => data?.items.find((q) => q.id === selectedId) ?? null,
    [data, selectedId],
  );
  const dirtyDraft = !!draft && !!selected && draft.id === selected.id && JSON.stringify(draft) !== JSON.stringify(selected);
  const numberCount = useMemo(() => pendingNumbers(data?.items ?? []).length, [data]);
  const needsNumbers = numberCount > 0;
  const canReturnForAnswers = reviewedNumbers || data?.items.some(q => !!q.card_number_source);
  const editing = saving || dirtyDraft || moved || !!boxPreview || !!drawStart || !!area || !!confirmAction;
  const numberRequest = numberConfirmation(data, editing);

  useEffect(() => {
    if (!needsNumbers && filter === 'numbers') setFilter('all');
  }, [needsNumbers, filter]);

  useLayoutEffect(() => {
    if (selected) {
      setDraft(carriedDraft.current?.id === selected.id ? carriedDraft.current : { ...selected });
      carriedDraft.current = null;
      if (!batchMode) setPage(selected.page || 1);
    } else {
      setDraft(null);
    }
  }, [selected]);

  const filteredItems = useMemo(() => visibleQuestions(data?.items ?? [], filter, search), [data, filter, search]);

  const quick = !graded && !batchMode && !data?.layout_approved ? quickNumber(filteredItems, selected, draft) : null;
  useEffect(() => {
    if (!saving && focusNumber.current && draft?.id === focusNumber.current) {
      focusNumber.current = '';
      numberInput.current?.focus();
      numberInput.current?.select();
    }
  }, [saving, draft?.id]);

  const pageQuestions = useMemo(
    () => (data?.items ?? []).filter((q) => (q.page || 1) === page),
    [data, page],
  );
  const chosen = pageQuestions.filter(q => picked.includes(q.id));
  const shown = pageQuestions.map(q => batchMode && moved && picked.includes(q.id) ? translated(q, offset)
    : boxPreview?.id === q.id ? boxPreview : q);
  const focused = shown.find(q => q.id === selectedId);
  const targets = batchMode ? chosen : selected ? [selected] : [];
  const canUndo = undo && undo.token === data?.layout_token && !moved && !dirtyDraft && !saving;

  const zoomBy = useCallback((delta: number | null, pointer?: WheelEvent) => {
    if (boxDrag.current || gesture.current || drawStart) return;
    const sheet = stageRef.current?.getBoundingClientRect();
    const view = canvas.current?.getBoundingClientRect();
    const box = !batchMode && selected?.page === page
      ? selected.write_box ?? selected.number_bbox ?? selected.bbox : undefined;
    zoomAnchor.current = sheet && view
      ? sheetAnchor(sheet, view, pointer ?? visibleBoxCenter(sheet, view, box)) : null;
    setZoom(z => delta === null ? 1 : changeZoom(z, delta));
  }, [batchMode, drawStart, selected, page]);

  useLayoutEffect(() => {
    const anchor = zoomAnchor.current;
    zoomAnchor.current = null;
    if (anchor && stageRef.current && canvas.current) {
      canvas.current.scrollBy(scrollCorrection(anchor, stageRef.current.getBoundingClientRect()));
    }
  }, [zoom]);

  useEffect(() => {
    const view = canvas.current;
    if (!view) return;
    function wheel(e: WheelEvent) {
      if (!e.ctrlKey && !e.metaKey) return;
      e.preventDefault();
      if (e.deltaY) zoomBy(e.deltaY < 0 ? .12 : -.12, e);
    }
    view.addEventListener('wheel', wheel, { passive: false });
    return () => view.removeEventListener('wheel', wheel);
  }, [zoomBy]);

  function revealAnswer() {
    if (!followId.current || !selected || followId.current !== selected.id ||
        draft?.id !== selected.id || page !== selected.page) return;
    const view = canvas.current;
    const img = image.current;
    if (!view || !img?.complete || !img.naturalWidth) return;
    followId.current = '';
    const box = selected.write_box ?? selected.number_bbox ?? selected.bbox;
    const rect = img.getBoundingClientRect();
    const viewport = view.getBoundingClientRect();
    const x = box ? (box[0] + box[2]) / 2 : .5;
    const y = box ? (box[1] + box[3]) / 2 : 0;
    view.scrollLeft += rect.left - viewport.left + x * rect.width - view.clientWidth / 2;
    view.scrollTop += rect.top - viewport.top + y * rect.height - view.clientHeight / 2;
  }

  useLayoutEffect(() => {
    if (selectedId !== followId.current || batchMode) followId.current = '';
    if (!selectedId || batchMode || draft?.id !== selectedId) return;
    activeRow.current?.scrollIntoView({ block: 'nearest' });
    if (editor.current) editor.current.scrollTop = 0;
    if (followId.current) pageTab.current?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
    revealAnswer();
  }, [selectedId, draft?.id, page, batchMode]);

  function filterList(nextFilter: QuestionFilter, keyword: string) {
    setFilter(nextFilter);
    setSearch(keyword);
    if (editing || batchMode || !data) return;
    const list = visibleQuestions(data.items, nextFilter, keyword);
    if (!list.length) {
      setSelectedId('');
    } else if (!list.some(q => q.id === selectedId)) {
      followId.current = list[0].id;
      choose(list[0]);
    }
  }

  function choose(q: QuestionItem) {
    if (saving || moved) return;
    if (batchMode) {
      if (q.page === page) setPicked(ids => toggleId(ids, q.id));
    } else if (!dirtyDraft || selectedId === q.id) {
      setBoxFocus('both');
      setTool('select');
      setSelectedId(q.id);
      setPage(q.page);
    }
  }

  function switchTool(next: ToolMode) {
    if (saving || dirtyDraft || moved) return;
    if (batchMode && next !== 'batch' && selected?.page !== page) {
      setSelectedId(chosen[0]?.id ?? pageQuestions[0]?.id ?? '');
    }
    setPicked([]); setArea(null); gesture.current = null;
    setBoxFocus('both');
    setTool(next); setError(null);
  }

  function beginBox(e: PointerEvent<HTMLDivElement>) {
    if (!data || saving || !e.isPrimary || e.button !== 0) return;
    const node = e.target as Element;
    const id = node.closest('[data-question]')?.getAttribute('data-question');
    const field = node.getAttribute('data-field');
    if (!id) { setBoxFocus(null); return; }
    if (field !== 'write_box' && field !== 'number_bbox') return;
    if (dirtyDraft && (id !== selectedId || draft?.page !== page)) {
      setError('请先保存当前题目的草稿再切换。'); return;
    }
    const source = pageQuestions.find(q => q.id === id);
    const start = normPoint(e);
    if (!source?.[field] || !start) return;
    const resize = node.hasAttribute('data-resize');
    e.preventDefault();
    e.currentTarget.setPointerCapture(e.pointerId);
    boxDrag.current = { source, field, pointer:e.pointerId, start, resize, token:data.layout_token,
      together:togetherOnDrag(source, selectedId, boxFocus, resize) };
    setError(null);
    setSelectedId(id);
    setBoxFocus(field);
  }

  function trackBox(e: PointerEvent<HTMLDivElement>, finish: boolean) {
    const drag = boxDrag.current;
    if (!drag || drag.pointer !== e.pointerId) return;
    if (finish) boxDrag.current = null;
    const pt = normPoint(e);
    if (!pt || drag.token !== data?.layout_token || drag.source.page !== page || saving) {
      boxDrag.current = null; setBoxPreview(null); return;
    }
    const delta = { x:pt.x-drag.start.x, y:pt.y-drag.start.y };
    const rect = e.currentTarget.getBoundingClientRect();
    if (Math.hypot(delta.x*rect.width,delta.y*rect.height) < 3) {
      setBoxPreview(null); setBoxFocus(drag.field); return;
    }
    const {source,field,together} = drag;
    const bounded = together ? boundedOffset([source],delta) : delta;
    const box = adjustedBox(source,field,bounded,drag.resize);
    if (box.every((v,i) => Math.abs(v-source[field]![i]) < 1e-8)) { setBoxPreview(null); return; }
    setBoxFocus(together ? 'both' : field);
    setBoxPreview(together ? translated(source,bounded) : previewSingle(source,field,box));
    if (finish) void saveBox(drag, box, bounded);
  }

  async function saveBox(drag: BoxDrag, box: NormBox, delta: Point) {
    const sequence = ++loadSequence.current;
    savingQuestion.current = true;
    setSaving(true);
    const body = {layout_token:drag.token, page, ids:[drag.source.id], sync_marks_only:graded};
    try {
      const res = await api.editQuestionBatch(drag.together
        ? {...body,action:'move',dx:delta.x,dy:delta.y}
        : {...body,action:'adjust',field:drag.field,box});
      if (sequence !== loadSequence.current || res.state.project.id !== state.project.id) return;
      if (res.state.project.revision !== state.project.revision) savedRevision.current = res.state.project.revision;
      const saved = res.questions.items.find(q => q.id === drag.source.id);
      if (dirtyDraft && draft && saved) carriedDraft.current = withDraftChanges(saved,drag.source,draft);
      setData(res.questions);
      setUndo(res.undo_id ? {id:res.undo_id,token:res.questions.layout_token,label:'调整题框'} : null);
      onStateChange(res.state);
      onNotify('题框已保存' + (graded ? '，判分和手动批注已保留，请重新导出' : '') + (dirtyDraft ? '，文字草稿未保存' : ''));
    } catch (err) {
      if (sequence === loadSequence.current) setError((err as Error).message);
    } finally {
      if (sequence === loadSequence.current) {
        savingQuestion.current = false;
        setBoxPreview(null); setSaving(false);
      }
    }
  }

  function beginSelection(e: PointerEvent<HTMLDivElement>) {
    if (tool === 'select') { beginBox(e); return; }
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
    if (tool === 'select') { trackBox(e,finish); return; }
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
    if (boxDrag.current) { boxDrag.current = null; setBoxPreview(null); }
    if (gesture.current) setOffset(gesture.current.offset);
    gesture.current = null;
    setArea(null);
  }

  async function saveBatch(action: BatchAction) {
    if (!data || saving || savingQuestion.current || dirtyDraft || (action === 'undo' && !canUndo)) return;
    const sequence = ++loadSequence.current;
    savingQuestion.current = true;
    setConfirmAction(null); setSaving(true); setError(null);
    try {
      const common = { layout_token: data.layout_token, ids: targets.map(q => q.id), page: targets[0]?.page };
      const res = await api.editQuestionBatch(action === 'undo'
        ? { layout_token: data.layout_token, action, undo_id: undo!.id }
        : action === 'delete' ? { ...common, action, confirm_delete: true }
        : { ...common, action, dx: offset.x, dy: offset.y, sync_marks_only: graded });
      if (sequence !== loadSequence.current || res.state.project.id !== state.project.id) return;
      if (res.state.project.revision !== state.project.revision) savedRevision.current = res.state.project.revision;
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
      if (sequence === loadSequence.current) setError((e as Error).message);
    } finally {
      if (sequence === loadSequence.current) {
        savingQuestion.current = false;
        setSaving(false);
      }
    }
  }

  async function regradeOne(batch: NonNullable<QuestionsState['regrade_batches']>[number], q: QuestionItem) {
    if(!window.confirm(`只重批「${batch.name}」中答案已改的「${questionTitle(q)}」？保留教师手动判分。模型调用可能计费。`))return;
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
    if (!draft || draft.id !== selected?.id || saving || savingQuestion.current || advancing ||
        boxDrag.current || drawStart || (confirmNow && needsNumbers)) return;
    const sequence = ++loadSequence.current;
    savingQuestion.current = true;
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
      if (sequence !== loadSequence.current || res.state.project.id !== state.project.id) return;
      if (res.state.project.revision !== state.project.revision) savedRevision.current = res.state.project.revision;
      setData(res.questions);
      onStateChange(res.state);
      if (confirmNow) {
        if (!res.questions.items.find(q => q.id === draft.id)?.confirmed) {
          setError('本题尚未确认，请核对答案与评分规则。');
          return;
        }
        const next = afterConfirmation(filteredItems, draft.id, res.questions.items, filter, search);
        if (next !== undefined) {
          followId.current = next?.id ?? '';
          setSelectedId(followId.current);
          if (next) setPage(next.page);
          setTool('select');
          setBoxFocus('both');
          setAdvancing(true);
        }
      }
      onNotify(confirmNow ? `已确认题目「${questionTitle(draft)}」` : '已保存题目修改');
      return res.questions;
    } catch (e) {
      if (sequence === loadSequence.current) setError((e as Error).message);
    } finally {
      if (sequence === loadSequence.current) {
        savingQuestion.current = false;
        setSaving(false);
      }
    }
  }

  async function saveNumberAndAdvance() {
    if (!quick || saving || gesture.current || drawStart || confirmAction) return;
    const updated = quick.changed ? await handleSaveQuestion(false) : data;
    const next = updated?.items.find(q => q.id === quick.next && q.card_number_pending && !q.confirmed);
    if (next) {
      focusNumber.current = next.id;
      followId.current = next.id;
      setSelectedId(next.id);
      setBoxFocus('both');
      setPage(next.page);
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
      if (newest) { setSelectedId(newest.id); setBoxFocus('both'); }
      onNotify('已新增题目，可在右侧编辑并在画布框选答题区');
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setSaving(false);
    }
  }

  async function handleConfirmNumbers() {
    if (!data || !numberRequest || gesture.current) return;
    if (!window.confirm(`确认整卡 ${data.items.length} 题的分组和题号？含筛选外的题目。\n请排除填涂示例，检查漏题、错号和同组重号。不同组可同号。\n仅确认题号，答案和题框另行确认。`)) return;
    setSaving(true);
    setError(null);
    try {
      const res = await api.confirmCardNumbers(numberRequest);
      setData(res.questions);
      onStateChange(res.state);
      setUndo(null);
      if (!pendingNumbers(res.questions.items).length) {
        setReviewedNumbers(true);
        setSearch('');
        setFilter('all');
        onNotify('题号已核对，可继续匹配。');
      }
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setSaving(false);
    }
  }

  async function handleBulkConfirm() {
    if (needsNumbers) return;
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
    if (needsNumbers) return;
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

  function normPoint(e: MouseEvent<HTMLDivElement>): { x: number; y: number } | null {
    const rect = stageRef.current?.getBoundingClientRect();
    if (!rect || rect.width <= 0 || rect.height <= 0) return null;
    return pagePoint(e.clientX, e.clientY, rect);
  }

  function onStageMouseDown(e: MouseEvent<HTMLDivElement>) {
    if (saving || dirtyDraft || batchMode || e.button !== 0 || tool === 'select' || !selected || selected.page !== page) return;
    e.preventDefault();
    const pt = normPoint(e);
    if (!pt) return;
    setDrawStart(pt);
    setDrawCur(pt);
  }

  function onStageMouseMove(e: MouseEvent<HTMLDivElement>) {
    if (!drawStart) return;
    const pt = normPoint(e);
    if (pt) setDrawCur(pt);
  }

  async function onStageMouseUp() {
    if (!drawStart || !drawCur || !selected) {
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
    const field = tool === 'draw_number' ? 'number_bbox' : 'write_box';
    const sync = field === 'write_box' && syncOnly && graded;
    if (field === 'write_box' && graded && !sync &&
        !window.confirm('所有批次中此题的旧判分将失效，需重批后再打印。若只想移动批注，请取消并勾选「只同步各批批注」。确定重画？')) return;
    setSaving(true);
    setError(null);
    try {
      const res = await api.updateQuestion(selected.id, { page, [field]: box, sync_marks_only: sync });
      setData(res.questions);
      onStateChange(res.state);
      onNotify(sync ? `已同步「${questionTitle(selected)}」的批注位置，原判分保留，请重新导出 PDF` : `已更新「${questionTitle(selected)}」的${field === 'write_box' ? '书写框' : '题号框'}`);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setSaving(false);
    }
  }

  const previewBox: NormBox | null =
    drawStart && drawCur
      ? [
          Math.min(drawStart.x, drawCur.x),
          Math.min(drawStart.y, drawCur.y),
          Math.max(drawStart.x, drawCur.x),
          Math.max(drawStart.y, drawCur.y),
        ]
      : null;

  const totalCount = data?.items.length ?? 0;
  const totalScore = totalPoints((data?.items ?? []).map(q => ({ points: q.paper_points ?? 1 })));
  const confirmedCount = data?.confirmed_count ?? 0;

  return (
    <div className="flex h-full flex-col overflow-hidden">
      {/* Top Toolbar */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-200 bg-white px-3 py-2 xl:gap-3 xl:px-5 xl:py-3">
        <div className="flex flex-wrap items-center gap-2 xl:gap-3">
          <h1 className="text-base font-bold text-slate-900">2 · 核对答案与题框</h1>
          <span className="inline-flex items-center gap-1 rounded-full bg-slate-100 px-2 py-0.5 text-xs font-medium text-slate-700"
            title={`共 ${totalCount} 题，圆点表示答案确认状态`}>
            答案
            <span className="h-2 w-2 rounded-full bg-emerald-600" />已确认 {confirmedCount}
            <span className="h-2 w-2 rounded-full bg-orange-500" />未确认 {totalCount - confirmedCount}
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

        <div className="flex flex-wrap items-center gap-1 xl:gap-2">
          <button type="button" disabled={saving || dirtyDraft || moved || !totalCount} onClick={()=>setScoring(true)}
            className="rounded-lg border border-teal-300 bg-teal-50 px-3 py-1.5 text-xs font-medium text-teal-800 disabled:opacity-50"
            title={dirtyDraft ? '请先保存题目修改' : '按大题或小题赋分，设置卷面成绩'}>
            题目分值 · {totalScore} 分
          </button>
          <button
            type="button"
            disabled={saving || dirtyDraft || batchMode || !data?.blank_count}
            onClick={() => void handleAddQuestion()}
            className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
          >
            <Plus className="h-3.5 w-3.5" />
            新增题目
          </button>
          <button
            type="button"
            disabled={needsNumbers || saving || dirtyDraft || moved || totalCount === 0}
            onClick={() => void handleBulkConfirm()}
            className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
          >
            <CheckCheck className="h-3.5 w-3.5 text-teal-600" />
            批量确认答案
          </button>
          <button
            type="button"
            disabled={needsNumbers || saving || dirtyDraft || moved || totalCount === 0}
            onClick={() => void handleApproveLayout()}
            className="inline-flex items-center gap-1 rounded-lg bg-[#0D9488] px-3 py-1.5 text-xs font-medium text-white hover:bg-[#0F766E] disabled:opacity-50"
          >
            <ShieldCheck className="h-3.5 w-3.5" />
            确认全部题框
          </button>
          <button
            type="button"
            onClick={() => onGoStep(2)}
            disabled={needsNumbers || saving || dirtyDraft || moved}
            className="inline-flex items-center gap-1 rounded-lg bg-[#0E232B] px-3 py-1.5 text-xs font-medium text-white hover:bg-[#163F45]"
          >
            第 3 步批改
            <ArrowRight className="h-3.5 w-3.5" />
          </button>
        </div>
      </div>

      {(needsNumbers || canReturnForAnswers) && (
        <div className="flex flex-wrap items-center gap-2 border-b border-slate-200 bg-white px-4 py-1.5 text-xs">
          <span className="mr-auto">已填答案 {data?.items.filter(q => q.answer?.trim()).length} / {totalCount}
            {needsNumbers && <strong className="ml-3 text-amber-800">待核号 {numberCount} 题 · 不同组可同号</strong>}
          </span>
          {needsNumbers && <button type="button" disabled={!numberRequest} onClick={() => void handleConfirmNumbers()}
            className="rounded-lg bg-amber-800 px-3 py-1.5 font-semibold text-white disabled:opacity-40">
            确认已逐项核对题号
          </button>}
          <button type="button" disabled={editing} onClick={() => onGoStep(0)}
            className="rounded-lg bg-teal-700 px-3 py-1.5 font-medium text-white disabled:opacity-40">
            回第 1 步匹配答案
          </button>
        </div>
      )}
      {error && (
        <div className="border-b border-red-200 bg-red-50 px-5 py-2 text-xs text-red-700">{error}</div>
      )}
      {dirtyDraft && <div className="border-b border-amber-200 bg-amber-50 px-5 py-2 text-xs text-amber-900">
        请先保存草稿。
        <button type="button" className="ml-3 underline" disabled={saving} onClick={() => setDraft(selected)}>放弃本次修改</button>
      </div>}
      {scoring && <PaperScoreEditor onClose={()=>setScoring(false)} preview={mediaUrl(backend, 'blank', 0, mediaVer)}
        onSaved={()=>{
          setScoring(false);
          void load();
          void api.projectState().then(onStateChange).catch(e=>setError(e.message));
          onNotify('分值已同步到本作业，原判分保留。');
        }}/>}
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
          第 {q.page} 面 · {questionTitle(q)}
        </li>)}</ul>
      </Modal>

      {/* 3-Column Workbench */}
      <div className="flex min-h-0 flex-1 overflow-hidden">
        {/* Left: Question List */}
        <div className="flex w-36 shrink-0 flex-col border-r border-slate-200 bg-white lg:w-40 xl:w-48 2xl:w-64">
          <div className="space-y-2 border-b border-slate-100 p-2 lg:p-3">
            <input
              type="text"
              value={search}
              disabled={saving}
              onChange={(e) => filterList(filter, e.target.value)}
              placeholder="搜索题组、题号或答案"
              className="w-full rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-1.5 text-xs outline-none focus:border-teal-500 focus:bg-white"
            />
            <div className={needsNumbers ? 'grid grid-cols-2 gap-1' : 'flex gap-1'}>
              {[
                ['all', '全部'],
                ['pending', '未确认'],
                ['context', '缺资料'],
                ...(needsNumbers ? [['numbers', '待核号']] : []),
              ].map(([key, label]) => (
                <button
                  key={key}
                  type="button"
                  disabled={saving}
                  onClick={() => filterList(key as QuestionFilter, search)}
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
                {totalCount === 0 ? '暂无题目，请先在第 1 步识别或点击「新增题目」'
                  : filter === 'pending' && confirmedCount === totalCount ? '答案已全部确认' : '无匹配题目'}
              </div>
            ) : (
              filteredItems.map((q) => {
                const active = batchMode ? picked.includes(q.id) : q.id === selectedId;
                const status = answerStatus(q);
                return (
                  <button
                    key={q.id}
                    ref={active && !batchMode ? activeRow : null}
                    title={status.label}
                    type="button"
                    onClick={() => {
                      if (!batchMode && !dirtyDraft) {
                        followId.current = q.id;
                        if (selectedId === q.id) revealAnswer();
                      }
                      choose(q);
                    }}
                    disabled={saving || moved || (dirtyDraft && selectedId !== q.id) || (batchMode && q.page !== page)}
                    aria-pressed={active}
                    className={`flex w-full flex-col rounded-lg border px-2 py-1.5 text-left transition disabled:opacity-60 ${
                      active
                        ? 'border-teal-500 bg-teal-50/70 shadow-2xs'
                        : 'border-transparent hover:bg-slate-50'
                    }`}
                  >
                    <div className="flex w-full items-center justify-between gap-1">
                      <span className="break-all text-xs font-semibold text-slate-900">
                        {questionTitle(q)}
                      </span>
                      <div className="flex shrink-0 items-center gap-1">
                        {(data?.blank_count ?? 0) > 1 && <span className="text-[10px] text-slate-400">P{q.page || 1}</span>}
                        {status.warning && (
                          <AlertTriangle aria-hidden className={`h-3.5 w-3.5 ${q.needs_context ? 'text-red-500' : 'text-amber-600'}`} />
                        )}
                        <span role="img" aria-label={status.label} className={`h-2 w-2 rounded-full ${status.color}`} />
                      </div>
                    </div>
                    <div className="w-full truncate text-[11px] leading-4 text-slate-500">
                      {q.card_number_pending && <span className="mr-1 font-medium text-amber-800" title={numberReason(q)}>待核号</span>}
                      {q.paper_points !== undefined && q.paper_points !== 1 && <span className="mr-1 text-teal-800">{q.paper_points} 分 ·</span>}
                      {q.answer || (!q.card_number_pending && '未填答案')}
                    </div>
                  </button>
                );
              })
            )}
          </div>
        </div>

        {/* Center: Interactive Canvas */}
        <div className="flex min-h-0 min-w-0 flex-1 flex-col bg-[#DCE3E8]/70">
          {/* Canvas Sub-toolbar */}
          <div className="flex max-h-[40%] shrink-0 flex-wrap items-center justify-between gap-1 overflow-y-auto border-b border-slate-200 bg-slate-50 px-2 py-2 text-xs xl:gap-2 xl:px-4">
            <div className="flex min-w-0 flex-1 items-center gap-1.5 overflow-x-auto whitespace-nowrap">
              {Array.from({ length: Math.max(1, data?.blank_count ?? 0) }).map((_, i) => (
                <button
                  key={i}
                  ref={page === i + 1 ? pageTab : null}
                  aria-current={page === i + 1 ? 'page' : undefined}
                  type="button"
                  disabled={saving || moved || dirtyDraft}
                  onClick={() => {
                    if (i + 1 === page) return;
                    setPicked([]); setPage(i + 1); setBoxFocus('both');
                    if (!batchMode) setSelectedId(data?.items.find(q => q.page === i + 1)?.id ?? '');
                  }}
                  className={`shrink-0 rounded-md px-1.5 py-1 font-medium transition lg:px-2.5 ${
                    page === i + 1 ? 'bg-[#0E232B] text-white' : 'bg-white text-slate-600 hover:bg-slate-100'
                  }`}
                >
                  第 {i + 1} 面
                </button>
              ))}
            </div>

            <div className="order-2 flex w-full flex-wrap items-center gap-1">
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

            <button type="button" disabled={!canUndo} onClick={() => void saveBatch('undo')}
              title={canUndo ? `撤销${undo.label}` : '撤销上一次题框调整'}
              className="inline-flex shrink-0 items-center gap-1 rounded-md bg-white px-1.5 py-1 text-teal-800 ring-1 ring-inset ring-teal-300 disabled:text-slate-400 disabled:ring-slate-200">
              <Undo2 className="h-3.5 w-3.5" /><span className="max-lg:sr-only">撤销</span>
              {canUndo && <span className="sr-only">{undo.label}</span>}
            </button>
            {tool === 'select' && <span className="order-last text-xs text-teal-800 max-lg:hidden">
              列表选双框，单击选一框。拖框移动，拖右下角缩放。{graded && '拖动保留判分和手调批注。'}
            </span>}
            {!batchMode && tool !== 'select' && !!selected?.omr_boxes?.length && (
              <span className="order-last text-xs text-teal-800">重画绿框时请框住整组选项，蓝色小框将同步调整。</span>
            )}
            {tool === 'draw_write' && graded && (
              <label className="order-last flex cursor-pointer items-center gap-1 text-xs text-teal-800" title="已逐卷手动调整的批注保持原位。改动答案或需要重新识别时请取消勾选。">
                <input type="checkbox" checked={syncOnly} onChange={(e) => setSyncOnly(e.target.checked)} />
                重画书写框时只同步各批批注，保留判分
              </label>
            )}
            <div className="order-1 flex shrink-0 items-center gap-1">
              <button
                type="button"
                onClick={() => zoomBy(-.15)}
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
                onClick={() => zoomBy(.15)}
                className="rounded-md bg-white p-1 text-slate-600 hover:bg-slate-100"
                title="放大"
              >
                <ZoomIn className="h-3.5 w-3.5" />
              </button>
              <button
                type="button"
                onClick={() => zoomBy(null)}
                className="rounded-md bg-white p-1 text-slate-600 hover:bg-slate-100"
                title="适应窗口宽度"
              >
                <RotateCcw className="h-3.5 w-3.5" />
              </button>
            </div>
          </div>

          <div ref={canvas} className="min-h-0 flex-1 overflow-auto p-2 xl:p-4">
            {!data || data.blank_count === 0 ? (
              <div className="flex h-full items-center justify-center text-sm text-slate-500">
                请先在第 1 步导入试题并识别答案
              </div>
            ) : (
              <div className="w-full">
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
                    if (drawStart) void onStageMouseUp();
                  }}
                  style={{ ...sheetSize(zoom), touchAction: batchMode || tool === 'select' ? 'none' : 'auto' }}
                  className={`relative mx-auto select-none overflow-hidden rounded-lg bg-white shadow-lg ${
                    tool !== 'select' ? 'cursor-crosshair' : 'cursor-default'
                  }`}
                >
                  <img
                    ref={image}
                    onLoad={revealAnswer}
                    key={`${page}-${mediaVer}`}
                    src={mediaUrl(backend, 'blank', page - 1, mediaVer)}
                    width={paperWidth}
                    height={paperHeight}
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
                    {shown.map(q => <QuestionBoxes key={q.id} item={q}
                      focus={batchMode ? (picked.includes(q.id) ? 'both' : null) : q.id === selectedId ? boxFocus : null}
                      interactive={tool === 'select'} batch={batchMode} />)}

                    {area && <rect x={area[0] * 1000} y={area[1] * 1000} width={(area[2] - area[0]) * 1000}
                      height={(area[3] - area[1]) * 1000} fill="#0D948820" stroke="#0F766E" strokeWidth={2}
                      strokeDasharray="6 4" vectorEffect="non-scaling-stroke" />}
                    {previewBox && (
                      <rect
                        x={previewBox[0] * 1000}
                        y={previewBox[1] * 1000}
                        width={(previewBox[2] - previewBox[0]) * 1000}
                        height={(previewBox[3] - previewBox[1]) * 1000}
                        fill={tool === 'draw_number' ? 'rgba(217, 119, 6, 0.25)' : 'rgba(13, 148, 136, 0.25)'}
                        stroke={tool === 'draw_number' ? '#D97706' : '#0D9488'}
                        strokeDasharray="6 4"
                        strokeWidth={2.5}
                        vectorEffect="non-scaling-stroke"
                      />
                    )}
                  </svg>

                  {shown.map(q => q.write_box && (
                    <span key={`dot-${q.id}`} aria-hidden="true"
                      className={`pointer-events-none absolute z-[25] h-2 w-2 -translate-x-1/2 -translate-y-1/2 rounded-full ring-[1.5px] ring-white ${answerStatus(q).color}`}
                      style={dotPosition(q.write_box)} />
                  ))}
                  {tool === 'select' && focused && <BoxHandles item={focused} focus={boxFocus}/>}
                  {/* Floating Labels for Selected Box */}
                  {shown.map((q) => {
                    const box = q.write_box || q.number_bbox;
                    if (!box) return null;
                    const isSel = batchMode ? picked.includes(q.id) : q.id === selectedId;
                    const title = `${questionTitle(q)} · ${answerStatus(q).label}`;
                    return (
                      <button
                        key={`tag-${q.id}`}
                        title={title}
                        aria-label={title}
                        type="button"
                        data-question={q.id}
                        onClick={e => { if (!batchMode || e.detail === 0) choose(q); }}
                        style={{
                          left: `${box[0] * 100}%`,
                          top: labelTop(q), transform: 'translateY(-100%)',
                        }}
                        className={`absolute rounded px-1.5 py-0.5 text-[10px] font-semibold leading-none shadow-2xs transition ${
                          isSel
                            ? 'z-20 bg-[#0D9488] text-white'
                            : 'z-10 bg-slate-800/75 text-white hover:bg-[#0D9488]'
                        } ${batchMode && isSel ? 'cursor-move' : tool !== 'select' && !batchMode ? 'pointer-events-none' : ''}`}
                      >
                        {q.label || '待编号'}
                      </button>
                    );
                  })}
                </div>
              </div>
            )}
          </div>
        </div>

        {/* Right: Question Editor */}
        <div className="flex w-52 shrink-0 flex-col border-l border-slate-200 bg-white lg:w-60 xl:w-72 2xl:w-80">
          {batchMode ? (
            <div className="flex min-h-0 flex-1 flex-col overflow-y-auto text-xs text-slate-700">
              <div className="space-y-4 p-4">
                <div className="flex items-center justify-between">
                  <h2 className="text-sm font-bold text-slate-900">第 {page} 面 · 已选 {chosen.length} 题</h2>
                  <button type="button" disabled={saving || moved} onClick={() => setPicked([])}
                    className="text-teal-700 disabled:opacity-40">清空选区</button>
                </div>
                <p className="leading-5">从空白处拖框，覆盖书写框或题号框中心即可选中。点题框或左侧列表可增减选择。拖动已选题框可整体移动。</p>
                <div className="flex flex-wrap gap-1">
                  {chosen.map(q => <button key={q.id} disabled={saving || moved} onClick={() => choose(q)}
                    className="rounded bg-teal-50 px-2 py-1 text-teal-800">{questionTitle(q)}{!moved && ' ×'}</button>)}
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
                <p className="leading-5">书写框、题号框和涂卡选项一起移动。{moved ? '当前为预览，保存后生效。' : '保存后可在本页撤销上一次操作。'}</p>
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
              在左侧或画布中选中一道题以编辑参考答案与评分规则
            </div>
          ) : (
            <fieldset ref={editor} disabled={saving} className="flex min-h-0 min-w-0 flex-1 flex-col overflow-y-auto px-3 pt-3 space-y-3.5 xl:px-4">
              <div className="flex items-center justify-between">
                <span className="break-all text-sm font-semibold text-slate-800">{questionTitle(draft)}</span>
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

              {draft.card_number_pending && (
                <p className="break-words text-xs leading-5 text-amber-900">
                  <strong>待核号 · </strong>{numberReason(draft)}
                </p>
              )}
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
                    ref={numberInput}
                    type="text"
                    value={draft.label}
                    onKeyDown={e => {
                      if (!quick || e.key !== 'Enter' || e.nativeEvent.isComposing || e.repeat) return;
                      e.preventDefault();
                      void saveNumberAndAdvance();
                    }}
                    onChange={(e) => setDraft({ ...draft, label: e.target.value })}
                    className="w-full rounded-lg border border-slate-200 px-2.5 py-1.5 text-sm outline-none focus:border-teal-500"
                  />
                  {quick && <button type="button" onClick={() => void saveNumberAndAdvance()}
                    className="mt-1 text-left text-xs font-medium text-teal-800 underline">
                    {quick.changed ? quick.next ? '保存草稿并下一题' : '保存题号草稿' : '下一待核题'} ↵
                  </button>}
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
                  <label className="mb-1 block text-xs font-medium text-slate-600">大题 · 任务</label>
                  <input
                    type="text"
                    value={draft.group ?? ''}
                    placeholder="如 二·任务一"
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
                  disabled={saving || advancing || needsNumbers}
                  onClick={e => { if (e.detail <= 1) void handleSaveQuestion(true); }}
                  className="w-full rounded-lg bg-[#0D9488] py-2 text-sm font-medium text-white hover:bg-[#0F766E] disabled:opacity-50"
                >
                  保存并确认此题
                </button>
                {data?.regrade_batches?.filter(b=>b.question_ids.includes(draft.id)).map(b=>
                  <button key={b.id} type="button" disabled={saving||advancing||dirtyDraft||!selected?.confirmed||draft.answer!==selected.answer||draft.rubric!==selected.rubric}
                    className="rounded-lg bg-amber-100 p-2 text-sm text-amber-900 disabled:opacity-50" onClick={()=>void regradeOne(b,draft)}>
                    {selected?.confirmed?'仅重批本题':'确认后可重批'} · {b.name}
                  </button> )}
                <button
                  type="button"
                  disabled={saving || advancing}
                  onClick={() => void handleSaveQuestion(false)}
                  className={needsNumbers ? 'w-full rounded-lg bg-teal-700 py-2 text-xs font-medium text-white disabled:opacity-50'
                    : 'w-full rounded-lg border border-slate-200 bg-white py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50'}
                >
                  仅保存草稿
                </button>
              </div>
            </fieldset>
          )}
        </div>
      </div>
    </div>
  );
}
