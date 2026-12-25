"""Canonical template coordinates and per-student handwriting marks."""
import copy
import re
from core.marks import CHECK_VERDICTS, DECIDED, mark_options, valid_box,padded,variant
from core.geometry import check_box
from core.answer_location import ink_row_center,print_candidate
from core.choices import choice_key

def seed_layout(questions):
    for q in questions:
        if not valid_box(q.get('write_box')) and valid_box(q.get('bbox')):q['write_box']=q['bbox'][:]
        if valid_box(q.get('write_box')):
            b=q['write_box'];q.setdefault('anchor',[(b[0]+b[2])/2,(b[1]+b[3])/2])
            if 'ink_row_y' in q:q['ink_row_y']=ink_row_center(q)
    return questions

def _shift_box(box, dx, dy):
    if not valid_box(box):
        return None
    out = [box[0] + dx, box[1] + dy, box[2] + dx, box[3] + dy]
    if not valid_box(out):
        return None
    return [round(float(x), 5) for x in out]


def _is_translation(old, new):
    """Only a pure move keeps the printed anchor's reading geometry valid."""
    return (abs((new[2] - new[0]) - (old[2] - old[0])) <= .003
            and abs((new[3] - new[1]) - (old[3] - old[1])) <= .003)


def translate_box_dependents(q, old_box, new_box):
    """Shift derived reading windows by the same delta as a moved answer box.

    read_region, choice_slot_box, slot_box and ink_row_y encode where the
    student's writing is expected relative to the printed answer box. Dropping
    them on a move narrows the read window and turns real answers into 未作答.
    """
    dx, dy = new_box[0] - old_box[0], new_box[1] - old_box[1]
    read = _shift_box(q.get('read_region'), dx, dy)
    if read:
        q['read_region'] = read
    else:
        q.pop('read_region', None)
    for field in ('choice_slot_box', 'slot_box'):
        shifted = _shift_box(q.get(field), dx, dy)
        if shifted:
            q[field] = shifted
        else:
            q.pop(field, None)
    value = q.get('ink_row_y')
    if type(value) in (int, float):
        moved = value + dy
        if 0 <= moved <= 1:
            q['ink_row_y'] = round(float(moved), 5)
        else:
            q.pop('ink_row_y', None)
    q['anchor'] = [(new_box[0] + new_box[2]) / 2, (new_box[1] + new_box[3]) / 2]


def apply_manual_box(q, key, box, *, keep_read_region=False):
    """Apply a manually adjusted question box and clear stale auto-detected sub-regions."""
    old = q.get(key) if valid_box(q.get(key)) else None
    if box is None:
        q.pop(key, None)
    else:
        q[key] = [round(float(x), 5) for x in box]
    moved = False
    if key == 'write_box' and old and valid_box(q.get('write_box')) and _is_translation(old, q['write_box']):
        translate_box_dependents(q, old, q['write_box'])
        moved = True
    if not moved:
        if not keep_read_region and key != 'number_bbox':
            q.pop('read_region', None)
        if key == 'write_box':
            q.pop('choice_slot_box', None)
            q.pop('ink_row_y', None)
            q.pop('slot_box', None)
    q['layout_source'] = 'manual'
    q['layout_confirmed'] = True
    q.pop('auto_layout_note', None)
    if key == 'write_box':
        if valid_box(q.get('write_box')):
            b = q['write_box']
            q['anchor'] = [(b[0] + b[2]) / 2, (b[1] + b[3]) / 2]
        else:
            q.pop('anchor', None)
    return q

def relative_box(b,source,target):
    if not all(valid_box(x) for x in (b,source,target)):return None
    if not(source[0]-.015<=b[0]<b[2]<=source[2]+.015 and source[1]-.015<=b[1]<b[3]<=source[3]+.015):return None
    out=[target[0]+(b[0]-source[0])/(source[2]-source[0])*(target[2]-target[0]),target[1]+(b[1]-source[1])/(source[3]-source[1])*(target[3]-target[1]),target[0]+(b[2]-source[0])/(source[2]-source[0])*(target[2]-target[0]),target[1]+(b[3]-source[1])/(source[3]-source[1])*(target[3]-target[1])]
    return out if valid_box(out) else None

