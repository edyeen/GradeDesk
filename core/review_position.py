"""优先复用可靠落点，只为已判分的手写题补答题框中心，不重判。"""
from core.layout import (answer_needs_review, center_mark_allowed, center_write_mark,
                         review_issue, row_incomplete_review_reason)
from core.marks import DECIDED, paper_mark_inputs, valid_box


FINAL_POSITION_NOTE = '两遍对保留答案的定位范围不一致，请确认最终作答的落点'


def hold_final_position(row):
    """两处补写位置有冲突。判分和落点分开保留，不能用其中一处自行作证。"""
    row.update(final_source_conflict=True, geometry_review=True, reviewed=False,
               mapping_note=FINAL_POSITION_NOTE, geometry_note=FINAL_POSITION_NOTE)
    row.pop('auto_approved', None)


def hold_disputed_readings(row, first, second, recovery=None):
    """用两次成功的同题补写定位作证，缺读、请求失败、单独的判分分歧均不算。"""
    if not second or not second.get('final_answer_bbox'):
        return False
    from core.auto_review import final_locations_disagree
    if first and first.get('model_request_failed'):
        first = recovery
    for read in (first, second):
        if (not read or read.get('model_request_failed')
                or any(k in read and k in row and read[k] != row[k] for k in ('id', 'page'))):
            return False
    if not final_locations_disagree(first, second):
        return False
    hold_final_position(row)
    return True


def confirm_final_position(row):
    """仅在教师明确选点、拖动或确认已有位置后解除两处补写的冲突。"""
    if row.pop('final_source_conflict', None):
        row.pop('template_mark_fallback', None)
        row.pop('corner_target', None)
        row.update(manual_mark=True, geometry_review=False, position_pending=False,
                   geometry_note='教师已确认批注位置', mapping_note='教师已确认批注位置')


def restore_final_position_conflict(run, row):
    """旧版单次复读只留专用提示，双模型另存了同题两次读数。手调优先。"""
    if (row.get('manual_mark') or row.get('teacher_position')) and valid_box(row.get('mark_box')):
        return False
    if not row.get('final_source_conflict'):
        entry = ((run.get('dual_review') or {}).get('items') or {}).get(row.get('id'))
        if entry:
            return entry.get('state') != 'missing' and hold_disputed_readings(
                row, entry.get('first'), entry.get('second'), entry.get('recovery'))
        if row.get('mapping_note') != FINAL_POSITION_NOTE or not valid_box(row.get('final_answer_bbox')):
            return False
    hold_final_position(row)
    return True


def _inside(center, box):
    x, y = center
    return valid_box(box) and box[0] <= x <= box[2] and box[1] <= y <= box[3]


def _center(box):
    return ((box[0] + box[2]) / 2, (box[1] + box[3]) / 2)


def _fits(box, area):
    # 与旧版的作答框核验一致，边缘给圈线和书写出头留少量余量。
    return (valid_box(box) and _inside(_center(box), area)
            and all(area[i] - .01 <= box[i] < box[i + 2] <= area[i + 2] + .01 for i in (0, 1)))


