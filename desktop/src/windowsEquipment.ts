import { twainProfile, webScanProfile } from './hanvon.ts';

type Devices = Record<string, string>;

function unquote(text: string) {
  return text.trim().replace(/^"([^"]+)"$/, '$1');
}

function consoleIssue(path: string) {
  const exe = unquote(path);
  if (!exe) return '';
  const name = exe.split(/[\\/]/).pop()?.toLowerCase();
  if (name === 'naps2.exe') {
    return '选到了 NAPS2.exe 主界面。请在同一安装目录中改选 NAPS2.Console.exe。';
  }
  if (name !== 'naps2.console.exe') {
    return '请选 NAPS2.Console.exe。扫描仪厂商的程序、驱动安装包和文件夹都不能填在这里。';
  }
  if (!/^(?:[a-z]:[\\/]|[\\/]{2})/i.test(exe)) {
    return '请用「选择程序」指定 NAPS2.Console.exe 的完整路径。';
  }
  return '';
}

function profileIssue(name: string) {
  const value = unquote(name);
  if (/^(?:wia|twain):\s*$/i.test(value)) return '设备名不完整，请从检测结果里选择扫描仪。';
  const target = value.replace(/^(?:wia|twain):\s*/i, '');
  if (/^(?:[a-z]:|[\\/]|\.{1,2}[\\/]|%[^%]+%[\\/])|\\|\.exe$/i.test(target)) {
    return '这里要填设备名或 NAPS2 中已保存的配置名，例如「作业单面」。请移除目录或程序路径，也可以从检测结果里选择扫描仪。';
  }
  return '';
}

// Windows saves the profile and console as a pair. Omitting both preserves the
// saved connection when only paper, marks or printer settings are being edited.
export function windowsScannerEdit(saved: Devices, path: string, name: string, quality: string) {
  const exe = unquote(path);
  const profile = name.trim();
  const previousExe = saved.scanner_exe ?? '';
  const direct = profile === webScanProfile || profile === twainProfile;
  const changed = path.trim() !== previousExe || profile !== (saved.scanner_profile ?? '') ||
    (profile === webScanProfile && quality !== (saved.hanvon_quality === 'software' ? 'software' : 'driver'));
  let exeError = direct && exe === previousExe ? '' : consoleIssue(exe);
  let profileError = profileIssue(profile);
  if (!direct && !exe && previousExe && profile) {
    exeError = '留空会沿用原程序。请重新选择 NAPS2.Console.exe，或恢复原扫描设置。';
  }
  if (!profile && changed && !exeError) {
    profileError = '请选择扫描仪，或在 NAPS2 中建立配置并填写配置名。只改其他设置时可恢复原扫描设置。';
  }
  const updates: Devices = {};
  if (changed && !exeError && !profileError) {
    updates.scanner_profile = profile;
    if (exe && (!direct || exe !== previousExe)) updates.scanner_exe = exe;
    if (profile === webScanProfile) updates.hanvon_quality = quality;
  }
  return { changed, exeError, profileError, updates };
}
