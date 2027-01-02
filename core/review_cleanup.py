"""Resolve a stale layout warning only when a single printed slot has real ink."""
import re
from core.choices import single_letter
from core.marks import DECIDED, init_mark, valid_box
from core.review_position import FINAL_POSITION_NOTE, restore_final_position_conflict

MULTI_NOTE='此题印刷稿含多个答题位，但未能唯一对应答案；请核对各空'
STALE_AUTO_LAYOUT_NOTES=frozenset((
    '未唯一匹配印刷题干，沿用AI候选区域，需检查',
    '未确定答题空间，沿用AI候选区域，需检查',
))


def single_slot(q):
    lines=q.get('pdf_answer_lines') or []
    if (q.get('native_multi_review') or q.get('answer_slot') or len(lines)!=1 or
            not valid_box(lines[0]) or q.get('pdf_geometry_kind')!='parentheses' or
            not q.get('confirmed') or q.get('needs_context') or not single_letter(q.get('answer'))):
        return None
    if not re.search(r'判断|选择|匹配|正误|对错|配对|单选|choice|match|true.false',q.get('type',''),re.I):
        return None
    if re.search(r'多选|不定项|多项|select all',q.get('type','')+' '+q.get('prompt',''),re.I):
        return None
    return lines[0]


def normalize_question(q):
    b=single_slot(q)
    if b and q.get('auto_layout_note')==MULTI_NOTE:
        q.pop('auto_layout_note')
        q.update(write_box=b[:],bbox=b[:],choice_slot_box=b[:])
        q.pop('read_region',None)
        q['anchor']=[(b[0]+b[2])/2,(b[1]+b[3])/2]
        return True
    if (q.get('auto_layout_note') and (q.get('layout_source')=='manual' or q.get('layout_confirmed') is True)
            and valid_box(q.get('write_box')) and not q.get('native_multi_review')
            and not q.get('native_binding_conflict')):
        q.pop('auto_layout_note',None)
        return True
    return False


def clear_stale_manual_layout_review(q,r,entry=None):
    from core.answer_location import reliable_question
    from core.dual_review import _text
    if (not reliable_question(q) or q.get('auto_layout_note') or q.get('native_multi_review')
            or q.get('native_binding_conflict') or not r.get('geometry_review')
            or r.get('position_pending') or not valid_box(r.get('mark_box'))
            or r.get('verdict') not in DECIDED or r.get('uncertain') or r.get('is_blank')
            or r.get('mapping_note') not in STALE_AUTO_LAYOUT_NOTES
            or any(r.get(k) for k in ('reviewed','teacher_verdict','manual_mark','revision_state',
                                      'other_choice_box','crop_suspect','source_location_conflict',
                                      'model_request_failed','candidate_source'))):
        return False
    if entry:
        if entry.get('state')=='conflict':return False
        second=entry.get('second')
        if second is not None:
            if second.get('model_request_failed') or second.get('verdict')!=r['verdict']:
                return False
            if _text(second,q)!=_text(r,q):return False
    r.update(geometry_review=False,mapping_note='题框已确认，沿用一致的识别结果')
    if entry and entry.get('state')=='uncertain' and entry.get('second'):
        entry['state']='agreed'
        if entry.get('first'):entry['first']['geometry_review']=False
        entry['second']['geometry_review']=False
    return True


