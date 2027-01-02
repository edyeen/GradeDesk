"""数学判断题的印刷答题括号。只在题号、行次和唯一空位都吻合时启用。"""
from collections import Counter, defaultdict
import re
from statistics import median

from core.row_geometry import label_number


def measure(page, fields):
    """记录候选框，不改通用字段。过滤分数线、算式中的括号、题干里的小数。"""
    sections = defaultdict(list)
    for f in fields:
        if (f.get('number_bbox') and f.get('field_id') and f.get('kind') == 'question'
                and str(f.get('label', '')).isdecimal() and '判断' in f.get('section', '')):
            sections[f['section']].append(f)
    if not sections or page.rotation:
        return
    w,h = page.rect.width, page.rect.height
    words = page.get_text('words')
    if len(words)>5000 or not w or not h:
        return
    opens = [word for word in words if word[4].endswith(('（', '('))]
    closes = [word for word in words if word[4].startswith(('）', ')'))]
    if len(opens)>150 or len(closes)>150:
        return
    for fields_in_section in sections.values():
        left = median(f['number_bbox'][0] for f in fields_in_section)
        anchors = sorted((f for f in fields_in_section if abs(f['number_bbox'][0]-left)<.018*w),
                         key=lambda f:f['number_bbox'][1])
        if len(anchors)<3 or left>.3*w:
            continue
        nums = [int(f['label']) for f in anchors]
        if any(b!=a+1 for a,b in zip(nums, nums[1:])):
            continue
        # 跨栏或断号时不能把下一列的括号绑定到本列。
        if any(f['number_bbox'][0]>left+.25*w for f in fields_in_section):
            continue
        measured = []
        for i,f in enumerate(anchors):
            _,top,_,bottom = f['number_bbox']
            line = bottom-top
            if not 3<line<.053*h:
                continue
            stop = min(top+5.5*line, anchors[i+1]['number_bbox'][1] if i+1<len(anchors) else h)
            candidates = []
            for _,y,x,b,*_ in opens:
                cy = (y+b)/2
                if not top-.2*line < cy < stop-.15*line:
                    continue
                for u,t,_,v,*_ in closes:
                    if abs((v+t)/2-cy)>.38*line or not .6*line<u-x<6*line:
                        continue
                    # 题干的括号里有运算数，或右括号后还有题干时均不是末尾答题位。
                    if any(xx>=x-.01*line and abs((yy+vv)/2-cy)<.57*line
                           and (xx<u-.05*line or xx>u+.45*line) and text.strip('。 .，,；;')
                           for xx,yy,uu,vv,text,*_ in words):
                        continue
                    if 0<x<u<w and 0<min(t,y)<max(b,v)<h:
                        candidates.append([x,min(t,y),u,max(b,v)])
            if len(candidates)==1:
                measured.append((f,candidates[0]))
        if len(measured)>=3 and len(measured)*4>=len(anchors)*3:
            for f,box in measured:
                f['math_tf_slot']=box
            for f in fields_in_section:
                if f not in anchors and any(abs(f['number_bbox'][1]-a['number_bbox'][1])<1 for a in anchors):
                    f['math_inline_decimal']=True


def fields_for_math(fields):
    result=[]
    for f in fields:
        if f.get('math_inline_decimal'):
            continue
        box=f.get('math_tf_slot')
        if box:
            f=dict(f,lines=[box],slot_kinds=['parentheses'])
        result.append(f)
    return result


def bind(questions, pages):
    """只补单一判断题对应的唯一编号。题干与大题仍由通用 PDF 绑定再次校验。"""
    for side,page in enumerate(pages,1):
        fields=fields_for_math(page.get('native_fields',[]))
        slots=[f for f in fields if f.get('math_tf_slot')]
        if not slots:
            continue
        selected=[q for q in questions if q.get('page')==side and re.search('判断|正误|对错',q.get('type',''))]
        counts=Counter(label_number(q) for q in selected)
        for q in selected:
            n=label_number(q)
            if (not n or counts[n]!=1 or q.get('confirmed') or q.get('layout_confirmed')
                    or q.get('layout_source')=='manual' or q.get('answer_slot') or q.get('omr_boxes')):
                continue
            candidates=[f for f in slots if f['label']==n]
            if len(candidates)!=1:
                continue
            f=candidates[0]
            if q.get('field_id') and q['field_id']!=f['field_id'] and any(
                    other['field_id']==q['field_id'] for other in fields if other.get('field_id')):
                continue
            q.update(field_id=f['field_id'],field_slot=1)
