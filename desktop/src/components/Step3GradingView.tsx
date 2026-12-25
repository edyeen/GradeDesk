import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  ArrowDown,
  ArrowRight,
  ArrowUp,
  CheckCircle2,
  Eraser,
  Eye,
  EyeOff,
  FilePlus2,
  Loader2,
  Play,
  RotateCcw,
  RotateCw,
  ScanLine,
  ScanText,
  Smartphone,
  UserPlus,
  Sparkles,
  Square,
  Trash2,
  Upload,
  Users,
} from 'lucide-react';
import { scanHint } from '../hanvon';
import { api, lateMediaUrl, mediaUrl, pickOpenFiles, singleScanSources, submissionMediaUrl, subscribeTask, type ScanMode } from '../api';
import { gradeNotification, type GradeResult } from '../gradeNotification';
import type { GradeTrial } from '../gradeTrial';
import { GradeTrialNotice } from './GradeTrialNotice';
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
  trialSignal?: number;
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
  trialSignal,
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
  // Bind the estimate to the exact post-task workspace. Saves, rescans and model edits replace it.
  const [trial, setTrial] = useState<{ workspace: WorkspaceState; sample: GradeTrial } | null>(null);
  useEffect(() => { setTrial(null); }, [selectedBatchId, gradeMode, visible]);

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

  // Modals & Preview
  const [wizardOpen, setWizardOpen] = useState(false);
  const [wizardLate, setWizardLate] = useState(false);
  const [latePreview, setLatePreview] = useState<{ id: string; count: number; rows: { name: string; mapping: number[] }[] } | null>(null);
  const [lateAutoPair, setLateAutoPair] = useState(true);
  const [lateAutoGrade, setLateAutoGrade] = useState(true);
  const [mobileMode, setMobileMode] = useState<'new' | 'late' | 'rescan' | null>(null);
  const [mobile, setMobile] = useState<{ id: string; qr: string; count: number } | null>(null);
  const [mobileBusy, setMobileBusy] = useState(false);
  const [pendingName, setPendingName] = useState('');
  const [pendingClassId, setPendingClassId] = useState('');
  const [bookletPages, setBookletPages] = useState('');
  const [scanning, setScanning] = useState(false);
  const [scanDuplex, setScanDuplex] = useState(false);
  const driverHint = scanHint(info.platform, state.devices, scanDuplex);
  const [scanMessage, setScanMessage] = useState('');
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
  const [error, setError] = useState<string | null>(null);
  const [modalError, setModalError] = useState<string | null>(null);
  const mounted = useRef(false);
  const loadVersion = useRef(0);
  const lastTrialSignal = useRef(0);
  const grading = task?.kind === 'grade';
  const locked = busy || launching || Boolean(task);
  const pairingLocked = busy || launching || task?.kind === 'auto_pair';

  useEffect(() => {
    if (!scanning) { setScanMessage(''); return; }
    let active = true;
    const poll = () => void api.scanStatus().then(r => {
      if (active) setScanMessage(r.message || '');
    }).catch(() => {});
    poll();
    const timer = setInterval(poll, 800);
    return () => { active = false; clearInterval(timer); };
  }, [scanning]);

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

  useEffect(() => {
    if (!mobileMode) return;
    let active = true;
    let id = '';
    let poll: ReturnType<typeof setInterval> | undefined;
    const stop = (key: string) => void api.mobileStop(key).catch(() => {});
    void api.mobileStart().then((data) => {
      if (!active) { stop(data.id); return; }
      id = data.id;
      setMobile(data);
      poll = setInterval(() => {
        void api.mobileStatus(id).then((r) => {
          if (active && r.active) setMobile({ ...data, count: r.count });
        }).catch((e) => { if (active) setModalError((e as Error).message); });
      }, 1200);
    }).catch((e) => {
      if (active) { setModalError((e as Error).message); setMobileMode(null); }
    });
    return () => { active = false; clearInterval(poll); if (id) stop(id); };
  }, [mobileMode]);

  function openWizard() {
    if (locked || pairingDirty || !data) return;
    setError(null);
    setModalError(null);
    setExpandedRow(null);
    setBookletPages(booklet ? '1-' + data.blank_count : '');
    setPendingName(data.pending.name);
    setPendingClassId(data.pending.class_id);
    setWizardLate(false);
    setWizardOpen(true);
  }

  const activeBatch = useMemo(
    () => data?.batches.find((b) => b.id === selectedBatchId) ?? null,
    [data, selectedBatchId],
  );
  const wizardDuplex = wizardLate ? Boolean(activeBatch?.duplex) : Boolean(data?.pending.duplex);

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
      setModalError(null);
      setWizardOpen(false);
      return;
    }
    setBusy(true);
    setModalError(null);
    try {
      const res = await api.updatePendingOptions({ reverse, name: pendingName, class_id: pendingClassId });
      setData(res.batches);
      onStateChange(res.state);
      setImgVersion((v) => v + 1);
      if (close) setWizardOpen(false);
    } catch (e) {
      setModalError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function handlePendingImport(side: 'fronts' | 'backs' | 'duplex', isPhotos = false, scan = false, scanMode?: ScanMode, paths?: string[]) {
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
    setModalError(null);
    try {
      const chosen = paths ?? (scan ? [] : await pickOpenFiles(title, exts));
      if (!scan && chosen.length === 0) return;
      if (booklet && !window.confirm('每份按模板页码 ' + (bookletPages.trim() || '1-' + data?.blank_count) +
        ' 连续分组并建立批次。请确认每位学生的页数与顺序一致，每个 PDF 都包含完整作业。')) return;
      setScanDuplex(side === 'duplex');
      setScanning(scan);
      const res = await api.importPendingPages({
        scan, scan_mode: scanMode, side, paths: chosen, is_photos: isPhotos, name: pendingName, class_id: pendingClassId,
        booklet_pages: booklet ? bookletPages : undefined,
      });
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
      setModalError((e as Error).message);
    } finally {
      setScanning(false);
      setBusy(false);
    }
  }

  async function handlePendingEdit(side: 'fronts' | 'backs', row: number, action: 'rotate' | 'remove' | 'move', target_row?: number) {
    setBusy(true);
    setModalError(null);
    try {
      const res = await api.editPendingItem({ side, row, action, target_row });
      setData(res.batches);
      onStateChange(res.state);
      setImgVersion((v) => v + 1);
    } catch (e) {
      setModalError((e as Error).message);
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
            <img src={mediaUrl(backend, front ? 'pending_front' : 'pending_back', row, mediaVer)}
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

  function lateCell(side: 'fronts' | 'backs', row: number, mapping: number[]) {
    const front = side === 'fronts';
    const pageIdx = mapping.indexOf(front ? 1 : 2);
    if (pageIdx < 0) return <td className="px-3 py-2 text-amber-600">待导入</td>;
    const label = '第 ' + (row + 1) + ' 份补交卷' + (front ? '正面' : '背面');
    const expanded = expandedRow === row * 2 + (front ? 0 : 1);
    const cellKey = row * 2 + (front ? 0 : 1);
    return (
      <td className="px-3 py-2 align-top">
        <button type="button" title={expanded ? '收起' : '放大查看'} aria-expanded={expanded}
          className={expanded ? 'w-full cursor-zoom-out' : 'flex min-w-0 flex-1 cursor-zoom-in items-center gap-2'}
          onClick={() => setExpandedRow(expanded ? null : cellKey)}>
          <img src={lateMediaUrl(backend, row, pageIdx, mediaVer, latePreview?.id, activeBatch?.id)} alt={label} loading="lazy"
            className={'rounded border border-slate-200 object-contain ' + (expanded ? 'w-full' : 'h-12 w-9')}/>
          <span className="block truncate text-slate-700">{latePreview?.rows[row]?.name ?? ''}</span>
        </button>
      </td>
    );
  }

  async function handleCommitPending() {
    setBusy(true);
    setModalError(null);
    try {
      const res = await api.commitPendingBatch({ name: pendingName, class_id: pendingClassId });
      setData(res.batches);
      onStateChange(res.state);
      setSelectedBatchId(res.batch_id);
      setWizardOpen(false);
      onNotify(`已导入新批次，共 ${res.count} 份学生作业${res.ratio_warning ? '（部分页比例有差异，批改时将自动对齐）' : ''}`);
    } catch (e) {
      setModalError((e as Error).message);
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

  async function handleSavePairing(next = assignments, absent = absentIds) {
    if (!activeBatch || pairingLocked) return;
    setBusy(true);
    setError(null);
    try {
      const res = await api.saveBatchPairing(activeBatch.id, next, absent);
      if (!mounted.current) return;
      setData(res.batches);
      onStateChange(res.state);
      setPairingDirty(false);
      onNotify('已保存学生名单配对');
      return true;
    } catch (e) {
      setHeaderError((e as Error).message);
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function handleAutoPair(online: boolean) {
    if (!activeBatch || locked || pairingDirty) return;
    if (online && !state.model_configured) {
      onOpenModels();
      return;
    }
    setLaunching(true);
    setError(null);
    try {
      const started = await api.startAutoPair(activeBatch.id, { online });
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

  async function handleGrade(singleOnly: boolean, full = false, onlyIds?: number[], forcedIndex?: number | null,
                             override?: { batchId: string; layoutApproved: boolean }) {
    if (locked) return;
    setTrial(null);
    const batchId = override?.batchId ?? activeBatch?.id;
    const layoutApproved = override?.layoutApproved ?? data?.layout_approved;
    if (!layoutApproved) { onNotify('批改前，请先核对并确认所有题框'); onGoStep(1); return; }
    if (!batchId) return;
    if (!state.model_configured) {
      onOpenModels();
      return;
    }
    const targetIndex = singleOnly ? (forcedIndex ?? selectedSubIdx) : null;
    if (singleOnly && targetIndex === null) {
      setError('请先在列表中点击选择一份学生作业。');
      return;
    }
    setLaunching(true);
    setError(null);
    try {
      const started = await api.startGradeBatch(batchId, {
        mode: gradeMode,
        submission_index: targetIndex,
        full,
        preserve_teacher: true,
        only_ids: onlyIds,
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
            sample.revision === nextState.project.revision && sample.batch_id === batchId &&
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

  async function stageRescan(mode?: ScanMode, explicitPaths?: string[]) {
    if (!rescan || locked) return;
    setBusy(true);
    setError(null);
    try {
      const paths = explicitPaths ?? (mode ? [] : await pickOpenFiles('选择同一名学生的补扫文件', ['pdf','jpg','jpeg','png']));
      if (!mode && !paths.length) return;
      setScanning(!!mode);
      setScanDuplex(mode==='feeder_duplex');
      setRescan({...rescan, images:undefined, token:undefined});
      const r=await api.previewRescan(rescan.batch,rescan.index,{sheet_id:rescan.id,side:rescan.side,scan_mode:mode,paths});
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

  useEffect(() => {
    if (!trialSignal || trialSignal === lastTrialSignal.current || !visible) return;
    lastTrialSignal.current = trialSignal;
    void (async () => {
      try {
        const fresh = await api.getBatches();
        setData(fresh);
        const batch = fresh.batches.find((b) => b.id === activeBatchId);
        if (!batch) {
          onNotify('当前批次已不存在，请重新选择批次。');
          return;
        }
        const first = batch.submissions.find((s) => !s.excluded && !s.graded);
        if (!first) {
          onNotify('没有尚未批改的有效作业，请到第 4 步查看已有结果。');
          return;
        }
        setSelectedSubIdx(first.index);
        // Pass the freshly fetched batch state instead of relying on the stale
        // handleGrade closure captured when the trial effect was registered.
        await handleGrade(true, false, undefined, first.index, {
          batchId: batch.id, layoutApproved: fresh.layout_approved,
        });
      } catch (e) {
        setError((e as Error).message);
      }
    })();
  }, [trialSignal]);

  async function handleClearGrade(subIndex: number, name: string) {
    if (!activeBatch || locked || pairingDirty) return;
    if (!window.confirm(`清除「${name}」这一份的批改状态？\n仅清除该份的当前批改结果，原卷扫描、纸张编号与名单配对保持不变。\n清除后可重新批改，或直接点右侧补扫图标替换原纸（已批改也能补扫）。`)) return;
    setBusy(true);
    setError(null);
    try {
      const res = await api.clearSubmissionGrade(activeBatch.id, subIndex);
      setData(res.batches);
      onStateChange(res.state);
      onNotify(`已清除「${name}」的批改状态，可补扫或重新批改`);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  function openLateWizard() {
    if (locked || pairingDirty || !activeBatch) return;
    setModalError(null);
    setLatePreview(null);
    setLateAutoPair(Boolean(activeBatch.classroom));
    setLateAutoGrade(state.model_configured);
    setWizardLate(true);
    setWizardOpen(true);
  }

  function closeWizard() {
    if (busy) return;
    if (wizardLate) {
      if (latePreview && activeBatch) void api.cancelLatePreview(activeBatch.id, latePreview.id).catch(() => {});
      setLatePreview(null);
      setModalError(null);
      setWizardOpen(false);
      return;
    }
    void updateDraft(undefined, true);
  }

  async function handleLateImport(side: 'fronts' | 'backs' | 'duplex', isPhotos = false,
                                  scan = false, scanMode?: ScanMode, paths?: string[]) {
    if (!activeBatch || busy) return;
    const title = booklet ? '选择按学生顺序连续排列的补交作业'
      : side === 'duplex' ? '选择双面交替补交卷 PDF（正1、背1…）'
      : isPhotos ? '选择补交卷照片（按文件名排序）'
      : '选择补交卷 PDF 或图片';
    const exts = side === 'duplex' ? ['pdf'] : isPhotos ? ['jpg', 'jpeg', 'png'] : ['pdf', 'png', 'jpg', 'jpeg'];
    setBusy(true);
    setModalError(null);
    try {
      const chosen = paths ?? (scan ? [] : await pickOpenFiles(title, exts));
      if (!scan && chosen.length === 0) return;
      setScanDuplex(scan && side === 'duplex');
      setScanning(scan);
      const res = await api.latePreview(activeBatch.id, {
        scan,
        scan_mode: scan && side === 'duplex' ? 'feeder_duplex' : scanMode,
        paths: scan ? [] : chosen,
        is_photos: isPhotos,
      });
      setLatePreview({ id: res.preview_id, count: res.count, rows: res.rows });
      onNotify(`已载入 ${res.count} 份补交卷预览，请核对后确认追加`);
    } catch (e) {
      setModalError((e as Error).message);
    } finally {
      setScanning(false);
      setBusy(false);
    }
  }

  function importPages(side: 'fronts' | 'backs' | 'duplex', isPhotos = false,
                       scan = false, scanMode?: ScanMode, paths?: string[]) {
    return wizardLate
      ? handleLateImport(side, isPhotos, scan, scanMode, paths)
      : handlePendingImport(side, isPhotos, scan, scanMode, paths);
  }

  function startMobileUpload(forRescan = false) {
    setModalError(null);
    setMobile(null);
    setMobileMode(forRescan ? 'rescan' : wizardLate ? 'late' : 'new');
  }

  async function handleMobileCollect() {
    if (!mobile || !mobileMode || mobileBusy) return;
    setMobileBusy(true);
    setModalError(null);
    try {
      const paths = (await api.mobileCollect(mobile.id)).paths;
      if (!paths.length) throw new Error('未收到文件，请重新扫码。');
      const mode = mobileMode;
      if (mode === 'rescan') await stageRescan(undefined, paths);
      else await importPages('fronts', true, false, undefined, paths);
    } catch (e) {
      setModalError((e as Error).message);
    } finally {
      // Keep the receiver alive until the import finishes reading these paths.
      setMobileMode(null);
      setMobile(null);
      setMobileBusy(false);
    }
  }

  async function runLatePair(ids: number[]) {
    if (!activeBatch || !activeBatch.classroom || !ids.length) return;
    setLaunching(true);
    try {
      const started = await api.startAutoPair(activeBatch.id, { online: false, only_ids: ids });
      setTask(started);
      setLaunching(false);
      const done = await subscribeTask<{ matched?: number; total?: number }>(started.id, (s) => setTask(s));
      if (!mounted.current) return;
      if (done.status === 'done') {
        await load();
        onNotify(`补交卷卷头识别完成：已自动配对 ${done.result?.matched ?? 0} / ${done.result?.total ?? 0} 份`);
      } else if (done.status === 'error') {
        setError(done.error || '补交卷卷头识别失败');
      }
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLaunching(false);
      setTask(null);
    }
  }

  async function handleLateCommit() {
    if (!activeBatch || !latePreview || locked) return;
    const ids = await (async () => {
      setBusy(true);
      setModalError(null);
      try {
        const res = await api.lateCommit(activeBatch.id, latePreview.id);
        setData(res.batches);
        onStateChange(res.state);
        setImgVersion((v) => v + 1);
        setLatePreview(null);
        setWizardOpen(false);
        return res.ids;
      } catch (e) {
        setModalError((e as Error).message);
        return [] as number[];
      } finally {
        setBusy(false);
      }
    })();
    if (!ids.length) return;
    if (lateAutoPair && activeBatch.classroom && !task) {
      await runLatePair(ids);
    }
    if (lateAutoGrade && state.model_configured && !task) {
      await handleGrade(false, false, ids);
    }
    if (!lateAutoPair && !lateAutoGrade) {
      onNotify(`已追加 ${ids.length} 份补交卷，请核对名单后批改`);
    }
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
    const next = { ...assignments, [currentSheet.index]: chosenStudent };
    if (await handleSavePairing(next, absentIds.filter(id => id !== chosenStudent))) {
      if (remaining.length) showHeader(remaining[0].index);
      else setHeaderIndex(null);
    }
  }

  if (!visible) return null;
  const pageName = (side: number) => booklet ? `模板第 ${side} 页` : side === 1 ? '正面' : side === 2 ? '背面' : `第 ${side} 面`;

  return (
    <div className="flex h-full flex-col overflow-hidden">
      {rescan && target && <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/45 p-2 sm:p-3">
        <div role="dialog" aria-modal="true" aria-label="单张补扫"
             className="flex max-h-[94vh] w-full max-w-4xl flex-col overflow-hidden rounded-xl border border-slate-200 bg-white text-sm shadow-xl">
          <div className="shrink-0 space-y-2 border-b border-slate-200 px-4 py-3">
            <h2 className="font-bold">补扫原纸 {target.sheet_no} · {target.student_name || target.name}</h2>
            <p className="text-xs text-slate-600">请确认同一学生和正背顺序。确认后备份整个项目，仅此份需重新批改。原教师改判保存在备份中，请核对后再归档。</p>
            <div className="flex flex-wrap items-center gap-2">
              {target.page_count===2 && <select disabled={busy} className="rounded border px-2.5 py-1.5" value={rescan.side}
                onChange={e=>setRescan({...rescan,side:Number(e.target.value),token:undefined,images:undefined})}>
                <option value={0}>正背两面</option><option value={1}>只换正面</option><option value={2}>只换背面</option>
              </select>}
              <button disabled={locked} className="rounded border px-2.5 py-1.5" onClick={()=>void stageRescan()}>导入 PDF / 图片</button>
              <button disabled={locked} className="rounded border px-2.5 py-1.5"
                onClick={async () => {
                  const paths = await pickOpenFiles('选择这一张原纸的照片（按文件名排序）', ['jpg', 'jpeg', 'png']);
                  if (paths.length) await stageRescan(undefined, paths);
                }}>导入照片（自动纠偏）</button>
              <button disabled={locked} className="rounded border px-2.5 py-1.5" onClick={() => startMobileUpload(true)}>手机上传</button>
              {target.page_count===2 && !rescan.side ?
                <button disabled={locked} className="rounded border px-2.5 py-1.5" onClick={()=>void stageRescan('feeder_duplex')}>双面扫描</button> :
                scanSources.filter(s=>s.mode).map(s=><button key={s.mode} disabled={locked} className="rounded border px-2.5 py-1.5" onClick={()=>void stageRescan(s.mode)}>{s.label}扫描</button>)}
              {scanning && <button className="rounded border border-red-200 px-2.5 py-1.5 text-red-700 hover:bg-red-50" onClick={()=>void api.stopScan().catch(e=>setError(e.message))}>停止扫描</button>}
            </div>
            {error && <p role="alert" className="break-words rounded-lg bg-red-50 px-3 py-2 text-xs text-red-700">{error}</p>}
            {busy && <p className="text-xs text-slate-600">{scanMessage || '正在处理，请稍候…'}</p>}
          </div>
          <div className="min-h-0 flex-1 overflow-auto px-4 py-3">
            {[1,2].slice(0,target.page_count).map(side=><div key={side} className="mb-3 grid grid-cols-1 gap-3 sm:grid-cols-2">
              <div className="min-w-0">
                <div className="mb-1 font-medium text-slate-700">原卷 · {pageName(side)}</div>
                <img className="max-h-[34vh] w-full rounded border border-slate-200 object-contain" src={submissionMediaUrl(backend,target.index,target.mapping.indexOf(side),mediaVer)}/>
              </div>
              <div className="min-w-0">
                <div className="mb-1 font-medium text-slate-700">{rescan.side && rescan.side!==side?'保留':'补扫'} · {pageName(side)}</div>
                {rescan.images && <img className="max-h-[34vh] w-full rounded border border-slate-200 object-contain" src={rescan.images[side-1]}/>}
              </div>
            </div>)}
          </div>
          <div className="flex shrink-0 flex-wrap items-center justify-end gap-2 border-t border-slate-200 bg-white px-4 py-2">
            <button className="rounded border px-2.5 py-1.5" disabled={busy} onClick={()=>{setRescan(null);setError(null);}}>取消</button>
            <button className="rounded bg-teal-700 px-2.5 py-1.5 text-white disabled:opacity-40" disabled={locked || !rescan.token || pairingDirty}
              onClick={()=>void applyRescan()}>已核对同一学生，备份并替换本份</button>
          </div>
        </div>
      </div>}
      {/* Top Toolbar */}
      <div className="flex max-h-[35vh] shrink-0 flex-wrap items-center justify-between gap-3 overflow-y-auto border-b border-slate-200 bg-white px-5 py-3">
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
            {data?.pending.active ? `继续配对草稿（${data.pending.front_count} 张）` : '导入新批次学生卷'}
          </button>
          <button
            type="button"
            disabled={locked || pairingDirty || !activeBatch || !data?.questions_ready}
            onClick={openLateWizard}
            title="向当前批次末尾追加迟到补交的学生卷，保留原有编号和批改结果"
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
          >
            <UserPlus className="h-3.5 w-3.5 text-teal-600" />
            追加补交卷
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
              {state.model_configured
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
            onClick={() => {
              if (!window.confirm(`将重新批改本批次全部 ${sheets.length} 份作业（保留教师已确认的改判与批注位置）。\n已导出的 PDF 需重新导出。继续？`)) return;
              void handleGrade(false, true);
            }}
            title="忽略缓存重批本批次全部作业，保留教师改判"
            className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
          >
            <RotateCcw className="h-3.5 w-3.5 text-amber-600" />
            全部重批
          </button>
          <button
            type="button"
            disabled={locked || !activeBatch}
            onClick={() => void handleGrade(false)}
            className="inline-flex items-center gap-1.5 rounded-lg bg-[#0D9488] px-3.5 py-1.5 text-xs font-medium text-white shadow-2xs hover:bg-[#0F766E] disabled:opacity-50"
          >
            {task?.kind === 'grade' ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Sparkles className="h-3.5 w-3.5" />}
            批改当前批次
          </button>
          {(state.project.counts.runs > 0 || sheets.some(s => s.graded)) && (
            <button
              type="button"
              onClick={() => onGoStep(3)}
              className="inline-flex items-center gap-1 rounded-lg bg-[#0E232B] px-3 py-1.5 text-xs font-medium text-white hover:bg-[#163F45]"
            >
              第4步核对疑点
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
        <div className="flex shrink-0 items-center justify-between border-b border-amber-200 bg-amber-50 px-5 py-2 text-xs text-amber-900">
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

      {task && (
        <div className="flex shrink-0 items-center justify-between gap-4 border-b border-teal-200 bg-teal-50 px-5 py-2.5 text-xs text-teal-950">
          <div className="min-w-0 flex-1">
            <div className="flex items-center gap-2 font-medium">
              <Loader2 className="h-3.5 w-3.5 animate-spin text-teal-600" />
              <span className="truncate">{task.message}</span>
              {grading && <span className="shrink-0 text-teal-700">可核对名单和已批作业</span>}
            </div>
            <div className="mt-1.5 h-1.5 w-full overflow-hidden rounded-full bg-teal-200/70">
              <div
                className="h-full rounded-full bg-[#0D9488] transition-all duration-300"
                style={{ width: `${Math.round((task.progress ?? 0.15) * 100)}%` }}
              />
            </div>
          </div>
          <button
            type="button"
            onClick={() => void api.cancelTask(task.id)}
            className="inline-flex shrink-0 items-center gap-1 rounded-lg border border-teal-300 bg-white px-2.5 py-1 text-xs font-medium text-teal-900 hover:bg-teal-100"
          >
            <Square className="h-3 w-3" />
            停止
          </button>
        </div>
      )}

      {error && !wizardOpen && !(rescan && target) && (
        <div className="shrink-0 border-b border-red-200 bg-red-50 px-5 py-2 text-xs text-red-700">{error}</div>
      )}

      {/* Main Content */}
      {!activeBatch ? (
        <div className="flex flex-1 flex-col items-center justify-center gap-3 p-10 text-center">
          <div className="flex h-12 w-12 items-center justify-center rounded-2xl bg-teal-50 text-teal-600">
            <Upload className="h-6 w-6" />
          </div>
          <h2 className="text-base font-semibold text-slate-900">尚未导入学生作业批次</h2>
          <p className="max-w-md text-sm text-slate-500">
            {data?.blank_count
              ? `当前试题模板为 ${data.blank_count} 页（${data.blank_count > 2 ? '按册分组' : data.blank_count === 2 ? '双面' : '单面'}）。点击下方按钮导入整班 PDF 或照片并自动配对。`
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
                    <th className="w-44 border-b border-slate-200 px-3 py-2.5 text-right font-medium">操作</th>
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
                          <div className="text-[11px] text-slate-400">{sub.page_count} 面
                            {activeRoom && !sub.excluded && <button type="button" disabled={pairingLocked} onClick={()=>showHeader(sub.index)}
                              className={'ml-2 text-xs font-medium underline '+(chosenSid?'text-teal-700':'text-amber-800')}>
                              {chosenSid?'看卷头 / 改配':'未配对 · 看卷头选姓名'}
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
                            {sub.graded && (
                              <button
                                type="button"
                                disabled={locked || pairingDirty}
                                onClick={() => void handleClearGrade(sub.index, sub.name)}
                                className="rounded-md p-1.5 text-slate-500 hover:bg-amber-50 hover:text-amber-700 disabled:opacity-30"
                                title="清除此份批改状态（保留原卷与名单配对）"
                                aria-label={`清除批改 ${sub.name}`}
                              >
                                <Eraser className="h-3.5 w-3.5" />
                              </button>
                            )}
                            <button
                              type="button"
                              disabled={locked || pairingDirty || sub.excluded || booklet}
                              onClick={() => { setError(null); setRescan({ batch: activeBatch.id, index: sub.index, id: sub.sheet_id || '', side: 0 }); }}
                              className="rounded-md p-1.5 text-slate-500 hover:bg-slate-100 hover:text-slate-800 disabled:opacity-30"
                              title={booklet ? '多页作业不支持单张补扫，请重新导入整份作业'
                                : sub.excluded ? '已暂时移除的纸张不可补扫'
                                : pairingDirty ? '请先保存名单配对再补扫'
                                : '只补扫选中这一张（已批改也可补扫，会自动备份并清空本份旧批改）'}
                              aria-label={`补扫 ${sub.name}`}
                            >
                              <ScanLine className="h-3.5 w-3.5" />
                            </button>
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
          <div className="flex w-64 shrink-0 flex-col overflow-hidden border-l border-slate-200 bg-slate-50/60 p-3 xl:w-76 xl:p-4">
            <div className="flex shrink-0 items-center gap-2 text-sm font-semibold text-slate-900">
              <Users className="h-4 w-4 text-teal-600" />
              班级与名单配对
            </div>

            <div className="flex min-h-0 flex-1 flex-col overflow-y-auto">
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
                    onClick={() => void handleAutoPair(false)}
                    className="inline-flex items-center justify-center gap-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
                  >
                    <ScanText className="h-3.5 w-3.5 text-teal-600" />
                    本机识卷头
                  </button>
                  <button
                    type="button"
                    disabled={locked || pairingDirty}
                    onClick={() => void handleAutoPair(true)}
                    className="inline-flex items-center justify-center gap-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
                  >
                    <Sparkles className="h-3.5 w-3.5 text-amber-600" />
                    联网识卷头
                  </button>
                </div>

                <button type="button" disabled={!sheets.length || pairingLocked}
                  className="mt-3 shrink-0 rounded-lg border border-amber-300 bg-amber-50 px-2 py-2 text-sm font-semibold text-amber-900 disabled:opacity-50"
                  onClick={()=>showHeader((unmatched[0] ?? sheets[0]).index)}>
                  {unmatched.length ? '看卷头配姓名 · '+unmatched.length+' 份未配对' : '查看卷头与姓名'}
                </button>
                <div className="mt-4 flex items-center justify-between text-xs text-slate-500">
                  <span>未配对名单（{unassignedStudents.length} 人）</span>
                  <span>勾选标记缺交</span>
                </div>

                <div className="mt-2 min-h-16 flex-1 space-y-1 overflow-y-auto rounded-xl border border-slate-200 bg-white p-2">
                  {unassignedStudents.length === 0 ? (
                    <div className="py-6 text-center text-xs text-emerald-600">全班名单已全部配对</div>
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

              </>
            )}
            </div>

            {pairingDirty && (
              <button
                type="button"
                disabled={pairingLocked}
                onClick={() => void handleSavePairing()}
                className="mt-3 w-full shrink-0 rounded-lg bg-[#0D9488] py-2 text-xs font-medium text-white hover:bg-[#0F766E] disabled:opacity-50"
              >
                保存名单配对
              </button>
            )}
          </div>
        </div>
      )}

      {/* Import & Pairing Wizard Modal (new batch & late submissions) */}
      <Modal
        open={wizardOpen}
        title={wizardLate
          ? (activeBatch ? `追加补交卷 · ${activeBatch.name}` : '追加补交卷')
          : booklet ? '导入多页学生作业' : '导入学生作业与正反面配对'}
        subtitle={wizardLate
          ? '只放补交学生卷，追加到原批次末尾。原有编号、名单配对与已批结果保持不变。'
          : booklet ? '每个 PDF 内按学生顺序连续排列，散页图片按所选顺序排列。页数不同请分批导入。' : data?.pending.duplex
            ? '单面机先扫整叠正面，再翻面续扫背面。若最后一份的背面先进纸，请勾选背面倒序。双面机请保留空白页。'
            : '单面作业可直接导入整叠 PDF 或按文件名排序的照片。'}
        widthClass="max-w-4xl"
        onClose={closeWizard}
        footer={
          <>
            {scanning && <>
              <span role="status" className="mr-auto text-sm text-teal-900">{scanMessage || '扫描中，请等进纸停止后再整理纸张。'}</span>
              <button type="button" className="rounded-lg border border-red-200 px-3 py-2 text-sm text-red-700"
                onClick={() => void api.stopScan().catch(e => setModalError(e.message))}>停止扫描</button>
            </>}
            {!wizardLate && data?.pending.active && (
              <button
                type="button"
                disabled={busy}
                onClick={async () => {
                  if (!window.confirm('清空当前未完成配对的所有页面？已导入的批次会保留。')) return;
                  setBusy(true);
                  setModalError(null);
                  try {
                    const res = await api.clearPending();
                    setData(res.batches);
                    setExpandedRow(null);
                    setImgVersion((v) => v + 1);
                    onStateChange(res.state);
                  } catch (e) {
                    setModalError((e as Error).message);
                  } finally {
                    setBusy(false);
                  }
                }}
                className="mr-auto rounded-lg border border-red-200 bg-white px-3 py-1.5 text-xs font-medium text-red-600 hover:bg-red-50"
              >
                清空草稿
              </button>
            )}
            {wizardLate && latePreview && (
              <button
                type="button"
                disabled={busy}
                onClick={() => {
                  const id = latePreview.id;
                  setLatePreview(null);
                  if (activeBatch) void api.cancelLatePreview(activeBatch.id, id).catch(() => {});
                }}
                className="mr-auto rounded-lg border border-red-200 bg-white px-3 py-1.5 text-xs font-medium text-red-600 hover:bg-red-50"
              >
                清空预览
              </button>
            )}
            <button
              type="button"
              disabled={busy}
              onClick={closeWizard}
              className="rounded-lg border border-slate-300 bg-white px-4 py-1.5 text-sm font-medium text-slate-700 hover:bg-slate-50"
            >
              关闭
            </button>
            {wizardLate ? <button
              type="button"
              disabled={busy || !latePreview}
              onClick={() => void handleLateCommit()}
              className="rounded-lg bg-[#0D9488] px-4 py-1.5 text-sm font-medium text-white hover:bg-[#0F766E] disabled:opacity-50"
            >
              {latePreview ? `确认追加 ${latePreview.count} 份` : '确认追加'}
            </button> : !booklet && <button
              type="button"
              disabled={busy || !data?.pending.front_count || incomplete}
              onClick={() => void handleCommitPending()}
              className="rounded-lg bg-[#0D9488] px-4 py-1.5 text-sm font-medium text-white hover:bg-[#0F766E] disabled:opacity-50"
            >
              已核对，完成配对并导入
            </button>}
          </>
        }
      >
        <div className="space-y-4">
          {modalError && <p role="alert" className="rounded-lg bg-red-50 px-3 py-2 text-sm text-red-700">{modalError}</p>}
          {scanning && driverHint && <p role="status" className="rounded-lg bg-teal-50 px-3 py-2 text-sm text-teal-900">{driverHint}</p>}
          {!wizardLate && <div className="grid grid-cols-2 gap-3">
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
                {classes.map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.name}
                  </option>
                ))}
              </select>
            </div>
          </div>}

          {!wizardLate && booklet && <label className="block text-sm text-slate-700">
            每份作业的模板页码（共 {data?.blank_count} 页）
            <input value={bookletPages} disabled={busy} onChange={(e)=>setBookletPages(e.target.value)}
              placeholder={'1-' + data?.blank_count} className="mx-2 rounded-lg border border-slate-200 px-3 py-1.5 text-sm"/>
            <span className="text-xs text-slate-500">按进纸顺序填写，如 1-3,5。双面连续扫描每份需偶数面。</span>
          </label>}
          <div className="space-y-2">
            <div className="flex flex-wrap items-center gap-2">
              {scanSources.map(({ mode, label }) => (
                <button key={label} type="button" className="rounded-lg border border-slate-300 px-3 py-2 text-sm disabled:opacity-40"
                  disabled={busy} onClick={() => void importPages('fronts', false, true, mode)}>
                  {label}{booklet ? '单面连续扫描' : wizardDuplex ? (wizardLate ? '单面扫描' : '扫描正面') : '单面扫描'}
                </button>
              ))}
              {(wizardDuplex || booklet) && <button type="button" className="rounded-lg border border-slate-300 px-3 py-2 text-sm disabled:opacity-40"
                disabled={busy} onClick={() => void importPages('duplex', false, true, 'feeder_duplex')}>
                输稿器{booklet ? '双面连续扫描' : '双面扫描'}
              </button>}
            </div>
            {!wizardLate && data?.pending.duplex && <div className="flex flex-wrap items-center gap-2">
              {scanSources.map(({ mode, label }) => (
                <button key={label} type="button" className="rounded-lg bg-teal-700 px-3 py-2 text-sm text-white disabled:opacity-40"
                  disabled={busy || !data.pending.front_count} onClick={() => void importPages('backs', false, true, mode)}>
                  {label} · 翻面续扫背面
                </button>
              ))}
            </div>}
            <p className="text-xs leading-5 text-slate-500">
              输稿器会连续扫描全部纸张。{scanSources.some(({mode}) => mode === 'flatbed') && '稿台每次扫描一面。'}
              {wizardLate && wizardDuplex && '双面补交卷请正、背交替放入，保留空白背面。'}
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {wizardDuplex && (
              <button
                type="button"
                disabled={busy}
                onClick={() => void importPages('duplex')}
                className="inline-flex items-center gap-1.5 rounded-lg bg-[#0E232B] px-3 py-1.5 text-xs font-medium text-white hover:bg-[#163F45] disabled:opacity-50"
              >
                <Upload className="h-3.5 w-3.5" />
                导入双面交替 PDF
              </button>
            )}
            <button
              type="button"
              disabled={busy}
              onClick={() => void importPages('fronts')}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
            >
              {booklet ? '导入多页 PDF / 连续图片' : wizardLate ? '导入 PDF / 图片' : '导入正面 PDF / 图片'}
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() => void importPages('fronts', true)}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
            >
              {booklet ? '导入多页照片（自动纠偏）' : wizardLate ? '导入照片（自动纠偏）' : '导入正面照片（自动纠偏）'}
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() => startMobileUpload()}
              className="inline-flex items-center gap-1.5 rounded-lg border border-teal-200 bg-teal-50 px-3 py-1.5 text-xs font-medium text-teal-800 hover:bg-teal-100"
            >
              <Smartphone className="h-3.5 w-3.5" />
              手机上传
            </button>
            {!wizardLate && data?.pending.duplex && (
              <>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void importPages('backs')}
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

          {wizardLate && <>
            <p className="text-sm text-slate-600">
              正面 {latePreview?.count ?? 0} 张{wizardDuplex && ' · 背面 ' + (latePreview?.count ?? 0) + ' 张'}。
              请核对实物张数，避免重张漏扫。点击缩略图可放大查看。
            </p>
            <div className="max-h-80 overflow-y-auto rounded-xl border border-slate-200">
              <table className="w-full table-fixed border-collapse text-xs">
                <thead className="sticky top-0 bg-slate-50 text-left text-slate-500">
                  <tr>
                    <th className="w-16 border-b border-slate-200 px-3 py-2">编号</th>
                    <th className="border-b border-slate-200 px-3 py-2">正面</th>
                    {wizardDuplex && <th className="border-b border-slate-200 px-3 py-2">背面</th>}
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {!latePreview?.rows.length ? (
                    <tr>
                      <td colSpan={wizardDuplex ? 3 : 2} className="px-4 py-10 text-center text-slate-400">
                        点击上方按钮导入学生卷 PDF 或照片
                      </td>
                    </tr>
                  ) : (
                    latePreview.rows.map((row, rIdx) => (
                      <tr key={rIdx}>
                        <td className="px-3 py-2 font-mono font-semibold text-slate-700">
                          {String(rIdx + 1).padStart(3, '0')}
                        </td>
                        {lateCell('fronts', rIdx, row.mapping)}
                        {wizardDuplex && lateCell('backs', rIdx, row.mapping)}
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>
            <div className="space-y-2 rounded-xl border border-slate-200 bg-slate-50/60 p-3 text-sm text-slate-700">
              <label className="flex items-center gap-2">
                <input type="checkbox" checked={lateAutoPair && Boolean(activeBatch?.classroom)}
                  disabled={busy || !activeBatch?.classroom}
                  onChange={(e) => setLateAutoPair(e.target.checked)} className="accent-[#0D9488]" />
                追加后自动识别新增补交卷的卷头并配对（仅影响新增卷）
                {!activeBatch?.classroom && <span className="text-xs text-slate-400">（需先关联班级）</span>}
              </label>
              <label className="flex items-center gap-2">
                <input type="checkbox" checked={lateAutoGrade && state.model_configured}
                  disabled={busy || !state.model_configured}
                  onChange={(e) => setLateAutoGrade(e.target.checked)} className="accent-[#0D9488]" />
                追加后自动批改新增补交卷（保留原有批改结果）
                {!state.model_configured && <span className="text-xs text-slate-400">（需先配置模型）</span>}
              </label>
            </div>
          </>}

          {!wizardLate && !booklet && data && <>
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

      {/* Mobile Upload QR Dialog */}
      {mobileMode && <div role="dialog" aria-modal="true" className="fixed inset-0 z-[60] grid place-items-center overflow-auto bg-slate-900/50 p-4">
        <div className="max-w-sm space-y-3 rounded-2xl bg-white p-6 text-center text-sm">
          <h2 className="font-bold">手机扫码上传 · {mobileMode === 'rescan' ? '补扫这一张' : mobileMode === 'late' ? '补交卷' : '学生卷'}</h2>
          <p>仅在可信局域网使用，照片明文传输。请按页序上传，双面按正、背交替。</p>
          {modalError && <p role="alert" className="rounded-lg bg-red-50 p-2 text-xs text-red-700">{modalError}</p>}
          {mobile ? <><img src={mobile.qr} alt="上传二维码" className="mx-auto h-40 w-40"/>
            <p>已收到 {mobile.count} 面</p></> : '正在准备接收…'}
          <button type="button" disabled={mobileBusy}
            onClick={() => { setMobileMode(null); setMobile(null); }}
            className="rounded-lg border border-slate-300 px-4 py-1.5 text-sm font-medium text-slate-700 hover:bg-slate-50">
            取消
          </button>
          <button type="button" disabled={mobileBusy || !mobile?.count}
            onClick={() => void handleMobileCollect()}
            className="ml-6 rounded-lg bg-[#0D9488] px-4 py-1.5 text-sm font-medium text-white hover:bg-[#0F766E] disabled:opacity-40">
            结束接收并导入
          </button>
        </div>
      </div>}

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