def reconcile_saved_precision(r,q,entry,prec_entry,run=None):
    from copy import deepcopy
    from core.answer_location import reliable_question
    from core.dual_review import reconcile_tie
    from core.layout import review_issue
    if (not entry or not prec_entry or not prec_entry.get('third')
            or r.get('verdict')!='needs_review'
            or any(r.get(k) for k in ('reviewed','teacher_verdict','manual_mark',
                                      'tf_status','revision_expert','glyph_expert'))):
        return False
    stale_ok=(reliable_question(q) and not q.get('auto_layout_note')
              and not q.get('native_multi_review') and not q.get('native_binding_conflict')
              and r.get('mapping_note') in STALE_AUTO_LAYOUT_NOTES)
    def clean(row):
        if not row:return None
        copy=deepcopy(row)
        if (stale_ok and copy.get('geometry_review') and not copy.get('position_pending')
                and valid_box(copy.get('mark_box')) and not copy.get('uncertain')
                and not any(copy.get(k) for k in ('revision_state','source_location_conflict',
                                                  'crop_suspect','other_choice_box','model_request_failed'))):
            copy['geometry_review']=False
        return copy
    first,second,third=(clean(entry.get('first')),clean(entry.get('second')),clean(prec_entry.get('third')))
    from core.model_registry import canonical_model_key
    run_dict = run if isinstance(run, dict) else {}
    t_key=canonical_model_key(
        (third or {}).get('fallback_model')
        or (third or {}).get('read_model')
        or (((run_dict.get('precision_review') or {}).get('model') or {}).get('model'))
        or ''
    )
    f_key=canonical_model_key(
        (first or {}).get('fallback_model')
        or (first or {}).get('read_model')
        or ((run_dict.get('grading_connection') or {}).get('model'))
        or run_dict.get('model')
        or ''
    )
    s_key=canonical_model_key(
        (second or {}).get('fallback_model')
        or (second or {}).get('read_model')
        or (((run_dict.get('dual_review') or {}).get('reviewer') or {}).get('model'))
        or run_dict.get('auto_review_model')
        or ''
    )
    if t_key and t_key in {m for m in (f_key, s_key) if m}:
        return False
    settled,state=reconcile_tie(r,first,second,third,q)
    if state!='resolved' or review_issue(settled):
        return False
    style=r.get('check_style')
    r.clear()
    r.update(settled,reviewed=True)
    if style and not r.get('check_style'):r['check_style']=style
    prec_entry['state']='resolved'
    return True


def restore_saved_empty_answers(run,questions,templates,paper):
    from core.answer_location import reliable_question
    from core.geometry import decode
    from core.ink import analyze_ink, ink_reference_page
    from core.layout import place_mark, review_issue
    from core.pipeline import confirm_empty_spelling
    from core.print_geometry import needs_paper_frame

    if run.get('coordinate_space')!='template':return 0
    byid={q['id']:q for q in questions}
    audits=run.get('dual_review',{}).get('items',{})
    precs=run.get('precision_review',{}).get('items',{})
    fixed=0
    for side,reg in run.get('registrations',{}).items():
        page=int(side)
        if not 1<=page<=len(templates):continue
        template=templates[page-1]
        aligned=run.get('review_pages',{}).get(side)
        reference=ink_reference_page(template)
        if (not aligned or not reg.get('alignment_checked') or reg.get('print_frame')
            or reg.get('mode')=='ai_local' or reference is None
            or needs_paper_frame(template,paper)):continue
        spelling_blanks=[]
        plain_blanks=[]
        for r in run.get('results',()):
            if r.get('page')!=page or any(r.get(k) for k in ('reviewed','teacher_verdict','manual_mark','revision_state','final_source_conflict')):
                continue
            q=byid.get(r['id'],{})
            if not reliable_question(q) or q.get('auto_layout_note') or q.get('native_multi_review'):
                continue
            entry=audits.get(r['id'],{})
            prec=precs.get(r['id'],{})
            passes=[p for p in (entry.get('first'),entry.get('second'),prec.get('third')) if p and not p.get('model_request_failed')]
            if (r.get('spelling_checked') and r.get('note')=='有笔迹或位置不明确，无法确认留空'
                    and not (r.get('transcription') or '').strip()
                    and all(not (p.get('transcription') or '').strip() and not p.get('literal_chars') for p in passes)):
                spelling_blanks.append(r)
            elif (r.get('is_blank') is True and r.get('verdict')=='incorrect' and not r.get('uncertain')
                    and r.get('geometry_review')
                    and (r.get('candidate_source')=='printed_anchor' or r.get('mapping_note') in STALE_AUTO_LAYOUT_NOTES)
                    and not r.get('position_pending') and not q.get('answer_slot')
                    and all(p.get('is_blank') is True and not (p.get('transcription') or '').strip() for p in passes)):
                plain_blanks.append(r)
        if not spelling_blanks and not plain_blanks:continue
        peers=[q for q in questions if q.get('page')==page]
        try:
            ref,scan=decode(reference),decode(aligned)
            evidence=analyze_ink(ref,scan,peers,reg)
        except (OSError,ValueError):continue
        for r in spelling_blanks:
            q=byid[r['id']];e=evidence.get(r['id'],{})
            if not ((e.get('ink_state')=='no_ink' and not valid_box(e.get('ink_bbox')))
                    or confirm_empty_spelling(q,e,scan,ref,peers)):
                continue
            trial=dict(r,is_blank=True,uncertain=False,verdict='incorrect',reason='本题未作答',
                       note='本地对照空白底图确认未作答',local_blank_confirmed=True,
                       geometry_review=False,answer_bbox=None,ink_bbox=None,ink_state='no_ink',
                       mapping_note='未定位到本题笔迹',
                       print_number_bbox=q.get('number_bbox') or q.get('write_box'))
            for k in ('candidate_source','candidate_bbox'):trial.pop(k,None)
            place_mark(trial,q,paper)
            if not review_issue(trial):
                r.clear();r.update(trial);fixed+=1
        for r in plain_blanks:
            q=byid[r['id']];e=evidence.get(r['id'],{})
            if e.get('ink_state')!='no_ink' or valid_box(e.get('ink_bbox')):continue
            trial=dict(r,geometry_review=False,mapping_note='未定位到本题笔迹',
                       print_number_bbox=q.get('number_bbox') or q.get('write_box'))
            for k in ('candidate_source','candidate_bbox'):trial.pop(k,None)
            place_mark(trial,q,paper)
            if not review_issue(trial):
                r.clear();r.update(trial);fixed+=1
    return fixed


