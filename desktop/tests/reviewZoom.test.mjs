import { test } from 'node:test';
import assert from 'node:assert/strict';
import { changeZoom, scrollCorrection, sheetAnchor, sheetSize, visibleBoxCenter } from '../src/reviewZoom.ts';
import { dragPatch, hitMark, translateMark } from '../src/markDrag.ts';
import { placementBox } from '../src/reviewMarks.ts';

test('整卷缩放同时改变容器占比和宽屏上限，放大可超出可视区', () => {
  const width = (available, zoom) => {
    const size = sheetSize(zoom);
    assert.ok(size.width.endsWith('%') && size.maxWidth.endsWith('px'));
    return Math.min(available * parseFloat(size.width) / 100, parseFloat(size.maxWidth));
  };
  for (const available of [329, 361, 567, 900]) {
    const base = Math.min(690, available);
    assert.equal(width(available, 1), base);
    assert.equal(width(available, changeZoom(1, .15)), base * 115 / 100);
    assert.equal(width(available, changeZoom(1, 2)), base * 260 / 100);
    assert.equal(width(available, changeZoom(1, -1)), base / 2);
  }
  assert.equal(changeZoom(changeZoom(1, .12), -.12), 1);
});

test('核对答案放大后保留右侧题框，选框已滚出可视区时保持当前阅读位置', () => {
  const view = {left: 300, top: 120, width: 420, height: 300};
  const sheet = {left: 310, top: 0, width: 400, height: 600};
  const box = [.8, .5, .9, .6];
  const center = visibleBoxCenter(sheet, view, box);
  assert.ok(Math.abs(center.clientX - 650) < 1e-8 && Math.abs(center.clientY - 330) < 1e-8);
  const anchor = sheetAnchor(sheet, view, center);
  const enlarged = {...sheet, width: 800, height: 1200};
  const correction = scrollCorrection(anchor, enlarged);
  const after = visibleBoxCenter({...enlarged, left: 310-correction.left, top: -correction.top}, view, box);
  assert.ok(Math.abs(after.clientX-center.clientX) < 1e-8 && Math.abs(after.clientY-center.clientY) < 1e-8);
  for (const b of [undefined, null, [], [.4, .8, .6, .9], [.3, 0, .4, .1]]) {
    assert.equal(visibleBoxCenter(sheet, view, b), undefined);
  }
  assert.equal(visibleBoxCenter({...sheet, left: -100}, view, box), undefined);
});

test('按钮缩放保持可视区中心，滚轮保持指针下的同一纸面点，兼容滚动和居中偏移', () => {
  const view = {left: 250, top: 170, width: 340, height: 280};
  const sheet = {left: 270, top: 60, width: 300, height: 420};
  const next = {left: 258, top: 60, width: 600, height: 840};
  for (const pointer of [undefined, {clientX: 350, clientY: 220}]) {
    const anchor = sheetAnchor(sheet, view, pointer);
    const delta = scrollCorrection(anchor, next);
    const after = sheetAnchor({...next, left: next.left-delta.left, top: next.top-delta.top}, view, pointer);
    assert.deepEqual(after, anchor);
  }
  assert.equal(sheetAnchor({...sheet, height: 0}, view), null);
  assert.equal(sheetAnchor(sheet, view, {clientX: 252, clientY: 300}).x, 0);
});

test('缩放滚动后仍按可见批注命中并计算手动落点，不二次缩放', () => {
  const item = {mark_box: [.1, .3, .2, .4], symbol: {box: [.4, .3, .5, .4]}};
  for (const zoom of [.5, 1, 1.3, 2.6]) {
    const sheet = {left: -80, top: -210, width: 360*zoom, height: 500*zoom};
    const point = (x,y) => sheetAnchor(sheet, sheet, {
      clientX: sheet.left + x * sheet.width, clientY: sheet.top + y * sheet.height,
    });
    const start = point(.45, .35), end = point(.55, .45);
    assert.ok(hitMark(item, start.x, start.y));
    const moved = translateMark(item.symbol.box, end.x-start.x, end.y-start.y);
    const patch = dragPatch(item, item.symbol.box, moved);
    assert.deepEqual(patch.drag_from, item.symbol.box);
    const round = box => box.map(v => +v.toFixed(5));
    assert.deepEqual(round(patch.mark_box), [.5,.4,.6,.5]);
    assert.deepEqual(round(placementBox(item, end.x, end.y)), round(patch.mark_box));
  }
});
