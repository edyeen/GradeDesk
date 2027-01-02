"""Keep a visual reading tied to its own printed slot and handwriting."""
import cv2
import numpy as np

from core.answer_location import intersects,reliable_question
from core.choices import has_choice_rubric
from core.marks import valid_box
from core.regions import section


def anchor(q):
    b=q.get('choice_slot_box')
    return b if valid_box(b) else q.get('write_box')


def center(b):
    return (b[0]+b[2])/2,(b[1]+b[3])/2


def fraction(b,p):
    return (max(0,min(b[2],p[2])-max(b[0],p[0]))*
            max(0,min(b[3],p[3])-max(b[1],p[1]))/((b[2]-b[0])*(b[3]-b[1])))


def dense_spelling_rows(peers,spelling):
    """Find nearby printed rows where a spelling crop can pick up two answers."""
    candidates=[q for q in peers if q['id'] in spelling and reliable_question(q)
                and valid_box(anchor(q)) and not q.get('answer_slot')]
    dense=set()
    for i,q in enumerate(candidates):
        a=anchor(q)
        for peer in candidates[i+1:]:
            b=anchor(peer)
            if (section(q)==section(peer) and .010<abs(center(a)[1]-center(b)[1])<=.040
                    and max(a[0],b[0])-min(a[2],b[2])<=.070):
                dense.update((q['id'],peer['id']))
    return dense


def owns_transcription(candidate,q,peers,evidence,scan,ref):
    if not valid_box(candidate) or neighbor_owns(candidate,q,peers,evidence):return False
    own=evidence.get(q['id'],{}).get('ink_bbox')
    if not valid_box(own):return False
    from core.revisions import _ink_supported
    if fraction(candidate,own)>=.45 and fraction(own,candidate)>=.10:
        return _ink_supported(scan,ref,candidate)
    if (fraction(own,candidate)<.70 or candidate[3]-candidate[1]>max(.045,2.2*(own[3]-own[1]))
            or crop_has_neighbor_ink(candidate,q,peers,evidence)):
        return False
    return _ink_supported(scan,ref,own)


def crop_has_neighbor_ink(box,q,peers,evidence):
    return any(p['id']!=q['id'] and valid_box(other:=evidence.get(p['id'],{}).get('ink_bbox'))
               and intersects(box,other) for p in peers)


def isolated_transcription_anchor(q,rect,peers,evidence,scan,ref,*,ink_only=False):
    from core.revisions import _ink_supported
    own=evidence.get(q['id'],{}).get('ink_bbox')
    if (ref is None or not valid_box(own) or not valid_box(rect) or fraction(own,rect)<.95
            or neighbor_owns(own,q,peers,evidence) or (not ink_only and crop_has_neighbor_ink(rect,q,peers,evidence))):
        return None
    return own if _ink_supported(scan,ref,own) else None


def neighbor_owns(b,q,peers,evidence):
    if not valid_box(b):return False
    original=anchor(q)
    own=evidence.get(q['id'],{}).get('ink_bbox')
    support=fraction(b,own) if valid_box(own) else 0
    for p in peers:
        if p['id']==q['id']:continue
        other=evidence.get(p['id'],{}).get('ink_bbox')
        if valid_box(other) and fraction(b,other)>.42 and fraction(b,other)>support+.17:
            return True
        slot=anchor(p)
        if valid_box(other) and valid_box(own) and valid_box(slot) and valid_box(original):
            bx,by=center(b);px,py=center(other);ox,oy=center(own)
            if (.010<abs(py-oy)<.07 and other[0]-.012<=bx<=other[2]+.012
                    and abs(by-py)+.004<abs(by-oy) and abs(by-py)<.013):
                return True
        if (reliable_question(p) and valid_box(slot) and valid_box(original) and
            not intersects(slot,original) and fraction(b,slot)>.52 and fraction(b,original)<.20):
            return True
    return False


