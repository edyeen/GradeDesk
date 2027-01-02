"""One targeted second pass after initial grading, before human review."""
from copy import deepcopy
import re
import unicodedata

from core.choices import has_choice_rubric,single_letter,choice_letters
from core.layout import review_issue
from core.marks import DECIDED, valid_box
from core.partial_credit import hold_for_score
from core.math_grading import is_math, transcription_key
from core.review_position import hold_disputed_readings
from core.spelling import spelling_spec
from core.spending import SpendingStop
from core.model_response import request_failure_reason


def deduction_requires_review(row,question):
    """A confident OCR mismatch is still only a proposed spelling deduction."""
    return bool(question and spelling_spec(question) is not None and
                row.get('verdict')=='incorrect' and not row.get('is_blank'))


def clear_deduction(row):
    return (_certain(row) and row.get('ink_state')=='ink' and not row.get('revision_state')
            and not row.get('crop_suspect') and not row.get('source_location_conflict')
            and not row.get('model_request_failed') and not row.get('ink_review_reason') and not row.get('other_choice_box'))


def rev_risk(row):
    return any(row.get(k) for k in ('revision_state','crop_suspect','source_location_conflict',
                                     'model_request_failed','uncertain','ink_review_reason'))

def review_plan(rows,questions,*,prior=(),scope='issues',independent=False,guarded=False):
    """Only send rows a new reading may resolve; never override a teacher."""
    byid={q['id']:q for q in questions}
    old={r['id']:r for r in prior}
    modes={}
    for r in rows:
        q=byid.get(r['id'])
        pair=bool(r.get('other_choice_box'))
        unresolved_revision=r.get('revision_state') in ('replaced','ambiguous','cancelled','inserted') and not valid_box(r.get('final_answer_bbox'))
        risk_check=scope=='risk' and (r.get('verdict') in ('incorrect','partial')
                    or (q and has_choice_rubric(q)) or rev_risk(r))
        proposed_deduction=guarded and r.get('verdict')=='incorrect' and not r.get('is_blank') and not clear_deduction(r)
        if (not q or q.get('omr_boxes') or not q.get('confirmed') or q.get('needs_context') or q.get('native_multi_review')
                or r.get('comparison_hold') or r.get('partial_score_hold')
                or (r.get('revision_expert')=='missing' and r.get('model_request_failed'))
                or r.get('tf_status') or r.get('revision_expert') in ('resolved','ambiguous') or r.get('glyph_expert') or r.get('teacher_verdict') or r.get('manual_mark') or r.get('reviewed')
                or (r.get('auto_review') and not independent)
                or (scope!='all' and not risk_check and not review_issue(r) and not unresolved_revision and not pair and not proposed_deduction
                    and not deduction_requires_review(r,q)) or not valid_box(q.get('write_box'))):
            continue
        previous=old.get(r['id'])
        if previous and previous.get('teacher_verdict'):continue
        rev=r.get('revision_state')
        note=r.get('note') or ''
        if rev=='in_place' and has_choice_rubric(q):
            if r.get('choice_in_place_candidate'):modes[r['id']]='location'
        elif rev=='in_place' or re.search(r'多个未划掉|两个未划|两个仍保留|two uncrossed',note,re.I):
            if not independent:continue
            modes[r['id']]='line'
        elif pair or rev or r.get('source_location_conflict') or r.get('crop_suspect'):
            modes[r['id']]='rewrite'
        elif has_choice_rubric(q):
            modes[r['id']]='glyph' if not single_letter(r.get('transcription')) else 'location'
        elif spelling_spec(q):
            modes[r['id']]='line'
        elif not independent and r.get('transcription') and r.get('verdict')=='needs_review' and not r.get('uncertain'):
            # A clear transcription with a disputed open-ended score is a
            # rubric decision, not a reason to OCR the same image again.
            continue
        else:
            modes[r['id']]='location' if r.get('geometry_review') else 'line'
    return modes


def _text(r,q=None):
    raw=r.get('transcription') or ''
    import re
    if re.fullmatch(r'[①-⑳㉑-㉟㊱-㊿\s]+',raw):return ''.join(raw.split())
    if q and has_choice_rubric(q):return single_letter(raw) or raw.strip().casefold()
    if is_math(q):return transcription_key(raw)
    norm=' '.join(unicodedata.normalize('NFKC',raw).split())
    spec=spelling_spec(q) if q else None
    if spec and spec[0]:
        from core.spelling import _raw_answer_keys, printed_initial_suffix
        for full in _raw_answer_keys(q):
            suffix=printed_initial_suffix(q,full)
            if not suffix:continue
            spaced=f'{full[0]} {suffix}'
            if (norm in (suffix,spaced) if spec[1]
                    else norm.casefold() in (suffix.casefold(),spaced.casefold())):
                norm=full
                break
    return norm if spec and spec[1] else norm.casefold()


