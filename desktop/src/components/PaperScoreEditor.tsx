import { useEffect, useRef, useState, type PointerEvent } from 'react';
import { Check, Move, Plus, RotateCcw, Trash2 } from 'lucide-react';
import { api } from '../api';
import { placeScore, pointLabels, preset, questionGroups, removeLevel, setPoints, switchMetric, totalPoints, withExtraLevel,
  type Metric, type Rules, type ScoreSheet, type Stamp, type XY } from '../paperScore';
import { Modal } from './Modal';

const input = 'rounded-lg border border-slate-200 bg-white px-2 py-1.5 text-sm text-slate-900 focus:border-teal-500 focus:outline-none focus:ring-2 focus:ring-teal-100 disabled:bg-slate-50 disabled:text-slate-500';
const secondary = 'rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50';
const tab = 'rounded-md px-3 py-1.5 text-sm font-medium text-slate-600 aria-pressed:bg-teal-700 aria-pressed:text-white';
const numeric = (value: number) => Number.isFinite(value) ? value : '';

export function ScorePin({ stamp, onMove, disabled, framed=false }: {
  stamp: Stamp; onMove: (point: XY) => void; disabled?: boolean; framed?: boolean;
}) {
  const drag = useRef<{ id: number; x: number; y: number; pos: XY; rect: DOMRect } | null>(null);
  const [live, setLive] = useState<XY | null>(null);
  const point = (e: PointerEvent<HTMLButtonElement>) => {
    const d = drag.current;
    if (!d || d.id !== e.pointerId) return null;
    return placeScore(d.pos[0]+(e.clientX-d.x)/d.rect.width, d.pos[1]+(e.clientY-d.y)/d.rect.height, stamp.size);
  };
  const [x,y] = live ?? stamp.position;
  const [w,h] = stamp.size;
  const textLength = [...stamp.text].reduce((n,c) => n+(c.charCodeAt(0)>127 ? 1 : .57),0);
  return <button type="button" title="拖动成绩，同步到本作业所有试卷" aria-label={'卷面成绩 ' + stamp.text + '，拖动调整位置'}
    disabled={disabled}
    className={'absolute z-10 flex touch-none select-none items-center justify-center rounded border border-dashed text-red-600 focus:outline-none disabled:cursor-default ' +
      (live || framed ? 'border-teal-600 bg-white/65 cursor-grabbing' : 'cursor-grab border-transparent hover:border-teal-500 hover:bg-white/60 focus:border-teal-500')}
    style={{left:(x-w/2)*100+'%',top:(y-h/2)*100+'%',width:w*100+'%',height:h*100+'%',containerType:'size'}}
    onMouseDown={e=>e.stopPropagation()} onMouseUp={e=>e.stopPropagation()} onClick={e=>e.stopPropagation()}
    onPointerDown={e=>{
      if (e.button !== 0 || drag.current || disabled) return;
      const rect = e.currentTarget.parentElement?.getBoundingClientRect();
      if (!rect?.width || !rect.height) return;
      e.stopPropagation();
      e.currentTarget.setPointerCapture(e.pointerId);
      drag.current = {id:e.pointerId, x:e.clientX, y:e.clientY, pos:stamp.position, rect};
    }}
    onPointerMove={e=>{const pos = point(e); if (pos) setLive(pos);}}
    onPointerUp={e=>{
      const pos = point(e);
      if (!pos) return;
      drag.current = null;
      setLive(null);
      if (!disabled && (pos[0] !== stamp.position[0] || pos[1] !== stamp.position[1])) onMove(pos);
    }}
    onLostPointerCapture={()=>{drag.current=null;setLive(null);}}
    onKeyDown={e=>{
      const steps: Record<string,XY> = { ArrowLeft:[-.005,0],ArrowRight:[.005,0],ArrowUp:[0,-.005],ArrowDown:[0,.005] };
      const step = steps[e.key];
      if (!step || disabled) return;
      e.preventDefault(); e.stopPropagation();
      onMove(placeScore(x+step[0],y+step[1],stamp.size));
    }}>
    <span className="pointer-events-none font-bold leading-none whitespace-nowrap"
      style={{fontSize:'min(68cqh, '+(94 / Math.max(textLength,.5))+'cqw)',fontFamily:'Arial, sans-serif'}}>
      {stamp.text}
    </span>
  </button>;
}

