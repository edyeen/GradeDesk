"""Local handwriting evidence in the blank scan's physical coordinate system."""
import math
from collections import defaultdict

import cv2
import numpy as np

from core.marks import valid_box
from core.answer_location import ink_row_center,reliable_question,reading_window
from core.regions import section as section_key


def ink_reference_page(template):
    # 学生卡只提供题位。旧项目的纸面标记或附带底图都不能证明它是空白卡。
    if template.get('student_card_template'):
        return None
    if template.get('teacher_layout') in ('colour','consensus') and template.get('clean_reference'):
        return template['clean_reference']
    if template.get('student_consensus'):
        return template.get('clean_reference') or template
    return template if template.get('paper_reference')=='physical_blank_v093' else None


def _gray(rgb):
    # Min channel retains blue/red ink that luminance alone can wash out.
    return rgb.min(axis=2)


def _rect(box,w,h):
    return (max(0,math.floor(box[0]*w)),max(0,math.floor(box[1]*h)),
            min(w,math.ceil(box[2]*w)),min(h,math.ceil(box[3]*h)))


def _areas(boxes,x,y):
    return (x>=boxes[0]) & (x<boxes[2]) & (y>=boxes[1]) & (y<boxes[3])


def _crosses_bracket(q,box,core_fraction,tolerance):
    """只对扫描单选题检查横向偏写，字母向上、向下伸出不据此拦截。"""
    slot=q.get('choice_slot_box')
    if (q.get('layout_source')!='ocr_parentheses_v096' or not valid_box(slot)
            or q.get('layout_confirmed') or q.get('answer_slot') or q.get('omr_boxes')
            or core_fraction>=.68):
        return False
    # 除了格内笔墨不足，还须有至少三分之一字宽跨过同一侧括号，且排除配准误差。
    overhang=max(slot[0]-box[0],box[2]-slot[2])
    if overhang<=tolerance or 3*overhang<box[2]-box[0]:return False
    from core.choices import choice_key
    return bool(choice_key(q))


def _supported(reference,registration):
    """Mask scan coverage in reference pixels, including inverse-warp margins."""
    h,w=reference.shape[:2]
    if not registration:return np.ones((h,w),np.uint8)
    m=registration.get('homography') or registration.get('matrix')
    dims=registration.get('target_size') or registration.get('scan_size')
    if not m or not dims:return np.ones((h,w),np.uint8)
    mask=np.ones((dims[1],dims[0]),np.uint8)
    from core.geometry import warp_registered
    return warp_registered(mask,registration,(w,h),flags=cv2.INTER_NEAREST)


