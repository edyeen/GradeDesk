export const webScanProfile = '汉王 HW-3125（WebScan 试用）';
export const twainProfile = '汉王 HW-3125（WebScan 驱动调图）';
export const driverReference = '参考值为亮度 +15、对比度 +35、Gamma 1.20。';

export function scanHint(platform: string, devices: Record<string, string>, duplex: boolean) {
  const profile = devices?.scanner_profile || webScanProfile;
  const driver = profile === twainProfile ||
    (profile === webScanProfile && devices?.hanvon_quality !== 'software');
  if (platform !== 'windows' || !driver) return '';
  const side = duplex ? '双面' : '单面正面';
  return '请在汉王 TWAIN 窗口选择' + side + '、彩色、300 DPI 和实际纸型，关闭跳过空白页。' + driverReference;
}
