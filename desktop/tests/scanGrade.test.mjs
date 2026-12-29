import test from 'node:test';
import assert from 'node:assert/strict';
import { api, mediaUrl, singleScanSources } from '../src/api.ts';
import { webScanProfile } from '../src/hanvon.ts';
import { scanGradeBlocker, scanGradeDevice, scanGradeHint, scanGradeOutcome } from '../src/scanGrade.ts';

test('提示逐页和整叠导出的区别，部分完成不计入批完', () => {
  assert.match(scanGradeHint('NAPS2 · wia:模拟'), /逐页导出.*整叠导出.*扫描结束后/);
  assert.match(scanGradeHint('汉王 WebScan · 免调图'), /完整可读.*扫完后/);
  const result = { batch_id: 'new', count: 3, completed: 3, fully_completed: 2, failed: 0 };
  assert.match(scanGradeOutcome({ status: 'done', result }).warning, /已批完 2 份.*1 份未完成/);
  assert.match(scanGradeOutcome({ status: 'cancelled' }).warning, /计费.*勿重复进纸/);
});

const info = { platform: 'windows', scan_capabilities: { feeder: true, scan_grade: true } };
const state = { devices: { scanner_profile: webScanProfile }, model_configured: true };
const empty = { active: false, duplex: false, front_count: 0, back_count: 0, rows: [] };
const data = { blank_count: 1, questions_ready: true, layout_approved: true, pending: empty };

test('边扫边批需要明确的 Windows 输稿器和单面已确认模板', () => {
  assert.equal(scanGradeBlocker(info, state, data), '');
  assert.ok(scanGradeBlocker(info, state, null));
  for (const platform of ['linux', 'macos'])
    assert.match(scanGradeBlocker({ ...info, platform }, state, data), /Windows/);
  for (const scanner_profile of ['twain:HW-3100', 'wia:Other', 'NAPS2', '汉王 HW-3125（直连）'])
    assert.match(scanGradeBlocker(info, { ...state, devices: { scanner_profile } }, data), /WebScan/);
  assert.match(scanGradeBlocker({ ...info, scan_capabilities: { feeder: false } }, state, data), /输稿器/);
  for (const blank_count of [0, 2, 3])
    assert.ok(scanGradeBlocker(info, state, { ...data, blank_count }));
  for (const flag of ['layout_approved', 'questions_ready'])
    assert.match(scanGradeBlocker(info, state, { ...data, [flag]: false }), /第 2 步/);
  assert.match(scanGradeBlocker(info, { ...state, model_configured: false }, data), /配置批改模型/);
  const offline = { ...state, model_configured: false };
  const omr = { ...data, local_omr: true };
  assert.equal(scanGradeBlocker(info, offline, omr), '');
  assert.match(scanGradeBlocker(info, offline, { ...omr, layout_approved: false }), /第 2 步/);
  assert.match(scanGradeBlocker(info, offline, { ...omr, blank_count: 2 }), /单面模板/);
});

test('WIA/TWAIN 仅配套 NAPS2 单面启用，未选择、命名配置和其他平台保留普通扫描', () => {
  const configured = scanner_profile => ({ ...state, devices: { scanner_profile, scanner_exe: 'C:/NAPS2/NAPS2.Console.exe' } });
  for (const profile of ['wia:Scanner', 'twain:HW-3100 系列-TWAIN']) {
    const s = configured(profile);
    assert.equal(scanGradeBlocker(info, s, data), '');
    assert.equal(scanGradeDevice(info, s), 'NAPS2 · ' + profile);
    assert.equal(scanGradeDevice({ ...info, platform: 'macos' }, s), '');
    assert.equal(scanGradeDevice({ ...info, scan_capabilities: { feeder: true, scan_grade: false } }, s), '');
    assert.ok(scanGradeBlocker(info, s, { ...data, pending: { ...empty, duplex: true } }));
    assert.deepEqual(singleScanSources('windows', profile).map(s => s.mode), ['flatbed', 'feeder']);
  }
  for (const profile of ['', 'wia: ', 'twain:', 'mac-ic:Test', '本机配置', '汉王 HW-3125（直连）'])
    assert.equal(scanGradeDevice(info, configured(profile)), '');
  assert.deepEqual(singleScanSources('macos', webScanProfile).map(s => s.mode), ['flatbed', 'feeder']);
});

