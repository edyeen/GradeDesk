import test from 'node:test';
import assert from 'node:assert/strict';
import { canStartLayout, layoutConsent, layoutSelection, validPreview, validProposal } from '../src/cardLayout.ts';
import { quickNumber } from '../src/cardNumbers.ts';

const preview = { preview_id: 'preview', images: ['data:image/png;base64,AAAA', 'data:image/jpeg;base64,BBBB'] };
const changes = ['number', 'box', 'add'].map((kind, i) => ({
  id: 'change-' + i, kind, page: i < 2 ? 1 : 2, before: '', after: '一·1',
  write_box: [.2,.3,.4,.5], number_bbox: [.1,.3,.2,.5], omr_boxes: [[.2,.3,.3,.4]],
}));
const proposal = { proposal_id: 'proposal', changes, skipped_count: 1 };

test('整面比对只允许选择未锁定的建议，校验原框坐标，保留项不能伪造采纳', () => {
  const locked = { ...changes[0], locked: '已确认', old_write_box: changes[0].write_box };
  const keep = { ...changes[1], kind: 'keep' };
  const diff = { ...proposal, changes: [locked,keep,changes[2]] };
  assert.equal(validProposal(diff, 2), true);
  assert.equal(layoutSelection('t',diff,new Set([locked.id])), null);
  assert.equal(layoutSelection('t',diff,new Set([keep.id,changes[2].id])), null);
  assert.deepEqual(layoutSelection('t',diff,new Set([changes[2].id])).ids,[changes[2].id]);
  for (const patch of [{ old_write_box: [] }, { old_number_bbox: [-1,0,1,1] }, { old_omr_boxes: [[0,1,1,1]] }]) {
    assert.equal(validProposal({ ...diff, changes: [{ ...locked, ...patch }] },2), false);
  }
});

test('补定位不依赖题数、自动重定位权限或试题，整卡已确认、已批、操作中和缺凭据禁用', () => {
  assert.equal(canStartLayout('token', false, 0, false), true);
  for (const args of [['',false,0,false], ['t',undefined,0,false], ['t',true,0,false], ['t',false,1,false], ['t',false,0,true]]) {
    assert.equal(canStartLayout(...args), false);
  }
});

test('遮挡图须为本机数据，逐页查看后仍需单独授权，发送不带图像或原始数据', () => {
  const seen = new Set([1,2]);
  for (const images of [[], ['https://example.invalid/image'], ['data:text/html;base64,AAAA']]) {
    assert.equal(validPreview({ ...preview, images }), false);
  }
  assert.equal(layoutConsent('t', preview, seen, false), null);
  assert.equal(layoutConsent('t', preview, new Set([1]), true), null);
  assert.equal(layoutConsent('t', { ...preview, preview_id: '' }, seen, true), null);
  assert.deepEqual(layoutConsent('t', preview, seen, true), { layout_token: 't', preview_id: 'preview', consent: true });
});

test('只提交勾选建议的 ID，未选、过期或空方案不提交', () => {
  assert.equal(validProposal(proposal, 2), true);
  assert.equal(layoutSelection('t', proposal, new Set()), null);
  assert.equal(layoutSelection('t', proposal, new Set(['deleted'])), null);
  assert.equal(layoutSelection('', proposal, new Set(['change-0'])), null);
  assert.deepEqual(layoutSelection('t', proposal, new Set(['change-2','change-0'])),
    { layout_token: 't', proposal_id: 'proposal', ids: ['change-0','change-2'] });
  assert.equal(validProposal({ ...proposal, changes: [] }, 2), true);
});

test('建议重号、越页、题框或涂卡框越界时禁止误用', () => {
  assert.equal(validProposal({ ...proposal, changes: [...changes, changes[0]] }, 2), false);
  for (const patch of [{ page: 3 }, { write_box: [] }, { number_bbox: [-.2,0,.2,.3] },
    { omr_boxes: [[0,0,1,1.2]] }, { write_box: [0,.5,1,.4] }]) {
    assert.equal(validProposal({ ...proposal, changes: [{ ...changes[0], ...patch }] }, 2), false);
  }
});

test('快捷改号只保存教师输入，按筛选顺序跳过已确认题，不夹带答案或题框编辑', () => {
  const q = { id:'one', label:'1', card_number_pending:true, group:'二·任务一' };
  const confirmed = { ...q, id:'two', confirmed:true };
  const rest = { ...q, id:'rest', card_number_pending:false };
  const last = { ...q, id:'last', group:'二·任务二' };
  const list = [q,confirmed,rest,last];
  assert.deepEqual(quickNumber(list,q,q), { changed:false, next:'last' });
  assert.deepEqual(quickNumber(list,q,{ ...q,label:'7' }), { changed:true, next:'last' });
  assert.deepEqual(quickNumber([q],q,{ ...q,group:'三' }), { changed:true, next:undefined });
  for (const patch of [{ label:' ' }, { answer:'A' }, { write_box:[0,0,1,1] }]) {
    assert.equal(quickNumber(list,q,{ ...q,...patch }), null);
  }
  assert.equal(quickNumber(list,confirmed,{ ...confirmed,label:'7' }), null);
  assert.equal(quickNumber(list,last,last), null);
  assert.equal(q.label, '1');
});