def _certain(row):
    if row.get('verdict') not in DECIDED or review_issue(row) or not valid_box(row.get('mark_box')):
        return False
    if row.get('uncertain') or row.get('is_blank') or not _text(row):return False
    # Do not treat the program's provisional fallback as handwriting.
    return valid_box(row.get('ink_bbox') or row.get('answer_bbox') or row.get('final_answer_bbox'))


def choice_in_place_agrees(first,new,q):
    """A word-only label cannot override independent agreement on a clean glyph."""
    if not (first.get('choice_in_place_candidate') and has_choice_rubric(q)
            and not first.get('other_choice_box') and new and _certain(new)
            and not any(new.get(k) for k in ('revision','revision_state','other_choice_box','crop_suspect',
                                             'source_location_conflict','model_request_failed'))):
        return False
    if any(re.search(r'两个未划|多个未划|两个仍保留|叠写难辨|看不清|two uncrossed',r.get('note') or '',re.I)
           for r in (first,new)):
        return False
    letter=single_letter(first.get('transcription'))
    a=first.get('ink_bbox');b=new.get('ink_bbox')
    if letter not in choice_letters(q) or letter!=single_letter(new.get('transcription')):
        return False
    from core.ownership import fraction
    return valid_box(a) and valid_box(b) and fraction(b,a)>=.50 and fraction(a,b)>=.50


def final_locations_disagree(previous,new):
    """Two readings of a retained rewrite must also agree on where it is."""
    a=previous.get('final_answer_bbox');b=(new or {}).get('final_answer_bbox')
    if not valid_box(a) or not valid_box(b):return False
    iw=max(0,min(a[2],b[2])-max(a[0],b[0]))
    ih=max(0,min(a[3],b[3])-max(a[1],b[1]))
    intersection=iw*ih
    union=(a[2]-a[0])*(a[3]-a[1])+(b[2]-b[0])*(b[3]-b[1])-intersection
    if union>0 and intersection/union>=.60:return False
    # Single-letter VLM boxes on a rewrite can vary in padding while pointing
    # to the same compact glyph on the same row.
    wa,wb=a[2]-a[0],b[2]-b[0]
    if max(wa,wb)<=.065 and max(a[3]-a[1],b[3]-b[1])<=.045:
        ca_x,ca_y=(a[0]+a[2])/2,(a[1]+a[3])/2
        cb_x,cb_y=(b[0]+b[2])/2,(b[1]+b[3])/2
        gap_x=max(0,max(a[0],b[0])-min(a[2],b[2]))
        if abs(ca_y-cb_y)<=.015 and gap_x<=.010 and abs(ca_x-cb_x)<=.038:
            return False
    return True


def location_evidence_confirmed(previous,new):
    """Reusing local ink alone cannot resolve a conflicting model location."""
    if final_locations_disagree(previous,new):return False
    return not previous.get('source_location_conflict') or bool(
        new and not new.get('source_location_conflict') and
        (valid_box(new.get('source_answer_bbox')) or valid_box(new.get('final_answer_bbox'))))


