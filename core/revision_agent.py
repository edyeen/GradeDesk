"""Targeted visual review for single-letter answers with competing handwriting."""
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass
from math import ceil, floor, hypot
from threading import RLock

import cv2
import numpy as np

from core import engine
from core.choices import choice_key, choice_verdict, has_choice_rubric, single_letter
from core.geometry import decode, encode
from core.layout import place_mark, review_issue
from core.marks import model_normalized_box, valid_box
from core.model_response import mark_request_failed, request_failure_reason
from core.ownership import center, fraction, neighbor_owns, separate_choice_ink, snap_to_unique_ink
from core.revisions import _ink_supported
from core.spending import SpendingStop,request_stopped

SYSTEM_PROMPT = """你是 GradeDesk 的单选与判断题改写识别专家。只观察这一题的原始像素，独立辨认手写和划改。不能根据题意、印刷选项、参考答案、之前判分或框的颜色猜字母。返回一个 JSON 对象，不输出 Markdown。

绿色 GREEN 框是标准答题区。红色 RED 框是待检查的框外笔迹提示；没有红框时也检查绿色框旁边。框线和标签由软件绘制。印刷括号、题号、横线和邻题手写都不算本题笔迹。先分别辨认两处：clean 表示剩一个清晰且未划掉的字母，crossed_out 表示只有明确被划掉的旧字，blank 表示无本题有效手写，ambiguous 表示多次涂改或不能可靠区分。正常的 A 横杠、B 的笔画、笔锋、表格横线、与字母相邻但没划过它的线，都不能单独证明该字母被划掉。优先辨认可清楚看到的保留字母。绿框内划掉一个字、旁边另写且仍在绿框内时，绿框评为 clean，并框出保留字。

必须返回以下字段：
{"inside_status":"clean|crossed_out|blank|ambiguous","inside_letter":"","outside_status":"clean|crossed_out|blank|ambiguous","outside_letter":"","final_choice":"","final_source":"inside|outside|uncertain","confidence":"high|medium|low","reason":"简短中文说明","final_bbox":null}

只有 clean 的一侧填写单个大写字母，其余侧的字母填空字符串。如果一侧被明确划掉或无作答，另一侧清晰，就选清晰的一侧；两侧清晰且字母相同，可选任一处，优先框内。如果任一侧有歧义、两处不同且都未划掉、或无法确认字母，final_choice 填空，final_source 填 uncertain，confidence 不能为 high。final_bbox 为保留字母本身的紧框，不含划掉的旧字，坐标相对于包含顶部标签的整张输入图归一化为 [x0,y0,x1,y1]。若没有红框，必须给出紧框才可确认一个框外的字母。看不清具体位置才填 null。"""
USER_PROMPT = '请按结构检查图中唯一目标题，区分被划掉的旧字和最后保留的手写选项。'
TF_REWRITE_RULE = ('本题仅有 T/F。重点检查绿色框的旧字是否有明确删除线或涂抹取消。'
                   '明确取消时，即使原字辨不认，也要标 crossed_out；不能仅因字迹难辨、'
                   '被圈住或线条重叠就认定已取消。两处都可能仍有效时保留 ambiguous。')
STATES = frozenset(('clean','crossed_out','blank','ambiguous'))
STAGE = '改写专家'
POOL = ThreadPoolExecutor(max_workers=6,thread_name_prefix='gradedesk-revision')


def pending_revision_ids(run, questions):
    byid = {q['id']: q for q in questions}
    pending = set()
    for row in run.get('results', ()):
        q = byid.get(row['id'], {})
        if (not has_choice_rubric(q) or not valid_box(q.get('write_box'))
            or q.get('native_multi_review') or q.get('native_binding_conflict')
            or any(row.get(k) for k in ('reviewed','teacher_verdict','manual_mark'))
            or row.get('tf_status')=='resolved' or row.get('glyph_expert') or row.get('revision_expert') in ('resolved','ambiguous')):
            continue
        revision = row.get('revision_state') in ('replaced','ambiguous')
        if (valid_box(row.get('other_choice_box'))
            or (revision and (not valid_box(row.get('final_answer_bbox')) or review_issue(row)))):
            pending.add(row['id'])
    return pending