def analyze_ink(reference,student,questions,registration=None,*,capture_ids=()):
    """Return strong ink boxes, conservative no-ink evidence, or uncertainty.

    Printed features are suppressed using the blank image and a small tolerance
    for residual registration error. Each component can belong to one question
    only. Search regions may overlap; ties become review, never duplicate marks.
    """
    if reference.shape!=student.shape:raise ValueError('空白稿与学生页没有对齐到同一纸面')
    h,w=reference.shape[:2]
    scale=max(.55,min(3.,w/1100.))
    ref=_gray(reference);stu=_gray(student)
    coverage=_supported(reference,registration)
    g_ref=float(np.percentile(ref,85));g_stu=float(np.percentile(stu,85))
    shift=g_ref-g_stu
    corrected=np.clip(stu.astype(np.int16)+round(shift),0,255).astype(np.uint8)
    error=(registration or {}).get('heldout_p95_px',(registration or {}).get('residual_px',0))
    # A few nearby pixels protect against thin doubled edges after a small shift.
    radius=max(1,min(round(4*scale),math.ceil(.8*scale+.6*error)))
    near=cv2.erode(ref,cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(2*radius+1,2*radius+1)))
    delta=near.astype(np.int16)-corrected.astype(np.int16)
    strong=(delta>=max(30,round(abs(shift)*.45+21))) & (corrected<=218) & (coverage>0)
    weak=(delta>=15) & (corrected<=238) & (coverage>0)
    # Strip edge specks and flat streaks via connected components. Light
    # morphology reconnects nearby fragments without dilating exported bounds.
    k=max(2,round(scale*2))
    connected=cv2.morphologyEx(strong.astype(np.uint8),cv2.MORPH_CLOSE,
                               cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(k,k)))
    connected|=strong.astype(np.uint8)
    n,labels,stats,_=cv2.connectedComponentsWithStats(connected,connectivity=8)
    rois={}
    evidence={}
    for q in questions:
        qid=q['id'];evidence[qid]={'ink_bbox':None,'ink_state':'unavailable'}
        if valid_box(q.get('write_box')):
            choice=q.get('choice_slot_box')
            core=_rect(choice if valid_box(choice) else q['write_box'],w,h);read=_rect(reading_window(q,{},questions,search=True),w,h)
            # Always include the core when a legacy custom read region is smaller.
            read=(min(core[0],read[0]),min(core[1],read[1]),max(core[2],read[2]),max(core[3],read[3]))
            if q.get('answer_slot'):read=(core[0],read[1],core[2],read[3])
            rois[qid]=(core,read)
    assigned=defaultdict(list); contested=defaultdict(int); overlaps=set(); stray_near=set(); strays=[]
    pixels={}
    byid={q['id']:q for q in questions}
    slots={q['id'] for q in questions if q.get('answer_slot')}
    trusted={q['id']:q for q in questions if reliable_question(q) and q['id'] in rois}
    centers={qid:ink_row_center(byid[qid]) for qid in rois}
    measured={qid for qid in trusted if byid[qid].get('ink_row_y') is not None}
    min_area=max(4,round(7*scale**2))
    def add(qid,xs,ys,own):
        component=(int(xs.min()),int(ys.min()),int(xs.max())+1,int(ys.max())+1,int(len(xs)),int(own))
        assigned[qid].append(component)
        if qid in capture_ids:pixels[id(component)]=(xs,ys)
    for label in range(1,n):
        x,y,cw,ch,area=map(int,stats[label])
        if area<min_area or max(cw,ch)<4*scale or (min(cw,ch)<=max(1,scale) and max(cw,ch)>40*scale):
            continue
        candidates=[]
        # Work only on ROIs the component touches, avoiding full-page per-question masks.
        for qid,(core,read) in rois.items():
            if x>=read[2] or x+cw<=read[0] or y>=read[3] or y+ch<=read[1]:continue
            candidates.append((qid,core,read))
        ys,xs=np.nonzero((labels[y:y+ch,x:x+cw]==label)&strong[y:y+ch,x:x+cw])
        if len(xs)<min_area:continue
        xs=xs+x;ys=ys+y;votes=[]
        cx,cy=float(np.mean(xs)),float(np.mean(ys))
        for qid,core,read in candidates:
            inside=_areas(read,xs,ys);in_core=_areas(core,xs,ys);core_n=int(in_core.sum())
            if inside.sum()<max(min_area,len(xs)*.28):continue
            center=centers[qid]
            target_y=(core[1]+core[3])/2 if center is None else center*h
            dy=abs(cy-target_y)/max(1,core[3]-core[1])
            dx=(abs(cx-(core[0]+core[2])/2) if qid in slots else
                max(core[0]-cx,0,cx-core[2]))/max(1,core[2]-core[0])
            distance=math.hypot(.65*dx,dy)
            votes.append((2.3*core_n/len(xs)+.45*float(inside.mean())-.65*distance,
                          core_n,qid,inside,in_core,distance))
        if not votes:
            strays.append((x,y,x+cw,y+ch,int(len(xs)),label))
            continue
        votes.sort(key=lambda v:v[0],reverse=True)
        best=votes[0]
        _,_,qid,inside,own,distance=best
        if len(votes)>1:
            # Two tall letters may touch across a printed row boundary. Split
            # at a sparse neck only when both measured lanes carry substantial
            # ink and there is an actual valley in the horizontal projection.
            pair=sorted(votes[:2],key=lambda vote:centers[vote[2]] or 0)
            upper,lower=pair;qa,qb=(byid[vote[2]] for vote in pair)
            ca,cb=(rois[vote[2]][0] for vote in pair)
            ay,by=centers[qa['id']],centers[qb['id']]
            if (ay is not None and by is not None and ay<by and qa['id'] not in slots and qb['id'] not in slots and
                reliable_question(qa) and reliable_question(qb) and
                section_key(qa)==section_key(qb) and
                min(ca[2],cb[2])-max(ca[0],cb[0])>=.45*min(ca[2]-ca[0],cb[2]-cb[0]) and
                min(upper[1],lower[1])>=len(xs)*.25 and ch>=(by-ay)*h*1.12):
                mid=(ay+by)*h/2; reach=max(2,round((by-ay)*h*.21))
                lo=max(y+1,round(mid)-reach);hi=min(y+ch-1,round(mid)+reach)
                counts=np.bincount(ys-y,minlength=ch)
                if lo<=hi:
                    cut=min(range(lo,hi+1),key=lambda i:(counts[i-y-1]+counts[i-y],abs(i-mid)))
                    high=min(counts[:cut-y].max(),counts[cut-y:].max())
                    if counts[cut-y-1]+counts[cut-y]<=max(2,high*.62):
                        top=(ys<cut)&upper[3];bottom=(ys>=cut)&lower[3]
                        if min(top.sum(),bottom.sum())>=len(xs)*.25:
                            for v,mask in ((upper,top),(lower,bottom)):
                                add(v[2],xs[mask],ys[mask],(mask&v[4]).sum())
                            continue
        if len(votes)>1 and votes[1][1]>=len(xs)*.18:
            overlaps.add(qid)
        tie=(len(votes)>1 and best[0]-votes[1][0]<.25 and abs(distance-votes[1][5])<.25)
        # Include overflow inside the owned search zone, never the adjacent core.
        other=np.zeros(len(xs),dtype=bool)
        for other_id,core2,_ in candidates:
            if other_id!=qid:other|=_areas(core2,xs,ys)
        select=inside & (~other | own)
        if select.sum()<min_area:
            # Evidence still belongs to only the most plausible question; it
            # remains visible and provisional even with no exclusive pixels.
            select=inside;tie=True
        if tie:contested[qid]+=int(select.sum())
        add(qid,xs[select],ys[select],(select&own).sum())
    # Recover nearby ink outside all old search rectangles. Do not try to
    # attach margin notes or overwrite a neighbouring printed answer.
    for x,y,u,v,count,label in strays:
        if u-x>max(w*.28,1) or v-y>max(h*.065,1):continue
        cx,cy=(x+u)/2,(y+v)/2
        choices=[]
        for qid,q in trusted.items():
            core,_=rois[qid]
            if (q.get('answer_slot') or valid_box(q.get('choice_slot_box'))) and not core[0]<=x<u<=core[2]:
                continue
            dx=max(core[0]-cx,0,cx-core[2])/w
            dy=max(core[1]-cy,0,cy-core[3])/h
            if valid_box(q.get('choice_slot_box')) and (dx>.012 or dy>.014):continue
            if dx>.052 or dy>.021:continue
            # Vertical distance matters more than horizontal overflow.
            distance=math.hypot(dx/.05,dy/.021)
            choices.append((distance,qid))
        choices.sort()
        if not choices:continue
        distance,qid=choices[0]
        if (len(choices)>1 and choices[1][0]-distance<.38) or distance>1.12:
            if count>=min_area*4:stray_near.add(qid)
            continue
        # A provisional capture close to a reliable print anchor can be read;
        # competing ink inside another question's core rules out this rescue.
        if any(other!=qid and x<c2[2] and u>c2[0] and y<c2[3] and v>c2[1]
               for other,(c2,_) in rois.items()):
            if count>=min_area*4:stray_near.add(qid)
            continue
        component=(x,y,u,v,count,0)
        assigned[qid].append(component)
        if qid in capture_ids:
            ys,xs=np.nonzero((labels[y:v,x:u]==label)&strong[y:v,x:u])
            pixels[id(component)]=(xs+x,ys+y)
        evidence[qid]['ink_recovered']=True
    for q in questions:
        qid=q['id']
        if qid not in rois:continue
        core,read=rois[qid];x,y,u,v=read
        if x==u or y==v:continue
        missing=float((coverage[y:v,x:u]==0).mean())
        components=assigned.get(qid,[])
        if any(c[5]>=min_area for c in components):
            # Freehand notes near the word bank or on the next answer line
            # can fall in an expanded window. Keep off-core strokes only when
            # they share the answer's vertical band or touch a trusted stroke.
            height=core[3]-core[1]
            def is_main(c):
                return (c[5]>=min_area if qid not in measured else
                        c[5]>=min_area and c[5]>=c[4]*.40 and c[3]-c[1]<=height*1.8)
            main=[c for c in components if is_main(c)]
            def connected_to_answer(c):
                if c in main:return True
                if qid in measured and c[3]-c[1]>height*1.8:return False
                return ((qid not in measured and c[5]>0) or any(
                    min(c[3],m[3])-max(c[1],m[1])>=max(2,min(c[3]-c[1],m[3]-m[1])*.22) and
                    max(0,m[0]-c[2],c[0]-m[2])<=max(8,1.25*height)
                    for m in main))
            if main:
                kept=[c for c in components if connected_to_answer(c)]
                if qid in trusted and qid not in slots and not valid_box(byid[qid].get('choice_slot_box')):
                    # Follow successive aligned letters, including a separated rewrite.
                    pending=[c for c in components if c not in kept]
                    while pending:
                        added=[c for c in pending if c[3]-c[1]<=height*1.8 and any(
                            min(c[3],m[3])-max(c[1],m[1])>=max(2,.3*min(c[3]-c[1],m[3]-m[1]))
                            and max(0,m[0]-c[2],c[0]-m[2])<=1.6*height for m in kept)]
                        if not added:break
                        kept.extend(added)
                        pending=[c for c in pending if c not in added]
                components=kept
            assigned[qid]=components
        if components:
            box=[min(b[0] for b in components)/w,min(b[1] for b in components)/h,
                 max(b[2] for b in components)/w,max(b[3] for b in components)/h]
            if not any(c[5] for c in components):evidence[qid]['ink_recovered']=True
            total=sum(b[4] for b in components)
            density=total/max(1,(u-x)*(v-y))
            core_fraction=sum(b[5] for b in components)/total
            if contested[qid]>=max(min_area, total*.32):reason='ownership'
            elif missing>.04 or error>5.0*scale or density>.48:reason='scan_quality'
            elif _crosses_bracket(q,box,core_fraction,max(radius,error)/w):
                reason='bracket_edge'
                # 印刷格与书写落点有冲突，不能用题框居中自动解除位置核对。
                evidence[qid]['source_location_conflict']=True
            elif qid in overlaps and core_fraction<.68:reason='minor_overlap'
            else:reason=None
            evidence[qid].update(ink_bbox=box,ink_state='uncertain' if reason else 'ink',
                                 ink_review_reason=reason,ink_core_fraction=core_fraction)
            if qid in capture_ids:
                evidence[qid]['_owned_pixels']=tuple(pixels[id(c)] for c in components)
        elif (qid in stray_near or missing>.02 or abs(shift)>35 or error>4.5*scale or
              int(weak[y:v,x:u].sum())>max(min_area*2,round((u-x)*(v-y)*.012))):
            evidence[qid]['ink_state']='uncertain'
        else:
            evidence[qid]['ink_state']='no_ink'
    # A printed divider can erase the middle of a crossing stroke. Treat
    # nearly touching fragments on opposite sides of a divider as ambiguous.
    # Compare the nearest components, not the whole text envelope.
    bridge=max(4,2*radius+3)
    owned=list(assigned)
    for i,qid in enumerate(owned):
        c1,_=rois[qid]
        for other in owned[i+1:]:
            c2,_=rois[other]
            if (c1[2]<=c2[0] or c2[2]<=c1[0]):
                horizontal=True
            elif (c1[3]<=c2[1] or c2[3]<=c1[1]):
                horizontal=False
            else:continue
            if not horizontal and qid not in slots and other not in slots:
                continue
            def joins(a,b):
                axis=0 if horizontal else 1
                other_axis=1-axis
                gap=max(a[axis]-b[axis+2],b[axis]-a[axis+2])
                overlap=min(a[other_axis+2],b[other_axis+2])-max(a[other_axis],b[other_axis])
                return (0<=gap<=bridge and overlap>=max(2,round(scale*2)) and
                        a[4]>=max(min_area*3,.28*sum(c[4] for c in assigned[qid])) and
                        b[4]>=max(min_area*3,.28*sum(c[4] for c in assigned[other])))
            if any(joins(a,b) for a in assigned[qid] for b in assigned[other]):
                for key in (qid,other):evidence[key].update(ink_state='uncertain',ink_review_reason='ownership')
    return evidence


def owned_ink_image(student,evidence,rect):
    """Show the assigned handwriting with nearby joins preserved at ruled lines."""
    h,w=student.shape[:2]
    x,y,u,v=[round(value*(w if i%2==0 else h)) for i,value in enumerate(rect)]
    mask=np.zeros((v-y,u-x),np.uint8)
    for xs,ys in evidence['_owned_pixels']:
        keep=_areas((x,y,u,v),xs,ys)
        sx,sy=xs[keep],ys[keep]
        mask[sy-y,sx-x]=1
    # Difference detection removes thin bands where the pen crosses print.
    # Keep a narrow local halo to reconnect those strokes in the reading image.
    radius=max(2,round(w*.0035))
    halo=cv2.dilate(mask,cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(2*radius+1,2*radius+1)))
    return np.where(halo[:,:,None],student[y:v,x:u],255).astype(student.dtype)
