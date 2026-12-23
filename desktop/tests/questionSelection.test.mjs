import assert from 'node:assert/strict';
import test from 'node:test';
import { boundedOffset, enclosedIds, marquee, pagePoint, toggleId, translated } from '../src/questionSelection.ts';

const a = { id: 'a', page: 1, write_box: [.25, .2, .4, .3], number_bbox: [.05, .2, .1, .3] };
const b = { id: 'b', page: 1, write_box: [.6, .5, .8, .7], omr_boxes: [[.6, .5, .65, .7], [.75, .5, .8, .7]] };
const back = { ...a, page: 2, id: 'c' };

test('滚动和缩放后反向框选仅命中当前面，边缘擦过不选中', () => {
  for (const zoom of [.5, 1, 1.6, 2.6]) {
    const rect = { left: -143, top: -329, width: 680 * zoom, height: 944 * zoom };
    const at = (x, y) => pagePoint(rect.left + rect.width * x, rect.top + rect.height * y, rect);
    const box = marquee(at(.62, .6), at(.2, .1));
    assert.deepEqual(enclosedIds([a, b, back], 1, box), ['a']);
    assert.deepEqual(enclosedIds([a, b, back], 1, marquee(at(.8, .8), at(.1, .1))), ['a','b']);
    assert.deepEqual(enclosedIds([a, b, back], 1, marquee(at(.02, .18), at(.12, .33))), ['a']);
  }
});

test('点选增减不重复，整体移动按最外侧的题号和选项框限制', () => {
  assert.deepEqual(toggleId(toggleId(['a'], 'b'), 'a'), ['b']);
  const offset = boundedOffset([a, b], { x: -.5, y: .6 });
  assert.deepEqual(offset, { x: -.05, y: .3 });
  assert.equal(translated(a, offset).number_bbox[0], 0);
  assert.equal(translated(b, offset).omr_boxes[1][3], 1);
  assert.equal(b.omr_boxes[1][3], .7);
  assert.deepEqual(boundedOffset([a, b], { x: .65, y: -.9 }), { x: .2, y: -.2 });
});