def merge_auto_review(rows,replies,questions,plan):
    byid={q['id']:q for q in questions}
    second={r['id']:r for r in replies}
    out=[];resolved=0
    for previous in rows:
        key=previous['id'];r=deepcopy(previous)
        if key not in plan or r.get('teacher_verdict') or r.get('manual_mark') or r.get('teacher_position'):
            out.append(r);continue
        deduction=deduction_requires_review(r,byid.get(key))
        new=second.get(key)
        if not new or new.get('model_request_failed'):
            if new and new.get('model_request_failed'):
                r.update(verdict='needs_review',is_blank=False,reviewed=False,
                         reason=new.get('reason') or '自动复读请求未完成，请核对调用记录')
                r.pop('auto_approved',None)
                r.pop('score_ratio',None)
            elif r.get('revision_state')=='inserted':
                r.update(verdict='needs_review',reason='插入补写未完成复读，请核对完整原答')
            elif r.get('revision_state')=='cancelled':
                r.update(verdict='needs_review',reason='划掉的答案尚未完成扩大范围复核，请确认是否另写了新答案')
            elif deduction:
                r.update(verdict='needs_review',reason='拟扣分的拼写未完成复读，请核对原字迹后判分')
            r['auto_review']='incomplete';out.append(r);continue
        if pending:=hold_for_score(byid.get(key,{}),r,new):
            hold_disputed_readings(pending,previous,new)
            out.append(dict(pending,auto_review='unresolved'));continue
        before,after=_text(r,byid.get(key)),_text(new,byid.get(key))
        differs=bool(before and after and before!=after)
        if (r.get('revision_state')=='cancelled') != (new.get('revision_state')=='cancelled'):
            differs=True
        if 'inserted' in (r.get('revision_state'),new.get('revision_state')):
            differs=differs or not (before and after and _certain(r) and _certain(new))
        old_clear=r['verdict'] in DECIDED and not r.get('is_blank')
        cancelled_confirmed=(plan[key]=='rewrite' and r.get('revision_state')=='cancelled'
                             and new.get('revision_state')=='cancelled' and new.get('is_blank')
                             and new.get('verdict')=='incorrect' and not review_issue(new))
        if r.get('revision_state')=='in_place' and has_choice_rubric(byid.get(key,{})):
            if choice_in_place_agrees(r,new,byid[key]):
                r=deepcopy(new);r['auto_review']='resolved';resolved+=1
            else:r['auto_review']='unresolved'
        elif ((_certain(new) or cancelled_confirmed) and location_evidence_confirmed(r,new)
                and not differs and not (old_clear and r['verdict']!=new['verdict'])):
            r=deepcopy(new);r['auto_review']='resolved';resolved+=1
        elif differs or (old_clear and new['verdict'] in DECIDED and r['verdict']!=new['verdict']):
            r['auto_review']='conflict'
            r['verdict']='needs_review'
            if differs:
                r['reason']=(f'两遍识别不一致：初读「{previous.get("transcription") or "未识别"}」，'
                             f'复读「{new.get("transcription") or "未识别"}」；请看原卷。')
            else:r['reason']='两遍判分不一致，请按原卷和评分规则核对。'
        else:
            r['auto_review']='unresolved'
            if r.get('revision_state')=='cancelled':
                r.update(verdict='needs_review',reason='划改后是否另有新答案仍不明确，请核对原卷')
            elif deduction:
                r.update(verdict='needs_review',reason='拟扣分的拼写未取得一致且清晰的复读结果，请核对原字迹')
        hold_disputed_readings(r,previous,new)
        out.append(r)
    return out,resolved


def recheck_completed(config,initial,questions,templates,submission,paper,record,progress,*,prepared=None,paper_frames=None,
                      reviewer=None,scope='issues',evidence_cache=None):
    if config.get('_disable_auto_review') and reviewer is None:
        return dict(
            initial,
            auto_review_summary=dict(
                resolved=0,
                attempted=0,
                remaining=sum(bool(review_issue(r)) for r in initial['results']),
            ),
        )
    from core.glyph_rescue_agent import glyph_plan,review_glyphs
    from core.revision_agent import pending_revision_ids,review_revisions
    from core.review_upgrade import resume_upgrade

    initial,upgrade_attempted,upgrade_resolved=resume_upgrade(
        config,initial,questions,templates,submission,paper,record,progress,
        prepared=prepared,reviewer=reviewer,evidence_cache=evidence_cache)
    model=config.get('_tie_breaker') or reviewer or config
    options=dict(prepared=prepared,evidence_cache=evidence_cache)
    first_glyphs=glyph_plan(initial,questions)
    first_revisions=pending_revision_ids(initial,questions)-set(first_glyphs)
    if first_glyphs and first_revisions and config.get('_parallel_grade_groups'):
        from concurrent.futures import ThreadPoolExecutor
        from core.spending import init_request_runtime

        init_request_runtime(config)
        def serialized(callback):
            def emit(value):
                with config['_request_lock']:callback(value)
            return emit

        args=(config,model,initial,questions,templates,paper,serialized(record),serialized(progress))
        with ThreadPoolExecutor(max_workers=2) as pool:
            glyph_job=pool.submit(review_glyphs,*args,**options)
            revision_job=pool.submit(review_revisions,*args,exclude_ids=first_glyphs,submission=submission,**options)
            glyph_run,glyph=glyph_job.result()
            revision_run,expert=revision_job.result()
        known={r['id']:r for r in glyph_run['results'] if r['id'] in first_glyphs}
        initial={**revision_run,'glyph_review':glyph_run.get('glyph_review',{}),
                 'results':[known.get(r['id'],r) for r in revision_run['results']]}
    else:
        initial,glyph=review_glyphs(config,model,initial,questions,templates,paper,record,progress,**options)
        initial,expert=review_revisions(config,model,initial,questions,templates,paper,record,progress,
                                        exclude_ids=first_glyphs,submission=submission,**options)
    result=_recheck_completed(config,initial,questions,templates,submission,paper,record,progress,
                              prepared=prepared,paper_frames=paper_frames,reviewer=reviewer,
                              scope=scope,evidence_cache=evidence_cache)
    result,post=review_glyphs(config,model,result,questions,templates,paper,record,progress,exclude_ids=first_glyphs,**options)
    summary=result['auto_review_summary']
    summary['attempted']+=upgrade_attempted
    summary['resolved']+=upgrade_resolved
    for key,reports in (('revision_expert',(expert,)),('glyph_expert',(glyph,post))):
        finished=[r for r in reports if r]
        if not finished:continue
        summary[key]={k:sum(r[k] for r in finished) for k in ('attempted','resolved')}
        for k,v in summary[key].items():summary[k]+=v
        for r in finished:
            if r['error']:summary.setdefault('error',r['error'])
    summary['remaining']=sum(bool(review_issue(r)) for r in result['results'])
    return result


