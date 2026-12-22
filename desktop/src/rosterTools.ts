export interface RosterInput {
  id?: string;
  number?: string;
  name: string;
}

export interface DedupedRoster<T extends RosterInput> {
  students: T[];
  removed: number;
}

export function normalizeRosterName(value: string): string {
  return value.normalize('NFKC').replace(/\s+/gu, '').toLocaleLowerCase();
}

function normalizeStudentNumber(value: string): string {
  return value.normalize('NFKC').trim().toLocaleLowerCase();
}

export function dedupeRoster<T extends RosterInput>(rows: T[]): DedupedRoster<T> {
  const students: T[] = [];
  let removed = 0;

  for (const row of rows) {
    const name = row.name.trim();
    const key = normalizeRosterName(name);
    if (!key) {
      students.push(row);
      continue;
    }

    const number = row.number?.trim() ?? '';
    const existingIndex = students.findIndex((existing) => {
      if (normalizeRosterName(existing.name) !== key) return false;
      const existingNumber = existing.number?.trim() ?? '';
      return !existingNumber || !number || normalizeStudentNumber(existingNumber) === normalizeStudentNumber(number);
    });
    if (existingIndex < 0) {
      students.push({ ...row, name });
      continue;
    }

    const existing = students[existingIndex];
    if (!existing.number?.trim() && number) {
      students[existingIndex] = { ...existing, number, name: existing.name.trim() };
    }
    removed += 1;
  }

  return { students, removed };
}

export function parsePastedNames(value: string): string[] {
  return value
    .split(/[\s,，、;；]+/u)
    .map((name) => name.trim())
    .filter(Boolean);
}

export function appendPastedNames<T extends RosterInput>(rows: T[], value: string) {
  const names = parsePastedNames(value);
  const initial = dedupeRoster(rows);
  const result = dedupeRoster([...initial.students, ...names.map((name) => ({ id: '', number: '', name }) as T)]);
  const added = result.students.length - initial.students.length;
  return { students: result.students, added, skipped: names.length - added, removedExisting: initial.removed };
}

export interface BatchSheetSelectionItem {
  sheet_name: string;
  status: 'ready' | 'skipped' | 'error';
  action: 'create' | 'update' | 'skip' | 'error';
  count: number;
  conflicts: { number: string; previous_name: string; incoming_name: string }[];
}

export interface BatchSelectionSummary {
  selectedCount: number;
  createCount: number;
  updateCount: number;
  studentCount: number;
  conflictSheets: number;
  totalConflicts: number;
}

export function defaultSelectedBatchSheets<T extends BatchSheetSelectionItem>(sheets: T[]): string[] {
  return sheets.filter((sheet) => sheet.status === 'ready').map((sheet) => sheet.sheet_name);
}

export function summarizeBatchSelection<T extends BatchSheetSelectionItem>(
  sheets: T[],
  selectedNames: string[],
): BatchSelectionSummary {
  const selectedSet = new Set(selectedNames);
  let selectedCount = 0;
  let createCount = 0;
  let updateCount = 0;
  let studentCount = 0;
  let conflictSheets = 0;
  let totalConflicts = 0;

  for (const sheet of sheets) {
    if (sheet.status !== 'ready' || !selectedSet.has(sheet.sheet_name)) continue;
    selectedCount += 1;
    if (sheet.action === 'create') createCount += 1;
    if (sheet.action === 'update') updateCount += 1;
    studentCount += sheet.count;
    if (sheet.conflicts.length > 0) {
      conflictSheets += 1;
      totalConflicts += sheet.conflicts.length;
    }
  }

  return { selectedCount, createCount, updateCount, studentCount, conflictSheets, totalConflicts };
}

export function canCommitBatchImport<T extends BatchSheetSelectionItem>(
  sheets: T[],
  selectedNames: string[],
  allowConflicts: boolean,
): boolean {
  const summary = summarizeBatchSelection(sheets, selectedNames);
  if (summary.selectedCount === 0) return false;
  return summary.totalConflicts === 0 || allowConflicts;
}

export function formatBatchImportNotice(result: {
  created_count: number;
  updated_count: number;
  total_students: number;
  duplicates_removed: number;
}): string {
  const actions: string[] = [];
  if (result.created_count > 0) actions.push(`新建 ${result.created_count} 个班级`);
  if (result.updated_count > 0) actions.push(`更新 ${result.updated_count} 个班级`);
  const actionText = actions.length > 0 ? actions.join('、') : '完成导入';
  const dedupeText = result.duplicates_removed > 0 ? `，自动去重 ${result.duplicates_removed} 人` : '';
  return `已批量导入：${actionText}，共 ${result.total_students} 名学生${dedupeText}`;
}