def choice_mark_box(center,paper,ink=None):
    # A single glyph is never circled at the size of the recognition window.
    w,h=paper
    iw,ih=((ink[2]-ink[0])*w,(ink[3]-ink[1])*h) if valid_box(ink) else (4,4)
    x,y=(max(.005,min(.995,z)) for z in center)
    dx=min(max(4,min(9,iw+1.6))/(2*w),x,1-x)
    dy=min(max(4,min(9,ih+1.5))/(2*h),y,1-y)
    return [x-dx,y-dy,x+dx,y+dy]

_CHOICE_REASON_RE = re.compile(r'学生选\s*([A-Za-z])\s*[，,]\s*参考选项\s*([A-Za-z])')


def verdict_contradicts_reading(r):
    """Detect contradictions between saved transcription, verdict, and choice reason."""
    if r.get('transcription_needs_verdict'):
        return True
    if r.get('teacher_verdict'):
        return False
    raw = (r.get('transcription') or '').strip()
    if r.get('is_blank') and raw and r.get('teacher_transcription'):
        return True
    m = _CHOICE_REASON_RE.search(str(r.get('reason') or ''))
    if m:
        from core.choices import single_letter
        stated_pick, stated_key = m[1].upper(), m[2].upper()
        actual_pick = single_letter(raw)
        if actual_pick and actual_pick != stated_pick:
            return True
        expected_verdict = 'correct' if stated_pick == stated_key else 'incorrect'
        if r.get('verdict') in DECIDED and r.get('verdict') != expected_verdict:
            return True
    return False


def answer_needs_review(r):
    if r.get('verdict')=='needs_review':return True
    if verdict_contradicts_reading(r):return True
    if r.get('teacher_verdict') and r.get('reviewed'):return False
    if r.get('revision_state')=='ambiguous' and not valid_box(r.get('final_answer_bbox')):
        return True
    if r.get('revision_state')=='replaced' and not valid_box(r.get('final_answer_bbox')):
        # Only hold a replaced rewrite when the answer itself is not clearly decided.
        if r.get('verdict') not in DECIDED or r.get('uncertain') or not (r.get('transcription') or '').strip():
            return True
    return bool(r.get('is_blank') and (r.get('ink_state')=='ink' or
                                      valid_box(r.get('ink_bbox')) or valid_box(r.get('final_answer_bbox'))))


def can_use_safe_mark(r,q):
    """An established answer can use a template mark despite local position noise."""
    from core.answer_location import reliable_question
    if q.get('auto_layout_note') and not reliable_question(q):
        return False
    return (r.get('verdict') in DECIDED and r.get('uncertain') is False
            and valid_box(q.get('write_box')) and not answer_needs_review(r)
            and not any(r.get(k) for k in ('manual_mark','teacher_verdict','reviewed','crop_suspect',
                                           'source_location_conflict','model_request_failed','other_choice_box'))
            and not any(q.get(k) for k in ('native_multi_review','native_binding_conflict')))


def answer_mark_area(q, r=None):
    """The printed answer area, never the question number, for default symbol placement."""
    for box in ((r or {}).get('slot_box'), (r or {}).get('answer_slot_box'),
                (q or {}).get('slot_box'), (q or {}).get('choice_slot_box'),
                (q or {}).get('write_box'), (q or {}).get('bbox')):
        if valid_box(box):
            return box
    return None


def default_mark_box(q, verdict, paper, options=None, r=None):
    """Fixed-size base tick/cross at the bottom-right of the answer box.

    ``options`` is accepted for call-site compatibility but does not scale the
    saved box: check_pct/wrong_pct are display-only settings applied once by
    ``core.marks.styled_box``. Scaling here would apply them twice.
    """
    area = answer_mark_area(q, r)
    if not area or verdict not in DECIDED:
        return None
    pw, ph = (paper if (paper and len(paper) == 2 and paper[0] > 10 and paper[1] > 10)
              else (195.0, 270.0))
    x, y, u, v = area
    w_mm, h_mm = (6.0, 4.32) if verdict in CHECK_VERDICTS else (5.2, 4.2)
    w = min(.994, w_mm / pw, max(.004, u - x))
    h = min(.994, h_mm / ph, max(.003, v - y))
    bx = max(.003, min(.997 - w, u - w))
    by = max(.003, min(.997 - h, v - h))
    box = [round(z, 5) for z in (bx, by, bx + w, by + h)]
    return box if valid_box(box) else None


