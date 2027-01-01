import { useLayoutEffect, useRef, useState } from 'react';
import { Download } from 'lucide-react';
import { api, pickSaveFile } from '../api';
import type { ClassLearningSummary, Classroom, CorrectionPaper } from '../types';
import { Modal } from './Modal';
import { PersonalLearning } from './PersonalLearning';

interface LearningModalProps {
  open: boolean;
  classes: Classroom[];
  onClose: () => void;
  onNotify: (msg: string) => void;
}

export function LearningModal({ open, classes, onClose, onNotify }: LearningModalProps) {
  const [classId, setClassId] = useState('');
  const [studentId, setStudentId] = useState('');
  const [summary, setSummary] = useState<ClassLearningSummary | null>(null);
  const [filter, setFilter] = useState<'all' | 'incorrect' | 'partial'>('all');
  const [loading, setLoading] = useState(false);
  const [selected, setSelected] = useState<string[]>([]);
  const [paper, setPaper] = useState<CorrectionPaper>('A4');
  const [exporting, setExporting] = useState(false);
  const exportId = useRef(0);
  const [error, setError] = useState<string | null>(null);

  const currentClass = classes.find(c => c.id === classId);
  const student = currentClass?.students.find(s => s.id === studentId);
  useLayoutEffect(() => {
    if (open && !currentClass) setClassId(classes[0]?.id ?? '');
    if (!open || !student) setStudentId('');
  }, [open, currentClass, classes, student]);

  useLayoutEffect(() => {
    // 切换范围时先清空旧行及勾选，关闭窗口也要使未返回的文件选择失效。
    setSummary(null);
    setError(null);
    setFilter('all');
    setSelected([]);
    setExporting(false);
    if (!open || !classId) {
      setLoading(false);
      return;
    }
    let active = true;
    setLoading(true);
    api
      .getClassLearning(classId, studentId || undefined)
      .then(value => { if (active) setSummary(value); })
      .catch((e) => { if (active) setError((e as Error).message); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; exportId.current++; };
  }, [open, classId, studentId]);

  const rows = summary?.wrong_items.filter(item => filter === 'all' || item.verdict === filter) ?? [];
  const eligible = student ? [...new Set(rows.flatMap(row =>
    row.correction_key?.trim() ? [row.correction_key] : []))] : [];
  const keys = eligible.filter(key => selected.includes(key));
  const canExport = !!currentClass && !!summary?.total_records && !loading && !exporting;

  async function handleExport(kind: 'csv' | 'corrections') {
    if (!canExport || (kind === 'corrections' && (!student || !keys.length))) return;
    const id = ++exportId.current;
    setExporting(true);
    setError(null);
    try {
      const path = kind === 'corrections'
        ? await pickSaveFile('导出个人订正单', '个人订正单.pdf', ['pdf'])
        : await pickSaveFile('导出纵向错因统计 CSV', '纵向错因统计.csv', ['csv']);
      if (!path || id !== exportId.current) return;
      if (kind === 'corrections') {
        const res = await api.exportCorrections(classId, studentId, keys, paper, path);
        if (id === exportId.current) onNotify(`已导出订正单（${res.count} 题，${res.pages} 页）`);
      } else {
        const scope = student ? `${currentClass.name} · ${student.name}` : currentClass.name;
        const res = await api.exportLearningCsv(classId, path, studentId || undefined, scope);
        if (id === exportId.current) onNotify(`已导出学情 CSV：${res.path}`);
      }
    } catch (e) {
      if (id === exportId.current) setError((e as Error).message);
    } finally {
      if (id === exportId.current) setExporting(false);
    }
  }

  return (
    <Modal
      open={open}
      title="班级讲评与个人学情"
      subtitle="统计来自本机归档。改判、重批或修改标注后，请回第 5 步重新归档。"
      widthClass="max-w-5xl"
      onClose={onClose}
      footer={
        <>
          <button
            type="button"
            disabled={!canExport}
            onClick={() => void handleExport('csv')}
            className="mr-auto inline-flex items-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-40"
          >
            <Download className="h-3.5 w-3.5 text-teal-600" />
            导出纵向错因 CSV
          </button>
          {student && (
            <>
              <select aria-label="订正单纸型" value={paper} disabled={!canExport}
                onChange={e => setPaper(e.target.value as CorrectionPaper)}
                className="rounded-lg border border-slate-200 bg-white px-2 py-1.5 text-xs">
                <option value="A4">A4</option>
                <option value="16K">16K · 195×270 mm</option>
              </select>
              <button type="button" disabled={!canExport || !keys.length} onClick={() => void handleExport('corrections')}
                className="rounded-lg bg-teal-700 px-3 py-1.5 text-xs font-semibold text-white hover:bg-teal-800 disabled:opacity-40">
                导出订正单（{keys.length} 题）
              </button>
            </>
          )}
          <button
            type="button"
            onClick={onClose}
            className="rounded-lg border border-slate-300 bg-white px-4 py-1.5 text-sm font-medium text-slate-700"
          >
            关闭
          </button>
        </>
      }
    >
      {error && (
        <div role="alert" className="sticky top-0 z-10 mb-4 rounded-lg border border-red-200 bg-red-50 px-3.5 py-2.5 text-sm text-red-700">
          {error}
        </div>
      )}

      <div className="mb-4 flex flex-wrap items-center gap-3">
        <select
          aria-label="学情班级" disabled={exporting}
          value={classId}
          onChange={(e) => {
            setClassId(e.target.value);
            setStudentId('');
          }}
          className="rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-sm outline-none focus:border-teal-500"
        >
          {classes.length === 0 && <option value="">暂无班级</option>}
          {classes.map((c) => (
            <option key={c.id} value={c.id}>
              {c.name}
            </option>
          ))}
        </select>

        {currentClass && (
          <select
            aria-label="学情学生" disabled={exporting}
            value={studentId}
            onChange={(e) => setStudentId(e.target.value)}
            className="rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-sm outline-none focus:border-teal-500"
          >
            <option value="">全班汇总</option>
            {currentClass.students.map((st) => (
              <option key={st.id} value={st.id}>
                {st.number ? `${st.number} · ` : ''}{st.name}
              </option>
            ))}
          </select>
        )}
        {currentClass && !student && <span className="text-xs text-slate-500">选择学生查看能力、出巩固题或导出订正单</span>}
      </div>

      {loading ? (
        <div className="py-12 text-center text-sm text-slate-400">正在加载学情数据…</div>
      ) : !summary || summary.total_records === 0 ? (
        <div className="rounded-xl border border-dashed border-slate-200 py-14 text-center text-sm text-slate-400">
          该范围暂无归档记录。请先在第 5 步完成核对并点击「归档到班级学情库」。
        </div>
      ) : (
        <div className="space-y-5">
          <div className="grid grid-cols-3 gap-3">
            <div className="rounded-xl border border-slate-200 bg-slate-50/70 p-3.5">
              <div className="text-xs text-slate-500">已归档题次</div>
              <div className="mt-1 text-xl font-bold text-slate-900">{summary.total_records}</div>
            </div>
            <div className="rounded-xl border border-slate-200 bg-slate-50/70 p-3.5">
              <div className="text-xs text-slate-500">错题数</div>
              <div className="mt-1 text-xl font-bold text-red-600">{summary.wrong_count}</div>
            </div>
            <div className="rounded-xl border border-slate-200 bg-slate-50/70 p-3.5">
              <div className="text-xs text-slate-500">半对题数</div>
              <div className="mt-1 text-xl font-bold text-amber-700">{summary.partial_count}</div>
            </div>
          </div>

          {!!summary.outdated_batches && <div role="alert" className="rounded-lg bg-amber-50 px-4 py-3 text-sm text-amber-900">
            当前作业有 {summary.outdated_batches} 个批次与归档不一致。下方为旧记录，请先在第 5 步重新归档。
          </div>}
          {student && summary.profile && (
            <PersonalLearning key={JSON.stringify([classId, studentId])} profile={summary.profile}
              classId={classId} studentId={studentId} paper={paper} onPaper={setPaper} rows={summary.wrong_items}
              disabled={exporting || !!summary.outdated_batches} onNotify={onNotify}
              onSelect={picked => { setFilter('all'); setSelected(picked); }} />
          )}
          {Object.keys(summary.tag_counts).length > 0 && (
            <div className="rounded-xl border border-slate-200 bg-white p-4">
              <div className="mb-2.5 text-xs font-semibold text-slate-700">错因参考（含自动推测，仅统计错题）</div>
              <div className="space-y-2">
                {Object.entries(summary.tag_counts)
                  .sort((a, b) => b[1] - a[1])
                  .map(([tag, count]) => {
                    const pct = Math.round((count / Math.max(1, summary.wrong_count)) * 100);
                    return (
                      <div key={tag} className="flex items-center gap-3 text-xs">
                        <span className="w-40 truncate text-slate-700">{tag}</span>
                        <div className="h-2 flex-1 overflow-hidden rounded-full bg-slate-100">
                          <div className="h-full rounded-full bg-[#0D9488]" style={{ width: `${pct}%` }} />
                        </div>
                        <span className="w-16 text-right font-mono text-slate-600">
                          {count} 次 ({pct}%)
                        </span>
                      </div>
                    );
                  })}
              </div>
            </div>
          )}

          <div className="overflow-hidden rounded-xl border border-slate-200">
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 bg-slate-50 px-4 py-2 text-xs font-semibold text-slate-700">
              <span>错题与半对明细（最近 {summary.wrong_items.length} 条）</span>
              <div className="inline-flex gap-1" role="group" aria-label="筛选明细">
                {([['all', '全部'], ['incorrect', '错题'], ['partial', '半对']] as const).map(([key, label]) => (
                  <button key={key} type="button" aria-pressed={filter === key} disabled={exporting}
                    onClick={() => { if (key !== filter) { setFilter(key); setSelected([]); } }}
                    className={`rounded-md px-2.5 py-1 ${filter === key ? 'bg-teal-700 text-white' : 'text-slate-600 hover:bg-slate-200'}`}>
                    {label}
                  </button>
                ))}
              </div>
            </div>
            <div key={filter} className="max-h-64 overflow-auto">
              <table className="w-full min-w-[570px] border-collapse text-xs [overflow-wrap:anywhere]">
                <thead className="sticky top-0 bg-white text-left text-slate-400">
                  <tr>
                    {student && <th className="w-20 border-b border-slate-100 pl-3">
                      <label className="inline-flex items-center gap-1 text-slate-700" title="全选当前筛选结果">
                        <input type="checkbox" aria-label="全选当前筛选结果" className="accent-teal-700"
                          disabled={exporting || !eligible.length}
                          checked={!!eligible.length && keys.length === eligible.length}
                          ref={node => { if (node) node.indeterminate = keys.length > 0 && keys.length < eligible.length; }}
                          onChange={e => setSelected(e.target.checked ? eligible : [])} />
                        全选
                      </label>
                    </th>}
                    <th className="border-b border-slate-100 px-3 py-2">日期 / 作业</th>
                    <th className="border-b border-slate-100 px-2 py-2">学生</th>
                    <th className="border-b border-slate-100 px-2 py-2">参考答案</th>
                    <th className="border-b border-slate-100 px-2 py-2">学生作答</th>
                    <th className="border-b border-slate-100 px-3 py-2">判定与原因</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {!rows.length && <tr><td colSpan={student ? 6 : 5} className="py-5 text-center text-slate-500">当前明细中没有符合条件的记录</td></tr>}
                  {rows.map((w, i) => {
                    const key = w.correction_key;
                    const checked = !!key && keys.includes(key);
                    return (
                      <tr key={i} className={checked ? 'bg-teal-50' : 'hover:bg-slate-50'}>
                        {student && <td className="pl-3">
                          <input type="checkbox" className="accent-teal-700"
                            aria-label={`选择第 ${i + 1} 条 · ${w.assignment_name} · 题序 ${w.ordinal ?? '—'}`}
                            title={key?.trim() ? '加入订正单' : '该归档记录暂不支持导出订正单'}
                            checked={checked} disabled={exporting || !key?.trim()}
                            onChange={() => {
                              if (key) setSelected(prev => prev.includes(key) ? prev.filter(k => k !== key) : [...prev, key]);
                            }} />
                        </td>}
                        <td className="px-3 py-1.5 text-slate-600">
                          <div className="font-mono text-[10px] text-slate-400">{w.date}</div>
                          <div className="max-w-[140px] truncate" title={w.assignment_name}>{w.assignment_name}</div>
                          <div className="mt-0.5 text-slate-500" title={w.prompt}>
                            {w.ordinal ? `题序 ${w.ordinal} · ` : ''}{w.question_type}
                          </div>
                        </td>
                        <td className="px-2 py-1.5 font-medium text-slate-800">{w.student_name}</td>
                        <td className="px-2 py-1.5 text-teal-800">{w.expected}</td>
                        <td className={`px-2 py-1.5 ${w.verdict === 'partial' ? 'text-amber-800' : 'text-red-600'}`}>
                          {w.is_blank ? '（未作答）' : w.transcription || '（未记录转录）'}
                        </td>
                        <td className="px-3 py-1.5">
                          <span className={`mr-1 inline-block rounded px-1.5 py-0.5 text-[11px] ${w.verdict === 'partial' ? 'bg-amber-50 text-amber-800' : 'bg-red-50 text-red-700'}`}>
                            {w.verdict === 'partial' ? '半对' : '错'}
                          </span>{w.error_tag}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      )}
    </Modal>
  );
}
