import { useScanProgress } from '../useScanProgress';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  ArrowDown,
  ArrowRight,
  ArrowUp,
  CheckCircle2,
  Eye,
  EyeOff,
  FilePlus2,
  Loader2,
  Play,
  RotateCw,
  ScanText,
  Sparkles,
  Square,
  Trash2,
  Upload,
  Users,
} from 'lucide-react';
import { scanHint } from '../hanvon';
import { api, mediaUrl, pickOpenFiles, singleScanSources, submissionMediaUrl, subscribeTask, type ScanMode } from '../api';
import { gradeNotification, type GradeResult } from '../gradeNotification';
import { scanGradeBlocker, scanGradeDevice, scanGradeHint, scanGradeOutcome, type ScanGradeResult } from '../scanGrade';
import type { GradeTrial } from '../gradeTrial';
import { GradeTrialNotice } from './GradeTrialNotice';
import { RosterAiModal } from './RosterAiModal';
import { pairingEdits, suggestedPairings } from '../pairingChanges';
import type {
  BackendConfig,
  BatchesState,
  Classroom,
  SystemInfo,
  TaskSnapshot,
  WorkspaceState,
} from '../types';
import { Modal } from './Modal';

interface Step3GradingViewProps {
  activeBatchId: string;
  setActiveBatchId: React.Dispatch<React.SetStateAction<string>>;
  visible: boolean;
  onGrading: (running: boolean) => void;
  backend: BackendConfig;
  info: SystemInfo;
  state: WorkspaceState;
  classes: Classroom[];
  onStateChange: (next: WorkspaceState) => void;
  onNotify: (msg: string) => void;
  onOpenModels: () => void;
  onGoStep: (stepIndex: number) => void;
}

