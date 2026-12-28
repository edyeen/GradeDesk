"""Student-card re-detection and partial answer matching. Local geometry stays on device."""
from collections import Counter
from copy import deepcopy

from core.card_layout import require_card_numbers
from core.card_paper import _key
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


def _auto_only(project):
    if (not project.get('card_mode') or len(project.get('blank',[])) not in (1,2)
            or not all(p.get('student_card_template') for p in project['blank'])):
        raise ValueError('仅支持从已导入的学生整叠卡重新定位。')
    if project.get('runs') or project.get('drafts') or project.get('teacher_layout_approval'):
        raise ValueError('已生成答案、确认题框或开始批改，无法替换原来的定位。')
    for q in project.get('questions',[]):
        if (q.get('answer') or q.get('rubric') or q.get('accepted_answers') or q.get('confirmed')
                or q.get('layout_confirmed') or q.get('layout_source') != 'card_print'
                or q.get('card_number_source')=='teacher' or q.get('card_layout_edited')):
            raise ValueError('题目已编辑或已有答案，原题框已保留。')


def redetect(session, token):
    """Explicit user action only, never run on load or as a side effect of solving."""
    from core.student_card_layout import build_student_card_layout
    with session.project_operation() as (project,gen,pid,op):
        def validate():
            session._ensure_no_active_project_task('重新定位',exclude=op)
            if not session.same_project_target(project,gen,pid) or token != layout_token(session):
                raise ValueError('题单已变化，请刷新后重试。')
            _auto_only(project)
        with session._lock:
            validate()
            faces = len(project['blank'])
            pages = []
            for sub in project.get('submissions',[]):
                if sub.get('excluded'):
                    continue
                mapping = sub.get('mapping',[])
                if len(sub.get('pages',[])) != faces or sorted(mapping) != list(range(1,faces+1)):
                    raise ValueError('原卡页序不完整，请检查配对。')
                pages.extend(sub['pages'][mapping.index(i)] for i in range(1,faces+1))
            if not pages:
                raise ValueError('未找到原卡，请重新导入。')
            # Snapshot page metadata, including front/back order, for conflict checks.
            original = deepcopy(pages)
        templates, rows = build_student_card_layout(original,faces==2)
        if len(templates) != faces or not rows or not all(t.get('student_card_template') for t in templates):
            raise ValueError('未检测到可靠题框，原定位已保留。')
        with session._lock:
            validate()
            current = [s['pages'][s['mapping'].index(i)] for s in project.get('submissions',[])
                       if not s.get('excluded') for i in range(1,faces+1)]
            if current != original:
                raise ValueError('原卡或页序已变化，请刷新后重试。')
            old = project.copy()
            dirty = session.dirty
            try:
                project.update(blank=templates, questions=rows, revision=project['revision']+1,
                               notes=f'重新定位 {len(rows)} 题。')
                session.checkpoint()
            except Exception:
                project.clear()
                project.update(old)
                session.dirty=dirty
                raise
            session._question_undo = None
