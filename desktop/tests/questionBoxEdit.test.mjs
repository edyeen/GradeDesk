import { test } from 'node:test';
import assert from 'node:assert/strict';
import { adjustedBox, previewSingle, togetherOnDrag, withDraftChanges } from '../src/questionBoxEdit.ts';
import { pagePoint, boundedOffset, translated } from '../src/questionSelection.ts';

const q={id:'a',page:1,write_box:[.2,.4,.6,.5],number_bbox:[.1,.4,.15,.45],answer:'原答案',
  omr_boxes:[[.2,.4,.3,.5],[.5,.4,.6,.5]]};
const rounded = b => b.map(x=>+x.toFixed(6));

test('左侧选题后拖双框，点击单框、手柄、空白取消和换题后不误拖另一框', () => {
  assert.ok(togetherOnDrag(q,'a','both',false));
  for (const focus of ['number_bbox','write_box',null]) assert.ok(!togetherOnDrag(q,'a',focus,false));
  assert.ok(!togetherOnDrag(q,'b','both',false));
  assert.ok(!togetherOnDrag(q,'a','both',true));
  const moved=translated(q,boundedOffset([q],{x:-.6,y:.9}));
  assert.deepEqual(rounded(moved.write_box),[.1,.9,.5,1]);
  assert.deepEqual(rounded(moved.number_bbox),[0,.9,.05,.95]);
  assert.deepEqual(rounded(moved.omr_boxes[1]),[.4,.9,.5,1]);
});

test('缩放、滚动时按当前纸面坐标计算；单独拖动题号不影响书写框和选项', () => {
  for (const zoom of [.5,1,2.6]) {
    const width=680*zoom,height=960*zoom;
    const a=pagePoint(50+width*.1,20+height*.4,{width,height,left:50,top:20});
    const b=pagePoint(-40+width*.3,-80+height*.65,{width,height,left:-40,top:-80});
    const box=adjustedBox(q,'number_bbox',{x:b.x-a.x,y:b.y-a.y},false);
    assert.deepEqual(rounded(box),[.3,.65,.35,.7]);
    const next=previewSingle(q,'number_bbox',box);
    assert.equal(next.write_box,q.write_box);
    assert.equal(next.omr_boxes,q.omr_boxes);
  }
});

test('右下角缩放固定左上角，约束最小尺寸和纸边；旧涂卡按实际格外沿映射', () => {
  assert.deepEqual(rounded(adjustedBox(q,'write_box',{x:-1,y:-1},true)),[.2,.4,.212,.408]);
  assert.deepEqual(rounded(adjustedBox(q,'write_box',{x:2,y:3},true)),[.2,.4,1,1]);
  assert.deepEqual(rounded(adjustedBox(q,'write_box',{x:-1,y:3},false)),[0,.9,.4,1]);
  const moved=previewSingle({...q,write_box:[0,0,.8,.9]},'write_box',[.3,.3,.5,.5]);
  assert.deepEqual(moved.omr_boxes.map(rounded),[[.3,.3,.35,.5],[.45,.3,.5,.5]]);
  assert.equal(moved.number_bbox,q.number_bbox);
});

test('题框回执保留教师未保存文字，使用新核号状态和新坐标，不串到另一题', () => {
  const draft={...q,answer:'未保存',label:'新题号',rubric:'草稿'};
  const saved={...q,write_box:[.1,.2,.5,.4],card_number_pending:true};
  assert.deepEqual(withDraftChanges(saved,q,draft),{...saved,answer:'未保存',label:'新题号',rubric:'草稿'});
  assert.equal(withDraftChanges(saved,q,{...draft,id:'b'}),saved);
  assert.equal(saved.answer,'原答案');
});
