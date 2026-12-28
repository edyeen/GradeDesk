"""Locate answer slots using printed rows and independently measured teacher ink."""
import copy
from difflib import SequenceMatcher
import re

import cv2
import numpy as np

from core.geometry import decode, encode
from core.marks import valid_box
from core.row_geometry import SHORT, glyph_runs

SOURCE = 'teacher_ink_v119'
NUMBER = re.compile(r'^\s*[()（）\s]*(\d{1,3})\s*[.．、:：)）]\s*')
MIN_SAMPLES = 5
TARGET_SAMPLES = 9


def colour_ink(image):
    r,g,b=image.astype(np.int16).transpose(2,0,1)
    return ((r-np.maximum(g,b)>32)&(r>90)) | ((b-np.maximum(r,g)>32)&(b>85))


def handwritten_boxes(mask):
    h,w=mask.shape
    # Connect letters horizontally, with at most one extra pixel on either row edge.
    radius=max(11,min(24,round(w*.010)))
    spread=cv2.dilate(mask.astype(np.uint8),np.ones((3,2*radius+1),np.uint8))
    _,labels,stats,_=cv2.connectedComponentsWithStats(spread)
    boxes=[]
    for label,(x,y,dw,dh,_) in enumerate(stats[1:],1):
        if not 4<=dh<=max(20,.07*h):continue
        yy,xx=np.nonzero(mask[y:y+dh,x:x+dw] & (labels[y:y+dh,x:x+dw]==label))
        if len(xx)<12 or np.ptp(yy)<3 or np.ptp(xx)<2:continue
        boxes.append([(x+int(xx.min()))/w,(y+int(yy.min()))/h,
                      (x+int(xx.max())+1)/w,(y+int(yy.max())+1)/h])
    return boxes


def _local_align_to_ref(ref_rgb, im_rgb):
    """Remove sub-pixel / 1-3px local paper curl & feeder stretch before synthesis."""
    h,w=ref_rgb.shape[:2]
    if min(h,w)<400 or im_rgb.shape!=ref_rgb.shape:return im_rgb
    ref_g=cv2.cvtColor(ref_rgb,cv2.COLOR_RGB2GRAY)
    im_g=cv2.cvtColor(im_rgb,cv2.COLOR_RGB2GRAY)
    ys=np.linspace(.05*h,.95*h,16).astype(int)
    xs=np.linspace(.06*w,.94*w,10).astype(int)
    rx,ry=max(20,round(w*.030)),max(14,round(h*.014))
    rad=max(6,round(w*.005))
    pts=[];shifts=[]
    for cy in ys:
        for cx in xs:
            x0,y0,x1,y1=cx-rx,cy-ry,cx+rx,cy+ry
            if x0-rad<0 or y0-rad<0 or x1+rad>=w or y1+rad>=h:continue
            patch=ref_g[y0:y1,x0:x1]
            if (patch<165).mean()<.025 or patch.std()<24:continue
            win=im_g[y0-rad:y1+rad,x0-rad:x1+rad]
            res=cv2.matchTemplate(win,patch,cv2.TM_CCOEFF_NORMED)
            _,peak,_,(u,v)=cv2.minMaxLoc(res)
            if peak<.68:continue
            du,dv=float(u),float(v)
            if 0<u<res.shape[1]-1:
                l,c,r=float(res[v,u-1]),float(res[v,u]),float(res[v,u+1])
                if abs(l-2*c+r)>1e-6:du+=.5*(l-r)/(l-2*c+r)
            if 0<v<res.shape[0]-1:
                t,c,b=float(res[v-1,u]),float(res[v,u]),float(res[v+1,u])
                if abs(t-2*c+b)>1e-6:dv+=.5*(t-b)/(t-2*c+b)
            pts.append([cx/w,cy/h]);shifts.append([du-rad,dv-rad])
    if len(pts)<12:return im_rgb
    pts=np.asarray(pts,np.float64);shifts=np.asarray(shifts,np.float64)
    d2_s=((pts[:,None,0]-pts[None,:,0])/.14)**2+((pts[:,None,1]-pts[None,:,1])/.08)**2
    wt_s=np.exp(-.5*d2_s)
    pred_s=(wt_s@shifts)/(wt_s.sum(1,keepdims=True)+1e-3)
    inlier=np.minimum(1.0,1.5/np.maximum(.01,np.linalg.norm(shifts-pred_s,axis=1)))**2
    gy,gx=np.mgrid[0:1:33j,0:1:17j]
    d2=((gx[...,None]-pts[:,0])/.14)**2+((gy[...,None]-pts[:,1])/.08)**2
    wt=np.exp(-.5*d2)*inlier[None,None,:]
    grid=np.clip((wt@shifts)/np.maximum(.5,wt.sum(2,keepdims=True)),-rad,rad).astype(np.float32)
    dx_full=cv2.resize(grid[:,:,0],(w,h),interpolation=cv2.INTER_CUBIC)
    dy_full=cv2.resize(grid[:,:,1],(w,h),interpolation=cv2.INTER_CUBIC)
    map_x=(np.arange(w,dtype=np.float32)[None,:]+dx_full).astype(np.float32)
    map_y=(np.arange(h,dtype=np.float32)[:,None]+dy_full).astype(np.float32)
    return cv2.remap(im_rgb,map_x,map_y,interpolation=cv2.INTER_CUBIC,
                     borderMode=cv2.BORDER_CONSTANT,borderValue=(255,255,255))


