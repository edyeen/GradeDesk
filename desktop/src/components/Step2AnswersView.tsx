import { useCallback, useEffect, useMemo, useRef, useState, type MouseEvent } from 'react';
import {
  AlertTriangle,
  ArrowRight,
  CheckCheck,
  CheckCircle2,
  Crosshair,
  MousePointer2,
  Plus,
  RotateCcw,
  ShieldCheck,
  SquareDashedMousePointer,
  Trash2,
  ZoomIn,
  ZoomOut,
} from 'lucide-react';
import { api, mediaUrl, subscribeTask } from '../api';
import type { BackendConfig, NormBox, QuestionItem, QuestionsState, WorkspaceState } from '../types';

interface Step2AnswersViewProps {
  backend: BackendConfig;
  state: WorkspaceState;
  onStateChange: (next: WorkspaceState) => void;
  onNotify: (msg: string) => void;
  onGoStep: (stepIndex: number) => void;
}

type ToolMode = 'select' | 'draw_write' | 'draw_number';

export function Step2AnswersView({
  backend,
  state,
  onStateChange,
  onNotify,
  onGoStep,
}: Step2AnswersViewProps) {
  const [data, setData] = useState<QuestionsState | null>(null);
  const [selectedId, setSelectedId] = useState<string>('');
  const [page, setPage] = useState(1);
  const [filter, setFilter] = useState<'all' | 'pending' | 'context'>('all');
  const [search, setSearch] = useState('');
  const [tool, setTool] = useState<ToolMode>('select');
  const [syncOnly, setSyncOnly] = useState(false);
  useEffect(() => setSyncOnly(false), [state.project.id, state.project.revision]);
  const [zoom, setZoom] = useState(1);
  const [imgVersion, setImgVersion] = useState(() => Date.now());
  const mediaVer = `${state.project.id}:${state.project.revision}:${imgVersion}`;

  const [draft, setDraft] = useState<QuestionItem | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Drawing state on image overlay
  const stageRef = useRef<HTMLDivElement | null>(null);
  const [drawStart, setDrawStart] = useState<{ x: number; y: number } | null>(null);
  const [drawCur, setDrawCur] = useState<{ x: number; y: number } | null>(null);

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
      const nextNum = data.items.length + 1;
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

  function normPoint(e: MouseEvent<HTMLDivElement>): { x: number; y: number } | null {
    const rect = stageRef.current?.getBoundingClientRect();
    if (!rect || rect.width <= 0 || rect.height <= 0) return null;
    return {
      x: Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width)),
      y: Math.max(0, Math.min(1, (e.clientY - rect.top) / rect.height)),
    };
  }

  function onStageMouseDown(e: MouseEvent<HTMLDivElement>) {
    if (e.button !== 0 || tool === 'select' || !selected) return;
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
    setError(null);
    try {
      const sync = field === 'write_box' && syncOnly && state.project.counts.runs > 0;
      const res = await api.updateQuestion(selected.id, { page, [field]: box, sync_marks_only: sync });
      setData(res.questions);
      onStateChange(res.state);
      onNotify(sync ? `已同步「${selected.label || selected.id}」的批注位置，原判分保留，请重新导出 PDF` : `已更新「${selected.label || selected.id}」的${field === 'write_box' ? '书写框' : '题号框'}`);
    } catch (e) {
      setError((e as Error).message);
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
            onClick={() => void handleAddQuestion()}
            className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
          >
            <Plus className="h-3.5 w-3.5" />
            新增题目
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
                const active = q.id === selectedId;
                return (
                  <button
                    key={q.id}
                    type="button"
                    onClick={() => setSelectedId(q.id)}
                    className={`flex w-full flex-col rounded-xl border px-3 py-2 text-left transition ${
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

            {!!selected?.omr_boxes?.length && (
              <span className="text-xs text-teal-800">重画绿框时请框住整组选项，蓝色小框将同步调整。</span>
            )}
            {state.project.counts.runs > 0 && (
              <label className="flex cursor-pointer items-center gap-1 text-xs text-teal-800" title="已逐卷手动调整的批注保持原位。改动答案或需要重新识别时请取消勾选。">
                <input type="checkbox" checked={syncOnly} onChange={(e) => setSyncOnly(e.target.checked)} />
                重画书写框时只同步各批批注，保留判分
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
                    if (drawStart) void onStageMouseUp();
                  }}
                  style={{ width: `${Math.round(680 * zoom)}px` }}
                  className={`relative select-none overflow-hidden rounded-lg bg-white shadow-lg ${
                    tool !== 'select' ? 'cursor-crosshair' : 'cursor-default'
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
                      const isSel = q.id === selectedId;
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
                              className={tool === 'select' ? 'pointer-events-auto cursor-pointer' : ''}
                              onClick={() => setSelectedId(q.id)}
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
                              onClick={() => setSelectedId(q.id)}
                            />
                          )}
                        </g>
                      );
                    })}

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

                  {/* Floating Labels for Selected Box */}
                  {pageQuestions.map((q) => {
                    const box = q.write_box || q.number_bbox;
                    if (!box) return null;
                    const isSel = q.id === selectedId;
                    return (
                      <button
                        key={`tag-${q.id}`}
                        type="button"
                        onClick={() => setSelectedId(q.id)}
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
              在左侧或画布中选中一道题以编辑参考答案与评分规则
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
    </div>
  );
}
