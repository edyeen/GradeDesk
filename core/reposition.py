"""Refresh unreviewed physical mark locations using saved scans, without APIs."""
from core.answer_location import print_candidate,reliable_question
from core.geometry import decode
from core.choices import recover_choice_review
from core.ink import analyze_ink
from core.layout import ink_location_needs_review,needs_comparison_position,place_mark
from core.marks import DECIDED, valid_box
from core.print_geometry import needs_paper_frame


def rebuild_printed_layout(questions,templates):
    """Try printed geometry independently of old hand-drawn rectangles."""
    from core.auto_layout import auto_layout
    trial=[]
    for q in questions:
        if q.get('answer_slot') or q.get('native_multi_review'):
            trial.append(q);continue
        trial.append({k:v for k,v in q.items() if k not in ('layout_source','layout_confirmed',
            'write_box','bbox','number_bbox','prompt_bbox','read_region','anchor','ink_row_y',
            'field_id','field_slot','pdf_geometry_kind','pdf_answer_lines','choice_slot_box')})
    out,_=auto_layout(trial,templates)
    lookup={q['id']:q for q in out}
    return [n if n['page']==q['page'] and valid_box(n.get('write_box')) and
            (reliable_question(n) or (not reliable_question(q) and
                n.get('layout_source') in ('ocr_short_lane_v096','native_short_lane_v096')))
            else q for q in questions for n in (lookup[q['id']],)]


def relocate_pending(run,questions,templates,paper,rebuild=False,prepared=False):
    qs={q['id']:q for q in questions}
    count=cleared=0
    for side,reg in run.get('registrations',{}).items():
        index=int(side)-1
        if not 0<=index<len(templates):continue
        blank=templates[index]
        if (blank.get('student_card_template') or blank.get('paper_reference')!='physical_blank_v093'
                or needs_paper_frame(blank,paper)):continue
        aligned=run.get('review_pages',{}).get(side)
        if not aligned or reg.get('mode')=='ai_local':continue
        rows=[r for r in run['results'] if r['page']==index+1 and r['id'] in qs]
        pending=[r for r in rows if not r.get('revision_state') and not any(r.get(k) for k in ('reviewed','manual_mark','teacher_verdict'))
                 and (rebuild or r.get('position_pending') or r.get('geometry_review'))]
        if not pending:continue
        from core.auto_layout import auto_layout
        page_no=index+1
        local=[dict(qs[r['id']],page=1) for r in rows]
        if not prepared:
            local=rebuild_printed_layout(local,[blank]) if rebuild else auto_layout(local,[blank])[0]
        local_byid={q['id']:dict(q,page=page_no) for q in local}
        try:evidence=analyze_ink(decode(blank),decode(aligned),list(local_byid.values()),reg)
        except ValueError:continue
        for r in pending:
            q=local_byid[r['id']];e=evidence[r['id']]
            # A saved blank verdict conflicts with new ink: show its position
            # but leave the answer/blank decision to the teacher.
            conflict=valid_box(e.get('ink_bbox')) and r.get('is_blank')
            if e['ink_state']=='no_ink' and r.get('is_blank'):continue
            recovered=recover_choice_review(q,r) if rebuild and not conflict else False
            for key in ('ink_review_reason','ink_core_fraction','ink_recovered'):r.pop(key,None)
            r.update(e)
            r['answer_bbox']=e['ink_bbox']
            r['geometry_review']=bool(conflict or ink_location_needs_review(r,q) or q.get('native_multi_review') or
                                      (q.get('auto_layout_note') and not reliable_question(q)))
            if conflict:
                r['is_blank']=False;r['verdict']='needs_review'
                r['mapping_note']='旧结果判为空白，但本地找到了笔迹，请核对原卷和判分'
            else:
                r['mapping_note']='已按印刷答题位更新位置'+('；按已转录字母重新判分' if recovered else '，保留原判分')
            old_candidate=r.get('candidate_bbox') if r.get('candidate_source')=='model_aligned' else None
            r.pop('candidate_bbox',None);r.pop('candidate_source',None)
            if q.get('answer_slot'):r['slot_box']=q.get('write_box')
            if not valid_box(e['ink_bbox']):
                candidate=old_candidate if valid_box(old_candidate) else print_candidate(q)
                if candidate:
                    r['candidate_bbox']=candidate;r['candidate_source']='model_aligned' if valid_box(old_candidate) else 'printed_anchor'
                    r['mapping_note']+='；橙色标记是位置候选，待确认'
            place_mark(r,q,paper);count+=1
            if not r['position_pending'] and not r['geometry_review']:cleared+=1
    return count,cleared


def repair_run_preview(run,questions,paper):
    """Expose old missing marks immediately using only same-paper anchors."""
    if run.get('coordinate_space')!='template':return
    qs={q['id']:q for q in questions}
    for r in run['results']:
        reg=run.get('registrations',{}).get(str(r['page']),{})
        if (reg.get('ink_status') and not reg.get('print_frame') and not r.get('reviewed') and r.get('position_pending') and
            r['verdict'] in DECIDED and not needs_comparison_position(r,qs.get(r['id'],{}))):
            place_mark(r,qs.get(r['id'],{}),paper)