def can_use_default_mark(r, q):
    """Auto-place a verdict symbol only when no teacher position or review hold exists."""
    from core.answer_location import reliable_question
    if q.get('auto_layout_note') and not reliable_question(q):
        return False
    if r.get('verdict') not in DECIDED or r.get('uncertain') is not False:
        return False
    if not answer_mark_area(q, r) or answer_needs_review(r):
        return False
    if any(r.get(k) for k in ('manual_mark', 'teacher_position', 'crop_suspect',
                              'source_location_conflict', 'model_request_failed',
                              'other_choice_box', 'region_stale', 'incomplete_review_hold')):
        return False
    if r.get('revision_state') in ('replaced', 'ambiguous', 'in_place'):
        return False
    if any(q.get(k) for k in ('native_multi_review', 'native_binding_conflict')):
        return False
    return True


def place_default_mark(r, q, paper, options=None):
    if not can_use_default_mark(r, q):
        return False
    box = default_mark_box(q, r['verdict'], paper, options, r)
    if not valid_box(box):
        return False
    if r['verdict'] in CHECK_VERDICTS and paper and paper[0] > 10:
        r['check_mm'] = round((box[2] - box[0]) * paper[0] / .94, 2)
    note = '判分已确定，批注自动放在答题框右下角；可在套打预览微调'
    r.update(mark_box=box, position_pending=False, geometry_review=False,
             template_mark_fallback=True, geometry_note=note, mapping_note=note)
    return True


def place_safe_mark(r,q,paper):
    if not can_use_safe_mark(r,q):return False
    # If the answer is already clearly decided (not blank with conflicting ink),
    # place cleanly inside the question's slot without requiring manual position review.
    if r.get('is_blank') and (r.get('ink_state')=='ink' or valid_box(r.get('ink_bbox'))):
        return False

    core=q['write_box']
    slot=q.get('choice_slot_box')
    if not valid_box(slot):slot=core
    # On a wide answer line, leave room beside the handwriting for the mark.
    x,y,u,v=slot
    cx=(x+u)/2 if choice_key(q) or (u-x)*paper[0]<30 else x+.78*(u-x)
    cy=(y+v)/2
    if r['verdict'] in CHECK_VERDICTS:
        size=.94*min(6,(u-x)*paper[0],(v-y)*paper[1]/.72,2*(u-cx)*paper[0])
        box=check_box((cx,cy),paper,size)
        r['check_mm']=size
    else:
        box=choice_mark_box((cx,cy),paper)
    box=[max(x,box[0]),max(y,box[1]),min(u,box[2]),min(v,box[3])]
    if not valid_box(box):return False
    note='判分已确定，批注采用本题答题框内的默认位置，可在套打预览微调'
    r.update(mark_box=box,position_pending=False,geometry_review=False,template_mark_fallback=True,
             geometry_note=note,mapping_note=note)
    return True


