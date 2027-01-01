"""Reusable local routing: native PDF -> CPU OCR + measured answer lines."""
import copy,re
from difflib import SequenceMatcher
from threading import Lock
import cv2,numpy as np
from core.geometry import decode
from core.image_store import image_base64_hash
from core.answer_location import fallback_printed_rows,TRUSTED_LAYOUT
from core.row_geometry import locate_short_rows,tighten_rows
from core.pdf_reference import apply_native_pages,normalized_text,expand_native_read_regions
_OCR=None
_OCR_LOCK=Lock()

def ocr_rows(page):
    global _OCR
    digest=image_base64_hash(page)
    cache=page.get('local_ocr')
    if cache and cache.get('sha256')==digest:return cache['rows']
    a=decode(page);h,w=a.shape[:2]
    with _OCR_LOCK:
        try:
            if _OCR is None:
                from core.ocr_setup import create_rapidocr
                _OCR=create_rapidocr({'Det.limit_side_len':1600})
            result=_OCR(cv2.cvtColor(a,cv2.COLOR_RGB2BGR))
        except Exception as exc:
            _OCR=None
            from core.ocr_setup import wrap_ocr_error
            raise wrap_ocr_error(exc) from exc
    rows=[]
    if result.boxes is not None:
        for points,text,score in zip(result.boxes,result.txts,result.scores):
            lo=points.min(axis=0);hi=points.max(axis=0)
            rows.append({'text':text,'score':float(score),'box':[float(lo[0]/w),float(lo[1]/h),float(hi[0]/w),float(hi[1]/h)]})
    page['local_ocr']={'sha256':digest,'rows':rows};return rows

def prepare_cached_number_reader():
    """有整页缓存但未初始化识别器时，仅用已安装的本机文件补读小题号。"""
    global _OCR
    with _OCR_LOCK:
        if _OCR is not None:return False
        try:
            from core.ocr_setup import create_rapidocr, find_local_models
            models=find_local_models()
            if not all(models.get(k+'.model_path') for k in ('Det','Cls','Rec')):return False
            _OCR=create_rapidocr({'Det.limit_side_len':1600,**models})
        except Exception:
            return False
    return True


def recognize_number_crops(crops):
    """Reuse a loaded recognizer only. Never switch the shared page detector off."""
    with _OCR_LOCK:
        recognize = getattr(_OCR, 'recognize_txt', None)
        if not recognize:
            return []
        try:
            result = recognize(crops)
            if len(result.txts) == len(result.scores) == len(crops):
                return list(zip(result.txts, result.scores))
        except Exception:
            # An unavailable optional OCR pass must leave numbers pending.
            pass
    return []


def answer_lines(page):
    a=decode(page);h,w=a.shape[:2];gray=cv2.cvtColor(a,cv2.COLOR_RGB2GRAY)
    binary=cv2.threshold(gray,210,255,cv2.THRESH_BINARY_INV)[1]
    binary=cv2.morphologyEx(binary,cv2.MORPH_OPEN,np.ones((1,max(18,int(w*.018))),np.uint8))
    lines=cv2.HoughLinesP(binary,1,np.pi/720,25,minLineLength=max(30,int(w*.06)),maxLineGap=int(w*.035))
    result=[]
    if lines is not None:
        for x,y,u,v in lines.reshape(-1,4):
            if u<x:x,u=u,x;y,v=v,y
            if u==x or abs((v-y)/(u-x))>.035:continue
            candidate=[float(x/w),float((y+v)/2/h),float(u/w)]
            if not any(abs(b[1]-candidate[1])<.004 and abs(b[0]-candidate[0])<.02 and abs(b[2]-candidate[2])<.03 for b in result):result.append(candidate)
    merged=[]
    for l in sorted(result,key=lambda l:l[1]):
        hit=next((b for b in merged if abs(b[1]-l[1])<.0025 and l[0]<=b[2]+.04 and l[2]>=b[0]-.04),None)
        if hit is None:merged.append(l[:])
        else:hit[0]=min(hit[0],l[0]);hit[2]=max(hit[2],l[2])
    return merged

def text_key(text):return normalized_text(re.sub(r'^\s*\d+\s*[.．、:：]?\s*','',text))