def math_neighbor_owns(b, q, peers):
    """没有实物空白底图时，仅处理读数完全落在另一个已确认小格的情况。"""
    from core.math_grading import is_math
    import re

    def slot(item):
        kind = item.get('type') or ''
        box = item.get('write_box')
        if (item.get('confirmed') and item.get('layout_confirmed') and not item.get('needs_context')
                and not item.get('omr_boxes') and not item.get('native_multi_review')
                and re.search(r'填空|填数|填单位|计算|口算', kind)
                and not re.search(r'应用|解决问题|简答|解答|列式|竖式|脱式|过程', kind)
                and valid_box(box) and box[2]-box[0] <= .30 and box[3]-box[1] <= .08):
            return box

    if not is_math(q) or not valid_box(b):
        return False
    own = slot(q)
    if not own or intersects(b, own):
        return False
    for other in peers:
        if other.get('page') != q.get('page') or other.get('id') == q.get('id'):
            continue
        peer = slot(other)
        if peer and not intersects(own, peer) and fraction(b, peer) >= .95:
            return True
    return False


def focused_window(q,b,peers,evidence,*,keep_rewrite_margin=False):
    """Cap the routine crop at the midpoint between neighboring answer rows."""
    slot=anchor(q)
    if not (valid_box(slot) and valid_box(b)):return b
    out=b[:]; _,cy=center(slot)
    close=False
    # Rewrites often sit slightly above the printed baseline. Preserve a
    # small overlap for reading; neighbor_owns still checks answer ownership.
    margin=.009 if keep_rewrite_margin else .003
    for peer in peers:
        p=anchor(peer)
        if (peer['id']==q['id'] or not reliable_question(peer) or not valid_box(p)
                or min(slot[2],p[2])+ .018<max(slot[0],p[0])):continue
        _,py=center(p)
        if .010<cy-py<.075:out[1]=max(out[1],(cy+py)/2-margin);close=True
        if .010<py-cy<.075:out[3]=min(out[3],(cy+py)/2+margin);close=True
    ink=evidence.get(q['id'],{}).get('ink_bbox')
    if close and not keep_rewrite_margin and valid_box(ink) and evidence[q['id']].get('ink_state')=='ink':
        out[0]=max(out[0],ink[0]-.020)
        out[2]=min(out[2],ink[2]+.026)
    return out if valid_box(out) else b


def isolate_short_ink(scan,ref,rect,owned=None):
    """Remove printed parentheses and underlines on a second reading."""
    if scan is None or ref is None or scan.shape!=ref.shape:return None
    h,w=scan.shape[:2]
    x,y,u,v=[round(z*(w if i%2==0 else h)) for i,z in enumerate(rect)]
    src=scan[y:v,x:u].min(axis=2)
    if not src.size:return None
    bg=cv2.erode(ref[y:v,x:u].min(axis=2),np.ones((3,3),np.uint8))
    diff=(bg.astype('int16')-src.astype('int16')>24)&(src<215)
    if valid_box(owned):
        a,c,f,g=[round(z*(w if i%2==0 else h)) for i,z in enumerate(owned)]
        mask=np.zeros(diff.shape,bool)
        mask[max(0,c-y-2):max(0,g-y+2),max(0,a-x-3):max(0,f-x+3)]=True
        diff &= mask
    ys,xs=np.where(diff)
    if len(xs)<7 or np.ptp(ys)<3:return None
    image=np.where(diff,np.minimum(src,95),255).astype('uint8')
    return cv2.cvtColor(image,cv2.COLOR_GRAY2RGB)


