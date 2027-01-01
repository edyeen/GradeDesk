import { useEffect, useId, useMemo, useRef, useState } from 'react';
import { questionTitle } from '../cardNumbers';
import { learningSource, rowProblem, vocabularyOptions, type EditField, type LearningSource } from '../learningSource';

const field = 'min-w-0 rounded-md border border-slate-200 bg-white px-2 py-1 text-xs outline-none focus:border-teal-600';
const nav = 'rounded-md border border-slate-200 bg-white px-2 py-1 text-xs disabled:opacity-40';

function PaperPreview({token, pages, page, setPage}: {
  token:string; pages:number; page:number; setPage:(n:number)=>void;
}) {
  const [preview, setPreview] = useState<{token:string; page:number; image?:string; error?:string}>();
  const [zoom, setZoom] = useState(1);
  const [retry, setRetry] = useState(0);
  const view = useRef<HTMLDivElement>(null);
  const current = preview?.token === token && preview.page === page ? preview : undefined;
  useEffect(() => {
    let active = true;
    view.current?.scrollTo(0, 0);
    learningSource.page(token, page).then(({image}) => {
      if (!/^data:image\//i.test(image)) throw new Error('无法显示原卷');
      if (active) setPreview({token, page, image});
    }).catch(e => { if (active) setPreview({token, page, error:e.message}); });
    return () => {active = false;};
  }, [token, page, retry]);
  return <div className="flex min-h-0 min-w-0 flex-col rounded-lg border border-slate-200 bg-slate-100">
    <div className="flex flex-wrap items-center justify-center gap-1 p-1.5 text-xs">
      <button className={nav} disabled={page <= 1} onClick={() => setPage(page-1)}>上页</button>
      <select aria-label="查看原卷页码" value={page} onChange={e => setPage(Number(e.target.value))} className={field}>
        {Array.from({length:pages}, (_,i) => <option key={i} value={i+1}>{i+1} / {pages}</option>)}
      </select>
      <button className={nav} disabled={page >= pages} onClick={() => setPage(page+1)}>下页</button>
      <button className={nav} aria-label="缩小原卷" disabled={zoom<=1} onClick={() => setZoom(zoom-.5)}>−</button>
      <button className={nav} aria-label="放大原卷" disabled={zoom>=3} onClick={() => setZoom(zoom+.5)}>＋</button>
    </div>
    <div ref={view} className="min-h-0 flex-1 overflow-auto text-center text-xs">
      {current?.image ? <img key={page} alt={`原卷第 ${page} 页`} src={current.image} className="block max-w-none" style={{width:zoom*100+'%'}}
        onError={()=>setPreview({token,page,error:'无法显示原卷'})} />
        : current?.error ? <p role="alert" className="p-2 text-red-700">{current.error}
          <button className={nav} onClick={() => {setPreview(undefined); setRetry(r=>r+1);}}>重试</button>
        </p> : '正在载入原卷…'}
    </div>
  </div>;
}

interface EditorProps {
  source: LearningSource;
  disabled: boolean;
  focusError: number;
  onEdit: (index:number, field:EditField, value:string|number)=>void;
}

export function LearningSourceEditor({source, disabled, focusError, onEdit}: EditorProps) {
  const {rows, card, pages} = source;
  const listId = useId();
  const options = useMemo(() => vocabularyOptions(source.vocabulary), [source.vocabulary]);
  const domains = [...options.keys()];
  const [page, setPage] = useState(1);
  const list = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!focusError) return;
    const target = list.current?.querySelector<HTMLElement>('[aria-invalid=true]');
    target?.focus();
    target?.scrollIntoView({block:'center'});
  }, [focusError]);

  return <div className={`grid h-[clamp(220px,calc(86vh-248px),620px)] min-w-0 gap-3 ${card ? 'grid-cols-[minmax(0,1fr)_minmax(310px,1.1fr)]' : 'grid-cols-1'}`}>
    {card && <PaperPreview token={source.token} pages={pages} page={page} setPage={setPage} />}
    <div ref={list} className="min-h-0 min-w-0 space-y-2 overflow-y-auto pr-1">
      {domains.length > 0 && <>
        <datalist id={listId}>{domains.map(domain => <option key={domain} value={domain}/>)}</datalist>
        {domains.map((domain, index) => <datalist key={domain} id={listId+'-'+index}>
          {[...options.get(domain)!].map(skill => <option key={skill} value={skill}/>)}
        </datalist>)}
      </>}
      {rows.map((row,i) => {
        const title = questionTitle(row);
        const problem = rowProblem(source, row);
        const pageValid = Number.isInteger(row.page) && row.page > 0 && row.page <= pages;
        const paired = !!row.domain.trim() === !!row.skill.trim();
        const domainIndex = domains.indexOf(row.domain.trim());
        return <fieldset key={row.id} disabled={disabled}
          onFocus={e => { if (card && pageValid && !e.currentTarget.contains(e.relatedTarget)) setPage(row.page); }}
          className="min-w-0 space-y-1.5 rounded-lg border border-slate-200 p-2 text-xs focus-within:border-teal-500">
          <div className="flex items-center gap-1.5">
            <strong className="min-w-0 flex-1 break-all text-slate-800">{title} <span className="font-normal text-slate-500">{row.kind}</span></strong>
            {card && <label className="shrink-0">原卷第 <input type="number" min={1} max={pages} value={row.page || ''}
              className={field+' w-14'} aria-label={title+' 原卷页码'} aria-invalid={!pageValid}
              onChange={e => {
                const n = Number(e.target.value);
                onEdit(i,'page',n);
                if (n >= 1 && n <= pages && Number.isInteger(n)) setPage(n);
              }}/> 页</label>}
          </div>
          <textarea rows={2} value={row.prompt} placeholder="原题，含必要题干和选项" aria-label={title+' 原题'}
            aria-invalid={!row.prompt.trim()} onChange={e=>onEdit(i,'prompt',e.target.value)}
            className={field+' block w-full resize-y leading-5'} />
          <div className="grid grid-cols-2 gap-2">
            <input className={field} placeholder="能力领域（选填）" aria-label={title+' 能力领域'}
              list={domains.length ? listId : undefined} autoComplete="off"
              value={row.domain} aria-invalid={!paired && !row.domain.trim()} onChange={e=>onEdit(i,'domain',e.target.value)} />
            <input className={field} placeholder="具体考点（选填）" aria-label={title+' 具体考点'}
              list={domainIndex < 0 ? undefined : listId+'-'+domainIndex} autoComplete="off"
              value={row.skill} aria-invalid={!paired && !row.skill.trim()} onChange={e=>onEdit(i,'skill',e.target.value)} />
          </div>
          {problem && <p className="text-amber-800">{problem}</p>}
        </fieldset>;
      })}
    </div>
  </div>;
}
