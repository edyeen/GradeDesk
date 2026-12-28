import assert from 'node:assert/strict';
import test from 'node:test';
import { scanHint, usesWebScan, webScanProfile, windowsProfile, windowsScanners } from '../src/hanvon.ts';

const legacy = '汉王 HW-3125（WebScan 驱动调图）';
const papers = { 'A4 · 210 × 297 mm': [210, 297], '16K · 195 × 270 mm': [195, 270] };

test('汉王 WebScan 旧配置和显式选择的通道均免调图，提示按实际选择的纸型更新', () => {
  for (const scanner_profile of [webScanProfile, legacy]) {
    for (const hanvon_quality of ['driver', 'software', undefined]) {
      const devices = { scanner_profile, hanvon_quality };
      assert.ok(usesWebScan('windows', devices));
      const hint = scanHint('windows', devices, [195, 270], papers);
      assert.match(hint, /16K · 195 × 270 mm.*免调图.*不会打开汉王调图窗口.*纸边可靠.*试批.*试印/);
      assert.doesNotMatch(hint, /A4|TWAIN|亮度|拔线/);
      assert.match(scanHint('windows', devices, [210, 297], papers), /A4 · 210 × 297 mm/);
      assert.match(scanHint('windows', devices, [187.5, 267], papers), /自定义 · 187.5 × 267 mm/);
    }
  }
});

test('非 WebScan 设备和非 Windows 平台不显示汉王提示', () => {
  for (const scanner_profile of ['', 'wia:Other', 'twain:HW-3100 系列-TWAIN', '汉王 HW-3125（直连）', '扫描作业']) {
    assert.equal(scanHint('windows', { scanner_profile }, [195, 270], papers), '');
  }
  assert.equal(scanHint('macos', {}, [195, 270], papers), '');
});

test('折叠旧通道及旧推荐，保留其他设备和真实 TWAIN 项', () => {
  const other = { name: 'twain:HW-3100 系列-TWAIN', note: '进纸能力请核对驱动' };
  assert.equal(windowsProfile(legacy), webScanProfile);
  assert.deepEqual(windowsScanners([
    { name: legacy, note: '推荐调图' }, other, { name: webScanProfile, note: '可选汉王驱动或纸羽增强' },
  ]), [{ name: webScanProfile, note: '输稿器 · 免调图' }, other]);
});
