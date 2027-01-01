import { useState } from 'react';
import { ChartNoAxesColumn, ChevronLeft, ChevronRight } from 'lucide-react';
import type { ProjectStatsItem, ProjectStatsSummary } from '../types';
import { questionTitle } from '../cardNumbers';
import { answerDistribution, focusOrder } from '../lessonFocus';
import { Modal } from './Modal';

type PickQuestion = (id: string | null) => void;

export function LessonFocus({ stats, className, selectedId, onPick }: {
  stats: ProjectStatsSummary; className?: string; selectedId: string | null; onPick: PickQuestion;
}) {
  const focus = focusOrder(stats.items);
  const selected = stats.items.find(it => it.id === selectedId);
  const first = focus[0] ?? stats.items[0];
  if (!first || !stats.papers) return null;
  return (
    <>
      <div className="flex flex-wrap items-center gap-2 rounded-xl border border-teal-100 bg-teal-50/60 px-4 py-2 text-xs">
        <span className="mr-1 inline-flex items-center gap-1.5 font-semibold text-teal-900">
          <ChartNoAxesColumn className="h-4 w-4" />本批优先讲评
        </span>
        {focus.slice(0, 3).map(it => {
          const { answeredWrong, blank } = answerDistribution(it);
          return (
          <button key={it.id} type="button" onClick={() => onPick(it.id)}
            title={(it.page ? '第 ' + it.page + ' 页 · ' : '') + questionTitle(it)}
            className="flex min-w-0 items-center gap-2 rounded-lg border border-teal-100 bg-white px-2.5 py-1.5 text-slate-800 hover:border-teal-500">
            <span className="max-w-36 truncate font-medium">{questionTitle(it)}</span>
            {!!answeredWrong && <span className="shrink-0 text-red-700">答错 {answeredWrong}</span>}
            {!!blank && <span className="shrink-0 text-slate-600">未答 {blank}</span>}
            {!!it.partial && <span className="shrink-0 text-amber-700">半对 {it.partial}</span>}
          </button>
          );
        })}
        {!focus.length && <span className="text-slate-600">{stats.pending ? '已核部分暂无错题或半对' : '本批全部答对'}</span>}
        <button type="button" onClick={() => onPick(first.id)}
          className="ml-auto inline-flex items-center gap-1 rounded-lg px-2 py-1.5 font-semibold text-teal-800 hover:bg-teal-100">
          逐题分析 <ChevronRight className="h-3.5 w-3.5" />
        </button>
      </div>
      {selected && <LessonDetails stats={stats} className={className} focus={focus} item={selected} onPick={onPick} />}
    </>
  );
}

