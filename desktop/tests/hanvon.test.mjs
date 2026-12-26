import test from 'node:test';
import assert from 'node:assert/strict';
import { scanHint, webScanProfile, twainProfile } from '../src/hanvon.ts';

test('汉王驱动按本批扫描面提示，纸羽增强和其他设备不弹提示', () => {
  const devices = { scanner_profile: webScanProfile };
  assert.match(scanHint('windows', devices, true), /双面.*300 DPI/);
  assert.match(scanHint('windows', devices, false), /单面正面/);
  assert.match(scanHint('windows', {}, false), /TWAIN/);
  assert.equal(scanHint('windows', { ...devices, hanvon_quality: 'software' }, true), '');
  assert.equal(scanHint('windows', { scanner_profile: 'wia:other' }, false), '');
  assert.equal(scanHint('macos', {}, false), '');
  assert.match(scanHint('windows', { scanner_profile: twainProfile, hanvon_quality: 'software' }, false), /TWAIN/);
});
