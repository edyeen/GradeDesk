import { useEffect, useMemo, useState } from 'react';
import {
  AlertTriangle,
  Archive,
  ArchiveRestore,
  ClipboardPaste,
  CopyCheck,
  Download,
  FileSpreadsheet,
  Layers,
  Plus,
  Trash2,
  UserPlus,
} from 'lucide-react';
import { api, pickOpenFile, pickSaveFile } from '../api';
import type { BatchImportPreviewResponse, Classroom, RosterPreviewResponse, Student } from '../types';
import { Modal } from './Modal';
import {
  appendPastedNames,
  canCommitBatchImport,
  dedupeRoster,
  defaultSelectedBatchSheets,
  formatBatchImportNotice,
  summarizeBatchSelection,
} from '../rosterTools';

interface ClassModalProps {
  open: boolean;
  onClose: () => void;
  onUpdated: () => Promise<void>;
  onNotify: (msg: string) => void;
}

export function ClassModal({ open, onClose, onUpdated, onNotify }: ClassModalProps) {
  const [classes, setClasses] = useState<Classroom[]>([]);
  const [selectedId, setSelectedId] = useState<string>('');
  const [newClassName, setNewClassName] = useState('');
  const [renameText, setRenameText] = useState('');
  const [students, setStudents] = useState<Student[]>([]);
  const [pastedNames, setPastedNames] = useState('');
  const [saveSummary, setSaveSummary] = useState('');
  const [saving, setSaving] = useState(false);
  const [importing, setImporting] = useState(false);
  const [previewing, setPreviewing] = useState(false);
  const [downloadingTemplate, setDownloadingTemplate] = useState(false);
  const [batchPreviewing, setBatchPreviewing] = useState(false);
  const [batchImporting, setBatchImporting] = useState(false);
  const duplicateCount = useMemo(() => dedupeRoster(students).removed, [students]);
  const [dirtyStudents, setDirtyStudents] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [pendingImport, setPendingImport] = useState<{
    path: string;
    preview: RosterPreviewResponse;
    sheetName: string;
    allowConflicts: boolean;
  } | null>(null);
  const [pendingBatchImport, setPendingBatchImport] = useState<{
    path: string;
    preview: BatchImportPreviewResponse;
    selectedSheets: string[];
    allowConflicts: boolean;
  } | null>(null);

  const selected = classes.find((c) => c.id === selectedId) ?? null;
  const activeClassCount = useMemo(() => classes.filter((c) => !c.archived).length, [classes]);

  const batchSelection = useMemo(
    () =>
      pendingBatchImport
        ? summarizeBatchSelection(pendingBatchImport.preview.sheets, pendingBatchImport.selectedSheets)
        : null,
    [pendingBatchImport],
  );

  const canConfirmBatch = useMemo(
    () =>
      pendingBatchImport
        ? canCommitBatchImport(
            pendingBatchImport.preview.sheets,
            pendingBatchImport.selectedSheets,
            pendingBatchImport.allowConflicts,
          )
        : false,
    [pendingBatchImport],
  );

  async function refresh(keepId?: string) {
    setLoading(true);
    setError(null);
    try {
      const res = await api.listClasses(true);
      setClasses(res.items);
      const nextId = keepId && res.items.some((c) => c.id === keepId) ? keepId : (res.items[0]?.id ?? '');
      setSelectedId(nextId);
      const cur = res.items.find((c) => c.id === nextId);
      setRenameText(cur?.name ?? '');
      setStudents(cur ? cur.students.map((s) => ({ ...s })) : []);
      setDirtyStudents(false);
      setPastedNames('');
      setSaveSummary('');
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    if (open) {
      setPendingImport(null);
      setPendingBatchImport(null);
      void refresh(selectedId);
    }
  }, [open]);

  function selectClass(item: Classroom) {
    setSelectedId(item.id);
    setRenameText(item.name);
    setStudents(item.students.map((s) => ({ ...s })));
    setDirtyStudents(false);
    setPastedNames('');
    setSaveSummary('');
    setPendingImport(null);
    setError(null);
  }

  async function handleDownloadTemplate() {
    if (downloadingTemplate) return;
    const path = await pickSaveFile('保存学生名单导入模板', '班级名单导入模板.xlsx', ['xlsx']);
    if (!path) return;
    setError(null);
    setDownloadingTemplate(true);
    try {
      const res = await api.exportRosterTemplate(path);
      onNotify(`已保存名单模板：${res.path}`);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setDownloadingTemplate(false);
    }
  }

  async function handleStartBatchImport() {
    if (batchPreviewing || batchImporting) return;
    const path = await pickOpenFile('选择包含多个班级工作表的 Excel 文件', ['xlsx']);
    if (!path) return;
    setError(null);
    setPendingImport(null);
    setBatchPreviewing(true);
    try {
      const preview = await api.previewBatchImportClasses(path);
      setPendingBatchImport({
        path,
        preview,
        selectedSheets: defaultSelectedBatchSheets(preview.sheets),
        allowConflicts: false,
      });
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBatchPreviewing(false);
    }
  }

  function toggleBatchSheet(sheetName: string) {
    setPendingBatchImport((prev) => {
      if (!prev) return prev;
      const exists = prev.selectedSheets.includes(sheetName);
      const nextSelected = exists
        ? prev.selectedSheets.filter((name) => name !== sheetName)
        : [...prev.selectedSheets, sheetName];
      return { ...prev, selectedSheets: nextSelected, allowConflicts: false };
    });
  }

  function selectAllReadyBatchSheets(selectAll: boolean) {
    setPendingBatchImport((prev) => {
      if (!prev) return prev;
      return {
        ...prev,
        selectedSheets: selectAll ? defaultSelectedBatchSheets(prev.preview.sheets) : [],
        allowConflicts: false,
      };
    });
  }

  async function handleCommitBatchImport() {
    if (!pendingBatchImport || !canConfirmBatch || batchImporting) return;
    setError(null);
    setBatchImporting(true);
    try {
      const res = await api.batchImportClasses(
        pendingBatchImport.path,
        pendingBatchImport.selectedSheets,
        pendingBatchImport.allowConflicts,
        pendingBatchImport.preview.preview_id,
      );
      const firstId = res.imported[0]?.id;
      setPendingBatchImport(null);
      await refresh(firstId);
      await onUpdated();
      onNotify(formatBatchImportNotice(res));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBatchImporting(false);
    }
  }

  async function handleCreate() {
    if (!newClassName.trim()) return;
    setError(null);
    try {
      const res = await api.createClass(newClassName.trim());
      setNewClassName('');
      await refresh(res.id);
      await onUpdated();
      onNotify('已创建新班级');
    } catch (e) {
      setError((e as Error).message);
    }
  }

  async function handleRename() {
    if (!selected || !renameText.trim() || renameText.trim() === selected.name) return;
    setError(null);
    try {
      await api.renameClass(selected.id, renameText.trim());
      await refresh(selected.id);
      await onUpdated();
      onNotify('已更新班级名称');
    } catch (e) {
      setError((e as Error).message);
    }
  }

  async function handleToggleArchive() {
    if (!selected) return;
    setError(null);
    try {
      await api.archiveClass(selected.id, !selected.archived);
      await refresh(selected.id);
      await onUpdated();
      onNotify(selected.archived ? '已恢复班级' : '已归档班级');
    } catch (e) {
      setError((e as Error).message);
    }
  }

  async function commitImportRoster(path: string, sheetName: string, allowConflicts: boolean) {
    if (!selected || importing) return;
    setError(null);
    setImporting(true);
    try {
      const res = await api.importRoster(selected.id, path, sheetName, allowConflicts);
      setPendingImport(null);
      await refresh(selected.id);
      await onUpdated();
      const summary = res.duplicates_removed ? '，自动去重 ' + res.duplicates_removed + ' 人' : '';
      onNotify('已从「' + res.sheet + '」导入 ' + res.count + ' 名学生' + summary);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setImporting(false);
    }
  }

  async function handleImportRoster() {
    if (!selected || importing || previewing) return;
    const path = await pickOpenFile('选择名单 Excel 或 CSV', ['xlsx', 'csv']);
    if (!path) return;
    setError(null);
    setPendingImport(null);
    setPreviewing(true);
    try {
      const preview = await api.previewRoster(selected.id, path);
      const validSheets = preview.sheets.filter((s) => !s.error);
      if (preview.sheets.length === 1 && validSheets.length === 1 && validSheets[0].conflicts.length === 0) {
        await commitImportRoster(path, validSheets[0].name, false);
        return;
      }
      const matched = validSheets.find((s) => s.name === selected.name);
      const defaultSheet = matched?.name ?? validSheets[0]?.name ?? preview.sheets[0]?.name ?? '';
      setPendingImport({ path, preview, sheetName: defaultSheet, allowConflicts: false });
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setPreviewing(false);
    }
  }

  async function handleSaveStudents() {
    if (!selected || saving) return;
    setError(null);
    setSaving(true);
    try {
      const normalized = dedupeRoster(students).students.map((student) => ({ ...student, id: student.id || '' })) as Student[];
      const result = await api.updateStudents(selected.id, normalized);
      setStudents(result.students.map((student) => ({ ...student })));
      setDirtyStudents(false);
      await refresh(selected.id);
      await onUpdated();
      onNotify(duplicateCount ? '已保存学生名单，自动去重 ' + duplicateCount + ' 人' : '已保存学生名单');
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setSaving(false);
    }
  }

  function handlePasteNames() {
    const result = appendPastedNames(students, pastedNames);
    if (!result.added && !result.skipped) {
      setError('请先粘贴学生姓名。');
      return;
    }
    setStudents(result.students.map((student) => ({ ...student, id: student.id || '' })) as Student[]);
    setDirtyStudents(true);
    setPastedNames('');
    setError(null);
    const duplicateNote = result.skipped ? '，跳过重复 ' + result.skipped + ' 项' : '';
    const existingNote = result.removedExisting ? '，整理已有重复 ' + result.removedExisting + ' 项' : '';
    setSaveSummary('已添加 ' + result.added + ' 人' + duplicateNote + existingNote);
  }

  function handleDeduplicate() {
    const result = dedupeRoster(students);
    if (!result.removed) {
      setSaveSummary('当前名单没有可合并的重复姓名');
      return;
    }
    setStudents(result.students as Student[]);
    setDirtyStudents(true);
    setError(null);
    setSaveSummary('已移除 ' + result.removed + ' 个重复姓名');
  }

  function addRow() {
    setStudents((prev) => [...prev, { id: '', number: '', name: '' }]);
    setDirtyStudents(true);
  }

  function updateRow(idx: number, field: 'number' | 'name', value: string) {
    setStudents((prev) => prev.map((row, i) => (i === idx ? { ...row, [field]: value } : row)));
    setDirtyStudents(true);
  }

  function removeRow(idx: number) {
    setStudents((prev) => prev.filter((_, i) => i !== idx));
    setDirtyStudents(true);
  }

  const modalFooter = pendingBatchImport ? (
    <div className="flex w-full flex-wrap items-center justify-between gap-2">
      <button
        type="button"
        disabled={batchImporting}
        onClick={() => {
          setPendingBatchImport(null);
          setError(null);
        }}
        className="rounded-lg border border-slate-300 bg-white px-4 py-1.5 text-sm font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
      >
        返回班级管理
      </button>
      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          disabled={batchPreviewing || batchImporting}
          onClick={() => void handleStartBatchImport()}
          className="rounded-lg border border-slate-300 bg-white px-3.5 py-1.5 text-sm font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
        >
          {batchPreviewing ? '正在读取…' : '重新选择文件'}
        </button>
        <button
          type="button"
          disabled={!canConfirmBatch || batchImporting || batchPreviewing}
          onClick={() => void handleCommitBatchImport()}
          className="rounded-lg bg-[#0D9488] px-4 py-1.5 text-sm font-medium text-white hover:bg-[#0F766E] disabled:cursor-not-allowed disabled:opacity-40"
        >
          {batchImporting
            ? '正在批量导入…'
            : batchSelection && batchSelection.selectedCount > 0
              ? `确认批量导入（${batchSelection.selectedCount} 班 · ${batchSelection.studentCount} 人）`
              : '确认批量导入'}
        </button>
      </div>
    </div>
  ) : (
    <button
      type="button"
      onClick={onClose}
      className="rounded-lg border border-slate-300 bg-white px-4 py-1.5 text-sm font-medium text-slate-700 hover:bg-slate-50"
    >
      关闭
    </button>
  );

  return (
    <Modal
      open={open}
      title="班级与花名册管理"
      subtitle="数据保存在本机 classrooms.sqlite3，支持单班维护、下载统一 Excel 模板及多工作表批量建班导入。"
      widthClass="max-w-5xl"
      onClose={onClose}
      footer={modalFooter}
    >
      {error && (
        <div className="mb-4 rounded-lg border border-red-200 bg-red-50 px-3.5 py-2.5 text-sm text-red-700">
          {error}
        </div>
      )}

      {pendingBatchImport && batchSelection ? (
        <div className="space-y-4">
          <div className="flex flex-wrap items-start justify-between gap-3 rounded-xl border border-teal-200 bg-teal-50/60 px-4 py-3">
            <div className="min-w-0 flex-1">
              <div className="flex items-center gap-2 text-sm font-semibold text-slate-900">
                <Layers className="h-4 w-4 shrink-0 text-teal-700" />
                <span>多班 Excel 批量导入预览</span>
              </div>
              <p className="mt-1 truncate text-xs text-slate-500" title={pendingBatchImport.path}>
                {pendingBatchImport.path}
              </p>
              <div className="mt-2 flex flex-wrap items-center gap-2 text-xs">
                <span className="rounded-md bg-white px-2 py-0.5 text-slate-700 ring-1 ring-slate-200">
                  共 {pendingBatchImport.preview.summary.total_sheets} 个工作表
                </span>
                <span className="rounded-md bg-emerald-100 px-2 py-0.5 font-medium text-emerald-800">
                  新建 {batchSelection.createCount} 班
                </span>
                {batchSelection.updateCount > 0 && (
                  <span className="rounded-md bg-amber-100 px-2 py-0.5 font-medium text-amber-800">
                    更新 {batchSelection.updateCount} 班
                  </span>
                )}
                {pendingBatchImport.preview.summary.skipped_count > 0 && (
                  <span className="rounded-md bg-slate-200/80 px-2 py-0.5 text-slate-600">
                    忽略 {pendingBatchImport.preview.summary.skipped_count} 个
                  </span>
                )}
                {pendingBatchImport.preview.summary.error_count > 0 && (
                  <span className="rounded-md bg-red-100 px-2 py-0.5 font-medium text-red-700">
                    异常 {pendingBatchImport.preview.summary.error_count} 个
                  </span>
                )}
                <span className="text-slate-600">
                  已选 {batchSelection.selectedCount} 个班级，共 {batchSelection.studentCount} 名学生
                </span>
              </div>
            </div>
            <div className="flex shrink-0 items-center gap-1.5">
              <button
                type="button"
                disabled={pendingBatchImport.preview.summary.ready_count === 0}
                onClick={() => selectAllReadyBatchSheets(true)}
                className="rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-40"
              >
                全选可导入
              </button>
              <button
                type="button"
                disabled={pendingBatchImport.selectedSheets.length === 0}
                onClick={() => selectAllReadyBatchSheets(false)}
                className="rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-40"
              >
                取消全选
              </button>
            </div>
          </div>

          <div className="space-y-2">
            {pendingBatchImport.preview.sheets.map((sh) => {
              const isReady = sh.status === 'ready';
              const checked = isReady && pendingBatchImport.selectedSheets.includes(sh.sheet_name);
              const sampleText = sh.samples
                .map((st) => (st.number ? `${st.number} ${st.name}` : st.name))
                .join('、');
              return (
                <label
                  key={sh.sheet_name}
                  className={`flex items-start gap-3 rounded-xl border px-3.5 py-2.5 text-xs transition ${
                    !isReady
                      ? sh.status === 'error'
                        ? 'border-red-200 bg-red-50/40'
                        : 'border-slate-200 bg-slate-50/70'
                      : checked
                        ? 'cursor-pointer border-teal-500 bg-white shadow-xs'
                        : 'cursor-pointer border-slate-200 bg-white/80 hover:border-slate-300'
                  }`}
                >
                  <input
                    type="checkbox"
                    checked={checked}
                    disabled={!isReady}
                    onChange={() => toggleBatchSheet(sh.sheet_name)}
                    className="mt-0.5 h-4 w-4 shrink-0 accent-[#0D9488] disabled:cursor-not-allowed"
                  />
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-sm font-medium text-slate-900">
                        {sh.class_name || sh.sheet_name}
                      </span>
                      {sh.class_name && sh.sheet_name !== sh.class_name && (
                        <span className="text-[11px] text-slate-400">（工作表：{sh.sheet_name}）</span>
                      )}
                      {sh.action === 'create' && (
                        <span className="rounded bg-emerald-100 px-1.5 py-0.5 text-[11px] font-medium text-emerald-800">
                          新建班级
                        </span>
                      )}
                      {sh.action === 'update' && (
                        <span className="rounded bg-amber-100 px-1.5 py-0.5 text-[11px] font-medium text-amber-800">
                          更新已有班级（原 {sh.existing_student_count} 人）
                        </span>
                      )}
                      {sh.action === 'skip' && (
                        <span className="rounded bg-slate-200 px-1.5 py-0.5 text-[11px] text-slate-600">
                          已忽略
                        </span>
                      )}
                      {sh.action === 'error' && (
                        <span className="rounded bg-red-100 px-1.5 py-0.5 text-[11px] font-medium text-red-700">
                          无法导入
                        </span>
                      )}
                      {isReady && <span className="font-medium text-slate-600">{sh.count} 人</span>}
                      {isReady && sh.source_columns.length > 0 && (
                        <span className="rounded bg-teal-50 px-1.5 py-0.5 text-[10px] text-teal-700">
                          姓名列 {sh.source_columns.join('、')}
                        </span>
                      )}
                      {isReady && sh.duplicates_removed > 0 && (
                        <span className="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] text-slate-600">
                          去重 {sh.duplicates_removed} 人
                        </span>
                      )}
                      {sh.conflicts.length > 0 && (
                        <span className="rounded bg-red-100 px-1.5 py-0.5 text-[10px] font-medium text-red-700">
                          {sh.conflicts.length} 处学号冲突
                        </span>
                      )}
                    </div>
                    {sh.reason ? (
                      <div
                        className={`mt-1 text-xs ${
                          sh.status === 'error' ? 'text-red-600' : 'text-slate-500'
                        }`}
                      >
                        {sh.reason}
                      </div>
                    ) : (
                      sampleText && (
                        <div className="mt-1 truncate text-xs text-slate-500" title={sampleText}>
                          示例：{sampleText}
                          {sh.count > sh.samples.length ? ` 等共 ${sh.count} 人` : ''}
                        </div>
                      )
                    )}
                  </div>
                </label>
              );
            })}
          </div>

          {batchSelection.totalConflicts > 0 && (() => {
            const selectedSet = new Set(pendingBatchImport.selectedSheets);
            const conflictItems = pendingBatchImport.preview.sheets.filter(
              (sh) => sh.status === 'ready' && selectedSet.has(sh.sheet_name) && sh.conflicts.length > 0,
            );
            const allConflicts = conflictItems.flatMap((sh) =>
              sh.conflicts.map((c) => ({
                key: `${sh.sheet_name}-${c.number}-${c.incoming_name}`,
                className: sh.class_name,
                ...c,
              })),
            );
            return (
              <div className="rounded-xl border border-red-200 bg-red-50 p-3.5 text-xs text-red-700">
                <div className="flex items-center gap-1.5 font-semibold text-red-800">
                  <AlertTriangle className="h-4 w-4 shrink-0 text-red-600" />
                  <span>
                    已选中的 {conflictItems.length} 个班级存在学号与现有学生姓名不一致，直接覆盖可能导致历史成绩归档错配：
                  </span>
                </div>
                <ul className="mt-2 list-disc space-y-1 pl-5">
                  {allConflicts.slice(0, 6).map((c) => (
                    <li key={c.key}>
                      「{c.className}」{c.number} 号：原「{c.previous_name}」→ 新「{c.incoming_name}」
                    </li>
                  ))}
                  {allConflicts.length > 6 && (
                    <li>…等共 {allConflicts.length} 处学号冲突</li>
                  )}
                </ul>
                <label className="mt-2.5 flex cursor-pointer items-center gap-2 font-medium text-red-900">
                  <input
                    type="checkbox"
                    checked={pendingBatchImport.allowConflicts}
                    onChange={(e) =>
                      setPendingBatchImport((prev) =>
                        prev ? { ...prev, allowConflicts: e.target.checked } : prev,
                      )
                    }
                    className="accent-red-600"
                  />
                  我已核对上述冲突班级的学号，确认按新名单覆盖
                </label>
                {!pendingBatchImport.allowConflicts && (
                  <p className="mt-1.5 text-[11px] text-red-700">
                    请先勾选上方核对确认，或取消勾选存在冲突的工作表后再导入其余班级。
                  </p>
                )}
              </div>
            );
          })()}

          {pendingBatchImport.preview.summary.ready_count === 0 && (
            <div className="rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-xs text-amber-800">
              当前 Excel 文件中没有可导入的班级工作表。请确认工作表包含「姓名」列并填写了学生名单，或先下载标准模板填写后再试。
            </div>
          )}
        </div>
      ) : (
        <>
          {/* Batch tools & template download bar */}
          <div className="mb-4 flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-200 bg-slate-50/80 px-3.5 py-2.5">
            <div className="text-xs text-slate-600">
              当前共 <span className="font-semibold text-slate-900">{activeClassCount}</span> 个活跃班级 · 多班 Excel 按工作表名称自动建班并导入名单
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                disabled={downloadingTemplate}
                onClick={() => void handleDownloadTemplate()}
                className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
              >
                <Download className="h-3.5 w-3.5 text-teal-600" />
                {downloadingTemplate ? '正在保存…' : '下载名单模板'}
              </button>
              <button
                type="button"
                disabled={batchPreviewing || batchImporting}
                onClick={() => void handleStartBatchImport()}
                className="inline-flex items-center gap-1.5 rounded-lg bg-[#0D9488] px-3 py-1.5 text-xs font-medium text-white hover:bg-[#0F766E] disabled:opacity-50"
              >
                <Layers className="h-3.5 w-3.5" />
                {batchPreviewing ? '正在读取工作表…' : '批量导入班级'}
              </button>
            </div>
          </div>

          <div className="grid min-h-[420px] grid-cols-12 gap-5">
            {/* Left: Class list */}
            <div className="col-span-4 flex flex-col rounded-xl border border-slate-200 bg-slate-50/70 p-3">
              <div className="flex gap-1.5">
                <input
                  type="text"
                  value={newClassName}
                  onChange={(e) => setNewClassName(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter') void handleCreate();
                  }}
                  placeholder="新建班级，如 五年级2班"
                  className="min-w-0 flex-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-sm outline-none focus:border-teal-500"
                />
                <button
                  type="button"
                  onClick={() => void handleCreate()}
                  className="inline-flex items-center justify-center rounded-lg bg-[#0D9488] px-2.5 py-1.5 text-white hover:bg-[#0F766E]"
                  title="新建班级"
                >
                  <Plus className="h-4 w-4" />
                </button>
              </div>

              <div className="mt-3 flex-1 space-y-1 overflow-y-auto">
                {loading && classes.length === 0 ? (
                  <p className="py-8 text-center text-xs text-slate-400">正在加载…</p>
                ) : classes.length === 0 ? (
                  <p className="py-8 text-center text-xs text-slate-400">尚未创建班级</p>
                ) : (
                  classes.map((c) => (
                    <button
                      key={c.id}
                      type="button"
                      onClick={() => selectClass(c)}
                      className={`flex w-full items-center justify-between rounded-lg px-3 py-2 text-left text-sm transition ${
                        c.id === selectedId
                          ? 'bg-[#0E232B] font-medium text-white'
                          : 'text-slate-700 hover:bg-white'
                      }`}
                    >
                      <span className="truncate">
                        {c.name}
                        {c.archived ? '（已归档）' : ''}
                      </span>
                      <span
                        className={`ml-2 shrink-0 text-xs ${
                          c.id === selectedId ? 'text-teal-300' : 'text-slate-400'
                        }`}
                      >
                        {c.students.length}人
                      </span>
                    </button>
                  ))
                )}
              </div>
            </div>

            {/* Right: Roster editor */}
            <div className="col-span-8 flex flex-col">
              {!selected ? (
                <div className="flex flex-1 flex-col items-center justify-center gap-2 rounded-xl border border-dashed border-slate-200 px-6 text-center text-sm text-slate-400">
                  <p>在左侧新建或选择一个班级以管理花名册</p>
                  <p className="text-xs text-slate-400">
                    也可点击上方「下载名单模板」填写多班工作表后，点击「批量导入班级」一次创建
                  </p>
                </div>
              ) : (
                <>
                  <div className="flex flex-wrap items-center justify-between gap-2 pb-3">
                    <div className="flex items-center gap-2">
                      <input
                        type="text"
                        value={renameText}
                        onChange={(e) => setRenameText(e.target.value)}
                        disabled={Boolean(selected.archived)}
                        className="w-44 rounded-lg border border-slate-200 px-2.5 py-1.5 text-sm font-medium outline-none focus:border-teal-500 disabled:bg-slate-100"
                      />
                      {!selected.archived && renameText.trim() !== selected.name && (
                        <button
                          type="button"
                          onClick={() => void handleRename()}
                          className="rounded-lg bg-slate-800 px-2.5 py-1.5 text-xs font-medium text-white hover:bg-slate-700"
                        >
                          保存名称
                        </button>
                      )}
                    </div>

                    <div className="flex items-center gap-2">
                      {!selected.archived && (
                        <>
                          <button
                            type="button"
                            onClick={() => void handleImportRoster()}
                            disabled={importing || previewing}
                            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
                          >
                            <FileSpreadsheet className="h-3.5 w-3.5 text-teal-600" />
                            {previewing ? '正在读取…' : importing ? '正在导入…' : '导入 Excel / CSV'}
                          </button>
                          <button
                            type="button"
                            onClick={handleDeduplicate}
                            disabled={students.length === 0}
                            className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-40"
                            title="同名且学号相同或缺失时合并，学号不同的同名学生会保留"
                          >
                            <CopyCheck className="h-3.5 w-3.5" />
                            去重{duplicateCount > 0 ? `（${duplicateCount}）` : ''}
                          </button>
                          <button
                            type="button"
                            onClick={addRow}
                            className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50"
                          >
                            <UserPlus className="h-3.5 w-3.5" />
                            加一行
                          </button>
                        </>
                      )}
                      <button
                        type="button"
                        onClick={() => void handleToggleArchive()}
                        className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-600 hover:bg-slate-50"
                      >
                        {selected.archived ? (
                          <>
                            <ArchiveRestore className="h-3.5 w-3.5" />
                            恢复
                          </>
                        ) : (
                          <>
                            <Archive className="h-3.5 w-3.5" />
                            归档
                          </>
                        )}
                      </button>
                    </div>
                  </div>

                  {pendingImport && (() => {
                    const chosenSheet = pendingImport.preview.sheets.find((s) => s.name === pendingImport.sheetName);
                    const hasConflicts = Boolean(chosenSheet && chosenSheet.conflicts.length > 0);
                    const canConfirm = Boolean(chosenSheet && !chosenSheet.error && (!hasConflicts || pendingImport.allowConflicts));
                    return (
                      <div className="mb-3 rounded-xl border border-amber-200 bg-amber-50/80 p-3.5 text-xs text-slate-700">
                        <div className="flex items-start justify-between gap-2">
                          <div className="flex items-center gap-1.5 font-semibold text-amber-900">
                            <AlertTriangle className="h-4 w-4 shrink-0 text-amber-600" />
                            <span>确认导入工作表到「{pendingImport.preview.class_name}」</span>
                          </div>
                          <button
                            type="button"
                            onClick={() => setPendingImport(null)}
                            className="text-slate-400 hover:text-slate-700"
                          >
                            取消
                          </button>
                        </div>
                        <p className="mt-1 truncate text-[11px] text-slate-500">{pendingImport.path}</p>
                        <div className="mt-2.5 max-h-36 space-y-1.5 overflow-y-auto">
                          {pendingImport.preview.sheets.map((sh) => {
                            const checked = sh.name === pendingImport.sheetName;
                            return (
                              <label
                                key={sh.name}
                                className={`flex cursor-pointer items-start gap-2 rounded-lg border px-2.5 py-1.5 ${
                                  checked ? 'border-teal-500 bg-white' : 'border-amber-200/70 bg-white/60 hover:bg-white'
                                }`}
                              >
                                <input
                                  type="radio"
                                  name="roster-sheet"
                                  checked={checked}
                                  disabled={Boolean(sh.error)}
                                  onChange={() =>
                                    setPendingImport((prev) =>
                                      prev ? { ...prev, sheetName: sh.name, allowConflicts: false } : prev,
                                    )
                                  }
                                  className="mt-0.5 accent-[#0D9488]"
                                />
                                <div className="min-w-0 flex-1">
                                  <div className="flex flex-wrap items-center gap-2">
                                    <span className="font-medium text-slate-900">{sh.name}</span>
                                    {!sh.error && <span className="text-slate-500">{sh.count} 人</span>}
                                    {!sh.error && sh.source_columns.length > 0 && (
                                      <span className="rounded bg-teal-50 px-1.5 py-0.5 text-[10px] text-teal-700">
                                        姓名列 {sh.source_columns.join('、')}
                                      </span>
                                    )}
                                    {!sh.error && sh.duplicates_removed > 0 && (
                                      <span className="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] text-slate-600">
                                        去重 {sh.duplicates_removed} 人
                                      </span>
                                    )}
                                    {sh.conflicts.length > 0 && (
                                      <span className="rounded bg-red-100 px-1.5 py-0.5 text-[10px] font-medium text-red-700">
                                        {sh.conflicts.length} 处学号冲突
                                      </span>
                                    )}
                                  </div>
                                  {sh.error ? (
                                    <div className="mt-0.5 text-[11px] text-red-600">{sh.error}</div>
                                  ) : (
                                    sh.samples.length > 0 && (
                                      <div className="mt-0.5 text-[11px] text-slate-400">
                                        示例：{sh.samples.join('、')}
                                      </div>
                                    )
                                  )}
                                </div>
                              </label>
                            );
                          })}
                        </div>
                        {hasConflicts && chosenSheet && (
                          <div className="mt-2.5 rounded-lg border border-red-200 bg-red-50 p-2.5 text-[11px] text-red-700">
                            <div className="font-medium">以下学号与现有学生姓名不一致，继续覆盖可能导致历史成绩归档错配：</div>
                            <ul className="mt-1 list-disc space-y-0.5 pl-4">
                              {chosenSheet.conflicts.slice(0, 6).map((c) => (
                                <li key={`${c.number}-${c.incoming_name}`}>
                                  {c.number} 号：原「{c.previous_name}」→ 新「{c.incoming_name}」
                                </li>
                              ))}
                              {chosenSheet.conflicts.length > 6 && (
                                <li>…等共 {chosenSheet.conflicts.length} 处冲突</li>
                              )}
                            </ul>
                            <label className="mt-2 flex cursor-pointer items-center gap-1.5 font-medium text-red-800">
                              <input
                                type="checkbox"
                                checked={pendingImport.allowConflicts}
                                onChange={(e) =>
                                  setPendingImport((prev) =>
                                    prev ? { ...prev, allowConflicts: e.target.checked } : prev,
                                  )
                                }
                                className="accent-red-600"
                              />
                              我已核对班级与学号，确认按新名单覆盖
                            </label>
                          </div>
                        )}
                        {hasConflicts && !pendingImport.allowConflicts && (
                          <p className="mt-2 text-[11px] font-medium text-red-700">请先勾选上方的学号核对确认，确认导入按钮才会启用。</p>
                        )}
                        <div className="mt-2.5 flex justify-end gap-2">
                          <button
                            type="button"
                            onClick={() => setPendingImport(null)}
                            className="rounded-lg border border-slate-300 bg-white px-3 py-1 font-medium text-slate-700 hover:bg-slate-50"
                          >
                            取消
                          </button>
                          <button
                            type="button"
                            disabled={!canConfirm || importing || previewing}
                            onClick={() =>
                              void commitImportRoster(
                                pendingImport.path,
                                pendingImport.sheetName,
                                pendingImport.allowConflicts,
                              )
                            }
                            className="rounded-lg bg-[#0D9488] px-3 py-1 font-medium text-white hover:bg-[#0F766E] disabled:cursor-not-allowed disabled:opacity-40"
                          >
                            {importing ? '正在导入…' : '确认导入'}
                          </button>
                        </div>
                      </div>
                    );
                  })()}

                  {!selected.archived && (
                    <div className="mb-3 rounded-xl border border-slate-200 bg-slate-50/80 p-3">
                      <label htmlFor="roster-paste" className="mb-1.5 block text-xs font-medium text-slate-700">一次粘贴多个姓名</label>
                      <textarea
                        id="roster-paste"
                        value={pastedNames}
                        onChange={(event) => setPastedNames(event.target.value)}
                        onPaste={(event) => {
                          const text = event.clipboardData.getData('text');
                          if (text.includes('\t') || text.includes('\n')) {
                            event.preventDefault();
                            setStudents(appendPastedNames(students, text).students.map((student) => ({ ...student, id: student.id || '' })) as Student[]);
                            setDirtyStudents(true);
                            setError(null);
                            setSaveSummary('已直接添加剪贴板中的姓名，可核对后点击「保存名单」');
                          }
                        }}
                        onKeyDown={(event) => { if ((event.metaKey || event.ctrlKey) && event.key === 'Enter') { event.preventDefault(); handlePasteNames(); } }}
                        rows={2}
                        placeholder="从微信、表格或文档复制姓名后粘贴。空格、换行、顿号和逗号都会分隔学生"
                        className="w-full resize-y rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm outline-none focus:border-teal-500"
                      />
                      <div className="mt-2 flex items-center justify-between gap-3">
                        <p className="text-[11px] text-slate-500">重复姓名会合并，学号不同的同名学生会保留。⌘/Ctrl + Enter 可添加</p>
                        <button type="button" onClick={handlePasteNames} disabled={!pastedNames.trim()} className="inline-flex shrink-0 items-center gap-1 rounded-lg bg-[#0D9488] px-3 py-1.5 text-xs font-medium text-white hover:bg-[#0F766E] disabled:cursor-not-allowed disabled:opacity-40">
                          <ClipboardPaste className="h-3.5 w-3.5" />添加粘贴名单
                        </button>
                      </div>
                    </div>
                  )}
                  <div className="flex-1 overflow-y-auto rounded-xl border border-slate-200">
                    <table className="w-full border-collapse text-sm">
                      <thead className="sticky top-0 bg-slate-50 text-left text-xs text-slate-500">
                        <tr>
                          <th className="w-28 border-b border-slate-200 px-3 py-2 font-medium">学号</th>
                          <th className="border-b border-slate-200 px-3 py-2 font-medium">姓名</th>
                          <th className="w-14 border-b border-slate-200 px-2 py-2" />
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-slate-100">
                        {students.length === 0 ? (
                          <tr>
                            <td colSpan={3} className="px-4 py-10 text-center text-xs text-slate-400">
                              名单为空，可直接粘贴多名学生，或导入 Excel / CSV
                            </td>
                          </tr>
                        ) : (
                          students.map((s, idx) => (
                            <tr key={s.id || `new-${idx}`} className="hover:bg-slate-50/70">
                              <td className="px-3 py-1.5">
                                <input
                                  type="text"
                                  disabled={Boolean(selected.archived)}
                                  value={s.number}
                                  onChange={(e) => updateRow(idx, 'number', e.target.value)}
                                  placeholder="可选"
                                  className="w-full rounded border border-transparent bg-transparent px-1.5 py-1 font-mono text-xs outline-none focus:border-teal-400 focus:bg-white"
                                />
                              </td>
                              <td className="px-3 py-1.5">
                                <input
                                  type="text"
                                  disabled={Boolean(selected.archived)}
                                  value={s.name}
                                  onChange={(e) => updateRow(idx, 'name', e.target.value)}
                                  placeholder="输入姓名"
                                  className="w-full rounded border border-transparent bg-transparent px-1.5 py-1 text-sm outline-none focus:border-teal-400 focus:bg-white"
                                />
                              </td>
                              <td className="px-2 py-1.5 text-center">
                                {!selected.archived && (
                                  <button
                                    type="button"
                                    onClick={() => removeRow(idx)}
                                    className="rounded p-1 text-slate-400 hover:bg-red-50 hover:text-red-600"
                                    title="删除"
                                  >
                                    <Trash2 className="h-3.5 w-3.5" />
                                  </button>
                                )}
                              </td>
                            </tr>
                          ))
                        )}
                      </tbody>
                    </table>
                  </div>

                  {!selected.archived && dirtyStudents && (
                    <div className="mt-3 flex items-center justify-between rounded-lg bg-amber-50 px-3.5 py-2 text-xs text-amber-800">
                      <span>{saveSummary || (duplicateCount ? ('名单有未保存修改，可合并 ' + duplicateCount + ' 个重复姓名') : '名单有未保存修改')}</span>
                      <button
                        type="button"
                        disabled={saving}
                        onClick={() => void handleSaveStudents()}
                        className="rounded-md bg-[#0D9488] px-3 py-1 font-medium text-white hover:bg-[#0F766E] disabled:cursor-wait disabled:opacity-60"
                      >
                        {saving ? '正在保存…' : '保存名单'}
                      </button>
                    </div>
                  )}
                </>
              )}
            </div>
          </div>
        </>
      )}
    </Modal>
  );
}