def place_mark(r,q,paper):
    """Input answer_bbox is always canonical; never add scanner translation to print."""
    final=r.get('final_answer_bbox')
    b=final if valid_box(final) else r.get('ink_bbox') if 'ink_bbox' in r else r.get('answer_bbox')
    was_reviewed=r.get('reviewed',False)
    r['coordinate_space']='template';r['reviewed']=False
    r.pop('template_mark_fallback',None)
    r.setdefault('check_style',variant(r['id']))
    if r.get('revision_state') in ('replaced','ambiguous') and not valid_box(final):
        # If the answer is clearly decided (not ambiguous) and has no conflicting evidence,
        # place a safe mark inside the question box instead of forcing pointless position confirmation.
        if (r.get('revision_state')=='replaced' and r.get('verdict') in DECIDED
                and r.get('uncertain') is False and (r.get('transcription') or '').strip()
                and place_safe_mark(r,q,paper)):
            return r
        r.update(mark_box=None,position_pending=True,geometry_review=True,
                 geometry_note='请选择这题，再点击改写后保留的答案')
        return r
    slot=r.get('slot_box')
    short=choice_key(q)
    choice_slot=q.get('choice_slot_box')
    if short:
        r['single_choice']=True
        if valid_box(b) and ((b[2]-b[0])*paper[0]>14 or (b[3]-b[1])*paper[1]>15):
            # A broad fragment cannot justify a glyph center. Put the orange
            # candidate in its printed answer location instead of the margin.
            b=None;r['geometry_review']=True
            safe=print_candidate({'write_box':choice_slot}) if valid_box(choice_slot) else print_candidate(q)
            if safe:r['candidate_bbox']=safe;r['candidate_source']='printed_anchor'

    candidate=r.get('candidate_bbox')
    if not valid_box(b) and not valid_box(candidate) and (r.get('verdict') in DECIDED or r.get('spelling_checked')):
        candidate=print_candidate({**q,'slot_box':slot if valid_box(slot) else choice_slot})
        if candidate:r['candidate_source']='printed_anchor'
    printed_number=next((box for box in (r.get('print_number_bbox'),q.get('number_bbox'),
                         r.get('template_number_bbox')) if valid_box(box)),None)
    if r.get('is_blank') and not valid_box(printed_number) and valid_box(q.get('write_box')):
        printed_number=q['write_box']
    if r.get('answer_slot') and r.get('is_blank') and valid_box(slot):
        r['position_pending']=not valid_box(slot)
        if valid_box(slot):
            x,y=(slot[0]+slot[2])/2,(slot[1]+slot[3])/2
            dx,dy=min(.017,(slot[2]-slot[0])*.4),min(.009,(slot[3]-slot[1])*.4)
            r['mark_box']=[x-dx,y-dy,x+dx,y+dy]
        r['geometry_note']='此格未作答，只圈本格'
    elif r.get('is_blank') and (valid_box(printed_number) or answer_mark_area(q, r)) and not r.get('answer_slot'):
        corner=(default_mark_box(q,r['verdict'],paper,r=r)
                if r.get('ink_state')=='no_ink' and not answer_needs_review(r) else None)
        if valid_box(corner):
            r['mark_box']=corner
            r['position_pending']=False
            r['geometry_note']='空白作答位，批注默认在答题框右下角'
        else:
            b=printed_number
            r['geometry_note']='空白作答位' if 'ink_state' in r else 'AI题号位置（未答）'
            r['position_pending']=not valid_box(b)
            if valid_box(b):
                if 'ink_state' in r:
                    x,y=(b[0]+b[2])/2,(b[1]+b[3])/2
                    dx,dy=min(.015,(b[2]-b[0])*.52),min(.008,(b[3]-b[1])*.52)
                    r['mark_box']=[max(0,x-dx),max(0,y-dy),min(1,x+dx),min(1,y+dy)]
                elif short:
                    r['mark_box']=choice_mark_box([(b[0]+b[2])/2,(b[1]+b[3])/2],paper,b)
                else:r['mark_box']=padded(b,.004,.003)
    else:
        if not valid_box(b) and valid_box(candidate):
            b=candidate;r['geometry_review']=True
        r['position_pending']=not valid_box(b)
        r['geometry_note']=('改写后保留的答案' if valid_box(final) else
                            '本地差分墨迹 → 实物纸面' if valid_box(r.get('ink_bbox')) else '该学生书写位置 → 模板打印坐标')
        if valid_box(b):
            if r.get('candidate_source') and not valid_box(r.get('ink_bbox')):
                r['geometry_note']='位置候选，确认后才可打印'
            if r['verdict'] in CHECK_VERDICTS:
                # Size follows handwriting height, with a bounded fixed physical aspect.
                size=max(4,min(7 if short else 10,(b[3]-b[1])*paper[1]/.72));r['check_mm']=size
                x,y=(b[0]+b[2])/2,(b[1]+b[3])/2
                if valid_box(slot) and not valid_box(r.get('ink_bbox')):
                    w,h=paper
                    size=min(size,(slot[2]-slot[0])*w,(slot[3]-slot[1])*h/.72)*.96
                    dx,dy=size/w/2,size*.72/h/2
                    x=min(max(x,slot[0]+dx),slot[2]-dx)
                    y=min(max(y,slot[1]+dy),slot[3]-dy)
                    r['check_mm']=size
                if valid_box(r.get('ink_bbox')):
                    w,h=paper
                    size=min(size,2*w*min(x,1-x),2*h*min(y,1-y)/.72)*.99
                    r['check_mm']=size
                r['mark_box']=check_box([x,y],paper,size)
            elif short:
                r['mark_box']=choice_mark_box([(b[0]+b[2])/2,(b[1]+b[3])/2],paper,b)
            else:r['mark_box']=padded(b,.004,.003)
    if valid_box(slot) and not r.get('position_pending') and not valid_box(r.get('ink_bbox')):
        box=r['mark_box']
        r['mark_box']=[max(box[0],slot[0]),max(box[1],slot[1]),min(box[2],slot[2]),min(box[3],slot[3])]
    if r.get('position_pending') or not valid_box(r.get('mark_box')):
        r.update(mark_box=None,position_pending=True,geometry_review=True,
                 geometry_note=('缺少笔迹坐标，确认判分后将在答题框右下角自动放置批注，也可手动点选'
                                if answer_mark_area(q, r) else '此题没有可用的印刷锚点，请在卷面点作答位置'))
    if (not r.get('is_blank') and not valid_box(r.get('ink_bbox')) and not valid_box(r.get('answer_bbox'))
            and not r.get('manual_mark') and not r.get('teacher_position')
            and place_default_mark(r,q,paper)):
        return r
    if not was_reviewed and (r.get('geometry_review') or r.get('position_pending')) and not valid_box(final):
        place_safe_mark(r,q,paper)
    return r


