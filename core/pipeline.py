import cv2
import numpy as np
import copy,json,math
from concurrent.futures import ThreadPoolExecutor
from core import card_spelling, engine
from core.geometry import decode,encode
from core.scan_alignment import prepare_submission
from core.layout import seed_layout,place_mark,ink_location_needs_review
from core.marks import CHECK_VERDICTS, DECIDED, padded,valid_box
from core.regions import read_box
from core.print_geometry import needs_paper_frame,physical_box,physical_page
from core.table_slots import literal_verdict
from core.choices import choice_verdict,has_choice_rubric,normalize_choice_reading,is_tf_question,single_letter,choice_letters,scoring_question
from core.answer_location import reading_window,model_candidate,print_candidate,reliable_question
from core.reference_pair import STUDENT_REFERENCE
from core.spelling import READ_LITERAL,printed_initial_suffix,spelling_spec,spelling_verdict,spelling_window
from core.revisions import (CHOICE_REVISION_RULE,READ_REVISIONS,checked_revision,revision_state,revision_window,
                            rewrite_search_window,should_recheck)
from core.ownership import (focused_window,neighbor_owns,math_neighbor_owns,isolate_short_ink,choice_location,
                            dense_spelling_rows,owns_transcription,clean_choice_ink,isolated_transcription_anchor)
from core.revisions import to_page
from core.grading_modes import crop_with_guard,ink_near_crop_edge
from core.spending import SpendingStop
from core.model_response import mark_request_failed,request_failure_reason


def safe_teacher_ocr(q,reading,evidence,crop_risks):
    """Extra restrictions on the two-view local OCR for colour answer sheets."""
    letter=single_letter(reading.get('transcription'))
    return (q.get('layout_source')=='teacher_ink_v119' and q['id'] not in crop_risks
            and letter in ('A','B','C','D') and letter in choice_letters(q)
            and not evidence.get('other_choice_box') and not evidence.get('geometry_review')
            and not reading.get('uncertain') and not reading.get('is_blank')
            and not revision_state(reading) and not reading.get('revision_state')
            and valid_box(reading.get('answer_bbox'))
            and letter==single_letter(q.get('answer')))

PIPELINE_VERSION=122
COMPATIBLE_PIPELINE_VERSIONS=(90,93,95,96,97,99,100,101,102,103,104,105,106,107,108,109,110,111,112,113,114,115,116,117,118,119,120,121,122)


GROUP_POOL=ThreadPoolExecutor(max_workers=64,thread_name_prefix='gradedesk-question-group')


def request_reading(config,prompt,images,stage,record):
    try:
        raw,rec=engine.call_model(config,prompt,images)
    except (TimeoutError,ConnectionError) as exc:
        kind='等待超时' if isinstance(exc,TimeoutError) else '连接中断或接收失败'
        raw,rec='',{'error':kind,'transport_failure':kind}
    record({**rec,'stage':stage,'attempt':1})
    return raw,rec


def arbitration_target(pixels,view,target):
    """Draw on the transmitted crop and return its normalized target bounds."""
    from core.marks import valid_box
    if not valid_box(target) or not valid_box(view):
        return pixels,None
    x,y,u,v=view
    box=[(target[0]-x)/(u-x),(target[1]-y)/(v-y),(target[2]-x)/(u-x),(target[3]-y)/(v-y)]
    box=[max(0,min(1,value)) for value in box]
    if not valid_box(box):return pixels,None
    if all(abs(a-b)<1e-6 for a,b in zip(view,target)):return pixels,box
    marked=pixels.copy()
    height,width=marked.shape[:2]
    pt=lambda a,b:(round(a*(width-1)),round(b*(height-1)))
    cv2.rectangle(marked,pt(*box[:2]),pt(*box[2:]),(0,155,68),max(1,round(min(width,height)/90)),cv2.LINE_AA)
    return marked,box


def read_group(config,prompt,images,ids,stage,record,*,grading=False):
    raw,rec=request_reading(config,prompt,images,stage,record)
    obj=engine.parse_json(raw,rec)
    def annotate(items):
        # 末行核对状态只接受本机核验结果。
        for item in items:
            item.pop('math_read_verified',None)
            item.pop('math_read_conflict',None)
        if model:=rec.get('fallback_model'):
            for item in items:item['fallback_model']=model
        return items
    if config.get('_grading_mode'):
        # Decode valid rows independently. A malformed row cannot wipe out
        # other answers or become a successfully cached retry placeholder.
        items=obj.get('items')
        if not isinstance(items,list):raise ValueError('模型未返回题目列表')
        found={key:[r for r in items if isinstance(r,dict) and r.get('id')==key] for key in ids}
        failed={key for key,rows in found.items() if len(rows)!=1}
        result=[]
        for key,rows in found.items():
            if key in failed:continue
            if not grading and (not isinstance(rows[0].get('transcription'),str) or type(rows[0].get('uncertain')) is not bool):
                failed.add(key);continue
            try:
                checked=engine.validate_items({'items':rows},[key],grading)
                if grading and checked[0].get('model_request_failed'):
                    failed.add(key)
                    continue
                result.extend(checked)
            except ValueError:failed.add(key)
        if failed and rec.get('cache_key'):
            from core.spending import forget_response
            forget_response(config,rec['cache_key'])
        return annotate(result),failed
    return annotate(engine.validate_items(obj,ids,grading)),set()

def review_read_floor(run):
    """Accumulate saved initial evidence without changing the original results."""
    from core.answer_location import union_box
    bounds={}
    originals=run.get('original_results',())
    for row in (*originals,*run.get('results',())):
        for key in ('read_box','other_choice_box'):
            box=row.get(key)
            if valid_box(box):
                qid=row['id']
                bounds[qid]=union_box(bounds[qid],box) if qid in bounds else list(box)
    return bounds


def full_word_window(q,peers,owned):
    # A narrow local component can end halfway through a word. Include the
    # approved line and room for the last letters before testing the edge.
    from core.regions import limit_horizontal
    from core.answer_location import union_box
    slot=q['write_box']
    base=union_box(slot,owned)
    window=focused_window(q,padded(base,.065,.005),peers,{})
    return limit_horizontal(q,peers,slot,union_box(window,base))


def extend_review_crop(box,q,floor,other=None):
    from core.answer_location import union_box
    boxes=[b for b in (box,q.get('write_box'),floor,other) if valid_box(b)]
    if not boxes:return box
    out=boxes[0]
    for item in boxes[1:]:out=union_box(out,item)
    return out