def choice_location(q,reading,e,peers,owned,scan,ref,candidate=None):
    """Accept a compact verified glyph, including a tall glyph touching another row."""
    if not has_choice_rubric(q):return None
    from core.choices import single_letter
    from core.revisions import _ink_supported
    if not single_letter(reading.get('transcription')) or reading.get('uncertain') or reading.get('is_blank'):return None
    slot=anchor(q)
    if not valid_box(slot):return None
    x,y,u,v=slot
    def usable(b):
        if not valid_box(b):return False
        a,c=center(b)
        if (not (x-.025<=a<=u+.025 and y-.005<=c<=v+.005)
                or b[2]-b[0]>.050 or b[3]-b[1]>.051 or neighbor_owns(b,q,peers,owned)):return False
        return _ink_supported(scan,ref,b)
    for b in (e.get('ink_bbox'),candidate):
        if usable(b):return b
    if valid_box(q.get('choice_slot_box')) and ref is not None:
        rect=focused_window(q,[max(0,x-.005),max(0,y-.004),min(1,u+.005),min(1,v+.005)],peers,owned)
        img=isolate_short_ink(scan,ref,rect)
        if img is not None:
            mask=(img[:,:,0]<180).astype('uint8')
            n,_,stats,_=cv2.connectedComponentsWithStats(mask,connectivity=8)
            components=[(int(a),int(c),int(f),int(g),int(k)) for a,c,f,g,k in stats[1:n]
                        if k>=max(5,round(mask.size*.008)) and g>=3]
            if components:
                primary=max(components,key=lambda c:c[4])
                if primary[4]>=.72*sum(c[4] for c in components):
                    a,c,f,g,_=primary;hh,ww=mask.shape
                    b=[rect[0]+i*(rect[2]-rect[0])/ww if j%2==0 else
                       rect[1]+i*(rect[3]-rect[1])/hh for j,i in enumerate((a,c,a+f,c+g))]
                    if usable(b):return b
    return None


def confirmed_text_location(q,candidate,peers,ink,scan,ref):
    """Corroborate an in-slot model location using independently measured strokes."""
    from core.answer_location import reliable_question
    slot=anchor(q)
    if (not reliable_question(q) or not valid_box(slot) or not valid_box(candidate)
        or fraction(candidate,slot)<.98 or neighbor_owns(candidate,q,peers,ink)):return None
    img=isolate_short_ink(scan,ref,slot)
    if img is None:return None
    mask=(img[:,:,0]<180).astype('uint8')
    _,_,stats,_=cv2.connectedComponentsWithStats(mask,connectivity=8)
    h,w=scan.shape[:2]
    ox,oy=round(slot[0]*w),round(slot[1]*h)
    strokes=[]
    for x,y,width,height,count in stats[1:]:
        if count<max(7,round(w*h*.000005)) or height<4 or width<2 or width>height*8:continue
        b=[(ox+x)/w,(oy+y)/h,(ox+x+width)/w,(oy+y+height)/h]
        if fraction(b,candidate)<.85:return None
        strokes.append(b)
    if not strokes:return None
    b=[min(s[0] for s in strokes),min(s[1] for s in strokes),
       max(s[2] for s in strokes),max(s[3] for s in strokes)]
    if fraction(candidate,b)<.50 or neighbor_owns(b,q,peers,ink):return None
    return [float(x) for x in b]


