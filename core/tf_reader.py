"""Read T/F from the original scan and verify the reported pen strokes."""
from concurrent.futures import ThreadPoolExecutor
import json
from math import radians,tan
import re

import cv2
import numpy as np

from core import engine
from core.choices import single_letter
from core.dual_review import endpoint_identity, shared_reviewer
from core.glyph_rescue_agent import build_crop
from core.layout import place_mark
from core.marks import model_normalized_box, valid_box
from core.ownership import center, fraction, neighbor_owns
from core.pipeline import extend_review_crop, request_reading
from core.print_geometry import physical_box
from core.revisions import _ink_supported
from core.spending import SpendingStop, forget_response, init_request_runtime
from core.model_response import mark_request_failed, request_failure_reason


TF_READER_VERSION = 118

PROMPT = """只识别 T/F 判断题保留下来的手写字母。这次只给一张图，只返回该题。坐标原点是这张图的左上角。
只读取绿色框内及紧邻框线的手写字母。忽略绿色框外已经淡化的上下邻行，追踪绿框里字母自己的主竖线。
忽略从上一题延伸进来的竖尾、左右印刷括号、印刷文字和被划掉的笔迹。
先沿主竖线找实连的横笔，字母倾斜或竖笔出头时也按真实连接关系观察。
T 有一条跨越主竖线左右的顶横，F 有两条只向右伸的横笔，短横同样计数。
如果同时有两个保留答案、叠写难辨、只有上行尾笔或笔画不清，letter 填 uncertain，ambiguous 填 true。
只输出 JSON：{"items":[{"id":"题目ID","horizontal_bar_count":0,"bar_side":"both_sides|right_only|unclear",
"letter":"T|F|uncertain","confidence":"high|medium|low","ambiguous":false,"reason":"说明笔画或歧义",
"answer_bbox":null,"is_blank":false}]}。count 只能为整数 0、1 或 2。answer_bbox 紧框本题最终字母，
以本张图为基准给 0–1000 整数 [左,上,右,下]，看不清填 null。只有确认本行没有有效手写作答时，is_blank 才填 true。不要根据题意猜字母。"""


_DESCRIBED_LETTER=re.compile(
    r'(?:符合|构成|应为|最终(?:字母)?(?:为|是)|判(?:定|断)?为)\s*[“"\x27]?([TF])(?=[^A-Za-z]|$)',re.I)


def described_tf_letter(reading):
    letters={match.upper() for match in _DESCRIBED_LETTER.findall(str(reading.get('reason') or ''))}
    return next(iter(letters)) if len(letters)==1 else None


def morphology_letter(reading):
    if (not isinstance(reading,dict) or reading.get('confidence')!='high'
        or reading.get('ambiguous') is True or reading.get('is_blank') is True):
        return None
    count = reading.get('horizontal_bar_count')
    if type(count) is not int:
        return None
    signature = (count, reading.get('bar_side'))
    letter = next((key for shape, key in (((1, 'both_sides'), 'T'), ((2, 'right_only'), 'F'))
                   if shape == signature), None)
    return letter if letter==reading.get('letter') and described_tf_letter(reading) in (None,letter) else None


def has_previous_tail(scan, ref, slot):
    h, w = scan.shape[:2]
    x, y, u, v = slot
    height = max(1, round((v-y)*h))
    top = max(0, round(y*h)-height)
    line = round(y*h)-top
    left, right = round(max(0, x-.007)*w), round(min(1, u+.007)*w)
    mask = scan[top:min(h, top+line+height), left:right].min(axis=2)
    if not line or not mask.size:
        return False
    ink = mask < 180
    if ref is not None and ref.shape == scan.shape:
        print_only = ref[top:top+mask.shape[0],left:right].min(axis=2)
        ink &= cv2.erode(print_only, np.ones((3,3),np.uint8)).astype(np.int16)-mask > 25
    # A previous T can have a broad crossbar and a very slim tail. Follow
    # vertical strokes independently of that crossbar on the local mask.
    stems = cv2.morphologyEx(ink.astype(np.uint8),cv2.MORPH_OPEN,
                             np.ones((max(3,round(height*.16)),1),np.uint8))
    _, _, stats, _ = cv2.connectedComponentsWithStats(stems, connectivity=8)
    return any(t <= line-max(3, .35*height) and t+hh >= line-max(1, .10*height)
               and hh >= 2.4*ww and area >= 5 for _,t,ww,hh,area in stats[1:])


