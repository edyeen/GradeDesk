import { useCallback, useEffect, useState } from 'react';
import {
  ArrowRight,
  FileImage,
  Loader2,
  RotateCw,
  Sparkles,
  Square,
  Trash2,
  Upload,
} from 'lucide-react';
import { scanHint } from '../hanvon';
import { api, mediaUrl, pickOpenFiles, pickSaveFile, singleScanSources, subscribeTask, type ScanMode } from '../api';
import {
  answerOptions, canAppend, expectedCopies, hasExistingWork, importOptions, pageLabel, paperSource, paperSources,
  stackWarning, type PaperSource,
} from '../paperSource';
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
  const [savingSource, setSavingSource] = useState(false);
  const [activeTab, setActiveTab] = useState<'blank' | 'context'>('blank');
  const [selectedIndex, setSelectedIndex] = useState(0);
  const [imgVersion, setImgVersion] = useState(() => Date.now());
  const mediaVer = `${state.project.id}:${state.project.revision}:${imgVersion}`;
  const [pasted,setPasted]=useState("");
  const [busy, setBusy] = useState(false);
  const [scanning, setScanning] = useState(false);
  const [pdfId, setPdfId] = useState('');
  const [pdfStatus, setPdfStatus] = useState({message: '', cancellable: false});
  const [scanDuplex, setScanDuplex] = useState(false);
  const driverHint = scanHint(info.platform, state.devices, scanDuplex);
  const [scanMessage, setScanMessage] = useState('');
  const [task, setTask] = useState<TaskSnapshot | null>(null);
  const [error, setError] = useState<string | null>(null);
  const source = paperSource(setup);
  const sourceLabel = setup?.card_mode ? '空白卡' : paperSources.find((item) => item.id === source)!.label;
  const unavailable = !setup || busy || !!task || savingSource;
  const templateCount = setup?.blank.length ?? 0;
  const allowAppend = canAppend(setup);

  const load = useCallback(async () => {
    try {
      const data = await api.getSetupState();
      setSetup(data);
      setInstructions(data.instructions);
    } catch (e) {
      setError((e as Error).message);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load, state.project.id, state.project.revision]);

  const [subjects,setSubjects] = useState<SubjectSettings | null>(null);
  const [duplex,setDuplex] = useState(true);
  const [stackMode,setStackMode] = useState(false);
  const [expectedText, setExpectedText] = useState('');
  const [stackNotice, setStackNotice] = useState('');
  const expected = expectedCopies(expectedText);
  useEffect(() => {
    setExpectedText('');
    setStackNotice('');
  }, [state.project.id]);
  const [mobileMode,setMobileMode] = useState<'stack'|'template'|'demo'|null>(null);
  const [mobile,setMobile] = useState<Awaited<ReturnType<typeof api.mobileStart>> | null>(null);
  useEffect(() => {
    let active = true;
    void api.getSubjects().then(data => { if (active) setSubjects(data); })
      .catch(e => { if (active) setError(e.message); });
    return () => { active = false; };
  }, [state.project.id]);

  async function changeSubject(title?: string) {
    setBusy(true);
    setError(null);
    try {
      if (title) setSubjects(await api.selectSubject(title));
      else {
        const [file] = await pickOpenFiles('选择学科规则包', ['json']);
        if (!file) return;
        setSubjects(await api.importSubject(file));
      }
      onNotify('已保存本次学科，新作业也将默认使用该规则。');
    } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  }

  useEffect(() => {
    if (!mobileMode) return;
    let active = true;
    let id = '';
    let poll: ReturnType<typeof setInterval> | undefined;
    const stop = (key:string) => void api.mobileStop(key).catch(() => {});
    void api.mobileStart().then(data => {
      if (!active) { stop(data.id); return; }
      id = data.id;
      setMobile(data);
      poll = setInterval(() => {
        void api.mobileStatus(id).then(r => {
          if (active && r.active) setMobile({ ...data, count:r.count });
        }).catch(e => { if (active) setError(e.message); });
      }, 1200);
    }).catch(e => { if (active) { setError(e.message); setMobileMode(null); } });
    return () => { active = false; clearInterval(poll); if (id) stop(id); };
  }, [mobileMode]);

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
    if (!pdfId) return;
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      try {
        const status = await api.pdfImportStatus(pdfId);
        if (active && status.message) setPdfStatus(status);
      } catch { /* 导入请求本身会报告错误。 */ }
      if (active) timer = setTimeout(poll, 500);
    }
    void poll();
    return () => { active = false; clearTimeout(timer); };
  }, [pdfId]);

  async function importGroup(method:'scan'|'files'|'mobile') {
    if (!setup || unavailable) return;
    setBusy(true);
    setScanDuplex(duplex);
    setScanning(method === 'scan');
    setError(null);
    try {
      let paths: string[] = [];
      if (method === 'files') {
        paths = await pickOpenFiles('选择一个整叠 PDF 或一组按顺序编号的照片', ['pdf','png','jpg','jpeg']);
        if (!paths.length) return;
      }
      if (method === 'mobile') {
        if (!mobile) return;
        paths = (await api.mobileCollect(mobile.id)).paths;
        if (!paths.length) throw new Error('未收到文件，请重新扫码。');
      }
      if (method === 'mobile' && mobileMode !== 'stack') {
        const demo = mobileMode === 'demo';
        const kind = demo ? 'context' : 'blank';
        const res = await api.importSetupFiles({ kind, paths, ...importOptions(source, kind),
          teacher_demo:demo, answer_key:demo });
        setSetup(res.setup);
        onStateChange(res.state);
        setActiveTab(kind);
        onNotify('已导入手机照片，请核对页序。');
      } else {
        const isPdf = method === 'files' && paths.some(path => /\.pdf$/i.test(path));
        const importId = isPdf ? crypto.getRandomValues(new Uint32Array(4)).join('-') : undefined;
        if (importId) {
          setPdfStatus({ message: '正在打开整叠 PDF…', cancellable: false });
          setPdfId(importId);
        }
        const res = await api.importStack({
          source:method === 'files' ? (isPdf ? 'pdf' : 'photos') : method,
          import_id: importId,
          paths, duplex, scan_mode:duplex ? 'feeder_duplex' : 'feeder', answer_source:source,
        });
        setSetup(res.setup);
        onStateChange(res.state);
        setActiveTab('blank');
        const warning = stackWarning(expected ?? undefined, res);
        setStackNotice(warning);
        setExpectedText('');
        onNotify(warning ? '已导入学生卷，请先核对份数和进纸情况。' : '已导入 ' + res.count + ' 份学生卷，请识别题目并核对答案。');
      }
      setSelectedIndex(0);
      setImgVersion(v => v + 1);
    } catch (e) { setError((e as Error).message); }
    finally {
      if (method === 'mobile') { setMobileMode(null); setMobile(null); }
      setPdfId('');
      setBusy(false);
      setScanning(false);
    }
  }

  const canStartStack = setup && !templateCount && !hasExistingWork(setup);
  const showStack = canStartStack && stackMode;
  const perCopy = duplex ? 2 : 1;

  function confirmAnswerReplacement() {
    return !setup?.card_mode || !setup.context.some(p=>p.answer_key) ||
      window.confirm('这会替换已导入的示范卡或电子答案。确认使用新文件吗？');
  }
  const incomplete = mobileMode === 'stack' && mobile &&
    (mobile.count % perCopy !== 0 || mobile.count < perCopy * (source === 'student' ? 1 : 2));

  async function handleImport(kind: 'blank' | 'context', opts?: { demo?: boolean; scan?: boolean; scanMode?: ScanMode; append?: boolean; answerKey?: boolean }) {
    if (!setup || unavailable || (opts?.append && (!allowAppend || kind !== 'blank'))) return;
    const title =
      kind === 'blank'
        ? `${opts?.append ? '追加背面或续页' : '选择' + sourceLabel}（PDF 或图片）`
        : opts?.answerKey
          ? opts?.demo?'选择教师示范卡（PDF 或图片）':'选择电子参考答案（PDF 或图片）'
          : '选择补充资料（PDF 或图片）';
    const paths = opts?.scan ? [] : await pickOpenFiles(title, ['pdf', 'png', 'jpg', 'jpeg']);
    if (!opts?.scan && paths.length === 0) return;
    if (kind === 'blank' && !opts?.append && (templateCount || hasExistingWork(setup))) {
      const items = [templateCount && '试卷模板', setup.has_questions && '题目与参考答案',
        setup.has_submissions && '学生作业', setup.has_batches && '批次、配对与批改记录',
        setup.card_mode && setup.context.some(p=>p.answer_key) && '示范卡或电子答案'].filter(Boolean);
      if (!window.confirm('重新导入会清除当前的' + items.join('、') + '。确定替换吗？')) return;
    }
    if (opts?.answerKey && !confirmAnswerReplacement()) return;
    setBusy(true);
    setScanDuplex(opts?.scanMode === 'feeder_duplex');
    setScanning(!!opts?.scan);
    setError(null);
    try {
      const res = await api.importSetupFiles({
        kind,
        paths,
        append: opts?.append,
        scan: opts?.scan, scan_mode: opts?.scanMode, duplex: opts?.scanMode === 'feeder_duplex', physical: opts?.scan,
        ...importOptions(source, kind),
        teacher_demo:opts?.demo, answer_key: Boolean(opts?.answerKey),
      });
      setSetup(res.setup);
      onStateChange(res.state);
      setActiveTab(kind);
      setSelectedIndex(opts?.append ? templateCount : 0);
      setImgVersion((v) => v + 1);
      if (opts?.append) onNotify(`已追加 ${res.setup.blank.length - templateCount} 面，共 ${res.setup.blank.length} 面，请核对顺序。`);
      else if (opts?.demo) onNotify('已添加教师示范卡，请点击「识别示范卡答案」');
      else onNotify(kind === 'blank' ? `已导入 ${res.setup.blank.length} 面试卷` : `已添加补充资料，共 ${res.setup.context.length} 页`);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setScanning(false);
      setBusy(false);
    }
  }

  function scanButtons(target: 'template' | 'demo' | 'append') {
    const demo = target === 'demo';
    const append = target === 'append';
    const start = (scanMode?: ScanMode) => handleImport(demo ? 'context' : 'blank', {
      scan: true, scanMode, append, demo, answerKey: demo,
    });
    const prefix = append ? '＋ ' : target === 'template' && templateCount ? '替换 · ' : '';
    return <>
      {singleScanSources(info.platform, state.devices?.scanner_profile).map(({ mode, label }) =>
        demo && templateCount > 1 && mode === 'flatbed' ? null :
          <button type="button" key={label} disabled={unavailable} onClick={() => void start(mode)}>
            {prefix}{label}{append ? '续扫背面或下一页' : mode ? '单面扫描' : '扫描'}
          </button>
      )}
      {!append && (!demo || templateCount % 2 === 0) &&
        <button type="button" disabled={unavailable} onClick={() => void start('feeder_duplex')}>
          {prefix}输稿器双面扫描
        </button>}
    </>;
  }

  function confirmPageEdit(kind: 'blank' | 'context', index: number, rotate: boolean) {
    if (!setup || unavailable) return false;
    if (kind === 'blank' && (setup.has_batches || setup.has_submissions)) {
      setError('已有学生作业或待配对扫描页，请先处理待配对页或新建作业。当前模板已保留。');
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

  async function handleSaveOptions(next: { card_mode?:boolean; pasted?:string; source?: PaperSource; instructions?: string; paper?: [number, number] }) {
    const changingSource = next.card_mode !== undefined || next.source !== undefined;
    if (changingSource) {
      setSavingSource(true);
      setError(null);
    }
    try {
      const res = await api.updateSetupOptions({
        ...(changingSource ? answerOptions(next.card_mode ? 'blank' : next.source ?? source) : {}),
        instructions: next.instructions ?? instructions,
        paper: next.paper, card_mode:next.card_mode,pasted:next.pasted,
      });
      setSetup(res.setup);
      onStateChange(res.state);
      if(next.pasted)onGoStep(1);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      if (changingSource) setSavingSource(false);
    }
  }

  async function handleAnalyze() {
    if (!setup || setup.blank.length === 0) {
      setError(`请先导入${sourceLabel}。`);
      return;
    }
    if (!state.model_configured) {
      onOpenModels();
      return;
    }
    setError(null);
    try {
      const started = await api.startAnalyze({ instructions, ...answerOptions(source) });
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
    <div className="flex h-full min-h-[490px] w-full flex-col gap-3 pb-3">
      {/* Top Action Bar */}
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-200 bg-white px-5 py-3">
        <div>
          <h1 className="text-base font-bold text-slate-900">1 · 导入试题与参考答案</h1>
          <p className="mt-1 text-sm text-slate-500">
            {setup?.card_mode?'先准备一份未填写的空白卡和一份答案。学生卡留到第 3 步再导入。':showStack?'先选第一份来源和单双面，再导入全班作业。':'选择试卷来源，导入后用 AI 识别题目与答案。'}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2.5">
          <div className="flex rounded-lg bg-slate-100 p-1 text-sm">
            {['普通练习','答题卡'].map((v,i)=><button key={v} disabled={unavailable} className={'rounded-md px-3 py-1.5 '+(!!setup?.card_mode===!!i?'bg-teal-700 text-white':'text-slate-600')} onClick={()=>void handleSaveOptions({card_mode:!!i})}>{v}</button>)}
          </div>
          <button
            type="button"
            onClick={onOpenModels}
            title="点击切换拆题模型或配置路由"
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-xs font-medium text-slate-700 transition hover:border-teal-300 hover:bg-teal-50/50"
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
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3.5 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50"
            >
              前往第 2 步核对答案
              <ArrowRight className="h-4 w-4" />
            </button>
          )}
          <button
            type="button"
            disabled={unavailable || !setup?.blank.length || (setup.card_mode&&!setup.context.some(p=>p.answer_key))}
            onClick={() => void handleAnalyze()}
            className="inline-flex items-center gap-2 rounded-lg bg-[#0D9488] px-4 py-2 text-sm font-medium text-white shadow-xs transition hover:bg-[#0F766E] disabled:opacity-50"
          >
            {task ? <Loader2 className="h-4 w-4 animate-spin" /> : <Sparkles className="h-4 w-4" />}
            {task ? '正在识别…' : setup?.card_mode ? (setup.context.some(p=>p.teacher_demo)?'识别示范卡答案':'识别参考答案') : source === 'student' ? 'AI 忽略学生笔迹并解题' : 'AI 识别题目与答案'}
          </button>
        </div>
      </div>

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

      {pdfId && (
        <div className="flex items-center justify-between gap-3 rounded-xl bg-teal-50 px-4 py-3 text-sm text-teal-900">
          <span role="status">{pdfStatus.message}</span>
          {pdfStatus.cancellable && <button type="button" className="shrink-0 rounded-lg border border-red-200 bg-white px-3 py-1.5 text-red-700"
            onClick={() => void api.pdfImportStatus(pdfId, true).catch(e => setError(e.message))}>取消导入</button>}
        </div>
      )}
      {scanning && (
        <div className="flex items-center justify-between gap-3 rounded-lg bg-teal-50 px-4 py-2 text-sm text-teal-900">
          <span role="status">{scanMessage || driverHint || '扫描中，请等进纸停止后再整理纸张。'}</span>
          <button type="button" className="shrink-0 rounded-lg border border-red-200 bg-white px-3 py-1.5 text-red-700"
            onClick={() => void api.stopScan().catch(e => setError(e.message))}>停止扫描</button>
        </div>
      )}
      {stackNotice && (
        <div role="alert" className="flex items-center gap-3 rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900">
          <span>{stackNotice}</span>
          <button className="ml-auto shrink-0 underline" onClick={() => setStackNotice('')}>知道了</button>
        </div>
      )}
      {error && (
        <div role="alert" className="rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700">{error}</div>
      )}

      {mobileMode && <div role="dialog" aria-modal="true" className="fixed inset-0 z-50 grid place-items-center overflow-auto bg-slate-900/50 p-4">
        <div className="max-w-sm space-y-3 rounded-2xl bg-white p-6 text-center text-sm">
          <h2 className="font-bold">手机扫码上传 · {mobileMode === 'stack' ? (duplex?'整叠双面':'整叠单面') : mobileMode === 'demo' ? '教师示范卡' : sourceLabel}</h2>
          <p>仅在可信局域网使用，照片明文传输。请按页序上传，双面按正、背交替。</p>
          {mobile ? <><img src={mobile.qr} alt="上传二维码" className="mx-auto h-40 w-40"/>
            <p>已收到 {mobile.count} 面{incomplete ? '，请继续上传完整试卷' : ''}</p></> : '正在准备接收…'}
          <button disabled={busy} onClick={()=>{setMobileMode(null);setMobile(null);}}>取消</button>
          <button disabled={busy || !mobile?.count || !!incomplete} className="ml-6 rounded-lg bg-teal-700 px-4 py-2 text-white disabled:opacity-40"
            onClick={()=>void importGroup('mobile')}>结束接收并导入</button>
        </div>
      </div>}
      {/* Main 2-column Layout */}
      <div className="mx-auto grid min-h-0 w-full max-w-6xl flex-1 grid-cols-12 gap-5 px-5">
        {/* Left Controls */}
        <div className="col-span-5 flex flex-col gap-4 overflow-y-auto pr-1">
          <div className="rounded-2xl border border-slate-200 bg-white p-5 shadow-2xs">
            {subjects && <fieldset disabled={unavailable || setup?.has_questions} className="mb-4 flex flex-wrap items-center gap-2 border-b border-slate-100 pb-3 text-sm">
              <label>本次学科 <select className="max-w-48 rounded-lg border border-slate-200 p-2" value={subjects.current ?? ''}
                onChange={e=>void changeSubject(e.target.value)}>
                {!subjects.current && <option value="" disabled>沿用原项目规则</option>}
                {subjects.current && !subjects.packs.some(p=>p.title===subjects.current) && <option>{subjects.current}</option>}
                {subjects.packs.map(p=><option key={p.title}>{p.title}</option>)}
              </select></label>
              <button className="text-teal-700" onClick={()=>void changeSubject()}>导入规则包</button>
            </fieldset>}
            {setup?.card_mode ? <div className="space-y-4 text-sm text-slate-700 [&_button]:rounded-lg [&_button]:border [&_button]:border-teal-200 [&_button]:px-3 [&_button]:py-2 [&_button]:text-teal-800 [&_button:disabled]:opacity-40">
              <fieldset disabled={busy||!!task} className="space-y-2">
                <legend className="font-semibold">① 准备空白卡 · {setup.blank.length} 页</legend>
                <p className="text-xs leading-5">只放一份未作答的卡，用来定位题框。双面请按正、背顺序。重新导入会替换原模板和答案。</p>
                <div className="flex flex-wrap gap-2">
                  <button onClick={()=>void handleImport('blank')}>导入空白卡 PDF / 图片</button>
                  {scanButtons('template')}
                  {canStartStack && <button disabled={unavailable} onClick={()=>setMobileMode('template')}>手机上传{sourceLabel}</button>}
                </div>
              </fieldset>
              <fieldset disabled={!setup.blank.length||busy||!!task} className="space-y-2 border-t border-slate-100 pt-2">
                <legend className="font-semibold">② 提供答案 · 三选一</legend>
                <p className="text-xs leading-5">同版教师示范卡需已填好答案，页序与空白卡一致。也可直接提供电子答案。新文件会替换上一份答案文件。</p>
                <div className="flex flex-wrap gap-2">
                  <button onClick={()=>void handleImport('context',{answerKey:true,demo:true})}>导入教师示范卡</button>
                  <button onClick={()=>void handleImport('context',{answerKey:true})}>导入电子答案 PDF / 图片</button>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <span className="text-xs font-medium">扫描教师示范卡</span>
                  {scanButtons('demo')}
                  <button disabled={unavailable} onClick={()=>{if (confirmAnswerReplacement()) setMobileMode('demo');}}>手机上传示范卡</button>
                </div>
                {setup.context.some(p=>p.answer_key)&&<p className="rounded-lg bg-teal-50 p-2 text-teal-800">已添加{setup.context.some(p=>p.teacher_demo)?'教师示范卡':'电子答案'}，请点击右上角识别答案。</p>}
                <textarea value={pasted} onChange={e=>setPasted(e.target.value)} placeholder="或直接粘贴答案，例如 1-5 ECABD" className="w-full rounded-lg border border-slate-200 p-2"/>
                <button disabled={!setup.has_questions||!pasted.trim()} onClick={()=>void handleSaveOptions({pasted})}>填入答案并核对</button>
              </fieldset>
              <h2 className="font-semibold">③ 确认后再导入学生卡</h2>
              <p className="text-xs leading-5">到第 2 步检查答案、确认全部题框。再到第 3 步按顺序扫描或导入整班学生卡，先试批一份。下次用同版卡可打开已保存的模板。</p>
                <button disabled={busy||!setup.has_questions} onClick={async()=>{try{const path=await pickSaveFile('保存已确认的模板','答题卡模板.gradedesk.json',['json']);if(path){await api.saveCardTemplate(path);onNotify('答题卡模板已保存')}}catch(e){setError((e as Error).message)}}}>保存已确认模板</button>
            </div> : <>
            {canStartStack && <div className="mb-3 flex rounded-lg bg-slate-100 p-1 text-sm">
              {['单份模板','整叠作业'].map((label,index)=><button key={label} disabled={unavailable}
                aria-pressed={stackMode===!!index} onClick={()=>setStackMode(!!index)}
                className={'flex-1 rounded-md py-1.5 '+(stackMode===!!index?'bg-teal-700 text-white':'text-slate-600')}>{label}</button>)}
            </div>}
            <h2 className="text-sm font-semibold text-slate-900">{showStack?'第一份试卷来自哪里？':'这份试卷来自哪里？'}</h2>
            <div className="mt-2 flex flex-wrap gap-1">
              {paperSources.map(item => <button key={item.id} disabled={unavailable} aria-pressed={source===item.id}
                onClick={()=>void handleSaveOptions({source:item.id})}
                className={'rounded-lg px-2.5 py-2 text-sm '+(source===item.id?'bg-teal-700 text-white':'bg-slate-100 text-slate-700')}>{item.label}</button>)}
            </div>
            {!showStack && <>
            <p className="mt-2 text-xs leading-5 text-slate-600">{source==='student'
              ? 'AI 按印刷题独立解题，忽略学生答案。原图仍有笔迹，请先遮住姓名等信息，识别后核对答案，缺听力等材料请补充。'
              : source==='teacher'?'提取教师填写的答案，请核对每一题。':'AI 根据印刷题生成参考答案。双面请按正面、背面顺序导入。'}</p>
            <div className="mt-3 flex flex-wrap gap-2 text-sm [&_button]:rounded-lg [&_button]:border [&_button]:border-teal-200 [&_button]:px-3 [&_button]:py-2 [&_button]:text-teal-800">
              <button disabled={unavailable} onClick={()=>void handleImport('blank')}><Upload className="mr-1 inline h-4 w-4"/>{templateCount?'替换试卷':'导入 PDF 或图片'}</button>
              {scanButtons('template')}
                  {canStartStack && <button disabled={unavailable} onClick={()=>setMobileMode('template')}>手机上传{sourceLabel}</button>}
            </div>
            <p className="mt-2 text-xs leading-5 text-slate-500">输稿器会连续扫描全部纸张。请只放一份试卷，双面练习也可先扫正面，再续扫背面。</p>
            </>}
            {showStack && <div className="mt-3 rounded-xl bg-teal-50 p-3 text-sm text-teal-900">
              <fieldset disabled={unavailable} className="mt-2 space-y-2">
                <p>第一份是{sourceLabel}，{source === 'student' ? '也计入学生作业，识题时忽略手写。' : '从第二份开始计入学生作业。'}如需修改，请在上方切换来源。</p>
                <select aria-label="整叠每份面数" value={duplex?'2':'1'} onChange={e=>setDuplex(e.target.value==='2')} className="rounded-lg bg-white p-2">
                  <option value="2">每份双面，正背交替</option><option value="1">每份单面</option>
                </select>
                <label className="flex flex-wrap items-center gap-2">
                  预计学生卷份数（选填）
                  <input inputMode="numeric" value={expectedText} onChange={e=>setExpectedText(e.target.value)}
                    aria-invalid={expected === null} placeholder="按份计" className="w-24 rounded-lg bg-white p-2" />
                </label>
                {expected === null && <p role="alert" className="text-red-700">请填正整数，或留空跳过核数。</p>}
                <fieldset disabled={expected === null} className="flex min-w-0 flex-wrap gap-2 [&_button]:rounded-lg [&_button]:bg-white [&_button]:p-2 [&_button:disabled]:opacity-50">
                  <button onClick={()=>void importGroup('files')}>整叠 PDF / 照片</button>
                  <button onClick={()=>void importGroup('scan')}>输稿器整叠扫描</button>
                  <button onClick={()=>setMobileMode('stack')}>手机上传整叠</button>
                </fieldset>
              </fieldset>
            </div>}
            {allowAppend && <div className="mt-3 flex flex-wrap gap-3 text-sm font-medium text-teal-700">
              <button disabled={unavailable} onClick={()=>void handleImport('blank',{append:true})}>＋ 导入背面或续页</button>
              {scanButtons('append')}
            </div>}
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
            </>}
          </div>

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
                  disabled={unavailable}
                  onClick={() => void handleRotate(activeTab, current.index)}
                  className="inline-flex items-center gap-1 rounded-lg border border-slate-200 px-2.5 py-1 text-xs text-slate-600 hover:bg-slate-50"
                >
                  <RotateCw className="h-3.5 w-3.5" />
                  旋转 180°
                </button>
                <button
                  type="button"
                  disabled={unavailable}
                  onClick={() => void handleDelete(activeTab, current.index)}
                  className="inline-flex items-center gap-1 rounded-lg border border-red-200 px-2.5 py-1 text-xs text-red-600 hover:bg-red-50"
                >
                  <Trash2 className="h-3.5 w-3.5" />
                  移除
                </button>
              </div>
            )}
          </div>

          {activeTab==='blank' && !setup?.card_mode && templateCount===1 &&
            <div className="shrink-0 bg-amber-50 px-4 py-2 text-xs text-amber-900">
              仅收到 1 面。{allowAppend ? <>双面练习请先 <button className="font-semibold underline" disabled={unavailable} onClick={()=>void handleImport('blank',{append:true})}>追加背面</button> 再识题。</> : '如需重新导入双面，请另建作业。'}
            </div>}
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

              <div className="flex shrink-0 gap-2 overflow-x-auto border-t border-slate-100 bg-slate-50/70 px-4 py-2.5">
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
  );
}