def restore_saved_rewrite_locations(run,questions,templates,paper):
    """Recover verified retained-ink marks for saved decided rewrites without moving teacher marks."""
    from core.auto_review import final_locations_disagree
    from core.dual_review import _text
    from core.geometry import decode
    from core.ink import ink_reference_page
    from core.layout import place_mark, review_issue
    from core.print_geometry import needs_paper_frame
    from core.revisions import checked_revision

    if run.get('coordinate_space')!='template':return 0
    byid={q['id']:q for q in questions}
    originals={r['id']:r for r in run.get('original_results',())}
    audits=run.get('dual_review',{}).get('items',{})
    precs=run.get('precision_review',{}).get('items',{})
    fixed=0

    # 1. Relaxed agreement for saved location-disagreement-only holds where text & verdict agreed.
    for r in run.get('results',()):
        if (r.get('mapping_note')!=FINAL_POSITION_NOTE or r.get('final_source_conflict')
                or r.get('verdict') not in DECIDED or r.get('uncertain') or r.get('position_pending')
                or not valid_box(r.get('mark_box'))
                or any(r.get(k) for k in ('reviewed','teacher_verdict','manual_mark','other_choice_box'))):
            continue
        q=byid.get(r['id'],{})
        entry=audits.get(r['id'],{})
        first,second=entry.get('first'),entry.get('second')
        if (first and second and not second.get('model_request_failed')
                and first.get('verdict')==second.get('verdict')==r['verdict']
                and _text(first,q)==_text(second,q)==_text(r,q)
                and not final_locations_disagree(first,second)):
            r.update(geometry_review=False,mapping_note='已跳过划掉的字，只在保留的新答案上落笔')
            if entry.get('state')=='uncertain':entry['state']='agreed'
            fixed+=1

    # 2. Recover missing final_answer_bbox for saved decided replaced rewrites via ink snapping.
    for side,reg in run.get('registrations',{}).items():
        page=int(side)
        if not 1<=page<=len(templates):continue
        template=templates[page-1]
        aligned=run.get('review_pages',{}).get(side)
        reference=ink_reference_page(template)
        if (not aligned or not reg.get('alignment_checked') or reg.get('print_frame')
            or reg.get('mode')=='ai_local' or reference is None
            or needs_paper_frame(template,paper)):continue
        candidates=[r for r in run.get('results',()) if r.get('page')==page
                    and r.get('revision_state')=='replaced' and not valid_box(r.get('final_answer_bbox'))
                    and r.get('verdict') in DECIDED and not r.get('uncertain') and not r.get('is_blank')
                    and (r.get('transcription') or '').strip()
                    and not any(r.get(k) for k in ('reviewed','teacher_verdict','manual_mark',
                                                   'other_choice_box','crop_suspect','source_location_conflict','final_source_conflict'))]
        if not candidates:continue
        peers=[q for q in questions if q.get('page')==page]
        try:ref,scan=decode(reference),decode(aligned)
        except (OSError,ValueError):continue
        for r in candidates:
            qid=r['id'];q=byid.get(qid,{})
            entry=audits.get(qid,{});prec=precs.get(qid,{})
            if entry.get('state')=='conflict':continue
            second=entry.get('second')
            if second and not second.get('model_request_failed'):
                if _text(second,q)!=_text(r,q):continue
            sources=[s for s in (prec.get('third'),second,entry.get('first'),originals.get(qid),r)
                     if s and valid_box(s.get('source_answer_bbox')) and valid_box(s.get('read_box'))
                     and _text(s,q)==_text(r,q)]
            found=None
            for src in sources:
                fake=dict(src,revision='replaced',final_answer_bbox=src['source_answer_bbox'],
                          uncertain=False,is_blank=False)
                _,box=checked_revision(fake,q,peers,src['read_box'],scan,ref,None)
                if valid_box(box):
                    found=box;break
            if not valid_box(found):continue
            trial=dict(r,final_answer_bbox=found,ink_bbox=found,answer_bbox=found,
                       geometry_review=False,position_pending=False,
                       mapping_note='已自动定位改写后保留的新答案')
            place_mark(trial,q,paper)
            if not review_issue(trial):
                r.clear();r.update(trial)
                if entry.get('state')=='uncertain':entry['state']='agreed'
                fixed+=1
    return fixed


