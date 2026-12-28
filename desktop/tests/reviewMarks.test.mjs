import test from 'node:test';
import assert from 'node:assert/strict';
import { fastFocusAfterSave, markStatus, placementBox, previewCrop } from '../src/reviewMarks.ts';

const mark = [.21, .32, .25, .35];
const symbol = { box: mark, paths: [], paper: [195, 270], circle: true };
const item = {
  run_index: 2, submission: 3, id: 'q1', verdict: 'incorrect', mark_box: mark,
  crop_rect: [.16, .28, .34, .4], target_box: [.2, .31, .31, .36], symbol,
  position_pending: false, geometry_review: false, geometry_note: '', issue: false,
};

test('可靠位置直接使用批注图形，无需重复点选或再确认', () => {
  const status = markStatus(item, false);
  assert.equal(status.symbol, symbol);
  assert.equal(status.risk, false);
  assert.equal(status.note, '');
  assert.equal(status.canConfirm, false);
  assert.deepEqual(previewCrop(item, status.boxes), item.crop_rect);
});

test('错题圈、叉和半对均保留服务端实际几何，裁图包含偏移及多选的全部符号', () => {
  const far = [.58, .67, .7, .72];
  const boxes = [mark, far];
  const status = markStatus({ ...item, symbol: { ...symbol, boxes } }, false);
  const [l,t,r,b] = previewCrop(item, status.boxes);
  assert.ok(l <= .16 && t <= .28 && r > .7 && b > .72);
  const paths = [[[7, 2], [8, 3]], [[7, 3], [8, 2]]];
  for (const verdict of ['incorrect', 'partial', 'correct']) {
    const moved = { box: far, circle: false, paths, paper: [195,270] };
    const view = markStatus({ ...item, symbol: moved, verdict }, false);
    assert.equal(view.symbol, moved);
    assert.ok(previewCrop(item, view.boxes)[2] > .7);
  }
  assert.deepEqual(previewCrop({ ...item, crop_rect: null }, boxes), [0,0,1,1]);
});

test('未判与不留痕的正确题只提示辅助落点，不绘制红笔，不隐藏半对', () => {
  const pending = markStatus({ ...item, verdict: 'needs_review' }, false);
  assert.equal(pending.symbol, null);
  assert.match(pending.note, /判分后/);
  assert.equal(pending.risk, false);
  const hidden = markStatus({ ...item, verdict: 'correct' }, true);
  assert.equal(hidden.symbol, null);
  assert.match(hidden.note, /不留痕/);
  assert.ok(markStatus({ ...item, verdict: 'partial' }, true).symbol);
});

test('位置缺失、未定位、越界与缺图均不提供直接确认，待核位置保留原因', () => {
  for (const sample of [{ mark_box: null, symbol: null }, { position_pending: true }, { symbol: { ...symbol, box: null } },
    { symbol: { ...symbol, boxes: [mark, [.97,.5,1.01,.53]] } }, { symbol: null }]) {
    const view = markStatus({ ...item, geometry_review: true, geometry_note: '模拟风险', ...sample }, false);
    assert.equal(view.risk, true);
    assert.match(view.note, /模拟风险/);
    assert.equal(view.canConfirm, false);
  }
  const risk = markStatus({ ...item, geometry_review: true, geometry_note: '需核对纸边' }, false);
  assert.equal(risk.canConfirm, true);
  assert.equal(risk.symbol, symbol);
  assert.match(risk.note, /纸边/);
});

test('整卷与局部共用落点，保留原大小，未定位不套用不可靠尺寸，纸边不越界', () => {
  const moved = placementBox(item, .56, .74);
  assert.ok(moved.every((value,i) => Math.abs(value - [.54,.725,.58,.755][i]) < 1e-8));
  const fallback = placementBox({ ...item, position_pending: true }, 0, 1);
  assert.ok(fallback[0] >= 0 && fallback[3] <= 1);
  assert.ok(Math.abs(fallback[2]-fallback[0]-.03) < 1e-8);
});

const current = { ...item, issue: true, reviewed: false, position_pending: true };
const next = { ...current, id: 'q2' };
const other = { ...current, run_index: 4, submission: 7 };
const saved = { ...item, reviewed: true, output_issue: false };
const run = { run_index: 2, submission: 3, revision_mismatch: false, items: [saved] };

test('保存定位后仅前进一步，按原队列的下一题定位，跨卷同号也不混淆', () => {
  for (const verdict of ['correct', 'partial', 'incorrect']) {
    const result = { ...run, items: [{ ...saved, verdict }] };
    assert.equal(fastFocusAfterSave(current, next, result, { issues: [other, next] }), '2:q2');
    assert.equal(fastFocusAfterSave(current, other, result, { issues: [next, other] }), '4:q1');
  }
});

test('定位成功但判分、转录或几何仍有疑点时保留当前题，补判后才进入下一题', () => {
  for (const verdict of ['needs_review', 'incorrect']) {
    const pending = { ...saved, verdict, issue: true, reviewed: false };
    const result = { ...run, items: [pending] };
    assert.equal(fastFocusAfterSave(current, next, result, { issues: [next, pending] }), '2:q1');
    assert.equal(fastFocusAfterSave(pending, next, run, { issues: [next] }), '2:q2');
  }
  assert.equal(fastFocusAfterSave(current, next, run, { issues: [current, next] }), '2:q1');
});

test('最后一题直接收尾，其他批次仍有同号题时不跨批，后台移除下一题时不套用旧下标', () => {
  assert.equal(fastFocusAfterSave(current, undefined, run, { issues: [] }), '');
  assert.equal(fastFocusAfterSave(current, undefined, run, { issues: [other] }), '');
  assert.equal(fastFocusAfterSave(current, next, run, { issues: [other] }), '');
});

test('拒绝串卷、旧版本、缺项或仍有判分和位置风险的矛盾回执', () => {
  const review = { issues: [next] };
  for (const change of [{ run_index: 5 }, { submission: 8 }, { revision_mismatch: true }, { items: [next] }])
    assert.equal(fastFocusAfterSave(current, next, { ...run, ...change }, review), null);
  for (const change of [{ reviewed: false }, { verdict: 'needs_review' }, { issue: true }, { output_issue: true },
    { position_pending: true }, { geometry_review: true }, { mark_box: null }, { mark_box: [-.1, .2, .4, .5] }])
    assert.equal(fastFocusAfterSave(current, next, { ...run, items: [{ ...saved, ...change }] }, review), null);
});
