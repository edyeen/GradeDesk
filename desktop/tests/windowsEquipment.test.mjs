import assert from 'node:assert/strict';
import test from 'node:test';
import { windowsScannerEdit } from '../src/windowsEquipment.ts';
import { webScanProfile, twainProfile } from '../src/hanvon.ts';

const consolePath = 'D:\\扫描工具\\NAPS2.Console.exe';
const saved = { scanner_exe: consolePath, scanner_profile: '作业单面', scan_dpi: '300' };

test('只用文件或仅改其他设置时不提交扫描配置，旧的错误路径也保留', () => {
  for (const devices of [{}, saved, { ...saved, scanner_exe: 'C:\\旧目录\\NAPS2.exe' }]) {
    const edit = windowsScannerEdit(devices, devices.scanner_exe ?? '', devices.scanner_profile ?? '', 'driver');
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
    const edit = windowsScannerEdit(saved, path, 'wia:示例', 'driver');
    assert.equal(edit.changed, true);
    assert.match(edit.exeError, reason);
    assert.match(edit.exeError, /NAPS2\.Console\.exe/);
    assert.deepEqual(edit.updates, {});
  }
  assert.deepEqual(saved, before);
});

test('配置名不接收目录、程序或缺少设备名称的通道', () => {
  for (const name of ['D:\\扫描', '"C:/Program Files/NAPS2"', '\\\\设备\\目录', 'NAPS2.exe', 'wia:', 'twain:  ']) {
    const edit = windowsScannerEdit(saved, consolePath, name, 'driver');
    assert.ok(edit.profileError, name);
    assert.deepEqual(edit.updates, {});
  }
  assert.ok(windowsScannerEdit({}, consolePath, '', 'driver').profileError);
  assert.ok(windowsScannerEdit(saved, '', '作业单面', 'driver').exeError);
});

test('保留默认安装、带空格及引号的路径、设备名和已有配置名', () => {
  for (const profile of ['wia:示例设备', 'twain:示例 1/2', '作业双面']) {
    const first = windowsScannerEdit({}, '', profile, 'driver');
    assert.deepEqual(first.updates, { scanner_profile: profile });
    const path = 'C:/Program Files/NAPS2/naps2.console.EXE';
    const edited = windowsScannerEdit(saved, '"' + path + '"', profile, 'driver');
    assert.deepEqual(edited.updates, { scanner_exe: path, scanner_profile: profile });
  }
});

test('汉王 WebScan 和驱动调图无需 NAPS2，画质切换可以独立保存', () => {
  assert.deepEqual(windowsScannerEdit({}, '', twainProfile, 'driver').updates, { scanner_profile: twainProfile });
  const old = { scanner_profile: webScanProfile, hanvon_quality: 'driver', scanner_exe: 'E:\\原程序.exe' };
  const edit = windowsScannerEdit(old, old.scanner_exe, webScanProfile, 'software');
  assert.deepEqual(edit.updates, { scanner_profile: webScanProfile, hanvon_quality: 'software' });
});
