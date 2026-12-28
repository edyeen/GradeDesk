import assert from 'node:assert/strict';
import test from 'node:test';
import { cardAction, cardAnswerFile, cardPaperImport } from '../src/cardAnswerSource.ts';

const extra = { answer_key: false };
const demo = { answer_key: true, teacher_demo: true };
const key = { answer_key: true, teacher_demo: false, card_paper: null };
const blank = { answer_key: true, card_paper: 'blank' };
const student = { answer_key: true, card_paper: 'student' };

test('两种对应试题只作为答案资料导入，不设置示范卡或普通学生卷标志', () => {
  for (const card_paper of ['blank', 'student']) {
    const paths = ['原卷.pdf', '附页.jpg'];
    assert.deepEqual(cardPaperImport(card_paper, paths), { kind: 'context', answer_key: true, card_paper, paths });
    for (const scan_mode of ['feeder', 'feeder_duplex']) {
      assert.deepEqual(cardPaperImport(card_paper, [], scan_mode), {
        kind: 'context', answer_key: true, card_paper, paths: [], scan: true,
        scan_mode, duplex: scan_mode === 'feeder_duplex', physical: true,
      });
    }
  }
});

test('试题独立计页，预览跳过补充资料，移除和替换后跟随实际页面', () => {
  const file = cardAnswerFile([extra, student, student, student]);
  assert.deepEqual(file, { source: 'student', label: '学生已作答的试题', count: 3, index: 1 });
  assert.equal(cardAnswerFile([extra, student]).count, 1);
  assert.equal(cardAnswerFile([extra]), null);
  assert.equal(cardAnswerFile([extra, blank]).source, 'blank');
  assert.equal(cardAnswerFile([demo]).source, 'demo');
  assert.equal(cardAnswerFile([key]).source, 'key');
});

test('必须有题框且实际导入来源一致才能解题，选择其他来源不能沿用旧文件', () => {
  for (const sheet of [blank, student]) {
    const file = cardAnswerFile([sheet]);
    assert.deepEqual(cardAction(sheet.card_paper, file, true), { label: 'AI 解题并匹配答题卡', enabled: true });
    assert.equal(cardAction(sheet.card_paper, file, false).enabled, false);
    assert.equal(cardAction(sheet.card_paper, null, true).enabled, false);
    for (const choice of ['demo', 'key', 'paste', sheet === student ? 'blank' : 'student']) {
      assert.equal(cardAction(choice, file, true).enabled, false);
    }
  }
  assert.deepEqual(cardAction('demo', cardAnswerFile([demo]), false), { label: '识别示范卡答案', enabled: true });
  assert.deepEqual(cardAction('key', cardAnswerFile([key]), false), { label: '识别参考答案', enabled: true });
});

test('混入旧答案或示范卡标记时拦截识别', () => {
  for (const pages of [[demo, student], [student, blank], [blank, key], [{ ...student, teacher_demo: true }]]) {
    const file = cardAnswerFile(pages);
    assert.equal(file.source, 'mixed');
    for (const choice of ['demo', 'key', 'blank', 'student']) {
      assert.equal(cardAction(choice, file, true).enabled, false);
    }
  }
});
