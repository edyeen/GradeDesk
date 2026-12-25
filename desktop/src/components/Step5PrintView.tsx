import { useCallback, useEffect, useRef, useState } from 'react';
import {
  Archive,
  Award,
  CheckCircle2,
  Download,
  ExternalLink,
  Eye,
  FileSpreadsheet,
  FileText,
  GraduationCap,
  Printer,
  SlidersHorizontal,
} from 'lucide-react';
import { api, pickFolder, pickOpenFile, pickSaveFile, type ScanMode } from '../api';
import type { PrintState, TaskSnapshot, WorkspaceState } from '../types';
import { Modal } from './Modal';
import { ReportPreviewModal } from './ReportPreviewModal';
import { readReportPage, type ReportPage } from '../reportPreview';

interface Step5PrintViewProps {
  activeBatchId: string;
  setActiveBatchId: React.Dispatch<React.SetStateAction<string>>;
  state: WorkspaceState;
  onStateChange: (next: WorkspaceState) => void;
  onNotify: (msg: string) => void;
  onOpenEquipment: () => void;
  onOpenLearning: () => void;
}

function selectPrintNumbers(available: number[], text: string) {
  if (!text.trim()) return available;
  const picked = new Set<number>();
  for (const part of text.trim().split(/[,，]/)) {
    const m = /^\s*(\d{1,6})\s*(?:[-–]\s*(\d{1,6}))?\s*$/.exec(part);
    if (!m) return [];
    const a = Number(m[1]), b = Number(m[2] ?? m[1]);
    const group = available.filter((n) => a <= n && n <= b);
    if (b < a || group.length !== b - a + 1) return [];
    group.forEach((n) => picked.add(n));
  }
  return available.filter((n) => picked.has(n));
}

