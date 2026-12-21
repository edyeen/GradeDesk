import { useState } from 'react';
import {
  ArrowRight,
  Clock,
  FilePlus2,
  FolderOpen,
  Printer,
  Settings2,
  Sparkles,
  Users,
} from 'lucide-react';
import type { Classroom, DraftInfo, RecentProject, WorkspaceState } from '../types';

interface HomeViewProps {
  state: WorkspaceState;
  classes: Classroom[];
  recent: RecentProject[];
  draft: DraftInfo | null;
  busy: boolean;
  onSelectWorkingClass: (classId: string) => void;
  onNewProject: () => void;
  onOpenProjectPicker: () => void;
  onOpenRecent: (path: string) => void;
  onOpenClasses: () => void;
  onOpenEquipment: () => void;
  onOpenModels: () => void;
  onEnterStep: (stepIndex: number) => void;
}

export function HomeView({
  state,
  classes,
  recent,
  draft,
  busy,
  onSelectWorkingClass,
  onNewProject,
  onOpenProjectPicker,
  onOpenRecent,
  onOpenClasses,
  onOpenEquipment,
  onOpenModels,
  onEnterStep,
}: HomeViewProps) {
  const [search, setSearch] = useState('');
  const [limit, setLimit] = useState(10);
  const keyword = search.trim().toLowerCase();
  const matches = keyword ? recent.filter(item =>
    item.name.toLowerCase().includes(keyword) || item.path.toLowerCase().includes(keyword)
  ) : recent;
  const activeClass = classes.find((c) => c.id === state.working_class_id);
  const paperText = `${state.equipment.paper[0]} × ${state.equipment.paper[1]} mm`;

  return (
    <div className="mx-auto flex w-full max-w-5xl flex-col gap-6 px-8 py-7">
      {/* Header Row */}
      <div className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-2xl font-bold tracking-tight text-slate-900">作业首页</h1>
          <p className="mt-1 text-sm text-slate-500">
            打开已有项目，或导入试卷开始批改。
          </p>
        </div>
        <div className="flex items-center gap-2.5">
          <button
            type="button"
            onClick={onOpenModels}
            title={state.route_summary?.fast_label || '配置 AI 模型中心与工序路由'}
            className="inline-flex items-center gap-2 rounded-lg border border-slate-200 bg-white px-3.5 py-2 text-sm font-medium text-slate-700 shadow-xs transition hover:border-teal-300 hover:bg-teal-50/40"
          >
            <Sparkles className="h-4 w-4 text-teal-600" />
            <span>
              {state.model_configured
                ? `模型中心 · ${state.route_summary?.active_vendor_name || '已就绪'}`
                : '配置 AI 模型中心'}
            </span>
            {state.model_configured && state.route_summary?.heterogeneous && (
              <span className="rounded-full bg-indigo-50 px-2 py-0.5 text-[11px] font-semibold text-indigo-700">
                异构双盲
              </span>
            )}
          </button>
          <button
            type="button"
            onClick={onOpenEquipment}
            className="inline-flex items-center gap-2 rounded-lg bg-[#0D9488] px-4 py-2 text-sm font-medium text-white shadow-xs transition hover:bg-[#0F766E]"
          >
            <Printer className="h-4 w-4" />
            设备与纸张 · {paperText}
          </button>
        </div>
      </div>

      {/* Working Class Bar */}
      {draft?.exists && (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-amber-200 bg-amber-50 px-5 py-3 text-sm text-amber-900">
          <span>
            检测到一份未保存的历史草稿（{draft.questions ?? 0} 题，{draft.submissions ?? 0} 份作业）。
          </span>
          <button
            type="button"
            disabled={busy}
            onClick={() => onOpenRecent(draft.path)}
            className="rounded-lg bg-amber-600 px-3 py-1 text-xs font-medium text-white hover:bg-amber-700 disabled:opacity-50"
          >
            恢复草稿
          </button>
        </div>
      )}

      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-200 bg-white px-5 py-3.5 shadow-2xs">
        <div className="flex flex-wrap items-center gap-3">
          <span className="text-sm font-medium text-slate-600">常用班级</span>
          <select
            value={state.working_class_id}
            onChange={(e) => onSelectWorkingClass(e.target.value)}
            disabled={busy}
            className="rounded-lg border border-slate-200 bg-slate-50 px-3 py-1.5 text-sm text-slate-800 outline-none transition focus:border-teal-500 focus:bg-white"
          >
            <option value="">不选班级（快速试批）</option>
            {classes.map((c) => (
              <option key={c.id} value={c.id}>
                {c.name}
              </option>
            ))}
          </select>
          {activeClass && (
            <span className="rounded-full bg-teal-50 px-2.5 py-0.5 text-xs font-medium text-teal-700">
              {activeClass.students.length} 名学生
            </span>
          )}
        </div>
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={onOpenClasses}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 transition hover:bg-slate-50"
          >
            <Users className="h-3.5 w-3.5 text-slate-500" />
            管理班级名单
          </button>
          <button
            type="button"
            onClick={onOpenEquipment}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 transition hover:bg-slate-50"
          >
            <Settings2 className="h-3.5 w-3.5 text-slate-500" />
            批注样式与设备
          </button>
        </div>
      </div>

      {/* Primary Action Cards */}
      <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
        <div className="group flex flex-col justify-between rounded-2xl border border-slate-200 bg-white p-6 shadow-2xs transition hover:border-teal-300 hover:shadow-md">
          <div>
            <div className="mb-3 inline-flex h-10 w-10 items-center justify-center rounded-xl bg-teal-50 text-teal-600">
              <FilePlus2 className="h-5 w-5" />
            </div>
            <h2 className="text-base font-semibold text-slate-900">批改新作业</h2>
            <p className="mt-1.5 text-sm leading-relaxed text-slate-500">
              新建一份空白作业项目，导入 PDF、照片或扫描件，按 5 步完成核对与导出。
            </p>
          </div>
          <div className="mt-5 flex items-center gap-3">
            <button
              type="button"
              disabled={busy}
              onClick={onNewProject}
              className="inline-flex items-center gap-2 rounded-lg bg-[#0D9488] px-4 py-2 text-sm font-medium text-white transition hover:bg-[#0F766E] disabled:opacity-50"
            >
              开始新作业
              <ArrowRight className="h-4 w-4" />
            </button>
            {state.project.has_content && (
              <button
                type="button"
                onClick={() => onEnterStep(0)}
                className="text-xs font-medium text-teal-700 hover:underline"
              >
                继续当前项目（{state.project.name}）
              </button>
            )}
          </div>
        </div>

        <div className="group flex flex-col justify-between rounded-2xl border border-slate-200 bg-white p-6 shadow-2xs transition hover:border-slate-300 hover:shadow-md">
          <div>
            <div className="mb-3 inline-flex h-10 w-10 items-center justify-center rounded-xl bg-slate-100 text-slate-700">
              <FolderOpen className="h-5 w-5" />
            </div>
            <h2 className="text-base font-semibold text-slate-900">继续已有作业</h2>
            <p className="mt-1.5 text-sm leading-relaxed text-slate-500">
              打开本地保存的 <code className="rounded bg-slate-100 px-1 py-0.5 text-xs">.gradedesk.json</code> 项目，继续核对答案、疑点或打印讲评。
            </p>
          </div>
          <div className="mt-5">
            <button
              type="button"
              disabled={busy}
              onClick={onOpenProjectPicker}
              className="inline-flex items-center gap-2 rounded-lg border border-slate-300 bg-white px-4 py-2 text-sm font-medium text-slate-800 transition hover:bg-slate-50 disabled:opacity-50"
            >
              打开本地项目…
            </button>
          </div>
        </div>
      </div>

      {/* Recent Projects */}
      <div className="overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-2xs">
        <div className="flex items-center justify-between border-b border-slate-100 px-6 py-4">
          <div className="flex items-center gap-2">
            <Clock className="h-4 w-4 text-slate-400" />
            <h3 className="text-sm font-semibold text-slate-900">最近作业</h3>
          </div>
          <div className="flex min-w-0 items-center gap-3">
            <input type="search" aria-label="搜索最近作业" placeholder="输入班级、作业名或文件夹"
              className="min-w-0 rounded-lg border border-slate-200 px-3 py-1.5 text-sm"
              value={search} onChange={e => { setSearch(e.target.value); setLimit(10); }} />
            <span className="shrink-0 text-xs text-slate-500">{matches.length} 条记录</span>
          </div>
        </div>

        {recent.length === 0 ? (
          <div className="px-6 py-10 text-center text-sm text-slate-400">
            暂无历史作业记录。点击上方「开始新作业」或「打开本地项目」开始。
          </div>
        ) : (
          <div className="divide-y divide-slate-100">
            {!matches.length && <p className="p-5 text-sm text-slate-500">没有匹配的作业，请换个关键词，或点击「打开本地项目」。</p>}
            {matches.slice(0, limit).map((item) => (
              <button
                key={item.path}
                type="button"
                disabled={busy}
                onClick={() => onOpenRecent(item.path)}
                className="flex w-full items-center justify-between px-6 py-3.5 text-left transition hover:bg-slate-50 disabled:opacity-50"
              >
                <div className="min-w-0 pr-4">
                  <div className="truncate text-sm font-medium text-slate-800">{item.name}</div>
                  <div className="mt-0.5 truncate text-xs text-slate-400">{item.path}</div>
                </div>
                <div className="shrink-0 text-xs font-mono text-slate-400">{item.saved_at || '—'}</div>
              </button>
            ))}
            {matches.length > limit && (
              <button type="button" onClick={() => setLimit(n => n + 20)}
                className="w-full py-3 text-sm font-medium text-teal-700 hover:bg-teal-50">显示更多作业</button>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