def _recheck_completed(config,initial,questions,templates,submission,paper,record,progress,*,prepared=None,paper_frames=None,
                      reviewer=None,scope='issues',evidence_cache=None):
    """Reuse the first pass alignment and usage limits; keep initial on errors."""
    from core.pipeline import grade_template,review_read_floor
    if reviewer is not None:
        from core.dual_review import verify
        return verify(config,reviewer,initial,questions,templates,submission,paper,record,progress,
                      prepared=prepared,paper_frames=paper_frames,scope=scope,evidence_cache=evidence_cache)
    plan=review_plan(initial['results'],questions,prior=initial.get('original_results',()))
    if not plan:
        return dict(initial,auto_review_summary=dict(resolved=0,attempted=0,remaining=sum(bool(review_issue(r)) for r in initial['results'])))
    progress(f'自动复核：重读 {len(plan)} 道有疑点的题')
    # Mutate only the switch, not the request meter, cache, or request history.
    previous=config.get('rewrite_second_look')
    config['rewrite_second_look']=False
    error=None
    try:
        checked=grade_template(config,questions,templates,submission,paper,record,progress,
                               paper_frames=paper_frames,only_ids=set(plan),review_modes=plan,
                               rewrite_ids={qid for qid,mode in plan.items() if mode=='rewrite'},prepared=prepared,
                               evidence_cache=evidence_cache,review_floor=review_read_floor(initial))
    except SpendingStop as exc:
        error=str(exc)
        checked={'results':[]}
    except (ValueError,OSError) as exc:
        error=request_failure_reason('自动复读',exc)
        checked={'results':[]}
    finally:
        if previous is None:config.pop('rewrite_second_look',None)
        else:config['rewrite_second_look']=previous
    rows,resolved=merge_auto_review(initial['results'],checked['results'],questions,plan)
    if error:
        # An interrupted optional pass can be resumed later with the same
        # saved first-pass evidence. Do not tag it permanently as attempted.
        for r in rows:
            if r['id'] in plan and r.get('auto_review')=='incomplete' and not r.get('teacher_verdict'):
                r.pop('auto_review')
                if not config.get('_grading_mode'):continue
                r.update(verdict='needs_review',reviewed=False,is_blank=False,reason=error)
                r.pop('auto_approved',None)
                r.pop('score_ratio',None)
    summary=dict(resolved=resolved,attempted=len(plan),remaining=sum(bool(review_issue(r)) for r in rows))
    if error:summary['error']=error
    progress(f'自动复核完成：解决 {resolved} 题；剩余 {summary["remaining"]} 题交给老师')
    return dict(initial,results=rows,auto_review_summary=summary,
                auto_review_model=config.get('model'),auto_review_provider=config.get('provider'))