def restore_numbered_blanks(page, rows, lines):
    """Recover bare printed digits only when an inline blank was measured."""
    from core.native_geometry import HEADING
    fields=page.get('native_fields',[])
    w,h=page['native_size'];heading=''
    for row in sorted(rows,key=lambda r:(r['box'][1],r['box'][0])):
        text=row['text'].strip()
        if HEADING.match(text):heading=text
        if not heading or not re.fullmatch(r'\d{1,2}',text) or row['score']<.8:continue
        x,y,u,v=row['box']
        hits=[l for l in lines if u-.008<=l[0]<=u+.032 and .035<l[2]-l[0]<.45 and (y+v)/2<=l[1]<=v+.007]
        if len(hits)!=1:continue
        left,base,right=hits[0]
        if any(f.get('label')==text and f.get('number_bbox')
               and abs(f['number_bbox'][0]/w-x)<.025
               and abs((f['number_bbox'][1]+f['number_bbox'][3])/(2*h)-(y+v)/2)<.012 for f in fields):continue
        fields.append({'field_id':f'OCR{len(fields)+1:04d}','kind':'question','label':text,'section':heading,'prompt':'',
                       'number_bbox':[x*w,y*h,u*w,v*h],
                       'lines':[[left*w,max(y-.003,base-1.15*(v-y))*h,right*w,(base+.004)*h]],
                       'slot_kinds':['underline']})

def match_rows(questions,rows,lines):
    """No uniform row spacing. Only commit unique text plus measured line geometry."""
    out=copy.deepcopy(questions);used=set()
    for q in out:
        if q.get('native_binding_conflict') or q.get('layout_source') in TRUSTED_LAYOUT or q.get('layout_source')=='ocr_short_lane_v096':continue
        key=normalized_text(q.get('prompt',''));rank=[]
        if not key:continue
        for i,r in enumerate(rows):
            if i in used or r['score']<.8:continue
            k=text_key(r['text']);score=SequenceMatcher(None,key,k).ratio()
            if k==key:score=1
            if score>=.90:rank.append((score,i,r))
        rank.sort(key=lambda x:x[0],reverse=True)
        if not rank or (len(rank)>1 and rank[0][0]-rank[1][0]<.06):
            # Fallback 1: match quoted target word/phrase in prompt (e.g. 'below', "smarter")
            quotes=re.findall(r"['\u201c\u201d\u2018\u2019\"]([A-Za-z][A-Za-z\s-]{1,25})['\u201c\u201d\u2018\u2019\"]",q.get('prompt',''))
            num_m=re.search(r'(\d+)\s*$',str(q.get('label','')))
            num_pat=re.compile(r'^\s*'+re.escape(num_m.group(1))+r'\s*[.．、:：)）]') if num_m else None
            cand=[]
            for i,r in enumerate(rows):
                if i in used or r['score']<.75:continue
                txt=r['text'].strip()
                if quotes and any(re.search(r'(?<![A-Za-z])'+re.escape(w.strip())+r'(?![A-Za-z])',txt,re.I) for w in quotes):
                    cand.append((0.95 if (num_pat and num_pat.match(txt)) else 0.85,i,r))
                elif num_pat and num_pat.match(txt):
                    cand.append((0.8,i,r))
            cand.sort(key=lambda x:x[0],reverse=True)
            if len(cand)==1 or (len(cand)>1 and cand[0][0]-cand[1][0]>=.08):
                rank=cand
            else:
                q['auto_layout_note']='未唯一匹配印刷题干，沿用AI候选区域，需检查';continue
        _,i,r=rank[0];b=r['box'];cx=(b[0]+b[2])/2;cy=(b[1]+b[3])/2
        inline=[l for l in lines if l[0]>=b[2]-.012 and l[0]-b[2]<.45 and cy-.005<=l[1]<=b[3]+.02 and not any(rr is not r and rr['box'][0]>b[2]+.01 and rr['box'][0]<l[0]-.01 and abs((rr['box'][1]+rr['box'][3])/2-cy)<.015 for rr in rows)]
        if inline:
            l=min(inline,key=lambda l:abs(l[1]-b[3])+abs(l[0]-b[2])*.2)
        else:
            # Next-line answers must stop before the next printed text at this x.
            below=[rr['box'][1] for rr in rows if rr is not r and rr['box'][1]>b[3]+.002 and abs(rr['box'][0]-b[0])<.04]
            stop=min(below,default=1)
            choices=[l for l in lines if abs(l[0]-b[0])<.035 and b[3]+.003<l[1]<min(stop,b[3]+.06) and l[2]-l[0]>.1]
            if not choices:q['auto_layout_note']='未确定答题空间，沿用AI候选区域，需检查';continue
            l=min(choices,key=lambda l:l[1])
        height=max(.012,b[3]-b[1]);q['write_box']=[max(0,l[0]-.003),max(0,l[1]-height*1.5),min(1,l[2]+.003),min(1,l[1]+.007)]
        q['bbox']=q['write_box'][:]
        # Whole prompt is a real OCR anchor, not an invented tight digit box.
        q['prompt_bbox']=b;q['layout_source']='ocr_lines_v085';q['layout_confirmed']=False;q.pop('auto_layout_note',None);used.add(i)
    return out

