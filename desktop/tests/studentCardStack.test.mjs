import assert from 'node:assert/strict';
import test from 'node:test';
import { canAppend, canStartCardStack, cardScanWarning, paperSource, stackImportOptions, stackWarning } from '../src/paperSource.ts';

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

test('仅显式选择自动选面的单面学生整叠卡扫描启用双面采集，仍按每张一份传参', () => {
  assert.deepEqual(stackImportOptions('scan', [], false, 'student_card', 'auto'), {
    source: 'scan', paths: [], duplex: false, scan_mode: 'feeder',
    answer_source: 'student_card', hanvon_batch_driver: false, auto_card_side: true,
  });
  for (const [method, paths, duplex, source] of [
    ['scan', [], true, 'student_card'], ['files', ['1.png'], false, 'student_card'],
    ['files', ['卷.pdf'], false, 'student_card'], ['mobile', [], false, 'student_card'],
    ...['blank', 'teacher', 'student'].map(kind => ['scan', [], false, kind]),
  ]) {
    const request = stackImportOptions(method, paths, duplex, source, 'auto');
    assert.equal('auto_card_side' in request, false);
    assert.deepEqual(request, stackImportOptions(method, paths, duplex, source));
  }
  assert.equal('auto_card_side' in stackImportOptions('scan', [], false, 'student_card', true), false);
});

test('扫描警告从当前学生卡读取，重开仍保留，普通零题卡不误报警', () => {
  const zero = { ...empty, student_card_template: true, card_question_count: 0, blank: [{}] };
  const faint = { ...zero, card_scan_warning: '  卡面过浅，请检查进纸方向。 ' };
  assert.equal(cardScanWarning(faint), '卡面过浅，请检查进纸方向。');
  assert.equal(cardScanWarning(structuredClone(faint)), cardScanWarning(faint));
  const notice = stackWarning(3, { setup: faint, count: 2, feed_warnings: ['002'] });
  assert.doesNotMatch(notice, /已导入/);
  assert.match(notice, /本次计数 2 份，少 1 份.*002/);
  assert.equal(cardScanWarning({ ...faint, card_question_count: 2 }), cardScanWarning(faint));
  for (const other of [null, zero, { ...zero, card_scan_warning: ' ' }, { ...faint, student_card_template: false }]) {
    assert.equal(cardScanWarning(other), '');
  }
});

test('普通练习首份来源不变，手机整叠保持原入口', () => {
  for (const answer of ['blank', 'teacher', 'student']) {
    const request = stackImportOptions('mobile', ['1.jpg'], false, answer);
    assert.equal(request.answer_source, answer);
    assert.equal(request.source, 'mobile');
  }
});