def clear_stale_review(q,r):
    b=single_slot(q)
    note=r.get('mapping_note') or ''
    ink=r.get('ink_bbox')
    if (not b or MULTI_NOTE not in note or r.get('position_pending') or
            r.get('revision_state') or r.get('ink_state')!='ink' or not valid_box(ink) or
            not valid_box(r.get('mark_box')) or not r.get('geometry_review') or
            r.get('verdict') not in DECIDED or r.get('uncertain') or
            r.get('is_blank') or not single_letter(r.get('transcription'))):
        return False
    for box in (ink,r['mark_box']):
        x,y=(box[0]+box[2])/2,(box[1]+box[3])/2
        if not (b[0]-.006<=x<=b[2]+.006 and b[1]-.006<=y<=b[3]+.006):return False
    if ink[2]-ink[0]>.052 or ink[3]-ink[1]>.049:return False
    r.update(geometry_review=False,mapping_note='已在唯一括号内定位该作答')
    return True


def restore_guarded_choice(row,q,first,audit,peers,evidence,scan,ref,paper):
    """Revisit old geometry-only holds using saved readings and corrected pixels."""
    from core.choices import choice_verdict,has_choice_rubric
    from core.grading_modes import ink_near_crop_edge
    from core.layout import place_mark,review_issue
    from core.ownership import anchor,choice_location,compact_slot_ink,separate_choice_ink

    if row.get('tf_status') or not has_choice_rubric(q) or row.get('verdict')!='needs_review':
        return False
    if not (row.get('other_choice_box') or row.get('crop_suspect')):
        return False
    if any(row.get(k) for k in ('teacher_verdict','reviewed','model_request_failed',
                                'revision_state','source_location_conflict','final_source_conflict','is_blank')):
        return False
    if audit.get('state')=='conflict':return False
    letter=single_letter(row.get('transcription'))
    if not letter or row.get('uncertain') is not False:return False
    reads=[r for r in (first,audit.get('second')) if r and not r.get('model_request_failed')]
    if not reads or any(r.get('uncertain') is not False or single_letter(r.get('transcription'))!=letter
                        or r.get('revision_state') or r.get('is_blank')
                        or re.search(r'划掉|涂改|无法确认|多个答案|两个.{0,3}选项',r.get('note') or '')
                        for r in reads):
        return False
    e=evidence[q['id']];h,w=scan.shape[:2]
    if separate_choice_ink(q,peers,scan,ref,evidence):return False
    if ink_near_crop_edge(q,e,row.get('read_box'),w,h):return False
    slot=anchor(q)
    if not valid_box(slot):return False
    box=choice_location(dict(q,choice_slot_box=slot),row,e,peers,evidence,scan,ref)
    if not box and len(reads)>=2:
        fallback=compact_slot_ink(q,scan,ref)
        box=choice_location(q,row,{},peers,evidence,scan,ref,fallback)
    if not box:return False
    # A single saved read is sufficient only for a strong in-core answer that
    # was held solely by the old crop rule. Competing-ink cases require agreement.
    if len(reads)<2 and (row.get('other_choice_box') or e.get('ink_state')!='ink'
                        or (e.get('ink_core_fraction') or 0)<.95):
        return False
    if not (slot[0]<=(box[0]+box[2])/2<=slot[2] and slot[1]<=(box[1]+box[3])/2<=slot[3]):
        return False
    grade=choice_verdict(q,{'transcription':letter,'uncertain':False})
    if not grade or grade['verdict']=='needs_review':return False
    repaired={**row,**e,**grade,'ink_bbox':box,'answer_bbox':box,'geometry_review':False,
              'position_pending':False,'crop_ink_checked':True,
              'mapping_note':'已核查答题框、实际墨迹和旧转录'}
    for k in ('crop_suspect','other_choice_box','candidate_bbox','candidate_source'):
        repaired.pop(k,None)
    if row.get('manual_mark'):
        if not valid_box(row.get('mark_box')):return False
    else:place_mark(repaired,q,paper)
    if review_issue(repaired):return False
    row.clear()
    row.update(repaired)
    return True


