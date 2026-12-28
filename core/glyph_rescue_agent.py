"""Read large choices and isolated option letters beside handwritten sentences."""
from dataclasses import dataclass
from math import ceil, floor
import re

import cv2
import numpy as np

from core import engine
from core.answer_location import union_box
from core.choices import choice_letters, choice_verdict, has_choice_rubric, repeated_choice, single_letter
from core.geometry import encode
from core.layout import place_mark, review_issue
from core.marks import model_normalized_box, valid_box
from core.model_response import mark_request_failed, request_failure_reason
from core.ownership import center, neighbor_owns, snap_to_unique_ink
from core.revision_agent import _page_inputs, run_expert_jobs
from core.revisions import _ink_supported

SYSTEM_PROMPT = """只辨认图中这一题最终保留的单选或判断字母。两条淡虚线之间是目标题的作答行，裁图还可能看见上下题。先对照指定的印刷题号和行中心；不要选读上一行或下一行。目标题的大字可跨虚线。不要根据题意、印刷选项、参考答案或先前读法猜答案。大写字母可能压住括号或伸入上下行，请追踪连接笔画，区分印刷括号与真实手写，不要忽略已经跨出括号的手写。检查题号左侧和横线右端。若横线上抄了英文句子且旁边另写独立选项，只提取旁边那一个字母。两个清楚分开的相同选项可按一次作答，重叠涂改、两个不同未划掉字母、字形难辨和无法判断哪一题均保留不确定。

只输出 JSON 对象 {"letter":"","confidence":"high|medium|low","state":"single|repeated|mixed|conflict|overwritten|unclear","answer_bbox":[0,0,1,1],"reason":""}。answer_bbox 必须紧框最后保留的独立字母，用相对整张图的 0–1000 整数坐标，不要框住英文句子。看不清就留空字母且 answer_bbox 填 null。不能把一个非法或难辨字母猜成合法选项。"""
STAGE='大字与混写专家'


def reading_holds(primary,reads):
    """Positive evidence of ambiguity must survive a wide-view retry."""
    rows=[r for r in (primary,*reads) if r]
    if any(r.get('revision_state')=='in_place' or r.get('revision_expert')=='ambiguous'
           or (r.get('revision_state')=='ambiguous' and not (r.get('transcription') or '').strip()
               and not r.get('other_choice_box'))
           or re.search(r'叠写|原地涂改|overwritten',r.get('note') or '',re.I) for r in rows):
        return True
    options={single_letter(r.get('transcription')) for r in rows if not r.get('uncertain')}
    options.discard(None)
    return len(options)>1


def _missing_with_ink(row):
    text=(row.get('transcription') or '').strip()
    local=row.get('ink_state')=='ink' or '括号附近有手写' in (row.get('note') or '')
    return local and (not text or row.get('is_blank')) and row.get('revision_state') not in ('cancelled','in_place')


def _sentence(row):
    return bool(re.search(r'[A-Za-z]{3,}',row.get('transcription') or ''))


def glyph_plan(run,questions):
    qs={q['id']:q for q in questions}
    original={r['id']:r for r in run.get('original_results',())}
    audits=run.get('dual_review',{}).get('items',{})
    plan={}
    for row in run.get('results',()):
        key=row['id'];q=qs.get(key,{})
        if (not review_issue(row) or not has_choice_rubric(q) or not valid_box(q.get('write_box'))
            or q.get('native_multi_review') or q.get('native_binding_conflict')
            or row.get('tf_status') or row.get('glyph_expert') in ('resolved','ambiguous')
            or any(row.get(k) for k in ('reviewed','manual_mark','teacher_verdict'))):
            continue
        first=original.get(key,row)
        second=audits.get(key,{}).get('second') or {}
        if (row.get('model_request_failed') or row.get('auto_review')=='incomplete'
                or second.get('model_request_failed') or audits.get(key,{}).get('state')=='missing'
                or run.get('precision_review',{}).get('items',{}).get(key,{}).get('state')=='missing'):
            continue
        if reading_holds(first,[row,second]):continue
        if repeated_choice(q,first) and not row.get('other_choice_box'):
            plan[key]='repeat'
        elif _sentence(first) or _sentence(second) or _sentence(row):
            if not row.get('other_choice_box') or (single_letter(first.get('transcription')) and _sentence(second)):
                plan[key]='mixed'
        elif (first.get('revision_state')=='replaced' and single_letter(first.get('transcription'))
              and valid_box(before:=first.get('read_box')) and valid_box(after:=second.get('read_box'))
              and (after[0]>before[0]+.004 or after[2]<before[2]-.004)
              and not (second.get('transcription') or '').strip()):
            plan[key]='wide'
        elif not row.get('other_choice_box') and (_missing_with_ink(row) or _missing_with_ink(first)):
            plan[key]='large'
    return plan