export function Step5PrintView({
  activeBatchId, setActiveBatchId,
  state,
  onStateChange,
  onNotify,
  onOpenEquipment,
  onOpenLearning,
}: Step5PrintViewProps) {
  const [data, setData] = useState<PrintState | null>(null);
  const batchId = activeBatchId, setBatchId = setActiveBatchId;
  const [numbers, setNumbers] = useState('');
  const [printNumbers, setPrintNumbers] = useState('');
  const [compensate, setCompensate] = useState(false);
  const [progress, setProgress] = useState('');
  const [exportId, setExportId] = useState('');
  const [scope, setScope] = useState<'current' | 'all' | 'selected'>('current');
  const [group, setGroup] = useState<string[]>([]);
  const reportBatch = scope === 'current' ? batchId || null : null;
  const reportGroup = scope === 'selected' ? group : undefined;
  const selected = selectPrintNumbers(data?.printable ?? [], printNumbers);
  const validRange = selected.length > 0;
  const partial = Boolean(printNumbers.trim());
  const [reverseFace, setReverseFace] = useState<Record<number, boolean>>({ 1: false, 2: false });
  const [duplexMode, setDuplexMode] = useState<'duplexlong' | 'duplexshort'>('duplexlong');
  const [duplexReverse, setDuplexReverse] = useState(false);

  // Report options
  const [blankPath, setBlankPath] = useState<string | null>(null);
  const [reportPage, setReportPage] = useState<(ReportPage & { source: string }) | null>(null);
  const needsPreview = Boolean(data?.needs_report_background || blankPath);
  useEffect(() => {
    setBlankPath(null);
    setReportPage(null);
  }, [state.project.id, state.project.revision]);
  const [repAnswers, setRepAnswers] = useState(true);
  const [repChoices,setRepChoices]=useState(false);
  const [repAttendance,setRepAttendance]=useState(false);
  const [repRates, setRepRates] = useState(true);
  const [repSummary, setRepSummary] = useState(true);
  const reportSource = JSON.stringify([state.project.id, state.project.revision, state.project.counts, state.project.paper,
    batchId, scope, reportGroup, blankPath, repAnswers, repChoices, repAttendance, repRates, repSummary]);
  useEffect(() => { setReportPage(null); }, [reportSource]);

  // Calibration modal
  const [calOpen, setCalOpen] = useState(false);
  const [calSide, setCalSide] = useState(1);
  const [fixedOrigin, setFixedOrigin] = useState(false);
  const [cropSide, setCropSide] = useState<number | null>(null);
  const [edges, setEdges] = useState(['', '', '', '']);
  const [proof, setProof] = useState<(Awaited<ReturnType<typeof api.firstSheetProof>> & {label: string}) | null>(null);
  const [zoom, setZoom] = useState(false);
  const [reframeNumbers, setReframeNumbers] = useState('');
  const [reframeSampleNo, setReframeSampleNo] = useState('');
  const [reframeInfo, setReframeInfo] = useState<{
    available: number;
    trained: string[];
    paper: [number, number];
    batch_name: string;
  } | null>(null);
  const [reframePreview, setReframePreview] = useState<string | null>(null);
  const [reframeError, setReframeError] = useState<string | null>(null);
  const [reframeScanning, setReframeScanning] = useState(false);
  const [reframeScanMessage, setReframeScanMessage] = useState('');


  // Archive modal
  const [archiveOpen, setArchiveOpen] = useState(false);
  const [archiveName, setArchiveName] = useState('');
  const [archiveDate, setArchiveDate] = useState(() => new Date().toISOString().slice(0, 10));

  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const loadId = useRef(0);
  const [loading, setLoading] = useState(false);
  const load = useCallback(async (targetBatch?: string) => {
    const current = ++loadId.current;
    setLoading(true);
    setError(null);
    try {
      const res = await api.getPrintState(targetBatch || undefined);
      if (loadId.current !== current) return;
      setData(res);
      setBatchId(res.batch_id);
      setCompensate(res.driver_reversed);
      const activeBatch = res.batches.find((b) => b.id === res.batch_id);
      if (activeBatch) setArchiveName(activeBatch.name);
    } catch (e) {
      if (loadId.current === current) setError((e as Error).message);
    } finally {
      if (loadId.current === current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load(batchId || undefined);
  }, [load, state.project.id, state.project.revision, state.devices.printer_name, state.devices.print_exe, state.devices.scanner_profile, JSON.stringify(state.marks)]);

  useEffect(() => {
    setNumbers('');
    setPrintNumbers('');
    setScope('current');
    setGroup(batchId ? [batchId] : []);
    setReverseFace({ 1: false, 2: false });
    setDuplexReverse(false);
    setProof(null);
    setCropSide(null);
  }, [batchId, state.project.id]);

  async function runAction(fn: () => Promise<void>) {
    setBusy(true);
    setError(null);
    try {
      await fn();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
      setProgress('');
      setExportId('');
    }
  }

  async function handleExportDigital(annotated: boolean) {
    if (!batchId) return;
    const label = [activeBatch?.classroom?.name, activeBatch?.name].filter(Boolean).join('_') || '作业';
    const defaultName = label.replace(/[\\/:*?\x22<>|]/g, '_') + (annotated ? '_原卷带批注.pdf' : '_扫描原卷.pdf');
    const path = await pickSaveFile('导出作业 PDF', defaultName, ['pdf']);
    if (!path) return;
    await runAction(async () => {
      setProgress('正在准备作业 PDF…');
      let task: TaskSnapshot = await api.startDigitalExport({
        batch_id: batchId,
        path,
        annotated,
        numbers: numbers.trim(),
        open_after: true,
      });
      setExportId(task.id);
      while (task.status === 'pending' || task.status === 'running') {
        setProgress(task.message || '正在生成 PDF…');
        await new Promise((resolve) => setTimeout(resolve, 400));
        task = await api.digitalExportProgress(task.id);
      }
      if (task.status === 'cancelled') {
        onNotify('已取消导出，原有文件已保留。');
        return;
      }
      if (task.status !== 'done') throw new Error(task.error || task.message || '导出未完成');
      onNotify(`已导出 PDF：${task.result?.path || path}`);
    });
  }

  function confirmPrint(label: string, reverse: boolean, duplex: boolean) {
    if (!data || !selected.length) return false;
    const order = reverse ? [...selected].reverse() : selected;
    const first = order[0], last = order[order.length - 1];
    const swapped = data.swapped.filter((n) => selected.includes(n));
    return window.confirm([
      `${label} · ${data.printer_name} · ${data.paper.join(' × ')} mm · 实际大小 100%`,
      `共 ${order.length} 张，先放 ${first} 号，最后放 ${last} 号。`,
      duplex ? '请确认打印机支持该纸型自动双面。' : compensate ? '打印机先印末页，已为单面直印反序补偿。' : '',
      data.omitted.length ? `请取出不参与套印的原纸 ${data.omitted.join('、')}。` : '',
      swapped.length ? `请将 ${swapped.join('、')} 号翻至与整叠同向。` : '',
      order.length > 1 ? '请确认本批首张已按实际大小试印，左右两端和页脚的批注均对准，双面须分别核对。' : '',
      '请核对纸张数量和进纸方向，关闭跳过空白页。确认打印吗？',
    ].filter(Boolean).join('\n'));
  }

  async function handleFaceAction(side: number, action: 'preview' | 'export' | 'print') {
    if (!batchId) return;
    let folder: string | null = null;
    if (action === 'export') {
      folder = await pickFolder('选择仅批注 PDF 输出文件夹');
      if (!folder) return;
    }
    if (action === 'print' && !data?.printer_ready) {
      onOpenEquipment();
      return;
    }
    if (action === 'print' && !confirmPrint(data?.faces.find((f) => f.side === side)?.label || '仅批注', !!reverseFace[side], false)) {
      return;
    }
    await runAction(async () => {
      const res = await api.facePdfAction({
        numbers: printNumbers.trim(),
        compensate: action === 'print' ? compensate : undefined,
        batch_id: batchId,
        side,
        action,
        folder,
        mode: 'simplex',
        reverse: Boolean(reverseFace[side]),
      });
      if (res.print) setData(res.print);
      if (res.state) onStateChange(res.state);
      onNotify(
        action === 'preview'
          ? '已打开仅批注 PDF 预览'
          : action === 'print'
            ? `已提交单面套印至 ${data?.printer_name}`
            : `已导出至 ${res.path}`,
      );
    });
  }

  async function handleDuplexAction(action: 'preview' | 'export' | 'print') {
    if (!batchId) return;
    let folder: string | null = null;
    if (action === 'export') {
      folder = await pickFolder('选择双面交错仅批注 PDF 输出文件夹');
      if (!folder) return;
    }
    if (action === 'print' && !data?.printer_ready) {
      onOpenEquipment();
      return;
    }
    const modeLabel = duplexMode === 'duplexlong' ? '长边翻页' : '短边翻页';
    if (
      action === 'print' &&
      !confirmPrint(`正背交替套印（${modeLabel}）`, duplexReverse, true)
    ) {
      return;
    }
    await runAction(async () => {
      const res = await api.duplexPdfAction({
        numbers: printNumbers.trim(),
        batch_id: batchId,
        action,
        folder,
        mode: duplexMode,
        reverse: duplexReverse,
      });
      if (res.print) setData(res.print);
      if (res.state) onStateChange(res.state);
      onNotify(
        action === 'preview'
          ? '已打开双面交错仅批注 PDF 预览'
          : action === 'print'
            ? `已提交双面交错套印（${modeLabel}）至 ${data?.printer_name}`
            : `已导出双面交错 PDF 至 ${res.path}`,
      );
    });
  }

  async function handleConfirmJob(jobId: string) {
    await runAction(async () => {
      const res = await api.confirmPrintJob(jobId);
      setData(res.print);
      onStateChange(res.state);
      onNotify('已标记本次套印为「教师确认完成」');
    });
  }

  async function chooseReportBlank() {
    await runAction(async () => {
      const file = await pickOpenFile('仅用于讲评的同版空白稿，多页请选择 PDF', ['pdf', 'jpg', 'jpeg', 'png']);
      if (file) {
        setReportPage(null);
        setBlankPath(file);
      }
    });
  }

  async function handleStatReport(requested: 'preview' | 'export' | 'print', confirmedId?: string) {
    const action = needsPreview && !confirmedId ? 'preview' : requested;
    if (action === 'print' && !window.confirm(`确认用白纸打印讲评卷至 ${data?.printer_name}？`)) return;
    let path: string | null = null;
    if (action === 'export') {
      const label = scope === 'current' ? [activeBatch?.classroom?.name, activeBatch?.name].filter(Boolean).join('_') : '多批次';
      path = await pickSaveFile('导出全班讲评卷 PDF', (label || '作业').replace(/[\/:*?"<>|]/g, '_') + '_讲评卷.pdf', ['pdf']);
      if (!path) return;
    }
    await runAction(async () => {
      setProgress(action === 'preview' && needsPreview ? '正在准备讲评卷预览…' : '正在生成讲评卷…');
      setReportPage(null);
      const res = await api.statReport({
        blank_path: blankPath, preview_id: confirmedId,
        batch_id: reportBatch, batch_ids: reportGroup,
        action, path, answers: repAnswers, rates: repRates, choices: repChoices,
        attendance: repAttendance, summary: repSummary,
      });
      if (action === 'preview' && (needsPreview || res.detail.preview_id)) {
        setReportPage({ ...readReportPage(res.detail), source: reportSource });
        return;
      }
      onNotify(action === 'preview' ? '已打开讲评卷预览' : action === 'print' ? '讲评卷已发送打印' : `已导出：${res.path}`);
    });
  }

  const [scoreAction,setScoreAction] = useState<'preview'|'export'|'print'|null>(null);
  const [scoreTitle,setScoreTitle] = useState('');
  function askTitle(action:'preview'|'export'|'print') {
    setScoreTitle(activeBatch?.name || '');
    setScoreAction(action);
  }
  async function previewProof(side: number, reverse: boolean) {
    if (!validRange) return;
    const first = selected[reverse ? selected.length - 1 : 0];
    await runAction(async () => {
      const result = await api.firstSheetProof(batchId, side, String(first), reverse);
      setZoom(false);
      setProof({...result, label: data?.faces.find(f => f.side === side)?.label || '第 ' + side + ' 面'});
    });
  }

  useEffect(() => {
    if (!calOpen || !batchId) return;
    let alive = true;
    setReframeError(null);
    void api.paperSetup('reframe_info', calSide, batchId).then((res) => {
      if (alive) setReframeInfo({
        available: res.available ?? 0,
        trained: res.trained ?? [],
        paper: res.paper ?? [210, 297],
        batch_name: res.batch_name ?? '',
      });
    }).catch((e: unknown) => {
      if (alive) setReframeError((e as Error).message);
    });
    return () => { alive = false; };
  }, [calOpen, calSide, batchId]);

  async function setupPaper(action: string, side = calSide, crop?: number[]) {
    await runAction(async () => {
      const res = await api.paperSetup(action, side, batchId || '', null, crop,
        action === 'student' ? printNumbers.trim() : '', !!crop && fixedOrigin);
      if (res.print) setData(res.print);
      if (res.state) onStateChange(res.state);
      setCalOpen(false);
      setCropSide(null);
      setReframeError(null);
      onNotify(res.message || '已更新套印校准');
    });
  }

  useEffect(() => {
    if (!reframeScanning) { setReframeScanMessage(''); return; }
    let active = true;
    const poll = () => void api.scanStatus().then((r) => {
      if (active) setReframeScanMessage(r.message || '');
    }).catch(() => {});
    poll();
    const timer = setInterval(poll, 800);
    return () => { active = false; clearInterval(timer); };
  }, [reframeScanning]);

  async function runReframe(
    mode: 'preview' | 'apply' | 'reset',
    opts?: { path?: string; sample_no?: string; scan?: boolean; scan_mode?: ScanMode },
  ) {
    if (!batchId || busy) return;
    if (!reframeNumbers.trim()) {
      setReframeError('请先填写要校准的原纸编号，例如 004-020 或 004,006-020。');
      return;
    }
    setBusy(true);
    setReframeScanning(Boolean(opts?.scan));
    setReframeError(null);
    try {
      const res = await api.paperSetup(
        mode === 'reset' ? 'reframe_reset' : mode === 'apply' ? 'reframe_apply' : 'reframe_preview',
        calSide,
        batchId,
        opts?.path ?? null,
        undefined,
        reframeNumbers,
        false,
        {
          sample_no: opts?.sample_no ?? reframeSampleNo,
          scan: opts?.scan,
          scan_mode: opts?.scan_mode,
        },
      );
      if (mode === 'preview') {
        setReframePreview(res.preview ?? null);
        onNotify(`已生成样张预览，请核对蓝色轮廓后点「应用校准（${res.numbers?.length ?? 0} 张）」`);
      } else {
        setReframePreview(null);
        if (res.print) setData(res.print);
        if (res.state) onStateChange(res.state);
        onNotify(res.message || '已更新套印位置');
        const info = await api.paperSetup('reframe_info', calSide, batchId);
        setReframeInfo({
          available: info.available ?? 0,
          trained: info.trained ?? [],
          paper: info.paper ?? [210, 297],
          batch_name: info.batch_name ?? '',
        });
      }
    } catch (e) {
      setReframeError((e as Error).message);
    } finally {
      setBusy(false);
      setReframeScanning(false);
    }
  }
  async function handleScorecard(action: 'preview' | 'export' | 'print') {
    if (!batchId) return;
    let path: string | null = null;
    if (action === 'export') {
      path = await pickSaveFile('导出班级成绩单 PDF', scoreTitle.trim().replace(/[\\/:*?\x22<>|]/g,'_')+'成绩单.pdf', ['pdf']);
      if (!path) return;
    }
    await runAction(async () => {
      const res = await api.scorecard({ batch_id: batchId, action, path, title: scoreTitle.trim() });
      setScoreAction(null);
      onNotify(action === 'preview' ? '已打开成绩单预览' : action === 'print' ? '成绩单已发送打印' : `已导出：${res.path}`);
    });
  }

  async function handleExportCsv() {
    const path = await pickSaveFile('导出整份试题统计 CSV', '整份试题汇总.csv', ['csv']);
    if (!path) return;
    await runAction(async () => {
      const res = await api.exportStatsCsv(reportBatch, path, reportGroup);
      onNotify(`已导出统计 CSV：${res.path}`);
    });
  }

  async function handleArchiveLearning() {
    if (!batchId) return;
    await runAction(async () => {
      const res = await api.archiveLearning(batchId, archiveName, archiveDate);
      setArchiveOpen(false);
      onNotify(
        `已归档 ${res.saved_rows} 条做题记录到班级学情库${res.unbound ? `（跳过未配对 ${res.unbound} 份）` : ''}`,
      );
    });
  }

  const stats = data?.stats ?? null;
  const activeBatch = data?.batches.find((b) => b.id === batchId);

  return (
    <div className="flex h-full flex-col overflow-hidden">
      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-200 bg-white px-5 py-3">
        <div className="flex flex-wrap items-center gap-3">
          <h1 className="text-base font-bold text-slate-900">5 · 打印、导出与讲评</h1>
          {data && data.batches.length > 0 && (
            <select
              value={batchId}
              disabled={busy}
              onChange={(e) => void load(e.target.value)}
              className="rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-sm font-medium text-slate-800 outline-none focus:border-teal-500"
            >
              {data.batches.map((b) => (
                <option key={b.id} value={b.id}>
                  {b.name}{b.classroom ? ` · ${b.classroom.name}` : ''}
                </option>
              ))}
            </select>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={() => {setCalSide(1); setCalOpen(true);}}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
          >
            <SlidersHorizontal className="h-3.5 w-3.5 text-teal-600" />
            纸张与套印校准
          </button>
          <button
            type="button"
            onClick={onOpenEquipment}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
          >
            <Printer className="h-3.5 w-3.5 text-slate-500" />
            {data?.printer_ready ? `打印机：${data.printer_name}` : '配置本机打印机'}
          </button>
          <button
            type="button"
            onClick={onOpenLearning}
            className="inline-flex items-center gap-1.5 rounded-lg bg-[#0E232B] px-3.5 py-1.5 text-xs font-medium text-white hover:bg-[#163F45]"
          >
            <GraduationCap className="h-3.5 w-3.5" />
            班级与个人学情
          </button>
        </div>
      </div>

      <div className="flex min-h-0 flex-1 flex-col gap-5 overflow-auto px-7 py-6">
      <div className="mx-auto flex w-full max-w-6xl flex-col gap-5">
      {error && (
        <div role="alert" className="sticky top-0 z-10 rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700">{error}</div>
      )}
      {busy && <div role="status" className="sticky top-0 z-10 rounded-lg bg-teal-50 px-4 py-2 text-sm text-teal-900">
        {progress || '正在处理，请稍候…'}
        {exportId && <button type="button" className="ml-3 rounded border px-2 py-1" onClick={() => {
          void api.cancelTask(exportId).then(() => setExportId('')).catch((e) => setError((e as Error).message));
        }}>取消导出</button>}
      </div>}

      {/* Class Statistics Overview */}
      {stats && (
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
          <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-2xs">
            <div className="text-xs text-slate-500">本批有效作业</div>
            <div className="mt-1 text-2xl font-bold text-slate-900">{stats.papers} 份</div>
            <div className="mt-0.5 text-[11px] text-slate-400">
              已完成复核 {stats.complete} 份{stats.pending ? ` · 待核对 ${stats.pending} 份` : ''}
            </div>
          </div>
          <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-2xs">
            <div className="text-xs text-slate-500">全班平均分</div>
            <div className="mt-1 text-2xl font-bold text-teal-700">
              {stats.average !== null ? `${stats.average} 分` : '—'}
            </div>
            <div className="mt-0.5 text-[11px] text-slate-400">满分 {stats.items.length} 分</div>
          </div>
          <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-2xs">
            <div className="text-xs text-slate-500">平均正确率</div>
            <div className="mt-1 text-2xl font-bold text-slate-900">
              {stats.mean_rate !== null ? `${(stats.mean_rate * 100).toFixed(1)}%` : '—'}
            </div>
            <div className="mt-0.5 text-[11px] text-slate-400">按已全部核对试卷计算</div>
          </div>
          <div className="rounded-2xl border border-slate-200 bg-white p-4 shadow-2xs">
            <div className="text-xs text-slate-500">当前输出纸型</div>
            <div className="mt-1 text-2xl font-bold font-mono text-slate-900">
              {data?.paper[0]}×{data?.paper[1]}
            </div>
            <div className="mt-0.5 text-[11px] text-slate-400">单位 mm · 实际大小 100%</div>
          </div>
        </div>
      )}

      {/* Main Cards Grid */}
      <div className="grid grid-cols-1 gap-5 lg:grid-cols-2">
        {/* Card 1: Digital PDF Export */}
        <div className="flex flex-col justify-between rounded-2xl border border-slate-200 bg-white p-5 shadow-2xs">
          <div>
            <div className="flex items-center gap-2 text-base font-semibold text-slate-900">
              <FileText className="h-4 w-4 text-teal-600" />
              导出电子作业 PDF（带原卷）
            </div>
            <p className="mt-1 text-xs leading-relaxed text-slate-500">
              适合电脑查看、发给家长或白纸重印。请勿把带原卷 PDF 套印到学生原纸上。
            </p>
            <div className="mt-4">
              <label className="mb-1 block text-xs font-medium text-slate-600">
                纸张编号范围（留空导出整批，单份填 3，多份填 1,3-5）
              </label>
              <input
                type="text"
                value={numbers}
                onChange={(e) => setNumbers(e.target.value)}
                placeholder="留空导出全部有效试卷"
                className="w-full rounded-lg border border-slate-200 px-3 py-1.5 text-sm outline-none focus:border-teal-500"
              />
            </div>
          </div>
          <div className="mt-5 flex flex-wrap gap-2.5">
            <button
              type="button"
              disabled={busy || loading || !batchId}
              onClick={() => void handleExportDigital(true)}
              className="inline-flex items-center gap-1.5 rounded-lg bg-[#0D9488] px-4 py-2 text-sm font-medium text-white hover:bg-[#0F766E] disabled:opacity-50"
            >
              <Download className="h-4 w-4" />
              导出原卷 + 红笔批注
            </button>
            <button
              type="button"
              disabled={busy || loading || !batchId}
              onClick={() => void handleExportDigital(false)}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-4 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
            >
              导出纯扫描原卷
            </button>
          </div>
        </div>

        {/* Card 2: Overlay Printing on Original Papers */}
        <div className="flex flex-col justify-between rounded-2xl border border-slate-200 bg-white p-5 shadow-2xs">
          <div>
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2 text-base font-semibold text-slate-900">
                <Printer className="h-4 w-4 text-teal-600" />
                原纸套印（仅红色批注）
              </div>
              <span className="rounded-md bg-slate-100 px-2 py-0.5 text-[11px] font-medium text-slate-600">
                {activeBatch?.duplex ? '双面作业' : '单面作业'}
              </span>
            </div>
            <p className="mt-1 text-xs text-slate-500">
              首次使用此纸型请到「设备与纸张」校准，正反面共用。请在复印件上按实际大小试印一张。
            </p>
            {data && (
              <fieldset disabled={busy} className="mt-3 space-y-2 text-xs text-slate-700">
                <label className="block font-medium" htmlFor="print-sheets">套印原纸编号（卡纸后可填 8-37 续打，留空为整批）</label>
                <div className="flex flex-wrap items-center gap-2">
                  <input id="print-sheets" value={printNumbers} onChange={(e) => setPrintNumbers(e.target.value)}
                    placeholder="例如 1,3-5" className="min-w-0 flex-1 rounded-lg border border-slate-200 px-2 py-1.5" />
                  <button type="button" disabled={!data.printable.length} onClick={() => setPrintNumbers(String(data.printable[0]))}
                    className="rounded-lg bg-teal-50 px-2 py-1.5 font-medium text-teal-800">仅选首张试印</button>
                  <button type="button" className="rounded-lg border px-2 py-1.5" disabled={!data.printable.length} onClick={() => setPrintNumbers(data.printable.join(','))}>全部</button>
                </div>
                {validRange ? <p>已选 {selected.length} 张 · {selected.slice(0, 6).join('、')}{selected.length > 6 ? '…' + selected[selected.length - 1] : ''} 号，按原纸编号排序</p>
                  : partial && <p className="text-red-700">请检查编号。已移除或不参与套印的原纸请分段跳过。</p>}
                {data.omitted.length > 0 && <p className="text-amber-800">请取出 {data.omitted.join('、')} 号原纸。</p>}
                {data.swapped.length > 0 && <p className="text-amber-800">扫描时正背面放反，请将 {data.swapped.join('、')} 号翻至与整叠同向。</p>}
                {activeBatch?.duplex && <p>手动翻面时核对纸叠首号。末号先进纸就勾选背面「逆序输出」。</p>}
                <label className="flex items-center gap-1.5">
                  <input type="checkbox" checked={compensate} onChange={(e) => setCompensate(e.target.checked)} className="accent-teal-600" />
                  打印机先印末页，单面直印自动反序补偿（不影响导出）
                </label>
              </fieldset>
            )}

            {activeBatch?.duplex && (() => {
              const face1 = data?.faces.find((f) => f.side === 1);
              const face2 = data?.faces.find((f) => f.side === 2);
              const duplexReady = !loading && validRange && (partial || Boolean(face1?.ready && face2?.ready && face1.count === face2.count));
              return (
                <div className="mt-4 rounded-xl border border-teal-200 bg-teal-50/50 p-3.5">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div>
                      <span className="text-sm font-semibold text-teal-950">双面交错套印（正背交替）</span>
                      <span className="ml-2 text-xs text-teal-700">
                        {duplexReady
                          ? `${selected.length} 份（共 ${selected.length * 2} 页，按正1→背1→正2→背2 交错）`
                          : '需正反两面均就绪且份数一致'}
                      </span>
                    </div>
                    <div className="flex items-center gap-3">
                      <select
                        value={duplexMode}
                        onChange={(e) => setDuplexMode(e.target.value as 'duplexlong' | 'duplexshort')}
                        className="rounded-md border border-teal-200 bg-white px-2 py-1 text-xs text-slate-700"
                      >
                        <option value="duplexlong">长边翻页</option>
                        <option value="duplexshort">短边翻页</option>
                      </select>
                      <label className="flex cursor-pointer items-center gap-1.5 text-xs text-slate-600">
                        <input
                          type="checkbox"
                          checked={duplexReverse}
                          onChange={(e) => setDuplexReverse(e.target.checked)}
                          className="accent-[#0D9488]"
                        />
                        逆序
                      </label>
                    </div>
                  </div>
                  <div className="mt-2.5 flex flex-wrap gap-2">
                    {[1, 2].map(side => <button key={side} type="button" disabled={busy || !validRange || loading}
                      className="rounded-lg border border-teal-200 bg-white px-2.5 py-1.5 text-xs text-teal-900 disabled:opacity-40"
                      onClick={() => void previewProof(side, duplexReverse)}>
                      双面首张叠图 · {side === 1 ? '正面' : '背面'}
                    </button>)}
                    <button
                      type="button"
                      disabled={busy || !duplexReady}
                      onClick={() => void handleDuplexAction('preview')}
                      className="inline-flex items-center gap-1 rounded-lg border border-teal-200 bg-white px-2.5 py-1.5 text-xs font-medium text-teal-900 hover:bg-teal-50 disabled:opacity-40"
                    >
                      <Eye className="h-3.5 w-3.5" />
                      预览双面交错 PDF
                    </button>
                    <button
                      type="button"
                      disabled={busy || !duplexReady}
                      onClick={() => void handleDuplexAction('export')}
                      className="inline-flex items-center gap-1 rounded-lg border border-teal-200 bg-white px-2.5 py-1.5 text-xs font-medium text-teal-900 hover:bg-teal-50 disabled:opacity-40"
                    >
                      <Download className="h-3.5 w-3.5" />
                      导出双面 PDF
                    </button>
                    <button
                      type="button"
                      disabled={busy || !duplexReady}
                      onClick={() => void handleDuplexAction('print')}
                      className="inline-flex items-center gap-1 rounded-lg bg-[#0D9488] px-3 py-1.5 text-xs font-medium text-white hover:bg-[#0F766E] disabled:opacity-40"
                    >
                      <Printer className="h-3.5 w-3.5" />
                      直接双面套印
                    </button>
                  </div>
                </div>
              );
            })()}

            <div className="mt-4 space-y-3">
              {!data?.faces.length ? (
                <div className="rounded-xl border border-dashed border-slate-200 py-6 text-center text-xs text-slate-400">
                  暂无可输出的批次面
                </div>
              ) : (
                data.faces.map((face) => (
                  <div
                    key={face.side}
                    className="rounded-xl border border-slate-200 bg-slate-50/70 p-3.5"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div>
                        <span className="text-sm font-semibold text-slate-900">{face.label}</span>
                        <span className="ml-2 text-xs text-slate-500">
                          {partial && validRange ? `已选 ${selected.length} 张，输出前核对所选原纸` : face.ready ? `${face.count} 张已就绪` : face.reason || '需先完成核对'}
                        </span>
                      </div>
                      <label className="flex cursor-pointer items-center gap-1.5 text-xs text-slate-600">
                        <input
                          type="checkbox"
                          checked={Boolean(reverseFace[face.side])}
                          onChange={(e) =>
                            setReverseFace((prev) => ({ ...prev, [face.side]: e.target.checked }))
                          }
                          className="accent-[#0D9488]"
                        />
                        逆序输出
                      </label>
                    </div>
                    <div className="mt-2 flex flex-wrap items-center gap-2 text-xs">
                      <button type="button" disabled={busy || loading || !batchId || !validRange}
                        className="rounded-lg border border-teal-300 bg-white px-2.5 py-1.5 font-medium text-teal-800 disabled:opacity-40"
                        onClick={() => void setupPaper('student',face.side)}>
                        按学生原卷重新定位
                      </button>
                      <button type="button" disabled={busy || loading || !validRange}
                        className="rounded-lg border border-teal-300 bg-white px-2.5 py-1.5 font-medium text-teal-800 disabled:opacity-40"
                        onClick={() => {setError(null); setEdges(['', '', '', '']); setFixedOrigin(false); setCropSide(face.side);}}>
                        裁边补偿
                      </button>
                      <span className="text-slate-600">
                        {face.student_scan ? '已按学生原卷逐张定位，请先试印首张。' : '缩印请重新定位。扫描裁边时须实测四边，无法确定请保留全边重扫。只调整所选原纸的这一面。'}
                      </span>
                    </div>
                    <div className="mt-2.5 flex flex-wrap gap-2">
                      <button type="button" disabled={busy || loading || !validRange}
                        onClick={() => void previewProof(face.side, !!reverseFace[face.side])}
                        className="rounded-lg border border-teal-300 bg-white px-2.5 py-1.5 text-xs font-medium text-teal-800 disabled:opacity-40">
                        首张叠图校版
                      </button>
                      <button
                        type="button"
                        disabled={busy || loading || !validRange || (!partial && !face.ready)}
                        onClick={() => void handleFaceAction(face.side, 'preview')}
                        className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-40"
                      >
                        <Eye className="h-3.5 w-3.5" />
                        预览仅批注 PDF
                      </button>
                      <button
                        type="button"
                        disabled={busy || loading || !validRange || (!partial && !face.ready)}
                        onClick={() => void handleFaceAction(face.side, 'export')}
                        className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-40"
                      >
                        <Download className="h-3.5 w-3.5" />
                        导出 PDF + 清单
                      </button>
                      <button
                        type="button"
                        disabled={busy || loading || !validRange || (!partial && !face.ready)}
                        onClick={() => void handleFaceAction(face.side, 'print')}
                        className="inline-flex items-center gap-1 rounded-lg bg-[#0E232B] px-3 py-1.5 text-xs font-medium text-white hover:bg-[#163F45] disabled:opacity-40"
                      >
                        <Printer className="h-3.5 w-3.5" />
                        单面套印
                      </button>
                    </div>
                  </div>
                ))
              )}
            </div>
          </div>
        </div>
      </div>

      {/* Card 3: Class Report, Scorecard & Learning Archive */}
      <div className="grid grid-cols-1 gap-5 lg:grid-cols-2">
        <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-2xs">
          <div className="flex items-center gap-2 text-base font-semibold text-slate-900">
            <Award className="h-4 w-4 text-teal-600" />
            全班讲评卷、成绩单与统计表
          </div>
          <label className="mt-3 flex flex-wrap items-center gap-2 text-xs text-slate-700">
            讲评卷与统计 CSV 范围
            <select value={scope} disabled={busy} onChange={(e) => setScope(e.target.value as typeof scope)} className="rounded-lg border border-slate-200 p-1.5">
              <option value="current">当前批次</option>
              <option value="all">全部批次</option>
              <option value="selected">自选多个批次合并统计</option>
            </select>
          </label>
          {scope === 'selected' && <fieldset disabled={busy} className="mt-2 max-h-28 space-y-1 overflow-auto rounded-lg bg-slate-50 p-2 text-xs">
            {data?.batches.map((b) => <label key={b.id} className="flex items-center gap-2">
              <input type="checkbox" checked={group.includes(b.id)} className="accent-teal-600"
                onChange={(e) => setGroup(e.target.checked ? [...group, b.id] : group.filter((id) => id !== b.id))} />
              {b.name}{b.classroom ? ' · ' + b.classroom.name : ''}
            </label>)}
            {!group.length && <p className="text-amber-800">请选择至少一个批次。</p>}
          </fieldset>}
          <div className="mt-3 rounded-lg bg-slate-50 px-3 py-2 text-xs text-slate-700">
            <div className="flex flex-wrap items-center gap-2">
              <strong>讲评底图</strong>
              <span className="break-all">{blankPath ? blankPath.split(/[\\/]/).pop() : data?.needs_report_background ? '学生卷合成底图' : '使用现有空白试题'}</span>
              <button type="button" disabled={busy} className="font-medium text-teal-800 underline"
                onClick={() => void chooseReportBlank()}>另选空白 PDF 或图片</button>
              {blankPath && <button type="button" disabled={busy} onClick={() => setBlankPath(null)}>恢复自动</button>}
            </div>
            <p className="mt-1 leading-relaxed text-slate-600">
              {blankPath ? '自动核对空白稿页数和位置，不改变批改结果。' : data?.needs_report_background ?
                '合成底图可能保留相似笔迹。样卷不足或有残留时，请另选同版空白稿，不影响批改。' : '另选底图仅用于讲评，不影响批改。'}
              {needsPreview && '每次导出或打印前，请逐页核对卷头和作答区。'}
            </p>
          </div>
          <fieldset disabled={busy} className="mt-3 flex flex-wrap gap-4 text-xs text-slate-700">
            <button type="button" className="font-medium text-teal-800" onClick={() => {setRepAnswers(true);setRepRates(true);setRepChoices(true);setRepAttendance(true);setRepSummary(true);}}>五项全选</button>
            <label className="flex cursor-pointer items-center gap-1.5">
              <input type="checkbox" checked={repAnswers} onChange={(e) => setRepAnswers(e.target.checked)} className="accent-[#0D9488]" />
              印参考答案
            </label>
            <label className="flex cursor-pointer items-center gap-1.5">
              <input type="checkbox" checked={repRates} onChange={(e) => setRepRates(e.target.checked)} className="accent-[#0D9488]" />
              印逐题正确率
            </label>
            <label className="flex items-center gap-1.5">
              <input type="checkbox" checked={repChoices} onChange={e=>setRepChoices(e.target.checked)} className="accent-teal-600"/>在每个选项前印选择人数
            </label>
            <label className="flex items-center gap-1.5">
              <input type="checkbox" checked={repAttendance} onChange={e=>setRepAttendance(e.target.checked)} className="accent-teal-600"/>印未交名单
            </label>
            <label className="flex cursor-pointer items-center gap-1.5">
              <input type="checkbox" checked={repSummary} onChange={(e) => setRepSummary(e.target.checked)} className="accent-[#0D9488]" />
              角落印总分汇总
            </label>
          </fieldset>
          {repAttendance && <p className="mt-2 text-xs text-amber-800">未交名单可能含姓名，公开讲评前请取消勾选。</p>}
          <div className="mt-4 flex flex-wrap gap-2">
            <button
              type="button"
              disabled={busy || reportGroup?.length === 0}
              onClick={() => void handleStatReport('preview')}
              className="inline-flex items-center gap-1 rounded-lg bg-[#0E232B] px-3 py-1.5 text-xs font-medium text-white hover:bg-[#163F45]"
            >
              <Eye className="h-3.5 w-3.5" />
              预览讲评卷
            </button>
            <button
              type="button"
              disabled={busy || reportGroup?.length === 0}
              onClick={() => void handleStatReport('export')}
              className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
            >
              导出讲评卷 PDF
            </button>
            <button type="button" disabled={busy || !data?.printer_ready || reportGroup?.length === 0}
              className="rounded-lg border border-slate-200 px-3 py-1.5 text-xs disabled:opacity-40"
              onClick={() => void handleStatReport('print')}>打印讲评卷</button>
            <button
              type="button"
              disabled={busy || !activeBatch?.classroom}
              onClick={() => askTitle('preview')}
              className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-40"
            >
              预览成绩单
            </button>
            <button
              type="button"
              disabled={busy || !activeBatch?.classroom}
              onClick={() => askTitle('export')}
              className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-40"
            >
              导出成绩单 PDF
            </button>
            <button type="button" disabled={busy || !activeBatch?.classroom || !data?.printer_ready}
              className="rounded-lg border px-3 py-1.5 text-xs disabled:opacity-40" onClick={()=>askTitle('print')}>
              打印成绩单
            </button>
            <button
              type="button"
              disabled={busy || reportGroup?.length === 0}
              onClick={() => void handleExportCsv()}
              className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
            >
              <FileSpreadsheet className="h-3.5 w-3.5 text-teal-600" />
              导出统计 CSV
            </button>
          </div>
        </div>

        {/* Archive & Print Job History */}
        <div className="flex flex-col justify-between rounded-2xl border border-slate-200 bg-white p-5 shadow-2xs">
          <div>
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2 text-base font-semibold text-slate-900">
                <Archive className="h-4 w-4 text-teal-600" />
                学情归档与套印记录
              </div>
              <button
                type="button"
                disabled={busy || !activeBatch?.classroom}
                onClick={() => setArchiveOpen(true)}
                className="inline-flex items-center gap-1.5 rounded-lg bg-[#0D9488] px-3 py-1.5 text-xs font-medium text-white hover:bg-[#0F766E] disabled:opacity-40"
              >
                <Archive className="h-3.5 w-3.5" />
                归档到班级学情库
              </button>
            </div>
            <p className="mt-1 text-xs text-slate-500">
              {activeBatch?.classroom
                ? `当前关联班级：${activeBatch.classroom.name}。核对名单与疑点后可一键归档，用于纵向追踪错因。`
                : '本批次尚未关联班级，请先在第 3 步关联班级后再归档或生成成绩单。'}
            </p>

            {data && data.jobs.length > 0 && (
              <div className="mt-3 max-h-36 space-y-1.5 overflow-y-auto">
                {data.jobs.map((job) => (
                  <div
                    key={job.id}
                    className="flex items-center justify-between rounded-lg border border-slate-100 bg-slate-50 px-3 py-2 text-xs"
                  >
                    <div className="min-w-0 pr-2">
                      <span className="font-medium text-slate-800">
                        {job.side === 0 ? '双面交错' : data.faces.find((f) => f.side === job.side)?.label || `第 ${job.side} 页`}
                        {job.numbers && ` · 原纸 ${job.numbers}`}{job.compensated && ' · 已反序补偿'}
                      </span>
                      <span className={`ml-2 ${job.stale ? 'text-amber-700' : 'text-slate-500'}`}>
                        {job.stale ? (job.stale_reason || '需重新打印') : job.status}
                      </span>
                    </div>
                    <div className="flex shrink-0 items-center gap-1.5">
                      <button
                        type="button"
                        onClick={() => void api.openPath(job.path).catch(() => undefined)}
                        className="rounded p-1 text-slate-400 hover:bg-white hover:text-slate-700"
                        title="打开文件"
                      >
                        <ExternalLink className="h-3.5 w-3.5" />
                      </button>
                      {job.stale ? (
                        <span className="rounded bg-amber-100 px-1.5 py-0.5 text-[10px] font-medium text-amber-800">
                          历史记录
                        </span>
                      ) : job.status !== '教师确认完成' ? (
                        <button
                          type="button"
                          onClick={() => void handleConfirmJob(job.id)}
                          className="rounded-md bg-emerald-600 px-2 py-0.5 text-[11px] font-medium text-white hover:bg-emerald-700"
                        >
                          确认完成
                        </button>
                      ) : (
                        <CheckCircle2 className="h-4 w-4 text-emerald-600" />
                      )}
                    </div>
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      </div>

      {/* Per-Question Correct Rate Table */}
      {stats && stats.items.length > 0 && (
        <div className="overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-2xs">
          <div className="border-b border-slate-100 px-5 py-3 text-sm font-semibold text-slate-900">
            逐题正确率分布（共 {stats.items.length} 题）
          </div>
          <div className="max-h-72 overflow-y-auto">
            <table className="w-full border-collapse text-xs">
              <thead className="sticky top-0 bg-slate-50 text-left text-slate-500">
                <tr>
                  <th className="border-b border-slate-200 px-4 py-2">题号</th>
                  <th className="border-b border-slate-200 px-3 py-2">题型</th>
                  <th className="border-b border-slate-200 px-3 py-2 text-right">对 / 半对 / 错</th>
                  <th className="border-b border-slate-200 px-4 py-2">正确率</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-100">
                {stats.items.map((it) => {
                  const pct = it.rate !== null ? Math.round(it.rate * 100) : null;
                  return (
                    <tr key={it.id} className="hover:bg-slate-50/70">
                      <td className="px-4 py-2 font-medium text-slate-800">{it.label}</td>
                      <td className="px-3 py-2 text-slate-500">{it.type || '—'}</td>
                      <td className="px-3 py-2 text-right font-mono">
                        <span className="text-emerald-700">{it.correct}</span> /{' '}
                        <span className="text-amber-700">{it.partial}</span> /{' '}
                        <span className="text-red-600">{it.wrong}</span>
                      </td>
                      <td className="w-56 px-4 py-2">
                        {pct !== null ? (
                          <div className="flex items-center gap-2">
                            <div className="h-2 flex-1 overflow-hidden rounded-full bg-slate-100">
                              <div
                                className={`h-full rounded-full ${
                                  pct >= 80 ? 'bg-emerald-500' : pct >= 60 ? 'bg-amber-500' : 'bg-red-500'
                                }`}
                                style={{ width: `${pct}%` }}
                              />
                            </div>
                            <span className="w-10 text-right font-mono font-semibold text-slate-700">{pct}%</span>
                          </div>
                        ) : (
                          <span className="text-slate-400">—</span>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {reportPage?.source === reportSource && (
        <ReportPreviewModal key={reportPage.id} page={reportPage} busy={busy} attendance={repAttendance}
          printerReady={!!data?.printer_ready} onClose={() => setReportPage(null)}
          onChooseBlank={() => void chooseReportBlank()}
          onConfirm={(action, id) => void handleStatReport(action, id)} />
      )}
      <Modal open={!!scoreAction} title="确认成绩单上的作业名称" onClose={()=>setScoreAction(null)}
        footer={<button disabled={busy || !scoreTitle.trim()} className="rounded-lg bg-teal-600 px-4 py-2 text-white disabled:opacity-40"
          onClick={()=>scoreAction && void handleScorecard(scoreAction)}>
          {scoreAction==='print'?'确认打印':scoreAction==='export'?'确认导出':'确认预览'}</button>}>
        <label>作业名称（可修改）<input className="my-3 w-full rounded border p-2" maxLength={48}
          value={scoreTitle} onChange={e=>setScoreTitle(e.target.value)} /></label>
        <button className="text-sm text-teal-700" onClick={()=>setScoreTitle(activeBatch?.name || '')}>使用批次名</button>
      </Modal>
      <Modal open={cropSide !== null} title={'裁边补偿 · ' + data?.faces.find(f => f.side === cropSide)?.label}
        onClose={() => setCropSide(null)}
        footer={<button disabled={busy || !validRange || edges.slice(0,fixedOrigin ? 2 : 4).some(v => !v.trim() || !Number.isFinite(+v) || Math.abs(+v) > 8)}
          className="rounded-lg bg-teal-700 px-4 py-2 text-sm text-white disabled:opacity-40"
          onClick={() => cropSide && void setupPaper('student',cropSide,edges.slice(0,fixedOrigin ? 2 : 4).map(Number))}>
          确认所选 {selected.length} 张{fixedOrigin ? '左上进纸边相同' : '裁边相同'}并重新定位</button>}>
        <div className="space-y-3 text-sm">
          <p>{data?.paper.join(' × ')} mm · {partial ? '原纸 ' + printNumbers : '本批全部可印原纸'}。进纸边不同时请按原纸编号分组。</p>
          <label className="flex items-center gap-2"><input type="checkbox" checked={fixedOrigin}
            onChange={e => {setFixedOrigin(e.target.checked); setError(null);}} />按同一进纸边逐张适配</label>
          {fixedOrigin && <p>仅限左边和上边固定的扫描件。填写这两边的实测值，按每张扫描尺寸计算右边和下边。居中裁切请取消勾选。</p>}
          <p>对照同印次完整纸面，按扫描图方向填写每边裁掉的毫米数。未裁填 0，多扫的边填负数，每边最多 8 mm。请勿猜测或均分差值。</p>
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
            {['左','上','右','下'].slice(0,fixedOrigin ? 2 : 4).map((name,i) => <label key={name}>{name}边（mm）
              <input type="number" step="0.01" min="-8" max="8" className="mt-1 w-full rounded border p-2"
                value={edges[i]} onChange={e => setEdges(edges.map((v,j) => j === i ? e.target.value : v))} />
            </label>)}
          </div>
          <p className="text-amber-800">题区缺失或纸边位置不明，请关闭自动裁边并重扫。补偿后请查看首张叠图，再用复印件试印。</p>
          {error && <p role="alert" className="text-red-700">{error}</p>}
        </div>
      </Modal>
      <Modal open={!!proof} widthClass="max-w-5xl" onClose={() => setProof(null)}
        title={`首张叠图校版 · 原纸 ${proof?.sheet_no} · ${proof?.label}`}
        subtitle="检查红色笔画是否压住邻题，尤其注意两侧和页脚。叠图无法验证裁边方向或走纸偏差，仍需用复印件按 100% 试印。">
        {proof && <>
          <div className="mb-3 flex flex-wrap items-center gap-2 text-xs">
            <button className="rounded border px-3 py-1 text-teal-800" onClick={() => setZoom(!zoom)}>{zoom ? '适应宽度' : '放大查看'}</button>
            <span>{proof.calibrated ? '红色笔画含打印机校准偏移' : '未应用打印机校准'}</span>
            {proof.crop_mm && <span>左 / 上 / 右 / 下补偿 {proof.crop_mm.map(v => +v.toFixed(2)).join(' / ')} mm</span>}
          </div>
          <div className="overflow-x-auto border"><img alt="本面实际输出笔画叠加扫描原卷"
            className={zoom ? 'w-[200%] max-w-none' : 'w-full'} src={'data:image/png;base64,' + proof.image} /></div>
        </>}
      </Modal>
      {/* Calibration Modal */}
      <Modal
        open={calOpen}
        title="本批原卷缩放与纸张校准"
        widthClass="max-w-3xl"
        onClose={() => { setCalOpen(false); setReframeError(null); setReframePreview(null); }}
        footer={
          <button
            type="button"
            onClick={() => { setCalOpen(false); setReframeError(null); setReframePreview(null); }}
            className="rounded-lg border border-slate-200 bg-white px-4 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50"
          >
            关闭
          </button>
        }
      >
        <div className="space-y-4 text-sm">
          {error && <p role="alert" className="text-red-700">{error}</p>}
          <div className="flex flex-wrap items-center gap-2">
            <button className="rounded bg-teal-700 px-4 py-2 text-white" onClick={()=>{setCalOpen(false);onOpenEquipment();}}>打开设备与纸张 · 一次校准正反面</button>
            {activeBatch?.duplex && (
              <label className="flex items-center gap-1.5 text-xs text-slate-600">
                纸面
                <select value={calSide} onChange={e=>{setCalSide(Number(e.target.value));setReframePreview(null);}}
                  className="rounded-lg border border-slate-200 bg-white px-2 py-1.5 text-xs">
                  <option value={1}>正面</option><option value={2}>背面</option>
                </select>
              </label>
            )}
          </div>

          <section className="space-y-2 rounded-xl border border-slate-200 p-3">
            <h3 className="font-semibold text-slate-900">整批校准（本面共用）</h3>
            <p className="text-xs leading-5 text-slate-600">缩印或轻微裁边时，优先使用「原纸套印」下的「按学生原卷重新定位」。扫描裁边请先实测并填写「裁边补偿」。下方的整批匹配会让本面共用一个比例和偏移。恢复默认后，尺寸不同的答题卡仍按已核验的学生原卷逐张定位。</p>
            <div className="flex flex-wrap gap-2">
              <button disabled={busy||!batchId} className="rounded-lg border border-teal-300 bg-white px-3 py-1.5 text-xs font-medium text-teal-800 disabled:opacity-40" onClick={()=>void setupPaper('match')}>匹配本批实扫纸面</button>
              <button disabled={busy||!batchId} className="rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-40" onClick={()=>void setupPaper('reset')}>恢复默认定位</button>
            </div>
          </section>

          <section className="space-y-2.5 rounded-xl border border-slate-200 p-3">
            <h3 className="font-semibold text-slate-900">用学生原卷重新对齐套印（按原纸编号）</h3>
            <p className="text-xs leading-5 text-slate-600">
              批次：{reframeInfo?.batch_name || activeBatch?.name || '—'}｜纸张：{reframeInfo?.paper?.join(' × ') || '—'} mm
              <br />
              只调整选中原纸的打印位置，已审核的对错和批注保留。请用同一次印刷的原卷作样张，保留四边；同一面请只扫一页。不同印次分开设置。
            </p>
            <div className="flex flex-wrap items-center gap-2">
              <label className="text-xs font-medium text-slate-700" htmlFor="reframe-numbers">要校准的原纸编号</label>
              <input
                id="reframe-numbers"
                type="text"
                value={reframeNumbers}
                onChange={(e) => { setReframeNumbers(e.target.value); setReframePreview(null); }}
                placeholder="例如 004-020 或 004,006-020"
                className="min-w-0 flex-1 rounded-lg border border-slate-200 px-3 py-1.5 text-xs outline-none focus:border-teal-500"
              />
            </div>
            <p className="text-xs leading-5 text-slate-500">
              这里填第 3 步的原纸编号（例如 004-020 或 004,006-020）。本面有 {reframeInfo?.available ?? 0} 张可选。已校准：{reframeInfo?.trained?.length ? reframeInfo.trained.join('、') : '暂无'}
            </p>
            <div className="flex flex-wrap gap-2">
              <button
                type="button"
                disabled={busy || !batchId}
                onClick={() => void runReframe('preview', { scan: true, scan_mode: 'flatbed' })}
                className="rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-40"
              >
                扫描一张该班原卷（稿台）
              </button>
              <button
                type="button"
                disabled={busy || !batchId}
                onClick={() => void runReframe('preview', { scan: true, scan_mode: 'feeder' })}
                className="rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-40"
              >
                扫描一张该班原卷（输稿器）
              </button>
              <button
                type="button"
                disabled={busy || !batchId}
                onClick={async () => {
                  const path = await pickOpenFile('导入一页扫描件', ['pdf', 'png', 'jpg', 'jpeg']);
                  if (path) await runReframe('preview', { path });
                }}
                className="rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-40"
              >
                导入一页扫描件
              </button>
            </div>
            <div className="flex flex-wrap items-center gap-2 text-xs text-slate-700">
              <span>也可沿用已扫描的原卷，样张编号：</span>
              <input
                type="text"
                value={reframeSampleNo}
                onChange={(e) => setReframeSampleNo(e.target.value)}
                placeholder="例如 004"
                className="w-24 rounded-lg border border-slate-200 px-2.5 py-1.5 text-xs outline-none focus:border-teal-500"
              />
              <button
                type="button"
                disabled={busy || !batchId || !reframeSampleNo.trim()}
                onClick={() => void runReframe('preview', { sample_no: reframeSampleNo })}
                className="rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-40"
              >
                用这张已扫原卷
              </button>
            </div>
            {reframeScanning && (
              <div className="flex flex-wrap items-center gap-2 rounded-lg bg-teal-50 px-3 py-2 text-xs text-teal-800">
                <span>正在扫描样张… {reframeScanMessage}</span>
                <button
                  type="button"
                  onClick={() => void api.stopScan().catch(() => {})}
                  className="font-medium underline"
                >
                  停止扫描
                </button>
              </div>
            )}
            {!reframeScanning && busy && (
              <p className="text-xs text-teal-800">正在处理样张并计算套印位置…</p>
            )}
            {reframeError && (
              <p role="alert" className="rounded-lg bg-red-50 px-3 py-2 text-xs text-red-700">{reframeError}</p>
            )}
            {reframePreview && (
              <div className="space-y-2 rounded-lg border border-teal-200 bg-teal-50/40 p-3">
                <p className="text-xs text-teal-900">样卷套印预览｜蓝色印刷轮廓应沿原卷文字和线条。核对标题、题干和页底后，应用到选中的纸。</p>
                <img src={reframePreview} alt="样卷套印预览" className="mx-auto max-h-[38vh] rounded border border-slate-200 bg-white" />
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void runReframe('apply')}
                  className="rounded-lg bg-[#0D9488] px-4 py-2 text-xs font-medium text-white hover:bg-[#0F766E] disabled:opacity-40"
                >
                  应用校准（{selectPrintNumbers(Array.from({ length: reframeInfo?.available ?? 0 }, (_, i) => i + 1), reframeNumbers).length} 张）
                </button>
              </div>
            )}
            <div className="flex flex-wrap gap-2">
              <button
                type="button"
                disabled={busy || !batchId}
                onClick={() => void runReframe('reset')}
                className="rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-40"
              >
                将选中编号恢复为默认套印
              </button>
            </div>
          </section>
        </div>
      </Modal>

      {/* Archive to Learning Modal */}
      <Modal
        open={archiveOpen}
        title="归档到班级学情库"
        subtitle="仅写入已审核且已配对学生的做题记录，支持重复归档自动更新本批次。"
        widthClass="max-w-md"
        onClose={() => setArchiveOpen(false)}
        footer={
          <>
            <button
              type="button"
              onClick={() => setArchiveOpen(false)}
              className="rounded-lg border border-slate-300 bg-white px-4 py-1.5 text-sm font-medium text-slate-700"
            >
              取消
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() => void handleArchiveLearning()}
              className="rounded-lg bg-[#0D9488] px-4 py-1.5 text-sm font-medium text-white hover:bg-[#0F766E]"
            >
              确认归档
            </button>
          </>
        }
      >
        <div className="space-y-3">
          <div>
            <label className="mb-1 block text-xs font-medium text-slate-600">作业名称</label>
            <input
              type="text"
              value={archiveName}
              onChange={(e) => setArchiveName(e.target.value)}
              className="w-full rounded-lg border border-slate-200 px-3 py-1.5 text-sm outline-none focus:border-teal-500"
            />
          </div>
          <div>
            <label className="mb-1 block text-xs font-medium text-slate-600">作业日期（YYYY-MM-DD）</label>
            <input
              type="date"
              value={archiveDate}
              onChange={(e) => setArchiveDate(e.target.value)}
              className="w-full rounded-lg border border-slate-200 px-3 py-1.5 text-sm outline-none focus:border-teal-500"
            />
          </div>
        </div>
      </Modal>
    </div>
      </div>
    </div>
  );
}