def high_risk(scan, ref, question, evidence):
    box = evidence.get('ink_bbox')
    if valid_box(box):
        h, w = scan.shape[:2]
        if (box[2]-box[0])*w < .35*(box[3]-box[1])*h:
            return True
    return has_previous_tail(scan, ref, question['write_box'])


TF_POOL = ThreadPoolExecutor(max_workers=8,thread_name_prefix='gradedesk-tf')


def _read(config, q, crop, record, *, check=False, focus=None, arbitration=False):
    key=q['id']
    prompt=f'唯一目标题 ID：{json.dumps(key,ensure_ascii=False)}。只读绿色框内及紧邻框线的笔画。'
    if check:
        prompt+='\n独立复读。排除上行尾笔，检查短横确实接到本题竖线。'
    if arbitration:
        prompt+='\n这是独立仲裁。依据绿色框内的笔画判断，不猜测；含两个未划掉的字母须标歧义。'
    if focus:
        prompt+=f'\n保留笔迹中心在 x={focus[0]:.0f}, y={focus[1]:.0f}（0–1000）。只读该绿色框。'
    stage='判断题字形仲裁' if arbitration else '判断题字形复读' if check else '判断题字形识别'
    raw,log=request_reading({**config,'_system_prompt':PROMPT,'stream':False},prompt,[crop.image],stage,record)
    try:
        items=engine.parse_json(raw,log).get('items')
        if (isinstance(items,list) and len(items)==1 and isinstance(items[0],dict)
            and items[0].get('id')==key and items[0].get('letter') in ('T','F','uncertain')):
            if log.get('fallback_model'):
                return {**items[0],'_official_fallback_model':log['fallback_model']}
            return items[0]
        raise ValueError('判断题返回题号或字母格式异常')
    except ValueError:
        if log.get('cache_key'):
            forget_response(config,log['cache_key'])
        raise


def _model_option(config,name):
    chosen=config.get(name)
    if isinstance(chosen,dict):
        return chosen
    if chosen:
        return {k:config[k] for k in ('url','key','provider','timeout_seconds') if k in config}|{'model':chosen}
    return None


def tf_models(config):
    """Choose distinct configured routes, keeping a shared request budget."""
    preferred=_model_option(config,'tf_primary_model')
    priority=(preferred,config.get('_tie_breaker'),config.get('_tf_reviewer'),config)
    primary=next((model for model in priority if model),config)
    secondary_priority=(_model_option(config,'tf_secondary_model'),*priority)
    second=next((model for model in secondary_priority if model and
                 endpoint_identity(model)!=endpoint_identity(primary)),None)
    candidate=_model_option(config,'tf_arbiter_model')
    identities={endpoint_identity(model) for model in (primary,second) if model}
    third=candidate if candidate and endpoint_identity(candidate) not in identities else None
    return primary,second,third


def strong_tf_model(model):
    if not model:return False
    if 'tf_strong' in model:return bool(model['tf_strong'])
    name=model.get('model','').lower()
    return bool(re.search(r'max|plus|terra|opus|sonnet|pro|vision-strong',name))


def _focused_crop(scan,q,floor=None,*,focus=None):
    return build_crop(scan,q,floor,scale=1.5,focus_box=focus or q['write_box'],isolate_focus=bool(focus))