def reliable_position(run, row, question, *, interactive=False, paper=None, questions=()):
    """只认已有纸面落点。作答内容尚有疑问时，教师仍可单独判分。"""
    if not (row.get('geometry_review') or row.get('position_pending')):
        return False
    box = row.get('mark_box')
    if (not valid_box(box) or not question
            or question.get('id') != row.get('id') or not row.get('page') or question.get('page') != row['page']
            or run.get('coordinate_space') != 'template'
            or any(row[k] != question.get('region_version', 0)
                   for k in ('region_version', 'mark_region_version', 'verdict_region_version') if k in row)
            or any(row.get(k) for k in ('region_stale', 'answer_stale', 'source_location_conflict',
                                        'final_source_conflict', 'other_choice_box', 'crop_suspect', 'comparison_hold'))
            or any(question.get(k) for k in ('native_multi_review', 'native_binding_conflict',
                                             'auto_layout_note', 'needs_context', 'card_number_pending'))):
        return False
    registration = (run.get('registrations') or {}).get(str(row['page'])) or {}
    if (any(registration.get(k) is False for k in ('alignment_checked', 'ok', 'accepted'))
            or registration.get('mode') == 'ai_local' or registration.get('paper_frame_warning')
            or (registration.get('print_frame') and not isinstance(registration['print_frame'],dict))):
        return False
    if (box in ([.48, .48, .52, .52], [.45, .45, .55, .55])
            or row.get('revision_state') in ('ambiguous', 'cancelled')
            or (row.get('revision_state') in ('replaced', 'inserted') and not valid_box(row.get('final_answer_bbox')))
            or (row.get('auto_review') == 'unresolved' and row.get('revision_state'))):
        return False
    if question.get('omr_boxes'):
        # 涂卡勾在格外，需单独核验实涂格与确定的标记图形。
        return _verified_fill(run, row, question, registration, paper, questions)
    # 题框和差分墨迹可能来自模板，answer_bbox 与最终补写框已经是纸面坐标。
    try:
        q, ink = paper_mark_inputs(row, question, run)
    except (KeyError, ValueError, TypeError, ArithmeticError, IndexError):
        return False
    center = _center(box)
    area = q.get('write_box')
    if row.get('manual_mark') or row.get('teacher_position'):
        return _fits(box, area) or (row.get('is_blank') and _fits(box, q.get('number_bbox')))
    if any(row.get(k) for k in ('geometry_uncertain', 'ink_review_reason', 'candidate_source', 'candidate_bbox')):
        return False
    if row.get('is_blank'):
        if (row.get('ink_state') != 'no_ink' or valid_box(ink) or valid_box(row.get('final_answer_bbox'))
                or (row.get('transcription') or '').strip()):
            return False
        if not question.get('answer_slot') and valid_box(q.get('number_bbox')):
            area = q['number_bbox']
        evidence = [row.get('print_number_bbox') or row.get('slot_box')]
    else:
        if row.get('ink_state') not in (None, 'ink') or (row.get('ink_state') == 'ink' and not valid_box(ink)):
            return False
        evidence = [b for b in (ink, row.get('answer_bbox'), row.get('final_answer_bbox')) if b is not None]
        if valid_box(q.get('choice_slot_box')) and not _inside(center, q['choice_slot_box']):
            return False
        # 旧卷可能只存了可见的批注，未单独存笔迹。仅在教师看卷操作时，
        # 允许沿用完全位于已确认答题格内的原框；后台打开或批改不据此自动放行。
        if interactive and not evidence and not row.get('position_pending'):
            slot = q.get('choice_slot_box') or area
            return (bool(question.get('layout_confirmed') or question.get('layout_source') == 'manual')
                    and _fits(box, area) and _inside(box[:2], slot) and _inside(box[2:], slot))
    # 不能只看坐标合法性。跨格、整页大框或仅有模板候选，都不能替代作答证据。
    return (_fits(box, area) and bool(evidence)
            and all(_inside(center, b) and _fits(b, area) for b in evidence))


def can_keep_grade(run, row):
    """位置证据不能解除识别失败、判分分歧或改文后待重判。"""
    if (row.get('verdict') not in DECIDED or answer_needs_review(row)
            or row.get('incomplete_review_hold') or row_incomplete_review_reason(run, row)
            or row.get('model_request_failed') or row.get('rejected_read')):
        return False
    if row.get('teacher_verdict'):
        return True
    key = row['id']
    dual = ((run.get('dual_review') or {}).get('items') or {}).get(key)
    precision = ((run.get('precision_review') or {}).get('items') or {}).get(key) or {}
    if dual and dual.get('state') == 'missing':
        return False
    if dual is not None and dual.get('state') not in ('agreed', 'resolved') and precision.get('state') != 'resolved':
        return False
    return (not row.get('uncertain') and row.get('auto_review') not in ('conflict', 'unresolved')
            and (row.get('verdict') == 'incorrect' if row.get('is_blank')
                 else bool((row.get('transcription') or '').strip())))


def accept_position(row):
    row.update(position_pending=False, geometry_review=False, geometry_note='沿用本题已有批注位置')


