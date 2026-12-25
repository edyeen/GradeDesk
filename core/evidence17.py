"""Final-crop checks in template coordinates. No changes to print geometry."""
import cv2
import numpy as np
from core.marks import valid_box
from core.ownership import fraction,neighbor_owns

def clear_edges(scan,ref,rect,local):
    own=local.get('ink_bbox')
    if (ref is None or scan is None or scan.shape!=ref.shape or not valid_box(own)
            or not valid_box(rect) or local.get('ink_state')!='ink'):return False
    h,w=scan.shape[:2]
    l,t,r,b=rect
    if min((own[0]-l)*w,(r-own[2])*w,(own[1]-t)*h,(b-own[3])*h)<4:return False
    x,y,u,v=round(l*w),round(t*h),round(r*w),round(b*h)
    crop=scan[y:v,x:u].min(axis=2)
    if min(crop.shape)<10:return False
    bg=cv2.erode(ref[y:v,x:u].min(axis=2),np.ones((3,3),np.uint8))
    mask=((bg.astype(np.int16)-crop>25)&(crop<218)).astype(np.uint8)
    for a,c,d,e,n in cv2.connectedComponentsWithStats(mask)[2][1:]:
        if n<12 or e<5 or min(a,u-x-a-d)>=4:continue
        if min(y+c+e,own[3]*h)-max(y+c,own[1]*h)<.45*e:continue
        if x+a<own[2]*w+.035*w and x+a+d>own[0]*w-.035*w:return False
    return True

def anchored_read(q,rect,peers,evidence,scan,ref,candidate):
    from core.revisions import _ink_supported
    local=evidence.get(q['id'],{})
    own=local.get('ink_bbox')
    if (local.get('ink_state')!='ink' or not valid_box(own) or ref is None
        or fraction(own,rect)<.98 or neighbor_owns(own,q,peers,evidence)
        or local.get('other_choice_box') or not _ink_supported(scan,ref,own)):return None
    if candidate is not None and (not valid_box(candidate) or neighbor_owns(candidate,q,peers,evidence)
        or fraction(own,candidate)<.4 or fraction(candidate,own)<.16):return None
    for p in peers:
        if p['id']==q['id']:continue
        other=evidence.get(p['id'],{}).get('ink_bbox')
        if valid_box(other) and (fraction(other,rect)>.16 or (candidate and fraction(other,candidate)>.08)):return None
    return own

def both_exclude(first,second,q):
    from core.spelling import adjacent_printed_word_issue,spelling_spec,clear_spelling_read,spelling_similarity,certainly_wrong
    from core.auto_review import final_locations_disagree
    spec=spelling_spec(q)
    if not spec or not spec[0] or final_locations_disagree(first,second):return False
    keys,case=spec
    for row in (first,second):
        text=row.get('transcription') or ''
        if (row.get('verdict') not in ('incorrect','needs_review') or not clear_spelling_read(row)
            or adjacent_printed_word_issue(q,text,keys,case)
            or any(row.get(k) for k in ('geometry_review','position_pending','local_transcription_rejected','teacher_verdict'))
            or not valid_box(row.get('answer_bbox')) or not valid_box(row.get('mark_box'))
            or len(text.split())>max(len(k.split()) for k in keys)
            or not certainly_wrong(row,keys,case) or spelling_similarity(text,keys)>=.50):return False
    return fraction(first['answer_bbox'],second['answer_bbox'])>.45 and fraction(second['answer_bbox'],first['answer_bbox'])>.45
