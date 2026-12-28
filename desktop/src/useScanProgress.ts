import { useEffect, useState } from 'react';
import { api } from './api';

/** 每次采集使用独立编号。迟到的查询、停止请求不能影响下一叠。 */
export function useScanProgress() {
  const [id, setId] = useState<string>();
  const [message, setMessage] = useState('');
  const [stopping, setStopping] = useState(false);
  const [finished, setFinished] = useState(false);

  function setScanning(start: boolean) {
    const next = start ? crypto.getRandomValues(new Uint32Array(4)).join('-') : undefined;
    setId(next);
    setMessage('');
    setStopping(false);
    setFinished(false);
    return next;
  }

  useEffect(() => {
    if (!id) return;
    let closed = false;
    let timer: ReturnType<typeof setTimeout>;
    let sent = false;
    let seen = false;
    async function poll(scanId: string) {
      try {
        // 点击可能早于后端建立采集事件，只对同一编号重试。
        if (stopping && !sent) sent = (await api.stopScan(scanId)).active;
        if (closed) return;
        const status = await api.scanStatus(scanId);
        if (closed) return;
        if (status.active) {
          seen = true;
          setMessage(status.message);
        } else if (seen || sent) {
          setFinished(true);
          return;
        }
      } catch {
        if (closed) return;
        setMessage('暂未收到扫描状态。请等滚轮停止，不要重复进纸。');
      }
      timer = setTimeout(() => void poll(scanId), stopping ? 300 : 700);
    }
    void poll(id);
    return () => { closed = true; clearTimeout(timer); };
  }, [id, stopping]);

  return {
    scanning: !!id, setScanning, stopping: stopping || finished, stopScan: () => setStopping(true),
    scanMessage: finished ? '正在处理本次扫描结果…'
      : stopping ? '已请求停止，请等滚轮停止。若驱动无响应，请勿重复进纸。' : message,
  };
}