def ink_location_needs_review(r,q):
    """Accept only minor overlap backed by an in-core box and legible text."""
    state=r.get('ink_state'); ink=r.get('ink_bbox'); core=q.get('write_box')
    if state=='uncertain' and r.get('ink_review_reason')=='minor_overlap':
        if (valid_box(ink) and valid_box(core) and not r.get('uncertain') and
            not r.get('is_blank') and (r.get('transcription') or '').strip() and
            (r.get('ink_core_fraction') or 0)>=.5):
            x,y=(ink[0]+ink[2])/2,(ink[1]+ink[3])/2
            if core[0]<=x<=core[2] and core[1]<=y<=core[3]:return False
    return state not in ('ink','no_ink') or (state=='no_ink' and not r.get('is_blank'))

def review_issue(r):
    return bool(
        r.get('region_stale')
        or r.get('incomplete_review_hold')
        or answer_needs_review(r)
        or r.get('position_pending')
        or r.get('geometry_review')
    )


def row_incomplete_review_reason(run, r):
    """Return a non-empty blocking reason if independent review/arbitration is incomplete or non-independent."""
    if not isinstance(run, dict) or not isinstance(r, dict):
        return None
    if r.get('teacher_verdict'):
        return None
    if r.get('model_request_failed'):
        return '模型请求未完成，请继续批改或由教师人工核对'
    qid = r.get('id')
    if not qid:
        return None
    dual_items = (run.get('dual_review') or {}).get('items') or {}
    d_item = dual_items.get(qid) or {}
    p_item = (((run.get('precision_review') or {}).get('items')) or {}).get(qid) or {}
    d_state = d_item.get('state')
    p_state = p_item.get('state')
    is_precise = run.get('grading_mode') == 'precise'

    if is_precise and qid in dual_items and (
            d_state not in ('agreed','resolved','conflict','uncertain') or
            not d_item.get('first') or not d_item.get('second')
            or d_item['second'].get('model_request_failed')
            or (d_item['first'].get('model_request_failed') and (
                not d_item.get('recovery') or d_item['recovery'].get('model_request_failed')))):
        return '精确批改独立复判未完成，请继续批改或由教师人工核对'
    if p_state == 'missing' or (p_state == 'resolved' and (
            not p_item.get('third') or p_item['third'].get('model_request_failed'))):
        return '精确批改三审仲裁未完成，请继续批改或由教师人工核对'
    if p_state in ('conflict', 'uncertain'):
        return '三审仲裁仍存分歧或疑点，请教师人工核对'
    if (d_state == 'conflict' or (is_precise and d_state == 'uncertain')) and p_state != 'resolved':
        return '双模型判分存在分歧且未完成独立仲裁，请教师人工核对'
    if p_state == 'resolved' or (d_state in ('conflict', 'uncertain') and p_item.get('third')):
        # Even if marked resolved (in live or historical runs for conflict/uncertain),
        # ensure 3rd arbiter is not the same underlying canonical model via another gateway or date alias.
        from core.model_registry import canonical_model_key

        first_m = canonical_model_key(
            (d_item.get('first') or {}).get('fallback_model')
            or (d_item.get('first') or {}).get('read_model')
            or ((run.get('grading_connection') or {}).get('model'))
            or run.get('model')
            or ''
        )
        second_m = canonical_model_key(
            (d_item.get('second') or {}).get('fallback_model')
            or (d_item.get('second') or {}).get('read_model')
            or (((run.get('dual_review') or {}).get('reviewer') or {}).get('model'))
            or run.get('auto_review_model')
            or ''
        )
        third_m = canonical_model_key(
            (p_item.get('third') or {}).get('fallback_model')
            or (p_item.get('third') or {}).get('read_model')
            or (((run.get('precision_review') or {}).get('model') or {}).get('model'))
            or ''
        )
        if is_precise and d_state in ('conflict','uncertain') and not all((first_m,second_m,third_m)):
            return '缺少独立仲裁的模型记录，请教师人工终审'
        if third_m and third_m in {m for m in (first_m, second_m) if m}:
            return '仲裁模型与初读或复核属于同一底层模型，分歧或疑点题需教师人工终审'
    return None