def confirm_empty_spelling(q,e,scan,ref,peers):
    from core.regions import limit_horizontal
    if (scan is None or ref is None or scan.shape!=ref.shape or not reliable_question(q)
            or q.get('auto_layout_note') or q.get('native_multi_review')
            or e.get('ink_state') not in ('no_ink','uncertain','ink') or e.get('ink_review_reason')):
        return False
    box=q.get('write_box')
    if not valid_box(box):return False
    window=limit_horizontal(q,peers,box,focused_window(q,padded(box,.026,.007),peers,{}))
    h,w=scan.shape[:2]
    own=e.get('ink_bbox')
    has_flat_residual=valid_box(own)
    if has_flat_residual:
        if own[3]-own[1]>.005:return False
        window[3]=min(window[3],max(box[3]+.001,own[3]+.003))
    x,y,u,v=[round(n*(w if i%2==0 else h)) for i,n in enumerate(window)]
    source=scan[y:v,x:u].min(axis=2)
    if not source.size:return False
    printed=ref[y:v,x:u].min(axis=2)
    bg=cv2.erode(printed,np.ones((5,5),'uint8'))
    added=(bg.astype('int16')-source.astype('int16')>23)&(source<232)
    if has_flat_residual:
        # Removing teacher ink can punch gaps in a printed baseline. Restore
        # only an existing long, horizontal rule before testing for new ink.
        rule=(printed<205).astype('uint8')
        rule=cv2.morphologyEx(rule,cv2.MORPH_CLOSE,np.ones((1,max(3,round(w*.025))),'uint8'))
        rule=cv2.morphologyEx(rule,cv2.MORPH_OPEN,np.ones((1,max(12,round(w*.040))),'uint8'))
        if not rule.any():return False
        rule=cv2.dilate(rule,np.ones((max(5,round(h*.006)),5),'uint8'))
        a,b,c,d=[round(n*(w if i%2==0 else h)) for i,n in enumerate(own)]
        overlap=rule[max(0,b-y):d-y,max(0,a-x):c-x]
        if not overlap.size or float(overlap.mean())<.40:return False
        # A slightly shifted straight rule can survive the reference mask.
        # Match it to the printed band, then remove only a thin strip.
        raw_rule=np.zeros_like(rule)
        cy0,cy1=max(0,b-y-2),min(len(rule),d-y+2)
        raw_rule[cy0:cy1]=(source[cy0:cy1]<205).astype('uint8')
        span=max(15,round((c-a)*.60),round(w*.040))
        lines=cv2.HoughLinesP(raw_rule,1,np.pi/180,max(10,span//3),minLineLength=span,maxLineGap=7)
        if lines is not None:
            for x0,y0,x1,y1 in lines[:,0]:
                if x1<=x0:continue
                if abs(y1-y0)>max(2,round(abs(x1-x0)*.045)):continue
                if max(0,min(x1,c-x)-max(x0,a-x))<min(x1-x0,c-a)*.55:continue
                if rule[max(0,min(y0,y1)-5):max(y0,y1)+6,x0:x1+1].any(axis=0).mean()<.55:continue
                cv2.line(rule,(x0,y0),(x1,y1),1,5)
        added &= ~rule.astype(bool)
        _,_,components,_=cv2.connectedComponentsWithStats(added.astype('uint8'),connectivity=8)
        if any(height>=max(6,round(h*.005)) and area>=8 for _,_,_,height,area in components[1:]):
            return False
    return int(added.sum())<=max(7,round(source.size*(.004 if has_flat_residual else .0025)))


def grade_template(config,questions,template_pages,submission,paper,record,progress=lambda x:None,paper_frames=None,
                   *,only_ids=None,rewrite_ids=(),review_modes=None,prepared=None,evidence_cache=None,review_floor=None):
    if config.get('_parallel_grade_groups'):
        from core.spending import init_request_runtime

        init_request_runtime(config)
        emit_record,emit_progress=record,progress
        callback_lock=config['_request_lock']
        def record(rec):
            with callback_lock:emit_record(rec)
        def progress(msg):
            with callback_lock:emit_progress(msg)
    sides=list(prepared or {})
    if only_ids is not None:
        needed={q['page'] for q in questions if q['id'] in only_ids}
        sides=[side for side in sides if side in needed]
    kwargs=dict(only_ids=only_ids,rewrite_ids=rewrite_ids,review_modes=review_modes,review_floor=review_floor)
    if not config.get('_parallel_choice_pages') or len(sides)!=2:
        return _grade_template(config,questions,template_pages,submission,paper,record,progress,paper_frames,
                               **kwargs,prepared=prepared,evidence_cache=evidence_cache)
    # The scan was validated before either side is submitted. Workers share
    # the locked request budget and return their own geometry and OCR evidence.
    from concurrent.futures import ThreadPoolExecutor
    def one_side(side):
        evidence={side:evidence_cache[side]} if evidence_cache is not None and side in evidence_cache else {}
        part=_grade_template(dict(config),questions,template_pages,submission,paper,record,progress,paper_frames,
                             **kwargs,prepared={side:prepared[side]},evidence_cache=evidence)
        return part,evidence
    with ThreadPoolExecutor(max_workers=2) as pool:parts=list(pool.map(one_side,sides))
    result=dict(parts[0][0])
    order={q['id']:i for i,q in enumerate(questions)}
    for key in ('results','original_results'):
        result[key]=sorted((r for part,_ in parts for r in part[key]),key=lambda r:order[r['id']])
    for key in ('review_pages','registrations'):
        result[key]={k:v for part,_ in parts for k,v in part[key].items()}
    if evidence_cache is not None:
        for _,evidence in parts:evidence_cache.update(evidence)
    return result


def _grade_template(config,questions,template_pages,submission,paper,record,progress=lambda x:None,paper_frames=None,
                   *,only_ids=None,rewrite_ids=(),review_modes=None,prepared=None,evidence_cache=None,review_floor=None):
    questions=seed_layout(copy.deepcopy(questions));registrations={};results=[];review_pages={}
    from core.review_cleanup import normalize_question
    for q in questions:normalize_question(q)
    spelling={q['id']:spec for q in questions if (spec:=spelling_spec(q)) is not None}
    if any(template.get('paper_reference')=='physical_blank_v093' and needs_paper_frame(template,paper)
           for side,template in enumerate(template_pages,1) if side in submission['mapping']):
        raise ValueError('打印纸型与空白模板不同，请先恢复模板使用的实际纸型')
    if prepared is None:prepared=prepare_submission(template_pages,submission,questions,progress)
    for page_no,(aligned,reg) in prepared.items():
        template=template_pages[page_no-1]
        student_card=bool(template.get('student_card_template'))
        # 学生卡没有空白底图。混合卡的书写题只读本人的裁图，缺框时也不退回整页双图。
        guided=bool(config.get('_grading_mode')) or student_card
        group_size=8 if guided else 6
        physical_paper=template.get('paper_reference')=='physical_blank_v093'
        physical=physical_paper and not student_card
        projected=not student_card and template.get('reference_kind')==STUDENT_REFERENCE
        frame=(paper_frames or {}).get(page_no) if not physical_paper else None
        frame_warning=None
        from core.print_geometry import verified_scan_trim
        if needs_paper_frame(template,paper) and frame is None and not verified_scan_trim(template,reg,paper):
            frame_warning='模板与输出纸型不同。请在第 5 步核对学生原卷定位并试印首张，无需重新导入试题。'
        review_pages[str(page_no)]=aligned
        if frame is not None:
            review_pages[str(page_no)]=physical_page(review_pages[str(page_no)],frame)
            reg['print_frame']=frame
        if frame_warning:reg['paper_frame_warning']=frame_warning
        registrations[str(page_no)]=reg;peers=[q for q in questions if q['page']==page_no]
        qs=[q for q in peers if only_ids is None or q['id'] in only_ids]
        ink={};a=decode(aligned) if aligned is not None else None
        from core.ink import ink_reference_page
        reference=ink_reference_page(template)
        virtual=reference if reference is not template else None
        ref=decode(reference) if reference is not None and a is not None else None
        local=[q for q in qs if q.get('omr_boxes')]
        if local:
            import cv2 as omr_cv
            from core.omr import grade as grade_omr
            from core.omr_pair import blank_source
            if frame is not None or a is None:raise ValueError('涂卡需要完整对齐的标准模板原图')
            gray=omr_cv.cvtColor(a,omr_cv.COLOR_RGB2GRAY)
            blank_evidence = blank_source(template)
            card_ref=decode(template) if blank_evidence and reference is not template else ref
            baseline=omr_cv.cvtColor(card_ref,omr_cv.COLOR_RGB2GRAY) if card_ref is not None else None
            for q in local:
                results.append(grade_omr(q,gray,reg,paper,baseline,questions=peers,physical_blank=blank_evidence))
            progress(f'第{page_no}面：本地识别 {len(local)} 道涂卡题')
            qs=[q for q in qs if not q.get('omr_boxes')]
            if not qs:continue
        dense=dense_spelling_rows(peers,spelling) if ref is not None else set()
        if ref is not None:
            progress(f'第{page_no}面：本地差分定位学生墨迹')
            from core.ink import analyze_ink
            try:
                # This cache belongs to one grade_with_review invocation only.
                # Both passes share the same alignment, reference and questions.
                if evidence_cache is not None and page_no in evidence_cache:
                    ink=copy.deepcopy(evidence_cache[page_no])
                else:
                    ink=analyze_ink(ref,a,peers,reg,capture_ids=dense)
                    if evidence_cache is not None:evidence_cache[page_no]=copy.deepcopy(ink)
            except ValueError as exc:reg['ink_warning']=str(exc)
        if physical or virtual or template.get('student_consensus'):reg['ink_status']='available' if ink else 'unavailable'
        send_a=a
        if a is not None and any(config.get('_privacy_bands') or ()):
            from core.privacy import mask_aligned
            send_a=mask_aligned(a,reg,config['_privacy_bands'],peers,ink)
        send_page=None
        if send_a is not None and not guided and any(not valid_box(q.get('write_box')) or q.get('auto_layout_note') for q in qs):
            # The legacy whole-page path can include the identity area.
            # Ordinary answer crops still use the original aligned pixels.
            if '_privacy_names' in config:
                from core.privacy import protect_fallback_header
                send_page=encode(protect_fallback_header(send_a,template,peers,ink))
            else:
                send_page=aligned if send_a is a else encode(send_a)
        # Spelling requests exclude the word bank and all printed sentence cues
        # so the model is less likely to silently complete an expected word.
        competing={}
        teacher_choices=bool(guided and virtual is not None and template.get('teacher_layout')=='colour'
                             and reg.get('alignment_checked') and not reg.get('print_frame')
                             and frame is None and not frame_warning and ink and a.shape==ref.shape)
        if guided and (physical or teacher_choices):
            from core.ownership import separate_choice_ink
            competing={q['id']:box for q in qs if (box:=separate_choice_ink(scoring_question(q),peers,a,ref,ink))}
        from core.fraction_symbols import grade_symbols, is_comparison
        symbols=[q for q in qs if is_comparison(q)]
        if symbols:
            progress(f'第{page_no}面：核对 {len(symbols)} 个分数比较符号')
            rows=grade_symbols(config,symbols,peers,template,send_a,paper,record,frame)
            if review_modes is not None:
                for row in rows:row['review_read_box']=row['read_box']
            results.extend(rows)
            qs=[q for q in qs if not is_comparison(q)]
        tf=[q for q in qs if q.get('confirmed') and not q.get('needs_context') and is_tf_question(q,peers)]
        tf_ids={q['id'] for q in tf}
        regular=[q for q in qs if q['id'] not in spelling and q['id'] not in tf_ids]
        literal=[q for q in qs if q['id'] in spelling and q['id'] not in tf_ids]
        card_words=set()
        if physical and guided and not projected and not template.get('student_consensus') and virtual is None:
            card_words={q['id'] for q in literal if q['id'] not in rewrite_ids and q['id'] not in competing
                        and (review_modes is None or (config.get('_grading_mode')=='precise'
                             and review_modes.get(q['id'])=='line'))
                        and card_spelling.eligible(q,spelling[q['id']],reg)}
        parallel=bool(config.get('_parallel_grade_groups') and aligned is not None)
        # A compact objective response can fit more options per network request.
        choice_only=guided and physical and regular and all(has_choice_rubric(q) for q in regular)
        from core.grading_modes import group_route
        page_groups=[]
        for items,strict,size in ((regular,False,10 if choice_only and not review_modes else group_size),
                                  (literal,True,group_size)):
            sections={}
            for q in items:
                model=group_route(config,strict,q) if config.get('_adaptive_stage') else None
                sections.setdefault((q.get('group') if parallel else None,model),[]).append(q)
            for section in sections.values():
                page_groups.extend((section[i:i+size],strict) for i in range(0,len(section),size))

        def grade_group(group,strict,start,config):
            if config.get('_adaptive_stage'):
                config=dict(config,model=group_route(config,strict,group[0]))
            group_results=[]
            windows={q['id']:spelling_window(q,ink.get(q['id'],{})) for q in group} if strict else {}
            crop_mode=aligned is not None and (strict or all(valid_box(q.get('write_box')) for q in group))
            readable=[q['id'] for q in group if not strict or valid_box(windows[q['id']])]
            isolated_ids=set(readable)
            optional_ids=[q['id'] for q in group if physical and (crop_mode or projected)
                          and (projected or ink.get(q['id'],{}).get('ink_state')!='ink')]
            if strict and physical:optional_ids=readable
            context_ids=[q['id'] for q in group if physical and crop_mode
                         and not reliable_question(q) and q.get('auto_layout_note')]
            rects={};descs=[];images=[];recognized={};crop_risks=set();request_failures={}
            ink_only_ids=set()
            math_details={}
            if guided:
                context_ids=[]
                if aligned is not None:
                    crop_mode=True
                    readable=[key for key in readable if any(q['id']==key and valid_box(q.get('write_box')) for q in group)]
                else:readable=[]
            for q in group:
                if q['id'] not in readable:continue
                descs.append({'id':q['id']} if strict else {k:q.get(k) for k in
                             ['id','label','type','prompt','write_box']+(['answer_slot','slot_name'] if q.get('answer_slot') else [])})
            if crop_mode:
                h,w=a.shape[:2]
                for q in group:
                    if q['id'] not in readable:continue
                    b=(windows[q['id']] if strict else
                       reading_window(q,ink.get(q['id'],{}),peers) if physical else read_box(q))
                    key=q['id'];mode=(review_modes or {}).get(key)
                    e=ink.get(key,{})
                    if physical or strict or only_ids is not None:
                        b=revision_window(q,e,b,strict,peers)
                    if q['id'] in rewrite_ids or mode=='arbiter' or (physical and valid_box(q.get('choice_slot_box')) and config.get('rewrite_second_look')):
                        b=rewrite_search_window(q,peers,strict,wide=q['id'] in rewrite_ids) or b
                    if guided and (physical or ref is not None) and not review_modes and not strict and has_choice_rubric(q):
                        # Include off-slot corrections before the initial model can
                        # commit to the earlier letter still inside the parentheses.
                        b=focused_window(q,rewrite_search_window(q,peers,False),peers,ink,keep_rewrite_margin=True)
                    if physical and strict and q['id'] not in rewrite_ids:
                        b=focused_window(q,b,peers,ink,keep_rewrite_margin=True)
                    if key in competing:
                        b=focused_window(q,rewrite_search_window(q,peers,False),peers,ink,keep_rewrite_margin=True)
                    elif mode in ('glyph','line','location'):
                        from core.ownership import anchor
                        slot=anchor(q)
                        local=e.get('ink_bbox')
                        if valid_box(slot):
                            if (valid_box(local) and not neighbor_owns(local,q,peers,ink)
                                    and not (mode=='glyph' and local[2]-local[0]>.052)):
                                candidate=padded(local,.014,.011)
                                b=candidate
                            else:b=padded(slot,.021,.011)
                            b=focused_window(q,b,peers,ink)
                    owned=e.get('ink_bbox')
                    ink_only=(key in dense and e.get('_owned_pixels') and e.get('ink_state')=='ink'
                              and key not in rewrite_ids and mode not in ('rewrite','arbiter')
                              and valid_box(owned) and not neighbor_owns(owned,q,peers,ink))
                    full_line=ink_only and key in card_words and card_spelling.needs_full_line(q,e)
                    if full_line:
                        b=focused_window(q,padded(q['write_box'],.026,.007),peers,{})
                        ink_only=False
                    if ink_only:
                        b=padded(owned,.006,.005)
                        ink_only_ids.add(key)
                    if (strict and q.get('layout_source')=='qwen4_direct' and valid_box(owned)
                            and e.get('ink_state')=='ink' and key not in competing
                            and key not in rewrite_ids and mode not in ('rewrite','arbiter')
                            and not neighbor_owns(owned,q,peers,ink)):
                        wide=full_word_window(q,peers,owned)
                        # Pixel ownership can omit entire word endings. Read the
                        # original line within neighboring row midpoints instead.
                        b=wide
                        ink_only=False
                        ink_only_ids.discard(key)
                    if (valid_box(owned) and e.get('ink_state')=='ink'
                            and not q.get('answer_slot') and not has_choice_rubric(q)
                            and not neighbor_owns(owned,q,peers,ink)):
                        from core.regions import limit_horizontal
                        from core.answer_location import union_box
                        b=limit_horizontal(q,peers,q['write_box'],union_box(b,padded(owned,.009,.003)))
                    extended_ink=False
                    if guided and strict and review_modes is None:
                        grown,edge=crop_with_guard(a,ref,q,peers,ink,b,edge_ink=True)
                        if edge and grown!=b:
                            b=grown
                            extended_ink=ink_only
                            if not ink_only or physical is False:crop_risks.add(key)
                    elif guided and physical and not ink_only and not has_choice_rubric(q):
                        b,at_edge=crop_with_guard(a,ref,q,peers,ink,b,wide=bool(mode))
                        if at_edge:crop_risks.add(q['id'])
                    if review_modes is not None:
                        b=extend_review_crop(b,q,(review_floor or {}).get(key),competing.get(key))
                        if not strict:
                            crop_risks.discard(key)
                            if physical and ink_near_crop_edge(q,e,b,w,h):crop_risks.add(key)
                    x0=max(0,int(b[0]*w));y0=max(0,int(b[1]*h))
                    pad=.999 if physical else 0
                    x1=min(w,max(x0+1,math.ceil(b[2]*w) if review_modes is not None else int(b[2]*w+pad)))
                    y1=min(h,max(y0+1,math.ceil(b[3]*h) if review_modes is not None else int(b[3]*h+pad)))
                    rects[q['id']]=[x0/w,y0/h,x1/w,y1/h];wb=q['write_box']
                    if key in crop_risks and not ink_only:
                        from core.evidence17 import clear_edges
                        if clear_edges(a,ref,rects[key],e):crop_risks.discard(key)
                    desc=descs[len(images)]
                    def in_crop(box):
                        return [(box[0]*w-x0)/(x1-x0),(box[1]*h-y0)/(y1-y0),
                                (box[2]*w-x0)/(x1-x0),(box[3]*h-y0)/(y1-y0)]
                    if not strict or physical:desc['target_box_in_crop']=in_crop(owned if ink_only else wb)
                    if physical and not full_line and (e.get('ink_state')=='ink' or e.get('ink_review_reason')=='minor_overlap') and valid_box(e.get('ink_bbox')):
                        hint=[max(0,min(1,z)) for z in in_crop(e['ink_bbox'])]
                        if valid_box(hint):desc['ink_hint_in_crop']=hint
                    pixels=send_a[y0:y1,x0:x1]
                    cropped_ink=False
                    if ink_only:
                        from core.ink import owned_ink_image
                        pixels=owned_ink_image(send_a,e,rects[key]);cropped_ink=True
                        if extended_ink:
                            target=[rects[key][0],owned[1],rects[key][2],owned[3]]
                            extended=isolate_short_ink(send_a,ref,rects[key],target)
                            if extended is not None:pixels=extended
                    elif not (review_modes is not None and has_choice_rubric(q)) and (
                        mode=='glyph' or (strict and mode=='line' and config.get('_ocr') and key not in dense)):

                        filtered=isolate_short_ink(send_a,ref,rects[q['id']],e.get('ink_bbox') if config.get('_ocr') else None)
                        if filtered is not None:pixels=filtered;cropped_ink=True
                    if (strict or mode=='glyph') and pixels.shape[0]<80:
                        factor=min(3,80/pixels.shape[0])
                        pixels=cv2.resize(pixels,None,fx=factor,fy=factor,interpolation=cv2.INTER_CUBIC)
                    if (review_modes is not None and strict and key in dense and not cropped_ink and not full_line
                            and mode!='arbiter' and e.get('ink_state')=='ink' and valid_box(owned)
                            and not neighbor_owns(owned,q,peers,ink)):
                        # Keep the complete image, with the student-specific target in crop coordinates.
                        hint=[max(0,min(1,z)) for z in in_crop(owned)]
                        if valid_box(hint):desc['target_box_in_crop']=hint
                    if mode=='arbiter':
                        pixels,target=arbitration_target(pixels,rects[key],wb)
                        if target:desc['target_box_in_crop']=target
                    crop=encode(pixels,q['id'])
                    if (not strict and not mode and not cropped_ink and not config.get('_ocr')
                            and q.get('_grading_preset')=='数学 v1.2' and q.get('layout_source')=='math_problem'):
                        from core.math_reading import last_line
                        line=last_line(pixels)
                        if line is not None:math_details[key]=line
                    crop['tag']=('绿色框标出本题目标区 ID ' if mode=='arbiter' else
                                 '已去掉印刷符号的本题手写图 ID ' if cropped_ink else '此题裁剪图 ID ')+q['id']
                    images.append(crop)
                if guided and (physical or (teacher_choices and config.get('_grading_mode')=='fast')) and review_modes is None and not strict:
                    from core.local_choice import local_choice
                    for q in group:
                        key=q['id']
                        if key not in rects or key in competing or config.get('_local_ocr_unavailable'):continue
                        try:reading=local_choice(scoring_question(q),peers,ink,send_a,ref,rects[key])
                        except (RuntimeError,ValueError,ImportError,OSError,cv2.error) as exc:
                            config['_local_ocr_unavailable']=True
                            progress('本地 OCR 暂不可用，继续用模型读图')
                            break
                        if reading and (physical or safe_teacher_ocr(q,reading,ink[key],crop_risks)):
                            recognized[key]=reading
                    if recognized:progress(f'第{page_no}面：本地 OCR 已读 {len(recognized)} 题，其余按疑点读图')
                elif review_modes and config.get('_ocr'):
                    from core.cloud_ocr import reread
                    recognized=reread(config,images,descs,ink,review_modes,strict,record,owned_ids=ink_only_ids)
                if recognized:
                    pairs=[(d,im) for d,im in zip(descs,images) if d['id'] not in recognized]
                    descs=[d for d,_ in pairs];images=[im for _,im in pairs]
                    readable=[k for k in readable if k not in recognized]
                    optional_ids=[k for k in optional_ids if k not in recognized]
                    context_ids=[k for k in context_ids if k not in recognized]
                coord='answer_bbox只相对对应ID的裁剪图归一化；不要用整页坐标。target_box_in_crop标识本题基础区域；图片扩展范围可能包含邻题。结合题干与本题位置识别，保留属于本题但越界的书写，不要把相邻题答案拼入本题。归属不确定必须标uncertain=true。'
            elif not guided:
                images=[dict(virtual or template,tag='图1：固定试题模板，不是学生答案'),dict(send_page,tag='图2：已对齐到模板的学生页，只转录图2')]
                coord='两张图已对齐且尺寸相同。answer_bbox只给图2中学生实际书写的紧致整页坐标（0到1）；不要使用图1的字迹。若无法定位则填null，并设geometry_uncertain=true。未作答时如能辨认题号可返回template_number_bbox（图1整页归一坐标）。'
            else:coord='没有可用的单题答题裁图。'
            if strict:
                coord=('只识别本题小图中的手写字。target_box_in_crop 是本题原答题位。'
                       'answer_bbox 框实际转录的字，相对该小图归一化；空白填 null。'
                       '可能写出不存在的词，照抄字母即可。')
                if dense.intersection(readable):
                    coord+=' 密集填空的target_box_in_crop是本题手写提示区，读完整词尾及相邻改写，忽略上下行。每个answer_bbox只相对当前一张小图归一化到0至1，不得累计多图坐标。禁止沿用其他图的答案或坐标。'
                if ink_only_ids:
                    coord+=' 标记为本题手写图的小图由程序按笔迹归属去掉了印刷字与邻题笔迹。'
            elif physical:
                coord=('此页已对齐到学生原卷的真实纸面，图1如有则为干净电子稿。' if projected else
                       '这是物理空白稿基准的项目，书写坐标由本地差分计算。')+(
                       '只转录各ID的最终手写、是否空白、是否看不清、必要说明；普通题按下述规则返回坐标。'
                       +('每张小图只读对应ID及基础书写区。' if crop_mode else
                         '只从图2学生页转录，用图1空白模板和题干来识别各ID，不从图1抄答案。'))
                if crop_mode:coord+=' 若有 ink_hint_in_crop，优先看该提示范围的手写，超出原书写框仍可属于本题。'
                if optional_ids:
                    coord+=' 下列ID是上面“不输出坐标”的唯一例外：'+json.dumps(optional_ids,ensure_ascii=False)
                    coord+='。若能确认完整手写，可另给 answer_bbox（以对应'+('小图' if crop_mode else '图2整页')+'为0到1坐标）；不知道就填null。'
                if context_ids and not strict:
                    images.append(dict(send_page,tag='最后一张图：校正后的整页学生卷，用于查找定位不可靠的小题'))
                    coord+=' 以下小题的基础书写区可能偏移：'+json.dumps(context_ids,ensure_ascii=False)
                    coord+='。在最后一张整页学生图按印刷题号、题干和邻题核对作答。若只在整页找到，照常转录，answer_bbox填null，勿拿错位小图判空白。'
            if any((review_modes or {}).get(q['id'])=='arbiter' for q in group):
                coord+=' 仲裁图绿色框和 target_box_in_crop 标出本题原答题位。若绿框内有划掉或涂改的旧字，默认划掉的不算答案，在绿框紧邻的左、右、上、下寻找属于本题且未划掉的新答案（勿把邻题答案算作本题），并给出新答案的 final_answer_bbox。'
            slot_rule='每个独立表格格子只读该格内的手写，不得包含同一行其他格或印刷原形词。单格空白只影响本格。' if any(q.get('answer_slot') for q in group) else ''
            read_prompt=READ_LITERAL if strict else (engine.INK_READ_PROMPT if physical else engine.READ_PROMPT)
            from core.subjects import reading_hint, grading_prompt
            read_prompt+=reading_hint(group)
            if strict and any(
                printed_initial_suffix(q, key)
                for q in group
                for key in spelling.get(q['id'], ([], False))[0]
            ):
                read_prompt+=' 首字母填空题如小图边缘露出印刷首字母或相邻印刷词，不要把相邻印刷词抄入 literal_chars 和 transcription；若印刷词与手写粘连无法区分，请设 uncertain=true 并在 note 说明。'
            if not strict and any(has_choice_rubric(q) for q in group):
                read_prompt+=' 单字母选择题只辨认最终字母，大小写、非标准笔形不算不确定。区分印刷括号与手写 C（写窄时可像左括号）；有手写但无法读清，不要判空。无法区分字母或有多个未划去的选项才标 uncertain；不要把印刷选项抄进去。'
            if strict and review_modes:
                read_prompt+=' 划改后请读完本行整个词组。横线末端、目标框右侧的同一行续写仍属于本题；不要在第一个完整单词处停止。排除邻行、相邻空格与印刷文字。'
            revision_rules=READ_REVISIONS+(CHOICE_REVISION_RULE if not strict else '')
            prompt=read_prompt+'\n最高优先级坐标规则：'+coord+slot_rule+'\n'+revision_rules+'\n只返回这些ID，每题恰好一次：'+json.dumps(descs,ensure_ascii=False)
            compact_group=(teacher_choices and config.get('_grading_mode')=='fast' and crop_mode and descs and not slot_rule
                           and all(has_choice_rubric(scoring_question(q)) and reliable_question(q) and not q.get('auto_layout_note')
                                   and not q.get('native_multi_review') and q['id'] not in competing
                                   and q['id'] not in crop_risks for q in group))
            if (choice_only or compact_group) and not strict and not review_modes:
                targets=[{'id':d['id'],'slot':d.get('target_box_in_crop')} for d in descs]
                prompt=('逐图独立读最终手写选项。slot 是本题框在小图的位置。要看框外改写；'
                        '印刷括号不是字母，不能把邻行笔迹当本题。两个未明确划掉的选项标 uncertain=true。'
                        '输出 JSON 对象 items，每题含 id,transcription,uncertain,is_blank,answer_bbox。'
                        'answer_bbox 是最终字母紧框在本图的归一坐标，无法定位填 null。'
                        +revision_rules+' 图序与题号：'+json.dumps(targets,ensure_ascii=False,separators=(',',':')))
            if config.get('_recover_initial_read'):
                prompt+='\n独立补读：逐图确认本题实际笔迹，只返回自己辨认出的内容，不参考此前结果。'
            if review_modes is not None:
                prompt+=('\n自动复核：独立重读图中笔迹，不猜标准答案。题目若只看到某个字符，照实记下；'
                         '已去印刷符号的小图中，弧形可能是手写 C。每个读出的作答都给实际笔迹 answer_bbox，仅相对于该图；'
                         '划去后另写的仍返回 final_answer_bbox。没有证据就保留不确定，切勿使用邻行。')
            if readable:
                progress(f'第{page_no}面：{"逐字母识别" if strict else "识别"} {start+1}—{start+len(group)}/{len(qs)}题（等待模型）')
                stage='自动复读' if review_modes is not None else '拼写转录' if strict else '学生识别'
                reason=request_failure_reason(stage)
                read_images=images
                detail_prompt=''
                if math_details:
                    from core.math_reading import append_details
                    read_images,detail_prompt=append_details(images,math_details,readable)
                try:found,failed=read_group(config,prompt+detail_prompt,read_images,readable,stage,record)
                except (ValueError,OSError,SpendingStop) as exc:
                    if not guided:raise
                    reason=request_failure_reason(stage,exc)
                    found,failed=[],set(readable)
                request_failures.update(dict.fromkeys(failed,reason))
                if detail_prompt:
                    from core.math_reading import compare_detail
                    for item in found:
                        if item['id'] in math_details:compare_detail(item)
                recognized.update((t['id'],t) for t in found)
                auto_rewrite_look=(
                    False if config.get('_disable_auto_review')
                    else (bool(config['rewrite_second_look']) if 'rewrite_second_look' in config else (guided and review_modes is None))
                )
                if auto_rewrite_look and (physical or ref is not None) and crop_mode:
                    second_images=[];second_descs=[];second_rects={}
                    focused=set()
                    for q in group:
                        key=q['id'];first=recognized.get(key);e=ink.get(key,{})
                        if first is None:continue
                        ordinary=not revision_state(first)
                        glyph=physical and has_choice_rubric(q) and ordinary and not single_letter(first.get('transcription'))
                        wrong_row=physical and ordinary and strict and neighbor_owns(to_page(first.get('answer_bbox'),rects[key]),q,peers,ink)
                        if not (glyph or wrong_row or (key not in rewrite_ids and should_recheck(first,q,e,peers,rects[key],a,ref))):continue
                        if glyph or wrong_row:
                            base=q.get('choice_slot_box') or q.get('write_box')
                            window=focused_window(q,spelling_window(q,{'ink_state':'ink','ink_bbox':e.get('ink_bbox')})
                                                  if wrong_row else rects[key],peers,ink)
                            if not valid_box(window):window=base
                        else:window=rewrite_search_window(q,peers,strict,wide=True)
                        if review_modes is not None:
                            window=extend_review_crop(window,q,(review_floor or {}).get(key),competing.get(key))
                        if not valid_box(window):continue
                        x,y=int(window[0]*w),int(window[1]*h)
                        u,v=min(w,math.ceil(window[2]*w)),min(h,math.ceil(window[3]*h))
                        if u<=x or v<=y:continue
                        rect=[x/w,y/h,u/w,v/h]
                        pixels=isolate_short_ink(send_a,ref,rect,e.get('ink_bbox')) if glyph else None
                        if glyph and pixels is None:continue
                        crop=encode(pixels if pixels is not None else send_a[y:v,x:u],key)
                        crop['tag']=('本题笔迹复读 ' if glyph or wrong_row else '改写搜索图 ')+key
                        second_rects[key]=rect;second_images.append(crop)
                        if glyph or wrong_row:focused.add(key)
                        second_descs.append({'id':key,'原答题位':[(z-offset)/(scale-offset) for z,offset,scale in
                            zip(q['write_box'],[x/w,y/h]*2,[u/w,v/h]*2)]})
                    if second_images:
                        second_prompt=read_prompt+'\n'+revision_rules+(
                            '\n有的图已去掉印刷括号（弧形手写可能是 C），有的是本题单行，也有的是扩大搜索图。'
                            '只认本题笔迹，回复框相对该图。\n只返回指定ID，每题一次：')+json.dumps(second_descs,ensure_ascii=False)
                        progress(f'第{page_no}面：扩大搜索 {len(second_images)} 处可能的改写')
                        try:
                            reply,log=engine.call_model(config,second_prompt,second_images)
                            log['stage']='改写扩框复读';record(log)
                            look=engine.validate_items(engine.parse_json(reply,log),list(second_rects))
                        except (ValueError,OSError,RuntimeError) as exc:
                            look=[]
                            request_failures.update(dict.fromkeys(second_rects,request_failure_reason('改写扩框复读',exc)))
                        for found in look:
                            key=found['id'];q=next(q for q in group if q['id']==key);first=recognized[key]
                            kind,box=checked_revision(found,q,peers,second_rects[key],a,ref,ink.get(key,{}).get('ink_bbox'))
                            belongs=not neighbor_owns(box,q,peers,ink)
                            own=to_page(found.get('answer_bbox'),second_rects[key])
                            line_ok=(key in focused or revision_state(first)=='cancelled') and not kind and bool((found.get('transcription') or '').strip()) and not neighbor_owns(own,q,peers,ink)
                            if (box and belongs) or line_ok or kind=='in_place' or (kind=='ambiguous' and (first.get('is_blank') or revision_state(first)=='cancelled')):
                                recognized[key]=found;rects[key]=second_rects[key];ink_only_ids.discard(key)
                            elif revision_state(first)=='cancelled' and kind!='cancelled':
                                recognized[key]=dict(first,revision='ambiguous',uncertain=True,is_blank=False)
            trans=[recognized.get(q['id'],dict(id=q['id'],transcription='',uncertain=True,
                   is_blank=False,note='没有可靠的答题区图，未按题干猜测')) for q in group]
            byid={};data=[];corrections={}
            for q,t in zip(group,trans):
                if q['id'] in request_failures:
                    byid[q['id']]=dict(id=q['id'],verdict='needs_review',reason=request_failures[q['id']])
                    continue
                e=ink.get(q['id'],{})
                t.pop('card_spelling_evidence',None)
                if q['id'] in card_words:t.pop('local_blank_confirmed',None)
                kind=revision_state(t)
                if kind=='inserted':
                    # The insertion belongs to the full answer, not a separate replacement.
                    kind='ambiguous' if has_choice_rubric(q) else None
                normalize_choice_reading(q,t)
                rect=rects.get(q['id'],[0,0,1,1])
                candidate=to_page(t.get('answer_bbox'),rect)
                if (not kind and not physical and not student_card and not t.get('is_blank')
                        and (t.get('transcription') or '').strip() and math_neighbor_owns(candidate,q,peers)):
                    t['rejected_read']=dict(text=t['transcription'],box=candidate)
                    t.update(transcription='',uncertain=True,is_blank=False,answer_bbox=None,
                             local_transcription_rejected=True,note='读数落在邻题已确认的书写格，请核对本题作答')
                    byid[q['id']]=dict(id=q['id'],verdict='needs_review',reason=t['note'])
                    continue
                if not kind and (q['id'] in dense or (physical and (strict or guided))) and neighbor_owns(candidate,q,peers,ink):
                    t.update(transcription='',literal_chars=[],uncertain=True,is_blank=False,answer_bbox=None,local_transcription_rejected=True,
                             note='识别框落在邻题笔迹，未采用转录')
                elif (q['id'] in dense and not kind and (t.get('transcription') or '').strip()
                        and not owns_transcription(candidate,q,peers,ink,a,ref)):
                    fallback=isolated_transcription_anchor(q,rect,peers,ink,a,ref,ink_only=q['id'] in ink_only_ids) if candidate is None and review_modes is not None else None
                    if fallback is None and review_modes is not None and not t.get('uncertain') and not t.get('is_blank'):
                        from core.evidence17 import anchored_read
                        fallback=anchored_read(q,rect,peers,ink,a,ref,candidate)
                    if fallback is not None:
                        t["answer_bbox"]=[(v-rect[i%2])/(rect[i%2+2]-rect[i%2]) for i,v in enumerate(fallback)]
                        t['local_transcription_anchor']=True
                    else:
                        t['rejected_read']=dict(text=t.get('transcription'),box=candidate)
                        t.update(transcription='',literal_chars=[],uncertain=True,is_blank=False,answer_bbox=None,local_transcription_rejected=True,
                                 note='转录没有本题笔迹位置支持，交给复读核对')
                if kind=='in_place':
                    t.update(uncertain=True,is_blank=False)
                    if neighbor_owns(to_page(t.get('answer_bbox'),rect),q,peers,ink):
                        t.update(transcription='',literal_chars=[],answer_bbox=None)
                    choice=has_choice_rubric(q)
                    eligible=(choice and q['id'] not in competing and single_letter(t.get('transcription')) in choice_letters(q)
                              and clean_choice_ink(q,e,a,ref,peers,ink))
                    from core.math_grading import is_math
                    byid[q['id']]={'id':q['id'],'verdict':'needs_review','spelling_checked':strict,
                                  'reason':('选项疑似叠写，需独立确认保留字母' if choice else
                                            '数字或符号有涂改，请核对保留的算式和结果' if is_math(q) else
                                            '同一个单词内有字母涂改，请核对本题原行笔迹')}
                    if eligible:byid[q['id']]['choice_in_place_candidate']=True
                    continue
                if physical and has_choice_rubric(q) and not kind and not (t.get('transcription') or '').strip():
                    # A handwriting-shaped stroke may survive in the local
                    # slot even when assignment to an individual row failed.
                    target=q.get('choice_slot_box') or q.get('write_box')
                    if valid_box(e.get('ink_bbox')) or (valid_box(target) and
                            isolate_short_ink(a,ref,focused_window(q,target,peers,ink)) is not None):
                        t.update(is_blank=False,uncertain=True,note='括号附近有手写，未能辨认所选字母')
                        byid[q['id']]={'id':q['id'],'verdict':'needs_review','reason':'检测到手写选项，不能按未作答判错'}
                        continue
                if kind=='cancelled' and not t.get('uncertain') and not (t.get('transcription') or '').strip():
                    t.update(is_blank=True,transcription='')
                    corrections[q['id']]=(kind,None)
                    byid[q['id']]={'id':q['id'],'verdict':'incorrect','reason':'旧答案已划掉，没有保留的新作答'}
                    continue
                if kind=='cancelled':kind='ambiguous'
                if kind=='ambiguous':
                    t.update(uncertain=True,is_blank=False)
                    corrections[q['id']]=(kind,None)
                    byid[q['id']]={'id':q['id'],'verdict':'needs_review','reason':'不能唯一确定改写后保留的是哪一处，请核对原卷'}
                    continue
                if kind=='replaced':
                    if (t.get('transcription') or '').strip():t['is_blank']=False
                    _,final=checked_revision(t,q,peers,rect,a,ref,e.get('ink_bbox'))
                    claimed=to_page(t.get('final_answer_bbox'),rect)
                    if physical and (neighbor_owns(claimed,q,peers,ink) or (q['id'] in dense and not valid_box(final))):
                        t.update(transcription='',literal_chars=[],uncertain=True,is_blank=False,
                                 note='未确认改写笔迹属于本题，请核对本题原行')
                        byid[q['id']]={'id':q['id'],'verdict':'needs_review','spelling_checked':strict,
                                      'reason':'改写后的作答位置无法确认，请核对本题实际答案'}
                        continue
                    corrections[q['id']]=(kind,final)
                # 必须在差分逻辑改写 is_blank / uncertain 之前检查原始转录。
                card_word=q['id'] in card_words and not kind
                card_empty=(card_word and q['id'] not in crop_risks
                            and q['id'] not in ink_only_ids and q['id'] in rects
                            and card_spelling.confirmed_empty(q,t,e,rect,a,ref,reg))
                if physical:
                    e=ink.get(q['id'],{});state=e.get('ink_state')
                    text=t.get('transcription','').strip()
                    if projected and text:t['is_blank']=False
                    if card_word and not text and not card_empty:
                        t.update(is_blank=False,uncertain=True,note=t.get('note') or '本行留空证据不足，请核对原卷')
                    elif not projected and valid_box(e.get('ink_bbox')) and (t.get('is_blank') is True or not text):
                        t.update(is_blank=False,uncertain=True,note='本地找到墨迹，模型未读出可靠答案')
                    elif not projected and state=='no_ink' and not q.get('auto_layout_note') and not t.get('uncertain') and not text:
                        t.update(is_blank=True,note='本地未见有效墨迹，模型也没有转录出作答')
                    elif state=='no_ink' and text:
                        # Keep the semantic verdict. Lack of a local box is a
                        # geometry issue, not proof of an unreadable answer.
                        t['is_blank']=False
                    elif not projected and state in ('uncertain','unavailable','no_ink') and t.get('is_blank') is True:
                        t.update(uncertain=True,note='差分不够确定，不能据此判空白')
                    if not text and not t.get('is_blank'):
                        t['uncertain']=True
                    if t.get('uncertain'):t['is_blank']=False
                if (strict and not projected and not kind and q['id'] not in request_failures
                        and q['id'] in recognized and not (t.get('transcription') or '').strip()
                        and not t.get('literal_chars') and not t.get('local_transcription_rejected')
                        and (card_empty if card_word else confirm_empty_spelling(q,e,a,ref,peers))):
                    t.update(is_blank=True,uncertain=False,note='本地对照空白底图确认未作答',
                             local_blank_confirmed=True)
                    if card_empty:t['card_spelling_evidence']='blank'
                if strict:
                    if t.get('is_blank') and not t.get('local_blank_confirmed') and (
                            valid_box(ink.get(q['id'],{}).get('ink_bbox')) or (q.get('auto_layout_note') and not reliable_question(q))):
                        t.update(is_blank=False,uncertain=True,note='有笔迹或位置不明确，无法确认留空')
                    if (t.get('transcription') or '').strip():t['is_blank']=False
                    byid[q['id']]=spelling_verdict(q,t,spelling[q['id']],q['id'] in isolated_ids)
                    if t.get('uncertain') and byid[q['id']]['verdict']=='incorrect' and not (
                            physical and e.get('ink_state')!='ink'):
                        t['uncertain']=False
                    continue
                if (physical or template.get('student_consensus')) and t.get('is_blank') and (projected or ink.get(q['id'],{}).get('ink_state')=='no_ink'):
                    byid[q['id']]={'id':q['id'],'verdict':'incorrect','reason':'在对齐后的学生原卷未识别到作答' if projected else '空白卷差分与转录均未发现作答'}
                    continue
                score_q=scoring_question(q) if guided else q
                if score_q is not q and (kind or t.get('uncertain') or q['id'] in competing or q['id'] in crop_risks):
                    score_q=q
                local=choice_verdict(score_q,t)
                if local and local['verdict']!='needs_review':t.update(uncertain=False,is_blank=False)
                if local is None:local=literal_verdict(q,t)
                if local is not None:byid[q['id']]=local
                elif guided and (t.get('uncertain') or q['id'] in crop_risks):
                    byid[q['id']]={'id':q['id'],'verdict':'needs_review','reason':'未取得完整且清晰的作答，先核对原卷'}
                else:
                    read_data={k:t[k] for k in ('id','transcription','is_blank','uncertain','note') if k in t} if physical else t
                    from core.answers import effective_rubric
                    data.append({**read_data,'prompt':q['prompt'],'answer':q['answer'],'rubric':effective_rubric(q)})
            if data:
                progress(f'第{page_no}面：判断 {start+1}—{start+len(group)}/{len(qs)}题（等待模型）')
                grading=('这是第二遍独立复核。按老师评分规则，确有歧义就保留待审。\n' if review_modes is not None else '')
                ids=[x['id'] for x in data]
                grade_client=config
                if review_modes is None and config.get('_text_grader'):
                    from core.dual_review import shared_reviewer
                    grade_client=shared_reviewer(config,config['_text_grader'])
                stage='自动复判' if review_modes is not None else '判分'
                reason=request_failure_reason(stage)
                try:found,failed=read_group(grade_client,grading_prompt(grading+engine.GRADE_PROMPT,group,data),[],ids,
                                            stage,record,grading=True)
                except (ValueError,OSError,SpendingStop) as exc:
                    if not guided:raise
                    reason=request_failure_reason(stage,exc)
                    found,failed=[],set(ids)
                request_failures.update(dict.fromkeys(failed,reason))
                readings={t['id']:t for t in trans}
                byid.update((v['id'],engine.grading_fields(readings[v['id']],v)) for v in found)
                for key in failed:byid[key]={'id':key,'verdict':'needs_review','reason':'判分请求未完成，可单独继续'}
            for q,t in zip(group,trans):
                v=byid[q['id']]
                if not strict:v=engine.apply_rubric(q,t,v)
                r={**t,**v,'id':q['id'],'label':q['label'],'page':page_no,'reviewed':False,'geometry_review':False}
                if t['uncertain'] or (t.get('is_blank') is True and v['verdict'] in CHECK_VERDICTS):r['verdict']='needs_review'
                bb=t.get('answer_bbox');r['source_answer_bbox']=copy.deepcopy(bb)
                if t.get('rejected_read'):r['rejected_read']=t['rejected_read']
                r['read_box']=copy.deepcopy(rects.get(q['id']))
                if review_modes is not None:r['review_read_box']=r['read_box']
                r['is_blank']=t.get('is_blank') is True and not (strict and r['verdict']=='needs_review')
                if physical:
                    for key in ('mark_box','check_mm','check_style','print_number_bbox',
                                'number_bbox','template_number_bbox','slot_box','answer_slot',
                                'candidate_bbox','candidate_source','ink_recovered','ink_review_reason','ink_core_fraction'):
                        r.pop(key,None)
                    r.update((k,v) for k,v in ink.get(q['id'],{'ink_bbox':None,'ink_state':'unavailable'}).items()
                             if k!='_owned_pixels')
                    r['answer_bbox']=r['ink_bbox']
                    state=r['ink_state']
                    r['geometry_review']=ink_location_needs_review(r,q)
                    r['mapping_note']={
                        'ink':('按原卷纸面的电子稿差分定位' if projected else '空白扫描差分定位') if not r.get('ink_recovered') else '在扩展区外找到归属明确的附近笔迹',
                        'no_ink':('已读到作答文字，尚未从扫描图确认批注位置' if t.get('transcription') else '未定位到本题笔迹'),
                        'uncertain':'墨迹较淡、跨题或印刷残影，需要核对位置',
                        'unavailable':'差分不可用，已继续识别文字'
                    }[state]
                    if projected and r['is_blank']:
                        r['geometry_review']=bool(valid_box(r.get('ink_bbox')) or q.get('auto_layout_note'))
                        if r['geometry_review']:r['mapping_note']='模型未读到作答，但笔迹或题位不明确，请看原卷'
                    if not r['is_blank'] and r['geometry_review']:
                        suggestion=None
                        if not valid_box(r.get('ink_bbox')) and q['id'] in optional_ids and valid_box(bb):
                            crop=rects.get(q['id'],[0,0,1,1])
                            candidate=[crop[i%2]+bb[i]*(crop[i%2+2]-crop[i%2]) for i in range(4)]
                            suggestion=model_candidate(candidate,q,peers)
                        if valid_box(r.get('ink_bbox')):
                            r['candidate_source']='ink_uncertain'
                        elif suggestion:
                            r['candidate_bbox']=suggestion;r['candidate_source']='model_aligned'
                            r['mapping_note']+='；橙色标记是模型建议位置，待确认'
                        else:
                            suggestion=print_candidate(q)
                            if suggestion:
                                r['candidate_bbox']=suggestion;r['candidate_source']='printed_anchor'
                                r['mapping_note']+='；橙色标记是题位候选，待确认'
                elif crop_mode and q['id'] in rects:
                    crop=rects[q['id']]
                    r['answer_bbox']=[crop[0]+bb[0]*(crop[2]-crop[0]),crop[1]+bb[1]*(crop[3]-crop[1]),crop[0]+bb[2]*(crop[2]-crop[0]),crop[1]+bb[3]*(crop[3]-crop[1])] if valid_box(bb) else None
                else:
                    r['answer_bbox']=bb if valid_box(bb) else None
                    r['geometry_review']=t.get('geometry_uncertain') is not False or (not r['is_blank'] and r['answer_bbox'] is None)
                    r['mapping_note']='在已对齐到模板的学生整页图上识别'
                if q.get('native_multi_review') or (q.get('auto_layout_note') and (
                        r['geometry_review'] or not reliable_question(q))):
                    r['geometry_review']=True
                    r['mapping_note']=(r.get('mapping_note','')+'；'+q.get('auto_layout_note','印刷稿有多个作答位，需核对')).strip('；')
                # 合成底图也有差分证据，但不能把整页当实物空白卷，或用模板坐标覆盖纸面落点。
                local_ink=ink.get(q['id'],{})
                consensus=template.get('student_consensus') and not student_card
                bracket_edge=((physical or consensus) and local_ink.get('ink_review_reason')=='bracket_edge'
                              and not revision_state(t))
                if bracket_edge:
                    # 同一处偏写被读成了字母，不能独立证明它的落点正确。
                    r.update(geometry_review=True,source_location_conflict=True,ink_review_reason='bracket_edge')
                elif (consensus and not physical and r['is_blank'] and local_ink.get('ink_state')=='no_ink'
                      and q.get('layout_source')=='ocr_parentheses_v096' and valid_box(q.get('number_bbox'))):
                    # 双方均确认空答时，圈实测题号，避免单字母错圈的额外留边带入正文。
                    r.update(ink_state='no_ink',print_number_bbox=q['number_bbox'])
                elif physical and not q.get('native_multi_review') and not revision_state(t) and r['verdict'] in DECIDED:
                    b=choice_location(q,t,ink.get(q['id'],{}),peers,ink,a,ref,to_page(bb,rects.get(q['id'],[0,0,1,1])))
                    if (guided and not strict and q['id'] not in competing and has_choice_rubric(q)
                        and not t.get('uncertain') and (review_modes or (not b and r.get('geometry_review')))):
                        from core.local_choice import corroborated_choice
                        try:confirmed=corroborated_choice(q,t.get('transcription'),peers,a,ref)
                        except (RuntimeError,ValueError,ImportError,OSError,cv2.error):confirmed=None
                        if confirmed:
                            b=confirmed
                            r.update(local_choice_confirmed=True,initial_ink_state=state,ink_state='ink')
                    if (not b and not strict and not has_choice_rubric(q) and not t.get('uncertain')
                        and not q.get('auto_layout_note') and state=='no_ink' and r.get('candidate_source')=='model_aligned'):
                        from core.ownership import confirmed_text_location
                        b=confirmed_text_location(q,r['candidate_bbox'],peers,ink,a,ref)
                        if b:r.update(initial_ink_state=state,ink_state='ink')
                    if b:
                        r.update(ink_bbox=b,answer_bbox=b,geometry_review=False,mapping_note='已在本题笔迹处定位')
                        r.pop('candidate_source',None);r.pop('candidate_bbox',None)
                if physical and strict and not revision_state(t) and valid_box(bb) and valid_box(r.get('ink_bbox')):
                    from core.ownership import fraction
                    candidate=to_page(bb,rects.get(q['id'],[0,0,1,1]))
                    # Agreement on spelling cannot certify a different location.
                    # Keep both sources visible and ask the existing second pass.
                    if fraction(candidate,r['ink_bbox'])<.25 and fraction(r['ink_bbox'],candidate)<.25:
                        r.update(geometry_review=True,source_location_conflict=True,
                                 mapping_note='转录所指笔迹与本地落点不一致，请核对保留的最终作答')
                if r.get('local_blank_confirmed'):
                    r.update(answer_bbox=None,ink_bbox=None,ink_state='no_ink',geometry_review=False,
                             print_number_bbox=q.get('number_bbox') or q.get('write_box'))
                    if r.get('card_spelling_evidence')=='blank':
                        r.update(mapping_note='书写行与空白底图相符，按印刷题号标注')
                        r.pop('candidate_source',None);r.pop('candidate_bbox',None)
                slot=q.get('write_box') if q.get('answer_slot') else None
                if r['is_blank'] and not q.get('answer_slot') and (
                        physical or (reliable_question(q) and not q.get('auto_layout_note') and not q.get('native_multi_review'))):
                    r['print_number_bbox']=q.get('number_bbox') or q.get('write_box')
                if frame is not None:
                    r['answer_bbox']=physical_box(r['answer_bbox'],frame)
                    r['print_number_bbox']=physical_box(q.get('number_bbox') or r.get('print_number_bbox') or r.get('template_number_bbox'),frame)
                    slot=physical_box(slot,frame)
                if q.get('answer_slot'):
                    r['answer_slot']=q['answer_slot']
                    r['slot_box']=slot
                correction,final=corrections.get(q['id'],(None,None))
                mark_q=q if frame is None else {**q,**{k:physical_box(q.get(k),frame)
                              for k in ('write_box','number_bbox','prompt_bbox','choice_slot_box')}}
                if frame_warning and frame is None and not physical and not valid_box(r.get('answer_bbox')):
                    mark_q={k:v for k,v in q.items() if k not in ('write_box','number_bbox','prompt_bbox','choice_slot_box')}
                if correction:
                    r['revision_state']=correction
                    r['all_ink_bbox']=r.get('ink_bbox')
                    final=physical_box(final,frame) if frame is not None else final
                    r['final_answer_bbox']=final
                    if valid_box(final):
                        r.update(ink_bbox=final,answer_bbox=final,
                                 geometry_review=bool(q.get('native_multi_review') or r['verdict']=='needs_review'),
                                 mapping_note='已跳过划掉的字，只在保留的新答案上落笔')
                    else:
                        r.update(ink_bbox=None,answer_bbox=None)
                        if correction=='cancelled':
                            r.update(geometry_review=False,mapping_note='只见已取消的旧答案，按未作答处理')
                        else:
                            r.update(geometry_review=True,mapping_note='改写后的落点无法确认，请点保留的新答案')
                    for key in ('candidate_bbox','candidate_source','crossed_answer_bbox'):r.pop(key,None)
                else:
                    for key in ('final_answer_bbox','crossed_answer_bbox','revision','revision_state'):r.pop(key,None)
                    kind=revision_state(t)
                    if kind in ('in_place','inserted'):r['revision_state']=kind
                if q['id'] in competing:
                    r['other_choice_box']=competing[q['id']]
                    if r.get('revision_state')!='replaced' or not valid_box(r.get('final_answer_bbox')):
                        r.update(verdict='needs_review',reason='框内外各有一处疑似作答，请确认最终保留的选项')
                if physical and valid_box(r.get('read_box')) and valid_box(ink.get(q['id'],{}).get('ink_bbox')):
                    r['crop_ink_checked']=not ink_near_crop_edge(q,ink[q['id']],r['read_box'],a.shape[1],a.shape[0])
                if q['id'] in crop_risks:
                    r.update(crop_suspect=True, geometry_review=True,verdict='needs_review',
                             mapping_note='答题笔迹靠近裁图边缘，可能有遗漏，请核对整份原卷')
                if q['id'] in request_failures:
                    mark_request_failed(r,request_failures[q['id']])
                elif q['id'] in card_words and card_spelling.clearly_wrong(q,r,spelling[q['id']]):
                    r.update(verdict='incorrect',card_spelling_evidence='split',
                             reason='逐字母与整词转录一致，两段分别核对及连写均与可接受拼写不符')
                if mark_q.get('layout_source')=='math_problem':
                    place_mark(r,mark_q,paper,page_image=a if frame is None else review_pages[str(page_no)])
                else:
                    place_mark(r,mark_q,paper)
                if bracket_edge and r.get('geometry_review') and not r.get('position_pending'):
                    r['geometry_note']='笔迹明显偏出印刷括号，请核对本题作答位置'
                if config.get("model"):r["read_model"]=config["model"]
                group_results.append(r)
            return group_results

        start=0
        jobs=[]
        for group,strict in page_groups:
            if parallel:
                jobs.append(GROUP_POOL.submit(grade_group,group,strict,start,dict(config)))
            else:results.extend(grade_group(group,strict,start,config))
            start+=len(group)
        if tf:
            from core.tf_reader import grade_tf_group
            # Use the original aligned pixels for the visual reading.
            if parallel:
                from core.spending import init_request_runtime
                init_request_runtime(config)
            tf_ref=ref if ref is not None or student_card else decode(template)
            for start in range(0,len(tf),group_size):
                args=(config,tf[start:start+group_size],send_a,tf_ref,ink,competing,paper,record)
                kwargs=dict(frame=frame,floors=review_floor,peers=peers)
                if parallel:jobs.append(GROUP_POOL.submit(grade_tf_group,*args,**kwargs))
                else:results.extend(grade_tf_group(*args,**kwargs))
        for job in jobs:results.extend(job.result())
    order={q['id']:i for i,q in enumerate(questions)}
    results.sort(key=lambda r:order[r['id']])
    return {'results':results,'original_results':copy.deepcopy(results),'registrations':registrations,'review_pages':review_pages,'coordinate_space':'template','pipeline_version':PIPELINE_VERSION}