def synthesize_virtual_blank(aligned_pages):
    """Sharp persistent-print consensus after local sub-pixel alignment and brightness normalization."""
    if len(aligned_pages)<MIN_SAMPLES:raise ValueError('黑笔答案卷至少需要 5 张已对齐的学生卷')
    shape=aligned_pages[0].shape
    if any(im.shape!=shape for im in aligned_pages):raise ValueError('学生卷与参考图像的对齐尺寸不同')
    ref=aligned_pages[0]
    refined=[ref]+[_local_align_to_ref(ref,im) for im in aligned_pages[1:]]
    gains=[]
    for im in refined:
        # A white margin occupies a large area. A percentile resists dark scans
        # and keeps black printed pixels dark.
        light=max(1,float(np.percentile(cv2.cvtColor(im,cv2.COLOR_RGB2GRAY),95)))
        gains.append(255/light)
    n=len(refined)
    # Persistent printed ink aligns across >=72% of sheets after local refinement;
    # keep those pixels at crisp median darkness while erasing handwriting at p85.
    min_votes=max(3,int(np.ceil(n*.72)))
    # Avoid a stack of full-size float images when scanning at 300 DPI.
    out=np.empty(shape,dtype=np.uint8)
    for y in range(0,shape[0],96):
        stack=np.stack([np.minimum(255,np.rint(im[y:y+96].astype(np.float32)*gain)).astype(np.uint8)
                        for im,gain in zip(refined,gains)],axis=0)
        gray_stack=.299*stack[...,0]+.587*stack[...,1]+.114*stack[...,2]
        is_print=(gray_stack<195).sum(axis=0)>=min_votes
        p50=np.percentile(stack,50,axis=0)
        p85=np.percentile(stack,85,axis=0)
        out[y:y+96]=np.clip(np.rint(np.where(is_print[...,None],p50,p85)),0,255).astype(np.uint8)
    return out


