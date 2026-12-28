import { useEffect, useState, type Dispatch, type SetStateAction } from 'react';
import { api } from '../api';
import type { MarkOptions, MarkPreviewGeometry } from '../types';

export function MarkStyleEditor({ marks, setMarks, checkStyles }: {
  marks: MarkOptions;
  setMarks: Dispatch<SetStateAction<MarkOptions>>;
  checkStyles: string[];
}) {
  const [markPreview, setMarkPreview] = useState<MarkPreviewGeometry | null>(null);
  const [error, setError] = useState('');
  useEffect(() => {
    let active = true;
    setError('');
    setMarkPreview(null);
    api.markPreview(marks).then(res => { if (active) setMarkPreview(res.geometry); })
      .catch(e => { if (active) setError(e.message); });
    return () => { active = false; };
  }, [marks]);

  return (
    <div className="space-y-4">
      <div className="grid gap-3 sm:grid-cols-2">
        <div>
          <label className="mb-1.5 block text-sm font-medium text-slate-700">正确标记样式</label>
          <div className="flex flex-wrap gap-2">
            {[
              [false, '留痕'],
              [true, '不留痕'],
            ].map(([val, label]) => (
              <label
                key={String(val)}
                className={`flex cursor-pointer items-center gap-2 rounded-lg border px-2 py-1.5 text-sm ${
                  marks.hide_correct === val
                    ? 'border-teal-400 bg-teal-50/70 text-teal-900'
                    : 'border-slate-200 bg-white text-slate-700'
                }`}
              >
                <input
                  type="radio"
                  name="correct-trace"
                  checked={marks.hide_correct === val}
                  onChange={() => setMarks((m) => ({ ...m, hide_correct: val as boolean }))}
                  className="accent-[#0D9488]"
                />
                {label}
              </label>
            ))}
          </div>
        </div>

        <div>
          <label className="mb-1.5 block text-sm font-medium text-slate-700">错误标记样式</label>
          <div className="flex flex-wrap gap-2">
            {[
              ['circle', '红圈（○）'],
              ['cross', '红叉（×）'],
            ].map(([val, label]) => (
              <label
                key={val}
                className={`flex cursor-pointer items-center gap-2 rounded-lg border px-2 py-1.5 text-sm ${
                  marks.wrong === val
                    ? 'border-teal-400 bg-teal-50/70 text-teal-900'
                    : 'border-slate-200 bg-white text-slate-700'
                }`}
              >
                <input
                  type="radio"
                  name="wrong-style"
                  checked={marks.wrong === val}
                  onChange={() => setMarks((m) => ({ ...m, wrong: val as 'circle' | 'cross' }))}
                  className="accent-[#0D9488]"
                />
                {label}
              </label>
            ))}
          </div>
        </div>
      </div>

      <div>
        <label className="mb-1.5 block text-sm font-medium text-slate-700">正确与半对勾形</label>
        <select
          value={marks.tick ?? ''}
          onChange={(e) =>
            setMarks((m) => {
              const next = { ...m };
              if (e.target.value) next.tick = e.target.value;
              else delete next.tick;
              return next;
            })
          }
          className="w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm outline-none focus:border-teal-500"
        >
          <option value="">沿用原勾形</option>
          {checkStyles.map((style) => (
            <option key={style} value={style}>
              {style}
            </option>
          ))}
        </select>
      </div>
      <div className="grid grid-cols-2 gap-3">
        <label className="block text-sm text-slate-700">
          批注位置
          <select className="block w-full rounded-lg border p-2" value={marks.placement ?? ''} onChange={e=>setMarks({...marks,placement:e.target.value})}>
            <option value="">原批注位置</option>
            <option value="write_br">书写区右下角</option><option value="write_center">书写区中心</option>
            <option value="question_br">题框右下角</option><option value="question_center">题框中心</option>
          </select>
        </label>
        <label className="block text-sm text-slate-700">
          基准大小
          <select className="block w-full rounded-lg border p-2" value={marks.sizing ?? ''} onChange={e=>setMarks({...marks,sizing:e.target.value})}>
            <option value="">原批注大小</option><option value="fixed">固定 6 × 4.5 mm</option>
            <option value="write">匹配书写区</option><option value="question">匹配题框</option>
          </select>
        </label>
        <p className="col-span-2 text-xs text-teal-800">保存后同步到本次已批作业和以后打开的作业，保留手动定位。已导出的 PDF 需重新导出。</p>
        <label className="block text-sm text-slate-700">
          勾和半对大小（%）
          <select
            value={marks.check_pct ?? 100}
            onChange={(e) => setMarks((m) => ({ ...m, check_pct: Number(e.target.value) }))}
            className="mt-1 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm outline-none focus:border-teal-500"
          >
            {Array.from({ length: 56 }, (_, i) => 25 + i * 5).map((v) => (
              <option key={v} value={v}>{v}</option>
            ))}
          </select>
        </label>
        <label className="block text-sm text-slate-700">
          错题符号大小（%）
          <select
            value={marks.wrong_pct ?? 100}
            onChange={(e) => setMarks((m) => ({ ...m, wrong_pct: Number(e.target.value) }))}
            className="mt-1 w-full rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm outline-none focus:border-teal-500"
          >
            {Array.from({ length: 56 }, (_, i) => 25 + i * 5).map((v) => (
              <option key={v} value={v}>{v}</option>
            ))}
          </select>
        </label>
      </div>
      <p className="text-xs text-slate-500">示意图 · 实际落点以保存后的原卷批注为准。</p>
      {error && <p role="alert" className="text-xs text-red-700">{error}</p>}
      {markPreview && (
        <svg viewBox="0 0 360 90" className="w-full rounded-xl border border-slate-200 bg-white">
          {(['correct', 'partial', 'incorrect'] as const).map((key) => {
            const item = markPreview[key];
            return (
              <g key={key}>
                {item.outline && (
                  <rect
                    x={item.outline[0]} y={item.outline[1]}
                    width={item.outline[2] - item.outline[0]} height={item.outline[3] - item.outline[1]}
                    fill="none" stroke="#cbd5e1" strokeDasharray="3,2"
                  />
                )}
                {item.hide ? (
                  <text x={item.center} y={30} textAnchor="middle" fontSize="12" fill="#334155">不留痕</text>
                ) : item.strokes.map((stroke, i) => {
                  if (stroke[0] === 'ellipse') {
                    return <ellipse key={i} cx={stroke[1]} cy={stroke[2]} rx={stroke[3]} ry={stroke[4]}
                      fill="none" stroke="#dc2626" strokeWidth="2" />;
                  }
                  if (stroke[0] === 'line') {
                    return <line key={i} x1={stroke[1]} y1={stroke[2]} x2={stroke[3]} y2={stroke[4]}
                      stroke="#dc2626" strokeWidth="2" strokeLinecap="round" />;
                  }
                  return <polyline key={i} points={stroke[1].map(([x, y]) => `${x},${y}`).join(' ')}
                    fill="none" stroke="#dc2626" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />;
                })}
                <text x={item.center} y={74} textAnchor="middle" fontSize="12" fill="#334155">
                  {{ correct: '正确', partial: '半对', incorrect: '错误' }[key]}
                </text>
              </g>
            );
          })}
        </svg>
      )}
      <p className="text-xs text-slate-500">若正确题不留痕，套印时请关闭打印机的「跳过空白页」。</p>
    </div>
  );
}
