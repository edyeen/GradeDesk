"""Printed-row geometry for short fields, independent of worksheet content."""
import re
from difflib import SequenceMatcher

import cv2
import numpy as np

from core.marks import valid_box
from core.regions import read_box,section

PARENS=r'[（(][\s\u3000]*[）)]'
NUMBERED=re.compile(r'^\s*(?:'+PARENS+r'\s*)?(?:[（(]\s*(\d+)\s*[）)]|(\d+)\s*(?:[.．、:：)）]|(?=[_＿]{2,})))')
SHORT=re.compile(r'选择|判断|正误|对错|multiple\s*choice|true\s*(?:/|or|and)\s*false|^(?:choice|tf)$',re.I)


def numbered(text):
    m=NUMBERED.match(text)
    return m.group(1) or m.group(2) if m else None


def normalized_prompt(text):
    from core.pdf_reference import normalized_text
    return normalized_text(re.sub(PARENS,' ',NUMBERED.sub('',text)).split('→',1)[0])


def label_number(q):
    m=re.search(r'(\d+)\s*[)）\]】.．、]?\s*$',str(q.get('label','')))
    return m[1] if m else None


def glyph_runs(gray,box):
    """Horizontal spans of actual ink in a single OCR row, in page fractions."""
    h,w=gray.shape
    x,y,u,v=max(0,int(box[0]*w)),max(0,int(box[1]*h)),min(w,int(box[2]*w)+1),min(h,int(box[3]*h)+1)
    if u<=x or v<=y:return []
    mask=(gray[y:v,x:u]<190)
    if not mask.size:return []
    col=np.count_nonzero(mask,axis=0)>=2
    edges=np.flatnonzero(np.diff(np.r_[False,col,False]))
    return [(float((x+a)/w),float((x+b)/w)) for a,b in zip(edges[::2],edges[1::2])]


def _tight_ink_box(gray,x0,y0,x1,y1):
    h,w=gray.shape
    ix0,iy0=max(0,int(x0*w)),max(0,int(y0*h))
    ix1,iy1=min(w,int(np.ceil(x1*w))),min(h,int(np.ceil(y1*h)))
    if ix1<=ix0 or iy1<=iy0:return None
    yy,xx=np.nonzero(gray[iy0:iy1,ix0:ix1]<190)
    if len(xx)<4:return None
    box=[max(0.0,(ix0+int(xx.min()))/w-.002),max(0.0,(iy0+int(yy.min()))/h-.002),
         min(1.0,(ix0+int(xx.max())+1)/w+.002),min(1.0,(iy0+int(yy.max())+1)/h+.002)]
    return box if valid_box(box) and .004<=box[2]-box[0]<=.048 and .005<=box[3]-box[1]<=.042 else None


def _cluster_runs(runs,from_right=False,max_gap=.0055,max_width=.026):
    if not runs:return None
    ordered=list(reversed(runs)) if from_right else list(runs)
    lo,hi=ordered[0]
    first_is_dot=(hi-lo)<=.006
    for a,b in ordered[1:]:
        gap=(lo-b) if from_right else (a-hi)
        if from_right:
            # Join a rightmost trailing period "." to its digit on the left,
            # but stop before a previous sentence's trailing period (e.g. "horse. 2.").
            if not first_is_dot and (b-a)<=.005 and gap>.003:break
            limit=.010 if first_is_dot else max_gap
            first_is_dot=False
        else:
            # Going left-to-right: allow joining a digit to its period ".", then stop.
            limit=.006 if (b-a)<=.005 else max_gap
        new_lo,new_hi=min(lo,a),max(hi,b)
        if gap>limit or new_hi-new_lo>max_width:break
        lo,hi=new_lo,new_hi
        if not from_right and (b-a)<=.005 and (hi-lo)>=.008:break
    return lo,hi


