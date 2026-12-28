import test from 'node:test';
import assert from 'node:assert/strict';
import { dragOrigin, dragPatch, hasMultipleMarks, hitMark, translateMark } from '../src/markDrag.ts';

const item = { mark_box: [.01,.02,.09,.07], symbol: { box: [.48,.54,.6,.62] } };

test('多选题的各个符号均可点选，不把多个批注误写成一个位置', () => {
  const other = [.7,.54,.8,.62];
  const multi = { ...item, symbol: { ...item.symbol, boxes: [item.symbol.box,other] } };
  assert.ok(hasMultipleMarks(multi));
  assert.ok(hitMark(multi,.52,.57));
  assert.ok(hitMark(multi,.74,.57));
  assert.ok(!hitMark(multi,.65,.57));
  assert.equal(dragPatch(multi,item.symbol.box,other), null);
  assert.ok(!hasMultipleMarks(item));
});

test('从可见批注起拖，缩放画布后仍按同一纸面位移提交，不按旧落点限位', () => {
  const start = dragOrigin(item);
  assert.equal(start, item.symbol.box);
  for (const zoom of [.5, 1, 2.6]) {
    const end = translateMark(start, -30*zoom/(600*zoom), 18*zoom/(900*zoom));
    const patch = dragPatch(item, start, end);
    assert.deepEqual(patch.drag_from, start);
    assert.deepEqual(patch.mark_box.map(v => +v.toFixed(6)), [.43,.56,.55,.64]);
    assert.equal(patch.action, 'drag');
    assert.equal(patch.confirm_position, true);
    assert.equal('verdict' in patch, false);
  }
});

test('单击、轻微抖动和拖回原位不保存，不切换为手动定位', () => {
  const start = dragOrigin(item);
  for (const delta of [0,.001,-.001]) {
    assert.equal(dragPatch(item, start, translateMark(start, delta, -delta)), null);
  }
});

test('纸边按可见框限位，重复拖动保持宽高，缺符号仍走原始框协议', () => {
  const start = dragOrigin(item);
  const edge = translateMark(start, 1, -1);
  assert.deepEqual(edge.map(v => +v.toFixed(6)), [.877,.003,.997,.083]);
  const second = translateMark(edge, -.2, .4);
  assert.deepEqual(second.map(v => +v.toFixed(6)), [.677,.403,.797,.483]);
  const pending = { ...item, symbol: null };
  assert.equal(dragOrigin(pending), item.mark_box);
  assert.equal(dragPatch(pending, pending.mark_box, second).drag_from, undefined);
});