def restore_saved_safe_marks(run,questions,templates,paper):
    """Recheck geometry for saved decisions, leaving the scores and teacher edits intact."""
    from core.geometry import decode
    from core.ink import analyze_ink, ink_reference_page
    from core.layout import can_use_safe_mark,place_mark,place_safe_mark
    from core.print_geometry import needs_paper_frame

    if run.get('coordinate_space')!='template':return 0
    byid={q['id']:q for q in questions}
    original={r['id']:r for r in run.get('original_results',())}
    audits=run.get('dual_review',{}).get('items',{})
    fixed=0
    for side,reg in run.get('registrations',{}).items():
        page=int(side)
        if not 1<=page<=len(templates):continue
        template=templates[page-1]
        aligned=run.get('review_pages',{}).get(side)
        reference=ink_reference_page(template)
        if (not aligned or not reg.get('alignment_checked') or reg.get('print_frame')
            or reg.get('mode')=='ai_local' or reference is None
            or needs_paper_frame(template,paper)):continue
        pending=[r for r in run['results'] if r.get('page')==page
                 and (r.get('geometry_review') or r.get('position_pending'))
                 and not r.get('revision_state') and can_use_safe_mark(r,byid.get(r['id'],{}))]
        guarded=[r for r in run['results'] if r.get('page')==page and r['id'] in byid
                 and r.get('verdict')=='needs_review' and (r.get('other_choice_box') or r.get('crop_suspect'))]
        if not pending and not guarded:continue
        peers=[q for q in questions if q.get('page')==page]
        try:
            ref,scan=decode(reference),decode(aligned)
            evidence=analyze_ink(ref,scan,peers,reg)
        except (OSError,ValueError):continue
        for r in guarded:
            key=r['id']
            fixed+=restore_guarded_choice(r,byid[key],original.get(key),audits.get(key,{}),
                                          peers,evidence,scan,ref,paper)
        for r in pending:
            q=byid[r['id']]
            e=evidence.get(r['id'],{})
            # If corrected geometry exposes a blank/ink conflict, keep it queued.
            if r.get('is_blank') and valid_box(e.get('ink_bbox')):
                r.update(e)
                r['geometry_review']=True
                continue
            if not valid_box(e.get('ink_bbox')):continue
            trial={**r,**e,'answer_bbox':e['ink_bbox']}
            if not place_safe_mark(trial,q,paper):continue
            if e.get('ink_state')=='ink' and (e.get('ink_core_fraction') or 0)>=.8:
                # A trustworthy corrected box can supply a precise mark, provided
                # the ordinary placement rules do not reject its extent.
                exact={**r,**e,'answer_bbox':e['ink_bbox'],'geometry_review':False,'position_pending':False,
                       'mapping_note':'已按纠正后的题框行中心重新定位同题笔迹'}
                for k in ('candidate_source','candidate_bbox'):exact.pop(k,None)
                place_mark(exact,q,paper)
                if not exact['geometry_review'] and not exact['position_pending']:trial=exact
            r.pop('candidate_source',None);r.pop('candidate_bbox',None)
            trial.pop('candidate_source',None);trial.pop('candidate_bbox',None)
            r.update(trial)
            fixed+=1
    return fixed