def _stop_at_number_dot(gray, runs, span, y0, y1, text):
    """印刷编号后的低位小点已经结束编号，不能因数字较窄继续并入正文。"""
    match=NUMBERED.match(text)
    if not span or not match or not match[2] or not match[0].rstrip().endswith(('.','．')):
        return span
    h,w=gray.shape
    band=gray[int(y0*h):int(y1*h)+1]
    digits=0
    for a,b in runs:
        if b>=span[1]:break
        ys=np.flatnonzero((band[:,round(a*w):round(b*w)]<190).any(axis=1))
        if not ys.size:continue
        height=ys[-1]-ys[0]+1
        if height*2>=len(band):
            digits+=1
        elif digits==len(match[2]) and b-a<=.005 and ys[0]*2>=len(band) and height*3<=len(band):
            return span[0],b
    return span


def measure_number_bbox(gray,label,prompt_box,write_box,*,bracket=False,prompt_text='',after_x=None,leading_number=False):
    """Measure a tight printed question-number box directly from blank template ink."""
    if gray is None or not valid_box(write_box):return None
    p=prompt_box if valid_box(prompt_box) else write_box
    py0,py1=p[1],p[3]
    wy0,wy1=write_box[1],write_box[3]
    # Use the inner vertical band of the printed prompt row so adjacent underlines
    # or enclosing box borders at the top/bottom edge never bridge glyph runs.
    ph=max(.008,py1-py0)
    band_y0=min(py1-.002,py0+.18*ph)
    band_y1=max(band_y0+.004,py1-.12*ph)
    tight_y0=max(0.0,py0+.08*ph)
    tight_y1=min(1.0,py1-.02*ph)
    cand=None
    if bracket:
        if after_x is None and re.match(PARENS,prompt_text.lstrip()):
            if numbered(prompt_text)!=str(label):return None
            # 行首括号的书写框只到右括号内沿。沿用测框的纵向范围，越过该笔画再量题号。
            edge=write_box[2]-.001
            strokes=glyph_runs(gray,[max(0,edge-.001),py0+.13*(py1-py0),
                                     min(1,edge+.042),py1-.13*(py1-py0)])
            if not strokes or abs(strokes[0][0]-edge)>.001:return None
            after_x=strokes[0][1]
        start=(after_x if after_x is not None else write_box[2])+.0015
        runs=glyph_runs(gray,[start,band_y0,min(1.0,start+.042),band_y1])
        # If write_box stopped before the right ')', skip the thin ')' stroke first.
        if after_x is None and len(runs)>=2 and runs[0][0]-write_box[2]<.006 and runs[0][1]-runs[0][0]<=.009 and runs[1][0]-runs[0][1]>=.002:
            if not (prompt_box and write_box[2]>=prompt_box[0]+.004):
                runs=runs[1:]
        span=_cluster_runs(runs,from_right=False)
        if span:cand=_tight_ink_box(gray,span[0],tight_y0,span[1],tight_y1)
    else:
        same_row=abs((py0+py1)/2-(wy0+wy1)/2)<max(.016,ph*1.1)
        # 行中、行末的括号前通常是题干。编号与本题一致时才从行首量号。
        if leading_number and numbered(prompt_text)!=str(label):
            return None
        if same_row and not leading_number and write_box[0]>p[0]-.008:
            # Inline blank after question number: e.g. "There 1. ______" or "4. ______"
            left_end=write_box[0]-.0015
            runs=glyph_runs(gray,[max(0.0,left_end-.042),band_y0,left_end,band_y1])
            span=_cluster_runs(runs,from_right=True)
            if span:cand=_tight_ink_box(gray,span[0],tight_y0,span[1],tight_y1)
        if cand is None and valid_box(prompt_box):
            num=str(label or '').strip()
            at_end=bool(num and re.search(r'(?<!\d)'+re.escape(num)+r'\s*[.．、]?\s*$',prompt_text.strip()))
            if at_end and not leading_number:
                runs=glyph_runs(gray,[max(p[0],p[2]-.040),band_y0,min(1.0,p[2]+.002),band_y1])
                span=_cluster_runs(runs,from_right=True)
            else:
                runs=glyph_runs(gray,[max(0.0,p[0]-.002),band_y0,min(p[2],p[0]+.040),band_y1])
                if leading_number and runs and (runs[0][0]-p[0])*gray.shape[1] > ph*gray.shape[0]/2:
                    return None
                span=_cluster_runs(runs,from_right=False)
                if leading_number:
                    span=_stop_at_number_dot(gray,runs,span,band_y0,band_y1,prompt_text)
            if span:cand=_tight_ink_box(gray,span[0],tight_y0,span[1],tight_y1)
    if not valid_box(cand):return None
    inter=max(0.0,min(cand[2],write_box[2])-max(cand[0],write_box[0]))*max(0.0,min(cand[3],write_box[3])-max(cand[1],write_box[1]))
    union=(cand[2]-cand[0])*(cand[3]-cand[1])+(write_box[2]-write_box[0])*(write_box[3]-write_box[1])-inter
    if union>0 and inter/union>.25:return None
    return cand