export function PaperScoreEditor({ onClose, onSaved, preview, initial='points' }: {
  onClose: () => void; onSaved: () => void; preview?: string; initial?: 'points' | 'rule';
}) {
  const [data,setData] = useState<ScoreSheet>();
  const [error,setError] = useState('');
  const [page,setPage] = useState(initial);
  const [busy,setBusy] = useState(false);
  useEffect(()=>{
    let active = true;
    api.paperScore().then(d=>{if (active) setData(d);}).catch(e=>{if (active) setError(e.message);});
    return ()=>{active=false;};
  },[]);
  const maximum = totalPoints(data?.items || []);
  const config = data?.config;
  const rank = config?.metric === 'rank';
  const unit = config?.metric === 'score' ? '分' : '%';
  function change(fields: Partial<Rules>) {
    setError('');
    setData(d=>d && {...d, config:{...d.config,...fields}});
  }
  function assign(indices:number[],value:number) {
    setError('');
    setData(d=>d && {...d,items:setPoints(d.items,indices,value)});
  }
  async function save() {
    if (!data || busy) return;
    if (!maximum || data.items.some(q=>!Number.isFinite(q.points) || q.points<0 || q.points>1000)) {
      setPage('points'); setError('请填完整每小题分值，满分须大于 0。'); return;
    }
    setBusy(true); setError('');
    try {
      await api.savePaperScore(data);
      onSaved();
    } catch(e) {
      setError((e as Error).message);
      setBusy(false);
    }
  }
  return <Modal open onClose={()=>{if (!busy) onClose();}} title="卷面打分" widthClass="max-w-4xl"
    footer={<>
      <span role={error?'alert':undefined} className={'mr-auto text-xs '+(error?'text-red-700':'text-slate-600')}>
        {error || (data ? '共 '+data.items.length+' 题 · 满分 '+maximum+' 分' : '正在读取题目…')}
      </span>
      <button className={secondary} disabled={busy} onClick={onClose}>取消</button>
      <button disabled={!data || busy} type="button" className="inline-flex items-center gap-1 rounded-lg bg-teal-700 px-4 py-2 text-sm font-medium text-white hover:bg-teal-800 disabled:opacity-50" onClick={()=>void save()}>
        <Check className="h-4 w-4" />{busy?'保存中…':'应用到全部试卷'}
      </button>
    </>}>
    {config && data && <fieldset disabled={busy} className="grid min-w-0 gap-5 md:grid-cols-[minmax(0,1fr)_minmax(210px,34%)]">
      <div className="min-w-0 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="inline-flex rounded-lg bg-slate-100 p-1">
            <button type="button" className={tab} aria-pressed={page==='points'} onClick={()=>setPage('points')}>题目分值</button>
            <button type="button" className={tab} aria-pressed={page==='rule'} onClick={()=>setPage('rule')}>分数与等级</button>
          </div>
          <label className="inline-flex cursor-pointer items-center gap-1.5 text-sm font-medium text-teal-800">
            <input type="checkbox" className="accent-teal-700" checked={config.enabled} onChange={e=>change({enabled:e.target.checked})}/>在卷面打印成绩
          </label>
        </div>
        {page==='points' ? <>
          <p className="text-xs text-slate-500">设置大题的每小题分值后，可单独微调。半对计该题一半分值。</p>
          {questionGroups(data.items).map(([title,ids])=>{
            const first=data.items[ids[0]].points;
            const uniform=ids.every(i=>data.items[i].points===first);
            const labels=pointLabels(data.items,ids,title);
            const wide=labels.some(label=>label.length>3);
            return <section key={title} className="overflow-hidden rounded-xl border border-slate-200">
              <div className="flex flex-wrap items-center justify-between gap-2 bg-slate-50 px-3 py-2 text-xs">
                <div className="min-w-0 flex-1">
                  <h3 className="break-words text-sm font-semibold text-slate-800">{title}</h3>
                  <span className="text-slate-500">{ids.length} 题 · {totalPoints(ids.map(i=>data.items[i]))} 分</span>
                </div>
                <label className="inline-flex items-center gap-1.5 text-slate-700">每小题
                  <input aria-label={title+' 每小题分值'} className={input+' w-20'} type="number" step=".25" min={0} max={1000}
                    value={uniform?numeric(first):''} placeholder="不同" onFocus={e=>e.target.select()}
                    onChange={e=>assign(ids,e.target.valueAsNumber)}/> 分
                </label>
              </div>
              <div className={'grid gap-2 p-3 '+(wide?'grid-cols-[repeat(auto-fit,minmax(162px,1fr))]':'grid-cols-[repeat(auto-fit,minmax(114px,1fr))]')}>
                {ids.map((i,k)=>{const item=data.items[i];return <label key={item.id} title={title+' · '+labels[k]}
                  className="flex min-w-0 items-center justify-between gap-1 text-xs text-slate-600">
                  <span className="break-all">{labels[k]}</span>
                  <input aria-label={title+' '+labels[k]+' 分值'} className={input+' w-[4.5rem] shrink-0'} type="number" min={0} max={1000} step=".25"
                    value={numeric(item.points)} onFocus={e=>e.target.select()} onChange={e=>assign([i],e.target.valueAsNumber)} />
                </label>;})}
              </div>
            </section>;
          })}
        </> : <>
          <div className="flex flex-wrap items-center gap-2">
            {(['score','grade'] as const).map(mode=><button className={tab+' bg-slate-100'} key={mode} aria-pressed={mode===config.mode}
              onClick={()=>change({mode,enabled:true})}>{mode==='score'?'分数':'等级'}</button>)}
            {config.mode==='grade' && <select aria-label="等级依据" className={input+' ml-auto'} value={config.metric}
              onChange={e=>{const metric=e.target.value as Metric;
                change({metric,levels:switchMetric(config.levels,config.metric,metric,maximum)});}}>
              <option value="score">按得分</option><option value="accuracy">按正确率</option><option value="rank">按班内排名</option>
            </select>}
          </div>
          {config.mode==='score' ? <p className="rounded-xl bg-slate-50 p-4 text-sm text-slate-600">按各题分值相加。完成复核后，在首页打印总分。</p> : <>
            <div className="flex flex-wrap items-center gap-2 text-xs text-slate-500">
              <span>共 {config.levels.length} 级</span>
              <button className={secondary} onClick={()=>change({levels:preset(config.metric,maximum)})}>ABCD</button>
              <button className={secondary} onClick={()=>change({levels:preset(config.metric,maximum,true)})}>A+ / A / B+ / B / C / D</button>
            </div>
            <div className="overflow-hidden rounded-xl border border-slate-200 text-sm">
              <div className="grid grid-cols-[1fr_1.25fr_2rem] gap-2 bg-slate-50 px-3 py-2 text-xs text-slate-600">
                <span>等级名称</span><span>{rank?'班内前':config.metric==='score'?'得分至少':'正确率至少'}</span>
              </div>
              {config.levels.map((row,i)=>{
                const update=(patch:Partial<typeof row>)=>change({levels:config.levels.map((l,j)=>i===j?{...l,...patch}:l)});
                return <div className="grid grid-cols-[1fr_1.25fr_2rem] items-center gap-2 border-t border-slate-100 px-3 py-2" key={i}>
                  <input aria-label={'第'+(i+1)+'级名称'} className={input+' w-full'} maxLength={10} placeholder="等级名" value={row.label} onChange={e=>update({label:e.target.value})}/>
                  <label className="inline-flex min-w-0 items-center gap-1 text-xs text-slate-500">
                    <input aria-label={'第'+(i+1)+'级界线'} className={input+' w-full'} type="number" step=".01" min={0} max={config.metric==='score'?undefined:100}
                      disabled={i===config.levels.length-1} value={numeric(row.threshold)}
                      onChange={e=>update({threshold:e.target.valueAsNumber})}/>{unit}
                  </label>
                  <button aria-label={'移除第'+(i+1)+'级'} disabled={config.levels.length===1} className="rounded-lg p-1.5 text-slate-500 hover:bg-red-50 hover:text-red-600 disabled:opacity-30"
                    onClick={()=>change({levels:removeLevel(config.levels,i,config.metric)})}><Trash2 className="h-4 w-4"/></button>
                </div>;
              })}
            </div>
            <button className={secondary+' inline-flex items-center gap-1'} disabled={config.levels.length>=100} onClick={()=>change({levels:withExtraLevel(config.levels,config.metric,maximum)})}><Plus className="h-4 w-4"/>增加等级</button>
            <p className="text-xs leading-5 text-slate-500">{rank?'同班各批次按总分排名，人数向上取整，同分同级。未关联班级时按批次算，核对完全部有效卷后出等级。':
              config.metric==='score'?'从高到低填写各级最低分，包含该分。末级覆盖剩余分数。':'按题数计算，半对计半题。各级下限包含该值，按最高满足等级打印。'}</p>
          </>}
        </>}
      </div>
      <aside className="sticky top-0 h-fit rounded-xl border border-slate-200 bg-slate-50 p-3">
        <div className="mb-2 flex items-center justify-between gap-1 text-xs font-medium text-slate-700">
          <span className="inline-flex items-center gap-1"><Move className="h-3.5 w-3.5"/>首页位置示例</span>
          <button className="inline-flex items-center gap-1 text-teal-700" onClick={()=>change({position:data.default_position})}>
            <RotateCcw className="h-3 w-3"/>右上角
          </button>
        </div>
        <div className="relative mx-auto overflow-hidden rounded bg-white shadow-sm" style={{aspectRatio:data.paper.join('/'),maxHeight:'45vh'}}>
          {preview && <img alt="卷面成绩位置预览" className="absolute inset-0 h-full w-full" draggable={false} src={preview}/>}
          <ScorePin framed disabled={busy} stamp={{text:config.mode==='score'?String(maximum):config.levels[0]?.label||'A', position:config.position, size:data.size}}
            onMove={position=>change({position,enabled:true})}/>
        </div>
        <p className="mt-2 text-xs leading-5 text-slate-500">{config.enabled?'拖动红字可改位置，同步到所有试卷。':'未开启打印。勾选或拖动红字可开启。'}</p>
      </aside>
    </fieldset>}
  </Modal>;
}