@dataclass(frozen=True)
class GlyphCrop:
    image: dict
    view: list

    def to_page(self, box):
        if not valid_box(box):return None
        x,y,u,v=self.view
        return [x+box[0]*(u-x),y+box[1]*(v-y),x+box[2]*(u-x),y+box[3]*(v-y)]


def build_crop(scan,q,floor_box=None,*,scale=1.4,focus_box=None,isolate_focus=False):
    slot=q['write_box']
    x,y,u,v=slot
    pad=max(.014,.75*(v-y))
    box=[max(0,x-.14),max(0,y-pad),min(1,u+.14),min(1,v+pad)]
    if valid_box(floor_box):box=union_box(box,floor_box)
    # Broad saved x bounds are allowed. Very tall crops cannot reliably isolate this row.
    if box[3]-box[1]>.20:raise ValueError('本题裁图跨行过多')
    h,w=scan.shape[:2]
    l,t,r,b=floor(box[0]*w),floor(box[1]*h),ceil(box[2]*w),ceil(box[3]*h)
    r,b=min(w,r),min(h,b)
    raw=cv2.resize(scan[t:b,l:r],None,fx=scale,fy=scale,interpolation=cv2.INTER_CUBIC)
    if valid_box(focus_box):
        hh,ww=raw.shape[:2]
        # Keep the target row and the tips of strokes crossing its edges at full contrast.
        top=min(y,focus_box[1]);bottom=max(v,focus_box[3])
        pad=.18*(v-y)
        t0=max(0,min(hh,floor(((top-pad)*h-t)*hh/(b-t))))
        b0=max(t0,min(hh,ceil(((bottom+pad)*h-t)*hh/(b-t))))
        for strip in (raw[:t0],raw[b0:]):
            if strip.size:
                strip[:]=cv2.addWeighted(strip,.32,np.full_like(strip,255),.68,0)
        margin=round(5*scale)
        x0,y0,x1,y1=[round((z*n-origin)*size/span) for z,n,origin,size,span in
                     zip(focus_box,(w,h,w,h),(l,t,l,t),(ww,hh,ww,hh),(r-l,b-t,r-l,b-t))]
        if isolate_focus:
            for strip in (raw[t0:b0,:max(0,x0-margin)],raw[t0:b0,min(ww,x1+margin):]):
                if strip.size:
                    strip[:]=cv2.addWeighted(strip,.32,np.full_like(strip,255),.68,0)
        light=np.all(raw>=243,axis=2)
        frame=np.zeros((hh,ww),np.uint8)
        cv2.rectangle(frame,(max(1,x0-margin),max(1,y0-margin)),
                      (min(ww-2,x1+margin),min(hh-2,y1+margin)),1,2)
        raw[light & (frame!=0)]=(0,152,70)
        return GlyphCrop(encode(raw,'本题原图 · 绿框聚焦'),[l/w,t/h,r/w,b/h])
    # Mark only blank pixels at the band edges. The writing stays intact.
    hh,ww=raw.shape[:2]
    for line in (y,v):
        py=min(hh-1,max(0,round((line*h-t)*hh/(b-t))))
        for px in range(0,ww,12):
            strip=raw[py,px:px+5]
            white=np.all(strip>245,axis=1)
            strip[white]=(216,232,232)
    return GlyphCrop(encode(raw,'本题原图宽裁'),[l/w,t/h,r/w,b/h])


