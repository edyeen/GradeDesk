"""Conservative answer search, and printable vs. provisional mark placement."""
from math import isfinite

from core.marks import valid_box
from core.regions import limit_horizontal,read_box

TRUSTED_LAYOUT={'fraction_circle','qwen4_direct','native_pdf_v084','ocr_lines_v085','local_structure_v086',
                'table_cell_v090','manual','ocr_print_anchor_v095','ocr_parentheses_v096','teacher_ink_v119'}


def reliable_question(q):
    return q.get('layout_source') in TRUSTED_LAYOUT or q.get('layout_confirmed') is True


def ink_row_center(q):
    """Validate a measured row center against its current printed answer box."""
    box=q.get('write_box')
    if not valid_box(box):return None
    mid=(box[1]+box[3])/2
    value=q.get('ink_row_y')
    if (type(value) not in (int,float) or not isfinite(value) or not 0<=value<=1
        or abs(value-mid)>max(.012,.6*(box[3]-box[1]))):
        return mid
    return value


def union_box(a,b):
    return [min(a[0],b[0]),min(a[1],b[1]),max(a[2],b[2]),max(a[3],b[3])]


def reading_window(q,evidence,peers=(),*,search=False):
    """Read through the full owned ink, even if it extends past the template."""
    short=q.get('choice_slot_box')
    if valid_box(short):
        x,y,u,v=short
        return [max(0,x-.010),max(0,y-.011),min(1,u+.010),min(1,v+.011)]
    base=read_box(q)
    core=q['write_box']
    base=union_box(base,core)
    base[0]=min(base[0],max(0,core[0]-.085))
    if search and reliable_question(q) and not q.get('answer_slot'):
        # The search envelope is wider than the crop; only difference pixels
        # assigned to this row will be used to grow a student's read window.
        span=min(.18,max(.12,1.2*(core[2]-core[0])))
        base[0]=min(base[0],max(0,core[0]-span))
        base[2]=max(base[2],min(1,core[2]+span))
    ink=evidence.get('ink_bbox')
    if (evidence.get('ink_state')=='ink' or evidence.get('ink_review_reason')=='minor_overlap') and valid_box(ink):
        wide=[max(0,ink[0]-.007),max(0,ink[1]-.005),
              min(1,ink[2]+.007),min(1,ink[3]+.005)]
        base=union_box(base,wide)
    return limit_horizontal(q,peers,core,base)


def intersects(a,b):
    return min(a[2],b[2])>max(a[0],b[0]) and min(a[3],b[3])>max(a[1],b[1])


def model_candidate(box,q,peers):
    """Only accept a suggestion on the aligned image near this printed item."""
    if not valid_box(box) or not valid_box(q.get('write_box')):
        return None
    area=reading_window(q,{},peers)
    b=q['write_box'];cx,cy=(box[0]+box[2])/2,(box[1]+box[3])/2
    if not (area[0]<=cx<=area[2] and area[1]<=cy<=area[3]):
        return None
    if box[2]-box[0]>min(.7,(area[2]-area[0])+.02) or box[3]-box[1]>min(.18,(area[3]-area[1])+.01):
        return None
    if q.get('answer_slot') and not b[0]<=box[0]<box[2]<=b[2]:return None
    for other in peers:
        if other['id']==q['id'] or not reliable_question(other):continue
        other_box=other.get('write_box')
        if valid_box(other_box) and intersects(box,other_box) and not intersects(b,other_box):
            return None
    return box


def print_candidate(q):
    """A small anchor for manual confirmation; never silently printable."""
    for name in ('slot_box','write_box','number_bbox','prompt_bbox'):
        box=q.get(name)
        if valid_box(box):
            x=(box[0]+box[2])/2;y=(box[1]+box[3])/2
            dx=min(.025,(box[2]-box[0])/2);dy=min(.009,(box[3]-box[1])/2)
            return [x-dx,y-dy,x+dx,y+dy]
    return None


def fallback_printed_rows(questions,rows,lines):
    """Recover a local writing lane when a rough AI box misses its printed row."""
    import re
    from difflib import SequenceMatcher
    from core.pdf_reference import normalized_text

    trim=lambda text:normalized_text(re.sub(r'^\s*\d+[.．、:：)）]\s*','',text))
    for q in questions:
        if reliable_question(q) or q.get('native_multi_review') or q.get('native_binding_conflict'):continue
        target=trim(q.get('prompt','').split('→',1)[0])
        if len(target)<5:continue
        matches=[]
        label=re.search(r'(\d+)\s*$',q.get('label',''))
        for row in rows:
            if row['score']<.78 or not valid_box(row.get('box')):continue
            actual=trim(row['text'])
            if not actual:continue
            score=SequenceMatcher(None,target,actual).ratio()
            number=re.match(r'^\s*(\d+)[.．、:：)）]',row['text'])
            if number and label and number[1]!=label[1]:continue
            if score>=.87 or (min(len(actual),len(target))>=15 and
                               (target in actual or actual in target)):
                matches.append((max(score,.89) if target in actual or actual in target else score,row))
        matches.sort(key=lambda pair:pair[0],reverse=True)
        if not matches or (len(matches)>1 and matches[0][0]-matches[1][0]<.075):continue
        row=matches[0][1];p=row['box'];h=p[3]-p[1]
        if not .004<h<.08:continue
        b=None
        # A measured blank after the prompt or just beneath it.
        nearby=[l for l in lines if l[2]-l[0]>.055 and
                ((p[1]<l[1]<p[3]+.007 and p[2]-.01<=l[0]<p[2]+.16) or
                 (p[3]<l[1]<p[3]+.033 and abs(l[0]-p[0])<.045))]
        if len(nearby)==1:
            a,y,c=nearby[0]
            b=[max(0,a-.003),max(0,y-max(.012,h*1.4)),min(1,c+.003),min(1,y+.005)]
        elif re.search(r'[（(]\s*[)）]',row['text']):
            # OCR boxes sometimes cover an entire printed row. A shallow
            # row band is safer than assigning an arbitrary point inside it.
            b=[max(0,p[0]-.006),max(0,p[1]-.002),min(1,p[2]+.065),min(1,p[3]+.003)]
        if not valid_box(b):continue
        q.update(write_box=b,bbox=b[:],prompt_bbox=p[:],layout_source='ocr_print_anchor_v095',
                 anchor=[(b[0]+b[2])/2,(b[1]+b[3])/2])
        q.pop('read_region',None)
        q.pop('auto_layout_note',None)
    return questions
