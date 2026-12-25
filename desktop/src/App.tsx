import { useCallback, useEffect, useRef, useState } from 'react';
import {
  AlertCircle,
  Check,
  Circle,
  FileText,
  FolderOpen,
  GraduationCap,
  Home,
  Loader2,
  Power,
  Save,
  SaveAll,
  Settings,
  Sparkles,
  Users,
} from 'lucide-react';
import {
  ApiError,
  api,
  getBackendConfig,
  isStandaloneWebRuntime,
  pickOpenFile,
  pickSaveFile,
  waitForBackend,
} from './api';
import { ClassModal } from './components/ClassModal';
import { EquipmentModal } from './components/EquipmentModal';
import { HomeView } from './components/HomeView';
import { LearningModal } from './components/LearningModal';
import { LogsModal } from './components/LogsModal';
import { Modal } from './components/Modal';
import { ModelsModal } from './components/ModelsModal';
import { Step1SetupView } from './components/Step1SetupView';
import { Step2AnswersView } from './components/Step2AnswersView';
import { Step3GradingView } from './components/Step3GradingView';
import { Step4ReviewView } from './components/Step4ReviewView';
import { Step5PrintView } from './components/Step5PrintView';
import type { BackendConfig, Classroom, DraftInfo, RecentProject, SystemInfo, TaskSnapshot, WorkspaceState } from './types';

type ActiveView = 'home' | number;