@dataclass(frozen=True)
class ExpertCrop:
    image: dict
    page_size: tuple
    origin: tuple
    canvas_size: tuple
    scale: int
    header: int

    def to_page(self, box):
        if not valid_box(box):return None
        w,h = self.canvas_size
        x,y = self.origin
        pw,ph = self.page_size
        if box[1]*h < self.header:return None
        result = [(x+box[0]*w/self.scale)/pw, (y+(box[1]*h-self.header)/self.scale)/ph,
                  (x+box[2]*w/self.scale)/pw, (y+(box[3]*h-self.header)/self.scale)/ph]
        return result if valid_box(result) else None


def build_crop(scan, q, outside=None, ink=None, read_floor=None):
    """Frame raw handwriting on an annotated copy, in aligned page coordinates."""
    write = q['write_box']
    row_height=write[3]-write[1]
    boxes = [write]
    for box in (outside,ink):
        if valid_box(box) and abs(center(box)[1]-center(write)[1]) <= max(.018,row_height):
            boxes.append(box)
    h,w = scan.shape[:2]
    side_margin=.026 if valid_box(outside) else .062
    x = max(0,floor((min(b[0] for b in boxes)-side_margin)*w))
    y = max(0,floor((min(b[1] for b in boxes)-row_height*.40)*h))
    u = min(w,ceil((max(b[2] for b in boxes)+side_margin)*w))
    v = min(h,ceil((max(b[3] for b in boxes)+row_height*.40)*h))
    if valid_box(read_floor):
        x=min(x,floor(read_floor[0]*w));y=min(y,floor(read_floor[1]*h))
        u=max(u,ceil(read_floor[2]*w));v=max(v,ceil(read_floor[3]*h))
    if u<=x or v<=y or u-x>.64*w or v-y>.18*h:
        raise ValueError('改写范围跨越多个题位，需人工核对')
    scale = 2
    header = 28
    raw = cv2.resize(scan[y:v,x:u],None,fx=scale,fy=scale,interpolation=cv2.INTER_CUBIC)
    canvas = np.full((raw.shape[0]+header,raw.shape[1],3),255,np.uint8)
    canvas[header:] = raw
    for b,color,label,tx in ((write,(0,130,0),'GREEN',5),(outside,(216,15,26),'RED',82)):
        if not valid_box(b):continue
        l,t,r,d = [round(z) for z in ((b[0]*w-x)*scale,(b[1]*h-y)*scale+header,
                                      (b[2]*w-x)*scale,(b[3]*h-y)*scale+header)]
        cv2.rectangle(canvas,(l,t),(r,d),color,2)
        cv2.putText(canvas,label,(tx,19),cv2.FONT_HERSHEY_SIMPLEX,.49,color,2,cv2.LINE_AA)
    return ExpertCrop(encode(canvas,'本题改写原图'),(w,h),(x,y),
                      (canvas.shape[1],canvas.shape[0]),scale,header)


def parse_response(data):
    """Validate all states, including cross-field consistency in select_answer."""
    if not isinstance(data,dict):raise ValueError('改写专家返回格式错误')
    fields=('inside_status','inside_letter','outside_status','outside_letter',
            'final_choice','final_source','confidence','reason')
    if any(not isinstance(data.get(k),str) for k in fields):
        raise ValueError('改写专家缺少必需字段')
    result={k:data[k] for k in fields}
    if (result['confidence'] not in ('high','medium','low')
        or result['final_source'] not in ('inside','outside','uncertain')):
        raise ValueError('改写专家返回了未知选项')
    for side in ('inside','outside'):
        status=result[side+'_status'];letter=result[side+'_letter'].strip()
        if status not in STATES or (status=='clean' and not single_letter(letter)) or (status!='clean' and letter):
            raise ValueError('改写状态与字母不一致')
        result[side+'_letter']=single_letter(letter) or ''
    result['final_choice']=single_letter(result['final_choice']) or ''
    result['final_bbox']=model_normalized_box(data.get('final_bbox'))
    return result


def select_answer(q, data):
    allowed = 'TF' if choice_key(q) in ('T','F') else 'ABCD'
    left,right = data['inside_status'],data['outside_status']
    inside,outside = data['inside_letter'],data['outside_letter']
    letter,source = data['final_choice'],data['final_source']
    if (data['confidence']!='high' or not letter or letter not in allowed or 'ambiguous' in (left,right)
        or any(ch and ch not in allowed for ch in (inside,outside))):return None
    if left=='crossed_out' and right=='clean' and source=='outside' and letter==outside:
        return letter,'outside'
    if left=='clean' and right in ('crossed_out','blank') and source=='inside' and letter==inside:
        return letter,'inside'
    if left==right=='clean' and inside==outside==letter and source in ('inside','outside'):
        return letter,source
    return None