def verify_revised_tf(config, model, scan, q, row, revised, record):
    """Read the retained glyph with the green frame moved to its verified local box."""
    box=revised['final_answer_bbox']
    crop=_focused_crop(scan,q,extend_review_crop(box,q,row.get('read_box'),row.get('other_choice_box')),focus=box)
    focus=[(center(box)[i]-crop.view[i])*1000/(crop.view[i+2]-crop.view[i]) for i in range(2)]
    routes=tf_models(config)
    independent=next((route for route in routes if route and endpoint_identity(route)!=endpoint_identity(model)
                      and strong_tf_model(route)),model)
    data=_read(shared_reviewer(config,independent),q,crop,record,check=True,focus=focus)
    glyph=morphology_letter(data)
    located=crop.to_page(model_normalized_box(data.get('answer_bbox')))
    if valid_box(located) and not (fraction(located,box)>=.25 or fraction(box,located)>=.25):
        return None
    if not glyph or ambiguous_tf(data) or glyph!=revised.get('transcription'):
        return None
    return {**revised,'tf_status':'resolved','tf_revision_verification':data,
            'tf_revision_model':independent.get('model'),'review_read_box':crop.view}


def _in_row(box, slot):
    if not valid_box(box) or not valid_box(slot):
        return False
    x,y=center(box)
    return (slot[0]-.009 <= x <= slot[2]+.009
            and abs(y-center(slot)[1])<=max(.012,.60*(slot[3]-slot[1])))


def local_anchor(q,evidence,paper):
    box=evidence.get('ink_bbox')
    slot=q.get('choice_slot_box') or q.get('write_box')
    if (evidence.get('ink_state')=='ink' and _in_row(box,slot)
        and (box[2]-box[0])*paper[0]<=14 and (box[3]-box[1])*paper[1]<=15):
        return box
    return None


def _f_stem_boxes(mask):
    """Find right-only bars after aligning the candidate stem vertically."""
    stem_length=max(11,round(mask.shape[0]*.49))
    stems=cv2.morphologyEx(mask,cv2.MORPH_OPEN,np.ones((stem_length,1),np.uint8))
    _,_,candidates,_=cv2.connectedComponentsWithStats(stems,connectivity=8)
    results=[]
    for sx,sy,sw,sh,area in candidates[1:]:
        if sh<stem_length or sh<3*sw:
            continue
        active={}
        min_bar=max(4,round(sh*.17))
        gap=max(3,round(sh*.18))
        for i in range(max(0,sy-round(.26*sh)),min(len(mask),sy+round(.76*sh)+1)):
            occupied=np.flatnonzero(mask[i])
            right=occupied[occupied>=sx+sw]
            if len(right)<min_bar:
                continue
            # A pen lift can leave a small gap next to the stem.
            if right[0]>sx+sw+gap or len(right)<.60*(right[-1]-right[0]+1):
                continue
            left=occupied[occupied<sx-1]
            if len(left)>=3 and sx-left[0]>=.55*(right[-1]-sx+1):
                continue
            active[i]=right[-1]
        bands=[]
        for i,last in active.items():
            if not bands or i>bands[-1][-1][0]+1:bands.append([])
            bands[-1].append((i,last))
        bars=[band for band in bands if len(band)>=2]
        if len(bars)!=2:
            continue
        first,second=bars
        distance=second[0][0]-first[0][0]
        if first[0][0]>sy+.26*sh or not .14*sh<=distance<=.72*sh:
            continue
        right=max(last for band in bars for _,last in band)
        yt=min(sy,first[0][0]);yb=max(sy+sh,second[-1][0]+1)
        remainder=mask.copy()
        remainder[max(0,yt-2):yb+2,max(0,sx-3):right+3]=0
        _,_,other,_=cv2.connectedComponentsWithStats(remainder,connectivity=8)
        if any(t<yb and t+height>yt and height>=.40*sh and area>=max(10,.12*mask.sum())
               for _,t,_,height,area in other[1:]):
            continue
        results.append((sx-2,yt-1,right+2,yb+1))
    return results


