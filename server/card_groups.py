"""Student-card re-detection and partial answer matching. Local geometry stays on device."""
from collections import Counter
from copy import deepcopy

from core.card_layout import default_card_rubric, require_card_numbers
from core.card_paper import _count, _key, _kind
from server.question_batch import layout_token


def pending(q):
    return q.get('card_number_pending') or q.get('card_number_source') == 'pending'


def answer_targets(questions, mode):
    """Filter only after checking for collisions against the *whole* sheet."""
    if not any(map(pending, questions)):
        return questions
    if mode == 'demo':
        require_card_numbers(questions)
    ids = Counter(q.get('id') for q in questions)
    keys = [_key(q) for q in questions]
    counts = Counter(keys)
    targets = [q for q,key in zip(questions,keys)
               if key and key[0] and counts[key]==1 and q.get('id') and ids[q['id']]==1
               and not pending(q) and q.get('card_number_source') in ('printed','teacher')]
    if not any(not (q.get('answer') or q.get('confirmed') or q.get('accepted_answers')
                    or q.get('context_status_error')) for q in targets):
        raise ValueError('暂无可安全匹配的空题。请先重新定位，或到第 2 步核对题号。')
    return targets


def restore_order(result, targets, questions):
    """Partial results must never remove unresolved questions or reorder the card."""
    if len(targets) == len(questions):
        return result
    updated = {q['id']:q for q in result['questions']}
    if len(updated) != len(result['questions']) or set(updated) != {q['id'] for q in targets}:
        raise ValueError('匹配结果题号有变，未写入答案。')
    rows = []
    for q in questions:
        candidate = updated.get(q['id'])
        if candidate is None or q.get('confirmed') or q.get('answer'):
            rows.append(deepcopy(q))
            continue
        if _key(candidate) != _key(q):
            raise ValueError('匹配结果题号有变，未写入答案。')
        rows.append(candidate)
    return dict(result, questions=rows, notes=result.get('notes','')+f'另有 {len(questions)-len(targets)} 题未匹配。')


def generated_ids(project):
    """Only retry unedited candidates. Older builds stored a full draft after each solve."""
    drafts = project.get('drafts') or []
    if not drafts or not isinstance(drafts[-1], dict):
        return set()
    draft = drafts[-1]
    data = draft.get('data') or {}
    if not isinstance(data, dict):
        return set()
    known = draft.get('generated_ids')
    if known is None:
        # A draft is a snapshot of all answers, including any earlier teacher key.
        # For old projects, require the first appearance to be in an independent solve.
        initial = {}
        for record in drafts:
            saved = record.get('data') if isinstance(record, dict) else None
            if not isinstance(saved, dict):
                continue
            solved = str(saved.get('notes', '')).startswith('按原试题生成')
            for row in saved.get('questions') or ():
                if isinstance(row,dict) and row.get('answer') and row.get('id'):
                    initial.setdefault(row['id'], solved)
        known = {key for key, solved in initial.items() if solved}
    previous = {q['id']: q for q in data.get('questions') or () if isinstance(q, dict) and q.get('id')}
    result = set()
    for q in project.get('questions', []):
        key = q.get('id')
        old = previous.get(key)
        if (not q.get('answer') or not old or key not in known
                or any(q.get(k) for k in ('confirmed','accepted_answers','card_layout_edited',
                                          'teacher_override_note','context_status_error'))
                or any(q.get(k) != old.get(k) for k in ('page','group','label','type','answer','rubric'))
                or q.get('rubric') != default_card_rubric(q, q['answer'])):
            continue
        result.add(key)
    return result


def retry_options(project):
    if project.get('runs') or not project.get('card_mode'):
        return {}
    auto = generated_ids(project)
    try:
        _auto_only(project, auto)
    except ValueError:
        allowed = False
    else:
        allowed = True
    return {'can_redetect_card': allowed, 'can_repair_card': not allowed and _can_repair(project),
            'retry_answers': len(auto)}


def _can_repair(project):
    from core.card_gaps import gaps
    return bool(project.get('card_mode') and not project.get('runs') and not project.get('teacher_layout_approval')
                and len(project.get('blank',[])) in (1,2)
                and all(p.get('student_card_template') for p in project['blank'])
                and any(gaps(project.get('questions',[]))))


def _auto_only(project, auto):
    if (not project.get('card_mode') or len(project.get('blank',[])) not in (1,2)
            or not all(p.get('student_card_template') for p in project['blank'])):
        raise ValueError('仅支持从已导入的学生整叠卡重新定位。')
    if project.get('runs') or project.get('teacher_layout_approval'):
        raise ValueError('已确认题框或开始批改，原题框已保留。')
    for q in project.get('questions',[]):
        if (((q.get('answer') or q.get('rubric')) and q.get('id') not in auto)
                or q.get('accepted_answers') or q.get('confirmed') or q.get('teacher_override_note')
                or q.get('layout_confirmed') or q.get('layout_source') != 'card_print'
                or q.get('card_number_source')=='teacher' or q.get('card_layout_edited')):
            raise ValueError('题目已手动编辑或确认，原题框已保留。可单独重新解题。')


def original_pages(project):
    _auto_only(project, generated_ids(project))
    faces = len(project['blank'])
    pages = []
    for sub in project.get('submissions', []):
        if sub.get('excluded'):
            continue
        mapping = sub.get('mapping', [])
        if len(sub.get('pages', [])) != faces or sorted(mapping) != list(range(1, faces+1)):
            raise ValueError('原卡页序不完整，请检查配对。')
        pages.extend(sub['pages'][mapping.index(i)] for i in range(1, faces+1))
    if not pages:
        raise ValueError('未找到原卡，请重新导入。')
    return pages


