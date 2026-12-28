import assert from 'node:assert/strict';
import test from 'node:test';
import { canAppend, canStartCardStack, paperSource, stackImportOptions, stackWarning } from '../src/paperSource.ts';

const empty = { card_mode: true, blank: [], context: [], has_questions: false, has_batches: false, has_submissions: false };

test('学生整叠卡仅在新答题卡作业开放，重开底图不能续扫替换', () => {
  assert.equal(canStartCardStack(empty), true);
  assert.equal(canStartCardStack(null), false);
  for (const change of [
    { card_mode: false }, { blank: [{}] }, { context: [{}] }, { has_questions: true },
    { has_batches: true }, { has_submissions: true }, { student_card_template: true },
  ]) assert.equal(canStartCardStack({ ...empty, ...change }), false);
  const loaded = { ...empty, student_card_template: true, blank: [{}], student_answer_source: true };
  assert.equal(canAppend(loaded), false);
  assert.equal(paperSource(loaded), 'blank');
});

test('学生卡单面和正背交替双面均按整叠采集，不打开调图窗口', () => {
  for (const duplex of [false, true]) {
    const options = stackImportOptions('scan', [], duplex, 'student_card');
    assert.deepEqual(options, {
      source: 'scan', paths: [], duplex, scan_mode: duplex ? 'feeder_duplex' : 'feeder',
      answer_source: 'student_card', hanvon_batch_driver: false,
    });
    assert.equal(stackImportOptions('scan', [], duplex, 'student_card', true).hanvon_batch_driver, false);
  }
});

test('PDF 和图片保持文件顺序，首份学生卡参与份数核对', () => {
  for (const [paths, source] of [[['整叠.PDF'], 'pdf'], [['01.png', '02.jpg'], 'photos']]) {
    const options = stackImportOptions('files', paths, false, 'student_card');
    assert.equal(options.source, source);
    assert.equal(options.answer_source, 'student_card');
    assert.deepEqual(options.paths, paths);
    assert.equal(options.hanvon_batch_driver, false);
  }
  assert.equal(stackWarning(3, { count: 3, teacher_pages: 2, feed_warnings: [] }), '');
  assert.match(stackWarning(3, { count: 2, feed_warnings: ['002'] }), /少 1 份.*002/);
});

test('普通练习首份来源不变，手机整叠保持原入口', () => {
  for (const answer of ['blank', 'teacher', 'student']) {
    const request = stackImportOptions('mobile', ['1.jpg'], false, answer);
    assert.equal(request.answer_source, answer);
    assert.equal(request.source, 'mobile');
  }
});
