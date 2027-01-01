import { useScanProgress } from '../useScanProgress';
import { AnalyzeModelPicker } from './AnalyzeModelPicker';
import { CardLayoutModal } from './CardLayoutModal';
import { DemoRereadModal } from './DemoRereadModal';
import type { DemoPreview } from '../types';
import { canStartLayout, validPreview } from '../cardLayout';
import { analyzeMenu } from '../analyzeModel';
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
import { scanHint, usesWebScan } from '../hanvon';
import { cardNumberSummary, numberAction, redetectRequest, cardRetryAction, type CardRetry } from '../cardNumbers';
import { cardAction, cardAnswerFile, cardLabels, cardPaperImport, isCardPaper, type CardChoice } from '../cardAnswerSource';
import { api, mediaUrl, pickOpenFiles, pickSaveFile, singleScanSources, subscribeTask, type ScanMode } from '../api';
import {
  answerOptions, canAppend, canStartCardStack, cardScanWarning, expectedCopies, hasExistingWork, importOptions, pageLabel,
  paperSource, paperSources, stackImportOptions, stackWarning, type PaperSource,
} from '../paperSource';
import type { BackendConfig, CardLayoutPreview, CardPaper, SetupState, SubjectSettings, SystemInfo, TaskSnapshot, WorkspaceState } from '../types';

interface Step1SetupViewProps {
  backend: BackendConfig;
  info: SystemInfo;
  state: WorkspaceState;
  onStateChange: (next: WorkspaceState) => void;
  onNotify: (msg: string) => void;
  onOpenModels: () => void;
  onNewProject: () => Promise<void>;
  onGoStep: (stepIndex: number) => void;
}

