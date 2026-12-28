import { usesWebScan } from './hanvon.ts';
import type { BatchesState, SystemInfo, TaskSnapshot, WorkspaceState } from './types';

export type ScanGradeResult = {
  batch_id: string;
  count: number;
  completed: number;
  failed: number;
  remaining: number;
  summary_message: string;
};

export function scanGradeBlocker(info: SystemInfo, state: WorkspaceState, data: BatchesState | null) {
  if (!data) return '正在读取批次…';
  if (!usesWebScan(info.platform, state.devices) || !info.scan_capabilities?.feeder)
    return '边扫边批仅支持 Windows 汉王 WebScan 输稿器，其他设备请先扫描导入。';
  if (data.blank_count !== 1 || data.pending.duplex)
    return '边扫边批需要单面模板，双面或多页请先扫描导入。';
  if (data.pending.active || data.pending.front_count || data.pending.back_count || data.pending.rows.length)
    return '请先完成配对并导入，或清空草稿后再边扫边批。';
  if (!data.questions_ready || !data.layout_approved) return '请先到第 2 步核对并确认答案和题框。';
  if (!state.model_configured) return '请先在第 3 步顶部配置批改模型。';
  return '';
}

export function scanGradeOutcome(done: TaskSnapshot<ScanGradeResult>) {
  if (done.status === 'cancelled' || done.status === 'error') {
    const message = done.status === 'cancelled' ? '已停止边扫边批' : '边扫边批中断';
    const detail = done.error || done.message;
    return { batchId: '', message, warning: [message + '，本次未提交成绩。如已收到扫描页，请检查恢复文件。', detail].filter(Boolean).join('\n') };
  }
  const result = done.result;
  if (done.status !== 'done' || !result?.batch_id)
    return { batchId: '', message: '', warning: '未收到新批次编号，请先核对批次列表，勿重复进纸。' };
  const { batch_id, count, completed, failed, remaining, summary_message } = result;
  const warning = failed || completed < count
    ? `共 ${count} 份，已处理 ${completed} 份，失败 ${failed} 份。请检查未完成的作业，再继续批改。` : '';
  return {
    batchId: batch_id,
    message: summary_message || `已新建批次，共 ${count} 份，待复核 ${remaining} 题。`,
    warning,
  };
}