def local_f_strokes(scan,ref,q,evidence):
    """Locate one upright or leaning stem with two separate right-only bars."""
    slot=q.get('choice_slot_box') or q.get('write_box')
    if scan is None or ref is None or scan.shape!=ref.shape or not valid_box(slot) or evidence.get('ink_state')!='ink':
        return None
    h,w=scan.shape[:2]
    l,t,r,b=slot
    inset=.14*(r-l)
    x,u=round((l+inset)*w),round((r-inset)*w)
    thickness=b-t
    y,v=round((t+.04*thickness)*h),min(h,round((b+.24*thickness)*h))
    if u-x<12 or v-y<16:
        return None
    src=scan[y:v,x:u].min(axis=2)
    print_only=ref[y:v,x:u].min(axis=2)
    mask=((cv2.erode(print_only,np.ones((3,3),np.uint8)).astype(np.int16)-src>29)&(src<200)).astype(np.uint8)
    height,width=mask.shape
    mid=(height-1)/2
    pad=round(.31*height)+2
    boxes=[]
    for angle in (0,-6,6,-12,12,-15,15):
        slope=tan(radians(angle))
        # Follow sx(y) = sx(mid) + slope * (y-mid) by straightening each row.
        shift=pad+slope*mid if angle else 0
        straight=mask if not angle else cv2.warpAffine(
            mask,np.float32([[1,-slope,shift],[0,1,0]]),(width+2*pad,height),
            flags=cv2.INTER_NEAREST,borderMode=cv2.BORDER_CONSTANT)
        for left,top,right,bottom in _f_stem_boxes(straight):
            ends=(slope*top-shift,slope*bottom-shift)
            box=[max(0,(x+left+min(ends))/w),max(0,(y+top)/h),
                 min(1,(x+right+max(ends))/w),min(1,(y+bottom)/h)]
            if not valid_box(box):
                continue
            if not any(min(fraction(box,other),fraction(other,box))>=.50 for other in boxes):
                boxes.append(box)
        if not angle and boxes:
            break  # Preserve the upright path and its existing ambiguity checks.
    return [float(v) for v in boxes[0]] if len(boxes)==1 else None


def tf_needs_reread(q,evidence,primary,scan,ref,crop,outside):
    if valid_box(outside):
        return False
    model_box = crop.to_page(model_normalized_box(primary.get('answer_bbox')))
    local = evidence
    if valid_box(model_box) and not valid_box(local.get('ink_bbox')):
        local = {**local,'ink_bbox':model_box}
    blank = primary.get('is_blank') is True and local.get('ink_state')=='no_ink' and not valid_box(model_box)
    return high_risk(scan,ref,q,local) or (not blank and not morphology_letter(primary))


def ambiguous_tf(reading):
    if reading.get('ambiguous') is True or reading.get('status') in ('ambiguous','conflict','overwritten'):
        return True
    reason=str(reading.get('reason') or '')
    return bool(re.search(r'无法(?:区分|判断).{0,12}(?:两个|两处|叠写)|两个.{0,15}(?:都未|未划掉)|叠写难辨|涂改混乱|two uncrossed',reason,re.I))


def contradictory_tf(reading):
    return (reading.get('letter') in ('T','F') and type(reading.get('horizontal_bar_count')) is int
            and reading.get('bar_side') in ('both_sides','right_only')
            and (reading['horizontal_bar_count'],reading['bar_side']) !=
                ((1,'both_sides') if reading['letter']=='T' else (2,'right_only')))