def _join_brackets(row, rows, target):
    """只拼同一行相邻的左右括号片段，不合并同行其他栏或其他题。"""
    if not row['text'].rstrip().endswith(('（','(')):
        return None
    x,y,u,v = row['box']
    same_line = [other for other in rows if other is not row and valid_box(other.get('box'))
                 and abs(sum(other['box'][1::2])-y-v)/2 < .006]
    candidates = [other for other in same_line if other['score']>=.74 and -.012 <= other['box'][0]-u <= .085
                  and x<other['box'][0] and u<other['box'][2]
                  and other['text'].lstrip().startswith(('）',')'))]
    if len(candidates)!=1:
        return None
    right = candidates[0]
    a,b,c,d = right['box']
    if numbered(right['text'].lstrip()[1:]):
        return None
    if any(other is not right and other['box'][0]<=max(u,a) and other['box'][2]>=min(u,a) for other in same_line):
        return None
    text = row['text']+' '+right['text']
    if normalized_prompt(text)!=target or len(re.findall(PARENS,text))!=1:
        return None
    return dict(text=text,box=[x,min(y,b),c,max(v,d)],split_edges=(u,a))


def _facing_arcs(gray, box, left, right):
    """分片或小点重测时要求括号相向弯曲，不能用两条表格竖线作证。"""
    h,w = gray.shape
    for (a,b),direction in ((left,1),(right,-1)):
        y,x = np.nonzero(gray[int(box[1]*h):int(box[3]*h)+1,round(a*w):round(b*w)]<190)
        if not y.size:
            return False
        span = y.max()-y.min()+1
        if span < max(3,(box[3]-box[1])*h*.44):
            return False
        third = (y-y.min())*3//span
        if not all(np.any(third==i) for i in range(3)):
            return False
        top,mid,bottom = (x[third==i].mean() for i in range(3))
        if (top-mid)*direction<=0 or (bottom-mid)*direction<=0:
            return False
    return True


def _bracket_runs(gray, box):
    """仅在量括号时跨过两条高笔画之间的孤立小点，不改原图或通用字形检测。"""
    runs = glyph_runs(gray,box)
    h,w = gray.shape
    top,bottom = int(box[1]*h),int(box[3]*h)+1
    def height(span):
        a,b = span
        ys = np.flatnonzero((gray[top:bottom,round(a*w):round(b*w)]<190).any(axis=1))
        return int(ys[-1]-ys[0]+1) if ys.size else 0
    dots = set()
    for left,mid,right in zip(runs,runs[1:],runs[2:]):
        if not .023 <= right[0]-left[1] <= .085:
            continue
        size = max((mid[1]-mid[0])*w,height(mid))
        if size*5 <= min(height(left),height(right)) and _facing_arcs(gray,box,left,right):
            dots.add(mid)
    return [run for run in runs if run not in dots]