function LessonDetails({ stats, className, focus, item, onPick }: {
  stats: ProjectStatsSummary; className?: string; focus: ProjectStatsItem[]; item: ProjectStatsItem; onPick: PickQuestion;
}) {
  const [focusOnly, setFocusOnly] = useState(() => focus.includes(item));
  const filtered = focusOnly && focus.includes(item);
  const items = filtered ? focus : stats.items;
  const index = items.indexOf(item);
  const { options, blank, answeredWrong, unknown, frequent, highest, hasReference } = answerDistribution(item);
  const counts = [
    ['答对', item.correct, 'bg-teal-600'], ['半对', item.partial, 'bg-amber-400'],
    ['答错', answeredWrong, 'bg-rose-500'], ['未答', blank, 'bg-slate-500'],
    ['待核', item.pending, 'bg-slate-200'],
  ] as const;
  const nav = 'inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs font-medium text-slate-800 hover:border-teal-500 disabled:opacity-40';
  return (
    <Modal open title="本批逐题分析" scrollResetKey={item.id}
      subtitle={[className, stats.name, stats.papers + ' 份'].filter(Boolean).join(' · ')}
      onClose={() => onPick(null)} footer={<>
        <span className="mr-auto text-xs text-slate-500">{index + 1} / {items.length}</span>
        <button type="button" className={nav} disabled={!index} onClick={() => onPick(items[index - 1].id)}>
          <ChevronLeft className="h-3.5 w-3.5" />上一题
        </button>
        <button type="button" className={nav} disabled={index >= items.length - 1} onClick={() => onPick(items[index + 1].id)}>
          下一题<ChevronRight className="h-3.5 w-3.5" />
        </button>
      </>}>
      <div className="flex flex-wrap items-center gap-2">
        {focus.length > 0 && <div className="inline-flex gap-1 rounded-lg bg-slate-100 p-1">
          {([true, false] as const).map(only => (
            <button type="button" key={String(only)} aria-pressed={filtered === only}
              onClick={() => { setFocusOnly(only); if (only && !focus.includes(item)) onPick(focus[0].id); }}
              className={'rounded-md px-3 py-1.5 text-xs font-semibold ' + (filtered === only ? 'bg-white text-teal-800 shadow-sm' : 'text-slate-600')}>
              {only ? '优先讲评' : '全部题目'}
            </button>
          ))}
        </div>}
        <select aria-label="选择讲评题目" value={item.id} onChange={e => onPick(e.target.value)}
          className="min-w-0 flex-1 basis-48 truncate rounded-lg border border-slate-200 bg-white px-2 py-2 text-sm font-medium">
          {items.map(it => <option key={it.id} value={it.id}>
            {it.ordinal}. {questionTitle(it)}{it.page ? ' · 第 ' + it.page + ' 页' : ''}
          </option>)}
        </select>
      </div>
      <div className="mt-5 flex flex-wrap items-baseline justify-between gap-2">
        <h3 className="min-w-0 break-all text-base font-bold text-slate-900">{questionTitle(item)}
          <span className="ml-2 text-xs font-normal text-slate-500">{item.type}</span>
        </h3>
        <span className="text-sm text-slate-600">正确率
          <b className="ml-2 text-xl text-teal-700">{item.rate === null ? '—' : (item.rate * 100).toFixed(1) + '%'}</b>
        </span>
      </div>
      <div className="mt-3 flex h-3 overflow-hidden rounded-full" aria-hidden="true">
        {counts.map(([label, count, color]) => count > 0 &&
          <div key={label} className={color} style={{ width: (100 * count / stats.papers) + '%' }} />)}
      </div>
      <div className="mt-3 flex flex-wrap gap-x-5 gap-y-2 text-xs text-slate-700">
        {counts.map(([label, count, color]) => <span key={label} className="inline-flex items-center gap-1.5">
          <i className={'h-2 w-2 rounded-full ' + color} />{label} <b>{count}</b>
        </span>)}
      </div>
      <p className="mt-2 text-xs text-slate-500">已核 {item.reviewed} 份，半对按半题计，待核不计入正确率。</p>
      {options.length > 0 && <div className="mt-5 space-y-2.5 border-t border-slate-100 pt-4 text-xs">
        <div className="flex items-center justify-between gap-2">
          <h4 className="font-semibold text-slate-800">选项人数</h4>
          <span className="text-slate-500">已核选择 / 其中答错</span>
        </div>
        {options.map(({key, count, wrong, reference}) => (
          <div key={key} className="flex items-center gap-3 text-slate-700">
            <span className="inline-flex w-16 shrink-0 items-center gap-1 font-semibold">
              <span className="w-5 text-center">{key}</span>
              {reference && <span className="rounded bg-teal-50 px-1 py-0.5 text-[11px] text-teal-800">参考</span>}
            </span>
            <div className="h-2.5 flex-1 overflow-hidden rounded-full bg-slate-100">
              <div className="h-full rounded-full bg-teal-500" style={{width: count * 100 / Math.max(1, item.reviewed) + '%'}}>
                <div className="h-full rounded-full bg-rose-500" style={{width: wrong * 100 / Math.max(1, count) + '%'}} />
              </div>
            </div>
            <span className="w-20 text-right tabular-nums">{count} / <span className="text-rose-700">{wrong}</span></span>
          </div>
        ))}
        {highest > 0 && <p className="rounded-lg bg-rose-50 px-3 py-2 text-rose-900">
          {hasReference ? `易混选项 ${frequent.join('、')}` : `答错的学生中，选 ${frequent.join('、')} 的最多`}
          {frequent.length > 1 ? '，各' : '，共'} {highest} 人
        </p>}
        {unknown > 0 && <p className="text-slate-600">{unknown} 份已核作答无法归入具体选项</p>}
      </div>}
    </Modal>
  );
}