def fuse_tf_readings(q,evidence,primary,checked,scan,ref,crop,outside,recheck,paper,*,frame=None,failed=False,
                     peers=(),ink=None,primary_strong=False,checked_strong=False,risk=False,arbitrated=None,models=None,
                     local_f=None,arbitration_required=False):
    key=q['id']
    letter=morphology_letter(primary)
    ink_fields=('ink_bbox','ink_state','ink_core_fraction','ink_review_reason','ink_recovered','all_ink_bbox')
    row={k:evidence[k] for k in ink_fields if k in evidence}
    row.update(id=key,label=q['label'],page=q['page'],read_box=crop.view if crop else None,
               transcription=letter or '',is_blank=False,reviewed=False,uncertain=True,
               verdict='needs_review',tf_status='pending',geometry_review=True,
               reason='判断题字形或归属未确认，请核对原图',tf_reading=primary,tf_second=checked,
               tf_reader_version=TF_READER_VERSION)
    if models:row['tf_models']=models
    if arbitrated:row['tf_arbitration']=arbitrated
    if failed:row['model_request_failed']=True
    if recheck and crop:row.update(tf_recheck=True,review_read_box=crop.view)
    model_box=crop.to_page(model_normalized_box(primary.get('answer_bbox'))) if crop else None
    box=local_anchor(q,evidence,paper)
    if box and neighbor_owns(box,q,peers,ink or {}):
        box=None
    local=bool(box)
    if not local and crop and scan is not None:
        if (_in_row(model_box,q['write_box']) and _ink_supported(scan,ref,model_box)
            and not neighbor_owns(model_box,q,peers,ink or {})):
            box=model_box
    second_letter=morphology_letter(checked)
    conflict=bool(letter and second_letter and letter!=second_letter)
    ambiguity=ambiguous_tf(primary) or ambiguous_tf(checked)
    confirmed=bool(letter and not ambiguity)
    if recheck:
        confirmed=bool(letter and letter==second_letter and not ambiguity)
        if confirmed and not local:
            other=crop.to_page(model_normalized_box(checked.get('answer_bbox'))) if crop else None
            confirmed=bool(valid_box(box) and valid_box(other)
                           and fraction(other,box)>=.50 and fraction(box,other)>=.35)
        if conflict and local and not ambiguity and arbitrated and not ambiguous_tf(arbitrated):
            decided=morphology_letter(arbitrated)
            if decided in (letter,second_letter):
                confirmed=True
                letter=decided
                row['tf_decision']='arbitration'
        elif (not letter and second_letter and checked_strong and not primary_strong and local
              and primary.get('is_blank') is not True and not ambiguity and (not risk or contradictory_tf(primary))):
            confirmed=True
            letter=second_letter
            row['tf_decision']='strong_second'
    if valid_box(local_f) and not valid_box(outside):
        row['tf_local_f_box']=local_f
        if primary.get('letter')=='T':
            needs_arbitration=arbitration_required or arbitrated is not None
            arbitration_ok=(not needs_arbitration or (arbitrated and not ambiguous_tf(arbitrated)
                                                     and morphology_letter(arbitrated)=='F'))
            confirmed=bool(recheck and not ambiguity and second_letter=='F' and local
                           and checked_strong and arbitration_ok)
            if confirmed:
                letter='F'
                row['tf_decision']='local_f_and_independent_read'
            else:
                row.pop('tf_decision',None)
                row['reason']='本地笔迹有两条右横，和模型的 T 不一致，请核对 F'
    if valid_box(outside):
        row.update(other_choice_box=outside,reason='框内外都有笔迹，请确认保留的字母')
    elif (not recheck and primary.get('is_blank') is True and primary.get('ambiguous') is not True
          and not ambiguity and row.get('ink_state')=='no_ink' and not valid_box(model_box)):
        row.update(verdict='incorrect',reason='原图和本地墨迹均确认本题未作答',
                   tf_status='resolved',is_blank=True,uncertain=False,geometry_review=False)
    elif confirmed and valid_box(box):
        verdict='correct' if letter==single_letter(q['answer']) else 'incorrect'
        row.update(verdict=verdict,reason=f'按笔画结构确认保留的字母为 {letter}',
                   tf_status='resolved',uncertain=False,transcription=letter,answer_bbox=box,ink_bbox=box,
                   ink_state='ink',geometry_review=False,
                   tf_anchor='local' if local else 'model_confirmed_by_ink')
    elif recheck and 'tf_local_f_box' not in row:
        row['reason']=('判断题两次高置信读数冲突，请核对原图' if conflict else
                       '判断题的独立读数未确认同一个字母，请核对原图')
    mark_q=q
    if frame is not None:
        mark_q={**q,**{k:physical_box(q.get(k),frame) for k in
                ('write_box','number_bbox','prompt_bbox','choice_slot_box')}}
        for k in ('answer_bbox','ink_bbox'):
            if valid_box(row.get(k)):row[k]=physical_box(row[k],frame)
    return place_mark(row,mark_q,paper)