test('有配对草稿或残留页面就拦截，清空后重新判断', () => {
  for (const draft of [{ active: true }, { front_count: 1 }, { back_count: 1 }, { rows: [{}] }])
    assert.match(scanGradeBlocker(info, state, { ...data, pending: { ...empty, ...draft } }), /草稿/);
  assert.equal(scanGradeBlocker(info, state, data), '');
});

test('普通单面扫描不发批改请求，确认边扫边批时携带所选模式和新批次信息', async (t) => {
  const { window, fetch } = globalThis;
  t.after(() => Object.assign(globalThis, { window, fetch }));
  const origin = 'http://localhost';
  globalThis.window = { location: { hash: '#local=mock', origin } };
  const calls = [];
  globalThis.fetch = async (url, init) => {
    calls.push([url.slice(origin.length), init.method, JSON.parse(init.body)]);
    return { ok: true, text: async () => '{"id":"mock1","kind":"grade"}' };
  };
  const direct = { scan: true, scan_mode: 'feeder', side: 'fronts', paths: [] };
  await api.importPendingPages(direct, 'scan1');
  assert.deepEqual(calls.shift(), ['/api/batches/pending/import?scan_id=scan1', 'POST', direct]);
  for (const mode of ['fast', 'precise']) {
    const body = { mode, class_id: 'sample', name: '匿名示例', confirmed: true };
    const task = await api.startScanGrade(body);
    assert.equal(task.kind, 'grade');
    assert.deepEqual(calls.shift(), ['/api/batches/scan-grade', 'POST', body]);
  }
  assert.deepEqual(calls, []);
});

test('停止或出错不选择任何批次，不误报保存，下一次只选本次新批次', () => {
  const result = { batch_id: 'new', count: 40, completed: 40, failed: 0, remaining: 3, summary_message: '待复核 3 题' };
  for (const status of ['cancelled', 'error']) {
    const notice = scanGradeOutcome({ status, result, error: '恢复目录 mock' });
    assert.equal(notice.batchId, '');
    assert.match(notice.warning, /未提交成绩/);
    assert.match(notice.warning, /恢复目录 mock/);
    assert.doesNotMatch(notice.message, /已保存|完成/);
  }
  assert.equal(scanGradeOutcome({ status: 'done', result: null }).batchId, '');
  for (const failed of [0, 1]) {
    const notice = scanGradeOutcome({ status: 'done', result: { ...result, completed: 38, failed } });
    assert.equal(notice.batchId, 'new');
    assert.match(notice.warning, /未完成/);
  }
  assert.deepEqual(scanGradeOutcome({ status: 'done', result }), { batchId: 'new', message: '待复核 3 题', warning: '' });
});

test('待配对正背面按行加载缩略图，展开恢复原图且保持鉴权和版本参数', () => {
  const backend = { url: 'http://localhost', token: 'mock+token' };
  for (const side of ['pending_front', 'pending_back']) {
    const original = mediaUrl(backend, side, 39, 'project:7');
    assert.equal(original, `http://localhost/api/media/${side}/39?token=mock%2Btoken&v=project%3A7`);
    assert.equal(mediaUrl(backend, side, 39, 'project:7', true), original + '&thumbnail=true');
    assert.equal(mediaUrl(backend, side, 39, 'project:7', false), original);
  }
  assert.equal(mediaUrl({ url: '' }, 'pending_front', 0, undefined, true), '/api/media/pending_front/0?thumbnail=true');
});