def enforce_run_review_holds(run):
    """Ensure incomplete precise reviews and unresolved conflicts stay in needs_review across partial saves & reloads."""
    if not isinstance(run, dict):
        return run
    for r in run.get('results', ()):
        reason = row_incomplete_review_reason(run, r)
        if reason:
            r['verdict'] = 'needs_review'
            r['reviewed'] = False
            r['incomplete_review_hold'] = True
            r.pop('auto_approved', None)
            r.pop('local_choice_confirmed', None)
            cur_reason = str(r.get('reason') or '')
            if not cur_reason or '一致' in cur_reason or '正确' in cur_reason or '本地复读' in cur_reason:
                r['reason'] = reason
        else:
            r.pop('incomplete_review_hold', None)
    if isinstance(run.get('auto_review_summary'), dict):
        run['auto_review_summary']['remaining'] = sum(bool(review_issue(r)) for r in run.get('results', ()))
    return run


def output_issue(r):
    if r.get('answer_stale'):return '参考答案已改，请到第2步重批此题'
    if r.get('region_stale'):return '题框已调整，待重批'
    if r.get('incomplete_review_hold'):return '独立复判未完成或存在分歧'
    if (r.get('position_pending') or r.get('geometry_review') or
            ('mark_box' in r and not valid_box(r['mark_box']))):return '位置待确认'
    if answer_needs_review(r) or r.get('verdict') not in DECIDED:return '答案待判断'
    return None

def calibration_valid(project,bid,side):
    saved=project.get('calibrations',{}).get(bid,{}).get(str(side))
    from core.batching import offset_for
    return bool(saved and saved.get('revision')==project['revision'] and saved.get('paper')==project.get('settings',{}).get('paper',[195,270]) and saved.get('offset')==offset_for(project,bid,side))

def approve_clear(project,bid,require_calibration=True):
    from core.batching import latest_runs
    count=0
    for run in latest_runs(project,bid).values():
        if run.get('coordinate_space')!='template':continue
        for r in run['results']:
            if (not require_calibration or calibration_valid(project,bid,r['page'])) and not review_issue(r) and not r.get('reviewed') and ('mark_box' not in r or valid_box(r['mark_box'])):
                r['reviewed']=True;r['auto_approved']=True;count+=1
    return count

def ensure_template_layout(config,questions,pages,record,progress):
    """Fill missing template geometry once, without replacing teacher-approved answers."""
    from core.auto_layout import auto_layout
    seed_layout(questions)
    out,report=auto_layout(questions,pages,progress)
    questions[:]=out
    if any(q.get('native_binding_conflict') and q.get('layout_source')!='manual' for q in out):
        raise ValueError('有题框与印刷题号或题组不符。请先在第 2 步校对题框。')
    progress('本地模板定位完成：'+str(sum(r['local'] for r in report))+'/'+str(len(questions))+'题；其余区域保留候选并提示检查')
    return questions
