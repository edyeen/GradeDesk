import type { DetectedDevice, SystemInfo } from './types';

export const webScanProfile = '汉王 HW-3125（WebScan 试用）';
const legacyProfile = '汉王 HW-3125（WebScan 驱动调图）';

// 旧名称只用于读取已有配置。普通的 twain: / wia: 设备仍由原通道处理。
export function windowsProfile(profile: string) {
  return profile === legacyProfile ? webScanProfile : profile;
}

export function windowsScanners(scanners: DetectedDevice[]) {
  let listed = false;
  return scanners.flatMap(scanner => {
    if (windowsProfile(scanner.name) !== webScanProfile) return [scanner];
    if (listed) return [];
    listed = true;
    return [{ name: webScanProfile, note: '输稿器 · 免调图' }];
  });
}

export function usesWebScan(platform: string, devices: Record<string, string>) {
  const profile = devices?.scanner_profile || webScanProfile;
  return platform === 'windows' && windowsProfile(profile) === webScanProfile;
}

export function scanHint(platform: string, devices: Record<string, string>,
  paper: [number, number], papers: SystemInfo['papers']) {
  if (!usesWebScan(platform, devices)) return '';
  const [w, h] = paper;
  const preset = Object.entries(papers).find(([, dims]) => dims[0] === w && dims[1] === h);
  const label = preset?.[0] ?? (w > 0 && h > 0 ? `自定义 · ${w} × ${h} mm` : '请核对纸型');
  return `当前纸型：${label}。免调图扫描，不会打开汉王调图窗口。纸边可靠时按所选纸型校正，请核对尺寸后试批、试印。`;
}