def auto_layout(questions,pages,progress=lambda s:None,*,teacher_answer_source=False,teacher_samples=None):
    from core.fraction_symbols import refine_layout
    from core.answer_location import reliable_question
    result, report = _auto_layout(questions,pages,progress,teacher_answer_source=teacher_answer_source,
                                  teacher_samples=teacher_samples)
    if refine_layout(result,pages):
        for row in report:
            row['local']=sum(reliable_question(q) for q in result if q['page']==row['page'])
    return result,report


def _auto_layout(questions,pages,progress,*,teacher_answer_source,teacher_samples):
    from core.teacher_layout import build_layout, is_teacher_page
    if teacher_answer_source or any(map(is_teacher_page,pages)):
        from core.ruled_sheet import refine
        result,report=build_layout(questions,pages,teacher_samples or {},progress)
        return refine(result,pages,report)
    out=apply_native_pages(questions,pages)
    for q in out:
        if q.get('layout_source')=='ocr_lines_v085' and not q.get('layout_confirmed'):q['layout_source']=None
    from core.structured_layout import merged_rows,repair_page_numbers,locate
    allrows=[]
    for side,page in enumerate(pages,1):
        if all(q.get('layout_source') in ('native_pdf_v084','table_cell_v090','manual') for q in out if q['page']==side):allrows.append([]);continue
        try:allrows.append(merged_rows(ocr_rows(page)))
        except Exception:allrows.append([])
    repair_page_numbers([q for q in out if not q.get('layout_confirmed')],allrows)
    report=[]
    for side,page in enumerate(pages,1):
        qs=[q for q in out if q['page']==side]
        pending=[q for q in qs if not q.get('layout_confirmed') and q.get('layout_source') not in TRUSTED_LAYOUT]
        if pending or any(q.get('layout_source')=='native_pdf_v084' and q.get('pdf_geometry_kind')=='vector_line'
                          for q in qs):
            progress(f'本地OCR自动定位：第{side}/{len(pages)}页，不调用付费API')
            try:
                rows=ocr_rows(page);lines=answer_lines(page)
                if page.get('native_size') and any(q.get('native_binding_conflict') for q in qs):
                    restore_numbered_blanks(page,rows,lines)
                    qs=apply_native_pages(qs,[{}]*(side-1)+[page])
                fixed=locate_short_rows([q for q in qs if not q.get('layout_confirmed')],page,rows)
                fixed=locate(fixed,page,rows,lines)
                fixed=fallback_printed_rows(match_rows(fixed,rows,lines),merged_rows(rows),lines);byid={q['id']:q for q in fixed}
                out=[byid.get(q['id'],q) if q['page']==side else q for q in out]
            except Exception as exc:
                for q in pending:q['auto_layout_note']='本地定位暂不可用：'+str(exc)
        if page.get('local_ocr') and page['local_ocr'].get('rows') and not page.get('native_fields'):
            from core.worksheet_rows import locate_rows
            locate_rows([q for q in out if q['page']==side],page,page['local_ocr']['rows'])
        # Fill missing tight number_bbox for any reliably located question using blank page ink.
        gray=None
        from core.row_geometry import label_number, measure_number_bbox
        from core.marks import valid_box
        for q in out:
            # 括号行已结合印刷题号测过。不能再假定题号紧跟右括号，误圈正文。
            if (q['page']!=side or q.get('layout_source') in ('manual','native_pdf_v084','ocr_parentheses_v096')
                    or q.get('layout_confirmed') or valid_box(q.get('number_bbox'))
                    or not valid_box(q.get('write_box')) or not valid_box(q.get('prompt_bbox'))):
                continue
            if gray is None and (page.get('image') or page.get('image_ref')):
                gray=cv2.cvtColor(decode(page),cv2.COLOR_RGB2GRAY)
            if gray is None:break
            num_box=measure_number_bbox(gray,label_number(q),q['prompt_bbox'],q['write_box'])
            if valid_box(num_box):q['number_bbox']=num_box
        local=sum(q.get('layout_source') in TRUSTED_LAYOUT for q in out if q['page']==side)
        report.append({'page':side,'local':local,'total':len(qs)})
    from core.answer_location import ink_row_center
    out=tighten_rows(expand_native_read_regions(out))
    for q in out:
        if 'ink_row_y' in q:q['ink_row_y']=ink_row_center(q)
    from core.ruled_sheet import refine
    return refine(out,pages,report)