def grade_with_review(config,questions,templates,submission,paper,record,progress=lambda _:None,*,reviewer=None,scope='issues',only_ids=None,prepared=None,resume_initial=None):
    from core.choice_stats import record_choices
    from core.layout import enforce_run_review_holds
    from core.review_position import restore_reliable_positions
    run=_grade_run(config,questions,templates,submission,paper,record,progress,reviewer=reviewer,scope=scope,only_ids=only_ids,prepared=prepared,resume_initial=resume_initial)
    if run.get('grading_mode')=='precise':
        enforce_run_review_holds(run)
    restore_reliable_positions(run, questions, paper)
    return record_choices(questions,run)

def _grade_run(config,questions,templates,submission,paper,record,progress,*,reviewer,scope,only_ids,prepared,resume_initial):
    if config.get('_card_judge'):
        from core.card_judge import judge_pending
        first_pass=dict(config,_grading_mode='precise')
        first_pass.pop('_card_judge')
        first_pass.pop('_tie_breaker',None)
        run=grade_with_review(first_pass,questions,templates,submission,paper,record,progress,
                              reviewer=reviewer,scope=scope,only_ids=only_ids,prepared=prepared,resume_initial=resume_initial)
        return judge_pending(config,run,questions,paper,record,progress)

    """Two stages for a sheet: normal grading, then targeted rereading."""
    from core.pipeline import grade_template
    from core.scan_alignment import prepare_submission
    from core.layout import seed_layout
    from core.review_cleanup import normalize_question
    planned=seed_layout(deepcopy(questions))
    for q in planned:normalize_question(q)
    config.pop('rewrite_second_look',None)
    if prepared is None:prepared=prepare_submission(templates,submission,planned,progress)
    if only_ids is not None:
        sides={q['page'] for q in planned if q['id'] in only_ids}
        prepared={side:view for side,view in prepared.items() if side in sides}
    if resume_initial is not None:
        if reviewer:
            from core.spending import init_request_runtime
            init_request_runtime(config)
            config={**config,'_tf_reviewer':reviewer}
        result=recheck_completed(config,resume_initial,planned,templates,submission,paper,record,progress,
                                 prepared=prepared,reviewer=reviewer,scope=scope,evidence_cache={})
        return _check_math(config,result,planned,prepared,record,progress,paper)
    if config.get('_parallel_grade_groups') and len(prepared)>1:
        # Page workers never join the group/expert pools from within those
        # pools. A completed page can immediately start its expert requests.
        from concurrent.futures import ThreadPoolExecutor
        from threading import RLock
        from core.spending import init_request_runtime

        init_request_runtime(config)
        callback_lock=RLock()
        def emit(callback,value):
            with callback_lock:callback(value)

        def page_job(side):
            return _grade_prepared_sheet(dict(config),planned,templates,submission,paper,
                lambda rec:emit(record,rec),lambda msg:emit(progress,msg),{side:prepared[side]},
                reviewer,scope,only_ids)

        with ThreadPoolExecutor(max_workers=min(2,len(prepared))) as pool:
            return _combine_page_runs(list(pool.map(page_job,prepared)),planned)
    return _grade_prepared_sheet(config,planned,templates,submission,paper,record,progress,
                                 prepared,reviewer,scope,only_ids)


def _combine_page_runs(runs,questions):
    combined=dict(runs[0])
    order={q['id']:i for i,q in enumerate(questions)}
    for field in ('results','original_results'):
        combined[field]=sorted([r for run in runs for r in run[field]],key=lambda row:order[row['id']])
    for field in ('registrations','review_pages','glyph_review','revision_review'):
        if any(field in run for run in runs):
            combined[field]={k:v for run in runs for k,v in run.get(field,{}).items()}

    def totals(entries):
        aggregate={}
        for values in entries:
            for key,value in values.items():
                if isinstance(value,dict):
                    aggregate[key]=totals((aggregate.get(key,{}),value))
                elif isinstance(value,(int,float)):
                    aggregate[key]=aggregate.get(key,0)+value
                elif value and key not in aggregate:aggregate[key]=value
        return aggregate

    combined['auto_review_summary']=totals(run['auto_review_summary'] for run in runs)
    for field in ('dual_review','precision_review'):
        reports=[run[field] for run in runs if field in run]
        if reports:
            combined[field]={**reports[0],'items':{k:v for report in reports for k,v in report['items'].items()}}
            if field=='dual_review':
                combined[field]['review_usage']=totals(r.get('review_usage',{}) for r in reports)
                combined[field]['error']=next((r['error'] for r in reports if r.get('error')),None)
    if 'dual_first_usage' in combined:
        combined['dual_first_usage']=totals(run.get('dual_first_usage',{}) for run in runs)
    return combined