def repair_printed_lines(cleared, affected, samples):
    """Restore only broken printed ruling under colour, never copy student text."""
    if len(samples)<MIN_SAMPLES:return cleared
    h,w=cleared.shape[:2]
    length=max(17,round(w*.018))
    line=np.ones((1,length),np.uint8)
    votes=np.zeros((h,w),np.uint8)
    for im in samples[:7]:
        gray=cv2.cvtColor(im,cv2.COLOR_RGB2GRAY)
        lines=cv2.morphologyEx((gray<185).astype(np.uint8),cv2.MORPH_OPEN,line)
        votes+=cv2.dilate(lines,np.ones((3,1),np.uint8))
    gray=cv2.cvtColor(cleared,cv2.COLOR_RGB2GRAY)
    dark=(gray<185).astype(np.uint8)
    # Require visible teacher ruling on both sides of every repaired gap.
    horizontal=cv2.morphologyEx(dark,cv2.MORPH_OPEN,np.ones((1,max(5,length//3)),np.uint8))
    gap=cv2.morphologyEx(horizontal,cv2.MORPH_CLOSE,np.ones((1,length*2+1),np.uint8),
                         borderType=cv2.BORDER_CONSTANT,borderValue=0)
    heal=(gap>0)&(affected>0)&(votes>=min(7,len(samples))-1)&(dark==0)
    repaired=cleared.copy()
    repaired[heal]=cv2.erode(gray,np.ones((1,length*2+1),np.uint8))[heal,None]
    return repaired


def black_ink(teacher,blank):
    a=cv2.cvtColor(teacher,cv2.COLOR_RGB2GRAY)
    b=cv2.cvtColor(blank,cv2.COLOR_RGB2GRAY)
    printed=cv2.dilate((b<190).astype(np.uint8),np.ones((3,3),np.uint8))
    return (a<185)&(b.astype(np.int16)-a>43)&(printed==0)


def is_teacher_page(page):
    return bool(page.get('teacher_layout') or page.get('report_teacher_sheet'))


def _strong_colour_ink(image):
    """Suppress thin CIS-scanner RGB fringing around black printed text."""
    r,g,b=image.astype(np.int16).transpose(2,0,1)
    mx=np.maximum(np.maximum(r,g),b)
    mn=np.minimum(np.minimum(r,g),b)
    dr=r-np.maximum(g,b)
    db=b-np.maximum(r,g)
    raw=((dr>42)&(r>90)&(dr>0.34*r)) | ((db>42)&(b>85)&(db>0.34*b))
    if not raw.any():return raw
    neutral_dark=(mx<130)&((mx-mn)<28)
    near_print=cv2.dilate(neutral_dark.astype(np.uint8),np.ones((5,5),np.uint8))>0
    vivid=((dr>55)&(dr>0.48*r)) | ((db>55)&(db>0.48*b))
    cleaned=raw & (~near_print | vivid)
    if min(image.shape[:2])>=1200:
        cleaned=cv2.morphologyEx(cleaned.astype(np.uint8),cv2.MORPH_OPEN,np.ones((2,2),np.uint8))>0
    return cleaned


def detects_coloured_answers(pages):
    for page in pages:
        if page.get('paper_reference') or page.get('reference_kind'):continue
        boxes=handwritten_boxes(_strong_colour_ink(decode(page)))
        if len([b for b in boxes if b[1]>=.14 and b[2]-b[0]<.45])>=3:return True
    return False


def prepare_page(page,samples=()):
    image=decode(page)
    if page.get('teacher_layout') in ('colour','consensus') and page.get('clean_reference'):
        clean=page['clean_reference']
        mask=colour_ink(image) if page['teacher_layout']=='colour' else black_ink(image,decode(clean))
        return clean,mask
    mask=colour_ink(image)
    if len(handwritten_boxes(mask))>=2:
        affected=cv2.dilate(mask.astype(np.uint8),np.ones((3,3),np.uint8))
        # Estimate nearby paper brightness without dragging adjacent dark
        # print into the stroke. Preserve existing neutral printed pixels.
        gray=cv2.cvtColor(image,cv2.COLOR_RGB2GRAY)
        affected[(gray<155)&~mask]=0
        nearby=cv2.dilate(image.min(axis=2),np.ones((13,13),np.uint8))
        background=cv2.GaussianBlur(nearby,(5,5),0)
        cleared=image.copy()
        cleared[affected!=0]=background[affected!=0,None]
        cleared=repair_printed_lines(cleared,affected,samples)
        mode='colour'
    elif len(samples)>=MIN_SAMPLES:
        cleared=synthesize_virtual_blank(samples)
        mask=black_ink(image,cleared)
        mode='consensus'
    else:
        page['teacher_layout']='awaiting_samples'
        return None,None
    clean=encode(cleared,'教师卷 · 虚拟空白底图')
    if page.get('pdf_mm'):clean['pdf_mm']=page['pdf_mm']
    page.update(teacher_layout=mode,clean_reference=clean,report_teacher_sheet=True)
    return clean,mask


def centre(b):
    return (b[1]+b[3])/2


def clean_text(s):
    return ''.join(c for c in s.casefold() if c.isalnum())


def choice_question(q):
    from core.choices import has_choice_rubric
    return bool(SHORT.search(q.get('type','')) or has_choice_rubric(q))


def printed_anchor(q,rows):
    prompt=str(q.get('prompt') or '')
    prefix=re.split(r'[_＿]{2,}',prompt,1)[0]
    number=NUMBER.match(str(q.get('label',''))) or NUMBER.match(prompt)
    target=clean_text(NUMBER.sub('',prefix))
    if len(target)<2:return None
    hits=[]
    for r in rows:
        text=r['text'];n=NUMBER.match(text)
        if r.get('score',0)<.72 or (number and (not n or n[1]!=number[1])):continue
        actual=clean_text(NUMBER.sub('',text))
        if len(target)<5 and target!=actual:continue
        sim=SequenceMatcher(None,target,actual).ratio()
        if actual==target:sim=1
        if sim>=.83:hits.append((sim,r))
    hits.sort(key=lambda pair:pair[0],reverse=True)
    if not hits or (len(hits)>1 and hits[0][0]-hits[1][0]<.07):return None
    return hits[0][1]


def slot_from_brackets(gray,printed,ink):
    px,py,pu,pv=printed
    x,y,u,v=ink
    intervals=glyph_runs(gray,[max(0,x-.028),py,min(1,u+.025),pv])
    mid=(x+u)/2
    pairs=[(left,right) for left,right in zip(intervals,intervals[1:])
           if left[1]<=mid<=right[0] and .023<=right[0]-left[1]<=.087
           and max(left[1]-left[0],right[1]-right[0])<=.015]
    if len(pairs)!=1:return None
    left,right=pairs[0]
    return [left[1]-.001,min(y,py)-.002,right[0]+.001,max(v,pv)+.002]


def bind_page(qs,clean,mask):
    from core.auto_layout import answer_lines, ocr_rows
    rows=ocr_rows(clean)
    lines=answer_lines(clean)
    gray=cv2.cvtColor(decode(clean),cv2.COLOR_RGB2GRAY)
    boxes=handwritten_boxes(mask)
    anchored=[(q,r) for q in qs if (r:=printed_anchor(q,rows))]
    proposals={}
    for q,r in anchored:
        if q.get('layout_source')=='manual' or q.get('layout_confirmed'):continue
        px,py,pu,pv=r['box']; h=pv-py
        short=choice_question(q)
        below=not short and not re.search(r'[_＿]{2,}',q.get('prompt',''))
        neighbour=min((s['box'][0] for _,s in anchored if s is not r
                       and s['box'][0]>pu and abs(centre(s['box'])-centre(r['box']))<h*.8),default=1)
        candidates=[]
        for i,(x,y,u,v) in enumerate(boxes):
            cy=(y+v)/2
            if abs(cy-centre(r['box']))>max(.025,1.4*h) or u>neighbour:continue
            if short:
                if not(px-.10<=x<=px+.043) or u>px+.105 or u-x>.085:continue
                score=abs(cy-centre(r['box']))+max(0,x-px)*.15
            elif below:
                if not(pv-.003<=cy and px-.018<=x<=px+.10):continue
                score=abs(cy-pv)+abs(x-px)*.18
            else:
                if x<pu-.014 or x>pu+.115:continue
                score=abs(cy-centre(r['box']))+abs(x-pu)*.22
            # A one-character response is unlikely to own a whole sentence.
            length=len(str(q.get('answer','')).strip())
            if length<=1 and not short:score+=max(0,u-x-.09)
            candidates.append((score,i))
        candidates.sort()
        if candidates and (len(candidates)==1 or candidates[1][0]-candidates[0][0]>=.003):
            proposals[q['id']]=(candidates[0][1],r,below,short,neighbour)
    owners={}
    for i,*_ in proposals.values():owners[i]=owners.get(i,0)+1
    for q in qs:
        if q.get('layout_source')=='manual' or q.get('layout_confirmed'):continue
        q['layout_source']=None
        q['auto_layout_note']='教师墨迹未能与本题印刷题干唯一对应'
        if q['id'] not in proposals:continue
        i,r,below,short,neighbour=proposals[q['id']]
        if owners[i]!=1:continue
        p=r['box'];ink=boxes[i][:]
        if short:
            bound=slot_from_brackets(gray,p,ink)
            if not bound:continue
        else:
            x,y,u,v=ink
            # Rejoin a long answer broken into several components along the
            # same row. Stop at the next printed column and at reserved ink.
            if below:
                for j,b in enumerate(boxes):
                    if j==i or j in owners or not u<=b[0]<=u+.038 or b[2]>neighbour:continue
                    if abs(centre(b)-centre(ink))<.009:
                        y,u,v=min(y,b[1]),b[2],max(v,b[3])
            nearby=[l for l in lines if p[0]-.008<=l[0]<=u+(.045 if below else 0)
                    and l[0]<neighbour and l[2]<=neighbour+.001
                    and y+.004<=l[1]<=v+.009 and l[2]>x+.012
                    and (below or l[0]>=p[2]-.017)]
            measured=min(nearby,key=lambda l:abs(l[1]-v)+abs(l[0]-x)*.25,default=None)
            left=min(x-.004,measured[0]) if measured else x-.007
            right=max(u+.007,measured[2]) if measured else u+.014
            # Respect a printed suffix after an inline blank.
            edge=min((s['box'][0] for s in rows if s is not r and s['box'][0]>=u-.005
                      and abs(centre(s['box'])-centre(p))<.008),default=neighbour)
            # An open response belongs on its measured next row.
            if below:edge=neighbour
            bound=[left,min(y,p[1] if not below else y)-.004,min(right,edge),max(v,measured[1] if measured else v)+.004]
        bound=[float(max(0,min(1,d))) for d in bound]
        if not valid_box(bound):continue
        number=r['box'][:]
        if not below:
            # Fitted from the measured item row, never copied from AI coordinates.
            end=p[0]+min(.019,(p[2]-p[0])*.24)
            if short:end=max(bound[2]+.004,end)
            number[0]=max(p[0],bound[2]+.001) if short else p[0]
            number[2]=min(p[2],max(number[0]+.007,end))
        q.update(write_box=bound,bbox=bound[:],number_bbox=number if valid_box(number) else None,
                 prompt_bbox=p[:],layout_source=SOURCE,layout_confirmed=False,
                 ink_row_y=centre(bound),anchor=[(bound[0]+bound[2])/2,centre(bound)])
        for key in ('read_region','choice_slot_box','auto_layout_note','native_binding_conflict',
                    'native_multi_review','pdf_layout_note'):
            q.pop(key,None)
        if short:q['choice_slot_box']=bound[:]

    from core.printed_choices import numbered_slot
    from core.choices import single_letter
    for q in qs:
        # Layout is established before the teacher confirms the grading rubric.
        if q.get('layout_source') or q.get('layout_confirmed'):continue
        if not (choice_question(q) or single_letter(q.get('answer'))):continue
        located=numbered_slot(q,rows,boxes,gray,lines)
        if not located:continue
        bound,number,p=located
        q.update(write_box=bound,bbox=bound[:],choice_slot_box=bound[:],number_bbox=number,
                 prompt_bbox=p[:],layout_source=SOURCE,layout_confirmed=False,
                 anchor=[(bound[0]+bound[2])/2,centre(bound)],ink_row_y=centre(bound))
        for key in ('read_region','auto_layout_note','native_binding_conflict','native_multi_review','pdf_layout_note'):
            q.pop(key,None)

    # Take the midpoint between independently matched rows in the same
    # lane. The neighboring row must never be part of the core writing slot.
    slots=[(q,q['write_box'][:]) for q in qs if q.get('layout_source')==SOURCE]
    for q,box in slots:
        x,y,u,v=box
        cy=centre(box)
        for other,b in slots:
            if other is q or not (max(x,b[0])<min(u,b[2]) and max(y,b[1])<min(v,b[3])):continue
            mid=(cy+centre(b))/2
            if centre(b)>cy:v=min(v,mid)
            elif centre(b)<cy:y=max(y,mid)
        if (y,v)!=(box[1],box[3]) and v-y>.008:
            new_box=[x,y,u,v]
            q.update(write_box=new_box,bbox=new_box[:],anchor=[(x+u)/2,centre(new_box)],ink_row_y=centre(new_box))
            if q.get('choice_slot_box'):q['choice_slot_box']=new_box[:]


def build_layout(questions,pages,samples,progress):
    from core.answer_location import reliable_question
    out=copy.deepcopy(questions)
    report=[]
    for side,page in enumerate(pages,1):
        qs=[q for q in out if q['page']==side]
        clean,mask=prepare_page(page,samples.get(side,()))
        if clean:
            progress(f'教师答案卷第{side}面：核对印刷题干与手写答案框')
            bind_page(qs,clean,mask)
        else:
            for q in qs:
                if q.get('layout_source')=='manual' or q.get('layout_confirmed'):continue
                q['layout_source']=None
                q['auto_layout_note']='黑笔教师卷须先导入至少 5 张可对齐的学生卷，或手工确认题框'
        report.append({'page':side,'local':sum(reliable_question(q) for q in qs),'total':len(qs)})
    return out,report


def aligned_samples(project,batch_id=None,*,cancel=None):
    """Gather up to TARGET_SAMPLES distinct, well-aligned student pages per side (min MIN_SAMPLES)."""
    from core.scan_alignment import prepare_submission
    pages=project['blank']
    needed={side for side,p in enumerate(pages,1)
            if not (p.get('teacher_layout') in ('colour','consensus') and p.get('clean_reference'))}
    candidates={side:[] for side in needed}
    if not needed:return {}
    subs=project.get('submissions',[])
    if len(subs)<MIN_SAMPLES:return {side:[] for side in needed}
    seen={side:set() for side in needed}
    from core.image_store import image_base64_hash
    saved={r['submission']:r for r in project.get('runs',[]) if not r.get('comparison_only')
           and r.get('coordinate_space')=='template'}
    shapes={side:decode(pages[side-1]).shape for side in needed}
    basis_hashes={side:image_base64_hash(pages[side-1]) for side in needed}
    pool_limit=TARGET_SAMPLES+3
    for index,sub in enumerate(subs):
        if cancel is not None and cancel.is_set():
            return {}
        if not needed:break
        if sub.get('excluded') or (batch_id and sub.get('batch_id')!=batch_id):continue
        sides=needed.intersection(sub.get('mapping',()))
        sides={s for s in sides if image_base64_hash(sub['pages'][sub['mapping'].index(s)]) not in seen[s]}
        if not sides:continue
        run=saved.get(index,{})
        cache=run.get('review_pages',{})
        regs=run.get('registrations',{})
        if any(str(s) not in cache or not regs.get(str(s),{}).get('alignment_checked') or
               regs.get(str(s),{}).get('print_frame') for s in sides):
            try:
                prep=prepare_submission(pages,sub,[])
                cache={str(side):view for side,(view,_) in prep.items()}
                regs={str(side):reg for side,(_,reg) in prep.items()}
            except (ValueError,cv2.error):continue
        for side in sides:
            im=decode(cache[str(side)])
            if im.shape==shapes[side]:
                digest=image_base64_hash(sub['pages'][sub['mapping'].index(side)])
                reg=regs.get(str(side),{})
                err=float(reg.get('heldout_p95_px',reg.get('residual_px',0.0)) or 0.0)
                is_basis=digest==basis_hashes[side]
                candidates[side].append((0 if is_basis else 1,err,len(candidates[side]),im))
                seen[side].add(digest)
        needed={side for side in needed if len(candidates[side])<pool_limit}
        if not needed:break
    result={}
    for side,items in candidates.items():
        items.sort(key=lambda t:(t[0],t[1],t[2]))
        result[side]=[im for _,_,_,im in items[:TARGET_SAMPLES]]
    return result


def overlap(a,b,*,iou=False):
    inter=max(0,min(a[2],b[2])-max(a[0],b[0]))*max(0,min(a[3],b[3])-max(a[1],b[1]))
    aa=(a[2]-a[0])*(a[3]-a[1]);ba=(b[2]-b[0])*(b[3]-b[1])
    return inter/(aa+ba-inter if iou else min(aa,ba))


def validate_template_layout_before_batch(project,pages,questions):
    from core.answer_location import reliable_question
    teacher=project.get('teacher_answer_source') or any(map(is_teacher_page,pages))
    issues={};masks={}
    for side,page in enumerate(pages,1):
        if page.get('teacher_layout') in ('colour','consensus') and page.get('clean_reference'):
            raw=decode(page)
            masks[side]=colour_ink(raw) if page['teacher_layout']=='colour' else black_ink(raw,decode(page['clean_reference']))
    def flag(q, text):
        key=q['id']
        issues.setdefault(key,[]).append(text)
    accepted=[]
    for q in questions:
        box=q.get('write_box')
        if not reliable_question(q):flag(q,'书写区尚未可靠定位')
        if q.get('vision_candidate') and q.get('layout_source')!='manual' and not q.get('layout_confirmed'):
            flag(q,'本地题框与视觉复核位置不同，请核对后确认')
        if q.get('native_binding_conflict') and q.get('layout_source')!='manual':flag(q,'与印刷题号或题组不符')
        if not valid_box(box):
            flag(q,'缺少有效书写框')
            continue
        number=q.get('number_bbox')
        if valid_box(number) and overlap(box,number,iou=True)>.60:flag(q,'书写框覆盖题号')
        if choice_question(q) and box[2]-box[0]<.02:flag(q,'选项书写框过窄')
        for prev,prior in accepted:
            if q['page']==prev['page'] and overlap(box,prior)>.58:
                flag(q,f'与 {prev.get("label",prev["id"])} 书写框重叠')
                flag(prev,f'与 {q.get("label",q["id"])} 书写框重叠')
        accepted.append((q,box))
        mask=masks.get(q['page'])
        if teacher and mask is None and q.get('layout_source')!='manual' and not q.get('layout_confirmed'):
            flag(q,'未生成可验证的教师墨迹底图')
        if mask is not None and not q.get('omr_boxes') and str(q.get('answer') or '').strip():
            h,w=mask.shape;x,y,u,v=box
            n=np.count_nonzero(mask[int(y*h):int(np.ceil(v*h)),int(x*w):int(np.ceil(u*w))])
            if n<max(12,.002*(v-y)*(u-x)*h*w):flag(q,'框内未找到足够教师答案墨迹')
    return [(q.get('label',q['id']),issues[q['id']]) for q in questions if q['id'] in issues]
