"""Native PDF anchors, mapped to the existing physical worksheet template."""
import re,copy,math
from collections import OrderedDict
from threading import Lock
import cv2,numpy as np
from core.geometry import decode,encode,print_gray,warp_registered
from core.image_store import image_base64_hash

_TEMPLATE_FEATURES = OrderedDict()
_FEATURE_LOCK = Lock()

def _features(image, detector):
    scale=min(1,1750/max(image.shape[:2]))
    gray=cv2.resize(print_gray(image),None,fx=scale,fy=scale)
    points,descriptors=detector.detectAndCompute(gray,None)
    return points,descriptors,scale

def _template_features(source,image,detector,provisional):
    key=(image_base64_hash(source),provisional)
    with _FEATURE_LOCK:
        if key not in _TEMPLATE_FEATURES:
            _TEMPLATE_FEATURES[key]=_features(image,detector)
            if len(_TEMPLATE_FEATURES)>4:_TEMPLATE_FEATURES.popitem(last=False)
        _TEMPLATE_FEATURES.move_to_end(key)
        return _TEMPLATE_FEATURES[key]

def normalized_text(s):return ''.join(re.findall(r'[\u4e00-\u9fffA-Za-z0-9]',s)).lower()

def extract_fields(pg):
    from core.native_geometry import extract
    return extract(pg)

