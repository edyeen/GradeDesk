import assert from 'node:assert/strict';
import test from 'node:test';
import { readReportPage, confirmationId } from '../src/reportPreview.ts';

const detail = { preview_id: 'first', pages: 2, preview_page: 1, preview_image: 'png', background: 'consensus' };

test('讲评卷必须有可显示的预览及有效页码，旧版仅返回编号时拒绝确认', () => {
  for (const changes of [{ preview_image: '' }, { preview_id: undefined }, { preview_page: 0 },
    { preview_page: 3 }, { pages: 1.5 }, { pages: undefined }]) {
    assert.throws(() => readReportPage({ ...detail, ...changes }), /重新预览/);
  }
});

test('确认只对应已加载并勾选的当页，下一页另行确认', () => {
  const first = readReportPage(detail);
  assert.equal(confirmationId(first, false, true), undefined);
  assert.equal(confirmationId(first, true, false), undefined);
  assert.equal(confirmationId(first, true, true), 'confirmed:first');
  const next = readReportPage({ ...detail, preview_id: 'second', preview_page: 2, background: 'file' });
  assert.equal(next.fromFile, true);
  assert.equal(confirmationId(next, true, false), undefined);
  assert.equal(confirmationId(next, true, true), 'confirmed:second');
});
