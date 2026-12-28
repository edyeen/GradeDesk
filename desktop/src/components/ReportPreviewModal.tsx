import { useState } from 'react';
import { confirmationId, type ReportPage } from '../reportPreview';
import { Modal } from './Modal';

interface Props {
  page: ReportPage;
  busy: boolean;
  printerReady: boolean;
  attendance: boolean;
  onClose: () => void;
  onChooseBlank: () => void;
  onConfirm: (action: 'preview' | 'export' | 'print', confirmedId: string) => void;
}

export function ReportPreviewModal({ page, busy, printerReady, attendance, onClose, onChooseBlank, onConfirm }: Props) {
  const [status, setStatus] = useState<'loading' | 'ready' | 'failed'>('loading');
  const [confirmed, setConfirmed] = useState(false);
  const [zoom, setZoom] = useState(false);
  const id = confirmationId(page, status === 'ready', confirmed);
  const primary = 'rounded-lg bg-teal-700 px-3 py-2 font-medium text-white disabled:opacity-40';
  const secondary = 'rounded-lg border border-slate-300 bg-white px-3 py-2 disabled:opacity-40';

  return (
    <Modal open title={'核对讲评卷 · 第 ' + page.number + ' / ' + page.total + ' 页'} widthClass="max-w-5xl"
      subtitle={page.fromFile ? '已套用所选空白稿，请核对内容和位置。' :
        '合成页已遮盖卷头区域，仍可能留下相似笔迹或遮住题目。发现问题请另选同版空白稿。'}
      onClose={() => { if (!busy) onClose(); }}
      footer={<div className="w-full space-y-2 text-xs text-slate-800">
        {page.choiceNotice && <p className="font-medium text-amber-800">{page.choiceNotice}</p>}
        {attendance && <p className="font-medium text-amber-800">已勾选印未交名单，可能含姓名。公开讲评前请返回取消该选项。</p>}
        <label className="flex items-center gap-2 font-medium">
          <input type="checkbox" className="accent-teal-600" disabled={busy || status !== 'ready'}
            checked={confirmed} onChange={e => setConfirmed(e.target.checked)} />
          我已核对本页，底图无姓名、学号和残留笔迹，题目完整，位置正确。
        </label>
        <div className="flex flex-wrap items-center justify-end gap-2">
          <button type="button" disabled={busy} className="mr-auto font-medium text-teal-800 underline"
            onClick={onChooseBlank}>另选空白稿</button>
          <button type="button" disabled={busy} className={secondary} onClick={onClose}>返回</button>
          {page.number < page.total ?
            <button type="button" disabled={busy || !id} className={primary}
              onClick={() => id && onConfirm('preview', id)}>确认本页，查看下一页</button> :
            <>
              <button type="button" disabled={busy || !id || !printerReady} className={secondary}
                onClick={() => id && onConfirm('print', id)}>确认并打印</button>
              <button type="button" disabled={busy || !id} className={primary}
                onClick={() => id && onConfirm('export', id)}>确认并导出 PDF</button>
            </>}
        </div>
      </div>}>
      {status === 'failed' ? <p role="alert" className="text-sm text-red-700">页面未能显示，请返回重新预览。</p> :
        <>
          <button type="button" className="mb-2 text-xs font-medium text-teal-800" onClick={() => setZoom(!zoom)}>
            {zoom ? '查看整页' : '放大检查卷头和作答区'}
          </button>
          <img alt={'待核对的讲评卷第 ' + page.number + ' 页'} src={'data:image/png;base64,' + page.image}
            className={zoom ? 'w-[200%] max-w-none' : 'mx-auto max-h-[max(10rem,calc(86vh-18rem))] w-auto shadow-md'}
            onLoad={() => setStatus('ready')} onError={() => setStatus('failed')} />
        </>}
    </Modal>
  );
}