export function Step3GradingView({
  activeBatchId, setActiveBatchId,
  visible,
  onGrading,
  backend,
  info,
  state,
  classes,
  onStateChange,
  onNotify,
  onOpenModels,
  onGoStep,
}: Step3GradingViewProps) {
  const [data, setData] = useState<BatchesState | null>(null);
  const selectedBatchId = activeBatchId, setSelectedBatchId = setActiveBatchId;
  const [selectedSubIdx, setSelectedSubIdx] = useState<number | null>(null);
  const [gradeMode, setGradeMode] = useState<'fast' | 'precise'>('fast');
  const [mathAudit, setMathAudit] = useState(false);
  const checkMath = !!data?.math_work && gradeMode === 'precise' && mathAudit;
  useEffect(() => { setMathAudit(false); }, [state.project.id]);
  // Bind the estimate to the exact post-task workspace. Saves, rescans and model edits replace it.
  const [trial, setTrial] = useState<{ workspace: WorkspaceState; sample: GradeTrial } | null>(null);
  useEffect(() => { setTrial(null); }, [selectedBatchId, gradeMode, visible, checkMath]);

  // Pairing drafts for active batch
  const [assignments, setAssignments] = useState<Record<string, string>>({});
  const [absentIds, setAbsentIds] = useState<string[]>([]);
  const [headerIndex, setHeaderIndex] = useState<number | null>(null);
  const [headerPage, setHeaderPage] = useState(0);
  const [zoom, setZoom] = useState(100);
  const [chosenStudent, setChosenStudent] = useState('');
  const [headerError, setHeaderError] = useState('');
  const [headerLoaded, setHeaderLoaded] = useState(false);
  const [pairingDirty, setPairingDirty] = useState(false);
  const [aiHeadersOpen, setAiHeadersOpen] = useState(false);
  useEffect(() => setAiHeadersOpen(false), [selectedBatchId, visible, state.project.id, state.project.revision]);

  // Modals & Preview
  const [wizardOpen, setWizardOpen] = useState(false);
  const [confirmScanGrade, setConfirmScanGrade] = useState(false);
  const [scanGradePhase, setScanGradePhase] = useState<'running' | 'stopping' | null>(null);
  const [pendingName, setPendingName] = useState('');
  const [pendingClassId, setPendingClassId] = useState('');
  const pendingClass = classes.find(c => c.id === pendingClassId);
  const scanGradeReason = scanGradeBlocker(info, state, data) ||
    (pendingClassId && !pendingClass ? '关联班级不可用，请重新选择班级或选择不关联。' : '');
  const streamDevice = scanGradeDevice(info, state);
  const streamLabel = streamDevice.startsWith('NAPS2') ? '扫描并批改' : '边扫边批';
  useEffect(() => { setConfirmScanGrade(false); }, [visible, state.project.revision, gradeMode, checkMath, scanGradeReason, streamDevice,
    state.devices?.scanner_exe, state.project.paper[0], state.project.paper[1]]);
  const [bookletPages, setBookletPages] = useState('');
  const {scanning, setScanning, scanMessage, stopScan, stopping} = useScanProgress();
  const webScanHint = scanHint(info.platform, state.devices, state.project.paper, info.papers);
  const [expandedRow, setExpandedRow] = useState<number | null>(null);
  const booklet = (data?.blank_count ?? 0) > 2;
  const scanSources = singleScanSources(info.platform, state.devices?.scanner_profile)
    .filter(({ mode }) => !booklet || mode !== 'flatbed');
  const incomplete = data?.pending.duplex && data.pending.rows.some((r) => Boolean(r.front) !== Boolean(r.back));
  const [previewSub, setPreviewSub] = useState<{ index: number; name: string; mapping: number[] } | null>(null);
  const [previewPage, setPreviewPage] = useState(0);
  const [imgVersion, setImgVersion] = useState(() => Date.now());
  const mediaVer = `${state.project.id}:${state.project.revision}:${imgVersion}`;

  const [busy, setBusy] = useState(false);
  const [launching, setLaunching] = useState(false);
  const [task, setTask] = useState<TaskSnapshot | null>(null);
  const stoppingTask = useRef('');
  useEffect(() => { stoppingTask.current = ''; }, [task?.id]);
  const [error, setError] = useState<string | null>(null);
  const mounted = useRef(false);
  const loadVersion = useRef(0);
  const grading = task?.kind === 'grade';
  const locked = busy || launching || Boolean(task);
  const pairingLocked = busy || launching || task?.kind === 'auto_pair';

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      onGrading(false);
    };
  }, [onGrading]);

  const load = useCallback(async () => {
    const version = ++loadVersion.current;
    try {
      const res = await api.getBatches();
      if (!mounted.current || version !== loadVersion.current) return;
      setData(res);
      setSelectedBatchId((prev) => {
        if (prev && res.batches.some((b) => b.id === prev)) return prev;
        return res.batches[res.batches.length - 1]?.id ?? '';
      });
    } catch (e) {
      if (version === loadVersion.current) setError((e as Error).message);
    }
  }, []);

  useEffect(() => {
    if (!visible || busy || wizardOpen) return;
    void load();
    const timer = grading ? window.setInterval(() => void load(), 3000) : undefined;
    return () => {
      window.clearInterval(timer);
      loadVersion.current++;
    };
  }, [load, visible, grading, busy, wizardOpen, state.project.revision]);

  function openWizard() {
    if (locked || pairingDirty || !data) return;
    setError(null);
    setConfirmScanGrade(false);
    setExpandedRow(null);
    setBookletPages(booklet ? '1-' + data.blank_count : '');
    setPendingName(data.pending.name);
    setPendingClassId(data.pending.class_id);
    setWizardOpen(true);
  }

  const activeBatch = useMemo(
    () => data?.batches.find((b) => b.id === selectedBatchId) ?? null,
    [data, selectedBatchId],
  );

  const activeRoom = useMemo(
    () => (activeBatch?.classroom ? classes.find((c) => c.id === activeBatch.classroom?.id) ?? null : null),
    [activeBatch, classes],
  );

  useEffect(() => {
    // 进度刷新或批改完成时不能覆盖老师还没保存的配对。
    if (pairingDirty && activeBatch) return;
    if (!activeBatch) {
      setAssignments({});
      setAbsentIds([]);
      setPairingDirty(false);
      setSelectedSubIdx(null);
      return;
    }
    const map: Record<string, string> = {};
    for (const s of activeBatch.submissions) {
      if (!s.excluded && s.student_id) map[String(s.index)] = s.student_id;
    }
    setAssignments(map);
    setAbsentIds(activeBatch.absent_student_ids);
    setPairingDirty(false);
    setSelectedSubIdx((prev) =>
      prev !== null && activeBatch.submissions.some((s) => s.index === prev)
        ? prev
        : (activeBatch.submissions.find((s) => !s.excluded)?.index ?? null),
    );
  }, [activeBatch, pairingDirty]);

  async function updateDraft(reverse?: boolean, close = false) {
    if (busy) return;
    if (close && (!data?.pending.active || booklet ||
      (pendingName === data.pending.name && pendingClassId === data.pending.class_id))) {
      setWizardOpen(false);
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const res = await api.updatePendingOptions({ reverse, name: pendingName, class_id: pendingClassId });
      setData(res.batches);
      onStateChange(res.state);
      setImgVersion((v) => v + 1);
      if (close) setWizardOpen(false);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function handlePendingImport(side: 'fronts' | 'backs' | 'duplex', isPhotos = false, scan = false, scanMode?: ScanMode) {
    const title = booklet ? '选择按学生连续排列的多页作业' :
      side === 'duplex'
        ? '选择双面交替 PDF（正1、背1、正2、背2…）'
        : isPhotos
          ? '选择学生作业照片（按文件名排序）'
          : side === 'fronts'
            ? '选择学生卷正面 PDF 或图片'
            : '选择学生卷背面 PDF 或图片';
    const exts = side === 'duplex' ? ['pdf'] : isPhotos ? ['jpg', 'jpeg', 'png'] : ['pdf', 'png', 'jpg', 'jpeg'];
    setBusy(true);
    setError(null);
    try {
      const paths = scan ? [] : await pickOpenFiles(title, exts);
      if (!scan && paths.length === 0) return;
      if (booklet && !window.confirm('每份按模板页码 ' + (bookletPages.trim() || '1-' + data?.blank_count) +
        ' 连续分组并建立批次。请确认每位学生的页数与顺序一致，每个 PDF 都包含完整作业。')) return;
      const scanId = setScanning(scan);
      const res = await api.importPendingPages({
        hanvon_batch_driver: false,
        scan, scan_mode: scanMode, side, paths, is_photos: isPhotos, name: pendingName, class_id: pendingClassId,
        booklet_pages: booklet ? bookletPages : undefined,
      }, scanId);
      setData(res.batches);
      onStateChange(res.state);
      setImgVersion((v) => v + 1);
      if (booklet) {
        if (res.batch_id) setSelectedBatchId(res.batch_id);
        setWizardOpen(false);
        onNotify('已导入 ' + res.count + ' 份多页作业，请预览核对页序。');
        return;
      }
      onNotify(`已导入待配对页（正面 ${res.batches.pending.front_count} 张${res.batches.pending.duplex ? ` · 背面 ${res.batches.pending.back_count} 张` : ''}）`);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setScanning(false);
      setBusy(false);
    }
  }

  async function handlePendingEdit(side: 'fronts' | 'backs', row: number, action: 'rotate' | 'remove' | 'move', target_row?: number) {
    setBusy(true);
    setError(null);
    try {
      const res = await api.editPendingItem({ side, row, action, target_row });
      setData(res.batches);
      onStateChange(res.state);
      setImgVersion((v) => v + 1);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  function pendingCell(side: 'fronts' | 'backs', row: number, page: { name: string } | null) {
    const front = side === 'fronts';
    const label = '第 ' + (row + 1) + ' 份' + (front ? '正面' : '背面');
    const expanded = expandedRow === row;
    if (!page) return <td className="px-3 py-2 text-amber-600">待导入</td>;
    return (
      <td className="px-3 py-2 align-top">
        <div className="flex flex-wrap items-center justify-between gap-1">
          <button type="button" title={expanded ? '收起' : '放大查看'} aria-expanded={expanded}
            className={expanded ? 'w-full cursor-zoom-out' : 'flex min-w-0 flex-1 cursor-zoom-in items-center gap-2'}
            onClick={() => setExpandedRow(expanded ? null : row)}>
            <img src={mediaUrl(backend, front ? 'pending_front' : 'pending_back', row, mediaVer, !expanded)}
              alt={label} loading="lazy" className={'rounded border border-slate-200 object-contain ' + (expanded ? 'w-full' : 'h-12 w-9')}/>
            <span className="block truncate text-slate-700">{page.name}</span>
          </button>
          <div className="flex shrink-0 gap-1 text-slate-600">
            {[-1, 1].map((delta) => {
              const action = delta < 0 ? '上移' : '下移';
              const Icon = delta < 0 ? ArrowUp : ArrowDown;
              return <button key={delta} type="button" title={action} aria-label={label + action}
                disabled={busy || row + delta < 0 || row + delta >= (data?.pending.rows.length ?? 0)}
                onClick={() => void handlePendingEdit(side, row, 'move', row + delta)}
                className="rounded p-1 hover:bg-slate-100 disabled:opacity-25">
                <Icon className="h-4 w-4"/>
              </button>;
            })}
            <button type="button" title="旋转 180°" aria-label={label + '旋转 180°'} disabled={busy}
              onClick={() => void handlePendingEdit(side, row, 'rotate')} className="rounded p-1 hover:bg-slate-100">
              <RotateCw className="h-4 w-4"/>
            </button>
            <button type="button" title="移除" aria-label={label + '移除'} disabled={busy}
              onClick={() => void handlePendingEdit(side, row, 'remove')} className="rounded p-1 hover:bg-red-50 hover:text-red-600">
              <Trash2 className="h-4 w-4"/>
            </button>
          </div>
        </div>
      </td>
    );
  }

  async function handleCommitPending() {
    setBusy(true);
    setError(null);
    try {
      const res = await api.commitPendingBatch({ name: pendingName, class_id: pendingClassId });
      setData(res.batches);
      onStateChange(res.state);
      setSelectedBatchId(res.batch_id);
      setWizardOpen(false);
      onNotify(`已导入新批次，共 ${res.count} 份学生作业${res.ratio_warning ? '（部分页比例有差异，批改时将自动对齐）' : ''}`);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function handleSwitchBatchClass(classId: string) {
    if (!activeBatch || locked || pairingDirty) return;
    setBusy(true);
    setError(null);
    try {
      const res = await api.setBatchClass(activeBatch.id, classId);
      setData(res.batches);
      onStateChange(res.state);
      onNotify(classId ? '已更新本批次关联班级' : '已取消本批次班级关联');
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function handleSavePairing(next: Record<string, string>, absent?: string[]) {
    if (!activeBatch || pairingLocked) return;
    setBusy(true);
    setError(null);
    try {
      const res = await api.saveBatchPairing(activeBatch.id, next, absent);
      if (!mounted.current) return;
      setData(res.batches);
      onStateChange(res.state);
      if (absent !== undefined) setPairingDirty(false);
      onNotify('已保存学生名单配对');
      return true;
    } catch (e) {
      setHeaderError((e as Error).message);
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function handleAutoPair() {
    if (!activeBatch || locked || pairingDirty) return;
    setLaunching(true);
    setError(null);
    try {
      const started = await api.startAutoPair(activeBatch.id, { online: false });
      setTask(started);
      setLaunching(false);
      const done = await subscribeTask<{ matched?: number; total?: number }>(started.id, (s) => setTask(s));
      if (!mounted.current) return;
      if (done.status === 'done') {
        await load();
        const nextState = await api.projectState();
        if (!mounted.current) return;
        onStateChange(nextState);
        onNotify(`卷头识别完成：已自动配对 ${done.result?.matched ?? 0} / ${done.result?.total ?? 0} 份`);
      } else if (done.status === 'error') {
        setError(done.error || '卷头识别失败');
      }
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLaunching(false);
      setTask(null);
    }
  }

  async function handleScanGrade() {
    if (!wizardOpen || !confirmScanGrade || locked || pairingDirty || scanGradeReason) return;
    setConfirmScanGrade(false);
    setWizardOpen(false);
    setTrial(null);
    setError(null);
    // Keep old batches read-only until the scanner has committed the new batch.
    setBusy(true);
    setScanGradePhase('running');
    onGrading(true);
    try {
      const started = await api.startScanGrade({
        mode: gradeMode, name: pendingName, class_id: pendingClassId, confirmed: true,
        ...(checkMath ? { math_audit: true } : {}),
      });
      if (!mounted.current) return;
      setTask(started);
      const done = await subscribeTask<ScanGradeResult>(started.id, (s) => setTask(s));
      if (!mounted.current) return;
      const outcome = scanGradeOutcome(done);
      if (outcome.warning) setError(outcome.warning);
      if (outcome.message) onNotify(outcome.message);
      if (outcome.batchId) {
        setSelectedBatchId(outcome.batchId);
        setSelectedSubIdx(null);
        setExpandedRow(null);
        // Unlocking below reloads the batch list, preserving this exact ID.
        const next = await api.projectState();
        if (!mounted.current || next.project.id !== state.project.id) return;
        onStateChange(next);
      }
    } catch (e) {
      if (mounted.current) setError(`${(e as Error).message}\n请先核对扫描状态及批次，勿重复进纸。`);
    } finally {
      if (mounted.current) {
        setTask(null);
        setScanGradePhase(null);
        setBusy(false);
        onGrading(false);
      }
    }
  }

  async function stopTask() {
    if (!task || scanGradePhase === 'stopping' || stoppingTask.current === task.id) return;
    stoppingTask.current = task.id;
    if (scanGradePhase) setScanGradePhase('stopping');
    try {
      await api.cancelTask(task.id);
    } catch (e) {
      if (!mounted.current || stoppingTask.current !== task.id) return;
      setScanGradePhase((phase) => phase === 'stopping' ? 'running' : phase);
      setError(`停止请求未确认，请检查进度。${(e as Error).message}`);
    } finally {
      if (stoppingTask.current === task.id) stoppingTask.current = '';
    }
  }

  async function handleGrade(singleOnly: boolean) {
    if (locked) return;
    setTrial(null);
    if(!data?.layout_approved){onNotify('批改前，请先核对并确认所有题框');onGoStep(1);return}
    if (!activeBatch) return;
    if (!state.model_configured && !data?.local_omr) {
      onOpenModels();
      return;
    }
    if (singleOnly && selectedSubIdx === null) {
      setError('请先在列表中点击选择一份学生作业。');
      return;
    }
    setLaunching(true);
    setError(null);
    try {
      const started = await api.startGradeBatch(activeBatch.id, {
        mode: gradeMode,
        ...(checkMath ? { math_audit: true } : {}),
        submission_index: singleOnly ? selectedSubIdx : null,
      });
      if (!mounted.current) return;
      setTask(started);
      onGrading(true);
      setLaunching(false);
      const done = await subscribeTask<GradeResult>(started.id, (s) => setTask(s));
      if (!mounted.current) return;
      const nextState = await api.projectState();
      if (!mounted.current) return;
      onStateChange(nextState);
      if (done.status === 'done') {
        const sample = done.result?.trial;
        if (singleOnly && sample && sample.project_id === nextState.project.id &&
            sample.revision === nextState.project.revision && sample.batch_id === activeBatch.id &&
            sample.mode === gradeMode && sample.submission_index === selectedSubIdx) {
          setTrial({ workspace: nextState, sample });
        }
        onNotify(gradeNotification(done.result));
        const errNotes = [
          ...(done.result?.stop_detail ? [done.result.stop_detail] : []),
          ...(done.result?.failures ?? []),
        ];
        if (errNotes.length) {
          setError(errNotes.join('；'));
        }
      } else if (done.status === 'error') {
        setError(done.error || '批改任务失败');
      } else if (done.status === 'cancelled') {
        onNotify('已停止批改，已完成的结果已自动保存');
      }
    } catch (e) {
      setError((e as Error).message);
    } finally {
      if (mounted.current) onGrading(false);
      setLaunching(false);
      setTask(null);
    }
  }

  const [rescan, setRescan] = useState<{batch: string; index: number; id: string; side: number; token?: string; images?: string[]} | null>(null);
  const target = rescan && rescan.batch === activeBatch?.id
    ? activeBatch.submissions.find(s=>s.index===rescan.index && s.sheet_id===rescan.id)
    : undefined;
  useEffect(()=>{setRescan(null);},[state.project.id,selectedBatchId]);

  async function stageRescan(mode?: ScanMode) {
    if (!rescan || locked) return;
    setBusy(true);
    setError(null);
    try {
      const paths = mode ? [] : await pickOpenFiles('选择同一名学生的补扫文件', ['pdf','jpg','jpeg','png']);
      if (!mode && !paths.length) return;
      const scanId = setScanning(!!mode);
      setRescan({...rescan, images:undefined, token:undefined});
      const r=await api.previewRescan(rescan.batch,rescan.index,{sheet_id:rescan.id,side:rescan.side,scan_mode:mode,paths},scanId);
      setRescan({...rescan,...r});
    } catch(e) {setError((e as Error).message);}
    finally {setScanning(false);setBusy(false);}
  }

  async function applyRescan() {
    if (!rescan?.token || locked || pairingDirty) return;
    setBusy(true);
    setError(null);
    try {
      const r=await api.confirmRescan(rescan.batch,rescan.index,rescan.token);
      setData(r.batches);
      setSelectedSubIdx(rescan.index);
      setImgVersion(Date.now());
      setRescan(null);
      onStateChange(r.state);
      onNotify('已补扫。请试批选中 1 份。补扫前完整备份：'+r.backup);
    } catch(e) {setError((e as Error).message);}
    finally {setBusy(false);}
  }

  async function handleExclude(subIndex: number, excluded: boolean) {
    if (!activeBatch || locked || pairingDirty) return;
    setBusy(true);
    try {
      const res = await api.excludeSubmission(activeBatch.id, subIndex, excluded);
      setData(res.batches);
      onStateChange(res.state);
      onNotify(excluded ? '已暂时移除该份作业' : '已恢复该份作业');
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  const assignedSet = useMemo(() => new Set(Object.values(assignments).filter(Boolean)), [assignments]);
  const unassignedStudents = useMemo(
    () => (activeRoom?.students ?? []).filter((s) => !assignedSet.has(s.id)),
    [activeRoom, assignedSet],
  );

  const sheets = activeBatch?.submissions.filter(s => !s.excluded) ?? [];
  const suggestions = suggestedPairings(sheets);
  const suggestionCount = Object.keys(suggestions).length;
  const unmatched = sheets.filter(s => !assignments[s.index]);
  const currentSheet = sheets.find(s => s.index === headerIndex);
  const remaining = unmatched.filter(s => s.index !== headerIndex);

  useEffect(() => { setHeaderIndex(null); }, [selectedBatchId, state.project.id]);

  function showHeader(index: number) {
    const sheet = sheets.find(s => s.index === index);
    if (index !== headerIndex || headerPage !== Math.max(0, sheet?.mapping.indexOf(1) ?? 0)) setHeaderLoaded(false);
    setHeaderError('');
    setHeaderIndex(index);
    setHeaderPage(Math.max(0, sheet?.mapping.indexOf(1) ?? 0));
    setZoom(100);
    setChosenStudent(assignments[index] ?? '');
    setSelectedSubIdx(index);
  }

  async function confirmHeader() {
    if (!currentSheet || !chosenStudent) return;
    if (await handleSavePairing({ [currentSheet.index]: chosenStudent })) {
      // 保留名单面板里尚未保存的其他改动。
      setAssignments(prev => ({ ...prev, [currentSheet.index]: chosenStudent }));
      setAbsentIds(prev => prev.filter(id => id !== chosenStudent));
      if (remaining.length) showHeader(remaining[0].index);
      else setHeaderIndex(null);
    }
  }

  if (!visible) return null;
  const pageName = (side: number) => booklet ? `模板第 ${side} 页` : side === 1 ? '正面' : side === 2 ? '背面' : `第 ${side} 面`;

  return (
    <div className="flex h-full flex-col overflow-hidden">
      {aiHeadersOpen && activeBatch && activeRoom && !pairingDirty &&
        <RosterAiModal key={activeBatch.id + ':' + activeRoom.id} batch={activeBatch}
          onClose={() => setAiHeadersOpen(false)}
          onSaved={(res, count) => {
            loadVersion.current++;
            setAiHeadersOpen(false);
            setData(res.batches);
            onStateChange(res.state);
            onNotify(`已采用 ${count} 份卷头建议，请核对后确认身份。`);
          }} />}
      {rescan && target && <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/45 p-3">
        <div role="dialog" aria-label="单张补扫" className="max-h-[95vh] w-full max-w-4xl overflow-auto rounded-xl bg-white p-4 text-sm">
          <h2 className="font-bold">补扫原纸 {target.sheet_no} · {target.student_name || target.name}</h2>
          {webScanHint && <p className="mt-2 rounded-lg bg-teal-50 p-2 text-xs leading-5 text-teal-900">{webScanHint}</p>}
          <p className="my-2 text-slate-600">请确认同一学生和正背顺序。确认后备份整个项目，仅此份需重新批改。原教师改判保存在备份中，请核对后再归档。</p>
          <div className="flex flex-wrap items-center gap-2">
            {target.page_count===2 && <select disabled={busy} className="rounded border p-2" value={rescan.side}
              onChange={e=>setRescan({...rescan,side:Number(e.target.value),token:undefined,images:undefined})}>
              <option value={0}>正背两面</option><option value={1}>只换正面</option><option value={2}>只换背面</option>
            </select>}
            <button disabled={locked} className="rounded border p-2" onClick={()=>void stageRescan()}>导入 PDF / 图片</button>
            {target.page_count===2 && !rescan.side ?
              <button disabled={locked} className="rounded border p-2" onClick={()=>void stageRescan('feeder_duplex')}>双面扫描</button> :
              scanSources.filter(s=>s.mode).map(s=><button key={s.mode} disabled={locked} className="rounded border p-2" onClick={()=>void stageRescan(s.mode)}>{s.label}扫描</button>)}
            {scanning && <button className="text-red-700" disabled={stopping} onClick={stopScan}>停止扫描</button>}
          </div>
          {error && <p role="alert" className="py-2 text-red-700 whitespace-pre-line break-words">{error}</p>}
          {busy && <p className="p-2">{scanMessage || '正在处理，请稍候…'}</p>}
          {[1,2].slice(0,target.page_count).map(side=><div key={side} className="my-3 grid grid-cols-2 gap-3">
            <div>原卷 · {pageName(side)}<img className="max-h-[45vh] w-full object-contain" src={submissionMediaUrl(backend,target.index,target.mapping.indexOf(side),mediaVer)}/></div>
            <div>{rescan.side && rescan.side!==side?'保留':'补扫'} · {pageName(side)}{rescan.images && <img className="max-h-[45vh] w-full object-contain" src={rescan.images[side-1]}/>}</div>
          </div>)}
          <div className="sticky bottom-0 flex justify-end gap-3 bg-white py-2">
            <button disabled={busy} onClick={()=>{setRescan(null);setError(null);}}>取消</button>
            <button className="rounded bg-teal-700 p-2 text-white disabled:opacity-40" disabled={locked || !rescan.token || pairingDirty}
              onClick={()=>void applyRescan()}>已核对同一学生，备份并替换本份</button>
          </div>
        </div>
      </div>}
      {/* Top Toolbar */}
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-200 bg-white px-5 py-3">
        <div className="flex flex-wrap items-center gap-2.5">
          <h1 className="text-base font-bold text-slate-900">3 · 扫卷导入与批改</h1>
          {data && data.batches.length > 0 && (
            <select
              value={selectedBatchId}
              disabled={locked || pairingDirty}
              title={pairingDirty ? '切换批次前请保存名单配对' : undefined}
              onChange={(e) => setSelectedBatchId(e.target.value)}
              className="rounded-lg border border-slate-200 bg-slate-50 px-3 py-1.5 text-xs font-medium text-slate-800 outline-none focus:border-teal-500"
            >
              {data.batches.map((b) => (
                <option key={b.id} value={b.id}>
                  {b.name}（{b.submissions.filter((s) => !s.excluded).length} 份）
                </option>
              ))}
            </select>
          )}
          <button
            type="button"
            disabled={locked || pairingDirty || !data || data.blank_count === 0}
            onClick={openWizard}
            className="inline-flex items-center gap-1.5 rounded-lg border border-teal-300 bg-teal-50/70 px-3 py-1.5 text-xs font-medium text-teal-800 hover:bg-teal-100/70 disabled:opacity-50"
          >
            <FilePlus2 className="h-3.5 w-3.5" />
            {data?.pending.active ? `继续配对草稿（${data.pending.front_count} 张）` :
              scanGradeReason ? '导入新批次学生卷' : '导入新批次 / ' + streamLabel}
          </button>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={onOpenModels}
            title="点击打开 AI 模型中心切换厂商或复核策略"
            className="inline-flex max-w-[320px] items-center gap-1.5 rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-1.5 text-xs text-slate-700 transition hover:border-teal-300 hover:bg-teal-50/50"
          >
            <span className="truncate font-medium">
              {data?.local_omr ? '本机涂卡 · 无需密钥' : state.model_configured
                ? (gradeMode === 'fast'
                    ? state.route_summary?.fast_label
                    : state.route_summary?.precise_label) || '模型已就绪'
                : '点击配置批改模型'}
            </span>
            {state.model_configured && state.route_summary?.heterogeneous && (
              <span className="shrink-0 rounded bg-indigo-100 px-1.5 py-0.5 text-[10px] font-semibold text-indigo-700">
                异构
              </span>
            )}
            {state.model_configured && state.route_summary?.local_only && (
              <span className="shrink-0 rounded bg-emerald-100 px-1.5 py-0.5 text-[10px] font-semibold text-emerald-700">
                离线
              </span>
            )}
          </button>

          <div className="flex rounded-lg border border-slate-200 bg-slate-100 p-0.5 text-xs">
            {(['fast', 'precise'] as const).map((m) => (
              <button
                key={m}
                type="button"
                disabled={locked}
                onClick={() => setGradeMode(m)}
                title={info.mode_help[m]}
                className={`rounded-md px-2.5 py-1 font-medium transition ${
                  gradeMode === m ? 'bg-white text-slate-900 shadow-2xs' : 'text-slate-500 hover:text-slate-800'
                }`}
              >
                {info.mode_labels[m]}
              </button>
            ))}
          </div>
          {data?.math_work && gradeMode === 'precise' && (
            <label className="inline-flex items-center gap-1 text-xs text-slate-600" title="另发应用题末行局部给初读模型核对，读数冲突交给老师确认。">
              <input type="checkbox" checked={mathAudit} disabled={locked}
                onChange={event => setMathAudit(event.target.checked)} />
              核读末行（每面最多加 1 次调用）
            </label>
          )}

          <button
            type="button"
            disabled={locked || !activeBatch || selectedSubIdx === null}
            onClick={() => void handleGrade(true)}
            className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
          >
            <Play className="h-3.5 w-3.5 text-teal-600" />
            试批选中 1 份
          </button>
          <button
            type="button"
            disabled={locked || !activeBatch}
            onClick={() => void handleGrade(false)}
            className="inline-flex items-center gap-1.5 rounded-lg bg-[#0D9488] px-3.5 py-1.5 text-xs font-medium text-white shadow-2xs hover:bg-[#0F766E] disabled:opacity-50"
          >
            {grading && !scanGradePhase ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Sparkles className="h-3.5 w-3.5" />}
            批改当前批次
          </button>
          {(state.project.counts.runs > 0 || sheets.some(s => s.graded)) && (
            <button
              type="button"
              onClick={() => onGoStep(3)}
              className="inline-flex items-center gap-1 rounded-lg bg-[#0E232B] px-3 py-1.5 text-xs font-medium text-white hover:bg-[#163F45]"
            >
              核对疑点
              <ArrowRight className="h-3.5 w-3.5" />
            </button>
          )}
        </div>
      </div>

      {/* Status Warnings / SSE Progress */}
      {!locked && trial?.workspace === state && trial.sample.batch_id === activeBatch?.id && trial.sample.mode === gradeMode && (
        <GradeTrialNotice sample={trial.sample} onOpenModels={onOpenModels} onDismiss={() => setTrial(null)} />
      )}
      {data && !data.questions_ready && (
        <div className="flex items-center justify-between border-b border-amber-200 bg-amber-50 px-5 py-2 text-xs text-amber-900">
          <span>参考答案尚未全部确认，开始批改前需先完成第 2 步答案与题框核对。</span>
          <button
            type="button"
            onClick={() => onGoStep(1)}
            className="font-medium text-amber-800 underline hover:text-amber-950"
          >
            去第 2 步确认
          </button>
        </div>
      )}

      {scanGradePhase && !task && <p role="status" className="bg-teal-50 px-5 py-2 text-xs text-teal-900">正在启动{streamLabel}…</p>}
      {task && (
        <div className="flex items-center justify-between gap-4 border-b border-teal-200 bg-teal-50 px-5 py-2.5 text-xs text-teal-950">
          <div className="min-w-0 flex-1">
            <div className="flex items-center gap-2 font-medium">
              <Loader2 className="h-3.5 w-3.5 animate-spin text-teal-600" />
              <span role="status" className={scanGradePhase ? 'min-w-0 break-words' : 'truncate'}>
                {scanGradePhase === 'stopping' ? '已请求停止，请等滚轮停止和任务回执。' : task.message || (scanGradePhase && '正在' + streamLabel + '…')}
              </span>
              {grading && !scanGradePhase && <span className="shrink-0 text-teal-700">可核对名单和已批作业</span>}
            </div>
            {(!scanGradePhase || (task.progress ?? 0) > 0.01) && <div className="mt-1.5 h-1.5 w-full overflow-hidden rounded-full bg-teal-200/70">
              <div
                className="h-full rounded-full bg-[#0D9488] transition-all duration-300"
                style={{ width: `${Math.round((task.progress ?? 0.15) * 100)}%` }}
              />
            </div>}
          </div>
          <button
            type="button"
            disabled={scanGradePhase === 'stopping' || !['pending', 'running'].includes(task.status)}
            onClick={() => void stopTask()}
            className="inline-flex shrink-0 items-center gap-1 rounded-lg border border-teal-300 bg-white px-2.5 py-1 text-xs font-medium text-teal-900 hover:bg-teal-100"
          >
            <Square className="h-3 w-3" />
            {scanGradePhase === 'stopping' ? '停止中' : '停止'}
          </button>
        </div>
      )}

      {error && (
        <div role="alert" className="max-h-32 overflow-y-auto border-b border-red-200 bg-red-50 px-5 py-2 text-xs text-red-700 whitespace-pre-line break-words">{error}</div>
      )}

      {/* Main Content */}
      {scanGradePhase && !activeBatch ? (
        <p className="p-6 text-center text-sm text-slate-600">已批份数会实时更新。全部收齐、页序核对并保存后，新批次会显示在这里。</p>
      ) : !activeBatch ? (
        <div className="flex flex-1 flex-col items-center justify-center gap-3 p-10 text-center">
          <div className="flex h-12 w-12 items-center justify-center rounded-2xl bg-teal-50 text-teal-600">
            <Upload className="h-6 w-6" />
          </div>
          <h2 className="text-base font-semibold text-slate-900">尚未导入学生作业批次</h2>
          <p className="max-w-md text-sm text-slate-500">
            {data?.blank_count
              ? `当前试题模板为 ${data.blank_count} 页。可扫描、导入 PDF 或照片${scanGradeReason ? '。' : '，也可选择' + streamLabel + '。'}`
              : '请先在第 1 步导入试题，再到第 2 步核对答案。'}
          </p>
          {data && data.blank_count > 0 && (
            <button
              type="button"
              disabled={locked || pairingDirty}
              onClick={openWizard}
              className="mt-1 inline-flex items-center gap-2 rounded-lg bg-[#0D9488] px-4 py-2 text-sm font-medium text-white hover:bg-[#0F766E]"
            >
              <FilePlus2 className="h-4 w-4" />
              打开导入与配对向导
            </button>
          )}
        </div>
      ) : (
        <div className="flex min-h-0 flex-1 overflow-hidden">
          {/* Left: Submission Table */}
          <div className="flex min-w-0 flex-1 flex-col overflow-hidden bg-white">
            <div className="flex-1 overflow-y-auto">
              <table className="w-full border-collapse text-sm">
                <thead className="sticky top-0 z-10 bg-slate-50 text-left text-xs text-slate-500">
                  <tr>
                    <th className="w-20 border-b border-slate-200 px-4 py-2.5 font-medium">原纸</th>
                    <th className="border-b border-slate-200 px-3 py-2.5 font-medium">作业名称</th>
                    <th className="w-44 border-b border-slate-200 px-3 py-2.5 font-medium">学生名单配对</th>
                    <th className="w-36 border-b border-slate-200 px-3 py-2.5 font-medium">批改状态</th>
                    <th className="w-28 border-b border-slate-200 px-3 py-2.5 text-right font-medium">操作</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {activeBatch.submissions.map((sub) => {
                    const selected = sub.index === selectedSubIdx;
                    const chosenSid = assignments[String(sub.index)] ?? '';
                    return (
                      <tr
                        key={sub.index}
                        onClick={() => setSelectedSubIdx(sub.index)}
                        className={`cursor-pointer transition ${
                          sub.excluded
                            ? 'bg-slate-50/70 text-slate-400 line-through'
                            : selected
                              ? 'bg-teal-50/60'
                              : 'hover:bg-slate-50'
                        }`}
                      >
                        <td className="px-4 py-2.5 font-mono text-xs font-semibold text-slate-700">
                          {String(sub.sheet_no).padStart(3, '0')}
                        </td>
                        <td className="px-3 py-2.5">
                          <div className="truncate font-medium text-slate-800">{sub.name}</div>
                          {(sub.paper_check || sub.paper_warning) && !sub.excluded && <div className="text-xs text-amber-700" title={sub.paper_warning}>
                            {sub.paper_warning?.split(' · ')[0] || '纸边或尺寸待核对，请预览原卷'}
                          </div>}
                          <div className="text-[11px] text-slate-400">{sub.page_count} 面
                            {activeRoom && !sub.excluded && <button type="button" disabled={pairingLocked} onClick={()=>showHeader(sub.index)}
                              className={'ml-2 text-xs font-medium underline '+(chosenSid?'text-teal-700':'text-amber-800')}>
                              {!chosenSid ? '未配对 · 看卷头选姓名'
                                : chosenSid === suggestions[sub.index] ? '自动建议 · 待确认' : '看卷头 / 改配'}
                            </button>}
                          </div>
                        </td>
                        <td className="px-3 py-2.5" onClick={(e) => e.stopPropagation()}>
                          {activeRoom && !sub.excluded ? (
                            <select
                              value={chosenSid}
                              disabled={pairingLocked}
                              onChange={(e) => {
                                const val = e.target.value;
                                setAssignments((prev) => {
                                  const next = { ...prev };
                                  if (val) next[String(sub.index)] = val;
                                  else delete next[String(sub.index)];
                                  return next;
                                });
                                if (val) setAbsentIds((prev) => prev.filter((id) => id !== val));
                                setPairingDirty(true);
                              }}
                              className="w-full rounded-md border border-slate-200 bg-white px-2 py-1 text-xs outline-none focus:border-teal-500"
                            >
                              <option value="">（未配对 / 匿名）</option>
                              {activeRoom.students.map((st) => {
                                const takenElsewhere = assignedSet.has(st.id) && chosenSid !== st.id;
                                return (
                                  <option key={st.id} value={st.id} disabled={takenElsewhere}>
                                    {st.number ? `${st.number} · ` : ''}{st.name}{takenElsewhere ? '（已配）' : ''}
                                  </option>
                                );
                              })}
                            </select>
                          ) : (
                            <span className="text-xs text-slate-400">{sub.student_name || '未选班级'}</span>
                          )}
                        </td>
                        <td className="px-3 py-2.5 text-xs">
                          {sub.graded ? (
                            <div className="flex items-center gap-1.5">
                              <span className="inline-flex items-center gap-1 rounded-full bg-emerald-50 px-2 py-0.5 font-medium text-emerald-700">
                                <CheckCircle2 className="h-3 w-3" />
                                对 {sub.correct_count}/{sub.total_count}
                              </span>
                              {sub.issue_count > 0 && (
                                <span className="rounded-full bg-amber-100 px-2 py-0.5 font-medium text-amber-800">
                                  疑点 {sub.issue_count}
                                </span>
                              )}
                            </div>
                          ) : (
                            <span className="text-slate-400">待批改</span>
                          )}
                        </td>
                        <td className="px-3 py-2.5 text-right" onClick={(e) => e.stopPropagation()}>
                          <div className="inline-flex items-center gap-1">
                            <button
                              type="button"
                              onClick={() => {
                                setPreviewSub({ index: sub.index, name: sub.name, mapping: sub.mapping });
                                setPreviewPage(Math.max(0, sub.mapping.indexOf(1)));
                              }}
                              className="rounded-md p-1.5 text-slate-500 hover:bg-slate-100 hover:text-slate-800"
                              title="预览原卷"
                            >
                              <Eye className="h-3.5 w-3.5" />
                            </button>
                            <button
                              type="button"
                              hidden={booklet || sub.excluded || !sub.sheet_id}
                              className="rounded border px-2 py-1 text-xs text-teal-700 disabled:opacity-40"
                              disabled={locked || pairingDirty}
                              onClick={()=>{setError(null);setRescan({batch:activeBatch.id,index:sub.index,id:sub.sheet_id!,side:0});}}
                            >补扫</button>
                            <button type="button"
                              disabled={locked || pairingDirty}
                              onClick={() => void handleExclude(sub.index, !sub.excluded)}
                              className="rounded-md p-1.5 text-slate-500 hover:bg-slate-100 hover:text-slate-800 disabled:opacity-40"
                              title={sub.excluded ? '恢复此份' : '暂时移除此份'}
                            >
                              <EyeOff className="h-3.5 w-3.5" />
                            </button>
                          </div>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </div>

          {/* Right: Classroom & Pairing Panel */}
          <div className="flex w-64 shrink-0 flex-col overflow-y-auto border-l border-slate-200 bg-slate-50/60 p-3 xl:w-76 xl:p-4">
            <div className="flex items-center gap-2 text-sm font-semibold text-slate-900">
              <Users className="h-4 w-4 text-teal-600" />
              班级与名单配对
            </div>

            <div className="mt-3">
              <label className="mb-1 block text-xs text-slate-500">本批次关联班级</label>
              <select
                value={activeBatch.classroom?.id ?? ''}
                onChange={(e) => void handleSwitchBatchClass(e.target.value)}
                disabled={locked || pairingDirty}
                className="w-full rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-sm outline-none focus:border-teal-500"
              >
                <option value="">不选班级</option>
                {classes.map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.name}（{c.students.length}人）
                  </option>
                ))}
              </select>
            </div>

            {activeRoom && (
              <>
                <div className="mt-3 grid grid-cols-2 gap-2">
                  <button
                    type="button"
                    disabled={locked || pairingDirty}
                    onClick={() => void handleAutoPair()}
                    className="inline-flex items-center justify-center gap-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
                  >
                    <ScanText className="h-3.5 w-3.5 text-teal-600" />
                    本机识卷头
                  </button>
                  <button
                    type="button"
                    disabled={locked || pairingDirty}
                    onClick={() => state.model_configured ? setAiHeadersOpen(true) : onOpenModels()}
                    className="inline-flex items-center justify-center gap-1 rounded-lg border border-slate-200 bg-white px-1 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
                  >
                    <Sparkles className="h-3.5 w-3.5 shrink-0 text-amber-600" />
                    AI 重读卷头
                  </button>
                </div>

                <button type="button" disabled={!sheets.length || pairingLocked}
                  className="mt-3 shrink-0 rounded-lg border border-amber-300 bg-amber-50 px-2 py-2 text-sm font-semibold text-amber-900 disabled:opacity-50"
                  onClick={()=>showHeader((unmatched[0] ?? sheets[0]).index)}>
                  {unmatched.length ? '看卷头配姓名 · '+unmatched.length+' 份未配对' : '查看卷头与姓名'}
                </button>
                {!pairingDirty && suggestionCount > 0 && (
                  <button type="button" disabled={pairingLocked}
                    className="mt-2 shrink-0 rounded-lg border border-teal-600 px-2 py-2 text-xs font-semibold text-teal-800 disabled:opacity-50"
                    onClick={() => {
                      if (window.confirm(`已核对本批次全部 ${suggestionCount} 份自动建议？确认后将用于实名成绩单和学情归档。`)) {
                        void handleSavePairing(suggestions);
                      }
                    }}>
                    确认本批全部自动建议（{suggestionCount} 份）
                  </button>
                )}
                <div className="mt-4 flex items-center justify-between text-xs text-slate-500">
                  <span>未配对名单（{unassignedStudents.length} 人）</span>
                  <span>勾选标记缺交</span>
                </div>

                <div className="mt-2 min-h-16 flex-1 space-y-1 overflow-y-auto rounded-xl border border-slate-200 bg-white p-2">
                  {unassignedStudents.length === 0 ? (
                    <div className="py-6 text-center text-xs text-emerald-600">{suggestionCount ? '请核对自动建议后再归档' : '全班名单已全部配对'}</div>
                  ) : (
                    unassignedStudents.map((st) => {
                      const absent = absentIds.includes(st.id);
                      return (
                        <label
                          key={st.id}
                          className="flex cursor-pointer items-center justify-between rounded-lg px-2 py-1.5 text-xs hover:bg-slate-50"
                        >
                          <span className="truncate text-slate-700">
                            {st.number ? `${st.number} · ` : ''}{st.name}
                          </span>
                          <input
                            type="checkbox"
                            checked={absent}
                            disabled={pairingLocked}
                            onChange={(e) => {
                              setAbsentIds((prev) =>
                                e.target.checked ? [...prev, st.id] : prev.filter((id) => id !== st.id),
                              );
                              setPairingDirty(true);
                            }}
                            className="accent-amber-600"
                          />
                        </label>
                      );
                    })
                  )}
                </div>

                {pairingDirty && (
                  <button
                    type="button"
                    disabled={pairingLocked}
                    onClick={() => void handleSavePairing(pairingEdits(sheets, assignments), absentIds)}
                    className="sticky bottom-0 mt-3 w-full shrink-0 rounded-lg bg-[#0D9488] py-2 text-xs font-medium text-white hover:bg-[#0F766E] disabled:opacity-50"
                  >
                    仅保存名单修改
                  </button>
                )}
              </>
            )}
          </div>
        </div>
      )}

      {/* Import & Pairing Wizard Modal */}
      <Modal
        open={wizardOpen && confirmScanGrade}
        title={'确认' + streamLabel}
        widthClass="max-w-md"
        onClose={() => setConfirmScanGrade(false)}
      >
        <div className="space-y-3 break-words text-sm leading-6 text-slate-700">
          <p>{streamDevice} · 输稿器单面 · {state.project.paper.join(' × ')} mm · {data?.local_omr ? '本机涂卡' : info.mode_labels[gradeMode]}</p>
          {checkMath && <p>已勾选核读末行，每面最多增加 1 次模型调用。</p>}
          <p>每批最多 200 面。{scanGradeHint(streamDevice)}扫描结束后核对页序并统一保存。</p>
          <p>直接新建批次「{pendingName.trim() || '自动命名'}」，
            {pendingClass ? `关联「${pendingClass.name}」` : '不关联班级'}。
            跳过事前配对，完成后可核对名单。</p>
          <p className="rounded-lg bg-amber-50 p-3 text-amber-950">
            {data?.local_omr ? '本机批改涂卡题，不调用模型。' : '按所选模式批改，已发给模型的请求可能计费。'}
            停止或扫描中断时不提交本次成绩。已落盘的页面保留在恢复目录。
          </p>
          {scanGradeReason && <p role="alert" className="text-amber-800">{scanGradeReason}</p>}
          <div className="flex flex-wrap justify-end gap-2">
            <button type="button" className="rounded-lg border px-3 py-2" onClick={() => setConfirmScanGrade(false)}>返回</button>
            <button type="button" disabled={locked || pairingDirty || !!scanGradeReason}
              className="rounded-lg bg-teal-700 px-3 py-2 text-white disabled:opacity-40" onClick={() => void handleScanGrade()}>
              确认开始{streamLabel}
            </button>
          </div>
        </div>
      </Modal>
      <Modal
        open={wizardOpen && !confirmScanGrade}
        title={booklet ? "导入多页学生作业" : "导入学生作业与正反面配对"}
        subtitle={
          booklet ? '每个 PDF 内按学生顺序连续排列，散页图片按所选顺序排列。页数不同请分批导入。' : data?.pending.duplex
            ? '单面机先扫整叠正面，再翻面续扫背面。若最后一份的背面先进纸，请勾选背面倒序。双面机请保留空白页。'
            : '单面作业可直接导入整叠 PDF 或按文件名排序的照片。'
        }
        widthClass="max-w-4xl"
        onClose={() => void updateDraft(undefined, true)}
        footer={
          <div className="flex w-full flex-wrap items-center justify-end gap-2">
            {scanning && <>
              <span role="status" className="mr-auto text-sm text-teal-900">{scanMessage || '正在连接扫描仪…'}</span>
              <button type="button" className="rounded-lg border border-red-200 px-3 py-2 text-sm text-red-700"
                disabled={stopping} onClick={stopScan}>停止扫描</button>
            </>}
            {data?.pending.active && (
              <button
                type="button"
                disabled={busy}
                onClick={async () => {
                  if (!window.confirm('清空当前未完成配对的所有页面？已导入的批次会保留。')) return;
                  setBusy(true);
                  setError(null);
                  try {
                    const res = await api.clearPending();
                    setData(res.batches);
                    setExpandedRow(null);
                    setImgVersion((v) => v + 1);
                    onStateChange(res.state);
                  } catch (e) {
                    setError((e as Error).message);
                  } finally {
                    setBusy(false);
                  }
                }}
                className="mr-auto rounded-lg border border-red-200 bg-white px-3 py-1.5 text-xs font-medium text-red-600 hover:bg-red-50"
              >
                清空草稿
              </button>
            )}
            <button
              type="button"
              disabled={busy}
              onClick={() => void updateDraft(undefined, true)}
              className="rounded-lg border border-slate-300 bg-white px-4 py-1.5 text-sm font-medium text-slate-700 hover:bg-slate-50"
            >
              关闭
            </button>
            {!booklet && <button
              type="button"
              disabled={busy || !data?.pending.front_count || incomplete}
              onClick={() => void handleCommitPending()}
              className="rounded-lg bg-[#0D9488] px-4 py-1.5 text-sm font-medium text-white hover:bg-[#0F766E] disabled:opacity-50"
            >
              已核对，完成配对并导入
            </button>}
          </div>
        }
      >
        <div className="space-y-4">
          {error && <p role="alert" className="rounded-lg bg-red-50 px-3 py-2 text-sm text-red-700 whitespace-pre-line break-words">{error}</p>}
          <div className="grid gap-3 sm:grid-cols-2">
            <div>
              <label className="mb-1 block text-xs font-medium text-slate-600">批次名称</label>
              <input
                type="text"
                value={pendingName}
                onChange={(e) => setPendingName(e.target.value)}
                disabled={busy}
                className="w-full rounded-lg border border-slate-200 px-3 py-1.5 text-sm outline-none focus:border-teal-500"
              />
            </div>
            <div>
              <label className="mb-1 block text-xs font-medium text-slate-600">关联班级（可选）</label>
              <select
                value={pendingClassId}
                disabled={busy}
                onChange={(e) => setPendingClassId(e.target.value)}
                className="w-full rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-sm outline-none focus:border-teal-500"
              >
                <option value="">不选班级</option>
                {pendingClassId && !pendingClass && <option disabled value={pendingClassId}>班级不可用，请重选</option>}
                {classes.map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.name}
                  </option>
                ))}
              </select>
            </div>
          </div>

          {booklet && <label className="block text-sm text-slate-700">
            每份作业的模板页码（共 {data?.blank_count} 页）
            <input value={bookletPages} disabled={busy} onChange={(e)=>setBookletPages(e.target.value)}
              placeholder={'1-' + data?.blank_count} className="mx-2 rounded-lg border border-slate-200 px-3 py-1.5 text-sm"/>
            <span className="text-xs text-slate-500">按进纸顺序填写，如 1-3,5。双面连续扫描每份需偶数面。</span>
          </label>}
          <div className="space-y-2">
            {webScanHint && <p className="rounded-lg bg-teal-50 p-2 text-xs leading-5 text-teal-900">{webScanHint}</p>}
            <div className="flex flex-wrap items-center gap-2">
              {scanSources.map(({ mode, label }) => (
                <button key={label} type="button" className="rounded-lg border border-slate-300 px-3 py-2 text-sm disabled:opacity-40"
                  disabled={busy} onClick={() => void handlePendingImport('fronts', false, true, mode)}>
                  {label}{booklet ? '单面连续扫描' : data?.pending.duplex ? '扫描正面' : '单面扫描'}
                </button>
              ))}
              {(data?.pending.duplex || booklet) && <button type="button" className="rounded-lg border border-slate-300 px-3 py-2 text-sm disabled:opacity-40"
                disabled={busy} onClick={() => void handlePendingImport('duplex', false, true, 'feeder_duplex')}>
                输稿器{booklet ? '双面连续扫描' : '双面扫描'}
              </button>}
              {streamDevice && !booklet && !data?.pending.duplex && <button type="button" disabled={locked || pairingDirty || !!scanGradeReason}
                className="inline-flex items-center gap-1 rounded-lg border border-teal-500 bg-teal-50 px-3 py-2 text-sm font-medium text-teal-900 disabled:opacity-50"
                aria-describedby="scan-grade-hint" onClick={() => setConfirmScanGrade(true)}>
                <Sparkles className="h-4 w-4" />{streamLabel} · {info.mode_labels[gradeMode]}
              </button>}
            </div>
            {streamDevice && !booklet && !data?.pending.duplex && <p id="scan-grade-hint" className="text-xs leading-5 text-slate-600">
              {scanGradeReason || (scanGradeHint(streamDevice) + '确认后新建批次。需先核对页序请选普通扫描。')}
            </p>}
            {data?.pending.duplex && <div className="flex flex-wrap items-center gap-2">
              {scanSources.map(({ mode, label }) => (
                <button key={label} type="button" className="rounded-lg bg-teal-700 px-3 py-2 text-sm text-white disabled:opacity-40"
                  disabled={busy || !data.pending.front_count} onClick={() => void handlePendingImport('backs', false, true, mode)}>
                  {label} · 翻面续扫背面
                </button>
              ))}
            </div>}
            <p className="text-xs leading-5 text-slate-500">
              输稿器会连续扫描全部纸张。{scanSources.some(({mode}) => mode === 'flatbed') && '稿台每次扫描一面。'}
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {data?.pending.duplex && (
              <button
                type="button"
                disabled={busy}
                onClick={() => void handlePendingImport('duplex')}
                className="inline-flex items-center gap-1.5 rounded-lg bg-[#0E232B] px-3 py-1.5 text-xs font-medium text-white hover:bg-[#163F45] disabled:opacity-50"
              >
                <Upload className="h-3.5 w-3.5" />
                导入双面交替 PDF
              </button>
            )}
            <button
              type="button"
              disabled={busy}
              onClick={() => void handlePendingImport('fronts')}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
            >
              {booklet ? '导入多页 PDF / 连续图片' : '导入正面 PDF / 图片'}
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() => void handlePendingImport('fronts', true)}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
            >
              {booklet ? '导入多页照片（自动纠偏）' : '导入正面照片（自动纠偏）'}
            </button>
            {data?.pending.duplex && (
              <>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void handlePendingImport('backs')}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
                >
                  导入背面 PDF / 图片
                </button>
                <label className="ml-auto flex cursor-pointer items-center gap-2 text-xs text-slate-600">
                  <input
                    type="checkbox"
                    checked={data.pending.reverse}
                    disabled={busy || !data.pending.active}
                    onChange={(e) => void updateDraft(e.target.checked)}
                    className="accent-[#0D9488]"
                  />
                  背面倒序（末号先扫）
                </label>
              </>
            )}
          </div>

          {!booklet && data && <>
          <p className={incomplete ? 'text-sm text-amber-700' : 'text-sm text-slate-600'}>
            正面 {data.pending.front_count} 张{data.pending.duplex && ' · 背面 ' + data.pending.back_count + ' 张'}。
            {incomplete ? '有页面未配对，请补扫或上下换位。' : '请核对实物张数，避免重张漏扫。'}点击缩略图可放大查看。
          </p>
          <div className="max-h-80 overflow-y-auto rounded-xl border border-slate-200">
            <table className="w-full table-fixed border-collapse text-xs">
              <thead className="sticky top-0 bg-slate-50 text-left text-slate-500">
                <tr>
                  <th className="w-16 border-b border-slate-200 px-3 py-2">编号</th>
                  <th className="border-b border-slate-200 px-3 py-2">正面</th>
                  {data?.pending.duplex && <th className="border-b border-slate-200 px-3 py-2">背面</th>}
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {!data?.pending.rows.length ? (
                  <tr>
                    <td colSpan={data?.pending.duplex ? 3 : 2} className="px-4 py-10 text-center text-slate-400">
                      点击上方按钮导入学生卷 PDF 或照片
                    </td>
                  </tr>
                ) : (
                  data.pending.rows.map((row, rIdx) => (
                    <tr key={row.sheet_no}>
                      <td className="px-3 py-2 font-mono font-semibold text-slate-700">
                        {String(row.sheet_no).padStart(3, '0')}
                      </td>
                      {pendingCell('fronts', rIdx, row.front)}
                      {data.pending.duplex && pendingCell('backs', rIdx, row.back)}
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
          </>}
        </div>
      </Modal>

      {/* Student Submission Image Preview Modal */}
      {currentSheet && activeRoom && (
        <Modal open title={'看卷头配姓名 · 原纸 '+String(currentSheet.sheet_no).padStart(3,'0')}
          subtitle={'还有 '+unmatched.length+' 份未配对。可滚动查看整页。' + (currentSheet.page_count > 1 ? '也可切换页面。' : '')}
          widthClass="max-w-5xl" onClose={()=>!busy && setHeaderIndex(null)}
          footer={<>
            <button disabled={busy} className="mr-auto text-sm text-slate-600" onClick={()=>setHeaderIndex(null)}>关闭</button>
            {remaining.length>0 && <button disabled={busy} className="px-3 text-sm text-teal-700" onClick={()=>{
              const next = remaining.find(s=>s.index>currentSheet.index) ?? remaining[0];
              showHeader(next.index);
            }}>下一份未配对</button>}
            <button disabled={pairingLocked || !chosenStudent || !headerLoaded} onClick={()=>void confirmHeader()}
              className="rounded-lg bg-teal-700 px-4 py-2 text-sm font-medium text-white disabled:opacity-40">
              {remaining.length?'保存并看下一份':'保存配对'}
            </button>
          </>}>
          <div className="flex flex-wrap items-center gap-3 text-sm">
            <select disabled={busy} aria-label="选择试卷" className="max-w-60 rounded-lg border p-1.5" value={headerIndex ?? ''} onChange={e=>showHeader(Number(e.target.value))}>
              {[...unmatched,...sheets.filter(s=>assignments[s.index])].map(s=>
                <option key={s.index} value={s.index}>原纸 {s.sheet_no} · {activeRoom.students.find(st=>st.id===assignments[s.index])?.name || '未配对'}</option>)}
            </select>
            {currentSheet.page_count>1 && <select aria-label="选择卷面" className="rounded-lg border p-1.5" value={headerPage} onChange={e=>{setHeaderLoaded(false);setHeaderError('');setHeaderPage(Number(e.target.value));}}>
              {currentSheet.mapping.map((side,i)=><option key={i} value={i}>{pageName(side)}</option>)}
            </select>}
            {[100,150,200].map(z=><button key={z} className={zoom===z?'font-bold text-teal-700':'text-slate-600'} onClick={()=>setZoom(z)}>{z}%</button>)}
          </div>
          <div key={currentSheet.index+'-'+headerPage} className="my-3 h-[32vh] min-h-32 overflow-auto rounded-xl border bg-slate-100">
            <img src={submissionMediaUrl(backend,currentSheet.index,headerPage,mediaVer)}
              onLoad={()=>setHeaderLoaded(true)}
              onError={()=>{setHeaderLoaded(false);setHeaderError('未能打开原卷，请核对扫描文件。');}}
              style={{width: zoom+'%',maxWidth:'none'}} alt="学生原卷，请查看卷头姓名和学号" />
          </div>
          <label className="flex items-center gap-3 text-sm font-semibold">核对姓名
            <select disabled={busy} value={chosenStudent} className="flex-1 rounded-lg border border-teal-500 bg-white px-3 py-2" onChange={e=>setChosenStudent(e.target.value)}>
              <option value="">请选择学生</option>
              {activeRoom.students.filter(st=>st.id===assignments[currentSheet.index] || !assignedSet.has(st.id)).map(st=>
                <option key={st.id} value={st.id}>{st.number} {st.name}{absentIds.includes(st.id)?'（已标缺交，保存后取消）':''}</option>)}
            </select>
          </label>
          <div className="mt-2 flex flex-wrap gap-2">
            {unassignedStudents.map(st=><button key={st.id} type="button" disabled={busy} onClick={()=>setChosenStudent(st.id)}
              className={'rounded-lg border px-3 py-1 text-sm '+(chosenStudent===st.id?'bg-teal-700 text-white':'bg-slate-50')}>{st.number} {st.name}</button>)}
          </div>
          {headerError && <p role="alert" className="mt-2 text-sm text-red-700">{headerError}</p>}
        </Modal>
      )}

      <Modal
        open={Boolean(previewSub)}
        title={previewSub ? `原卷预览 · ${previewSub.name}` : '原卷预览'}
        widthClass="max-w-3xl"
        onClose={() => setPreviewSub(null)}
      >
        {previewSub && (
          <div className="space-y-3">
            {previewSub.mapping.length > 1 && (
              <div className="flex flex-wrap gap-2">
                {previewSub.mapping.map((side, i) => (
                  <button
                    key={i}
                    type="button"
                    onClick={() => setPreviewPage(i)}
                    className={`rounded-lg px-3 py-1 text-xs font-medium ${
                      previewPage === i ? 'bg-[#0E232B] text-white' : 'bg-slate-100 text-slate-600'
                    }`}
                  >
                    {pageName(side)}
                  </button>
                ))}
              </div>
            )}
            <div key={previewPage} className="max-h-[65vh] overflow-auto rounded-xl bg-slate-100 p-3">
              <img
                src={submissionMediaUrl(backend, previewSub.index, previewPage, mediaVer)}
                alt={previewSub.name}
                className="mx-auto max-w-full rounded bg-white shadow"
              />
            </div>
          </div>
        )}
      </Modal>
    </div>
  );
}