def locate_answer(row,q,peers,ink,scan,ref,crop,data,source,outside):
    write=q['write_box']
    suggested=crop.to_page(data.get('final_bbox'))
    if source=='outside' and valid_box(outside):
        if suggested and fraction(outside,suggested)<.32 and fraction(suggested,outside)<.32:
            # Coordinates are advisory near a uniquely detected red stroke.
            # Never snap from a clearly different row, the green slot or a second glyph.
            ax,ay=center(outside);bx,by=center(suggested)
            close=(hypot(ax-bx,ay-by)<=1.2*(write[2]-write[0])
                   and abs(ay-by)<=max(.009,.65*(write[3]-write[1]))
                   and fraction(suggested,write)<.25)
            unique=separate_choice_ink(q,peers,scan,ref,ink,require_unique=True) if close else None
            if not valid_box(unique) or fraction(outside,unique)<.70:
                return None
        box=outside
    elif source=='outside':
        box=suggested
        if not box or fraction(box,write)>.38:return None
        if not _ink_supported(scan,ref,box):
            box=snap_to_unique_ink(box,q,scan,ref,'wide')
            if not box or fraction(box,write)>.38:return None
    else:
        # A verified retained location says nothing about cancellation of
        # a competing outside stroke. Leave that disagreement for a teacher.
        if valid_box(outside) and data['outside_status'] in ('crossed_out','blank'):return None
        box=suggested if suggested and fraction(suggested,write)>=.68 else None
        if box is None:
            # A single residual box can cover both the crossed and new letters.
            if row.get('revision_state') in ('replaced','ambiguous') and not valid_box(outside):return None
            local=row.get('ink_bbox')
            box=local if valid_box(local) and fraction(local,write)>=.78 else write
    if (not valid_box(box) or box[2]-box[0]>.09 or box[3]-box[1]>.065
        or abs(center(box)[1]-center(write)[1])>max(.016,write[3]-write[1])
        or neighbor_owns(box,q,peers,ink) or not _ink_supported(scan,ref,box)):
        return None
    return box


def _hold(row,state,reason):
    result={**row,'verdict':'needs_review','reviewed':False,'revision_expert':state,
            'reason':reason}
    if not valid_box(result.get('final_answer_bbox')):result['geometry_review']=True
    return result


def fuse(row,q,peers,ink,scan,ref,crop,data,outside,paper):
    outcome=select_answer(q,data)
    if not outcome:return _hold(row,'ambiguous','改写专家未能确认唯一保留的答案，请核对原卷')
    letter,source=outcome
    box=locate_answer(row,q,peers,ink,scan,ref,crop,data,source,outside)
    grade=choice_verdict(q,{'transcription':letter,'uncertain':False})
    if box is None or not grade or grade['verdict']=='needs_review':
        return _hold(row,'ambiguous','改写专家读到了字母，但保留笔迹的位置仍不能确认')
    result={**row,**grade,'transcription':letter,'is_blank':False,'uncertain':False,
            'answer_bbox':box,'ink_bbox':box,'final_answer_bbox':box,'revision_state':'replaced',
            'geometry_review':False,'position_pending':False,'revision_expert':'resolved','ink_state':'ink',
            'mapping_note':'已按改写专家确认的保留笔迹定位'}
    for key in ('other_choice_box','crop_suspect','model_request_failed','source_location_conflict',
                'candidate_bbox','candidate_source','verified_crossed_box','ink_review_reason'):
        result.pop(key,None)
    place_mark(result,q,paper)
    return result if not review_issue(result) else _hold(row,'ambiguous','保留答案的批注位置需人工确认')


