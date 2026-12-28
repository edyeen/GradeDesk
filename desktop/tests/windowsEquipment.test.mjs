import assert from 'node:assert/strict';
import test from 'node:test';
import { windowsScannerEdit } from '../src/windowsEquipment.ts';
import { webScanProfile } from '../src/hanvon.ts';

const consolePath = 'D:\\扫描工具\\NAPS2.Console.exe';
const saved = { scanner_exe: consolePath, scanner_profile: '作业单面', scan_dpi: '300' };

test('只用文件或仅改其他设置时不提交扫描配置，旧的错误路径也保留', () => {
  for (const devices of [{}, saved, { ...saved, scanner_exe: 'C:\\旧目录\\NAPS2.exe' }]) {
    const edit = windowsScannerEdit(devices, devices.scanner_exe ?? '', devices.scanner_profile ?? '');
    assert.equal(edit.changed, false);
    assert.deepEqual(edit.updates, {});
  }
});

test('主界面、厂商程序和目录给出具体提示，不覆盖已保存的扫描配置', () => {
  const before = { ...saved };
  for (const [path, reason] of [
    ['D:\\NAPS2\\NAPS2.EXE', /主界面/],
    ['D:/程序/Scanner.exe', /厂商/],
    ['C:\\Program Files\\NAPS2\\', /文件夹/],
    ['NAPS2.Console.exe', /完整路径/],
  ]) {
    const edit = windowsScannerEdit(saved, path, 'wia:示例');
    assert.equal(edit.changed, true);
    assert.match(edit.exeError, reason);
    assert.match(edit.exeError, /NAPS2\.Console\.exe/);
    assert.deepEqual(edit.updates, {});
  }
  assert.deepEqual(saved, before);
});

test('配置名不接收目录、程序或缺少设备名称的通道', () => {
  for (const name of ['D:\\扫描', '"C:/Program Files/NAPS2"', '\\\\设备\\目录', 'NAPS2.exe', 'wia:', 'twain:  ']) {
    const edit = windowsScannerEdit(saved, consolePath, name);
    assert.ok(edit.profileError, name);
    assert.deepEqual(edit.updates, {});
  }
  assert.ok(windowsScannerEdit({}, consolePath, '').profileError);
  assert.ok(windowsScannerEdit(saved, '', '作业单面').exeError);
});

test('保留默认安装、带空格及引号的路径、设备名和已有配置名', () => {
  for (const profile of ['wia:示例设备', 'twain:示例 1/2', '作业双面']) {
    const first = windowsScannerEdit({}, '', profile);
    assert.deepEqual(first.updates, { scanner_profile: profile });
    const path = 'C:/Program Files/NAPS2/naps2.console.EXE';
    const edited = windowsScannerEdit(saved, '"' + path + '"', profile);
    assert.deepEqual(edited.updates, { scanner_exe: path, scanner_profile: profile });
  }
});

test('旧汉王配置无需改动，主动选择 WebScan 只保存免调图通道', () => {
  const legacy = '汉王 HW-3125（WebScan 驱动调图）';
  for (const profile of [legacy, webScanProfile]) {
    const old = { scanner_profile: profile, hanvon_quality: 'driver', scanner_exe: 'E:\\原程序.exe' };
    const edit = windowsScannerEdit(old, old.scanner_exe, webScanProfile);
    assert.equal(edit.changed, false);
    assert.deepEqual(edit.updates, {});
    assert.equal(edit.exeError, '');
    assert.deepEqual(windowsScannerEdit({}, '', profile).updates,
      { scanner_profile: webScanProfile, hanvon_quality: 'software' });
  }
});