def repair_saved_review(project):
    from core.layout import seed_layout
    from core.math_grading import math_questions
    for q in project['questions']:normalize_question(q)
    seed_layout(project['questions'])
    scoring=math_questions(project,project['questions'])
    byid={q['id']:q for q in scoring}
    paper=project.get('settings',{}).get('paper',[195,270])
    fixed=styles=0
    from core.auto_review import clear_deduction
    from core.choices import choice_verdict
    from core.layout import review_issue
    for run in project['runs']:
        if run.get('revision')!=project.get('revision'):continue
        original={r['id']:r for r in run.get('original_results',())}
        entries=run.get('dual_review',{}).get('items',{})
        precs=run.get('precision_review',{}).get('items',{})
        for r in run.get('results',[]):
            if not r.get('check_style'):
                init_mark(r);styles+=1
            if restore_final_position_conflict(run,r):continue
            if r.get('transcription') and r.get('ink_state')=='no_ink' and r.get('geometry_review'):
                old='本地未见有效墨迹，请结合学生作答确认'
                if old in (r.get('mapping_note') or ''):
                    r['mapping_note']=r['mapping_note'].replace(old,'已读到作答文字，尚未从扫描图确认批注位置')
            q=byid.get(r['id'],{})
            first=original.get(r['id'],{})
            entry=entries.get(r['id'],{})
            if (entry.get('state')=='missing'
                and run.get('grading_mode')!='precise'
                and r.get('reason')=='拟扣分的作答未完成复读，请核对原字迹后判分'
                and not any(r.get(k) for k in ('reviewed','manual_mark','teacher_verdict','geometry_review','position_pending','revision_state','source_location_conflict','crop_suspect'))
                and first.get('verdict')=='incorrect' and clear_deduction(first)
                and first.get('transcription')==r.get('transcription')
                and (choice_verdict(q,r) or {}).get('verdict')=='incorrect'):
                r.update(verdict='incorrect',reason='框内选项清晰，与已确认答案不同')
                fixed+=1
            if (r.get('verdict')=='needs_review' and entry.get('state')=='conflict'
                and not any(r.get(k) for k in ('reviewed','manual_mark','teacher_verdict','uncertain'))
                and single_letter(entry.get('first',{}).get('transcription'))
                and single_letter(entry.get('first',{}).get('transcription'))==single_letter((entry.get('second') or {}).get('transcription'))):
                grade=choice_verdict(q,{'transcription':single_letter(entry['first']['transcription']),'uncertain':False})
                if grade and grade['verdict'] in DECIDED:
                    r.update(grade)
                    entry['state']='agreed' if not r.get('geometry_review') and not r.get('position_pending') else 'uncertain'
                    fixed+=1
            if clear_stale_review(q,r):fixed+=1
            if clear_stale_manual_layout_review(q,r,entry or None):fixed+=1
            if reconcile_saved_precision(r,q,entry,precs.get(r['id']),run=run):fixed+=1
        fixed+=restore_saved_empty_answers(run,project['questions'],project.get('blank',[]),paper)
        fixed+=restore_saved_rewrite_locations(run,project['questions'],project.get('blank',[]),paper)
        fixed+=restore_saved_safe_marks(run,scoring,project.get('blank',[]),paper)
        from core.layout import place_mark
        for r in run.get('results',[]):
            q=byid.get(r['id'],{})
            if r.get('final_source_conflict'):continue
            # Clear stale geometry_review / replaced flags on confirmed blank incorrect rows.
            if (r.get('is_blank') and r.get('verdict')=='incorrect'
                    and not any(r.get(k) for k in ('teacher_verdict','manual_mark','other_choice_box'))
                    and r.get('ink_state')!='ink' and not valid_box(r.get('ink_bbox')) and not valid_box(r.get('final_answer_bbox'))):
                if r.get('revision_state')=='replaced':
                    e=entries.get(r['id'],{});pe=precs.get(r['id'],{})
                    passes=[x for x in (e.get('first'),e.get('second'),pe.get('third')) if x]
                    if passes and all(x.get('verdict')=='incorrect' and x.get('is_blank') for x in passes):
                        r.pop('revision_state',None)
                        if not valid_box(r.get('print_number_bbox')) and valid_box(q.get('number_bbox') or q.get('write_box')):
                            r['print_number_bbox']=(q.get('number_bbox') or q.get('write_box'))[:]
                        place_mark(r,q,paper)
                        r['geometry_review']=False;r['position_pending']=False
                        fixed+=1
                if r.get('geometry_review') and not r.get('position_pending') and valid_box(r.get('mark_box')) and r.get('revision_state') not in ('replaced','ambiguous'):
                    r['geometry_review']=False
                    fixed+=1
            # Clear stale geometry_review on decided rewrites that already have a valid final_answer_bbox.
            if (r.get('verdict') in DECIDED and r.get('revision_state')=='replaced'
                    and valid_box(r.get('final_answer_bbox')) and valid_box(r.get('mark_box'))
                    and r.get('geometry_review') and not r.get('position_pending')
                    and not any(r.get(k) for k in ('other_choice_box','source_location_conflict','crop_suspect','model_request_failed'))):
                r['geometry_review']=False
                fixed+=1
            # For any clearly decided answer still held only for position, place a safe mark inside the question box.
            if (r.get('verdict') in DECIDED and (r.get('geometry_review') or r.get('position_pending'))
                    and r.get('uncertain') is False and r.get('revision_state')!='ambiguous'
                    and not any(r.get(k) for k in ('teacher_verdict','manual_mark','other_choice_box','crop_suspect',
                                                   'source_location_conflict','model_request_failed'))):
                from core.layout import place_safe_mark
                if place_safe_mark(r,q,paper):
                    fixed+=1
        from core.layout import enforce_run_review_holds
        enforce_run_review_holds(run)
        for r in run.get('results',[]):
            if not r.get('reviewed') and r.get('verdict') in DECIDED and not review_issue(r) and valid_box(r.get('mark_box')):
                r['reviewed']=True
        if 'auto_review_summary' in run:
            run['auto_review_summary']['remaining']=sum(bool(review_issue(r)) for r in run.get('results',()))
    return fixed,styles