def _page_inputs(initial,questions,templates,prepared,config,sides,submission=None):
    from core.ink import ink_reference_page
    from core.image_store import ImageRef,image_fields

    inputs={}
    rebuilt=None
    for side in sides:
        if not isinstance(side,int) or not 1<=side<=len(templates):continue
        reference=ink_reference_page(templates[side-1])
        if reference is None:continue
        peers=[q for q in questions if q['page']==side]
        ref=decode(reference)
        def usable(view,*,saved=False):
            if not view:return None
            page,reg=view
            if not page or not reg or not reg.get('alignment_checked'):return None
            try:
                fields={'image_ref':page} if isinstance(page,ImageRef) else image_fields(page)
                scan=decode(fields)
                frame=reg.get('print_frame')
                if frame and (saved or scan.shape!=ref.shape):
                    matrix=np.asarray(frame.get('homography') or frame['matrix'],dtype=np.float64)
                    warp=cv2.warpPerspective if matrix.shape==(3,3) else cv2.warpAffine
                    scan=warp(scan,matrix,(ref.shape[1],ref.shape[0]),flags=cv2.INTER_LINEAR|cv2.WARP_INVERSE_MAP,
                              borderValue=(255,255,255))
            except (KeyError,TypeError,ValueError,OSError,cv2.error):return None
            return (scan,reg) if scan.shape==ref.shape else None
        view=usable((prepared or {}).get(side)) or usable((
            initial.get('review_pages',{}).get(str(side)),initial.get('registrations',{}).get(str(side))),saved=True)
        if view is None and submission and submission.get('pages'):
            if rebuilt is None:
                from core.scan_alignment import prepare_submission
                try:rebuilt=prepare_submission(templates,submission,questions)
                except (ValueError,OSError,cv2.error):rebuilt={}
            view=usable(rebuilt.get(side))
        if view is None:continue
        scan,_=view
        # Only an aligned question crop is sent; no four-edge masking is needed.
        inputs[side]=(scan,ref,peers)
    return inputs


