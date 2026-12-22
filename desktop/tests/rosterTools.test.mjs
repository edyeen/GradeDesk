import assert from 'node:assert/strict';
import test from 'node:test';
import {
  appendPastedNames,
  canCommitBatchImport,
  dedupeRoster,
  defaultSelectedBatchSheets,
  formatBatchImportNotice,
  parsePastedNames,
  summarizeBatchSelection,
} from '../src/rosterTools.ts';

test('pasted names split on whitespace, line breaks, and common list separators', () => {
  assert.deepEqual(parsePastedNames('示例甲 示例乙\n示例丙\t示例丁、示例戊'), ['示例甲', '示例乙', '示例丙', '示例丁', '示例戊']);
});

test('pasted names append once and report duplicates already on the roster', () => {
  const result = appendPastedNames([{ id: '1', number: '', name: '示例甲' }], '示例乙\n示例甲 示例乙');
  assert.deepEqual(result.students.map(({ name }) => name), ['示例甲', '示例乙']);
  assert.equal(result.added, 1);
  assert.equal(result.skipped, 2);
});

test('pasting into a roster also removes its existing duplicate names', () => {
  const result = appendPastedNames([
    { id: '1', number: '', name: '示例甲' },
    { id: '2', number: '', name: '示例甲' },
  ], '示例乙');
  assert.deepEqual(result.students.map(({ name }) => name), ['示例甲', '示例乙']);
  assert.equal(result.removedExisting, 1);
  assert.equal(result.added, 1);
});

test('name deduplication normalizes spaces while retaining numbered namesakes', () => {
  const result = dedupeRoster([
    { id: '1', number: '001', name: '示例甲' },
    { id: '2', number: '', name: ' 示 例 甲 ' },
    { id: '3', number: '002', name: '示例甲' },
  ]);
  assert.deepEqual(result.students, [
    { id: '1', number: '001', name: '示例甲' },
    { id: '3', number: '002', name: '示例甲' },
  ]);
  assert.equal(result.removed, 1);
});

test('batch import helpers select ready sheets, enforce conflict confirmation, and summarize', () => {
  const sheets = [
    { sheet_name: '五年级1班', status: 'ready', action: 'create', count: 35, conflicts: [] },
    {
      sheet_name: '五年级2班',
      status: 'ready',
      action: 'update',
      count: 32,
      conflicts: [{ number: '01', previous_name: '示例甲', incoming_name: '示例乙' }],
    },
    { sheet_name: '填写说明', status: 'skipped', action: 'skip', count: 0, conflicts: [] },
    { sheet_name: '异常表', status: 'error', action: 'error', count: 0, conflicts: [] },
  ];

  const selected = defaultSelectedBatchSheets(sheets);
  assert.deepEqual(selected, ['五年级1班', '五年级2班']);

  const summary = summarizeBatchSelection(sheets, selected);
  assert.deepEqual(summary, {
    selectedCount: 2,
    createCount: 1,
    updateCount: 1,
    studentCount: 67,
    conflictSheets: 1,
    totalConflicts: 1,
  });

  // Conflicts must block commit until explicitly confirmed, or until conflicting sheet is unchecked.
  assert.equal(canCommitBatchImport(sheets, selected, false), false);
  assert.equal(canCommitBatchImport(sheets, selected, true), true);
  assert.equal(canCommitBatchImport(sheets, ['五年级1班'], false), true);
  assert.equal(canCommitBatchImport(sheets, [], true), false);

  assert.equal(
    formatBatchImportNotice({ created_count: 8, updated_count: 0, total_students: 320, duplicates_removed: 0 }),
    '已批量导入：新建 8 个班级，共 320 名学生',
  );
  assert.equal(
    formatBatchImportNotice({ created_count: 2, updated_count: 1, total_students: 98, duplicates_removed: 3 }),
    '已批量导入：新建 2 个班级、更新 1 个班级，共 98 名学生，自动去重 3 人',
  );
});