def separate_choice_ink(q,peers,scan,ref,evidence=None,*,require_unique=False):
    """Look for a second handwritten glyph on the same line beyond the slot."""
    from core.answer_location import reliable_question
    from core.revisions import rewrite_search_window
    slot=anchor(q)
    if (not has_choice_rubric(q) or not reliable_question(q) or not valid_box(slot)
        or ref is None or scan is None or scan.shape!=ref.shape):return None
    wide=rewrite_search_window(q,peers,False)
    h,w=scan.shape[:2];left,top,right,bottom=slot
    # The sentence follows a parenthesized option. Keep left-side rewrites
    # and a small right margin, including for slightly displaced parentheses.
    right_limit=min(wide[2],right+min(.018,.38*(right-left))) if q.get('pdf_geometry_kind')=='parentheses' else wide[2]
    # Label the whole adjacent strip before judging its components. A clipped
    # descender from the preceding row can otherwise look like a new letter.
    height=bottom-top
    y=max(0,top-height);v=min(1,bottom+height)
    x0,y0,x1,y1=[round(z*n) for z,n in zip((wide[0],y,right_limit,v),(w,h,w,h))]
    if x1<=x0 or y1<=y0:return None
    src=scan[y0:y1,x0:x1].min(axis=2)
    bg=ref[y0:y1,x0:x1].min(axis=2)
    radius=max(2,round(w*.003))
    paper=cv2.erode(bg,np.ones((radius*2+1,radius*2+1),np.uint8))
    novel=((paper.astype(np.int16)-src>40)&(src<195)).astype(np.uint8)
    _,labels,stats,centroids=cv2.connectedComponentsWithStats(novel,connectivity=8)
    core=q.get('write_box') or slot
    min_height=max(7,round(h*.35*(core[3]-core[1])))
    row_y=center(core)[1]
    neighbors=[p for p in peers if p['id']!=q['id'] and p.get('page')==q.get('page')
               and valid_box(anchor(p)) and min(right,anchor(p)[2])>max(left,anchor(p)[0])]
    own=evidence or {}
    inside=False;outside=[]
    for label,(x,y,width,height,count) in enumerate(stats[1:],1):
        if (height<min_height or height>h*.048 or width<max(4,w*.004) or width>w*.043
            or not .12<=width/height<=1.65 or count<max(10,w*h*.000010)
            or not .08<=count/(height*width)<=.77):continue
        b=[(x0+x)/w,(y0+y)/h,(x0+x+width)/w,(y0+y+height)/h]
        cx,cy=(centroids[label]+[x0,y0])/[w,h]
        if not top-.002<cy<bottom+.002:continue
        if left<=cx<=right:
            inside=True
            continue
        if not (b[2]<left-.002 or b[0]>right+.002):continue
        if neighbor_owns(b,q,peers,own):continue
        if any(abs(cy-center(anchor(p))[1])+1/h<abs(cy-row_y)
               or (valid_box(n:=own.get(p['id'],{}).get('ink_bbox')) and intersects(b,n))
               for p in neighbors):continue
        # For a ruled answer cell, strokes across a printed vertical divider
        # belong to a different column, even when the rows share a baseline.
        if q.get('pdf_geometry_kind')!='parentheses':
            a1,a2=sorted((x0+x+width//2,round((left+right)*w/2)))
            a1,a2=max(x0,a1),min(x1,a2)
            lo=max(y0,round(top*h));hi=min(y1,round(bottom*h))
            if a2>a1 and hi>lo and (bg[lo-y0:hi-y0,a1-x0:a2-x0]<185).mean(axis=0).max()>=.84:continue
        # Compare the component to nearby shifted print, including ruled lines.
        # The initial subtraction already masks the exact template pixels.
        radius=max(5,round(w*.012))
        gx,gy=x0+x,y0+y
        component=(labels[y:y+height,x:x+width]==label).astype(np.uint8)
        nearby=(ref[max(0,gy-radius):min(h,gy+height+radius),
                    max(0,gx-radius):min(w,gx+width+radius)].min(axis=2)<185).astype(np.uint8)
        nearby=cv2.dilate(nearby,np.ones((3,3),np.uint8))
        coverage=cv2.matchTemplate(nearby,component,cv2.TM_CCORR).max()/count
        similarity=cv2.matchTemplate(nearby,component,cv2.TM_CCORR_NORMED).max()
        if coverage>=.92 and similarity>=.50:continue
        outside.append((count,b))
    if inside and outside and (not require_unique or len(outside)==1):
        return [float(z) for z in max(outside,key=lambda a:a[0])[1]]
    return None


def clean_choice_ink(q,evidence,scan,ref,peers=(),byid=None):
    """Conservative eligibility for independently re-reading an in-slot letter."""
    box=evidence.get('ink_bbox')
    slot=anchor(q)
    if (scan is None or ref is None or scan.shape!=ref.shape or evidence.get('ink_state')!='ink'
        or not valid_box(box) or not valid_box(slot) or fraction(box,slot)<.80
        or (evidence.get('ink_core_fraction') or 0)<.85
        or neighbor_owns(box,q,peers,byid or {})):
        return False
    h,w=scan.shape[:2]
    x,y,u,v=[round(z*n) for z,n in zip(box,(w,h,w,h))]
    if u-x<4 or v-y<7 or not .18<=(u-x)/(v-y)<=1.25:
        return False
    src=scan[y:v,x:u].min(axis=2)
    bg=ref[y:v,x:u].min(axis=2)
    bg=cv2.erode(bg,np.ones((3,3),np.uint8))
    mask=((bg.astype(np.int16)-src>30)&(src<205)).astype(np.uint8)
    _,_,stats,_=cv2.connectedComponentsWithStats(mask,connectivity=8)
    substantial=[area for *_,area in stats[1:] if area>=max(7,mask.size*.035)]
    return len(substantial)==1 and .12<=mask.mean()<=.49


def compact_slot_ink(q,scan,ref):
    """Recover a compact in-slot stroke after suppressing shifted ruled lines."""
    slot=anchor(q)
    if not valid_box(slot) or scan.shape!=ref.shape:return None
    h,w=scan.shape[:2]
    x,y,u,v=[round(z*n) for z,n in zip(slot,(w,h,w,h))]
    if u<=x or v<=y:return None
    radius=max(3,round(w*.0045))
    a,c=max(0,x-radius),max(0,y-radius)
    bg=ref[c:min(h,v+radius),a:min(w,u+radius)].min(axis=2)
    bg=cv2.erode(bg,np.ones((2*radius+1,2*radius+1),np.uint8))[y-c:v-c,x-a:u-a]
    src=scan[y:v,x:u].min(axis=2)
    mask=((bg.astype(np.int16)-src>40)&(src<195)).astype(np.uint8)
    _,_,stats,_=cv2.connectedComponentsWithStats(mask,connectivity=8)
    components=[s for s in stats[1:] if s[4]>=max(12,round(w*h*.000012))]
    if len(components)!=1:return None
    l,t,d,e,_=map(int,components[0])
    if (e<max(7,(v-y)*.35) or e>(v-y)*.98 or d<4 or not .16<=d/e<=1.65
        or l==0 or l+d>=u-x):
        return None
    return [(x+l)/w,(y+t)/h,(x+l+d)/w,(y+t+e)/h]


def snap_to_unique_ink(box,q,scan,ref,kind):
    """Correct a coarse model rectangle using isolated ink near that position."""
    from math import ceil,floor

    h,w=scan.shape[:2]
    slot=q['write_box']
    sx,sy=center(box)
    if abs(sy-center(slot)[1])>max(.014,(slot[3]-slot[1])*.65):return None
    l=max(0,floor((box[0]-.061)*w));r=min(w,ceil((box[2]+.061)*w))
    t=max(0,floor((box[1]-.012)*h));b=min(h,ceil((box[3]+.012)*h))
    src=scan[t:b,l:r].min(axis=2)
    radius=max(2,round(w*.0035))
    a,c=max(0,l-radius),max(0,t-radius)
    background=ref[c:min(h,b+radius),a:min(w,r+radius)].min(axis=2)
    bg=cv2.erode(background,np.ones((2*radius+1,2*radius+1),np.uint8))[t-c:b-c,l-a:r-a]
    mask=((bg.astype(np.int16)-src>36)&(src<205)).astype(np.uint8)
    _,_,stats,_=cv2.connectedComponentsWithStats(mask,connectivity=8)
    found=[]
    for x,y,width,height,count in stats[1:]:
        if (width<5 or height<max(8,.004*h) or height>.060*h or width>.066*w
            or count<max(12,w*h*.000015) or not .13<=width/height<=1.65):continue
        if y==0 or y+height>=b-t:continue
        candidate=[float((l+x)/w),float((t+y)/h),float((l+x+width)/w),float((t+y+height)/h)]
        cx,cy=center(candidate)
        if abs(cy-center(slot)[1])>max(.011,.52*(slot[3]-slot[1])):continue
        if kind=='large' and not slot[0]-.012<=cx<=slot[2]+.012:continue
        if kind in ('mixed','wide'):
            if sx<slot[0] and cx>=slot[0]:continue
            if sx>slot[2] and cx<=slot[2]:continue
        if abs(cx-sx)>.068:continue
        found.append((abs(cx-sx)+abs(cy-sy)*.6,candidate))
    found.sort(key=lambda item:item[0])
    if found and (len(found)==1 or found[1][0]-found[0][0]>.014):
        return found[0][1]
    return None