def ocr_short_field(q,row,gray,peers):
    text=row['text'];p=row['box'];height=p[3]-p[1]
    m=NUMBERED.match(text)
    if not .004<height<.055:return None
    blanks=list(re.finditer(PARENS,text))
    if len(blanks)==1:
        match=blanks[0]; head=not text[:match.start()].strip();tail=not text[match.end():].strip()
        if head and tail:return None
        # OCR does not report per-character coordinates. For a bracket at
        # either edge, identify its two ink traces in the actual blank scan.
        padded=[max(0,p[0]-.004),p[1],min(1,p[2]+.004),p[3]]
        if head or tail:
            padded[1]+=.13*height;padded[3]-=.13*height
        runs=_bracket_runs(gray,padded) if SHORT.search(q.get('type','')) else glyph_runs(gray,padded)
        split=row.get('split_edges')
        pairs=list(zip(runs,runs[1:]))
        if tail:pairs=pairs[::-1]
        if split:
            # OCR 框轻微相叠时，整个交叠区必须落在同一对实测括号的空隙内。
            if split[1]<=split[0]:
                pairs=[(a,b) for a,b in pairs if a[1]<=split[1]<=split[0]<=b[0]]
            else:
                pairs=[(a,b) for a,b in pairs if abs(a[1]-split[0])<=.012 and abs(b[0]-split[1])<=.012]
            if len(pairs)!=1 or not _facing_arcs(gray,padded,*pairs[0]):return None
        elif not(head or tail):
            expected=p[0]+(p[2]-p[0])*(match.start()+match.end())/(2*len(text))
            pairs.sort(key=lambda pair:abs((pair[0][1]+pair[1][0])/2-expected))
        for a,b in pairs[:(3 if head or tail else 4)]:
            gap=b[0]-a[1]; width_limit=max(.012,height*.62)
            if not (.023<=gap<=.085 and max(a[1]-a[0],b[1]-b[0])<=width_limit):continue
            if head and a[0]-p[0]>.015 or tail and p[2]-b[1]>.015:continue
            if not(split or head or tail) and abs((a[1]+b[0])/2-expected)>.026:continue
            return ([a[1]-.001,max(0,p[1]-.003),b[0]+.001,min(1,p[3]+.003)],'ocr_parentheses_v096')
        # If punctuation was seen but could not be measured, use a short
        # edge-anchored band rather than the entire OCR text box.
        if head or tail:
            span=min(.045,max(.018,height*1.9))
            x,u=(p[0],min(p[2],p[0]+span)) if head else (max(p[0],p[2]-span),p[2])
            return ([x,max(0,p[1]-.004),u,min(1,p[3]+.004)],'ocr_short_lane_v096')
    if m and not blanks and SHORT.search(q.get('type','')):
        # Unknown left/right arrangement is a candidate only. Prefer the
        # narrow blank immediately after the printed statement, before peers.
        y=(p[1]+p[3])/2
        edge=min((r['box'][0] for r in peers if r is not row and r['box'][0]>=p[2]-.002
                  and abs((r['box'][1]+r['box'][3])/2-y)<height*.6),default=.95)
        x,u=p[2]+.007,min(edge-.003,p[2]+max(.035,height*2.4),.975)
        if u-x<.018:
            edge=max((r['box'][2] for r in peers if r is not row and r['box'][2]<p[0]
                      and abs((r['box'][1]+r['box'][3])/2-y)<height*.6),default=.025)
            u,x=p[0]-.006,max(edge+.003,p[0]-max(.035,height*2.4))
        if u-x>=.017:return ([x,max(0,p[1]-.003),u,min(1,p[3]+.004)],'ocr_short_lane_v096')
    return None