def review_revisions(config,model,initial,questions,templates,paper,record,progress,*,prepared=None,evidence_cache=None,exclude_ids=(),submission=None):
    plan=pending_revision_ids(initial,questions)-set(exclude_ids)
    if not plan:return initial, None
    from core.dual_review import shared_reviewer
    from core.pipeline import review_read_floor

    bounds=review_read_floor(initial)
    if config.get('_request_lock') is None:config['_request_lock']=RLock()
    client={**shared_reviewer(config,model),'_system_prompt':SYSTEM_PROMPT,'stream':False}
    rows=[row for row in initial['results'] if row['id'] in plan]
    byid={q['id']:q for q in questions}
    try:pages=_page_inputs(initial,questions,templates,prepared,config,{r.get('page') for r in rows},submission)
    except (ValueError,OSError,cv2.error):pages={}
    ink_by_side={side:{r['id']:{'ink_bbox':r.get('ink_bbox')} for r in initial['results'] if r['page']==side}
                 for side in pages}
    for side,evidence in (evidence_cache or {}).items():
        if side in ink_by_side:ink_by_side[side].update(evidence)

    def one(row):
        side=row.get('page')
        if side not in pages:
            return _hold(row,'missing','缺少已对齐的原图供改写专家定位'),None,None
        scan,ref,peers=pages[side];q=byid[row['id']];ink=ink_by_side[side]
        log=None
        try:
            outside=separate_choice_ink(q,peers,scan,ref,ink) if valid_box(row.get('other_choice_box')) else None
            if valid_box(row.get('other_choice_box')) and not outside and row.get('revision_state') not in ('replaced','ambiguous'):
                return _hold(row,'ambiguous','本地未能重现框外笔迹，保留现有疑点'),None,None
            crop=build_crop(scan,q,outside,row.get('ink_bbox') or row.get('all_ink_bbox'),
                            None if outside else bounds.get(row['id']))
            tf=row.get('tf_status')=='pending'
            prompt=USER_PROMPT+('\n'+TF_REWRITE_RULE if tf else '')
            raw,log=engine.call_model(dict(client),prompt,[crop.image])
            data=parse_response(engine.parse_json(raw,log))
            first=data
            same_active=(data['inside_status']==data['outside_status']=='clean'
                         and data['inside_letter']==data['outside_letter']==data['final_choice'])
            uncertain_cancel=(data['inside_status']=='ambiguous' and data['outside_status']=='clean'
                              and data['final_source']=='outside' and data['final_choice']==data['outside_letter'])
            if tf and valid_box(outside) and data['confidence']=='high' and (same_active or uncertain_cancel):
                from core.dual_review import endpoint_identity
                from core.tf_reader import strong_tf_model,tf_models

                alternate=next((route for route in tf_models(config) if route and strong_tf_model(route)
                               and endpoint_identity(route)!=endpoint_identity(model)),None)
                if alternate:
                    checked={**shared_reviewer(config,alternate),'_system_prompt':SYSTEM_PROMPT,'stream':False}
                    try:
                        raw,rec=engine.call_model(checked,prompt+'\n独立复查绿框是否明确划掉；如仍保留，分别识别两处。',[crop.image])
                        with config['_request_lock']:
                            record({**rec,'stage':'判断题判定划除','model_role':'review'})
                        seen=parse_response(engine.parse_json(raw,rec))
                        if (seen['inside_status']=='crossed_out'
                            and select_answer(q,seen)==(data['final_choice'],'outside')):
                            data=seen
                        elif (same_active and seen['confidence']=='high'
                              and seen['inside_status']==seen['outside_status']=='clean'
                              and seen['inside_letter']==seen['outside_letter']==data['final_choice']):
                            # Both readers see the same surviving letter twice.
                            # Prefer the local red box and verify it in isolation.
                            data={**seen,'final_source':'outside','final_choice':data['final_choice'],'final_bbox':None}
                    except (ValueError,OSError,SpendingStop):
                        pass
                if data is first:
                    return _hold(row,'ambiguous','框外有清晰字母，框内旧答是否划除仍待确认'),first,log
            result=fuse(row,q,peers,ink,scan,ref,crop,data,outside,paper)
            if data is not first:result['tf_revision_first']=first
            if tf and result.get('revision_expert')=='resolved':
                from core.tf_reader import verify_revised_tf
                result=verify_revised_tf(config,model,scan,q,row,result,record) or _hold(
                    row,'ambiguous','已找到保留笔迹，但判断字母的横竖结构仍不清楚')
            frame=((prepared or {}).get(side,(None,{}))[1] or {}).get('print_frame') or initial.get(
                'registrations',{}).get(str(side),{}).get('print_frame')
            if frame and result.get('revision_expert')=='resolved':
                from core.print_geometry import physical_box
                box=physical_box(result['final_answer_bbox'],frame)
                if not valid_box(box):
                    return _hold(row,'ambiguous','保留笔迹超出实际纸面，需确认批注位置'),data,log
                mark_q={**q,**{key:physical_box(q.get(key),frame) for key in
                               ('write_box','number_bbox','prompt_bbox','choice_slot_box')}}
                result.update(answer_bbox=box,ink_bbox=box,final_answer_bbox=box)
                place_mark(result,mark_q,paper)
            return result,data,log
        except (ValueError,OSError) as exc:
            if log is not None or isinstance(exc,OSError):
                reason=request_failure_reason('改写复读',exc)
                result=_hold(row,'missing',reason)
                mark_request_failed(result,reason)
                return result,None,log
            return _hold(row,'missing','未能准备改写复读原图'),None,log
        except cv2.error:
            return _hold(row,'missing','改写专家未取得可用结果，可继续复读'),None,log

    progress(f'改写专家核对 {len(rows)} 道有改写或框外笔迹的题')
    return run_expert_jobs(config,model,initial,rows,one,record,STAGE,'revision_expert','revision_review',_hold)


def run_expert_jobs(config,model,initial,rows,one,record,stage,status_field,audit_field,hold):
    from core.dual_review import model_info

    max_workers=max(1,min(6,int(config.get('revision_max_workers',6))))
    iterator=iter(rows)
    pending={}
    updated={}
    audits=dict(initial.get(audit_field,{}))
    error=None
    while True:
        while len(pending)<max_workers and not request_stopped(config):
            row=next(iterator,None)
            if row is None:break
            pending[POOL.submit(one,row)]=row
        if not pending:break
        done,_=wait(pending,return_when=FIRST_COMPLETED)
        for future in done:
            original=pending.pop(future);key=original['id']
            try:result,data,log=future.result()
            except SpendingStop as exc:
                error=str(exc);continue
            if log is not None:record({**log,'model_role':'review','stage':stage})
            updated[key]=result
            audits[key]={'model':model_info(model),'state':result[status_field],'response':data}
    for row in rows:
        if row['id'] not in updated:
            updated[row['id']]=hold(row,'missing','已达到请求或用量上限，改写专家尚未处理')
            error=error or '已达到请求或用量上限，改写专家尚未处理部分题目'
    return {**initial,'results':[updated.get(r['id'],r) for r in initial['results']],
            audit_field:audits}, {'attempted':len(rows),'resolved':sum(r[status_field]=='resolved' for r in updated.values()),
                                        'error':error}