export default function App() {
  const [backend, setBackend] = useState<BackendConfig | null>(null);
  const [info, setInfo] = useState<SystemInfo | null>(null);
  const [state, setState] = useState<WorkspaceState | null>(null);
  const [classes, setClasses] = useState<Classroom[]>([]);
  const [recent, setRecent] = useState<RecentProject[]>([]);
  const [draft, setDraft] = useState<DraftInfo | null>(null);

  const [view, setView] = useState<ActiveView>('home');
  const viewRef = useRef<ActiveView>(view);
  viewRef.current = view;
  const [grading, setGrading] = useState(false);
  const [step1Task, setStep1Task] = useState<TaskSnapshot | null>(null);
  const [activeBatchId, setActiveBatchId] = useState('');
  const [openSequence, setOpenSequence] = useState(0);
  const [trialSignal, setTrialSignal] = useState(0);
  const [bootError, setBootError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [toast, setToast] = useState<string | null>(null);
  const [taskMessage, setTaskMessage] = useState<string | null>(null);

  const [classesOpen, setClassesOpen] = useState(false);
  const [learningOpen, setLearningOpen] = useState(false);
  const [modelsOpen, setModelsOpen] = useState(false);
  const [equipmentOpen, setEquipmentOpen] = useState(false);
  const [logsOpen, setLogsOpen] = useState(false);
  const [stopped, setStopped] = useState(false);
  const [conflict, setConflict] = useState<{
    message: string;
    code?: string;
    targetPath: string | null;
    pendingAction: 'save' | 'open' | 'new';
  } | null>(null);

  const notify = useCallback((msg: string) => {
    setTaskMessage(null);
    setToast(msg);
  }, []);

  useEffect(() => {
    if (!toast) return;
    const timer = window.setTimeout(() => setToast(null), 3200);
    return () => window.clearTimeout(timer);
  }, [toast]);

  const refreshInfo = useCallback(async () => {
    setInfo(await api.systemInfo());
  }, []);

  const refreshAll = useCallback(async () => {
    const [nextState, nextClasses, nextRecent, nextDraft] = await Promise.all([
      api.projectState(),
      api.listClasses(false),
      api.recentProjects(),
      api.draftInfo().catch(() => null),
    ]);
    setState(nextState);
    setClasses(nextClasses.items);
    setRecent(nextRecent.items);
    setDraft(nextDraft?.exists ? nextDraft : null);
  }, []);

  useEffect(() => {
    let cancelled = false;
    async function boot() {
      try {
        const cfg = await getBackendConfig();
        await waitForBackend();
        const sysInfo = await api.systemInfo();
        if (cancelled) return;
        setBackend(cfg);
        setInfo(sysInfo);
        await refreshAll();
      } catch (e) {
        if (!cancelled) setBootError((e as Error).message);
      }
    }
    void boot();
    return () => {
      cancelled = true;
    };
  }, [refreshAll]);

  useEffect(() => {
    if (!backend || view !== 'home') return;
    let active = true;
    const reloadRecent = () => {
      void api.recentProjects().then(({ items }) => {
        if (active) setRecent(items);
      }).catch(() => undefined);
    };
    window.addEventListener('focus', reloadRecent);
    return () => { active = false; window.removeEventListener('focus', reloadRecent); };
  }, [backend, view]);

  async function withBusy(fn: () => Promise<void>) {
    setBusy(true);
    try {
      await fn();
    } catch (e) {
      notify(`操作失败：${(e as Error).message}`);
    } finally {
      setBusy(false);
    }
  }

  async function handleNewProject(discardUnsaved = false) {
    setBusy(true);
    try {
      const next = await api.newProject(discardUnsaved);
      setConflict(null);
      setState(next);
      setView(0);
      notify('已新建空白作业项目');
    } catch (e) {
      if (e instanceof ApiError && e.status === 409 && !discardUnsaved) {
        if (e.code === 'task_busy') {
          notify(e.message);
        } else {
          setConflict({ message: e.message, code: e.code, targetPath: state?.project.path ?? null, pendingAction: 'new' });
        }
      } else {
        notify(`操作失败：${(e as Error).message}`);
      }
    } finally {
      setBusy(false);
    }
  }

  async function handleOpenPicker() {
    const path = await pickOpenFile('打开 GradeDesk 项目', ['json']);
    if (!path) return;
    await handleOpenRecent(path);
  }

  async function handleOpenRecent(path: string, discardUnsaved = false) {
    setBusy(true);
    try {
      const next = await api.openProject(path, discardUnsaved);
      setActiveBatchId('');
      setOpenSequence((seq) => seq + 1);
      setConflict(null);
      setState(next);
      const [rec, nextDraft] = await Promise.all([api.recentProjects(), api.draftInfo().catch(() => null)]);
      setRecent(rec.items);
      setDraft(nextDraft?.exists ? nextDraft : null);
      setView(0);
      const notice = next.notices?.length ? `（提示：${next.notices.join('；')}）` : '';
      notify(`已打开：${next.project.name}${notice}`);
    } catch (e) {
      if (e instanceof ApiError && e.status === 409 && !discardUnsaved) {
        if (e.code === 'task_busy') {
          notify(e.message);
        } else {
          setConflict({ message: e.message, code: e.code, targetPath: path, pendingAction: 'open' });
        }
      } else {
        notify(`操作失败：${(e as Error).message}`);
      }
    } finally {
      setBusy(false);
    }
  }

  async function handleSave(saveAs = false) {
    let targetPath: string | undefined;
    if (saveAs && state) {
      const picked = await pickSaveFile(
        '另存为 GradeDesk 项目',
        `${state.project.name || '作业项目'}.gradedesk.json`,
        ['json'],
      );
      if (!picked) return;
      targetPath = picked;
    }
    setBusy(true);
    try {
      const next = await api.saveProject(targetPath);
      setConflict(null);
      setState(next);
      const rec = await api.recentProjects();
      setRecent(rec.items);
      notify(`已保存：${next.project.name}`);
    } catch (e) {
      if (e instanceof ApiError && e.status === 409 && !saveAs) {
        if (e.code === 'task_busy') {
          notify(e.message);
        } else {
          setConflict({ message: e.message, code: e.code, targetPath: state?.project.path ?? null, pendingAction: 'save' });
        }
      } else {
        notify(`操作失败：${(e as Error).message}`);
      }
    } finally {
      setBusy(false);
    }
  }

  async function handleWorkingClass(classId: string) {
    await withBusy(async () => {
      const next = await api.setWorkingClass(classId);
      setState(next);
    });
  }

  async function handleShutdown() {
    await withBusy(async () => {
      await api.shutdown();
      setStopped(true);
      window.setTimeout(() => {
        try {
          window.close();
        } catch {
          // browsers may block closing tabs not opened by script
        }
      }, 250);
    });
  }

  if (stopped) {
    return (
      <div className="flex h-full items-center justify-center bg-[#F6F8FA] p-8">
        <div className="max-w-md rounded-2xl border border-slate-200 bg-white p-7 text-center shadow-lg">
          <h1 className="text-base font-semibold text-slate-900">纸羽本地服务已安全退出</h1>
          <p className="mt-2.5 text-sm text-slate-600">当前进度与草稿已保存，你可以直接关闭此窗口。</p>
        </div>
      </div>
    );
  }

  if (bootError) {
    return (
      <div className="flex h-full items-center justify-center bg-[#F6F8FA] p-8">
        <div className="max-w-lg rounded-2xl border border-red-200 bg-white p-7 shadow-lg">
          <div className="flex items-center gap-2.5 text-red-600">
            <AlertCircle className="h-5 w-5" />
            <h1 className="text-base font-semibold">无法连接本地 Python 核心引擎</h1>
          </div>
          <p className="mt-3 text-sm leading-relaxed text-slate-600">{bootError}</p>
          <p className="mt-2 text-xs text-slate-500">
            如持续无法启动，请检查本机日志目录（macOS: ~/.cache/GradeDesk/logs，Windows: %LOCALAPPDATA%\GradeDesk\logs）。
          </p>
          <div className="mt-5 flex flex-wrap items-center gap-2.5">
            <button
              type="button"
              onClick={() => window.location.reload()}
              className="rounded-lg bg-[#0D9488] px-4 py-2 text-sm font-medium text-white hover:bg-[#0F766E]"
            >
              重试连接
            </button>
          </div>
        </div>
      </div>
    );
  }

  if (!state || !info || !backend) {
    return (
      <div className="flex h-full flex-col items-center justify-center gap-3 bg-[#F6F8FA] text-slate-500">
        <Loader2 className="h-7 w-7 animate-spin text-[#0D9488]" />
        <p className="text-sm">正在启动纸羽本地核心引擎…</p>
      </div>
    );
  }

  const saveLabel = state.project.dirty
    ? '有未保存修改'
    : state.project.path
      ? '已保存'
      : state.project.has_content
        ? '本机草稿'
        : '未保存';

  return (
    <div className="flex h-full w-full overflow-hidden bg-[#F6F8FA]">
      {/* Dark Brand Sidebar */}
      <aside className="flex w-[224px] shrink-0 flex-col bg-[#0E232B] text-[#D8E6E9] select-none">
        <div className="flex items-center gap-2.5 px-4 pt-5 pb-4">
          <img src="./logo.png" alt="纸羽" className="h-9 w-9 rounded-lg object-cover shadow-xs" />
          <div className="min-w-0">
            <div className="truncate text-sm font-bold tracking-wide text-white">纸羽 · GradeDesk</div>
            <div className="text-[11px] text-[#9AB2B8]">3.0 · 本地工作台</div>
          </div>
        </div>

        <div className="mx-3 h-px bg-[#18333B]" />

        <nav className="flex-1 space-y-1 overflow-y-auto px-2.5 py-3">
          <button
            type="button"
            onClick={() => setView('home')}
            className={`flex w-full items-center gap-2.5 rounded-lg px-3 py-2 text-sm font-medium transition ${
              view === 'home'
                ? 'bg-[#163F45] text-white'
                : 'text-[#D8E6E9] hover:bg-[#18333B] hover:text-white'
            }`}
          >
            <Home className="h-4 w-4 text-teal-400" />
            作业首页
          </button>

          <div className="pt-2 pb-1 px-3 text-[11px] font-medium uppercase tracking-wider text-[#7A959C]">
            批改流程
          </div>

          {state.steps.names.map((name, idx) => {
            const stepStatus = state.steps.states[idx];
            const active = view === idx;
            const pending = idx === 3 ? state.steps.pending_review : 0;
            return (
              <button
                key={name}
                type="button"
                onClick={() => setView(idx)}
                className={`flex w-full items-center justify-between rounded-lg px-3 py-2 text-sm transition ${
                  active
                    ? 'bg-[#163F45] font-medium text-white'
                    : 'text-[#D8E6E9] hover:bg-[#18333B] hover:text-white'
                }`}
              >
                <span className="flex items-center gap-2.5 truncate">
                  {(idx === 0 && step1Task) || (idx === 2 && grading) ? (
                    <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin text-teal-400" />
                  ) : stepStatus === '已完成' ? (
                    <Check className="h-3.5 w-3.5 shrink-0 text-teal-400" />
                  ) : stepStatus === '进行中' ? (
                    <span className="h-2.5 w-2.5 shrink-0 rounded-full bg-[#D99B4E]" />
                  ) : (
                    <Circle className="h-3 w-3 shrink-0 text-[#657D83]" />
                  )}
                  <span className="truncate">
                    {idx + 1} &nbsp;{name}
                  </span>
                </span>
                {pending > 0 && (
                  <span className="ml-2 rounded-full bg-[#FEF3C7] px-1.5 py-0.5 font-mono text-[11px] font-bold text-[#854D0E]">
                    {pending}
                  </span>
                )}
              </button>
            );
          })}
        </nav>

        <div className="space-y-1 border-t border-[#18333B] p-2.5">
          <button
            type="button"
            onClick={() => setClassesOpen(true)}
            className="flex w-full items-center gap-2.5 rounded-lg px-3 py-2 text-sm text-[#D8E6E9] transition hover:bg-[#18333B] hover:text-white"
          >
            <Users className="h-4 w-4 text-[#9AB2B8]" />
            班级与花名册
          </button>
          <button
            type="button"
            onClick={() => setLearningOpen(true)}
            className="flex w-full items-center gap-2.5 rounded-lg px-3 py-2 text-sm text-[#D8E6E9] transition hover:bg-[#18333B] hover:text-white"
          >
            <GraduationCap className="h-4 w-4 text-[#9AB2B8]" />
            班级讲评与学情
          </button>
          <button
            type="button"
            onClick={() => setEquipmentOpen(true)}
            className="flex w-full items-center gap-2.5 rounded-lg px-3 py-2 text-sm text-[#D8E6E9] transition hover:bg-[#18333B] hover:text-white"
          >
            <Settings className="h-4 w-4 text-[#9AB2B8]" />
            设备与样式设置
          </button>
          <button
            type="button"
            onClick={() => setLogsOpen(true)}
            className="flex w-full items-center gap-2.5 rounded-lg px-3 py-2 text-sm text-[#D8E6E9] transition hover:bg-[#18333B] hover:text-white"
          >
            <FileText className="h-4 w-4 text-[#9AB2B8]" />
            运行日志与诊断
          </button>
          {isStandaloneWebRuntime() && (
            <button
              type="button"
              disabled={busy}
              onClick={() => void handleShutdown()}
              className="flex w-full items-center gap-2.5 rounded-lg px-3 py-2 text-sm text-[#D8E6E9] transition hover:bg-[#18333B] hover:text-white disabled:opacity-50"
            >
              <Power className="h-4 w-4 text-[#9AB2B8]" />
              安全退出服务
            </button>
          )}
        </div>
      </aside>

      {/* Main Content Area */}
      <div className="flex min-w-0 flex-1 flex-col">
        {/* Top Header Bar */}
        <header className="flex h-14 shrink-0 items-center justify-between border-b border-slate-200 bg-white px-5">
          <div className="flex min-w-0 items-center gap-3">
            <span className="truncate text-sm font-semibold text-slate-900">{state.project.name}</span>
            <span
              className={`inline-flex items-center gap-1.5 text-xs ${
                state.project.dirty
                  ? 'text-amber-700'
                  : state.project.path
                    ? 'text-teal-700'
                    : 'text-slate-400'
              }`}
            >
              <span
                className={`h-1.5 w-1.5 rounded-full ${
                  state.project.dirty
                    ? 'bg-amber-500'
                    : state.project.path
                      ? 'bg-teal-500'
                      : 'bg-slate-300'
                }`}
              />
              {saveLabel}
            </span>
          </div>

          <div className="flex items-center gap-2">
            <button
              type="button"
              disabled={busy}
              onClick={() => void handleOpenPicker()}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 transition hover:bg-slate-50 disabled:opacity-50"
            >
              <FolderOpen className="h-3.5 w-3.5" />
              打开
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() => void handleSave(false)}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 transition hover:bg-slate-50 disabled:opacity-50"
            >
              <Save className="h-3.5 w-3.5" />
              保存
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() => void handleSave(true)}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 transition hover:bg-slate-50 disabled:opacity-50"
            >
              <SaveAll className="h-3.5 w-3.5" />
              另存为
            </button>

            <button
              type="button"
              onClick={() => setModelsOpen(true)}
              title={
                state.route_summary?.fast_label
                  ? `当前快速链路：${state.route_summary.fast_label}`
                  : '点击配置 AI 模型与工序路由'
              }
              className={`ml-1 inline-flex items-center gap-1.5 rounded-full px-3 py-1.5 text-xs font-medium transition ${
                state.model_configured
                  ? 'bg-[#E6F5F2] text-[#0F766E] hover:bg-teal-100'
                  : 'bg-slate-100 text-slate-600 hover:bg-slate-200'
              }`}
            >
              <Sparkles className="h-3.5 w-3.5" />
              <span>
                {state.model_configured
                  ? `${state.route_summary?.active_vendor_name || '模型'} 已就绪`
                  : '模型未配置'}
              </span>
              {state.model_configured && state.route_summary?.heterogeneous && (
                <span className="rounded-full bg-indigo-100 px-1.5 py-0.2 text-[10px] font-semibold text-indigo-700">
                  异构
                </span>
              )}
              {state.model_configured && state.route_summary?.local_only && (
                <span className="rounded-full bg-emerald-100 px-1.5 py-0.2 text-[10px] font-semibold text-emerald-700">
                  离线
                </span>
              )}
            </button>
          </div>
        </header>

        {/* Scrollable Workspace */}
        <main className="min-h-0 flex-1 overflow-y-auto">
          {/* 首批会升级题框版本，切步或升级都不能中断批改订阅。重开同一文件才重置草稿。 */}
          <Step3GradingView
              activeBatchId={activeBatchId} setActiveBatchId={setActiveBatchId}
            key={`grade:${state.project.id}:${openSequence}`}
            visible={view === 2}
            trialSignal={trialSignal}
            onGrading={setGrading}
            backend={backend}
            info={info}
            state={state}
            classes={classes}
            onStateChange={setState}
            onNotify={notify}
            onOpenModels={() => setModelsOpen(true)}
            onGoStep={(idx) => setView(idx)}
          />
          {view === 'home' ? (
            <HomeView
              state={state}
              classes={classes}
              recent={recent}
              draft={draft}
              busy={busy}
              onSelectWorkingClass={(cid) => void handleWorkingClass(cid)}
              onNewProject={() => void handleNewProject()}
              onOpenProjectPicker={() => void handleOpenPicker()}
              onOpenRecent={(p) => void handleOpenRecent(p)}
              onOpenClasses={() => setClassesOpen(true)}
              onOpenEquipment={() => setEquipmentOpen(true)}
              onOpenModels={() => setModelsOpen(true)}
              onEnterStep={(idx) => setView(idx)}
            />
          ) : view === 0 ? (
            <Step1SetupView
              backend={backend}
              info={info}
              state={state}
              onStateChange={setState}
              onNotify={notify}
              onOpenModels={() => setModelsOpen(true)}
              onGoStep={(idx) => { if (viewRef.current === 0) setView(idx); }}
              task={step1Task}
              onTaskChange={setStep1Task}
            />
          ) : view === 1 ? (
            <Step2AnswersView
              backend={backend}
              state={state}
              onStateChange={setState}
              onNotify={notify}
              onGoStep={(idx) => setView(idx)}
              onTrialFirst={() => setTrialSignal((n) => n + 1)}
              onTaskProgress={setTaskMessage}
            />
          ) : view === 2 ? null : view === 3 ? (
            <Step4ReviewView
              activeBatchId={activeBatchId} setActiveBatchId={setActiveBatchId}
              key={`review:${state.project.id}:${state.project.revision}`}
              grading={grading}
              backend={backend}
              state={state}
              onStateChange={setState}
              onNotify={notify}
              onGoStep={(idx) => setView(idx)}
            />
          ) : (
            <Step5PrintView
              activeBatchId={activeBatchId} setActiveBatchId={setActiveBatchId}
              state={state}
              onStateChange={setState}
              onNotify={notify}
              onOpenEquipment={() => setEquipmentOpen(true)}
              onOpenLearning={() => setLearningOpen(true)}
            />
          )}
        </main>

        {/* Status Footer */}
        <footer className="flex h-8 shrink-0 items-center justify-between border-t border-slate-200 bg-white px-5 text-xs text-slate-400">
          <span>{toast ?? taskMessage ?? '就绪'}</span>
          <span className="font-mono">
            {backend.url.replace('http://', '')} · {state.project.paper[0]}×{state.project.paper[1]}mm
          </span>
        </footer>
      </div>

      {/* Modals */}
      <ClassModal
        open={classesOpen}
        onClose={() => setClassesOpen(false)}
        onUpdated={refreshAll}
        onNotify={notify}
      />
      <LearningModal
        open={learningOpen}
        classes={classes}
        onClose={() => setLearningOpen(false)}
        onNotify={notify}
      />
      <ModelsModal
        open={modelsOpen}
        info={info}
        onClose={() => setModelsOpen(false)}
        onSaved={refreshAll}
        onNotify={notify}
      />
      <EquipmentModal
        open={equipmentOpen}
        info={info}
        onClose={() => setEquipmentOpen(false)}
        onSaved={async () => { await refreshAll(); await refreshInfo(); }}
        onNotify={notify}
      />
      <LogsModal
        open={logsOpen}
        onClose={() => setLogsOpen(false)}
        onNotify={notify}
      />
      <Modal
        open={Boolean(conflict)}
        title={conflict?.code === 'review_sidecar_conflict' ? '检测到待合并的外部批注' : '检测到项目文件冲突'}
        subtitle={
          conflict?.code === 'review_sidecar_conflict'
            ? '其他窗口写入了新的教师批注记录（.review.json），为防止丢失已暂停覆盖，请选择处理方式：'
            : '磁盘上的项目文件已被其他窗口更新，请选择处理方式：'
        }
        widthClass="max-w-lg"
        onClose={() => setConflict(null)}
        footer={
          <div className="flex flex-wrap justify-end gap-2">
            <button
              type="button"
              onClick={() => setConflict(null)}
              className="rounded-lg border border-slate-300 bg-white px-3.5 py-1.5 text-sm font-medium text-slate-700 hover:bg-slate-50"
            >
              取消
            </button>
            {conflict?.targetPath && (
              <button
                type="button"
                disabled={busy}
                onClick={() => {
                  const target = conflict.targetPath!;
                  const action = conflict.pendingAction;
                  if (action === 'new') {
                    void handleNewProject(true);
                  } else {
                    void handleOpenRecent(target, true);
                  }
                }}
                className="rounded-lg border border-red-200 bg-red-50 px-3.5 py-1.5 text-sm font-medium text-red-700 hover:bg-red-100 disabled:opacity-50"
              >
                {conflict.pendingAction === 'new' ? '放弃未保存修改并新建' : '放弃本地修改，重新加载磁盘版本'}
              </button>
            )}
            <button
              type="button"
              disabled={busy}
              onClick={() => {
                setConflict(null);
                void handleSave(true);
              }}
              className="rounded-lg bg-[#0D9488] px-3.5 py-1.5 text-sm font-medium text-white hover:bg-[#0F766E] disabled:opacity-50"
            >
              另存为当前版本
            </button>
          </div>
        }
      >
        <p className="text-sm leading-relaxed text-slate-700">{conflict?.message}</p>
      </Modal>
    </div>
  );
}