def fit_reference(source,target,*,provisional=False,rotation=0,render=True,arrays=None):
    """Fit in original pixels. Prefer affine; use perspective only on evidence."""
    a,b=arrays if arrays is not None else (decode(source),decode(target))
    ha,wa=a.shape[:2];hb,wb=b.shape[:2]
    if rotation:b=cv2.rotate(b,cv2.ROTATE_180)
    if a.shape==b.shape and np.array_equal(a,b) and not rotation:
        M=np.float64([[1,0,0],[0,1,0]])
        return M,{'matrix':M.tolist(),'source_size':[wa,ha],'target_size':[wb,hb],
                  'heldout_p95_px':0.,'band_p95_px':[0.,0.,0.],'identical':True},encode(a) if render else None
    det=cv2.SIFT_create(nfeatures=11000 if provisional else 8000)
    ka,da,sa=_template_features(source,a,det,provisional)
    kb,db,sb=_features(b,det)
    if da is None or db is None:raise ValueError('空白稿与原模板没有足够共同印刷特征')
    pairs=cv2.BFMatcher().knnMatch(da,db,k=2)
    candidates=sorted((x for pair in pairs if len(pair)==2 for x,y in [pair] if x.distance<.71*y.distance),
                      key=lambda m:m.distance)
    seen=set();matches=[]
    for m in candidates:
        key=tuple(round(x,1) for x in kb[m.trainIdx].pt)
        if key not in seen:seen.add(key);matches.append(m)
    if len(matches)<24:raise ValueError('原稿与扫描件匹配点不足，请核对同一面和裁边')
    src=np.float32([ka[m.queryIdx].pt for m in matches])/sa
    dst=np.float32([kb[m.trainIdx].pt for m in matches])/sb
    tol=(7 if provisional else 3.5)/sb
    def fit(x,y,perspective):
        if perspective:return cv2.findHomography(x,y,cv2.RANSAC,tol,maxIters=5000,confidence=.998)
        return cv2.estimateAffine2D(x,y,method=cv2.RANSAC,ransacReprojThreshold=tol,
                                   maxIters=5000,confidence=.998)
    def transform(x,M):
        return (cv2.perspectiveTransform(x[None],M) if M.shape==(3,3)
                else cv2.transform(x[None],M))[0]
    def sensible(M):
        corners=transform(np.float32([[0,0],[wa,0],[wa,ha],[0,ha]]),M)/[wb,hb]
        if not np.isfinite(corners).all() or corners.min()<-.65 or corners.max()>1.65:return False
        edges=np.roll(corners,-1,axis=0)-corners
        if not (edges[0,0]>.48 and edges[1,1]>.48 and edges[2,0]<-.48 and edges[3,1]<-.48):return False
        pixel_edges=edges*[wb,hb]
        for dx,dy in (pixel_edges[0],-pixel_edges[2]):
            if abs(math.degrees(math.atan2(dy,dx)))>15:return False
        if max(abs(edges[1,0]),abs(edges[3,0]))>.46:return False
        if M.shape==(3,3):
            if abs(M[2,2])<1e-10:return False
            den=np.array([1,1+M[2,0]*wa/M[2,2],1+M[2,1]*ha/M[2,2],1+(M[2,0]*wa+M[2,1]*ha)/M[2,2]])
            if not np.isfinite(den).all() or den.min()<.55 or den.max()>1.6:return False
        return True
    # The holdout was not used to choose inliers or fit the audit transform.
    order=np.random.default_rng(93).permutation(len(src));train=order[order.size//4:];test=order[:order.size//4]
    accepted=[]
    for perspective in (False,True):
        audit,_=fit(src[train],dst[train],perspective)
        if audit is None or not sensible(audit):continue
        audit_err=np.linalg.norm(transform(src[test],audit)-dst[test],axis=1)
        good_test=audit_err<=tol*1.8
        if good_test.sum()<max(5,(.16 if provisional else .33)*len(test)):continue
        held=float(np.percentile(audit_err[good_test],95))
        if held>tol*1.5:continue
        M,mask=fit(src,dst,perspective)
        if M is None or mask is None or not sensible(M):continue
        good=mask.ravel().astype(bool)
        if good.sum()<20 or good.mean()<(.16 if provisional else .34):continue
        coverage=np.ptp(src[good],axis=0)/[wa,ha]
        if min(coverage)<(.27 if provisional else .36):continue
        err=np.linalg.norm(transform(src,M)-dst,axis=1)
        bands=[]
        for lo,hi in [(0,.34),(.34,.67),(.67,1.01)]:
            subset=err[good & (src[:,1]/ha>=lo) & (src[:,1]/ha<hi)]
            if len(subset)>=3:bands.append(float(np.percentile(subset,95)))
        if len(bands)<2:continue
        reg={'source_size':[wa,ha],'target_size':[wb,hb],'inliers':int(good.sum()),
             'matches':len(matches),'heldout_p95_px':held,'band_p95_px':bands}
        if perspective:reg['homography']=M.tolist()
        else:reg['matrix']=M.tolist()
        # Prefer the simpler transform unless perspective explains materially
        # more feature matches or improves the independent residual.
        accepted.append((float(good.mean())-held/(18/sb)-(.045 if perspective else 0),M,reg))
    if not accepted:raise ValueError('配准质量不足，未使用猜测位置；请核对页序、方向和扫描范围')
    _,M,reg=max(accepted,key=lambda candidate:candidate[0])
    if provisional:
        # Coarse candidates are never returned to grading without print checks.
        if rotation:
            H=np.vstack((M,[0,0,1])) if M.shape==(2,3) else M
            M=np.array([[-1,0,wb-1],[0,-1,hb-1],[0,0,1]])@H
            reg.pop('matrix',None);reg['homography']=M.tolist();reg['rotation']=180
        return M,reg,None
    if not render:return M,reg,None
    warp=cv2.warpPerspective if M.shape==(3,3) else cv2.warpAffine
    aligned=warp(a,M,(wb,hb),borderValue=(255,255,255))
    return M,reg,encode(aligned,'已配准干净空白稿')

def map_pdf_box(box,pgsize,M,source_size,target_size,pad=0):
    pw,ph=pgsize;sw,sh=source_size;tw,th=target_size
    x,y,x1,y1=box;corners=np.float32([[[x*sw/pw,y*sh/ph],[x1*sw/pw,y*sh/ph],[x1*sw/pw,y1*sh/ph],[x*sw/pw,y1*sh/ph]]])
    M=np.asarray(M,dtype=np.float64)
    pts=(cv2.perspectiveTransform(corners,M) if M.shape==(3,3) else cv2.transform(corners,M))[0]
    lo=pts.min(0);hi=pts.max(0)
    return [max(0,float(lo[0]/tw)-pad),max(0,float(lo[1]/th)-pad),min(1,float(hi[0]/tw)+pad),min(1,float(hi[1]/th)+pad)]

def attach_reference(project,pdfpath,progress=lambda s:None):
    import fitz
    doc=fitz.open(pdfpath);out=copy.deepcopy(project['questions']);refs=[];report=[];count=0
    if len(doc)!=len(project['blank']):raise ValueError('PDF页数与当前模板页数不同，请使用同一套试题的完整原稿')
    for side,pg in enumerate(doc,1):
        progress(f'免费解析与配准空白PDF：第{side}/{len(doc)}面')
        pix=pg.get_pixmap(matrix=fitz.Matrix(2,2),alpha=False);a=np.frombuffer(pix.samples,np.uint8).reshape(pix.height,pix.width,3)
        source=encode(a,'原始空白PDF');M,reg,aligned=fit_reference(source,project['blank'][side-1]);fields=[f for f in extract_fields(pg) if f.get('lines') and f.get('number_bbox')];used=set();mapped=[]
        for q in [q for q in out if q['page']==side]:
            key=normalized_text(q.get('prompt',''));choices=[(i,f) for i,f in enumerate(fields) if normalized_text(f['prompt'])==key and i not in used]
            if len(choices)!=1:
                q['pdf_layout_note']='未能唯一匹配PDF题干，保留原区域';continue
            i,f=choices[0];used.add(i)
            boxes=[map_pdf_box(b,(pg.rect.width,pg.rect.height),M,reg['source_size'],reg['target_size'],.003) for b in f['lines']]
            q['write_box']=[min(b[0] for b in boxes),min(b[1] for b in boxes),max(b[2] for b in boxes),max(b[3] for b in boxes)]
            q['bbox']=q['write_box'][:];q['number_bbox']=map_pdf_box(f['number_bbox'],(pg.rect.width,pg.rect.height),M,reg['source_size'],reg['target_size']);q['pdf_answer_lines']=boxes;q['layout_source']='native_pdf_v084';q.pop('auto_layout_note',None);q['layout_confirmed']=False;q.pop('pdf_layout_note',None)
            b=q['write_box'];q['anchor']=[(b[0]+b[2])/2,(b[1]+b[3])/2];mapped.append(q['id']);count+=1
        refs.append(aligned);report.append({**reg,'page':side,'mapped_ids':mapped,'pdf_fields':len(fields)})
    if not count:raise ValueError('PDF中没有可唯一匹配的题干和答题横线，未替换区域；扫描PDF需使用其他定位流程')
    return {'questions':expand_native_read_regions(out),'clean_reference':refs,'reference_report':report,'mapped_count':count}

def register_clean(reference,scan,*,arrays=None):
    a,b=arrays if arrays is not None else (decode(reference),decode(scan))
    M,reg,_=fit_reference(reference,scan,render=False,arrays=(a,b));h,w=a.shape[:2]
    if 'homography' in reg:
        Hinv=np.linalg.inv(np.array(reg['homography'],dtype=np.float64))
        out=cv2.warpPerspective(b,Hinv,(w,h),borderValue=(255,255,255));reg.update(mode='clean_homography',accepted=True)
    else:
        out=cv2.warpAffine(b,cv2.invertAffineTransform(M),(w,h),borderValue=(255,255,255));reg.update(mode='clean_affine',accepted=True)
    if arrays is not None:return out,reg
    return encode(out,'按空白印刷特征对齐的学生页'),reg

def apply_native_pages(questions,pages):
    """Bind model answers to measured fields, never use model bbox to choose a slot."""
    from difflib import SequenceMatcher
    from collections import Counter
    from core.marks import valid_box
    from core.native_geometry import union
    from core.row_geometry import SHORT,label_number,normalized_prompt
    out=copy.deepcopy(questions)
    for side,page in enumerate(pages,1):
        fields=page.get('native_fields',[]);size=page.get('native_size')
        if not fields or not size:continue
        explicit={f['field_id']:f for f in fields if f.get('field_id')}
        peers=[q for q in out if q['page']==side]
        def section_number(text):
            match=re.match(r'^\s*(?:第\s*)?([一二三四五六七八九十]+|\d+)\s*(?:[、.．章节]|大题|部分)',text or '')
            if not match:return None
            value=match[1]
            if value.isdecimal():return int(value)
            numbers='一二三四五六七八九'
            if value in numbers:return numbers.index(value)+1
            if not re.fullmatch(r'[一二三四五六七八九]?十[一二三四五六七八九]?',value):return None
            tens,ones=value.split('十',1)
            return (numbers.index(tens)+1 if tens else 1)*10+(numbers.index(ones)+1 if ones else 0)
        def agrees(q,f):
            if f.get('kind')=='table_cell':return True
            number=label_number(q)
            left=section_number(q.get('group')) or section_number(q.get('label'))
            right=section_number(f.get('section'))
            return (not number or not f.get('label') or number==f['label']) and (not left or not right or left==right)
        def text_agrees(q,f):
            number=label_number(q)
            if (number and number==f.get('label') and 'parentheses' in f.get('slot_kinds',[])
                    and re.match(r'^\s*[A-D][.．、]\s*\w',f.get('prompt',''))
                    and re.search(r'(?<!\d)'+re.escape(number)+r'\s*[.．]?\s*[_＿]{2,}',q.get('prompt',''))):
                return True  # A printed option row owns the numbered blank in the passage.
            key=normalized_prompt(q.get('prompt',''));printed=normalized_prompt(f.get('prompt',''))
            return not key or not printed or key in printed or printed in key or SequenceMatcher(None,key,printed).ratio()>=.80
        requested=Counter((q.get('field_id'),q.get('field_slot')) for q in peers
                          if isinstance(q.get('field_id'),str) and type(q.get('field_slot')) is int)
        used=set()
        reserved={fk for q in peers for fk,slot in [(q.get('field_id'),q.get('field_slot'))]
                  if isinstance(fk,str) and type(slot) is int and requested[(fk,slot)]==1 and fk in explicit
                  and 1<=slot<=len(explicit[fk]['lines']) and agrees(q,explicit[fk]) and text_agrees(q,explicit[fk])}
        for q in peers:
            if q.get('layout_source') in ('manual','table_cell_v090'):continue
            fk=q.get('field_id');slot=q.get('field_slot');f=explicit.get(fk) if isinstance(fk,str) else None
            local=False
            if (f and type(slot) is int and requested[(fk,slot)]==1 and 1<=slot<=len(f['lines'])
                    and agrees(q,f) and text_agrees(q,f)):
                selections=[slot-1];local=True
            else:
                key=normalized_text(q.get('prompt',''))
                ranked=[]
                for i,candidate in enumerate(fields):
                    if (not candidate.get('lines') or i in used or not agrees(q,candidate) or
                        candidate.get('field_id') in reserved):continue
                    if candidate.get('kind')=='table_cell':
                        # A model can omit the field ID; a unique printed row
                        # and column in its text can still bind without AI boxes.
                        hay=(q.get('label','')+' '+q.get('prompt','')).casefold()
                        row=candidate['row_text'].strip().casefold()
                        col=candidate['column_text'].casefold()
                        keys=re.findall(r'[a-z]+|[\u4e00-\u9fff]+',col)
                        if (row and (row in hay if not row.isascii() else re.search(r'(?<![a-z0-9])'+re.escape(row)+r'(?![a-z0-9])',hay))
                            and any(len(k)>1 and (k in hay if not k.isascii() else
                                    re.search(r'(?<![a-z])'+re.escape(k)+r'(?![a-z])',hay)) for k in keys)):
                            ranked.append((1.,i,candidate))
                        continue
                    k=normalized_prompt(candidate['prompt'])
                    target=normalized_prompt(q.get('prompt',''))
                    score=SequenceMatcher(None,k,target).ratio() if k and target else 0
                    same_section=section_number(q.get('group')) or section_number(q.get('label'))
                    same_number=label_number(q) and label_number(q)==candidate.get('label')
                    if same_number and same_section and same_section==section_number(candidate.get('section')) and text_agrees(q,candidate):
                        score=max(.92,score)
                    if score>=.90:
                        ranked.append((score,i,candidate))
                ranked.sort(key=lambda x:x[0],reverse=True)
                if not ranked or (len(ranked)>1 and ranked[0][0]-ranked[1][0]<.07):
                    # Numbered statements without a printed answer symbol
                    # are useful as row anchors, but cannot prove a side.
                    anchors=[row for row in fields if not row.get('lines') and row.get('prompt_bbox')
                             and row.get('label')==label_number(q) and len(key)>=5
                             and normalized_prompt(row.get('prompt',''))==normalized_prompt(q.get('prompt',''))]
                    if len(anchors)==1 and SHORT.search(q.get('type','')):
                        row=anchors[0];x,y,u,v=row['prompt_bbox'];w,h=size
                        height=v-y;cy=(y+v)/2
                        neighbors=[f['prompt_bbox'] for f in fields if f is not row and f.get('prompt_bbox')
                                   and abs((f['prompt_bbox'][1]+f['prompt_bbox'][3])/2-cy)<height*.60]
                        right=min((b[0] for b in neighbors if b[0]>u),default=w*.95)
                        left=max((b[2] for b in neighbors if b[2]<x),default=w*.025)
                        a,b=u+3,min(right-2,u+max(19,height*2.4))
                        if b-a<10:a,b=max(left+2,x-max(19,height*2.4)),x-3
                        box=[a/w,max(0,(y-2)/h),b/w,min(1,(v+2)/h)]
                        if valid_box(box):
                            q.update(write_box=box,bbox=box[:],prompt_bbox=[x/w,y/h,u/w,v/h],
                                     layout_source='native_short_lane_v096',ink_row_y=cy/h,
                                     auto_layout_note='已找到印刷题干；未测到明确答题符号，位置是候选')
                            q.pop('read_region',None)
                            continue
                    # A confirmed question can still use the legacy editor/OCR,
                    # but don't mistake a model box for a bound PDF field.
                    if page.get('native_coordinate_policy') and fk:
                        q['auto_layout_note']='PDF答题位无法唯一匹配，请核对题框'
                        if q.get('layout_source')=='native_pdf_v084':
                            q['layout_source']=None;q['layout_confirmed']=False
                        q['native_binding_conflict']=True
                    continue
                _,i,f=ranked[0];used.add(i);selections=list(range(len(f['lines'])))
                from core.choices import choice_key
                parentheses=[j for j,k in enumerate(f.get('slot_kinds',[])) if k=='parentheses']
                if choice_key(q) and len(parentheses)==1:
                    # A vocabulary exercise may underline a printed word and
                    # still use only the parentheses for the student's letter.
                    selections=parentheses
                    q.pop('native_multi_review',None)
                if len(selections)>1 and page.get('native_coordinate_policy'):
                    q['auto_layout_note']='此题印刷稿含多个答题位，但未能唯一对应答案；请核对各空'
                    q['native_multi_review']=True
            def norm(b,pad=0):
                if not b:return None
                val=[max(0,b[0]/size[0]-pad),max(0,b[1]/size[1]-pad),
                     min(1,b[2]/size[0]+pad),min(1,b[3]/size[1]+pad)]
                return val if valid_box(val) else None
            kinds=f.get('slot_kinds') or ['underline']*len(f['lines'])
            chosen=[norm(f['lines'][i],0 if kinds[i]=='cell' else .003) for i in selections]
            boxes=[box for box in chosen if box]
            if not boxes:continue
            write_box=union(boxes)
            if q.get('field_id')!=f.get('field_id') and q.get('write_box')!=write_box:q['layout_confirmed']=False
            q['write_box']=write_box;q['bbox']=write_box[:]
            q['ink_row_y']=(write_box[1]+write_box[3])/2
            q['number_bbox']=norm(f.get('number_bbox'));q['pdf_answer_lines']=boxes
            q['layout_source']='native_pdf_v084';q['pdf_geometry_kind']=kinds[selections[0]]
            q['field_id']=f.get('field_id')
            if len(selections)==1:q['field_slot']=selections[0]+1
            else:q.pop('field_slot',None)
            q.pop('native_binding_conflict',None)
            if q['pdf_geometry_kind']!='parentheses':q.pop('choice_slot_box',None)
            from core.choices import choice_key
            if len(boxes)==1 and q['pdf_geometry_kind']=='parentheses' and (choice_key(q) or SHORT.search(q.get('type',''))):
                q['choice_slot_box']=boxes[0][:]
            if local:q.pop('native_multi_review',None)
            for old in ('read_region','anchor'):
                q.pop(old,None)
            if not q.get('native_multi_review'):q.pop('auto_layout_note',None)
            if f.get('kind')=='table_cell':
                q.update(answer_slot=selections[0]+1,slot_name=f.get('column_text','表格格'))
            if f.get('prompt_bbox'):
                q['prompt_bbox']=norm(f['prompt_bbox'])
    return expand_native_read_regions(out)

def expand_native_read_regions(questions):
    """Keep printed anchors exact; widen search independently, including overflow."""
    from core.regions import limit_horizontal
    for q in questions:
        if q.get('layout_source') not in ('native_pdf_v084','ocr_lines_v085'):continue
        b=q['write_box']
        if q.get('pdf_geometry_kind')=='parentheses':
            region=[max(0,b[0]-.070),max(0,b[1]-.011),min(1,b[2]+.015),min(1,b[3]+.011)]
            q['read_region']=limit_horizontal(q,questions,b,region)
            continue
        if q.get('answer_slot'):
            q['read_region']=[b[0],max(0,b[1]-.006),b[2],min(1,b[3]+.006)]
            continue
        # A single-column answer may continue far beyond its printed underline.
        region=[max(0,b[0]-.085),max(0,b[1]-.025),max(.995,b[2]),min(1,b[3]+.025)]
        q['read_region']=limit_horizontal(q,questions,b,region)
    return questions

def layout_previews(project):
    from core.marks import valid_box
    images=[]
    for side,page in enumerate(project['blank'],1):
        a=decode(page);h,w=a.shape[:2]
        for q in project['questions']:
            if q['page']!=side or not valid_box(q.get('write_box')):continue
            b=q['write_box'];col=(0,125,65) if q.get('layout_source') in ('native_pdf_v084','ocr_lines_v085','local_structure_v086','table_cell_v090','teacher_ink_v119','fraction_circle') else (210,105,0)
            cv2.rectangle(a,(int(b[0]*w),int(b[1]*h)),(int(b[2]*w),int(b[3]*h)),col,2)
            number=q.get('number_bbox')
            if valid_box(number):
                cv2.rectangle(a,(int(number[0]*w),int(number[1]*h)),(int(number[2]*w),int(number[3]*h)),(30,95,170),2)
            match=re.search(r'(Q\d+-\d+(?:-\d+)?)$',q['id'])
            label=match[1] if match else re.sub(r'[^\x20-\x7e]','',str(q.get('label','')))
            if label:
                (tw,th),_=cv2.getTextSize(label,cv2.FONT_HERSHEY_SIMPLEX,.55,1)
                right=int(b[2]*w)
                x=right+4 if right+4+tw<w else max(0,right-tw-4)
                y=min(h-3,max(th+1,int((b[1]+b[3])*h/2)+th//2))
                cv2.putText(a,label,(x,y),cv2.FONT_HERSHEY_SIMPLEX,.55,col,1,cv2.LINE_AA)
        images.append(encode(a,f'第{side}面 · 蓝色为题号，绿色为本地答题框，橙色为待核对区域'))
    return images