def merge_reading(row,q,peers,ink,scan,ref,crop,data,paper,kind):
    if not isinstance(data,dict) or data.get('confidence')!='high':return None
    letter=single_letter(data.get('letter') if isinstance(data.get('letter'),str) else '')
    state=data.get('state')
    if not letter or letter not in choice_letters(q) or state not in ('single','mixed','repeated'):return None
    if kind=='mixed' and state!='mixed' and not single_letter(row.get('transcription')):return None
    if kind=='repeat' and state not in ('single','repeated'):return None
    if kind in ('mixed','wide') and (first:=single_letter(row.get('transcription'))) and first!=letter:return None
    if kind=='repeat' and (old:=repeated_choice(q,row)) and old!=letter:return None
    box=crop.to_page(model_normalized_box(data.get('answer_bbox')))
    slot=q['write_box']
    if not box or box[2]-box[0]>.072 or box[3]-box[1]>.067:return None
    cx,cy=center(box)
    if abs(cy-center(slot)[1])>max(.017,(slot[3]-slot[1])*.72):return None
    if not _ink_supported(scan,ref,box):
        box=snap_to_unique_ink(box,q,scan,ref,kind)
    if not box or neighbor_owns(box,q,peers,ink) or not _ink_supported(scan,ref,box):return None
    grade=choice_verdict(q,{'transcription':letter,'uncertain':False})
    if not grade or grade['verdict']=='needs_review':return None
    result={**row,**grade,'raw_transcription':row.get('transcription',''),'transcription':letter,
            'review_read_box':crop.view,'uncertain':False,'is_blank':False,'glyph_expert':'resolved','ink_state':'ink','ink_bbox':box,
            'answer_bbox':box,'final_answer_bbox':box,'position_pending':False,'geometry_review':False,
            'mapping_note':'已按宽裁原图定位保留的选项字母',
            'note':'重复书写同一选项字母' if kind=='repeat' or state=='repeated' else '已在原图确认单个保留选项'}
    for tag in ('crop_suspect','source_location_conflict','candidate_bbox','candidate_source','other_choice_box',
                'model_request_failed','ink_review_reason'):
        result.pop(tag,None)
    place_mark(result,q,paper)
    return result if not review_issue(result) else None


def review_glyphs(config,model,run,questions,templates,paper,record,progress,*,prepared=None,evidence_cache=None,exclude_ids=()):
    from core.dual_review import shared_reviewer
    from core.spending import init_request_runtime

    plan={key:kind for key,kind in glyph_plan(run,questions).items() if key not in exclude_ids}
    if not plan:return run,None
    qs={q['id']:q for q in questions}
    rows=[r for r in run['results'] if r['id'] in plan]
    try:pages=_page_inputs(run,questions,templates,prepared,config,{r.get('page') for r in rows})
    except (ValueError,OSError,cv2.error):pages={}
    by_side={side:{r['id']:{'ink_bbox':r.get('ink_bbox')} for r in run['results'] if r['page']==side}
             for side in pages}
    for side,evidence in (evidence_cache or {}).items():
        if side in by_side:by_side[side].update(evidence)
    from core.pipeline import review_read_floor
    floor_boxes=review_read_floor(run)
    init_request_runtime(config)
    client={**shared_reviewer(config,model),'_system_prompt':SYSTEM_PROMPT,'stream':False}
    def hold(row,status,reason):
        return {**row,'verdict':'needs_review','glyph_expert':status,'reason':reason}
    def one(row):
        key=row['id'];q=qs[key];side=row['page'];kind=plan[key]
        if side not in pages:return hold(row,'missing','缺少已对齐原图'),None,None
        scan,ref,peers=pages[side]
        log=None
        try:
            crop=build_crop(scan,q,floor_boxes.get(key))
            printed=q.get('label') or key.rsplit('-',1)[-1]
            mid=(center(q['write_box'])[1]-crop.view[1])/(crop.view[3]-crop.view[1])
            prompt=(f'目标题印刷小题号 {printed}，作答行中心在图内 y={mid*1000:.0f}/1000，两条淡虚线之间。'
                    '本题合法选项仅为 '+ '/'.join(choice_letters(q))+'。'
                    '如果正常答题位置是一整句，检查同一行在句子两侧另写的独立大字母。'
                    '务必返回本题字母的答案框。')
            raw,log=engine.call_model(dict(client),prompt,[crop.image])
            data=engine.parse_json(raw,log)
            accepted=merge_reading(row,q,peers,by_side[side],scan,ref,crop,data,paper,kind)
            return accepted or hold(row,'ambiguous','宽裁原图仍不足以确认唯一选项和位置'),data,log
        except (ValueError,OSError) as exc:
            if log is not None or isinstance(exc,OSError):
                reason=request_failure_reason('字形复读',exc)
                result=hold(row,'missing',reason)
                mark_request_failed(result,reason)
                return result,None,log
            return hold(row,'missing','未能准备字形复读原图'),None,log
        except cv2.error:
            return hold(row,'missing','原图复读未得到有效结果，可重试'),None,log
    progress(f'大字与混写专家检查 {len(rows)} 道题')
    return run_expert_jobs(config,model,run,rows,one,record,STAGE,'glyph_expert','glyph_review',hold)
