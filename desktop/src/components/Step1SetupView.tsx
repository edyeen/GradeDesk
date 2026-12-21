import { useCallback, useEffect, useState } from 'react';
import {
  ArrowRight,
  FileImage,
  FilePlus2,
  Loader2,
  RotateCw,
  Smartphone,
  Sparkles,
  Square,
  Trash2,
  Upload,
} from 'lucide-react';
import { api, mediaUrl, pickOpenFiles, pickSaveFile, subscribeTask } from '../api';
import { pageLabel } from '../paperSource';
import type { BackendConfig, SetupState, SubjectSettings, SystemInfo, TaskSnapshot, WorkspaceState } from '../types';

interface Step1SetupViewProps {
  backend: BackendConfig;
  info: SystemInfo;
  state: WorkspaceState;
  onStateChange: (next: WorkspaceState) => void;
  onNotify: (msg: string) => void;
  onOpenModels: () => void;
  onGoStep: (stepIndex: number) => void;
}

export function Step1SetupView({
  backend,
  info,
  state,
  onStateChange,
  onNotify,
  onOpenModels,
  onGoStep,
}: Step1SetupViewProps) {
  const [setup, setSetup] = useState<SetupState | null>(null);
  const [instructions, setInstructions] = useState('');
  const [teacherAnswers, setTeacherAnswers] = useState(false);
  const [activeTab, setActiveTab] = useState<'blank' | 'context'>('blank');
  const [selectedIndex, setSelectedIndex] = useState(0);
  const [imgVersion, setImgVersion] = useState(() => Date.now());
  const mediaVer = `${state.project.id}:${state.project.revision}:${imgVersion}`;
  const [pasted,setPasted]=useState("");
  const [busy, setBusy] = useState(false);
  const [task, setTask] = useState<TaskSnapshot | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [subjects, setSubjects] = useState<SubjectSettings | null>(null);
  const [importTab, setImportTab] = useState<'single' | 'stack'>('single');
  const [stackDuplex, setStackDuplex] = useState(false);
  const [mobileMode, setMobileMode] = useState<'stack' | 'teacher' | null>(null);
  const [mobileQr, setMobileQr] = useState<string | null>(null);
  const [mobileCount, setMobileCount] = useState(0);

  const loadSubjects = useCallback(async () => {
    try { setSubjects(await api.getSubjects()); }
    catch (e) { setError((e as Error).message); }
  }, []);

  useEffect(() => { void loadSubjects(); }, [loadSubjects, state.project.id]);

  const load = useCallback(async () => {
    try {
      const data = await api.getSetupState();
      setSetup(data);
      setInstructions(data.instructions);
      setTeacherAnswers(data.teacher_answers);
    } catch (e) {
      setError((e as Error).message);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load, state.project.id, state.project.revision]);

  function confirmReplace(): boolean {
    const warnings: string[] = [];
    if (setup?.blank.length) warnings.push('已导入的试卷模板');
    if (setup?.has_questions) warnings.push('题目与参考答案');
    if (setup?.has_submissions) warnings.push('批改记录');
    if (setup?.has_batches) warnings.push('学生作业与待配对扫描页');
    if (!warnings.length) return true;
    return window.confirm(`导入会替换${warnings.join('、')}，确定继续吗？取消会保留现有数据。`);
  }

  async function handleImport(kind: 'blank' | 'context', opts?: { demo?:boolean; scan?:boolean; duplex?:boolean; scan_mode?: 'flatbed' | 'feeder' | 'feeder_duplex'; teacher?: boolean; answerKey?: boolean }) {
    const title =
      kind === 'blank'
        ? opts?.teacher
          ? '选择教师手写答案卷（PDF 或图片）'
          : '选择空白试卷（PDF 或图片）'
        : opts?.answerKey
          ? opts?.demo?'选择教师示范卡（PDF 或图片）':'选择电子参考答案（PDF 或图片）'
          : '选择补充资料（PDF 或图片）';
    const paths = opts?.scan ? [] : await pickOpenFiles(title, ['pdf', 'png', 'jpg', 'jpeg']);
    if (!opts?.scan && paths.length === 0) return;
    if ((kind === 'blank' || opts?.answerKey || opts?.demo) && !confirmReplace()) return;
    setBusy(true);
    setError(null);
    try {
      const res = await api.importSetupFiles({
        kind,
        paths,
        scan:opts?.scan, duplex:opts?.duplex, scan_mode:opts?.scan_mode, physical:opts?.scan,
        teacher_reference: Boolean(opts?.teacher),
        teacher_demo:opts?.demo, answer_key: Boolean(opts?.answerKey),
      });
      setSetup(res.setup);
      setTeacherAnswers(res.setup.teacher_answers);
      onStateChange(res.state);
      setActiveTab(kind);
      setSelectedIndex(0);
      setImgVersion((v) => v + 1);
      onNotify(opts?.demo?'已添加教师示范卡，请点击「识别示范卡答案」':kind === 'blank' ? `已导入 ${res.setup.blank.length} 页试卷` : `已添加补充资料，共 ${res.setup.context.length} 页`);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function handleStack(source: 'scan' | 'pdf' | 'photos' | 'mobile', scanMode?: 'flatbed' | 'feeder' | 'feeder_duplex') {
    let paths: string[] = [];
    if (source === 'pdf' || source === 'photos') paths = await pickOpenFiles('选择整叠作业文件（PDF 或照片，教师卷排在最前）', ['pdf', 'png', 'jpg', 'jpeg']);
    if ((source === 'pdf' || source === 'photos') && paths.length === 0) return;
    if (!confirmReplace()) return;
    setBusy(true);
    setError(null);
    try {
      const realSource = source === 'pdf' || source === 'photos'
        ? (paths.every((p) => /\.pdf$/i.test(p)) ? 'pdf' : 'photos')
        : source;
      const res = await api.importStack({
        source: realSource, paths, scan_mode: scanMode,
        duplex: scanMode ? scanMode === 'feeder_duplex' : stackDuplex,
        answer_source: 'teacher',
      });
      setSetup(res.setup);
      setTeacherAnswers(res.setup.teacher_answers);
      onStateChange(res.state);
      setActiveTab('blank');
      setSelectedIndex(0);
      setImgVersion((v) => v + 1);
      setMobileMode(null);
      const warnings = res.feed_warnings?.length ? ` · 疑似粘纸 ${res.feed_warnings.join('、')}，请在第 3 步核对` : '';
      onNotify(`整叠导入完成：教师卷 ${res.teacher_pages} 页、学生卷 ${res.count} 张${warnings}`);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  useEffect(() => {
    if (!mobileMode) return;
    let cancelled = false;
    void api.mobileStart().then((r) => { if (!cancelled) { setMobileQr(r.qr); setMobileCount(0); } })
      .catch((e) => setError((e as Error).message));
    const timer = window.setInterval(() => {
      void api.mobileStatus().then((s) => { if (!cancelled) setMobileCount(s.count); }).catch(() => {});
    }, 1000);
    return () => { cancelled = true; window.clearInterval(timer); };
  }, [mobileMode]);

  function closeMobile() {
    setMobileMode(null);
    void api.mobileCollect().catch(() => {});
  }

  async function collectMobile() {
    if (!confirmReplace()) return;
    setBusy(true);
    setError(null);
    try {
      const { paths } = await api.mobileCollect();
      if (!paths.length) { setError('还没有收到手机上传的照片。'); return; }
      if (mobileMode === 'teacher') {
        const res = await api.importSetupFiles({ kind: 'blank', paths, teacher_reference: true, physical: true });
        setSetup(res.setup);
        setTeacherAnswers(res.setup.teacher_answers);
        onStateChange(res.state);
        setActiveTab('blank');
        setSelectedIndex(0);
        setImgVersion((v) => v + 1);
        onNotify(`教师手写答案卷已导入 ${res.setup.blank.length} 页（手机上传）`);
      } else {
        const res = await api.importStack({ source: 'mobile', paths, duplex: stackDuplex, answer_source: 'teacher' });
        setSetup(res.setup);
        setTeacherAnswers(res.setup.teacher_answers);
        onStateChange(res.state);
        setActiveTab('blank');
        setSelectedIndex(0);
        setImgVersion((v) => v + 1);
        onNotify(`手机上传导入完成：学生卷 ${res.count} 张`);
      }
      void api.mobileCleanup(paths).catch(() => {});
      setMobileMode(null);
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  }

  function confirmPageEdit(kind: 'blank' | 'context', index: number, rotate: boolean) {
    if (!setup || busy || !!task) return false;
    if (kind === 'blank' && (setup.has_batches || setup.has_submissions)) {
      setError('已有学生作业或待配对扫描页，请先处理后再改模板。当前模板已保留。');
      return false;
    }
    const label = (kind === 'blank' ? '试题模板' : '补充资料与答案') + '第 ' + (index + 1) + ' 页';
    const warnings: string[] = [];
    if (kind === 'blank') {
      if (setup.has_questions) warnings.push('整份试卷的原有题框和已录入答案会清除，需要重新核对。');
      if (setup.context.some(p => p.teacher_demo)) warnings.push('已添加的教师示范卡会一并移除，请按新模板重新添加。');
    }
    if (rotate && !warnings.length) return true;
    return window.confirm([rotate ? `确定将${label}旋转 180° 吗？` : `确定移除${label}吗？`, ...warnings].join('\n'));
  }

  async function handleRotate(kind: 'blank' | 'context', index: number) {
    if (!confirmPageEdit(kind, index, true)) return;
    setBusy(true);
    setError(null);
    try {
      const res = await api.rotateSetupPage(kind, index);
      setSetup(res.setup);
      onStateChange(res.state);
      setImgVersion((v) => v + 1);
      onNotify('已旋转 180°');
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function handleDelete(kind: 'blank' | 'context', index: number) {
    if (!confirmPageEdit(kind, index, false)) return;
    setBusy(true);
    setError(null);
    try {
      const res = await api.deleteSetupPage(kind, index);
      setSetup(res.setup);
      onStateChange(res.state);
      setSelectedIndex((prev) => Math.max(0, Math.min(prev, (kind === 'blank' ? res.setup.blank.length : res.setup.context.length) - 1)));
      setImgVersion((v) => v + 1);
      onNotify('已移除该页');
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function handleSaveOptions(next?: { card_mode?:boolean; pasted?:string; teacher_answers?: boolean; instructions?: string; paper?: [number, number] }) {
    try {
      const res = await api.updateSetupOptions({
        teacher_answers: next?.card_mode ? false : next?.teacher_answers ?? teacherAnswers,
        instructions: next?.instructions ?? instructions,
        paper: next?.paper, card_mode:next?.card_mode,pasted:next?.pasted,
      });
      setSetup(res.setup);
      onStateChange(res.state);
      if(next?.card_mode)setTeacherAnswers(false);
      if(next?.pasted)onGoStep(1);
    } catch (e) {
      setError((e as Error).message);
    }
  }

  async function handleAnalyze() {
    if (!setup || setup.blank.length === 0) {
      setError('请先导入空白试卷或教师手写答案卷。');
      return;
    }
    if (!state.model_configured) {
      onOpenModels();
      return;
    }
    setError(null);
    try {
      const started = await api.startAnalyze({ instructions, teacher_answers: teacherAnswers });
      setTask(started);
      const finalSnap = await subscribeTask<{ question_count?: number }>(started.id, (snap) => setTask(snap));
      if (finalSnap.status === 'done') {
        const fresh = await api.projectState();
        onStateChange(fresh);
        await load();
        onNotify(`识别完成，共提取 ${finalSnap.result?.question_count ?? fresh.project.counts.questions} 道题`);
        onGoStep(1);
      } else if (finalSnap.status === 'error') {
        setError(finalSnap.error || '试题识别失败');
      } else if (finalSnap.status === 'cancelled') {
        onNotify('已取消识别任务');
      }
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setTask(null);
    }
  }

  const pages = setup ? (activeTab === 'blank' ? setup.blank : setup.context) : [];
  const currentIndex = selectedIndex < pages.length ? selectedIndex : 0;
  const current = pages[currentIndex] ?? null;
  const paperMatched = setup
    ? Object.entries(info.papers).find(([, dims]) => dims[0] === setup.paper[0] && dims[1] === setup.paper[1])?.[0]
    : undefined;

  return (
    <div className="flex h-full flex-col overflow-hidden">
      {/* Top Toolbar */}
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-200 bg-white px-5 py-3">
        <div className="flex flex-wrap items-center gap-3">
          <h1 className="text-base font-bold text-slate-900">1 · 导入试题与参考答案</h1>
          <div className="flex rounded-lg border border-slate-200 bg-slate-100 p-0.5 text-xs">
            {['普通练习','答题卡'].map((v,i)=><button key={v} disabled={busy||!!task||!setup} className={'rounded-md px-3 py-1 font-medium '+(!!setup?.card_mode===!!i?'bg-[#0D9488] text-white shadow-2xs':'text-slate-600 hover:text-slate-900')} onClick={()=>void handleSaveOptions({card_mode:!!i})}>{v}</button>)}
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={onOpenModels}
            title="点击切换拆题模型或配置路由"
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-slate-50 px-3 py-1.5 text-xs font-medium text-slate-700 transition hover:border-teal-300 hover:bg-teal-50/50"
          >
            <span className="text-slate-400">拆题模型：</span>
            <span className="max-w-[220px] truncate text-slate-800">
              {state.model_configured
                ? state.route_summary?.analyze_label || '已就绪'
                : '未配置（点击设置）'}
            </span>
          </button>
          {state.project.counts.questions > 0 && (
            <button
              type="button"
              onClick={() => onGoStep(1)}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
            >
              前往第 2 步核对答案
              <ArrowRight className="h-4 w-4" />
            </button>
          )}
          <button
            type="button"
            disabled={busy || Boolean(task) || !setup?.blank.length || (setup.card_mode&&!setup.context.some(p=>p.answer_key))}
            onClick={() => void handleAnalyze()}
            className="inline-flex items-center gap-2 rounded-lg bg-[#0D9488] px-3 py-1.5 text-xs font-medium text-white shadow-xs transition hover:bg-[#0F766E] disabled:opacity-50"
          >
            {task ? <Loader2 className="h-4 w-4 animate-spin" /> : <Sparkles className="h-4 w-4" />}
            {task ? '正在识别…' : setup?.card_mode ? (setup.context.some(p=>p.teacher_demo)?'识别示范卡答案':'识别参考答案') : '识别题目与答案'}
          </button>
        </div>
      </div>

      <div className="flex min-h-0 flex-1 flex-col gap-5 overflow-auto px-7 py-6">
       <div className="mx-auto flex w-full max-w-6xl flex-col gap-5">

      {/* Live SSE Progress */}
      {task && (
        <div className="flex items-center justify-between gap-4 rounded-xl border border-teal-200 bg-teal-50 px-4 py-3 text-sm text-teal-950">
          <div className="min-w-0 flex-1">
            <div className="flex items-center gap-2 font-medium">
              <Loader2 className="h-4 w-4 animate-spin text-teal-600" />
              <span className="truncate">{task.message}</span>
            </div>
            <div className="mt-2 h-1.5 w-full overflow-hidden rounded-full bg-teal-200/70">
              <div
                className="h-full rounded-full bg-[#0D9488] transition-all duration-300"
                style={{ width: `${Math.round((task.progress ?? 0.25) * 100)}%` }}
              />
            </div>
          </div>
          <button
            type="button"
            onClick={() => void api.cancelTask(task.id)}
            className="inline-flex shrink-0 items-center gap-1 rounded-lg border border-teal-300 bg-white px-3 py-1.5 text-xs font-medium text-teal-900 hover:bg-teal-100"
          >
            <Square className="h-3 w-3" />
            取消
          </button>
        </div>
      )}

      {error && (
        <div role="alert" className="rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700">{error}</div>
      )}

      {/* Main 2-column Layout */}
      <div className="grid min-h-0 flex-1 grid-cols-12 gap-5">
        {/* Left Controls */}
        <div className="col-span-5 flex flex-col gap-4 overflow-y-auto pr-1">
          <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-2xs">
            {subjects && (
              <div className="mb-4 flex flex-wrap items-center gap-2 border-b border-slate-100 pb-3">
                <span className="text-xs font-medium text-slate-500">本次学科</span>
                <select
                  value={subjects.current ?? subjects.default}
                  onChange={(e) => void api.selectSubject(e.target.value).then((s) => { setSubjects(s); void load(); onNotify('本次学科已更新'); }).catch((err) => setError((err as Error).message))}
                  className="rounded-lg border border-slate-200 px-2.5 py-1 text-xs outline-none focus:border-teal-500"
                >
                  {subjects.packs.map((p) => <option key={p.title} value={p.title}>{p.title}</option>)}
                </select>
                <button
                  type="button"
                  disabled={!!setup?.has_questions || !!setup?.has_submissions}
                  onClick={() => void pickOpenFiles('选择学科规则包', ['json']).then(async (paths) => {
                    if (!paths.length) return;
                    setSubjects(await api.importSubject(paths[0]));
                    onNotify('学科规则包已导入并设为本次学科');
                  }).catch((err) => setError((err as Error).message))}
                  className="rounded-lg border border-slate-200 px-2.5 py-1 text-xs text-slate-600 hover:bg-slate-50 disabled:opacity-40"
                >
                  导入规则
                </button>
              </div>
            )}
            {/* 左右切换卡：单份模板 / 整叠作业（普通练习与答题卡共用） */}
            <div className="mb-3 flex rounded-lg border border-slate-200 bg-slate-100 p-0.5">
              <button type="button" onClick={()=>setImportTab('single')}
                className={`flex-1 rounded-md py-1 text-xs font-medium transition ${importTab==='single'?'bg-[#0D9488] text-white shadow-2xs':'text-slate-500 hover:text-slate-700'}`}>
                单份模板
              </button>
              <button type="button" onClick={()=>setImportTab('stack')}
                className={`flex-1 rounded-md py-1 text-xs font-medium transition ${importTab==='stack'?'bg-[#0D9488] text-white shadow-2xs':'text-slate-500 hover:text-slate-700'}`}>
                整叠作业
              </button>
            </div>

            <h2 className="text-sm font-semibold text-slate-900">
              {importTab === 'single' ? (setup?.card_mode?'导入答题卡模板':'导入试题模板') : '整叠一次导入'}
            </h2>
            <p className="mt-1 text-xs text-slate-500">
              {setup?.card_mode?'先准备一份未填写的空白卡和一份答案。学生卡留到第 3 步再导入。':'导入空白卷或教师已手写答案的试卷（支持多页），再由 AI 提取题号、参考答案与书写框。'}
            </p>
            <p className="mt-1 text-xs text-slate-500">
              {importTab === 'stack'
                ? (setup?.card_mode?'教师示范卡放第一张，其余学生卡自动建批次，不用扫两次。':'教师卷放第一张，其余学生卷自动建批次，不用扫两次。')
                : setup?.card_mode
                  ? '只放一份未作答的卡，用来定位题框。双面请按正、背顺序。重新导入会替换原模板和答案。'
                  : info.scan_capabilities?.flatbed === false
                    ? '本机扫描仪没有稿台；输稿器按钮请先把纸张全部放入输稿器。'
                    : '输稿器按钮请先把纸张全部放入输稿器；只扫一张请用「稿台单面」。'}
            </p>
            <p className="mt-1 text-xs text-slate-500">支持 PDF、JPG、PNG。双面试题请按正面、背面顺序导入（共 2 页）。</p>
            <div className="mt-3 grid grid-cols-3 gap-2 text-sm [&_button]:rounded-lg [&_button]:border [&_button]:border-teal-200 [&_button]:px-2 [&_button]:py-2 [&_button]:text-teal-800 [&_button]:disabled:opacity-40">
              {info.scan_capabilities?.flatbed !== false && (
                <button disabled={busy||!!task} onClick={()=>void (importTab==='single'?handleImport('blank',{scan:true,scan_mode:'flatbed',teacher:teacherAnswers}):handleStack('scan','flatbed'))}>稿台单面</button>
              )}
              {info.scan_capabilities?.feeder !== false && (
                <button disabled={busy||!!task} onClick={()=>void (importTab==='single'?handleImport('blank',{scan:true,scan_mode:'feeder',teacher:teacherAnswers}):handleStack('scan','feeder'))}>输稿器单面</button>
              )}
              {info.scan_capabilities?.feeder_duplex !== false && (
                <button disabled={busy||!!task} onClick={()=>void (importTab==='single'?handleImport('blank',{scan:true,scan_mode:'feeder_duplex',teacher:teacherAnswers}):handleStack('scan','feeder_duplex'))}>输稿器双面</button>
              )}
              {busy&&<button className="col-span-3 !border-red-300 !bg-red-50 !text-red-700" onClick={()=>void api.stopScan().catch(e=>setError(e.message))}>停止扫描</button>}
            </div>

            {importTab === 'stack' && (
              <div className="mt-3 flex flex-wrap items-center gap-2 rounded-lg bg-slate-50 px-3 py-2 text-xs text-slate-600">
                <span>文件与手机导入按：</span>
                <div className="flex rounded-md border border-slate-200 bg-white p-0.5">
                  <button type="button" disabled={busy} onClick={()=>setStackDuplex(false)}
                    className={'rounded px-2.5 py-0.5 font-medium '+(!stackDuplex?'bg-[#0D9488] text-white':'text-slate-600')}>单面</button>
                  <button type="button" disabled={busy} onClick={()=>setStackDuplex(true)}
                    className={'rounded px-2.5 py-0.5 font-medium '+(stackDuplex?'bg-[#0D9488] text-white':'text-slate-600')}>双面</button>
                </div>
                <span className="text-slate-400">（输稿器扫描以上方按钮的单/双面为准）</span>
              </div>
            )}

            <div className="mt-4 grid grid-cols-3 gap-2">
              <button
                type="button"
                disabled={busy}
                onClick={() => void (importTab==='single'?handleImport('blank',{teacher:false}):handleStack('pdf'))}
                className="flex flex-col items-center gap-1.5 rounded-xl border border-slate-200 bg-slate-50/70 px-2 py-4 text-center transition hover:border-teal-400 hover:bg-teal-50/50 disabled:opacity-50"
              >
                <Upload className="h-5 w-5 text-teal-600" />
                <span className="text-sm font-medium text-slate-800">{importTab==='stack'?'导入整叠 PDF / 照片':setup?.card_mode?'导入空白答题卡':'导入空白试卷'}</span>
                <span className="text-[11px] text-slate-400">PDF 或照片</span>
              </button>
              <button
                type="button"
                disabled={busy}
                onClick={() => void handleImport('blank', { teacher: true })}
                className="flex flex-col items-center gap-1.5 rounded-xl border border-slate-200 bg-slate-50/70 px-2 py-4 text-center transition hover:border-teal-400 hover:bg-teal-50/50 disabled:opacity-50"
              >
                <FilePlus2 className="h-5 w-5 text-amber-600" />
                <span className="text-sm font-medium text-slate-800">{setup?.card_mode?'教师示范答题卡':'教师手写答案卷'}</span>
                <span className="text-[11px] text-slate-400">{setup?.card_mode?'已填好答案的同版卡':'提取红笔/手写答案'}</span>
              </button>
              <button
                type="button"
                disabled={busy}
                onClick={() => setMobileMode(importTab==='single'?'teacher':'stack')}
                className="flex flex-col items-center gap-1.5 rounded-xl border border-slate-200 bg-slate-50/70 px-2 py-4 text-center transition hover:border-teal-400 hover:bg-teal-50/50 disabled:opacity-50"
              >
                <Smartphone className="h-5 w-5 text-teal-600" />
                <span className="text-sm font-medium text-slate-800">手机扫码上传</span>
                <span className="text-[11px] text-slate-400">{importTab==='stack'?'教师卷拍第一张':'拍照后传到电脑'}</span>
              </button>
            </div>

            <div className="mt-4 flex flex-wrap gap-2 border-t border-slate-100 pt-3.5">
              <button
                type="button"
                disabled={busy}
                onClick={() => void handleImport('context', { answerKey: true })}
                className="rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
              >
                + 添加电子参考答案
              </button>
              <button
                type="button"
                disabled={busy}
                onClick={() => void handleImport('context', { answerKey: false })}
                className="rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
              >
                + 添加补充资料 / 听力文本
              </button>
            </div>
          </div>

          {setup?.card_mode && (
            <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-2xs space-y-4">
              <h2 className="text-sm font-semibold text-slate-900">提供答案与确认模板</h2>

              <div className="border-t border-slate-100 pt-3.5">
                <div className="mb-2 text-xs font-medium text-slate-600">提供答案（电子答案或直接粘贴）</div>
                <p className="mb-2 text-xs leading-5 text-slate-500">同版教师示范卡需已填好答案，页序与空白卡一致。也可直接提供电子答案或粘贴答案。新文件会替换上一份答案文件。</p>
                <div className="mt-3 flex gap-2">
                  <textarea
                    value={pasted}
                    onChange={(e) => setPasted(e.target.value)}
                    placeholder="或直接粘贴答案，例如 1-5 ECABD"
                    className="min-w-0 flex-1 rounded-lg border border-slate-200 px-3 py-2 text-xs outline-none focus:border-teal-500"
                  />
                  <button
                    type="button"
                    disabled={!setup?.has_questions || !pasted.trim()}
                    onClick={() => void handleSaveOptions({ pasted })}
                    className="shrink-0 rounded-lg border border-teal-200 px-3 text-xs text-teal-800 disabled:opacity-40"
                  >
                    填入答案
                  </button>
                </div>
              </div>

              <div className="border-t border-slate-100 pt-3.5">
                <div className="mb-2 text-xs font-medium text-slate-600">确认后再导入学生卡</div>
                <p className="mb-2 text-xs leading-5 text-slate-500">到第 2 步检查答案、确认全部题框。再到第 3 步按顺序扫描或导入整班学生卡，先试批一份。下次用同版卡可打开已保存的模板。</p>
                <button
                  type="button"
                  disabled={busy || !setup?.has_questions}
                  onClick={() => void (async () => {
                    try {
                      const path = await pickSaveFile('保存已确认的模板', '答题卡模板.gradedesk.json', ['json']);
                      if (path) { await api.saveCardTemplate(path); onNotify('答题卡模板已保存'); }
                    } catch (e) { setError((e as Error).message); }
                  })()}
                  className="w-full rounded-lg border border-slate-200 px-3 py-1.5 text-xs text-slate-600 hover:bg-slate-50 disabled:opacity-40"
                >
                  保存已确认模板
                </button>
              </div>
            </div>
          )}

          <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-2xs space-y-4">
            <h2 className="text-sm font-semibold text-slate-900">试题参数与教师要求</h2>

            <div>
              <label className="mb-1 block text-xs font-medium text-slate-600">当前作业纸型</label>
              <select
                value={paperMatched ?? ''}
                onChange={(e) => {
                  const dims = info.papers[e.target.value];
                  if (dims) void handleSaveOptions({ paper: dims });
                }}
                className="w-full rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-sm outline-none focus:border-teal-500"
              >
                {!paperMatched && setup && (
                  <option value="">自定义：{setup.paper[0]} × {setup.paper[1]} mm</option>
                )}
                {Object.keys(info.papers).map((label) => (
                  <option key={label} value={label}>
                    {label}
                  </option>
                ))}
              </select>
            </div>

            {!setup?.card_mode&&<label className="flex cursor-pointer items-center gap-2.5 text-sm text-slate-700">
              <input
                type="checkbox"
                checked={teacherAnswers}
                onChange={(e) => {
                  setTeacherAnswers(e.target.checked);
                  void handleSaveOptions({ teacher_answers: e.target.checked });
                }}
                className="accent-[#0D9488]"
              />
              试卷已由教师手写答案（要求模型忠实提取）
            </label>}

            <div>
              <label className="mb-1 block text-xs font-medium text-slate-600">
                补充评分要求（发送给识别模型）
              </label>
              <textarea
                rows={4}
                value={instructions}
                onChange={(e) => setInstructions(e.target.value)}
                onBlur={() => void handleSaveOptions({ instructions })}
                placeholder="例如：大小写不敏感；第 3 大题写出同义词也可得分；忽略听音题…"
                className="w-full rounded-lg border border-slate-200 px-3 py-2 text-sm outline-none focus:border-teal-500"
              />
            </div>
          </div>
        </div>

        {/* Right Page Gallery & Preview */}
        <div className="col-span-7 flex min-h-0 flex-col rounded-2xl border border-slate-200 bg-white shadow-2xs">
          <div className="flex items-center justify-between border-b border-slate-100 px-4 py-3">
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={() => {
                  setActiveTab('blank');
                  setSelectedIndex(0);
                }}
                className={`rounded-lg px-3 py-1 text-xs font-medium transition ${
                  activeTab === 'blank' ? 'bg-[#0E232B] text-white' : 'text-slate-600 hover:bg-slate-100'
                }`}
              >
                试题模板（{setup?.blank.length ?? 0}）
              </button>
              <button
                type="button"
                onClick={() => {
                  setActiveTab('context');
                  setSelectedIndex(0);
                }}
                className={`rounded-lg px-3 py-1 text-xs font-medium transition ${
                  activeTab === 'context' ? 'bg-[#0E232B] text-white' : 'text-slate-600 hover:bg-slate-100'
                }`}
              >
                补充资料与答案（{setup?.context.length ?? 0}）
              </button>
            </div>

            {current && (
              <div className="flex items-center gap-1.5">
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void handleRotate(activeTab, current.index)}
                  className="inline-flex items-center gap-1 rounded-lg border border-slate-200 px-2.5 py-1 text-xs text-slate-600 hover:bg-slate-50"
                >
                  <RotateCw className="h-3.5 w-3.5" />
                  旋转 180°
                </button>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void handleDelete(activeTab, current.index)}
                  className="inline-flex items-center gap-1 rounded-lg border border-red-200 px-2.5 py-1 text-xs text-red-600 hover:bg-red-50"
                >
                  <Trash2 className="h-3.5 w-3.5" />
                  移除
                </button>
              </div>
            )}
          </div>

          {pages.length === 0 ? (
            <div className="flex flex-1 flex-col items-center justify-center gap-2 p-8 text-slate-400">
              <FileImage className="h-10 w-10 text-slate-300" />
              <p className="text-sm">尚未导入{activeTab === 'blank' ? '试题模板' : '补充资料'}</p>
              <p className="text-xs">点击左侧按钮导入 PDF 或高清试卷照片</p>
            </div>
          ) : (
            <div className="flex min-h-0 flex-1 flex-col">
              <div className="flex min-h-0 flex-1 items-center justify-center overflow-auto bg-[#DCE3E8]/60 p-4">
                {current && (
                  <img onContextMenu={e=>{e.preventDefault();if(!busy&&!task)void handleDelete(activeTab,current.index)}}
                    src={mediaUrl(backend, activeTab, current.index, mediaVer)}
                    alt={current.name}
                    className="max-h-full max-w-full rounded-lg bg-white object-contain shadow-md"
                  />
                )}
              </div>

              <div className="flex gap-2 overflow-x-auto border-t border-slate-100 bg-slate-50/70 px-4 py-2.5">
                {pages.map((pg, idx) => (
                  <button
                    key={`${activeTab}-${idx}`}
                    type="button"
                    onClick={() => setSelectedIndex(idx)}
                    className={`flex shrink-0 items-center gap-2 rounded-lg border px-2.5 py-1.5 text-xs transition ${
                      idx === currentIndex
                        ? 'border-teal-500 bg-teal-50 font-medium text-teal-900'
                        : 'border-slate-200 bg-white text-slate-600 hover:bg-slate-50'
                    }`}
                  >
                    <span className="font-mono text-[11px] text-slate-400">{pageLabel(activeTab, pages.length, idx)}</span>
                    <span className="max-w-[120px] truncate">{pg.name}</span>
                  </button>
                ))}
              </div>
            </div>
          )}
        </div>
      </div>
      </div>

      {mobileMode && (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40" onClick={closeMobile}>
          <div className="w-[320px] rounded-2xl bg-white p-5 shadow-xl" onClick={(e)=>e.stopPropagation()}>
            <div className="text-center text-sm font-semibold text-slate-800">{mobileMode==='teacher'?'手机上传教师手写答案卷':'手机上传整叠作业'}</div>
            {mobileQr ? (
              <img src={mobileQr} alt="上传二维码" className="mx-auto mt-4 h-40 w-40 rounded-lg" />
            ) : (
              <div className="mx-auto mt-4 flex h-40 w-40 items-center justify-center rounded-lg bg-slate-100 text-xs text-slate-400">生成中…</div>
            )}
            <p className="mt-3 text-center text-xs leading-5 text-slate-500">
              手机与电脑连接同一局域网，扫码后选择照片发送。<br/>
              {mobileMode==='teacher' ? '把教师手写答案卷拍清楚后发送。' : '教师卷请排第一，其余为学生卷。'}<br/>
              已收到 <span className="font-semibold text-teal-700">{mobileCount}</span> 张。
            </p>
            <div className="mt-4 flex gap-2">
              <button type="button" disabled={busy||mobileCount===0} onClick={()=>void collectMobile()} className="flex-1 rounded-lg bg-[#0D9488] px-3 py-2 text-sm text-white disabled:opacity-40">导入已上传</button>
              <button type="button" onClick={closeMobile} className="rounded-lg border border-slate-200 px-3 py-2 text-sm text-slate-600">关闭</button>
            </div>
          </div>
        </div>
      )}
    </div>
    </div>
  );
}