def center_missing_position(run, row, question, paper, *, unlocated=False):
    """复判通过或教师已判分，且本面配准可靠时才用 write_box。只改批注字段。"""
    if (not question or question.get('id') != row.get('id') or not row.get('page')
            or question.get('page') != row['page'] or run.get('coordinate_space') != 'template'
            or run.get('comparison_only') or not center_mark_allowed(row, question)
            or not (row.get('teacher_verdict') or row.get('uncertain') is False)
            or not can_keep_grade(run, row)
            or any(row[k] != question.get('region_version', 0)
                   for k in ('region_version', 'mark_region_version', 'verdict_region_version') if k in row)):
        return False
    reg = (run.get('registrations') or {}).get(str(row['page'])) or {}
    if (not reg.get('alignment_checked') or not reg.get('accepted') or reg.get('ok') is False
            or reg.get('mode') == 'ai_local' or reg.get('paper_frame_warning')):
        return False
    if (not unlocated and valid_box(row.get('mark_box')) and not row.get('position_pending')
            and not row.get('geometry_review') and not row.get('template_mark_fallback')):
        return False
    # 分数比较符号已有圈内作答且上下没有留白，不能回到正中盖住符号。
    from core.fraction_symbols import is_comparison
    if is_comparison(question):
        return False
    area = question['write_box']
    if reg.get('print_frame'):
        from core.print_geometry import physical_box
        frame = reg['print_frame']
        if not isinstance(frame,dict) or (frame.get('paper_mm') and paper and frame['paper_mm'] != list(paper)):
            return False
        # 部分旧项目只在校版记录中保存了实物尺寸。不能用扫描图的像素比例推断纸型。
        if not paper and 'paper_mm' in frame:
            paper = frame['paper_mm']
            if (not isinstance(paper, (list, tuple)) or len(paper) != 2
                    or not all(isinstance(mm, (float, int)) and 70 <= mm <= 600 for mm in paper)):
                return False
        try:
            area = physical_box(area, frame)
        except (KeyError, ValueError, TypeError, ArithmeticError, IndexError):
            return False
    return center_write_mark(row, area, paper or [195,270])


def _verified_fill(run, row, q, reg, paper, questions):
    from core.omr_marks import mark_boxes
    cells = q.get('omr_boxes')
    letter = row.get('transcription')
    if (not paper or not q.get('confirmed') or not reg.get('alignment_checked') or not reg.get('accepted')
            or reg.get('print_frame') or row.get('read_model') != '本地 OMR' or row.get('ink_state') != 'ink'
            or row.get('uncertain') is not False
            or any(row.get(k) for k in ('teacher_position', 'teacher_transcription', 'manual_mark', 'is_blank',
                                        'geometry_uncertain', 'ink_review_reason', 'revision_state'))
            or not isinstance(letter, str) or len(letter) != 1 or letter not in 'ABCDEFGH'[:len(cells)]):
        return False
    cell = cells[ord(letter) - ord('A')]
    if not valid_box(cell) or any(row.get(k) != cell for k in ('ink_bbox', 'answer_bbox')):
        return False
    return mark_boxes(row, q, paper, run=run, questions=questions) == [row.get('mark_box')]


def restore_reliable_positions(run, questions, paper=None):
    """新判分和旧项目共用。自动处理只清理位置状态，不添加教师确认。"""
    by_id = {q['id']: q for q in questions if isinstance(q, dict) and q.get('id')}
    changed = False
    for row in run.get('results', ()):
        if not isinstance(row, dict):
            continue
        if restore_final_position_conflict(run, row):
            if not valid_box(row.get('mark_box')):
                row['position_pending'] = True
            changed = True
            continue
        q = by_id.get(row.get('id'))
        missing = not valid_box(row.get('mark_box'))
        if not (missing or row.get('position_pending') or row.get('geometry_review')
                or row.get('template_mark_fallback')):
            continue
        if (reliable_position(run, row, q, paper=paper, questions=questions)
                and (row.get('teacher_verdict') or row.get('uncertain') is False)
                and can_keep_grade(run, row)):
            accept_position(row)
            changed = True
        elif center_missing_position(run, row, q, paper):
            changed = True
        elif (row.get('template_mark_fallback') and not row.get('manual_mark') and not row.get('teacher_position')
                and not row.get('geometry_review') and not row.get('position_pending')):
            # 初判可能已给了中心落点，复判未完成、有争议或纸面不安全时不能借它放行。
            row['geometry_review'] = True
            changed = True
        elif (missing and q and not q.get('omr_boxes') and run.get('coordinate_space') == 'template'
                and not row.get('position_pending')):
            row['position_pending'] = True
            changed = True
    if changed and isinstance(run.get('auto_review_summary'), dict):
        run['auto_review_summary']['remaining'] = sum(review_issue(r) for r in run['results'])