def _only_extra_borders(previous, rows):
    """允许旧版误框的上边线消失，其他题的页码、分组、题号、题型和选项数必须保留。"""
    from core.marks import valid_box
    from core.student_card_fill import bubble_owns_number

    def identity(q):
        return q.get('page'), _key(q), q.get('type'), _count(q)

    def printed_pending(q):
        return (pending(q) and q.get('card_number_source') == 'printed' and _key(q)
                and q.get('layout_source') == 'card_print' and not q.get('answer')
                and valid_box(q.get('write_box')) and valid_box(q.get('number_bbox')))

    bubbles = [q for q in previous if q.get('omr_boxes') and printed_pending(q)]
    remaining = Counter(map(identity, previous))
    for q in previous:
        if q.get('type') != '填空题' or not printed_pending(q):
            continue
        number = q['number_bbox']
        if (q['write_box'][3] <= number[1] and any(
                q.get('page') == b.get('page') and _key(q) == _key(b)
                and bubble_owns_number(number, [b]) for b in bubbles)):
            remaining[identity(q)] -= 1
    return +remaining == Counter(map(identity, rows))


def rebuild(pages, faces, previous, progress=lambda _: None):
    """Never copy an answer by list position or by the detector's transient id."""
    from core.student_card_layout import build_student_card_layout
    templates, rows = build_student_card_layout(pages, faces == 2, progress)
    if len(templates) != faces or not rows or not all(t.get('student_card_template') for t in templates):
        raise ValueError('未检测到可靠题框，原定位已保留。')
    if ((len(rows) < len(previous) and not _only_extra_borders(previous, rows))
            or sum(not pending(q) for q in rows) < sum(not pending(q) for q in previous)):
        raise ValueError(f'重新定位得到 {len(rows)} 题，可用题框变少。已保留原定位和答案。')
    old_counts, new_counts = Counter(map(_key, previous)), Counter(map(_key, rows))
    old = {_key(q):q for q in previous if q.get('answer') and not pending(q)}
    copied = set()
    for q in rows:
        key = _key(q)
        source = old.get(key)
        if (not source or not key or pending(q) or old_counts[key] != 1 or new_counts[key] != 1
                or source.get('page') != q.get('page') or _kind(source) != _kind(q) or _count(source) != _count(q)
                or not key[0] and any(g and g[1] == key[1] and g != key for g in (*old_counts, *new_counts))):
            continue
        q.update(answer=source['answer'], rubric=source['rubric'], needs_context=False, context_note='')
        copied.add(q['id'])
    if len(copied) < sum(bool(q.get('answer')) for q in previous):
        raise ValueError('新题框与原有答案的题号或题型不一致，已保留原结果。可单独重新解题。')
    return templates, rows, copied


def prepare_retry(rows, auto, mode):
    """Stage a retry. Keep a previous answer when a partial response omits that same question."""
    staged = deepcopy(rows)
    for q in staged:
        if q.get('id') in auto and not pending(q):
            q.update(answer='', rubric='', needs_context=True)
    return staged, answer_targets(staged, mode)


def finish_retry(result, previous, staged, auto):
    original = {q['id']:q for q in previous}
    if (len(original) != len(previous) or len(result['questions']) != len(previous)
            or [q['id'] for q in result['questions']] != [q['id'] for q in previous]):
        raise ValueError('答案与题单不一致，已保留原结果。')
    count = 0
    for i, (q, req) in enumerate(zip(result['questions'], staged)):
        before = original[q['id']]
        if _key(q) != _key(before):
            raise ValueError('题号变化，已保留原结果。')
        if req.get('answer') or req.get('confirmed') or (not q.get('answer') and before.get('answer')):
            result['questions'][i] = deepcopy(before)
        elif q.get('answer'):
            auto.add(q['id'])
            count += 1
    if not count:
        raise ValueError('没有可用的新答案，已保留原定位和答案。')
    return count


def redetect(session, token):
    """Explicit user action only, never run on load or as a side effect of solving."""
    with session.project_operation(allocate_id=False) as (project,gen,pid,op):
        def validate():
            session._ensure_no_active_project_task('重新定位',exclude=op)
            if not session.same_project_target(project,gen,pid) or token != layout_token(session):
                raise ValueError('题单已变化，请刷新后重试。')
        with session._lock:
            validate()
            faces = len(project['blank'])
            repair_only = retry_options(project).get('can_repair_card',False)
            original = deepcopy(project['blank'] if repair_only else original_pages(project))
            previous = deepcopy(project.get('questions', []))
        if repair_only:
            from core.card_gaps import repair
            templates, rows = repair(original,previous)
            copied = set()
        else:
            templates, rows, copied = rebuild(original, faces, previous)
        with session._lock:
            validate()
            if repair_only:
                if not _can_repair(project) or project['blank'] != original:
                    raise ValueError('底图已变化，请刷新后重试。')
            elif original_pages(project) != original:
                raise ValueError('原卡或页序已变化，请刷新后重试。')
            old = project.copy()
            dirty = session.dirty
            try:
                note = f'本机补齐 {len(rows)-len(previous)} 题，原有答案已保留。' if repair_only else f'重新定位 {len(rows)} 题。'
                project.update(blank=templates, questions=rows, revision=project['revision']+1, notes=note)
                if copied:
                    draft = dict(project['drafts'][-1], generated_ids=sorted(copied),
                                 data=dict(questions=deepcopy(rows), notes=project['notes']))
                    project['drafts'] = [*project['drafts'], draft]
                session.checkpoint()
            except Exception:
                project.clear()
                project.update(old)
                session.dirty=dirty
                raise
            session._question_undo = None