def locate_short_rows(questions,page,rows):
    """Match by printed text plus question number; ignore old AI coordinates."""
    from core.answer_location import reliable_question
    from core.geometry import decode
    gray=None; used=set()
    for q in questions:
        if q.get('layout_confirmed') or q.get('native_binding_conflict') or q.get('native_multi_review') or (reliable_question(q) and
           (q.get('layout_source')=='manual' or q.get('answer_slot') or q.get('pdf_geometry_kind') in ('parentheses','underline','cell'))):continue
        target=normalized_prompt(q.get('prompt',''));label=label_number(q)
        if not label or len(target)<5:continue
        ranks=[]
        for i,row in enumerate(rows):
            if i in used or row['score']<.74 or numbered(row['text'])!=label:continue
            if SHORT.search(q.get('type','')):
                row=_join_brackets(row,rows,target) or row
            actual=normalized_prompt(row['text'])
            if not actual:continue
            similarity=SequenceMatcher(None,target,actual).ratio()
            if similarity>=.86:ranks.append((similarity,i,row))
            if not SHORT.search(q.get('type','')) or re.search(PARENS,row['text']):continue
            a=row['box'];height=a[3]-a[1]
            # A wrapped statement ends in a separate OCR row. Require a
            # measured horizontal continuation and a matching full statement.
            below=[(j,z) for j,z in enumerate(rows) if j not in used and j!=i and z['score']>=.74
                and not numbered(z['text']) and re.search(PARENS,z['text'])
                and -.002<=z['box'][1]-a[3]<=min(.026,max(.011,height*1.35))
                and a[0]-.015<=z['box'][0]<=a[0]+.10 and z['box'][2]<=a[2]+.04]
            for j,z in below:
                score=SequenceMatcher(None,target,actual+normalized_prompt(z['text'])).ratio()
                if score>=.90 and score>similarity+.015:ranks.append((score+.12,j,z))
        ranks.sort(key=lambda t:t[0],reverse=True)
        if not ranks or (len(ranks)>1 and ranks[0][0]-ranks[1][0]<.08):continue
        _,i,row=ranks[0]
        if gray is None:gray=cv2.cvtColor(decode(page),cv2.COLOR_RGB2GRAY)
        res=ocr_short_field(q,row,gray,rows)
        if not res:continue
        b,source=res
        if not valid_box(b):continue
        p=row['box']
        q.update(write_box=b,bbox=b[:],prompt_bbox=p[:],layout_source=source,
                 ink_row_y=(b[1]+b[3])/2,anchor=[(b[0]+b[2])/2,(b[1]+b[3])/2])
        q.pop('read_region',None)
        measured=source=='ocr_parentheses_v096'
        if measured:
            if SHORT.search(q.get('type','')):q['choice_slot_box']=b[:]
            q.pop('auto_layout_note',None)
        else:q['auto_layout_note']='已找到印刷题干；未测到明确答题符号，位置是候选'
        leading=measured and bool(re.match(PARENS,row['text'].lstrip()))
        num_box=measure_number_bbox(gray,label,p,b,bracket=leading,prompt_text=row['text'],
                                    leading_number=measured and not leading)
        if valid_box(num_box):q['number_bbox']=num_box
        elif measured:q.pop('number_bbox',None)
        used.add(i)
    return questions


def tighten_rows(questions):
    """Separate overlapping automatic core boxes without narrowing read windows."""
    from core.answer_location import ink_row_center,reliable_question
    originals={q['id']:q['write_box'][:] for q in questions if valid_box(q.get('write_box'))}
    measured=[]
    for q in questions:
        b=originals.get(q['id']);p=q.get('prompt_bbox')
        if not b or not valid_box(p) or q.get('answer_slot') or q.get('layout_source')=='manual' or not reliable_question(q):continue
        center=ink_row_center(q)
        measured.append((q,b,center))
    for q,b,center in measured:
        if q.get('layout_confirmed'):continue
        lo,hi=b[1],b[3]
        for other,c,cy in measured:
            if q is other or section(q)!=section(other) or not .005<abs(center-cy)<.095:continue
            if min(b[2],c[2])-max(b[0],c[0])<.3*min(b[2]-b[0],c[2]-c[0]):continue
            if min(b[3],c[3])<=max(b[1],c[1]):continue
            mid=(center+cy)/2
            if cy>center:hi=min(hi,mid)
            else:lo=max(lo,mid)
        q['ink_row_y']=center
        if hi-lo>=.004 and (lo!=b[1] or hi!=b[3]):
            old=read_box(q)
            q['read_region']=[min(old[0],b[0]),min(old[1],b[1]-.004),max(old[2],b[2]),max(old[3],b[3]+.004)]
            q['read_region']=[max(0,min(1,x)) for x in q['read_region']]
            q['write_box']=[b[0],lo,b[2],hi];q['bbox']=q['write_box'][:]
            q['anchor']=[(b[0]+b[2])/2,(lo+hi)/2]
            q['ink_row_y']=ink_row_center(q)
    return questions