def local_retry_candidates(run,questions):
    from core.choices import has_choice_rubric
    from core.layout import review_issue, row_incomplete_review_reason
    byid={q['id']:q for q in questions}
    if run.get('choice_geometry_checked') or not run.get('grading_mode'):return []
    audited=run.get('dual_review',{}).get('items',{})
    return [r for r in run.get('results',()) if review_issue(r) and has_choice_rubric(byid.get(r['id'],{}))
            and single_letter(r.get('transcription')) and not any(r.get(k) for k in
            ('tf_status','reviewed','teacher_verdict','teacher_transcription','manual_mark','revision_state','other_choice_box','source_location_conflict','final_source_conflict','model_request_failed'))
            and audited.get(r['id'],{}).get('state')!='conflict'
            and not row_incomplete_review_reason(run,r)]


def needs_saved_choice_check(run,questions):
    from core.choices import has_choice_rubric
    return (not run.get('choice_geometry_checked') and run.get('grading_mode')
            and run.get('pipeline_version',0)<111 and any(has_choice_rubric(q) for q in questions))


def recheck_saved_choices(run,questions,templates,paper):
    from core.choices import choice_verdict
    from core.geometry import decode
    from core.layout import place_mark
    from core.local_choice import corroborated_choice
    from core.ink import ink_reference_page
    pending=local_retry_candidates(run,questions)
    legacy=needs_saved_choice_check(run,questions)
    if not pending and not legacy:return 0
    total=0
    byid={q['id']:q for q in questions}
    sides={r['page'] for r in (run['results'] if legacy else pending)}
    for side in sorted(sides):
        reference=ink_reference_page(templates[side-1]);image=run.get('review_pages',{}).get(str(side))
        if reference is None or not image:continue
        a,ref=decode(image),decode(reference)
        if a.shape!=ref.shape:continue
        peers=[q for q in questions if q['page']==side]
        if legacy:
            from collections import defaultdict
            from core.ownership import anchor,separate_choice_ink
            lines=defaultdict(dict)
            for q in peers:
                if q.get('pdf_geometry_kind')!='parentheses':continue
                other=separate_choice_ink(q,peers,a,ref)
                if other:lines[(q.get('group'),other[2]<anchor(q)[0])][q['id']]=other
            competing={k:b for group in lines.values() if len(group)>=3 for k,b in group.items()}
            for r in run['results']:
                key=r['id']
                if (key not in competing or any(r.get(k) for k in ('teacher_verdict','teacher_transcription','manual_mark','reviewed'))
                    or (r.get('revision_state')=='replaced' and valid_box(r.get('final_answer_bbox')))):continue
                r.update(other_choice_box=competing[key],verdict='needs_review',
                         reason='本组多行均在框外另写了选项，需核对最终保留的作答')
                for audit in ('dual_review','precision_review'):
                    item=run.get(audit,{}).get('items',{}).get(key)
                    if item:item['legacy_layout']=True
        for r in pending:
            if r['page']!=side or r.get('other_choice_box'):continue
            q=byid[r['id']]
            audit=run.get('dual_review',{}).get('items',{}).get(r['id'],{})
            notes=' '.join(str(r.get(k) or '') for k in ('note','reason'))
            if re.search('划掉|涂改|两个选项|多个选项|多个答案|改写',notes):continue
            if any((x:=audit.get(k)) and (x.get('revision_state') or
                   (single_letter(x.get('transcription')) and single_letter(x['transcription'])!=single_letter(r['transcription'])))
                   for k in ('first','second')):continue
            try:b=corroborated_choice(q,r['transcription'],peers,a,ref)
            except (RuntimeError,ValueError,ImportError,OSError):return total
            if not b:continue
            grade=choice_verdict(q,{'transcription':r['transcription']})
            if not grade or grade['verdict']=='needs_review':continue
            r.update(grade,uncertain=False,is_blank=False,ink_state='ink',ink_bbox=b,answer_bbox=b,
                     geometry_review=False,position_pending=False,local_choice_confirmed=True,
                     mapping_note='本地复读与原转录一致，已在框内定位唯一字母')
            for k in ('crop_suspect','candidate_source','candidate_bbox','ink_review_reason'):r.pop(k,None)
            place_mark(r,q,paper);total+=1
    run['choice_geometry_checked']=True
    return total
