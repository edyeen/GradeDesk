import { useCallback, useEffect, useState } from 'react';
import { Copy, Download, FolderOpen, RefreshCw, ShieldCheck } from 'lucide-react';
import { api, pickSaveFile } from '../api';
import type { LogsSnapshot } from '../types';
import { Modal } from './Modal';

interface LogsModalProps {
  open: boolean;
  onClose: () => void;
  onNotify: (msg: string) => void;
}

type LogTab = 'backend' | 'launcher';

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

export function LogsModal({ open, onClose, onNotify }: LogsModalProps) {
  const [snapshot, setSnapshot] = useState<LogsSnapshot | null>(null);
  const [tab, setTab] = useState<LogTab>('backend');
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await api.systemLogs(240);
      setSnapshot(data);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (open) {
      void load();
    }
  }, [open, load]);

  async function handleOpenDir() {
    setBusy(true);
    try {
      await api.openLogDir();
      onNotify('已打开本机日志目录');
    } catch (e) {
      onNotify(`打开日志目录失败：${(e as Error).message}`);
    } finally {
      setBusy(false);
    }
  }

  async function handleCopyReport() {
    setBusy(true);
    try {
      const { report } = await api.diagnosticReport(160);
      await navigator.clipboard.writeText(report);
      onNotify('已复制脱敏诊断报告到剪贴板');
    } catch (e) {
      onNotify(`复制诊断报告失败：${(e as Error).message}`);
    } finally {
      setBusy(false);
    }
  }

  async function handleExport() {
    const stamp = new Date().toISOString().slice(0, 10);
    const target = await pickSaveFile('导出脱敏诊断报告', `GradeDesk-诊断报告-${stamp}.txt`, ['txt']);
    if (!target) return;
    setBusy(true);
    try {
      await api.exportDiagnostics(target, 240);
      onNotify('已导出脱敏诊断报告');
    } catch (e) {
      onNotify(`导出失败：${(e as Error).message}`);
    } finally {
      setBusy(false);
    }
  }

  const hasLauncherLog = (snapshot?.entries.launcher?.length ?? 0) > 0;
  const activeLines = (tab === 'launcher' && hasLauncherLog ? snapshot?.entries.launcher : snapshot?.entries.backend) ?? [];

  return (
    <Modal
      open={open}
      title="运行日志与诊断"
      subtitle="自动轮转保存本机启动、后台任务与异常记录，便于排查故障"
      widthClass="max-w-3xl"
      onClose={onClose}
      footer={
        <div className="flex flex-wrap items-center justify-between gap-2">
          <button
            type="button"
            disabled={busy}
            onClick={() => void handleOpenDir()}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-sm font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
          >
            <FolderOpen className="h-4 w-4" />
            打开日志目录
          </button>
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              disabled={busy}
              onClick={() => void handleCopyReport()}
              className="inline-flex items-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-sm font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
            >
              <Copy className="h-4 w-4" />
              复制脱敏诊断
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() => void handleExport()}
              className="inline-flex items-center gap-1.5 rounded-lg bg-[#0D9488] px-3.5 py-1.5 text-sm font-medium text-white hover:bg-[#0F766E] disabled:opacity-50"
            >
              <Download className="h-4 w-4" />
              导出诊断 (.txt)
            </button>
          </div>
        </div>
      }
    >
      <div className="space-y-4">
        <div className="flex items-start gap-2.5 rounded-xl border border-teal-200 bg-teal-50/70 px-3.5 py-2.5 text-xs leading-relaxed text-teal-900">
          <ShieldCheck className="mt-0.5 h-4 w-4 shrink-0 text-teal-600" />
          <div>
            日志会隐藏常见密钥、会话令牌和用户主目录。新记录只保留异常类型与代码位置。分享前请检查报告，尤其是旧版日志，删除可能包含的学生信息。
          </div>
        </div>

        <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-slate-600">
          <div className="truncate font-mono">
            目录：{snapshot?.log_dir_display ?? '读取中…'}
          </div>
          <div className="flex items-center gap-2">
            {snapshot?.files.map((f) => (
              <span
                key={f.name}
                className="rounded-md bg-slate-100 px-2 py-0.5 font-mono text-[11px] text-slate-600"
                title={`更新于 ${f.updated_at}`}
              >
                {f.name} · {formatBytes(f.size_bytes)}
              </span>
            ))}
          </div>
        </div>

        <div className="flex items-center justify-between border-b border-slate-200">
          <div className="flex gap-1">
            <button
              type="button"
              onClick={() => setTab('backend')}
              className={`border-b-2 px-3 py-1.5 text-xs font-medium transition ${
                tab === 'backend' || !hasLauncherLog
                  ? 'border-[#0D9488] text-[#0F766E]'
                  : 'border-transparent text-slate-500 hover:text-slate-700'
              }`}
            >
              运行日志 (backend.log)
            </button>
            {hasLauncherLog && (
              <button
                type="button"
                onClick={() => setTab('launcher')}
                className={`border-b-2 px-3 py-1.5 text-xs font-medium transition ${
                  tab === 'launcher'
                    ? 'border-[#0D9488] text-[#0F766E]'
                    : 'border-transparent text-slate-500 hover:text-slate-700'
                }`}
              >
                桌面启动日志 (launcher.log)
              </button>
            )}
          </div>
          <button
            type="button"
            disabled={loading}
            onClick={() => void load()}
            className="mb-1 inline-flex items-center gap-1 rounded-md px-2 py-1 text-xs text-slate-500 hover:bg-slate-100 hover:text-slate-700 disabled:opacity-50"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} />
            刷新
          </button>
        </div>

        {error ? (
          <div className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700">
            读取日志失败：{error}
          </div>
        ) : (
          <pre className="max-h-80 overflow-auto rounded-xl border border-slate-200 bg-slate-950 p-3.5 font-mono text-[11px] leading-relaxed text-slate-200 whitespace-pre-wrap break-all">
            {activeLines.length > 0 ? activeLines.join('\n') : '（当前日志文件暂无记录）'}
          </pre>
        )}
      </div>
    </Modal>
  );
}
