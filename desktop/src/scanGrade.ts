import { usesWebScan } from './hanvon.ts';
import type { BatchesState, SystemInfo, TaskSnapshot, WorkspaceState } from './types';

export type ScanGradeResult = {
  batch_id: string;
  count: number;
  completed: number;
  fully_completed?: number;
  failed: number;
  remaining: number;
  summary_message: string;
};

export function scanGradeDevice(info: SystemInfo, state: WorkspaceState) {
  if (info.platform !== 'windows' || !info.scan_capabilities?.feeder) return '';
  if (usesWebScan(info.platform, state.devices)) return '汉王 WebScan · 免调图';
  if (info.scan_capabilities.scan_grade !== true) return '';
  const profile = state.devices?.scanner_profile ?? '';
  const exe = state.devices?.scanner_exe ?? '';
  return /^(wia|twain):\s*\S/.test(profile) && /[\\/]naps2\.console\.exe$/i.test(exe)
    ? 'NAPS2 · ' + profile : '';
}

export function scanGradeHint(device: string) {
  return device.startsWith('NAPS2')
    ? 'NAPS2 逐页导出时，收到首面就开始批改。若驱动整叠导出，扫描结束后才会开始批改。'
    : '首面图像完整可读后即开始批改。若驱动只在扫完后提供图像，需等扫描结束。';
}

export function scanGradeBlocker(info: SystemInfo, state: WorkspaceState, data: BatchesState | null) {
  if (!data) return '正在读取批次…';
  if (!scanGradeDevice(info, state))
    return '边扫边批需要 Windows 汉王 WebScan 或 NAPS2 WIA/TWAIN 单面输稿器。其他设备请先扫描导入。';
  if (data.blank_count !== 1 || data.pending.duplex)
    return '边扫边批需要单面模板，双面或多页请先扫描导入。';
  if (data.pending.active || data.pending.front_count || data.pending.back_count || data.pending.rows.length)
    return '请先完成配对并导入，或清空草稿后再边扫边批。';
  if (!data.questions_ready || !data.layout_approved) return '请先到第 2 步核对并确认答案和题框。';
  if (!data.local_omr && !state.model_configured) return '请先在第 3 步顶部配置批改模型。';
  return '';
}

export function scanGradeOutcome(done: TaskSnapshot<ScanGradeResult>) {
  if (done.status === 'cancelled' || done.status === 'error') {
    const message = done.status === 'cancelled' ? '已停止边扫边批' : '边扫边批中断';
    const detail = done.error || done.message;
    return { batchId: '', message, warning: [message + '，本次未提交成绩。已发出的请求可能计费，请先核对恢复文件，勿重复进纸。', detail].filter(Boolean).join('\n') };
  }
  const result = done.result;
  if (done.status !== 'done' || !result?.batch_id)
    return { batchId: '', message: '', warning: '未收到新批次编号，请先核对批次列表，勿重复进纸。' };
  const { batch_id, count, completed, failed, remaining, summary_message } = result;
  const finished = result.fully_completed ?? completed;
  const warning = failed || finished < count
    ? `共 ${count} 份，已批完 ${finished} 份。请先检查其余 ${count - finished} 份未完成的作业，再继续批改。` : '';
  return {
    batchId: batch_id,
    message: summary_message || `已新建批次，共 ${count} 份，待复核 ${remaining} 题。`,
    warning,
  };
}