export function Step1SetupView({
  backend,
  info,
  state,
  onStateChange,
  onNotify,
  onOpenModels,
  onNewProject,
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
  const [choice, setChoice] = useState<CardChoice | null>(null);
  const [cardStack, setCardStack] = useState(false);
  const file = cardAnswerFile(setup?.context ?? []);
  const selected = choice ?? (file && file.source !== 'mixed' ? file.source : 'demo');
  const demoOmr = selected === 'demo' && file?.source === 'demo' && setup?.card_mode ? setup.demo_omr : '';
  const studentCard = !!setup?.student_card_template;
  const questionCount = setup?.card_question_count ?? state.project.counts.questions;
  const needsBoxes = studentCard && (!questionCount || !setup?.has_questions);
  const scanWarning = cardScanWarning(setup);
  const checkScanFirst = !!scanWarning && needsBoxes;
  const [numberCheck, setNumberCheck] = useState<{
    setup: SetupState; summary: ReturnType<typeof cardNumberSummary> | null; token?: string; approved?: boolean;
  } | null>(null);
  const [layoutPreview, setLayoutPreview] = useState<{ preview: CardLayoutPreview; token: string; model: string } | null>(null);
  const [layoutUndo, setLayoutUndo] = useState<{ token: string; id: string } | null>(null);
  const [demoPreview, setDemoPreview] = useState<DemoPreview | null>(null);
  const summary = numberCheck?.setup === setup ? numberCheck.summary : undefined;
  const numberMode = studentCard && !needsBoxes ? numberAction(selected, summary) : 'match';
  const requireFullCheck = studentCard && summary?.pending !== 0;
  const waitForNumbers = numberMode === 'blocked' || numberMode === 'loading';
  useEffect(() => {
    if (!setup?.card_mode || !setup.blank.length) return;
    let active = true;
    void api.getQuestions().then(questions => {
      if (active) setNumberCheck({ setup, summary: cardNumberSummary(questions.items),
        token: questions.layout_token, approved: questions.layout_approved });
    }).catch(() => {
      if (active) setNumberCheck({ setup, summary: null });
    });
    return () => { active = false; };
  }, [setup]);
  const action = cardAction(selected, file, !!setup?.has_questions);
  const paperSelected = isCardPaper(selected);
  const hasPaper = setup?.context.some(page => !!page.card_paper);
  const [busy, setBusy] = useState(false);
  const {scanning, setScanning, scanMessage, stopScan, stopping} = useScanProgress();
  const [pdfId, setPdfId] = useState('');
  const [pdfStatus, setPdfStatus] = useState({message: '', cancellable: false});
  const webScanHint = scanHint(info.platform, state.devices, state.project.paper, info.papers);
  const [task, setTask] = useState<TaskSnapshot | null>(null);
  const [error, setError] = useState<string | null>(null);
  const source = paperSource(setup);
  const sourceLabel = setup?.card_mode ? '空白卡' : paperSources.find((item) => item.id === source)!.label;
  const unavailable = !setup || busy || !!task || savingSource || !!layoutPreview || !!demoPreview;
  const token = numberCheck?.setup === setup ? numberCheck?.token : undefined;
  const layoutModel = state.route_summary?.analyze_label;
  const layoutAllowed = canStartLayout(token, numberCheck?.approved, state.project.counts.runs, busy || !!task || savingSource);
  const repairOnly = setup?.can_repair_card;
  const redetect = redetectRequest(summary, token, state.project.counts.runs, unavailable, repairOnly || setup?.can_redetect_card);
  const retries = studentCard && paperSelected && selected === file?.source && token && !state.project.counts.runs
    ? cardRetryAction(numberMode, !!setup?.can_redetect_card, setup?.retry_answers ?? 0, needsBoxes, summary?.ready ?? 0)
    : undefined;
  const templateCount = setup?.blank.length ?? 0;
  const redoAllowed = !!token && templateCount > 0 && templateCount <= 2 && !busy && !task && !savingSource;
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

  useEffect(() => {
    setChoice(null);
    setPasted('');
    setCardStack(false);
  }, [state.project.id, setup?.card_mode]);

  const [subjects,setSubjects] = useState<SubjectSettings | null>(null);
  const [showRule, setShowRule] = useState(false);
  const [duplex,setDuplex] = useState(true);
  const [autoCardSide, setAutoCardSide] = useState(false);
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
    setSubjects(null);
    setShowRule(false);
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

  const canStartStack = setup && !templateCount && !hasExistingWork(setup);
  const showStack = canStartStack && stackMode && !setup.card_mode;
  const showCardStack = cardStack && canStartCardStack(setup);
  const cardFlow = studentCard || showCardStack;
  const canPickSide = showCardStack && !duplex && info.scan_capabilities?.feeder_duplex === true
    && usesWebScan(info.platform, state.devices);
  const pickSide = canPickSide && autoCardSide;
  useEffect(() => { setAutoCardSide(false); }, [canPickSide, state.project.id]);

  async function importGroup(method:'scan'|'files'|'mobile') {
    if (!setup || unavailable) return;
    const stack = method !== 'mobile' || mobileMode === 'stack';
    if (stack && (expected === null || !(showStack || showCardStack))) return;
    if (showCardStack && method === 'mobile') return;
    if (studentCard && !(method === 'mobile' && mobileMode === 'demo')) return;
    setBusy(true);
    const scanId = setScanning(method === 'scan');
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
        if (demo) {
          setChoice(null);
          setPasted('');
        }
        setSelectedIndex(demo ? cardAnswerFile(res.setup.context)?.index ?? 0 : 0);
        onNotify('已导入手机照片，请核对页序。');
      } else {
        const options = stackImportOptions(method, paths, duplex, showCardStack ? 'student_card' : source,
          pickSide ? 'auto' : undefined);
        const importId = options.source === 'pdf' ? crypto.getRandomValues(new Uint32Array(4)).join('-') : undefined;
        if (importId) {
          setPdfStatus({ message: '正在打开整叠 PDF…', cancellable: false });
          setPdfId(importId);
        }
        const res = await api.importStack({ ...options, import_id: importId }, scanId);
        setSetup(res.setup);
        onStateChange(res.state);
        setActiveTab('blank');
        setSelectedIndex(0);
        const warning = stackWarning(expected ?? undefined, res);
        setStackNotice(warning);
        setExpectedText('');
        if (showCardStack) {
          setCardStack(false);
          if (!cardScanWarning(res.setup)) {
            onNotify(`已导入 ${res.count} 份学生卡，含第一份。${warning ? '请核对份数和进纸情况。' : ''}`);
          }
        } else {
          onNotify(warning ? '已导入学生卷，请先核对份数和进纸情况。' : '已导入 ' + res.count + ' 份学生卷，请识别题目并核对答案。');
        }
      }
      setImgVersion(v => v + 1);
    } catch (e) { setError((e as Error).message); }
    finally {
      if (method === 'mobile') { setMobileMode(null); setMobile(null); }
      setPdfId('');
      setBusy(false);
      setScanning(false);
    }
  }

  const perCopy = duplex ? 2 : 1;

  function confirmAnswerReplacement() {
    return !setup?.card_mode || !file ||
      window.confirm(`这会替换当前的${file.label}（${file.count} 页）。确定导入新文件吗？`);
  }
  const incomplete = mobileMode === 'stack' && mobile &&
    (mobile.count % perCopy !== 0 || mobile.count < perCopy * (source === 'student' ? 1 : 2));

  async function handleImport(kind: 'blank' | 'context', opts?: {
    demo?: boolean; scan?: boolean; scanMode?: ScanMode; append?: boolean; answerKey?: boolean;
    cardPaper?: CardPaper;
  }) {
    if (!setup || unavailable || (opts?.append && (!allowAppend || kind !== 'blank'))) return;
    if (kind === 'blank' && cardFlow) return;
    const paper = opts?.cardPaper;
    if (paper && (!setup.card_mode || !templateCount || kind !== 'context')) return;
    const title =
      paper ? `选择${cardLabels[paper]}（PDF 或图片）` : kind === 'blank'
        ? `${opts?.append ? '追加背面或续页' : '选择' + sourceLabel}（PDF 或图片）`
        : opts?.answerKey
          ? opts?.demo?'选择教师示范卡（PDF 或图片）':'选择电子参考答案（PDF 或图片）'
          : '选择补充资料（PDF 或图片）';
    const paths = opts?.scan ? [] : await pickOpenFiles(title, ['pdf', 'png', 'jpg', 'jpeg']);
    if (!opts?.scan && paths.length === 0) return;
    if (kind === 'blank' && !opts?.append && (templateCount || hasExistingWork(setup))) {
      const items = [templateCount && '试卷模板', setup.has_questions && '题目与参考答案',
        setup.has_submissions && '学生作业', setup.has_batches && '批次、配对与批改记录',
        setup.card_mode && file?.label].filter(Boolean);
      if (!window.confirm('重新导入会清除当前的' + items.join('、') + '。确定替换吗？')) return;
    }
    if ((opts?.answerKey || paper) && !confirmAnswerReplacement()) return;
    setBusy(true);
    const scanId = setScanning(!!opts?.scan);
    setError(null);
    try {
      const res = await api.importSetupFiles(paper ? {
        ...cardPaperImport(paper, paths,
          opts?.scan ? (opts.scanMode === 'feeder_duplex' ? 'feeder_duplex' : 'feeder') : undefined),
        hanvon_batch_driver: false,
      } : {
        kind,
        paths,
        append: opts?.append,
        scan: opts?.scan, scan_mode: opts?.scanMode, duplex: opts?.scanMode === 'feeder_duplex', physical: opts?.scan,
        hanvon_batch_driver: opts?.scan && webScanHint ? false : undefined,
        ...importOptions(source, kind),
        teacher_demo:opts?.demo, answer_key: Boolean(opts?.answerKey),
      }, scanId);
      setSetup(res.setup);
      onStateChange(res.state);
      setActiveTab(kind);
      const added = setup.card_mode && kind === 'context' ? cardAnswerFile(res.setup.context) : null;
      if (setup.card_mode) {
        setChoice(paper && added?.source !== paper ? paper : null);
        setPasted('');
      }
      setSelectedIndex(opts?.append ? templateCount : added?.index ?? 0);
      setImgVersion((v) => v + 1);
      if (opts?.append) onNotify(`已追加 ${res.setup.blank.length - templateCount} 面，共 ${res.setup.blank.length} 面，请核对顺序。`);
      else if (paper) {
        if (added?.source !== paper) setError('未能确认对应试题的来源，请检查版本并重新导入。');
        else onNotify(`已导入${added.label} ${added.count} 页，请预览核对。尚未调用 AI。`);
      }
      else if (opts?.demo) onNotify('已添加教师示范卡，请点击「识别示范卡答案」');
      else if (added) onNotify(`已导入${added.label} ${added.count} 页，请核对页序。`);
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
    if (kind === 'blank' && studentCard) return false;
    if (kind === 'blank' && (setup.has_batches || setup.has_submissions)) {
      setError('已有学生作业或待配对扫描页，请先处理待配对页或新建作业。当前模板已保留。');
      return false;
    }
    const label = (kind === 'blank' ? setup.card_mode ? '空白卡' : '试题模板'
      : setup.context[index]?.card_paper ? '对应试题' : '补充资料与答案') + '第 ' + (index + 1) + ' 页';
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
    if (studentCard && (next.card_mode !== undefined || next.source || ((needsBoxes || requireFullCheck) && next.pasted))) return;
    if (next.card_mode === false && setup?.card_mode && hasPaper) {
      setError('当前已导入答题卡对应试题。请先移除对应试题页或新建作业，再切换普通练习。');
      return;
    }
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

  async function previewDemo() {
    if (unavailable || !setup?.has_questions || file?.source !== 'demo') return;
    if (!analyzeMenu(state).ready) { onOpenModels(); return; }
    setBusy(true);
    setError(null);
    try {
      setDemoPreview(await api.previewDemo());
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function previewLayout(redo = false) {
    if (unavailable || !token || (redo ? !redoAllowed : !studentCard || !layoutAllowed)) return;
    if (!analyzeMenu(state).ready || !layoutModel) { onOpenModels(); return; }
    setBusy(true);
    setError(null);
    try {
      const preview = await api.previewCardLayout({ layout_token: token, redo });
      if (!validPreview(preview) || preview.redo !== redo) throw new Error('无法核实遮挡图，未发送。请重新预览。');
      setLayoutPreview({ preview, token, model: layoutModel });
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function undoLayout() {
    if (!layoutUndo || unavailable || !token || layoutUndo.token !== token) return;
    setBusy(true);
    setError(null);
    try {
      const res = await api.editQuestionBatch({ action: 'undo', layout_token: token, undo_id: layoutUndo.id });
      setLayoutUndo(null);
      setNumberCheck(null);
      setImgVersion(v => v + 1);
      onStateChange(res.state);
      await load();
      onNotify('已恢复应用定位建议前的底图和题单。');
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function handleRedetect() {
    if (!redetect || !window.confirm(repairOnly
      ? '只补齐能核实题号和选项框的漏题？已有题框和答案保留，不调用模型。'
      : '在本机重新定位题框？保留原卡和试题，仅沿用题组、题号和题型都能对应的答案。')) return;
    setBusy(true);
    setError(null);
    try {
      const res = await api.redetectCard(redetect);
      setNumberCheck(null);
      onStateChange(res.state);
      setActiveTab('blank');
      setSelectedIndex(0);
      setImgVersion(v => v + 1);
      await load();
      onNotify(`${repairOnly ? '本机补漏' : '重新定位'}完成，共 ${res.questions.items.length} 题。`);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function handleAnalyze(retry?: CardRetry) {
    if (unavailable || checkScanFirst || waitForNumbers || (studentCard && !setup?.card_mode)) return;
    if (retry ? !retries || !token || (retry === 'locate_solve' && !redetect)
      : needsBoxes || (setup?.card_mode && !action.enabled)) return;
    if (!setup || setup.blank.length === 0) {
      setError(`请先导入${sourceLabel}。`);
      return;
    }
    if (!retry && numberMode === 'legacy' && redetect) {
      await handleRedetect();
      return;
    }
    if (!retry && (numberMode === 'review' || numberMode === 'legacy')) {
      onNotify(summary ? '剩余题目请先核号。' : '请先检查题号。');
      onGoStep(1);
      return;
    }
    if (!demoOmr && !analyzeMenu(state).ready) {
      onOpenModels();
      return;
    }
    const solve = setup.card_mode && paperSelected;
    if (retry) {
      const what = retry === 'locate_solve' ? '在本机重新定位题框，并用所选模型解题？' : '保留题框，用所选模型重新解题？';
      const privacy = selected === 'student' ? '请先遮住试题上的姓名、学号。' : '';
      if (!window.confirm(what + '\n只发送对应试题，可能产生费用。' + privacy + '\n未确认的自动答案可能更新，待核号题跳过。')) return;
    } else if (solve && selected === 'student' && !window.confirm('将把试题页发送给已配置的模型。请确认已遮住学生姓名、学号等信息，再开始解题。')) return;
    setBusy(true);
    setError(null);
    try {
      const started = await api.startAnalyze(retry ? { instructions, card_retry: retry, layout_token: token }
        : solve ? { instructions } : { instructions, ...answerOptions(source) });
      setTask(started);
      const finalSnap = await subscribeTask<{ question_count?: number; matched_count?: number; pending_count?: number }>(started.id, (snap) => setTask(snap));
      if (finalSnap.status === 'done') {
        const fresh = await api.projectState();
        onStateChange(fresh);
        if (retry === 'locate_solve') setImgVersion(v => v + 1);
        await load();
        const result = finalSnap.result;
        onNotify(result?.matched_count != null
          ? `${retry === 'locate_solve' ? '定位 ' + result.question_count + ' 题 · ' : ''}已匹配 ${result.matched_count} 题${result.pending_count ? ' · 待核号 ' + result.pending_count + ' 题' : ''}`
          : numberMode === 'partial' ? '已跳过待核号题，核号后可继续匹配。'
          : solve ? '匹配完成，请核对答案。'
          : `识别完成，共提取 ${finalSnap.result?.question_count ?? fresh.project.counts.questions} 道题`);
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
      setBusy(false);
    }
  }

  const pages = setup ? (activeTab === 'blank' ? setup.blank : setup.context) : [];
  const stackControls = (
    <fieldset disabled={unavailable} className="min-w-0 space-y-2 rounded-xl bg-teal-50 p-3 text-xs leading-5 text-teal-900">
      {showCardStack
        ? <p>只放同版学生卡。纸羽在本机抽取多份定位题框，全部进入第 3 步，包括第一份。学生填涂不会用作参考答案。</p>
        : <p>第一份是{sourceLabel}，{source === 'student' ? '也计入学生作业，识题时忽略手写。' : '从第二份开始计入学生作业。'}如需修改，请在上方切换来源。</p>}
      <div className="flex flex-wrap items-center gap-2">
        <select aria-label="整叠每份面数" value={duplex?'2':'1'} onChange={e=>setDuplex(e.target.value==='2')} className="rounded-lg bg-white p-2">
          <option value="2">每份双面，正背交替</option><option value="1">每份单面</option>
        </select>
        <label className="flex flex-wrap items-center gap-1">
          {showCardStack ? '预计学生卡份数' : '预计学生卷份数'}（选填）
          <input inputMode="numeric" value={expectedText} onChange={e=>setExpectedText(e.target.value)}
            aria-invalid={expected === null} placeholder="按份计" className="w-20 rounded-lg bg-white p-2" />
        </label>
      </div>
      {expected === null && <p role="alert" className="text-red-700">请填正整数，或留空跳过核数。</p>}
      {canPickSide && <label className="flex cursor-pointer items-center gap-1.5 font-medium">
        <input type="checkbox" checked={pickSide} className="shrink-0 accent-teal-700"
          onChange={e => setAutoCardSide(e.target.checked)} />
        双面采集，自动选正面
      </label>}
      {showCardStack && <p>{duplex ? '每人正面、背面依次交替，保留空白背面，关闭跳过空白页。'
        : pickSide ? '每张只取印刷面，最多 100 张。请关闭跳过空白页。'
        : '每人一面，请统一朝向。'}图片按页序编号。</p>}
      <fieldset disabled={expected === null} className="flex min-w-0 flex-wrap gap-2 [&_button]:rounded-lg [&_button]:bg-white [&_button]:p-2 [&_button:disabled]:opacity-50">
        <button onClick={()=>void importGroup('files')}>{showCardStack ? '整叠 PDF / 图片' : '整叠 PDF / 照片'}</button>
        <button onClick={()=>void importGroup('scan')}>输稿器整叠扫描</button>
        {!showCardStack && <button onClick={()=>setMobileMode('stack')}>手机上传整叠</button>}
      </fieldset>
    </fieldset>
  );
  const cardPrivacy = <p className="text-xs text-amber-900">
    底图可能含姓名、笔迹，请勿公开。讲评前逐页检查。
  </p>;
  const newProject = <button disabled={unavailable} onClick={async () => {
    setBusy(true);
    try { await onNewProject(); } finally { setBusy(false); }
  }}>另开新作业</button>;
  const currentIndex = selectedIndex < pages.length ? selectedIndex : 0;
  const current = pages[currentIndex] ?? null;
  const paperMatched = setup
    ? Object.entries(info.papers).find(([, dims]) => dims[0] === state.project.paper[0] && dims[1] === state.project.paper[1])?.[0]
    : undefined;

  return (
    <div className="flex h-full min-h-[490px] w-full flex-col gap-3 pb-3">
      {/* Top Action Bar */}
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-200 bg-white px-5 py-3">
        <div>
          <h1 className="text-base font-bold text-slate-900">1 · 导入试题与参考答案</h1>
          {!setup?.card_mode && <p className="mt-1 text-sm text-slate-500">
            {showStack ? '先选第一份来源和单双面，再导入全班作业。' : '选择试卷来源，导入后用 AI 识别题目与答案。'}
          </p>}
        </div>

        <div className="flex flex-wrap items-center gap-2.5">
          <div className="flex rounded-lg bg-slate-100 p-1 text-sm">
            {['普通练习','答题卡'].map((v,i)=><button key={v} disabled={unavailable || studentCard} className={'rounded-md px-3 py-1.5 '+(!!setup?.card_mode===!!i?'bg-teal-700 text-white':'text-slate-600')} onClick={()=>void handleSaveOptions({card_mode:!!i})}>{v}</button>)}
          </div>
          <AnalyzeModelPicker state={state} disabled={unavailable} setBusy={setBusy} setError={setError}
            onStateChange={onStateChange} onOpenModels={onOpenModels} />
          {!studentCard && state.project.counts.questions > 0 && (
            <button
              type="button"
              onClick={() => onGoStep(1)}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3.5 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50"
            >
              前往第 2 步核对答案
              <ArrowRight className="h-4 w-4" />
            </button>
          )}
          {!checkScanFirst && (!setup?.card_mode || (selected !== 'paste' && !(selected === 'demo' && state.project.counts.runs))) && <button
            type="button"
            disabled={unavailable || !setup?.blank.length || waitForNumbers || (!retries?.primary && (needsBoxes || (setup.card_mode && !action.enabled)))}
            onClick={() => void handleAnalyze(retries?.primary)}
            className="inline-flex items-center gap-2 rounded-lg bg-[#0D9488] px-4 py-2 text-sm font-medium text-white shadow-xs transition hover:bg-[#0F766E] disabled:opacity-50"
          >
            {task ? <Loader2 className="h-4 w-4 animate-spin" /> : <Sparkles className="h-4 w-4" />}
            {task ? '正在处理…' : numberMode === 'loading' ? '正在检查题号…'
              : retries?.primary === 'locate_solve' ? '本机重定位并解题'
              : retries?.primary === 'solve' ? 'AI 重新解题'
              : numberMode === 'legacy' && redetect ? '先重新定位'
              : numberMode === 'legacy' || numberMode === 'review' ? '去核号'
              : demoOmr === 'local' || (demoOmr === 'mixed' && !analyzeMenu(state).ready) ? '本机识别示范卡填涂'
              : setup?.card_mode ? action.label : source === 'student' ? 'AI 忽略学生笔迹并解题' : 'AI 识别题目与答案'}
          </button>}
          {setup?.card_mode && selected === 'demo' && file?.source === 'demo' && setup.has_questions && (
            <button type="button" disabled={unavailable || waitForNumbers}
              title="可先切换拆题模型。预览发送范围后再确认，重读可能计费。"
              className="rounded-lg border border-teal-700 px-3 py-2 text-sm font-medium text-teal-800 disabled:opacity-50"
              onClick={() => void previewDemo()}>用 AI 重读示范卡{state.project.counts.runs ? '（仅对照）' : ''}</button>
          )}
        </div>
      </div>

      {demoPreview && <DemoRereadModal preview={demoPreview} onClose={() => setDemoPreview(null)}
        onApplied={(next, count) => {
          setDemoPreview(null);
          setNumberCheck(null);
          onStateChange(next);
          void load();
          onNotify('已采用 ' + count + ' 道重读答案，请到第 2 步核对并确认。');
        }} />}
      {layoutPreview && <CardLayoutModal {...layoutPreview}
        current={(layoutPreview.preview.redo ? redoAllowed : layoutAllowed) && layoutPreview.token === token && layoutPreview.model === layoutModel && analyzeMenu(state).ready}
        onClose={() => setLayoutPreview(null)}
        onApplied={(next, count, undo) => {
          setLayoutUndo(undo);
          setLayoutPreview(null);
          setNumberCheck(null);
          setActiveTab('blank');
          setSelectedIndex(0);
          setImgVersion(v => v + 1);
          onStateChange(next);
          void load();
          onNotify(`已应用 ${count} 项定位建议。可继续匹配缺少的答案。`);
        }} />}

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
          <span role="status">{scanMessage || '正在连接扫描仪…'}</span>
          <button type="button" className="shrink-0 rounded-lg border border-red-200 bg-white px-3 py-1.5 text-red-700"
            disabled={stopping} onClick={stopScan}>停止扫描</button>
        </div>
      )}
      {scanWarning && (
        <div role="alert" className="max-h-28 shrink-0 overflow-y-auto break-words rounded-xl border border-red-300 bg-red-50 px-4 py-2 text-sm leading-5 text-red-900">
          <strong className="mr-2">请先检查学生卡</strong>{scanWarning}
        </div>
      )}
      {stackNotice && (
        <div role="alert" className="flex items-center gap-3 rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900">
          <span>{stackNotice}</span>
          <button className="ml-auto shrink-0 underline" onClick={() => setStackNotice('')}>知道了</button>
        </div>
      )}
      {error && (
        <div role="alert" className="rounded-xl border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700 whitespace-pre-line break-words">{error}</div>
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
      <div className="mx-auto grid min-h-[300px] w-full max-w-6xl flex-1 grid-cols-12 gap-3 px-3 lg:gap-5 lg:px-5">
        {/* Left Controls */}
        <div className="col-span-6 flex min-w-0 flex-col gap-4 overflow-y-auto pr-1 lg:col-span-5">
          <div className="rounded-2xl border border-slate-200 bg-white p-3 shadow-2xs lg:p-5">
            {subjects && <div className="mb-4 flex flex-wrap items-center gap-2 border-b border-slate-100 pb-3 text-sm">
              <label>本次学科 <select disabled={unavailable || setup?.has_questions}
                className="max-w-48 rounded-lg border border-slate-200 bg-white p-2 disabled:bg-slate-50" value={subjects.current ?? ''}
                onChange={e=>void changeSubject(e.target.value)}>
                {!subjects.current && <option value="" disabled>沿用原项目规则</option>}
                {subjects.current && !subjects.packs.some(p=>p.title===subjects.current) && <option>{subjects.current}</option>}
                {subjects.packs.filter(p=>!p.legacy).map(p=><option key={p.title}>{p.title}</option>)}
                {subjects.packs.some(p=>p.legacy) && <optgroup label="旧版规则">
                  {subjects.packs.filter(p=>p.legacy).map(p=><option value={p.title} key={p.title}>{p.title}（旧版）</option>)}
                </optgroup>}
              </select></label>
              {subjects.current_rule && <button type="button" className="text-teal-700" aria-expanded={showRule}
                onClick={()=>setShowRule(!showRule)}>{showRule ? '收起规则' : '查看规则'}</button>}
              {!setup?.has_questions && <button type="button" disabled={unavailable}
                className="text-slate-600 disabled:opacity-50" onClick={()=>void changeSubject()}>导入规则包</button>}
              {subjects.current_rule && showRule && <div className="basis-full space-y-1.5 rounded-lg bg-slate-50 p-3 text-xs leading-5 text-slate-700">
                <div className="font-semibold">{subjects.current} · 本次作业规则</div>
                {subjects.current_rule.split('\n').map((line, i) => <p className="[overflow-wrap:anywhere]" key={i}>{line}</p>)}
              </div>}
            </div>}
            {webScanHint && !studentCard && <p className="mb-3 rounded-lg bg-teal-50 p-2 text-xs leading-5 text-teal-900">{webScanHint}</p>}
            {setup?.card_mode ? <div className="space-y-3 text-sm text-slate-700 [&_button]:rounded-lg [&_button]:border [&_button]:border-teal-200 [&_button]:px-2 [&_button]:py-1.5 [&_button]:text-teal-800 [&_button:disabled]:opacity-40">
              <fieldset disabled={unavailable} className="min-w-0 space-y-2">
                <legend className="w-full">
                  <div className="flex flex-wrap items-center justify-between gap-1">
                    <span className="font-semibold">① {studentCard ? '学生卡定位底图' : '准备答题卡'}{templateCount > 0 && ` · ${templateCount} 页`}</span>
                    {studentCard && <span className="text-xs">{newProject}</span>}
                  </div>
                </legend>
                {templateCount > 0 && <div className="flex flex-wrap items-center gap-2 text-xs">
                  <button type="button" disabled={!redoAllowed || unavailable} onClick={() => void previewLayout(true)}
                    title="按上方拆题模型独立读整面，先预览遮挡图再确认发送">
                    AI 重新定位{state.project.counts.runs || numberCheck?.approved ? '（仅对照）' : ''}
                  </button>
                  {layoutUndo && layoutUndo.token === token && <button type="button" onClick={() => void undoLayout()}>撤销应用定位</button>}
                  <span className="text-slate-500">可在上方切换拆题模型，发送前逐面预览。</span>
                </div>}
                {studentCard ? <>
                  <div className="flex flex-wrap items-center gap-1.5 text-xs">
                    <span className="mr-auto">{needsBoxes ? '未找到题框' : summary === undefined ? '正在检查题号…' : !summary ? '请检查题号'
                      : `${questionCount} 题${summary.pending ? ' · 待核号 ' + summary.pending : ''}`}</span>
                    <button type="button" disabled={!redetect} onClick={() => void handleRedetect()}
                      title={repairOnly ? '只补漏题，保留已有题框和答案' : setup.can_redetect_card === false ? '保留手动编辑、确认或已批改的题框' : '在本机重新识别，不调用模型'}>
                      {repairOnly ? '本机补漏' : '本机重定位'}</button>
                    <button type="button" disabled={!layoutAllowed || unavailable} onClick={() => void previewLayout()}
                      title={state.project.counts.runs || numberCheck?.approved ? '已批改或已确认整卡题框' : '先在本机预览遮挡图'}>AI 补定位</button>
                    {!checkScanFirst && <button onClick={() => onGoStep(1)}>{needsBoxes ? '去第 2 步补框' : requireFullCheck ? '去核号' : '第 2 步核对'}</button>}
                  </div>
                  {cardPrivacy}
                </> : <>
                  <div className="flex flex-wrap gap-1.5 text-xs">
                    <button aria-pressed={!showCardStack} className="aria-pressed:bg-teal-100"
                      onClick={() => setCardStack(false)}>空白卡</button>
                    <button aria-pressed={showCardStack} disabled={!canStartCardStack(setup)} className="aria-pressed:bg-teal-100"
                      onClick={() => setCardStack(true)}>学生整叠卡（无空白卡）</button>
                  </div>
                  {!canStartCardStack(setup) && <div className="flex flex-wrap items-center gap-1 text-xs text-slate-500">
                    请在空作业中导入整叠学生卡。{newProject}
                  </div>}
                  {showCardStack ? <>{stackControls}{cardPrivacy}</> : <>
                    <p className="text-xs leading-5">只放一份未作答的卡，用来定位题框。双面请按正、背顺序。重新导入会替换原模板和答案。</p>
                    <div className="flex flex-wrap gap-2">
                      <button onClick={()=>void handleImport('blank')}>导入空白卡 PDF / 图片</button>
                      {scanButtons('template')}
                      {canStartStack && <button disabled={unavailable} onClick={()=>setMobileMode('template')}>手机上传{sourceLabel}</button>}
                    </div>
                  </>}
                </>}
              </fieldset>
              {!checkScanFirst && <fieldset disabled={!templateCount || unavailable} className="min-w-0 space-y-2 border-t border-slate-100 pt-2">
                <legend className="font-semibold">② 提供答案</legend>
                <div className="grid grid-cols-2 gap-1.5 text-xs">
                  {(['demo', 'key', 'paste', 'paper'] as const).map(option => (
                    <button type="button" key={option} aria-pressed={option === 'paper' ? paperSelected : option === selected}
                      className="aria-pressed:bg-teal-100 aria-pressed:font-bold aria-pressed:ring-1 aria-pressed:ring-teal-600"
                      onClick={() => setChoice(option === 'paper'
                        ? (paperSelected ? selected : file?.source === 'student' ? 'student' : 'blank') : option)}>
                      {option === 'paper' ? '对应试题 · AI 解题' : cardLabels[option]}
                    </button>
                  ))}
                </div>
                {file && <div className="flex flex-wrap items-center gap-1.5 rounded-lg bg-slate-50 p-2 text-xs">
                  <span className="mr-auto">当前文件 · {file.label} {file.count} 页</span>
                  <button type="button" onClick={() => {
                    setActiveTab('context'); setSelectedIndex(file.index);
                  }}>预览</button>
                </div>}
                {file?.source === 'mixed' && <p role="alert" className="text-xs text-amber-800">答案页来源不一致，请重新导入一份完整文件。</p>}
                {file && file.source !== 'mixed' && file.source !== selected && selected !== 'paste' &&
                  <p className="text-xs text-amber-800">请选择新文件或扫描，确认替换后才能使用此来源。</p>}
                {selected === 'demo' && <>
                  <p className="text-xs">使用同版、同页序示范卡。只补空题，保留已有答案和评分规则。{requireFullCheck && '先核号再识别。'}</p>
                  <div className="flex flex-wrap gap-2">
                    <button onClick={()=>void handleImport('context',{answerKey:true,demo:true})}>导入教师示范卡</button>
                    {scanButtons('demo')}
                    <button onClick={()=>{if (confirmAnswerReplacement()) setMobileMode('demo');}}>手机上传示范卡</button>
                  </div>
                </>}
                {selected === 'key' && <button onClick={()=>void handleImport('context',{answerKey:true})}>导入电子答案 PDF / 图片</button>}
                {selected === 'paste' && <>
                  <textarea value={pasted} onChange={e=>setPasted(e.target.value)} placeholder="例如 1-5 ECABD。跨组重号时每行写题组名，如 二·任务一：1-4 ABAB" className="w-full rounded-lg border border-slate-200 p-2"/>
                  <button disabled={needsBoxes||requireFullCheck||!setup.has_questions||!pasted.trim()} onClick={()=>void handleSaveOptions({pasted})}>{requireFullCheck ? '核号后填入答案' : '填入答案并核对'}</button>
                </>}
                {paperSelected && <>
                  <div className="flex flex-wrap gap-x-4 gap-y-1">
                    {(['blank', 'student'] as const).map(kind => (
                      <label key={kind} className="flex items-center gap-1">
                        <input type="radio" name="card-paper" className="accent-teal-700"
                          checked={selected === kind} onChange={() => setChoice(kind)} />
                        {cardLabels[kind]}
                      </label>
                    ))}
                  </div>
                  {selected === 'student' && <p className="text-xs text-amber-800">请遮住姓名、学号。原图保留笔迹。</p>}
                  {(retries?.combined || retries?.solve) && <div className="flex flex-wrap gap-1.5 text-xs">
                    {retries.combined && <button type="button" disabled={!redetect}
                      onClick={() => void handleAnalyze('locate_solve')}>本机重定位并解题</button>}
                    {retries.solve && <button type="button" onClick={() => void handleAnalyze('solve')}>AI 重新解题</button>}
                  </div>}
                  <div className="flex flex-wrap gap-1.5 text-xs">
                    <button onClick={() => void handleImport('context', { cardPaper: selected })}>导入试题 PDF / 图片</button>
                    {(['feeder', 'feeder_duplex'] as const).map(scanMode =>
                      <button key={scanMode} onClick={() => void handleImport('context', { cardPaper: selected, scan: true, scanMode })}>
                        输稿器{scanMode === 'feeder' ? '单面' : '双面'}扫描
                      </button>)}
                  </div>
                </>}
                {selected !== 'paste' && <p className="text-xs leading-5 text-slate-600">
                  {paperSelected ? '点击解题才会将试题图片发给所选模型，按印刷题独立解题。'
                    : demoOmr === 'local' ? '在本机对齐空白卡并读取填涂，无需密钥，不上传示范卡。'
                    : demoOmr === 'mixed' ? (analyzeMenu(state).ready
                      ? '涂卡题本机读取。含其他空题的示范卡将整页发给所选模型，可能计费。请先检查姓名和学号。'
                      : '先在本机读取涂卡题。其他题可手填，或配置模型后再识别。')
                    : selected === 'demo' && setup.has_questions ? '识别时将有空题的示范卡整页发给所选模型，可能计费。请先检查姓名和学号。'
                    : '点击识别才会将答案图片发给所选模型。'}
                  {numberMode === 'partial' && '待核号题留空。'}
                </p>}
                {studentCard && webScanHint && (paperSelected || selected === 'demo') &&
                  <details className="text-xs text-slate-600"><summary className="cursor-pointer">扫描纸型 · {paperMatched ?? state.project.paper.join(' × ') + ' mm'}</summary>{webScanHint}</details>}
                {!studentCard && templateCount > 0 && !setup.has_questions && (paperSelected || selected === 'paste') &&
                  <div className="text-xs leading-5 text-amber-800">
                    空白卡尚无题框，请先到第 2 步新增题目、校对题号与题框，再返回此处。
                    <button onClick={() => onGoStep(1)}>去校对题框</button>
                  </div>}
              </fieldset>}
              {!cardFlow && <>
                <button disabled={busy||!setup.has_questions} onClick={async()=>{try{const path=await pickSaveFile('保存已确认的模板','答题卡模板.gradedesk.json',['json']);if(path){await api.saveCardTemplate(path);onNotify('答题卡模板已保存')}}catch(e){setError((e as Error).message)}}}>保存已确认模板</button>
              </>}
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
            {showStack && <div className="mt-3">{stackControls}</div>}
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
                  <option value="">自定义：{state.project.paper[0]} × {state.project.paper[1]} mm</option>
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
        <div className="col-span-6 flex min-h-0 min-w-0 flex-col rounded-2xl border border-slate-200 bg-white shadow-2xs lg:col-span-7">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 px-3 py-2">
            <div className="flex flex-wrap items-center gap-1">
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
                {cardFlow ? '学生卡底图' : setup?.card_mode ? '空白卡' : '试题模板'}（{templateCount}）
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
                {setup?.card_mode ? '试题与答案' : '补充资料与答案'}（{setup?.context.length ?? 0}）
              </button>
            </div>

            {current && !(studentCard && activeTab === 'blank') && (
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
              <p className="text-sm">尚未导入{activeTab === 'blank' ? (cardFlow ? '学生卡' : setup?.card_mode ? '空白卡' : '试题模板') : (setup?.card_mode ? '试题或答案' : '补充资料')}</p>
              <p className="text-xs">点击左侧按钮导入 PDF 或高清试卷照片</p>
            </div>
          ) : (
            <div className="flex min-h-0 flex-1 flex-col">
              <div className="flex min-h-0 flex-1 items-center justify-center overflow-auto bg-[#DCE3E8]/60 p-4">
                {current && (
                  <img onContextMenu={e=>{e.preventDefault();if(!unavailable && !(studentCard && activeTab === 'blank'))void handleDelete(activeTab,current.index)}}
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
                    <span className="max-w-[120px] truncate">{pg.card_paper ? cardLabels[pg.card_paper] : pg.name}</span>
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
