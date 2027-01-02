"""应用题单题裁图内的末行放大，始终保留原图和原坐标。"""
import re
import cv2
import numpy as np


def last_line(pixels):
    """只放大分行清楚的短行。上下相接、分栏和跨边笔迹不单独截断。"""
    h,w=pixels.shape[:2]
    if h<100 or w<180 or w<2*h:
        return
    gray=cv2.cvtColor(pixels,cv2.COLOR_RGB2GRAY) if pixels.ndim==3 else pixels
    mask=gray<165
    active=mask.sum(axis=1)>=max(3,round(w*.0016))
    bands=np.flatnonzero(np.diff(np.r_[0,active,0])).reshape(-1,2)
    bands=[(int(t),int(b)) for t,b in bands if b-t>=.04*h]
    if len(bands)<3:
        return
    top,bottom=bands[-1]
    gap=top-bands[-2][1]
    height=bottom-top
    if (top<.45*h or bottom>h-.018*h or gap<max(3,.12*height)
            or not .06*h<=height<=.29*h):
        return
    columns=np.flatnonzero(mask[top:bottom].sum(axis=0)>1)
    if not len(columns) or columns[0]<.02*w or columns[-1]>.98*w:
        return
    length=columns[-1]-columns[0]+1
    if not 1.5*height<=length<=min(w*.55,10*height) or np.diff(columns).max()>.75*height:
        return
    pad=max(3,round(height*.23))
    excerpt=pixels[top-min(pad,gap//2):bottom+pad,max(0,columns[0]-pad):columns[-1]+pad+1]
    scale=min(3,174/excerpt.shape[0],880/excerpt.shape[1])
    if scale>1:
        return cv2.resize(excerpt,None,fx=scale,fy=scale,interpolation=cv2.INTER_CUBIC)
    return excerpt


def append_details(images,details,ids):
    from core.geometry import encode
    # 不按截断列表挑选题目。超出请求图片上限时整组仍只发原裁图。
    if not details or len(details)+len(images)>8:
        return images,''
    extra=[]
    for key,pixels in details.items():
        if key not in ids:
            continue
        excerpt=encode(pixels,'末行局部')
        excerpt['tag']='末行放大（同一题的局部，不是新题） ID '+key
        extra.append(excerpt)
    if not extra:
        return images,''
    prompt=('\n末尾另附同题末行放大图。先逐位读放大图中的实写数，填入对应题的 last_line 字段，再对照完整裁图逐行转录。'
            '即使与算式计算结果不同也必须照抄。若放大图不是完整有效的结果行，last_line 留空。'
            '严禁使用放大图的坐标，所有位置只相对原题裁图。')
    return images+extra,prompt


def compare_detail(reading):
    """实读互相矛盾时交由教师判断，绝不按应得值覆盖、修正学生原答。"""
    def final(text):
        if not isinstance(text,str) or not text.strip():
            return
        match=re.fullmatch(r'[=＝]?\s*([+−-]?\d+(?:[./]\d+)?%?)\s*[（(]?[a-zA-Z一-龥]{0,5}[）)]?[。.]?',
                           text.strip().splitlines()[-1])
        return match[1].replace('−','-') if match else _result(text)
    zoom=final(reading.get('last_line'))
    written=final(reading.get('transcription'))
    if zoom and ((written and zoom!=written) or reading.get('is_blank')):
        note='末行放大图与整题读数不一致，请按原笔迹核对。'
        reading.update(uncertain=True,is_blank=False,note=note,math_read_conflict=note)


_NUMBER=r'[+−-]?[0-9]{1,12}(?:[./][0-9]{1,10})?%?'
_INDEPENDENT=('每张图片都是独立的手写片段。逐图抄写，不做计算，不要纠正错数，不要比较不同图片。忽略印刷题干。'
              '写有等号或约等号的图，抄最后一个等号或约等号右边写出的数字。左边有算式或只有等号都照抄右边。'
              '只见答句时，抄答句中唯一的手写数值。保留小数点、百分号和负号，去掉单位。'
              '某张图看不清、没有结果或同图内算式与答句结果矛盾时，仅该项填空字符串。'
              '按图片编号顺序返回 JSON 对象，readings 是字符串数组，每图一项。')


def _result(text):
    """只读末行算式或有明确数值的答句。核对的是实写字形，并不判定近似值的精度。"""
    if not isinstance(text,str) or not text.strip():
        return
    line=text.strip().splitlines()[-1].replace('％','%')
    if len(line)>380:
        return
    if re.search(r'答[：:]',line):
        # 数值答句还须与紧邻的末步一致。多问、区间、年份和含其他数量的答句不猜。
        clause=re.split(r'答[：:]',line)
        if len(clause)==2 and text.count('答')==1 and not re.search('约|至少|至多|超过|不足|低于|高于|介于',clause[1]):
            answer=re.fullmatch(r'\s*[一-龥]{0,22}\s*([+−-]?[0-9]{1,10}(?:\.[0-9]{1,8})?)\s*%[。.！!]?',clause[1])
            if answer:
                return answer[1].replace('−','-')+'%'
            previous=(text.strip().splitlines()[:-1]+[clause[0]])[-2:]
            step=next((s.strip() for s in reversed(previous) if s.strip()),'')
            answer=re.fullmatch(r'\s*[一-龥]{0,22}\s*([+−-]?[0-9]{1,10}(?:\.[0-9]{1,8})?)'
                                r'\s*[a-zA-Z一-龥]{0,5}[。.！!]?',clause[1])
            if answer and len(step)<=380 and not re.search('[；;，,]',step):
                value=answer[1].replace('−','-')
                if re.search(r'[=＝≈]\s*'+re.escape(value)+r'\s*[（(]?\s*[a-zA-Z一-龥]{0,5}\s*[）)]?[。.]?$',
                             step.replace('−','-')):
                    return value
        return
    if re.search('[；;，,]',line):
        return
    m=re.search(r'[=＝≈]\s*('+_NUMBER+r')\s*[（(]?\s*[a-zA-Z一-龥]{0,5}\s*[）)]?[。.]?$',line)
    if m:
        return m[1].replace('−','-')


def _audit_rows(run,side,by_id):
    from core.marks import valid_box
    for row in run.get('results',[]):
        q=by_id.get(row.get('id'),{})
        if (q.get('page')!=side or q.get('layout_source')!='math_problem'
                or q.get('_grading_preset')!='数学 v1.2' or q.get('omr_boxes')
                or any(row.get(k) for k in ('teacher_verdict','teacher_transcription','is_blank',
                                            'model_request_failed','revision_state','crop_suspect'))):
            continue
        value=_result(row.get('transcription'))
        area=q.get('write_box')
        if value is not None and valid_box(area) and area[3]-area[1]<=.32:
            yield row,area,value


def _tail(a,area,q,row,value):
    """双栏题的末行可能压在下一题的印刷行上。仅复查同栏底部，绝不延至下一题作答区。"""
    from core.marks import valid_box
    x,y,u,v=area
    h,w=a.shape[:2]
    text=row.get('transcription','').replace('＝','=')
    if not (.23<u-x<=.55 and .06<=v-y<=.23
            and (value.endswith('%') or '≈' in text)
            and len(re.findall('[=≈]',text))>=2):
        return
    read=q.get('read_region')
    end=min(v+.019,read[3]) if valid_box(read) and read[3]>v else v
    patch=a[round((y+.67*(v-y))*h):round(end*h),round(x*w):round(u*w)]
    if min(patch.shape[:2])<40 or not np.any(patch<145):
        return
    factor=min(2.,980/patch.shape[1],280/patch.shape[0])
    return cv2.resize(patch,None,fx=factor,fy=factor,interpolation=cv2.INTER_CUBIC)


def hold(row,reason):
    row.update(math_read_conflict=reason,reason=reason,verdict='needs_review',
               reviewed=False,uncertain=True)
    for key in ('auto_approved','score_ratio','math_read_verified'):
        row.pop(key,None)


def preserve_conflicts(old,new):
    """普通续批、改用快批或恢复初判票不能消除已发现的读数冲突。"""
    # 仅改参考答案的重批也会标记 region_stale，但读取的仍是同一处笔迹。
    pending={r['id']:r['math_read_conflict'] for r in old if r.get('math_read_conflict')
             and not r.get('teacher_verdict') and (not r.get('region_stale') or r.get('answer_stale'))}
    for row in new:
        if row.get('teacher_verdict'):
            continue
        # 改转录不等同于确认判分。只有本次重新独读且读数一致，才可解除历史冲突。
        if row.get('math_read_verified') and not row.get('teacher_transcription') and not row.get('math_read_conflict'):
            continue
        reason=row.get('math_read_conflict') or pending.get(row['id'])
        if reason:
            hold(row,reason)


def audit_results(config,run,questions,prepared,record,progress):
    """精确模式每面至多一次。只读已遮罩的末行，既不发送算式和参考答案，也不替换原转录。"""
    if (config.get('_math_audit') is not True or config.get('_grading_mode')!='precise'
            or config.get('_ocr') or config.get('_card_judge')):
        return
    from core.geometry import encode,decode
    from core.grading_modes import group_route
    from core.pipeline import request_reading
    from core.model_response import check_response,read_model_json,mark_request_failed,request_failure_reason
    from core.spending import SpendingStop
    from core.privacy import mask_aligned
    by_id={q['id']:q for q in questions}
    for side,(aligned,reg) in prepared.items():
        skip=config.get('_math_audit_skip') or ()
        candidates=[v for v in _audit_rows(run,side,by_id) if v[0]['id'] not in skip]
        if not candidates or aligned is None:
            continue
        a=decode(aligned)
        if any(config.get('_privacy_bands') or ()):
            # 这是可选的独立局部核读。题框与隐私遮罩相交时，不能把被遮罩区域重新露出来。
            a=mask_aligned(a,reg,config['_privacy_bands'],[])
        h,w=a.shape[:2]
        chosen=[]
        images=[]
        for row,(x,y,u,v),value in candidates:
            detail=last_line(a[round(y*h):round(v*h),round(x*w):round(u*w)])
            if detail is None:
                detail=_tail(a,(x,y,u,v),by_id[row['id']],row,value)
            if detail is None:
                continue
            image=encode(detail,'末行局部')
            image['tag']='编号 '+str(len(images)+1)
            images.append(image)
            chosen.append((row,value))
            if len(images)==8:
                break
        if not chosen:
            continue
        stage='数学末行核读'
        progress(f'第{side}面：独立核对 {len(chosen)} 个末行数字')
        client=config
        if config.get('_adaptive_stage'):
            client=dict(config,model=group_route(config,False,by_id[chosen[0][0]['id']]))
        try:
            raw,meta=request_reading(client,_INDEPENDENT,images,stage,record)
            check_response(meta)
            parsed=read_model_json(raw)
            values=parsed.get('readings') if isinstance(parsed,dict) else None
            if not isinstance(values,list) or len(values)!=len(chosen):
                raise ValueError('末行结果数量不符')
        except (ValueError,RecursionError,OSError,SpendingStop) as exc:
            for row,_ in chosen:
                mark_request_failed(row,request_failure_reason(stage,exc))
            continue
        for (row,original),value in zip(chosen,values):
            number=value.strip().replace('−','-') if isinstance(value,str) else ''
            if not re.fullmatch(_NUMBER,number):
                reason='末行数字单独辨认时不清楚，请核对保留的结果。'
            elif number!=original:
                reason=f'末行单独读为 {number}，整题读为 {original}，请核对原笔迹。'
            else:
                if not row.get('math_read_conflict'):
                    row['math_read_verified']=True
                continue
            hold(row,reason)