def grade_tf_group(config, questions, scan, ref, ink, competing, paper, record, *, frame=None,floors=None,peers=()):
    init_request_runtime(config)
    primary_route,second_route,third_route=tf_models(config)
    first_client=shared_reviewer(config,primary_route)
    second_client=shared_reviewer(config,second_route) if second_route else None
    third_client=shared_reviewer(config,third_route) if third_route else None

    def emit(log):
        with config['_request_lock']:record(log)

    def actual(route,reading):
        if route and reading.get('_official_fallback_model'):
            return route.get('_review_fallback',route)
        return route

    def one(q):
        key=q['id']
        evidence=ink.get(key,{})
        outside=competing.get(key)
        crop=None
        primary={};checked={};arb=None;recheck=False;risk=False;failed=False;local_f=None
        arbitration_required=False
        failure=None
        if scan is not None and valid_box(q.get('write_box')) and not (
            q.get('native_multi_review') or q.get('native_binding_conflict')):
            try:
                floor=extend_review_crop(evidence.get('ink_bbox'),q,(floors or {}).get(key),outside)
                crop=_focused_crop(scan,q,floor)
                if not valid_box(outside):
                    primary=_read(first_client,q,crop,emit)
                    recheck=tf_needs_reread(q,evidence,primary,scan,ref,crop,outside)
                    risk=high_risk(scan,ref,q,evidence)
                    second_crop=crop
                    if primary.get('letter')=='T':
                        local_f=local_f_strokes(scan,ref,q,evidence)
                        if local_f:
                            recheck=True
                            second_crop=_focused_crop(scan,q,floor,focus=local_f)
                    if recheck and second_client:
                        checked=_read(second_client,q,second_crop,emit,check=True)
                        if checked and endpoint_identity(actual(second_route,checked))==endpoint_identity(actual(primary_route,primary)):
                            checked={}
                    a=morphology_letter(primary);b=morphology_letter(checked)
                    if (a and b and a!=b and third_client and local_anchor(q,evidence,paper)
                        and not ambiguous_tf(primary) and not ambiguous_tf(checked)):
                        arbitration_required=True
                        arb=_read(third_client,q,second_crop if local_f else crop,emit,check=True,arbitration=True)
                        used={endpoint_identity(actual(primary_route,primary)),endpoint_identity(actual(second_route,checked))}
                        if arb and endpoint_identity(actual(third_route,arb)) in used:arb={}
                    failed=not primary or (recheck and bool(second_client) and not checked)
            except cv2.error:
                pass
            except (ValueError,OSError,SpendingStop) as exc:
                failed=True
                stage='判断题仲裁' if arbitration_required else '判断题复读' if primary else '判断题识别'
                failure=request_failure_reason(stage,exc)
        row=fuse_tf_readings(q,evidence,primary,checked,scan,ref,crop,outside,recheck,paper,
                                frame=frame,failed=failed,peers=peers,ink=ink,arbitrated=arb,risk=risk,
                                primary_strong=strong_tf_model(actual(primary_route,primary)),
                                checked_strong=strong_tf_model(actual(second_route,checked)),
                                local_f=local_f,arbitration_required=arbitration_required,models={key:route.get('model') for key,route in
                                        (('primary',actual(primary_route,primary)),('second',actual(second_route,checked)),
                                         ('arbitration',actual(third_route,arb or {}))) if route})
        if failed:
            mark_request_failed(row,failure or '判断题独立复读未完成，请教师核对')
            row['tf_status']='pending'
        return row

    # Separate from the group executor, whose workers may be waiting here.
    return list(TF_POOL.map(one,questions))