def _grade_prepared_sheet(config,planned,templates,submission,paper,record,progress,prepared,reviewer,scope,only_ids):
    result=_grade_prepared_core(config,planned,templates,submission,paper,record,progress,
                                prepared,reviewer,scope,only_ids)
    return _check_math(config,result,planned,prepared,record,progress,paper)


def _check_math(config,result,planned,prepared,record,progress,paper):
    if any(q.get('_grading_preset')=='数学 v1.2' for q in planned):
        from core.math_check import written_issue
        from core.math_reading import audit_results,preserve_conflicts,hold
        preserve_conflicts(result.get('original_results',()),result['results'])
        audit_results(config,result,planned,prepared,record,progress)
        by_id={q['id']:q for q in planned}
        images={}
        for row in result['results']:
            if note:=written_issue(by_id.get(row['id'],{}),row):
                hold(row,note)
            elif (row.get('math_read_verified') and row.get('verdict')=='incorrect'
                  and not review_issue(row) and config.get('_math_audit') is True
                  and config.get('_grading_mode')=='precise'):
                _refresh_math_circle(row,by_id.get(row['id'],{}),result,paper,images)
        if 'auto_review_summary' in result:
            result['auto_review_summary']['remaining']=sum(bool(review_issue(row)) for row in result['results'])
    return result


def _refresh_math_circle(row,q,run,paper,images):
    """初判落笔早于独立核读。仅用核实后的证据细化自动错圈，保持纸面坐标。"""
    from core.choices import choice_key
    from core.geometry import decode
    from core.marks import paper_mark_inputs
    from core.math_problem_marks import adjust_mark
    if (q.get('_grading_preset')!='数学 v1.2' or q.get('layout_source')!='math_problem'
            or q.get('omr_boxes') or choice_key(q) or valid_box(row.get('slot_box'))
            or not valid_box(row.get('mark_box')) or any(row.get(k) for k in
                ('teacher_verdict','teacher_transcription','teacher_position','manual_mark',
                 'revision_state','math_read_conflict','template_mark_fallback'))):
        return
    side=str(q['page'])
    page=run.get('review_pages',{}).get(side)
    if page is None:
        return
    if side not in images:
        images[side]=decode(page) if isinstance(page,dict) else page
    mark,ink=paper_mark_inputs(row,q,run)
    adjust_mark(row,mark,paper,images[side],paper_ink=ink)


def _grade_prepared_core(config,planned,templates,submission,paper,record,progress,prepared,reviewer,scope,only_ids):
    from core.pipeline import grade_template
    logs=[]
    def first_log(rec):
        if reviewer is None:record(rec);return
        item={**rec,'model_role':'grading'}
        record(item);logs.append(item)
    evidence_cache={}
    if reviewer:
        from core.spending import init_request_runtime
        init_request_runtime(config)
        config={**config,'_tf_reviewer':reviewer}
    selection={'only_ids':only_ids} if only_ids is not None else {}
    initial=grade_template(config,planned,templates,submission,paper,first_log,progress,prepared=prepared,
                           evidence_cache=evidence_cache,**selection)
    if config.get('_grading_mode'):initial['grading_mode']=config['_grading_mode']
    if reviewer is not None:
        from core.dual_review import collect_usage
        initial['dual_first_usage']=collect_usage(logs)['grading']
    # Failed first passes must wait for a teacher or an explicit retry.
    # Keep them out of every automatic reader, including expert passes.
    skipped={r['id']:r for r in initial['results'] if 'omr_levels' in r or r.get('model_request_failed')}
    if not skipped:
        return recheck_completed(config,initial,planned,templates,submission,paper,record,progress,prepared=prepared,
                                 reviewer=reviewer,scope=scope,evidence_cache=evidence_cache)
    original=initial['original_results']
    rest={**initial,**{k:[r for r in initial[k] if r['id'] not in skipped] for k in ('results','original_results')}}
    if rest['results']:
        rest=recheck_completed(config,rest,planned,templates,submission,paper,record,progress,prepared=prepared,
                               reviewer=reviewer,scope=scope,evidence_cache=evidence_cache)
    else:rest['auto_review_summary']=dict(attempted=0,resolved=0)
    byid={r['id']:r for r in rest['results']}
    byid.update(skipped)
    rest.update(results=[byid[r['id']] for r in original],original_results=original)
    rest['auto_review_summary']['remaining']=sum(review_issue(r) for r in rest['results'])
    return rest
