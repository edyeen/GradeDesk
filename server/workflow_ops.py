"""Milestone 2 workflow operations: Step 1 (setup), Step 2 (answers & layout), Step 3 (batches, pairing & grading)."""
import copy
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import errno
import tempfile
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path
import time
import uuid

from core.answers import can_bulk_confirm, confirm_rubric
from core.app_state import invalidate_print_jobs
from core.api_pool import batch_budget, concurrency, parse_keys, parse_parallel_limit, route_batch_budget
from core.auto_review import grade_with_review
from core.card_layout import require_card_numbers
from core.batching import (
    append_duplex_pdf,
    append_scan_pages,
    edit_pairing_page,
    latest_runs,
    pair_pages,
    pairing_columns,
)
from core.dual_review import validate_connection
from core.engine import ANSWER_PROMPT, load_pages, validate_questions
from core.equipment import paper_mm, photo_order, read_photos
from core.essay_evidence import essay_questions, hold_unsupported_essays
from core.geometry import decode, encode, paper_ok
from core.grading_modes import MODE_LABELS, OFFICIAL, RELAY_URL, connections as mode_connections
from core.image_store import image_bytes
from core.layout import apply_manual_box, enforce_run_review_holds, review_issue, row_incomplete_review_reason, seed_layout
from core.layout_approval import approve as approve_layout_signature, approved as layout_is_approved
from core.marks import DECIDED, valid_box
from core.model_registry import build_hub_answer_config, build_hub_grade_connections
from core.demo_answers import demo_route
from core.omr_pair import card_templates
from core.project_store import project_id
from core.regrade import (
    grading_signatures,
    merge_results,
    reconcile_teacher_transcription,
    replay_scores,
    replay_spelling,
    reshape_mark_for_verdict,
    resume_review_input,
    retry_ids,
    select_work,
)
from core.review_cleanup import needs_saved_choice_check, recheck_saved_choices
from core.roster_matcher import PAIR_FIELDS, apply_roster_results, pairing_locked, read_headers, roster_entries, switch_class
from core.spending import SpendingStop, init_request_runtime, request_stopped
from core.teacher_layout import aligned_samples, detects_coloured_answers, is_teacher_page, validate_template_layout_before_batch
from server.grade_trial import trial_summary
from server.question_batch import apply_batch, layout_token, move_card_cells, synced_row


def _page_meta(page: dict, index: int) -> dict:
    return {
        'index': index,
        'name': page.get('name', f'第 {index + 1} 页'),
        'pdf_mm': page.get('pdf_mm'),
        'answer_key': bool(page.get('answer_key')),
        'teacher_demo': bool(page.get('teacher_demo')),
        'card_paper': page.get('card_paper'),
        'answer_mode': page.get('answer_mode'),
        'paper_reference': bool(page.get('paper_reference')),
        'teacher_layout': page.get('teacher_layout'),
    }


def _checkpoint(session):
    return session.checkpoint()


def _same_project_target(session, target_project, target_gen: int, target_pid: str) -> bool:
    return session.same_project_target(target_project, target_gen, target_pid)


def _submit_project_task(session, tasks, kind: str, work):
    return tasks.submit(
        kind,
        work,
        on_start=session.register_project_task,
        on_finish=session.unregister_project_task,
    )


def _invalidate(session):
    session.project['revision'] = int(session.project.get('revision', 0)) + 1
    session.dirty = True


def _effective_region(q: dict):
    return (
        q.get('read_region'),
        q.get('write_box') or q.get('bbox'),
        q.get('choice_slot_box'),
        q.get('slot_box'),
        q.get('ink_row_y'),
    )


def _build_base_config(session):
    from core.privacy import name_pattern, optional_edge_mask
    fields = session.model_profile['fields']
    project = getattr(session, 'project', None) or {}
    privacy = optional_edge_mask(project.get('settings') or {})
    # Match the classic client. Keep the pattern local to this request, never in the saved profile.
    names = [s.get('student_name') for s in project.get('submissions', []) if isinstance(s, dict)]
    register = getattr(session, 'class_register', None)
    if register is not None:
        names.extend(student.get('name') for group in register.list(include_archived=True)
                     for student in group.get('students', []))
    try:
        timeout = max(30, int(fields.get('timeout_seconds') or 600))
    except (TypeError, ValueError):
        timeout = 600
    try:
        token_raw = str(fields.get('token_limit') or '').strip()
        token_stop = 5_000_000 if token_raw == '' else int(token_raw)
    except (TypeError, ValueError):
        raise ValueError('Token 预算上限必须为正整数。')
    if token_stop < 1:
        raise ValueError('Token 预算上限必须大于 0。')
    call_raw = str(fields.get('call_limit') or '自动').strip()
    auto_calls = call_raw in ('', '自动')
    try:
        max_calls = 500 if auto_calls else max(1, int(call_raw))
    except (TypeError, ValueError):
        max_calls = 500
        auto_calls = True
    parallel_limit = parse_parallel_limit(fields.get('parallel_limit'))
    return {
        **privacy,
        '_privacy_names': name_pattern(names),
        'provider': fields.get('provider', ''),
        'url': fields.get('url', ''),
        'model': fields.get('model', ''),
        'key': fields.get('key', ''),
        'stream': bool(fields.get('qwen_stream', True)),
        'timeout_seconds': timeout,
        'max_output_tokens': fields.get('max_output_tokens', '自动'),
        'max_calls': max_calls,
        '_auto_max_calls': auto_calls,
        'token_stop': token_stop,
        'parallel_limit': parallel_limit,
        '_meter': {'calls': 0, 'tokens': 0},
    }


def _build_grade_connections(session, mode: str):
    fields = session.model_profile['fields']
    base = _build_base_config(session)
    hub = session.model_profile.get('hub') or {}
    if hub.get('enabled'):
        return build_hub_grade_connections(hub, base, mode)
    if fields.get('legacy_grade'):
        validate_connection(base, '主批改模型')
        reviewer = None
        scope = 'issues'
        if fields.get('dual_enabled'):
            reviewer = {
                'provider': fields.get('rev_provider', ''),
                'url': fields.get('rev_url', ''),
                'model': fields.get('rev_model', ''),
                'key': fields.get('rev_key', ''),
                'stream': bool(fields.get('rev_stream', True)),
                'timeout_seconds': min(90, base['timeout_seconds']),
            }
            validate_connection(reviewer, '复核模型')
        return init_request_runtime(base), reviewer, scope
    official = fields.get('mode_connection') == OFFICIAL
    return mode_connections(
        base,
        str(fields.get('mode_flash_key', '')),
        str(fields.get('mode_relay_url', RELAY_URL)),
        str(fields.get('mode_relay_key', '')),
        mode,
        official=official,
    )


def _answer_config(session):
    fields = session.model_profile['fields']
    base = _build_base_config(session)
    hub = session.model_profile.get('hub') or {}
    if hub.get('enabled'):
        return build_hub_answer_config(hub, base)
    if not fields.get('legacy_grade') and fields.get('mode_flash_key', '').strip():
        from core.grading_modes import FLASH_URL
        return {
            **base,
            'provider': 'Qwen（百炼官方）',
            'url': FLASH_URL,
            'model': 'qwen3.7-plus',
            'key': fields['mode_flash_key'],
            'stream': False,
        }
    return base


# ───────────────────────── Step 1: Setup & Analyze ─────────────────────────


def _has_batch_data(project):
    pending = project.get('pending_scan') or {}
    return bool(project.get('batches') or project.get('runs')
                or any(any(page is not None for page in pending.get(k, [])) for k in ('fronts', 'backs')))


def _student_card(project):
    return any(page.get('student_card_template') for page in project.get('blank', []))


def redetect_card(session, token):
    from server.card_groups import redetect
    redetect(session, token)
    with session._lock:
        return {'questions': get_questions_state(session), 'state': session.state_summary()}


def confirm_card_numbers(session, token):
    """Teacher confirms only the numbering on the currently visible layout."""
    from core.card_paper import _key
    with session._lock:
        session._ensure_no_active_project_task('核对题号')
        project = session.project
        qs = project.get('questions', [])
        if not _student_card(project) or not project.get('card_mode') or project.get('runs'):
            raise ValueError('仅在未批改的学生整叠答题卡中核对题号。')
        if not token or token != layout_token(session):
            raise ValueError('题框或题号已变化，请刷新后重新核对。')
        if not any(q.get('card_number_pending') for q in qs):
            raise ValueError('当前没有待核对的题号。')
        seen = {}
        for q in qs:
            key = _key(q)
            if not key or not int(key[1].split('(')[0]):
                raise ValueError('请先把待核题号改成卡上实际印刷的题号，或删除多余的示例框。')
            group, label = key
            groups = seen.setdefault(label, set())
            if group in groups or groups and (not group or '' in groups):
                raise ValueError(f'第 {label} 题重复，请更正编号或补全不同的大题号。')
            groups.add(group)
        previous = project['questions']
        reviewed = copy.deepcopy(previous)
        for q in reviewed:
            if q.pop('card_number_pending', False):
                q.pop('card_number_note', None)
                q['card_number_source'] = 'teacher'
        project['questions'] = reviewed
        try:
            _checkpoint(session)
        except Exception:
            project['questions'] = previous
            raise
        return {'questions': get_questions_state(session), 'state': session.state_summary()}


def get_setup_state(session):
    from server.card_groups import retry_options
    from core.card_side import scan_warning
    with session._lock:
        settings = session.project.setdefault('settings', {})
        blank = session.project.get('blank', [])
        context = session.project.get('context', [])
        return {
            'card_mode': bool(session.project.get('card_mode')),
            'demo_omr': demo_route(session.project),
            'student_card_template': _student_card(session.project),
            'card_scan_warning': scan_warning(session.project) if _student_card(session.project) else '',
            **retry_options(session.project),
            'card_question_count': len(session.project.get('questions', [])) if session.project.get('card_mode') else 0,
            'blank': [_page_meta(p, i) for i, p in enumerate(blank)],
            'context': [_page_meta(p, i) for i, p in enumerate(context)],
            'student_answer_source': bool(session.project.get('student_answer_source')),
            'has_batches': _has_batch_data(session.project),
            'teacher_answers': bool(session.project.get('teacher_answer_source', False)),
            'instructions': str(session.project.get('teacher_instructions', '')),
            'notes': str(session.project.get('notes', '')),
            'paper': settings.get('paper') or session.equipment['paper'],
            'has_questions': bool(session.project.get('questions')),
            'has_submissions': bool(session.project.get('submissions')),
        }


def _set_source(project, teacher, student):
    if (teacher or student) and _student_card(project):
        raise ValueError('学生答题卡只用于定位，请单独提供参考答案。')
    if student and (teacher or project.get('card_mode')):
        raise ValueError('学生已作答卷仅适用于普通练习，不能同时选择教师卷。')
    if student is None and teacher is None:
        return
    if teacher or student is not None:
        project['student_answer_source'] = bool(student)
    if student or teacher is not None:
        project['teacher_answer_source'] = bool(teacher)
    if project.get('student_answer_source'):
        for page in project.get('blank', []):
            # Written pages must never be used as clean difference or report backgrounds.
            page['answer_mode'] = 'student'
            for key in ('paper_reference','clean_reference','report_teacher_sheet','teacher_layout'):
                page.pop(key, None)


def _check_append(project):
    if project.get('card_mode') or not project.get('blank'):
        raise ValueError('请先导入普通练习的正面。')
    if project.get('questions') or project.get('submissions') or _has_batch_data(project):
        raise ValueError('已有题目或学生作业，请另建作业后导入完整的双面试卷。')


def import_setup_files(session, *, kind: str, paths: list[str], teacher_reference: bool = False,
                       student_answer_source=False, append=False, card_paper=None, hanvon_batch_driver=False,
                       physical: bool = False, answer_key: bool = False, teacher_demo=False, scan=False, duplex=False, scan_mode=None):
    from server.session import ProjectConflictError
    if append and kind != 'blank':
        raise ValueError('仅可为试卷追加背面或续页。')
    if kind not in ('blank', 'context'):
        raise ValueError('不支持的导入类型。')
    if not paths and not scan:
        raise ValueError('请至少选择一个文件。')
    with session.project_operation() as (target_project, target_gen, target_pid, op_token):
        with session._lock:
            if kind == 'blank':
                session._ensure_no_active_project_task('替换试卷模板', exclude=op_token)
                if _student_card(target_project):
                    raise ValueError('已有学生整叠卡，替换模板请新建作业。')
            if card_paper is not None:
                if (card_paper not in ('blank', 'student') or kind != 'context' or teacher_demo
                        or teacher_reference or student_answer_source):
                    raise ValueError('对应试题须单独导入，请选择空白试题或学生已作答的试题。')
                if not target_project.get('card_mode') or not target_project.get('blank'):
                    raise ValueError('请先在答题卡模式导入空白卡，再添加对应试题。')
                if target_project.get('runs'):
                    raise ValueError('已有批改结果，请另建作业后再用试题生成答案。')
                answer_key = True
            if kind == 'context' and (answer_key or teacher_demo):
                session._ensure_no_active_project_task('更换答案来源', exclude=op_token)
            paper = session.project.setdefault('settings', {}).get('paper') or session.equipment['paper']
            if append:
                _check_append(target_project)
            if student_answer_source and (teacher_reference or target_project.get('card_mode')):
                raise ValueError('学生卷只能作为普通练习单独导入。')
        pages = capture(session,paper,duplex or scan_mode=='feeder_duplex',scan_mode=scan_mode,
                        hanvon_batch_driver=hanvon_batch_driver if card_paper else None) if scan else []
        for raw in ([] if scan else paths):
            target = Path(raw).expanduser()
            if not target.is_file():
                raise FileNotFoundError(f'找不到文件：{target}')
            pages.extend(load_pages(str(target)))
        if not pages:
            raise ValueError('所选文件中没有可导入的页面。')
        if physical and kind == 'blank' and not student_answer_source:
            from core.reference_pair import mark_blank_reference
            for page in pages:
                mark_blank_reference(page, paper)
        seeded=[]
        if kind=='blank' and target_project.get('card_mode'):
            from core.blank_card_layout import detect_blank
            import sys
            from core.hanvon_webscan import PROFILE, DRIVER_UI
            if (not scan and not physical and not teacher_reference and sys.platform == 'win32'
                    and session.local_preferences.devices.get('scanner_profile') in (PROFILE, DRIVER_UI)):
                from core.hanvon_paper import recover_blank_page
                pages=[recover_blank_page(page,paper) for page in pages]
            seeded=detect_blank(pages,teacher_reference)
        demo=teacher_demo or (scan and answer_key and not card_paper)
        if demo:
            if kind!='context' or not target_project.get('blank'):
                raise ValueError('先导入空白卡，再添加同版教师示范卡。')
            if len(pages)!=len(target_project['blank']):
                raise ValueError('示范卡与空白卡页数不同，请按相同顺序导入一整份示范卡。')
            answer_key=True
        if answer_key and kind == 'context':
            for page in pages:
                page['answer_key'] = True
                page['teacher_demo']=demo
                if card_paper:
                    page['card_paper'] = card_paper
        with session._lock:
            if not _same_project_target(session, target_project, target_gen, target_pid):
                raise ProjectConflictError('项目已切换，试卷导入结果未写入当前项目。')
            if kind == 'blank':
                session._ensure_no_active_project_task('替换试卷模板', exclude=op_token)
                if append:
                    _check_append(target_project)
                    session.project['blank'].extend(pages)
                    _set_source(target_project, target_project.get('teacher_answer_source', False),
                                target_project.get('student_answer_source', False))
                    session.project_generation += 1
                    session.project.pop('teacher_layout_approval', None)
                    _invalidate(session)
                    _checkpoint(session)
                    return {'setup': get_setup_state(session), 'state': session.state_summary()}
                session.project_generation += 1
                if target_project.get('card_mode'):
                    session.project['context']=[p for p in session.project.get('context',[]) if not p.get('answer_key')]
                session.project['blank'] = pages
                session.project['questions'] = seed_layout(seeded) if seeded else []
                session.project['submissions'] = []
                session.project['runs'] = []
                session.project['batches'] = []
                session.project.pop('pending_scan', None)
                session.project.pop('project_id', None)
                session.project.pop('teacher_layout_approval', None)
                _set_source(session.project, teacher_reference, student_answer_source)
                _invalidate(session)
            else:
                if answer_key and target_project.get('card_mode'):
                    session._ensure_no_active_project_task('更换答案来源', exclude=op_token)
                    session.project['context']=[p for p in session.project.get('context',[]) if not p.get('answer_key')]
                session.project.setdefault('context', []).extend(pages)
            _checkpoint(session)
            return {'setup': get_setup_state(session), 'state': session.state_summary()}


def _edit_setup_page(session, kind: str, index: int, *, rotate: bool):
    if kind not in ('blank', 'context'):
        raise ValueError('不支持的页面类型。')
    with session._lock:
        session._ensure_no_active_project_task('调整试卷或资料')
        project = session.project
        pages = list(project.get(kind, []))
        if not (0 <= index < len(pages)):
            raise FileNotFoundError('找不到对应页码。')
        if kind == 'blank' and (_student_card(project) or project.get('submissions') or _has_batch_data(project)):
            raise ValueError('已有学生作业或待配对扫描页，不能直接改动原模板。请先处理待配对页或新建作业。')
        if rotate:
            old = pages[index]
            rotated = dict(encode(decode(old)[::-1, ::-1].copy(), old.get('name', f'第 {index + 1} 页')))
            for key in ('pdf_mm', 'answer_key', 'teacher_demo', 'card_paper', 'answer_mode', 'paper_reference'):
                if key in old:
                    rotated[key] = old[key]
            pages[index] = rotated
        else:
            pages.pop(index)

        previous = project.copy()
        was_dirty = session.dirty
        if kind == 'blank':
            # 旧题号、题框和示范卡依赖页序和方向，不能继续参与答案合并。
            questions = []
            if project.get('card_mode') and pages:
                from core.blank_card_layout import detect_blank
                pages = copy.deepcopy(pages)
                questions = seed_layout(detect_blank(pages, bool(project.get('teacher_answer_source'))))
            project['questions'] = questions
            project['context'] = [p for p in project.get('context', []) if not p.get('teacher_demo')
                                  and (pages or not p.get('card_paper'))]
            project.pop('teacher_layout_approval', None)
            project.pop('auto_layout_report', None)
            _invalidate(session)
        project[kind] = pages
        try:
            _checkpoint(session)
        except Exception:
            project.clear()
            project.update(previous)
            session.dirty = was_dirty
            raise
        return {'setup': get_setup_state(session), 'state': session.state_summary()}


def delete_setup_page(session, kind: str, index: int):
    return _edit_setup_page(session, kind, index, rotate=False)


def rotate_setup_page(session, kind: str, index: int):
    return _edit_setup_page(session, kind, index, rotate=True)


def update_setup_options(session, *, teacher_answers: bool | None = None, student_answer_source: bool | None = None,
                         instructions: str | None = None, paper=None, card_mode=None, pasted=None):
    with session._lock:
        if _student_card(session.project) and (card_mode is False or teacher_answers or student_answer_source):
            raise ValueError('学生整叠卡仅用于答题卡定位，切换模式请新建作业。')
        if card_mode is not None or pasted is not None:
            session._ensure_no_active_project_task('设置题型')
            if pasted is not None:
                require_card_numbers(session.project.get('questions', []))
            if session.project.get('runs'):raise ValueError('已有批改结果，请另建作业后修改模式或答案。')
            if card_mode is not None:
                if not card_mode and any(p.get('card_paper') for p in session.project.get('context', [])):
                    raise ValueError('请先移除答题卡对应试题或新建作业，再切换普通练习。')
                if card_mode and (student_answer_source or any(p.get('answer_mode')=='student' for p in session.project.get('blank',[]))):
                    raise ValueError('学生卷不能用作空白答题卡，请先移除学生卷或新建作业。')
                session.project['card_mode']=bool(card_mode)
                if card_mode:
                    session.project['student_answer_source']=False
            if pasted is not None:
                from core.card_layout import parse_pasted_answers
                qs=copy.deepcopy(session.project['questions'])
                if not parse_pasted_answers(pasted,qs):raise ValueError('未匹配到题号，请检查答案。')
                session.project['questions']=qs
                _invalidate(session)
        _set_source(session.project, teacher_answers, student_answer_source)
        if instructions is not None:
            session.project['teacher_instructions'] = str(instructions)
        if paper is not None:
            size = paper_mm(f'{paper[0]}x{paper[1]}') if isinstance(paper, (list, tuple)) and len(paper) == 2 else paper_mm(str(paper))
            session.project.setdefault('settings', {})['paper'] = size
        _checkpoint(session)
        return {'setup': get_setup_state(session), 'state': session.state_summary()}


def _start_card_source_task(session, tasks, instructions, retry=None, token=None):
    """Keep student-derived templates local. Only explicit answer sources can leave the device."""
    from threading import Event
    from core.card_paper import solve_paper
    from core.subjects import hint as subject_hint

    session._ensure_no_active_project_task('答题卡答案匹配')
    project = session.project
    sources = [p for p in project['context'] if p.get('answer_key') or p.get('card_paper')]
    if not sources:
        raise ValueError('学生卡只定位题框。请另行导入教师示范卡、电子答案、对应试题，或粘贴答案。')
    if not project.get('card_mode'):
        raise ValueError('请切回答题卡模式或移除对应试题。')
    def source_type(page):
        if page.get('card_paper'):
            return page['card_paper'] if not page.get('teacher_demo') else None
        return 'demo' if page.get('teacher_demo') else 'key'
    mode = source_type(sources[0])
    if mode not in ('blank', 'student', 'demo', 'key') or any(
            source_type(p) != mode or p.get('student_card_template') for p in sources):
        raise ValueError('对应试题和其他答案来源不能混用，请重新导入一份完整的试题。')
    if mode == 'demo' and len(sources) != len(project['blank']):
        raise ValueError('示范卡页数不完整，请重新导入。')
    if project.get('runs'):
        raise ValueError('已有批改结果，请另建作业后再生成答案。')
    from server import card_groups as cards
    if retry:
        if retry not in ('solve', 'locate_solve') or mode not in ('student', 'blank') or not _student_card(project):
            raise ValueError('重新解题仅用于已导入对应试题的学生答题卡。')
        if not token or layout_token(session) != token:
            raise ValueError('当前题单已变化，请刷新后重试。')
    locate = retry == 'locate_solve'
    if not project.get('questions') and not locate:
        raise ValueError('尚未识别到答题卡题框，请先到第 2 步核对题号、补画题框。')
    questions = copy.deepcopy(project['questions'])
    auto_ids = cards.generated_ids(project)
    original = copy.deepcopy(cards.original_pages(project)) if locate else None
    faces = len(project['blank'])
    if questions and all(q.get('confirmed') for q in questions):
        raise ValueError('所有答案均已确认。AI 只补充空题，如需重新生成，请先清空相应题目的答案。')
    if not locate:
        staged, targets = cards.prepare_retry(questions, auto_ids if retry else set(), mode)

    route = demo_route(project) if mode == 'demo' else ''
    original_blank = copy.deepcopy(project['blank']) if mode == 'demo' else None
    demo_templates = card_templates(dict(project, blank=original_blank)) if route else None
    config = dict(model='本地 OMR', _omr_only=True)
    if route != 'local':
        try:
            candidate = _answer_config(session)
            validate_connection(candidate, '试题识别模型')
            config = candidate
        except ValueError:
            if route != 'mixed':
                raise
    if retry:
        # Explicit retry must not replay the previous incomplete model response.
        import uuid
        config['_cache_namespace'] = 'card-retry-' + uuid.uuid4().hex
        config.pop('_legacy_cache_namespace', None)
    generation, pid = session.project_generation, project_id(project)
    pages = copy.deepcopy(sources)
    note = str(project.get('teacher_instructions', '') if instructions is None else instructions)
    guide = note.strip() + subject_hint(project)

    def work(report, cancel):
        cancel = cancel or Event()
        if cancel.is_set():
            return None
        config['_cancel_event'] = cancel
        records = []
        templates = None
        generated = set(auto_ids)
        matched = None
        try:
            if locate:
                report('正在本机重新定位题框', .04)
                templates, baseline, generated = cards.rebuild(original, faces, questions,
                                                               lambda msg: report(msg, .1))
                if cancel.is_set():
                    return None
                with session._lock:
                    if (not _same_project_target(session, project, generation, pid)
                            or token != layout_token(session) or cards.original_pages(project) != original
                            or [p for p in project['context'] if p.get('answer_key') or p.get('card_paper')] != pages):
                        raise ValueError('原卡或试题已变化，未发送试题。')
                requested, selected = cards.prepare_retry(baseline, generated, mode)
            else:
                baseline, requested, selected = questions, staged, targets
            if mode == 'demo':
                from core.demo_answers import read_demo
                obj = read_demo(config, questions, pages, records.append, report, cancel, note,
                                templates=demo_templates, header_templates=original_blank)
            else:
                options = {'electronic_key': True} if mode == 'key' else {'student': mode == 'student'}
                obj = solve_paper(config, copy.deepcopy(selected), pages, records.append,
                                  report, cancel, guide, **options)
                if obj is not None:
                    obj = cards.restore_order(obj, selected, requested)
                    if retry:
                        matched = cards.finish_retry(obj, baseline, requested, generated)
                    elif mode in ('student','blank'):
                        generated.update(b['id'] for a,b in zip(questions,obj['questions'])
                                         if b.get('answer') and not a.get('answer') and b.get('id') == a.get('id'))
        except Exception:
            if cancel.is_set():
                return None
            with session._lock:
                if records and _same_project_target(session, project, generation, pid):
                    project.setdefault('records', []).extend(records)
                    _checkpoint(session)
            raise
        with session._lock:
            if cancel.is_set():
                return None
            if not _same_project_target(session, project, generation, pid):
                cancel.set()
                return {'discarded': True, 'reason': '项目已切换，未写入原试题答案。'}
            if (not project.get('card_mode') or project.get('runs') or project['questions'] != questions
                    or (original_blank is not None and project['blank'] != original_blank)
                    or (retry and token != layout_token(session))
                    or (locate and cards.original_pages(project) != original)
                    or [p for p in project['context'] if p.get('answer_key') or p.get('card_paper')] != pages):
                raise ValueError('答题卡或试题已变更，未写入本次答案，请重新核对。')
            previous, dirty = project.copy(), session.dirty
            try:
                project['records'] = [*project.get('records', []), *records]
                project['drafts'] = [*project.get('drafts', []), {'model': config['model'], 'data': copy.deepcopy(obj),
                                                                 'generated_ids': sorted(generated)}]
                if templates is not None:
                    project['blank'] = templates
                project.update(questions=obj['questions'], notes=obj['notes'], teacher_instructions=note)
                _invalidate(session)
                _checkpoint(session)
            except Exception:
                project.clear()
                project.update(previous)
                session.dirty = dirty
                raise
            if locate:
                session._question_undo = None
            return {'question_count': len(obj['questions']),
                    'matched_count': matched if matched is not None else sum(bool(b.get('answer')) and not a.get('answer')
                                         for a,b in zip(questions,obj['questions'])),
                    'pending_count': sum(bool(cards.pending(q)) for q in obj['questions'])}

    return _submit_project_task(session, tasks, 'analyze', work)


def start_analyze_task(session, tasks, *, instructions: str | None = None, teacher_answers: bool | None = None,
                       student_answer_source: bool | None = None, card_retry=None, layout_token=None):
    with session._lock:
        if not session.project.get('blank'):
            raise ValueError('请先导入空白试卷或教师参考卷。')
        # 印刷任务内可重复小题号。示范卡和电子答案也要按大题、任务和小题联合匹配。
        sources = session.project.get('context', [])
        grouped_key = (session.project.get('card_mode') and any(p.get('answer_key') for p in sources)
                       and any(q.get('card_number_source') and q.get('group')
                               for q in session.project.get('questions', [])))
        local_demo = any(p.get('teacher_demo') and p.get('answer_key') for p in sources) and demo_route(session.project)
        if card_retry or local_demo or grouped_key or _student_card(session.project) or any(p.get('card_paper') for p in sources):
            return _start_card_source_task(session, tasks, instructions, card_retry, layout_token)
        if instructions is not None:
            session.project['teacher_instructions'] = str(instructions)
        _set_source(session.project, teacher_answers, student_answer_source)
        config = _answer_config(session)
        validate_connection(config, '试题识别模型')
        pages = copy.deepcopy(session.project['blank'])
        context_pages = copy.deepcopy(session.project.get('context', []))
        demos = [dict(p) for p in context_pages if p.get('teacher_demo')]
        if demos and len(demos)!=len(pages):
            raise ValueError('示范卡页数不完整，请重新导入。')
        teacher = bool(session.project.get('teacher_answer_source', False))
        note_text = str(session.project.get('teacher_instructions', '')).strip()
        project_snapshot = {**session.project, 'blank': pages}
        if demos and session.project.get('card_mode'):
            # 普通空白卡也必须按启动时的题单补空，不能用识别期间的旧结果覆盖教师编辑。
            project_snapshot['questions'] = copy.deepcopy(session.project.get('questions', []))
        target_project = session.project
        target_gen = session.project_generation
        target_pid = project_id(session.project)

    def work(report, cancel):
        from core.pdf_reference import apply_native_pages
        from threading import Event
        from core.reference_pair import STUDENT_REFERENCE, answer_source_pages, map_answer_geometry
        from core.table_slots import split_comparison_rows
        from core.vision_layout import generate, primary_layout, uses_dashscope_official

        if cancel is None:
            cancel = Event()
        if cancel.is_set():
            return None
        config['_cancel_event'] = cancel
        n = len(pages)
        student = bool(project_snapshot.get('student_answer_source'))
        mode = pages[0].get('answer_mode') if not teacher else None
        use_teacher = teacher
        if student or mode or any(x.get('reference_kind') == STUDENT_REFERENCE for x in pages):
            use_teacher = False
        elif 'teacher_answer_source' not in project_snapshot:
            # 旧项目可能没有记录来源。已选空白卷时，彩色插图不能改变解题方式。
            use_teacher = detects_coloured_answers(pages)

        source = answer_source_pages(pages)
        for i, pg in enumerate(source, 1):
            pg['tag'] = f'空白卷第{i}页'
        for i, pg in enumerate(context_pages, 1):
            pg['tag'] = f'电子参考答案{i}（仅供匹配）' if pg.get('answer_key') else f'补充资料{i}（不是题目）'
            source.append(pg)

        from core.subjects import hint as subject_hint, math_work_enabled
        math_work = math_work_enabled(project_snapshot)
        if math_work:
            config['_math_work'] = True
        prompt = ANSWER_PROMPT + '\n教师要求：' + note_text + subject_hint(project_snapshot)
        if math_work:
            prompt += ('\n数学参考答案：先核实印刷分数的上下两行、分数线、括号及相邻数。'
                       '看不全的分子或分母不得按手写过程或常见题型补猜，答案留空并用 needs_context 标明缺失处。'
                       '应用题按印刷主编号留完整书写区，同题各问分别列出结果。'
                       '题面或教师未明确要求给过程分时，不得在 rubric 中自行增设半分、步骤分或扣分比例。'
                       '单问应用题有明确数值结果时，列式正确但最终结果算错，默认按结果错误判。'
                       '提出问题并解答的任务单独检查提问和解答。教师已明确的评分要求优先。')
        if student:
            prompt += ('\n最高优先级：标为“空白卷”的试题实际是学生已作答卷。所有手写、填涂、勾画、批改和涂改均不可信，'
                       '不得抄录、推断或据此修正参考答案，也不要转录姓名学号。只按印刷题干、图示、跨页材料和另附的正式答案独立解题。'
                       '按印刷横线、括号定位作答框，不随笔迹移动。开放题给示例并允许合理替代。题干被遮挡、缺听力或无法确定时留空，'
                       '标记 needs_context=true 并说明需补充的材料。')
        elif demos:
            prompt+='\n后附教师示范卡与前面的空白卡逐页对应。只转录示范卡上实际填写的答案和涂黑选项，不自行解题。题框以空白卡为准，空白或无法辨认时留空并标记 needs_context。'
        elif use_teacher:
            prompt += (
                '\n最高优先级任务：这些试题已由教师填写答案。逐题忠实提取教师填写/勾选/连线的答案，严禁自行解题替换。'
                '空白或辨认不清则answer为空且needs_context=true，说明原因。rubric记录可执行评分规则，不写“待确认”。'
            )

        card=project_snapshot.get('card_mode')
        if card:
            from core.omr import GUIDE
            prompt+='\n'+GUIDE+' 只按空白卡题号顺序提取答案。'
        # Strict isolation: only enable DashScope's qwen4-max auxiliary box locator when Stage 1 itself targets official DashScope.
        layout_key = config.get('key') if uses_dashscope_official(config.get('url')) else None

        records = []
        direct = card and demos and project_snapshot.get('questions')
        try:
            if direct:
                from core.demo_answers import read_demo
                obj = read_demo(config, project_snapshot['questions'], demos, records.append, report, cancel, note_text,
                                header_templates=pages)
                if cancel.is_set():
                    return None
                use_teacher = False
            else:
                report('正在发送试卷给模型识别题目与参考答案…', 0.15)
                from core.privacy import masked_card_sources, masked_source_page
                outbound = (masked_card_sources(source, pages, config) if card else
                            [masked_source_page(page, config) for page in source])
                obj = generate(config, layout_key, prompt, outbound, n, records.append, lambda msg: report(msg, 0.45))
                if cancel.is_set():
                    return None
                work_data = obj.pop('_vision_work', None)
                report('正在映射题目坐标与书写框…', 0.72)
                obj['questions'] = map_answer_geometry(obj['questions'], pages)
                if not use_teacher:
                    from core.math_grid import native_pages
                    obj['questions'] = apply_native_pages(obj['questions'], native_pages(pages) if math_work else pages)
                    obj['questions'], _ = split_comparison_rows(obj['questions'], pages[:n], lambda msg: report(msg, 0.8))
                samples = aligned_samples(project_snapshot, cancel=cancel) if use_teacher else None
                if cancel.is_set():
                    return None
                def layout_progress(message):
                    if cancel.is_set():
                        raise InterruptedError('已取消识别')
                    report(message, 0.9)
                obj['questions'], obj['layout_report'], summary = primary_layout(
                    obj['questions'], pages, work_data, layout_progress, use_teacher, samples,
                    **({'math_work': True} if math_work else {}),
                )
                if cancel.is_set():
                    return None
                if card:
                    from core.card_layout import merge_answers,locate,check_key
                    from core.geometry import decode
                    if project_snapshot.get('questions'):
                        obj['questions']=merge_answers(copy.deepcopy(project_snapshot['questions']),obj['questions'])
                    keys=[pg for pg in context_pages if pg.get('teacher_demo')]
                    for side,pg in enumerate(pages,1):
                        items=[q for q in obj['questions'] if q['page']==side]
                        if not project_snapshot.get('questions'):locate(decode(pg),items)
                        if len(keys)==n:check_key(decode(keys[side-1]),items,external=True)
                        elif use_teacher:check_key(decode(pg),items)
                if summary:
                    obj['notes'] = (obj.get('notes') or '') + '\n' + summary

        except Exception as exc:
            if cancel.is_set():
                return None
            with session._lock:
                if cancel.is_set():
                    return None
                if records and _same_project_target(session, target_project, target_gen, target_pid):
                    session.project.setdefault('records', []).extend(records)
                    _checkpoint(session)
            if direct and isinstance(exc, ValueError):
                raise ValueError(f"教师示范卡 · {config['model']}：{exc}") from exc
            raise

        with session._lock:
            if cancel.is_set():
                return None
            if not _same_project_target(session, target_project, target_gen, target_pid):
                cancel.set()
                return {'discarded': True, 'reason': '项目已切换，旧识别结果未写入当前项目。'}
            if card and demos and (not target_project.get('card_mode')
                    or target_project.get('questions', []) != project_snapshot['questions']
                    or [p for p in target_project.get('context', []) if p.get('teacher_demo')] != demos):
                raise ValueError('答题卡或示范卡已变更，未写入本次答案，请重新核对。')
            session.project.setdefault('records', []).extend(records)
            session.project.setdefault('drafts', []).append({'model': config['model'], 'data': copy.deepcopy(obj)})
            session.project['auto_layout_report'] = obj.get('layout_report', [])
            session.project['questions'] = obj['questions'] if direct else seed_layout(obj['questions'])
            session.project['notes'] = obj.get('notes', '')
            session.project['teacher_answer_source'] = use_teacher
            for target, prepared in zip(session.project['blank'], pages):
                if prepared.get('native_fields'):
                    target['native_fields'] = prepared['native_fields']
                if prepared.get('local_ocr') is not None:
                    target['local_ocr'] = prepared['local_ocr']
                if use_teacher:
                    target.pop('paper_reference', None)
                    target.update({k: prepared[k] for k in ('teacher_layout', 'clean_reference') if k in prepared})
                    target['report_teacher_sheet'] = True
                elif not student and not target.get('paper_reference') and not target.get('report_teacher_sheet'):
                    target['clean_reference'] = {k: v for k, v in target.items() if k != 'clean_reference'}
            if not direct:
                session.project.pop('teacher_layout_approval', None)
            _invalidate(session)
            _checkpoint(session)
            result = {'question_count': len(session.project['questions'])}
            if direct:
                result['matched_count'] = sum(bool(b.get('answer')) and not a.get('answer')
                                              for a,b in zip(project_snapshot['questions'],obj['questions']))
            return result

    return _submit_project_task(session, tasks, 'analyze', work)


# ───────────────────────── Step 2: Questions & Layout ─────────────────────────


def _pending_answers(project):
    pending=[]
    for batch in project.get('batches',[]):
        runs=latest_runs(project,batch['id'])
        ids=sorted({row['id'] for run in runs.values() for row in run.get('results',[]) if row.get('answer_stale')})
        if ids:
            pending.append(dict(id=batch['id'],name=batch.get('name') or batch['id'],question_ids=ids,
                                mode='precise' if any(r.get('grading_mode')=='precise' for r in runs.values()) else 'fast'))
    return pending


def get_questions_state(session):
    with session._lock:
        qs = session.project.get('questions', [])
        blank = session.project.get('blank', [])
        issues_raw = validate_template_layout_before_batch(session.project, blank, qs) if qs and blank else []
        issues = [{'label': label, 'reasons': list(reasons)} for label, reasons in issues_raw]
        return {
            'layout_token': layout_token(session),
            'regrade_batches': _pending_answers(session.project),
            'items': copy.deepcopy(qs),
            'blank_count': len(blank),
            'layout_approved': layout_is_approved(session.project, qs) if qs and blank else False,
            'layout_issues': issues,
            'notes': str(session.project.get('notes', '')),
            'confirmed_count': sum(1 for q in qs if q.get('confirmed')),
        }


def edit_question_batch(session, payload: dict):
    with session._lock:
        undo_id = apply_batch(session, payload)
        return {'questions': get_questions_state(session), 'state': session.state_summary(), 'undo_id': undo_id}


def add_question(session, payload: dict):
    with session._lock:
        blank_count = len(session.project.get('blank', []))
        if blank_count == 0:
            raise ValueError('请先在第 1 步导入空白试卷。')
        qs = session.project.setdefault('questions', [])
        qid = str(payload.get('id') or f'新增题{len(qs) + 1}').strip()
        if any(x['id'] == qid for x in qs):
            raise ValueError(f'题号 ID「{qid}」已存在。')
        item = {
            'id': qid,
            'group': str(payload.get('group', '')).strip(),
            'page': int(payload.get('page', 1)),
            'label': str(payload.get('label', qid)).strip() or qid,
            'type': str(payload.get('type', '')).strip(),
            'prompt': str(payload.get('prompt', '')).strip(),
            'answer': str(payload.get('answer', '')).strip(),
            'rubric': str(payload.get('rubric', '')).strip(),
            'bbox': payload.get('bbox') if valid_box(payload.get('bbox')) else [0.1, 0.1, 0.9, 0.2],
            'write_box': payload.get('write_box') if valid_box(payload.get('write_box')) else [0.12, 0.12, 0.85, 0.19],
            'mark_x': 0.94,
            'mark_y': 0.15,
            'needs_context': bool(payload.get('needs_context', False)),
            'confirmed': False,
        }
        if valid_box(payload.get('number_bbox')):
            item['number_bbox'] = payload['number_bbox']
        if _student_card(session.project) and not session.project.get('runs'):
            item.update(card_number_source='pending', card_number_pending=True,
                        card_number_note='新增题框，请核对印刷题号',card_layout_edited=True,layout_source='manual')
        validate_questions({'questions': [item]}, blank_count)
        if payload.get('confirm'):
            if item['needs_context'] or not item['answer'] or not item['rubric']:
                raise ValueError('请补全参考答案与评分规则后再确认此题。')
            confirm_rubric(item)
        qs.append(item)
        seed_layout(qs)
        session.project.pop('teacher_layout_approval', None)
        _invalidate(session)
        _checkpoint(session)
        return {'questions': get_questions_state(session), 'state': session.state_summary()}


def update_question(session, question_id: str, payload: dict):
    with session._lock:
        qs = session.project.get('questions', [])
        target = next((q for q in qs if q['id'] == question_id), None)
        if target is None:
            raise FileNotFoundError(f'找不到题目：{question_id}')
        blank_count = len(session.project.get('blank', []))
        updated = copy.deepcopy(target)
        content_changed = False
        for text_field in ('group', 'label', 'type', 'prompt', 'answer', 'rubric', 'context_note'):
            if text_field in payload:
                if (target.get('context_status_error') and text_field in ('answer', 'rubric')
                        and not isinstance(payload[text_field], str)):
                    raise ValueError('请填写参考答案和评分规则。')
                val = str(payload[text_field]).strip()
                if updated.get(text_field, '') != val:
                    updated[text_field] = val
                    if text_field in ('prompt', 'answer', 'rubric', 'type'):
                        content_changed = True
        if 'page' in payload:
            new_page = int(payload['page'])
            if updated.get('page') != new_page:
                updated['page'] = new_page
                content_changed = True
        if 'needs_context' in payload:
            if target.get('context_status_error') and type(payload['needs_context']) is not bool:
                raise ValueError('请明确选择是否仍缺少必要资料。')
            new_missing = bool(payload['needs_context'])
            if bool(updated.get('needs_context', False)) != new_missing:
                updated['needs_context'] = new_missing
                content_changed = True
        if target.get('context_status_error'):
            if payload.get('confirm') is not True and not updated.get('needs_context'):
                raise ValueError('请核对答案和评分规则后点“保存并确认此题”解除资料提示。')
            updated['context_note'] = target.get('context_note') or target['context_status_error']
        geometry_changed = False
        region_changed = False
        keep_read_region = 'read_region' in payload and payload['read_region'] is not None
        for box_field in ('write_box', 'number_bbox', 'bbox', 'read_region'):
            if box_field in payload:
                val = payload[box_field]
                if val is None:
                    if box_field == 'write_box' and updated.get('omr_boxes'):
                        raise ValueError('涂卡题需保留整组选项框，请重新框选。')
                    if box_field in updated:
                        apply_manual_box(updated, box_field, None, keep_read_region=keep_read_region)
                        geometry_changed = True
                        if box_field in ('write_box', 'read_region'):
                            region_changed = True
                elif valid_box(val):
                    rounded = [round(float(x), 5) for x in val]
                    card_group = box_field == 'write_box' and bool(updated.get('omr_boxes'))
                    if card_group:
                        move_card_cells(updated, rounded)
                    if (updated.get(box_field) != rounded
                            or (card_group and target['omr_boxes'] != updated['omr_boxes'])):
                        if box_field == 'read_region':
                            updated['read_region'] = rounded
                        else:
                            apply_manual_box(updated, box_field, rounded, keep_read_region=keep_read_region)
                        geometry_changed = True
                        if box_field in ('write_box', 'read_region'):
                            region_changed = True
                else:
                    raise ValueError(f'坐标框 {box_field} 格式无效。')
        if (_student_card(session.project) and not session.project.get('runs')
                and any(updated.get(k) != target.get(k) for k in ('label','group','page','number_bbox'))):
            updated.update(card_number_pending=True, card_number_source='pending',
                           card_number_note='题号已修改，请核对')
            if updated.get('answer') and any(updated.get(k)!=target.get(k) for k in ('label','group','page')):
                issue = '题号已变，请单独核对原答案'
                updated.update(needs_context=True,context_status_error=issue,context_note=issue)
            if updated.get('prompt') == target.get('prompt') and updated.get('label') != target.get('label'):
                for prefix in (f'第 {target.get("label")} 题（', '题号待核对（'):
                    if updated.get('prompt', '').startswith(prefix):
                        updated['prompt'] = f'第 {updated["label"]} 题（' + updated['prompt'][len(prefix):]
                        break
        if blank_count:
            validate_questions({'questions': [updated]}, blank_count)
        if _effective_region(target) != _effective_region(updated):
            region_changed = True
        if payload.get('confirm') is True:
            if updated.get('needs_context') or not updated.get('answer', '').strip() or not updated.get('rubric', '').strip():
                raise ValueError('请补全参考答案与评分规则并取消“缺少资料”后再确认。')
            before_rubric = updated.get('rubric', '')
            confirm_rubric(updated, individual=True)
            if updated.get('rubric', '') != before_rubric:
                content_changed = True
        elif payload.get('confirm') is False:
            updated['confirmed'] = False
        sync_only = payload.get('sync_marks_only') is True
        if sync_only and (content_changed or not valid_box(payload.get('write_box'))
                          or set(payload) - {'page', 'write_box', 'sync_marks_only'}):
            raise ValueError('只同步批注时，请在同一面重画书写框，题目和答案保持不变。')
        changed = updated != target
        if not changed:
            return {'questions': get_questions_state(session), 'state': session.state_summary()}
        changes = []
        # 旧客户端仍使用整卷修订协议，工作台显式选择按题重批。
        answer_only=(payload.get('regrade_one') is True and content_changed and not geometry_changed
                     and any(updated.get(k)!=target.get(k) for k in ('answer','rubric'))
                     and all(updated.get(k)==target.get(k) for k in ('prompt','type','page','needs_context')))
        if answer_only or (region_changed and not content_changed):
            old_version = int(target.get('region_version', 0))
            updated['region_version'] = old_version + 1
            runs = [run for run in session.project.get('runs', ())
                    if not run.get('comparison_only') and run.get('revision') == session.project.get('revision', 0)]
            if answer_only:
                runs=list({r['submission']:r for r in runs}.values())
            if sync_only:
                # 同一份原纸只同步最新有效记录，保留旧批次的历史快照。
                runs = list({run['submission']: run for run in runs}.values())
                preview = {**session.project, 'questions': [updated if q is target else q for q in qs]}
            for run in runs:
                for row in run.get('results', ()):
                    if row.get('id') != question_id:
                        continue
                    next_row = row.copy()
                    if sync_only:
                        next_row = synced_row(preview, run, row, updated)
                    else:
                        if answer_only:
                            next_row['answer_stale']=True
                            if not row.get('region_stale') or row.get('answer_stale'):
                                for key in ('verdict_region_version','transcription_region_version','mark_region_version'):
                                    if next_row.get(key,old_version)==old_version:next_row[key]=old_version+1
                        next_row['region_stale'] = True
                        next_row['reviewed'] = False
                        next_row.pop('auto_approved', None)
                    changes.append((run.get('submission'), row, next_row))
        # 空白卡单独改题号或题干时没有几何变化，重新定位也应识别出教师编辑。
        if (session.project.get('card_mode') or _student_card(session.project)) and not session.project.get('runs'):
            updated['card_layout_edited'] = True
        target.clear()
        target.update(updated)
        seed_layout(qs)
        if geometry_changed:
            session.project.pop('teacher_layout_approval', None)
        if content_changed and not answer_only:
            _invalidate(session)
        elif region_changed or answer_only:
            affected_batches = set()
            subs = session.project.get('submissions', ())
            for sub_idx, row, next_row in changes:
                row.clear()
                row.update(next_row)
                if isinstance(sub_idx, int) and 0 <= sub_idx < len(subs):
                    bid = subs[sub_idx].get('batch_id')
                    if bid:
                        affected_batches.add(bid)
            if affected_batches:
                invalidate_print_jobs(
                    session.project,
                    faces={int(updated.get('page', 1))},
                    batch_ids=affected_batches,
                    reason='参考答案已改，请重批此题再打印' if answer_only else ('批注位置已同步，请重新导出' if sync_only else '题框已调整，需重批并重新打印'),
                )
            session.dirty = True
        _checkpoint(session)
        return {'questions': get_questions_state(session), 'state': session.state_summary()}


def delete_question(session, question_id: str):
    with session._lock:
        session._ensure_no_active_project_task('删除题目')
        if session.project.get('runs'):
            raise ValueError('已有批改记录，不能删除题目。')
        qs = session.project.get('questions', [])
        before = len(qs)
        session.project['questions'] = [q for q in qs if q['id'] != question_id]
        if len(session.project['questions']) == before:
            raise FileNotFoundError(f'找不到题目：{question_id}')
        session.project.pop('teacher_layout_approval', None)
        _invalidate(session)
        _checkpoint(session)
        return {'questions': get_questions_state(session), 'state': session.state_summary()}


def bulk_confirm_questions(session, *, override_ids: list[str] | None = None):
    with session._lock:
        qs = session.project.get('questions', [])
        confirmed = 0
        skipped = 0
        changed = False
        content_changed = False
        if override_ids is not None:
            id_set = set(override_ids)
            for q in qs:
                if q['id'] not in id_set:
                    continue
                if can_bulk_confirm(q, override=True):
                    before = (bool(q.get('confirmed')), bool(q.get('needs_context')), q.get('rubric', ''))
                    if q.get('needs_context'):
                        q['teacher_override_note'] = q.get('context_note', '')
                        q['needs_context'] = False
                        content_changed = True
                    confirm_rubric(q)
                    after = (bool(q.get('confirmed')), bool(q.get('needs_context')), q.get('rubric', ''))
                    if after != before:
                        changed = True
                        if after[2] != before[2]:
                            content_changed = True
                    confirmed += 1
                else:
                    skipped += 1
        else:
            for q in qs:
                if can_bulk_confirm(q):
                    before = (bool(q.get('confirmed')), q.get('rubric', ''))
                    confirm_rubric(q)
                    after = (bool(q.get('confirmed')), q.get('rubric', ''))
                    if after != before:
                        changed = True
                        if after[1] != before[1]:
                            content_changed = True
                    confirmed += 1
                else:
                    skipped += 1
        if content_changed:
            _invalidate(session)
        if changed or content_changed:
            _checkpoint(session)
        return {
            'confirmed': confirmed,
            'skipped': skipped,
            'questions': get_questions_state(session),
            'state': session.state_summary(),
        }


def approve_question_layout(session):
    with session._lock:
        approve_layout_signature(session.project)
        _checkpoint(session)
        return {'questions': get_questions_state(session), 'state': session.state_summary()}


@dataclass
class _PdfImport:
    token: str
    message: str = '正在打开整叠 PDF'
    cancelled: bool = False
    saving: bool = False

    def check(self):
        if self.cancelled:
            raise ValueError('已取消整叠 PDF 导入，本次页面未写入作业。')


def pdf_import_status(session, token, *, cancel=False):
    # Only the caller that started this import may stop it. Never stop the scanner.
    job = getattr(session, '_pdf_import', None)
    if job is None or job.token != token:
        return {'message': '', 'cancellable': False}
    if cancel and not job.saving:
        with session._lock:
            if getattr(session, '_pdf_import', None) is job and not job.saving:
                job.cancelled = True
    return {'message': '正在取消导入…' if job.cancelled else job.message,
            'cancellable': not job.saving and not job.cancelled}


@contextmanager
def _pdf_staging(session, token):
    from core.image_store import AssetWriter
    job = _PdfImport(token)
    with session._lock:
        if getattr(session, '_pdf_import', None):
            raise ValueError('请等待正在导入的整叠 PDF 完成。')
        session._pdf_import = job
    try:
        with tempfile.TemporaryDirectory(prefix='gradedesk-pdf-') as directory:
            yield job, AssetWriter(Path(directory) / 'stack')
    except OSError as exc:
        if exc.errno == errno.ENOSPC:
            raise ValueError('空间不足，请检查临时目录和作业目录所在磁盘的可用空间。') from exc
        raise
    finally:
        with session._lock:
            session._pdf_import = None


def import_stack(session, *, source: str, paths: list[str] | None = None, scan_mode: str | None = None,
                  hanvon_batch_driver=False, auto_card_side=False,
                  duplex: bool = False, answer_source: str = 'teacher', name: str | None = None,
                  class_id: str | None = None, progress=None, import_id: str | None = None):
    """Import a stack atomically. Student-only stacks keep every original, including the first."""
    from core.hanvon_stack import split_stack, read_stack_pdf
    from core.equipment import read_photos, photo_order
    from core.scan_size import check_feed
    from server.session import ProjectConflictError
    if source not in ('scan', 'pdf', 'photos', 'mobile'):
        raise ValueError('不支持的整叠导入来源。')
    if source in ('pdf', 'photos', 'mobile') and not paths:
        raise ValueError('请选择要导入的文件。')
    if source == 'pdf' and (len(paths) != 1 or Path(paths[0]).suffix.lower() != '.pdf'):
        raise ValueError('每次请选择一个整叠 PDF。多个班请分批导入。')
    if source == 'scan' and scan_mode == 'flatbed':
        raise ValueError('稿台请使用单份扫描，整叠扫描需要输稿器。')
    card_stack = answer_source == 'student_card'
    if auto_card_side and (not card_stack or source != 'scan' or duplex or scan_mode != 'feeder'):
        raise ValueError('自动选正面仅适用于输稿器扫描的单面学生答题卡。')
    if not card_stack and answer_source not in ('teacher', 'student', 'blank'):
        raise ValueError('请选择第一份是教师卷、空白卷还是学生卷。')
    progress = progress or (lambda msg: None)

    def check_target():
        session._ensure_no_active_project_task('整叠导入', exclude=op_token)
        if card_stack != bool(target_project.get('card_mode')):
            raise ValueError('请在答题卡模式选择学生整叠卡，普通练习请使用整叠作业。')
        if card_stack and target_project.get('context'):
            raise ValueError('已有参考资料，请新建作业再导入学生整叠卡。')
        if any(target_project.get(k) for k in ('blank','questions','submissions','runs','batches','pending_scan')):
            raise ValueError('已有试题、学生卷或配对草稿。请新建作业后再整叠导入，原项目已保留。')

    with session.project_operation() as (target_project, target_gen, target_pid, op_token), ExitStack() as resources:
        with session._lock:
            check_target()
            paper = target_project.get('settings', {}).get('paper') or session.equipment['paper']
            cid = class_id if class_id is not None else session.local_preferences.working_class_id() or ''
            if card_stack and cid and not any(c['id'] == cid for c in session.class_register.list(include_archived=False)):
                raise ValueError('所选班级不存在或已归档，请重新选择班级。')
        if source == 'scan':
            if auto_card_side:
                # 物理采集两面，配对、制版、保存和套印仍是一人一面。
                pages = capture(session, paper, True, scan_mode='feeder_duplex', auto_card_side=True)
            elif card_stack and not duplex:
                pages = capture(session, paper, False, scan_mode=scan_mode,
                                hanvon_batch_driver=hanvon_batch_driver, check_card_faces=True)
            else:
                pages = capture(session, paper, duplex, scan_mode=scan_mode, hanvon_batch_driver=hanvon_batch_driver)
        elif source == 'pdf':
            job, staging = resources.enter_context(_pdf_staging(session, import_id or op_token))

            def report(message):
                job.check()
                job.message = message
                progress(message)
                job.check()

            pages = read_stack_pdf(paths[0], duplex, report, staging=staging)
            job.check()
        else:
            if any(Path(p).suffix.lower()=='.pdf' for p in paths):
                raise ValueError('照片与 PDF 请分开导入。')
            pages = read_photos(photo_order(paths), paper)
        faces = 2 if duplex else 1
        if card_stack or answer_source == 'student':
            if not pages or len(pages) % faces:
                raise ValueError('请核对学生卷页数，双面必须正背交替且页数为偶数。')
            rows = pair_pages(pages[::faces], pages[1::2] if duplex else None)
            if card_stack:
                from core.student_card_layout import build_student_card_layout
                notify = report if source == 'pdf' else progress
                notify('正在本机定位学生答题卡题框…')
                teachers, detected = build_student_card_layout(pages, duplex, notify)
                if len(teachers) != faces or not all(p.get('student_card_template') for p in teachers):
                    raise ValueError('学生卡制版不完整，请核对正背面及纸张方向。')
                for q in detected:
                    q.update(answer='', rubric='', confirmed=False, layout_confirmed=False, needs_context=True)
                    q.pop('accepted_answers', None)
                    q.pop('teacher_fill_levels', None)
                questions = seed_layout(detected)
            else:
                teachers = copy.deepcopy(pages[:faces])
        else:
            teachers, rows = split_stack(pages, duplex)
        suspects = check_feed(rows)
        with session._lock:
            if not _same_project_target(session, target_project, target_gen, target_pid):
                raise ProjectConflictError('项目已切换，整叠导入结果未写入当前项目。')
            check_target()
            if source == 'pdf':
                # The stop endpoint shares this lock. Once committing, report the real save result.
                job.check()
                job.saving = True
                job.message = '正在核对纸张并保存作业…'
            # Validate and checkpoint the complete batch together. Never save an intermediate empty project.
            original = dict(target_project)
            was_dirty = session.dirty
            before_save = session._review_file_baseline
            try:
                target_project.update(blank=teachers, submissions=[], batches=[], pending_scan={
                    'fronts': [r['pages'][0] for r in rows],
                    'backs': [r['pages'][1] for r in rows] if duplex else [],
                    'reverse': False, 'name': name, 'class_id': cid})
                if card_stack:
                    target_project['questions'] = questions
                    target_project.pop('teacher_layout_approval', None)
                    target_project['notes'] = (
                        f'已保留全部 {len(rows)} 份学生卡，定位到 {len(questions)} 道题。'
                        '请核对题号及选项框，另行提供参考答案。' if questions else
                        f'已保留全部 {len(rows)} 份学生卡，未识别到可靠题框，请到第 2 步手动补框。')
                _set_source(target_project, answer_source == 'teacher', answer_source == 'student')
                _invalidate(session)
                result = commit_pending_batch(session, name=name, class_id=cid)
                result.update(teacher_pages=len(teachers), feed_warnings=suspects, setup=get_setup_state(session))
            except Exception as exc:
                if session._review_file_baseline is not before_save:
                    # The checkpoint succeeded; a later preview error must not undo it.
                    session.project_generation += 1
                    raise ValueError('整叠作业已保存，但刷新失败。请重开作业核对，无需重复导入。') from exc
                target_project.clear()
                target_project.update(original)
                session.dirty = was_dirty
                raise
            session.project_generation += 1
            return result


# ───────────────────────── Step 3: Batches, Pairing & Grading ─────────────────────────


def _pending_snapshot(session):
    blank_count = len(session.project.get('blank', []))
    duplex = blank_count == 2
    pending = session.project.get('pending_scan')
    if not pending:
        return {
            'active': False,
            'duplex': duplex,
            'name': '批次' + time.strftime('%m%d_%H%M'),
            'class_id': session.local_preferences.working_class_id() or '',
            'reverse': False,
            'rows': [],
            'front_count': 0,
            'back_count': 0,
        }
    fronts_col, backs_col = pairing_columns(
        pending.get('fronts', []),
        pending.get('backs', []) if duplex else [],
        bool(pending.get('reverse', False)),
    )
    rows = []
    for i, (f, b) in enumerate(zip(fronts_col, backs_col)):
        rows.append({
            'sheet_no': i + 1,
            'front': {'name': f['name']} if f is not None else None,
            'back': {'name': b['name']} if (duplex and b is not None) else None,
        })
    return {
        'active': True,
        'duplex': duplex,
        'name': pending.get('name', '批次' + time.strftime('%m%d_%H%M')),
        'class_id': pending.get('class_id', ''),
        'reverse': bool(pending.get('reverse', False)),
        'rows': rows,
        'front_count': sum(p is not None for p in fronts_col),
        'back_count': sum(p is not None for p in backs_col) if duplex else 0,
    }


def get_batches_state(session):
    from core.paper_view import PaperViews
    from core.subjects import math_work_enabled
    with session._lock:
        paper = ((session.project.get('settings') or {}).get('paper')
                 or (getattr(session, 'equipment', None) or {}).get('paper') or [210,297])
        views = PaperViews(session.project, paper)
        batches = session.project.get('batches', [])
        submissions = session.project.get('submissions', [])
        runs = session.project.get('runs', [])
        run_index_map = {id(r): idx for idx, r in enumerate(runs)}
        batch_rows = []
        for batch in batches:
            bid = batch['id']
            latest = latest_runs(session.project, bid)
            subs = []
            sheet_no = 0
            for idx, sub in enumerate(submissions):
                if sub.get('batch_id') != bid:
                    continue
                sheet_no += 1
                run = latest.get(idx)
                results = run.get('results', []) if run else []
                issues = sum(1 for r in results if review_issue(r))
                correct = sum(1 for r in results if r.get('verdict') == 'correct')
                subs.append({
                    'index': idx,
                    'sheet_no': sheet_no,
                    'sheet_id': sub.get('id', ''),
                    'name': sub.get('name', f'原纸 {sheet_no:03d}'),
                    'page_count': len(sub.get('pages', [])),
                    'paper_check': any(p.get('hanvon_paper_check') for p in sub.get('pages', []) if isinstance(p, dict)),
                    'paper_warning': views.warning(run,views.planes(run)) if run else '',
                    'mapping': list(sub.get('mapping', [])),
                    'excluded': bool(sub.get('excluded', False)),
                    'student_id': sub.get('student_id') or '',
                    'student_name': sub.get('student_name') or '',
                    'student_match_status': sub.get('student_match_status') or '',
                    'student_binding_locked': bool(pairing_locked(sub)),
                    'teacher_scored': bool(sub.get('teacher_scored')),
                    'graded': bool(run and results),
                    'run_index': run_index_map.get(id(run)) if run else None,
                    'issue_count': issues,
                    'correct_count': correct,
                    'total_count': len(results),
                })
            batch_rows.append({
                'id': bid,
                'name': batch.get('name', '未命名批次'),
                'duplex': bool(batch.get('duplex', False)),
                'reverse_scan': bool(batch.get('reverse_scan', False)),
                'classroom': batch.get('classroom'),
                'absent_student_ids': list(batch.get('absent_student_ids', [])),
                'submissions': subs,
            })
        return {
            'blank_count': len(session.project.get('blank', [])),
            'local_omr': bool(session.project.get('questions')) and all(q.get('omr_boxes') for q in session.project['questions']),
            'math_work': math_work_enabled(session.project) and any(
                q.get('layout_source') == 'math_problem' for q in session.project.get('questions', [])),
            'questions_ready': bool(session.project.get('questions')) and all(q.get('confirmed') for q in session.project.get('questions', [])),
            'layout_approved': layout_is_approved(session.project, session.project.get('questions', [])) if session.project.get('questions') and session.project.get('blank') else False,
            'pending': _pending_snapshot(session),
            'batches': batch_rows,
        }


def save_template(session,path):
    from core.project_store import new_project,write_project
    if not path or not path.endswith('.gradedesk.json') or Path(path).exists():
        raise ValueError('请使用新的 .gradedesk.json 文件名。')
    with session._lock:
        if _student_card(session.project):
            raise ValueError('学生卡可能保留姓名和填涂，不能另存为空白模板。请用保存或另存为保留本次作业。')
        if not session.project.get('card_mode') or not layout_is_approved(session.project):
            raise ValueError('请先在第 2 步确认题框。')
        if session.project.get('teacher_answer_source'):raise ValueError('请使用空白卡保存模板。')
        data=new_project()
        for k in ('blank','questions','teacher_layout_approval','card_mode','subject'):
            if k in session.project:data[k]=copy.deepcopy(session.project[k])
        data['settings']={'paper':session.project.get('settings',{}).get('paper') or session.equipment['paper']}
        data['card_template']=True
        for q in data['questions']:
            q.update(answer='',confirmed=False,needs_context=True)
            for k in ('accepted_answers','rubric','context_note','teacher_fill_levels'):q.pop(k,None)
        write_project(path,data)
    return {'ok':True}

_FEEDER_HINT='请把纸张全部放入输稿器后重试；只扫描一张请点「稿台单面扫描」。'
_NO_PAPER_KEYS=('没有纸','无纸','缺纸','没有文稿','未检测到文稿','不在纸道','no paper','no document','empty',
                '扫描没有产生可用页面','扫描页为空','驱动返回的扫描页为空','纸道')


def _scan_failure(exc,scan_mode):
    from core.scan_control import ScanStopped
    from core.hanvon_webscan import RecoveryError
    if isinstance(exc,(RecoveryError,ScanStopped)):return ValueError(str(exc))
    text=str(exc).strip().rstrip('。！!') or '扫描未完成'
    if scan_mode in ('feeder','feeder_duplex'):
        hint=f'。{_FEEDER_HINT}' if any(key in text for key in _NO_PAPER_KEYS) else '。'
        return ValueError(f'输稿器扫描失败：{text}{hint}')
    if scan_mode=='flatbed':
        return ValueError(f'稿台扫描失败：{text}。')
    return ValueError(text)


@dataclass
class _ScanRequest:
    scan_id: str | None
    folder: Path | None = None


_scan_request = ContextVar('scan_request', default=None)


def run_scan_request(scan_id,fn):
    """Retain WebScan recovery files until the calling import/preview succeeds."""
    import shutil
    job=_ScanRequest(scan_id)
    token=_scan_request.set(job)
    try:
        result=fn()
    except Exception as exc:
        if job.folder:
            from core.hanvon_webscan import recovery_error
            from server.session import ProjectConflictError
            if isinstance(exc,ProjectConflictError):
                raise ProjectConflictError(str(recovery_error(job.folder,exc,completed=True)),code=exc.code) from exc
            if isinstance(exc,(ValueError,OSError)):
                raise recovery_error(job.folder,exc,completed=True) from exc
        raise
    else:
        if job.folder:shutil.rmtree(job.folder,ignore_errors=True)
        return result
    finally:
        _scan_request.reset(token)


def capture(session,paper,duplex,scan_mode=None,*,hanvon_batch_driver=None,auto_card_side=False,
            check_card_faces=False, on_pages=None, cancel_event=None, naps2_folder=None):
    import sys
    import threading
    from core.scan_capture import capture_scan, normalize_scan_mode
    from core.scan_control import ScanStopped
    mode=normalize_scan_mode(scan_mode,duplex)
    profile=str(session.local_preferences.devices.get('scanner_profile','') or '')
    caps=session._scan_capabilities(profile) if hasattr(session, '_scan_capabilities') else None
    if caps and mode in ('flatbed','feeder','feeder_duplex') and not caps.get(mode):
        names={'flatbed':'稿台','feeder':'输稿器单面','feeder_duplex':'输稿器双面'}
        raise ValueError(f'当前扫描仪不支持{names[mode]}扫描，请改用设备支持的方式。')
    job=_scan_request.get()
    with session._lock:
        if getattr(session,'scan_stop',None):raise ValueError('扫描仪正忙。')
        settings=dict(session.local_preferences.devices)
        if naps2_folder is not None:
            settings['_naps2_live_folder']=naps2_folder
        if auto_card_side:
            from core.hanvon_webscan import DRIVER_UI, PROFILE
            if (sys.platform != 'win32' or settings.get('scanner_profile') not in (PROFILE, DRIVER_UI)
                    or not duplex or mode != 'feeder_duplex'):
                raise ValueError('自动选正面仅支持 Windows 汉王 WebScan 双面采集。')
        event=session.scan_stop=cancel_event if cancel_event is not None else threading.Event()
        event.scan_id=job.scan_id if job else None
        event.defer_webscan_cleanup=True
        session.scan_message='正在连接扫描仪…'
    try:
        progress=lambda msg:setattr(session,'scan_message',msg)
        def scan_notify(pages):
            session.scan_message=f'已扫描 {len(pages)} 面'
            if on_pages:
                on_pages(pages)
        settings['_notify_pages']=scan_notify
        if sys.platform == 'darwin':
            from core.mac_scanner import profile_value, scan_pages
            if not profile_value(settings.get('scanner_profile')).strip():
                raise ValueError('请先在设备设置里选择 macOS 扫描仪，或导入已扫描的 PDF / 图片。')
            settings['scan_unit']='flatbed' if mode=='flatbed' else 'feeder'
            pages=scan_pages(settings['scanner_profile'],paper,duplex,progress,event,settings=settings)
        else:
            # 接受旧版 hanvon_batch_driver 参数，始终使用免窗口 WebScan。
            pages=capture_scan(settings,paper,progress,duplex,event,scan_mode=mode)
            if auto_card_side:
                from core.card_side import select_printed_sides
                pages=select_printed_sides(pages,progress,event)
        if check_card_faces:
            from core.card_side import check_single_sides
            pages=check_single_sides(pages,progress,event)
    except Exception as exc:
        failure=ScanStopped() if event.is_set() and not isinstance(exc,ScanStopped) else exc
        if naps2_folder is not None and isinstance(failure,ScanStopped):
            failure=ScanStopped('已停止扫描，已发出的批改请求仍可能计费。')
        if folder:=getattr(event,'webscan_folder',None):
            from core.hanvon_webscan import recovery_error
            failure=recovery_error(folder,failure)
        raise _scan_failure(failure,mode) from exc
    finally:
        with session._lock:
            session.scan_stop=None
            session.scan_message=''
    # Drivers can still return valid pages after a stop, even during PDF decoding.
    folder=getattr(event,'webscan_folder',None)
    if event.is_set():
        from core.hanvon_webscan import recovery_error
        if naps2_folder is not None:
            raise ValueError('已停止扫描，已发出的批改请求仍可能计费。')
        failure=recovery_error(folder,ScanStopped()) if folder else ScanStopped()
        raise ValueError(str(failure))
    if folder:
        if job:job.folder=folder
        else:
            import shutil
            shutil.rmtree(folder,ignore_errors=True)
    return pages

def _student_files(paths):
    """PDF 单独成组，连续选择的散页图片按一叠处理。"""
    files = []
    images = []
    for raw in paths:
        target = Path(raw).expanduser()
        if not target.is_file():
            raise FileNotFoundError(f'找不到文件：{target}')
        loaded = load_pages(str(target))
        if target.suffix.lower() == '.pdf':
            if images:
                files.append(('散页图片', images))
                images = []
            files.append((target.name, loaded))
        else:
            images.extend(loaded)
    if images:
        files.append(('散页图片', images))
    return files


def import_pending_pages(session, *, side: str, paths: list[str], is_photos: bool = False, scan=False, scan_mode=None,
                         hanvon_batch_driver=False,
                         name: str | None = None, class_id: str | None = None, booklet_pages: str | None = None):
    from server.session import ProjectConflictError
    if side not in ('fronts', 'backs', 'duplex'):
        raise ValueError('不支持的导入面参数。')
    if not paths and not scan:
        raise ValueError('请至少选择一个文件。')
    from core.scan_staging import ScanStaging
    with session.project_operation() as (target_project, target_gen, target_pid, _op_token), ScanStaging(enabled=scan) as stage:
        with session._lock:
            blank_count = len(session.project.get('blank', []))
            if blank_count<1:
                raise ValueError('请先在第 1 步导入试题模板。')
            if side in ('backs', 'duplex') and blank_count != 2 and not (blank_count > 2 and scan and side == 'duplex'):
                raise ValueError('分开导入正背面和双面交替导入只适用于 2 页模板。')
            paper = session.project.setdefault('settings', {}).get('paper') or session.equipment['paper']
            draft = session.project.get('pending_scan') or {}
            if blank_count > 2 and any(draft.get(key) for key in ('fronts', 'backs')):
                raise ValueError('请先处理已有的正背面扫描草稿。')
            if blank_count > 2:
                from core.long_work import parse_mapping
                mapping = parse_mapping((booklet_pages or '').strip() or f'1-{blank_count}', blank_count)
                if side == 'duplex' and len(mapping) % 2:
                    raise ValueError('双面连续扫描每份须有偶数面。奇数页请用单面扫描或导入已整理的 PDF。')
            batch_name = (name or '').strip() or draft.get('name') or ('批次' + time.strftime('%m%d_%H%M'))
            cid = class_id if class_id is not None else draft.get('class_id', session.local_preferences.working_class_id() or '')
            classroom = None
            if blank_count > 2 and cid:
                classroom = next((c for c in session.class_register.list(include_archived=False) if c['id'] == cid), None)
                if classroom is None:
                    raise ValueError('所选班级不存在或已归档，请重新选择班级。')
        if scan:
            scanned = capture(session, paper, side == 'duplex', scan_mode=scan_mode,
                              hanvon_batch_driver=hanvon_batch_driver, on_pages=stage.push)
            files = [('扫描件', stage.finish(scanned))]
        elif is_photos:
            ordered = photo_order(paths)
            files = [('照片', read_photos(ordered, paper))]
        else:
            files = _student_files(paths)
        if side == 'duplex':
            for label, group in files:
                if len(group) % 2:
                    raise ValueError(f'{label} 有 {len(group)} 页。每个文件都需正背交替并保留空白背面，页数应为偶数。')
        pages = [page for _, group in files for page in group]
        if not pages:
            raise ValueError('所选文件中没有可导入的页面。')

        with session._lock:
            if not _same_project_target(session, target_project, target_gen, target_pid) or len(session.project['blank']) != blank_count:
                raise ProjectConflictError('项目已切换，学生卷导入结果未写入当前项目。')
            if blank_count>2:
                from core.long_work import split_books
                batch,subs=split_books(files, mapping, blank_count, batch_name)
                if classroom:
                    batch['classroom'] = {'id': classroom['id'], 'name': classroom['name']}
                _install_import(session,batches=[*session.project.get('batches',[]),batch],
                                submissions=[*session.project.get('submissions',[]),*subs])
                return {'batch_id': batch['id'], 'count': len(subs),
                        'batches': get_batches_state(session), 'state': session.state_summary()}
            current = session.project.get('pending_scan') or {}
            pending = dict(current,fronts=list(current.get('fronts',[])),backs=list(current.get('backs',[])),
                           reverse=bool(current.get('reverse')))
            if side == 'duplex':
                append_duplex_pdf(pending, pages)
            else:
                append_scan_pages(pending[side], pages)
            pending.update(name=batch_name, class_id=cid)
            _install_import(session,pending_scan=pending)
        return {'batches': get_batches_state(session), 'state': session.state_summary()}


def _install_import(session, **fields):
    """Only publish references to staged scans after the manifest is written."""
    project = session.project
    old,dirty = project.copy(),session.dirty
    try:
        if 'batches' in fields:
            project.pop('pending_scan',None)
        project.update(fields)
        _checkpoint(session)
    except Exception:
        project.clear()
        project.update(old)
        session.dirty = dirty
        raise


def update_pending_options(session, *, name: str | None = None, class_id: str | None = None, reverse: bool | None = None):
    with session._lock:
        pending = session.project.setdefault(
            'pending_scan',
            {
                'fronts': [],
                'backs': [],
                'reverse': False,
                'name': '批次' + time.strftime('%m%d_%H%M'),
                'class_id': session.local_preferences.working_class_id() or '',
            },
        )
        if name is not None:
            pending['name'] = str(name).strip() or pending.get('name', '批次')
        if class_id is not None:
            pending['class_id'] = str(class_id)
        if reverse is not None:
            pending['reverse'] = bool(reverse)
        _checkpoint(session)
        return {'batches': get_batches_state(session), 'state': session.state_summary()}


def edit_pending_item(session, *, side: str, row: int, action: str, target_row: int | None = None):
    if side not in ('fronts', 'backs'):
        raise ValueError('无效的扫描面。')
    with session._lock:
        pending = session.project.get('pending_scan')
        if not pending:
            raise ValueError('当前没有待配对的扫描草稿。')
        duplex = len(session.project.get('blank', [])) == 2
        cols = pairing_columns(pending.get('fronts', []), pending.get('backs', []) if duplex else [], bool(pending.get('reverse', False)))
        column = cols[1 if side == 'backs' else 0]
        if not (0 <= row < len(column)) or column[row] is None:
            raise ValueError('所选位置没有页面。')
        if action == 'remove':
            edit_pairing_page(pending, side, row)
        elif action == 'rotate':
            old = column[row]
            rotated = dict(encode(decode(old)[::-1, ::-1].copy(), old['name']), pdf_mm=old.get('pdf_mm'))
            edit_pairing_page(pending, side, row, replacement=rotated)
        elif action == 'move' and target_row is not None:
            if not (0 <= target_row < len(column)):
                raise ValueError('目标行超出范围。')
            edit_pairing_page(pending, side, row, target=target_row)
        else:
            raise ValueError('不支持的编辑操作。')
        _checkpoint(session)
        return {'batches': get_batches_state(session), 'state': session.state_summary()}


def clear_pending_scan(session):
    with session._lock:
        session.project.pop('pending_scan', None)
        _checkpoint(session)
        return {'batches': get_batches_state(session), 'state': session.state_summary()}


def commit_pending_batch(session, *, name: str | None = None, class_id: str | None = None):
    with session._lock:
        if len(session.project.get('blank', [])) > 2:
            raise ValueError('多页作业按整册直接导入，请使用多页导入。')
        pending = session.project.get('pending_scan')
        if not pending:
            raise ValueError('当前没有待提交的学生卷。')
        duplex = len(session.project.get('blank', [])) == 2
        batch_name = (name or pending.get('name') or ('批次' + time.strftime('%m%d_%H%M'))).strip()
        cid = class_id if class_id is not None else pending.get('class_id', '')
        classroom = None
        if cid:
            classroom = next((c for c in session.class_register.list(include_archived=False) if c['id'] == cid), None)
            if classroom is None:
                raise ValueError('所选班级不存在或已归档，请重新选择班级。')
        subs = pair_pages(pending.get('fronts', []), pending.get('backs', []) if duplex else None, bool(pending.get('reverse', False)))
        paper = session.project.setdefault('settings', {}).get('paper') or session.equipment['paper']
        ratio_warning = any(not paper_ok(p, paper) for s in subs for p in s['pages'])
        bid = uuid.uuid4().hex
        for s in subs:
            s.update(batch_id=bid, name=batch_name + ' / ' + s['name'], paper_confirmed=True)
        batch = {
            'id': bid,
            'name': batch_name,
            'reverse_scan': bool(pending.get('reverse', False)),
            'count': len(subs),
            'duplex': duplex,
        }
        if classroom:
            batch['classroom'] = {'id': classroom['id'], 'name': classroom['name']}
        session.project.setdefault('submissions', []).extend(subs)
        session.project.setdefault('batches', []).append(batch)
        session.project.pop('pending_scan', None)
        _checkpoint(session)
        return {
            'batch_id': bid,
            'count': len(subs),
            'ratio_warning': ratio_warning,
            'batches': get_batches_state(session),
            'state': session.state_summary(),
        }


def set_batch_classroom(session, batch_id: str, class_id: str):
    with session._lock:
        session._ensure_no_active_project_task('切换批次班级')
        batch = next((b for b in session.project.get('batches', []) if b['id'] == batch_id), None)
        if batch is None:
            raise FileNotFoundError('找不到对应批次。')
        selected = None
        if class_id:
            selected = next((c for c in session.class_register.list(include_archived=False) if c['id'] == class_id), None)
            if selected is None:
                raise ValueError('找不到所选班级或该班级已归档。')
        restored, rollback = switch_class(session.project, batch, selected)
        try:
            _checkpoint(session)
        except OSError:
            rollback()
            raise
        return {'restored': restored, 'batches': get_batches_state(session), 'state': session.state_summary()}


def toggle_submission_excluded(session, batch_id: str, sub_index: int, excluded: bool):
    with session._lock:
        session._ensure_no_active_project_task('移除或恢复作业')
        subs = session.project.get('submissions', [])
        if not (0 <= sub_index < len(subs)) or subs[sub_index].get('batch_id') != batch_id:
            raise FileNotFoundError('找不到对应学生作业。')
        subs[sub_index]['excluded'] = bool(excluded)
        _checkpoint(session)
        return {'batches': get_batches_state(session), 'state': session.state_summary()}


def save_batch_pairing(session, batch_id: str, *, assignments: dict[str, str],
                       absent_student_ids: list[str] | None, partial: bool = False):
    with session._lock:
        batch = next((b for b in session.project.get('batches', []) if b['id'] == batch_id), None)
        if batch is None:
            raise FileNotFoundError('找不到对应批次。')
        room_ref = batch.get('classroom')
        if not room_ref:
            raise ValueError('请先为本批次关联班级。')
        classroom = next((c for c in session.class_register.list(include_archived=True) if c['id'] == room_ref['id']), None)
        if classroom is None:
            raise ValueError('本机找不到该班级的花名册。')
        students = {s['id']: s for s in classroom['students']}
        entries = [(i, s) for i, s in enumerate(session.project.get('submissions', []))
                   if s.get('batch_id') == batch_id and not s.get('excluded')]
        # PATCH 只修改指定卷，空值表示主动解除。旧版 POST 仍按整批替换。
        chosen = {int(k): str(v) for k, v in assignments.items() if partial or str(v)}
        if not chosen.keys() <= {i for i, _ in entries} or (partial and len(chosen) != len(assignments)):
            raise ValueError('本批次的作业已变化，请刷新后重新核对名单。')
        if partial and absent_student_ids is None:
            missing = set(batch.get('absent_student_ids') or []) - set(chosen.values())
        else:
            missing = set(absent_student_ids or [])
        # 先用保存后的完整名单校验重复，再只写入教师选择的卷。
        assigned_ids = [sid for i, sub in entries
                        if (sid := chosen.get(i, sub.get('student_id') if partial else None))]
        if (len(assigned_ids) != len(set(assigned_ids))
                or not set(assigned_ids).issubset(students)
                or not missing.issubset(students)
                or set(assigned_ids).intersection(missing)):
            raise ValueError('有重复配对或配到了缺交学生，请核对。')

        targets = [(i, sub) for i, sub in entries if not partial or i in chosen]
        before = [(sub, {k: sub[k] for k in PAIR_FIELDS if k in sub}) for _, sub in targets]
        old_absent = batch.get('absent_student_ids')
        for i, sub in targets:
            sid = chosen.get(i)
            # Saving one header must not mark other unread papers as manually skipped.
            if not sid and not sub.get('student_id'):
                continue
            if sid:
                sub.update(
                    student_id=sid,
                    student_name=students[sid]['name'],
                    student_binding_locked=True,
                    student_match_status='confirmed',
                )
            else:
                sub.pop('student_id', None)
                sub.pop('student_name', None)
                sub.update(student_binding_locked=True, student_match_status='skipped')
            sub.pop('student_candidates', None)
        batch['absent_student_ids'] = sorted(missing)
        try:
            _checkpoint(session)
        except Exception:
            # 不能让下一次后台批改保存时顺带写入失败的配对。
            for sub, values in before:
                for key in PAIR_FIELDS:
                    sub.pop(key, None)
                sub.update(values)
            if old_absent is None:
                batch.pop('absent_student_ids', None)
            else:
                batch['absent_student_ids'] = old_absent
            raise
        return {'batches': get_batches_state(session), 'state': session.state_summary()}


def start_auto_pair_task(session, tasks, batch_id: str, *, online: bool = False, refresh_unlocked: bool = False):
    if online:
        raise ValueError('联网识卷头已改为 AI 重读，请先预览实际卷头并同意本次发送。')
    with session._lock:
        batch = next((b for b in session.project.get('batches', []) if b['id'] == batch_id), None)
        if batch is None:
            raise FileNotFoundError('找不到对应批次。')
        room_ref = batch.get('classroom')
        if not room_ref:
            raise ValueError('请先为本批次选择班级。')
        classroom = next((c for c in session.class_register.list(include_archived=True) if c['id'] == room_ref['id']), None)
        if classroom is None or not classroom.get('students'):
            raise ValueError('所选班级名单为空，请先导入学生名单。')
        entries = [(i, s) for i, s in roster_entries(session.project, batch_id)
                   if not pairing_locked(s) and (refresh_unlocked or not s.get('student_id'))]
        if not entries:
            raise ValueError('本批次没有待自动配对的试卷。')
        template = copy.deepcopy(session.project['blank'][0]) if session.project.get('blank') else None
        questions = copy.deepcopy(session.project.get('questions', []))
        latest = latest_runs(session.project, batch_id)
        aligned = {}
        for i, _ in entries:
            run = latest.get(i, {})
            if run.get('coordinate_space') == 'template' and not run.get('registrations', {}).get('1', {}).get('print_frame'):
                aligned[i] = run.get('review_pages', {}).get('1')
            else:
                aligned[i] = None
        frozen = [(i, {**copy.deepcopy(sub), 'mapping': tuple(sub['mapping']), 'pages': tuple(sub['pages'])}) for i, sub in entries]
        selected_ids = {i for i, _ in entries}
        reserved = {s['student_id'] for i, s in roster_entries(session.project, batch_id)
                    if i not in selected_ids and s.get('student_id')}
        students = copy.deepcopy(classroom['students'])
        target_project = session.project
        target_gen = session.project_generation
        target_pid = project_id(session.project)

    def work(report, cancel):
        report(f'正在本机离线识别 {len(frozen)} 份卷头…', 0.2)
        data = read_headers(frozen, template, questions, aligned, students=students, reserved=reserved)
        if cancel.is_set():
            return None
        with session._lock:
            if not _same_project_target(session, target_project, target_gen, target_pid):
                cancel.set()
                return {'discarded': True, 'reason': '项目已切换，旧卷头识别结果未写入当前项目。'}
            current_batch = next((b for b in session.project.get('batches', []) if b['id'] == batch_id), None)
            if current_batch is None:
                return {'matched': 0, 'total': 0}
            results = apply_roster_results(
                session.project, current_batch, classroom,
                {i: item[0] for i, item in data.items()},
                refresh_unlocked=refresh_unlocked,
            )
            _checkpoint(session)
            matched = sum(1 for row in results.values() if row.get('status') == 'matched')
            return {'matched': matched, 'total': len(results)}

    return _submit_project_task(session, tasks, 'auto_pair', work)


LAYOUT_ENGINE_VERSION = 86


def _can_adopt_scan_layout(project, approved):
    """仅接纳已确认的单面新作业和漏存布局版本的同版边扫边批结果。"""
    if 'layout_engine_version' in project or not approved or len(project['blank']) != 1:
        return False
    runs = [r for r in project['runs'] if not r.get('comparison_only') and r.get('revision') == project['revision']]
    if not runs:
        return not project['runs'] and not project.get('calibrations')
    # 漏标记的预览版使用 122 流程。不能仅凭文件格式或模板已确认推定旧批注可沿用。
    return all(r.get('pipeline_version') == 122 and r.get('coordinate_space') == 'template'
               and (r.get('registrations') or {}).get('1', {}).get('alignment_checked')
               and (r.get('review_pages') or {}).get('1') for r in runs)


def start_grade_task(session, tasks, batch_id: str, *, mode: str = 'fast',
                     submission_index: int | None = None, full: bool = False, preserve_teacher: bool = True,
                     question_id: str | None = None, scan_batch=None, math_audit: bool = False):
    if mode not in MODE_LABELS:
        raise ValueError('无效的批改模式。')
    with session._lock:
        batch = next((b for b in session.project.get('batches', []) if b['id'] == batch_id), None)
        if scan_batch is not None:
            if batch or full or question_id is not None or submission_index is not None:
                raise ValueError('边扫边批只能用于新批次。')
            scan_batch.preflight(session)
            batch = scan_batch.batch
        if batch is None:
            raise FileNotFoundError('找不到对应批次。')
        qs = copy.deepcopy(session.project.get('questions', []))
        trial = submission_index is not None and question_id is None and not full
        trial_questions = copy.deepcopy(qs) if trial else None
        trial_profile = session.model_profile if trial else None
        if not qs:
            raise ValueError('请先在第 2 步生成或添加参考答案。')
        require_card_numbers(qs)
        if any(not q.get('confirmed') for q in qs):
            raise ValueError('还有未确认的参考答案，请先到第 2 步审核确认。')
        templates = copy.deepcopy(card_templates(session.project))
        if not templates:
            raise ValueError('请先在第 1 步导入空白试卷。')
        seed_layout(qs)
        approved = layout_is_approved(session.project, qs)
        if not approved:
            issues = validate_template_layout_before_batch(session.project, templates, qs)
            if issues:
                raise ValueError(f'有 {len(issues)} 道题的书写框需要调整，请先到第 2 步核对并点击「确认全部题框」。')
            approve_layout_signature(session.project)

        needs_version = question_id is None and session.project.get('layout_engine_version', 0) < LAYOUT_ENGINE_VERSION
        migrate = needs_version and not _can_adopt_scan_layout(session.project, approved)
        if scan_batch is not None and migrate:
            raise ValueError('旧版布局需要迁移，请先备份作业并使用普通批改核对原批次，再边扫边批。')
        from core.subjects import apply_rules
        essays = essay_questions(session.project, qs)
        qs = apply_rules(session.project, qs)
        if all(q.get('omr_boxes') for q in qs):
            grader = dict(model='本地 OMR', provider='本地色块识别', _grading_mode=mode,
                          _disable_auto_review=True, _pool_key_count=1, grading_max_workers=4,
                          _meter={'calls': 0, 'tokens': 0})
            reviewer, scope = None, 'issues'
        else:
            grader, reviewer, scope = _build_grade_connections(session, mode)
        if math_audit is True and mode == 'precise' and any(
                q.get('_grading_preset') == '数学 v1.2' and q.get('layout_source') == 'math_problem' for q in qs):
            grader = dict(grader, _math_audit=True)
        if scan_batch is None and needs_version:
            if migrate:
                _invalidate(session)
                session.project['calibrations'] = {}
            session.project['layout_engine_version'] = LAYOUT_ENGINE_VERSION

        if scan_batch is not None:
            requested = []
        elif question_id is not None:
            if full or submission_index is not None or not any(q['id']==question_id for q in qs):
                raise ValueError('请选择有效的单道题。')
            requested=[(i,r,{question_id}) for i,r in latest_runs(session.project,batch_id).items()
                       if not session.project['submissions'][i].get('excluded') and
                       any(v.get('id')==question_id and v.get('answer_stale') for v in r.get('results',()))]
        else:
            requested = list(select_work(
                session.project, batch_id, qs,
                'card' if grader.get('_card_judge') else grader.get('_grading_mode'),
                selected=submission_index, full=full,
            ))
        if not requested and scan_batch is None:
            raise ValueError('所选范围没有需要继续批改的题目。')

        keys = grader.get('_pool_key_count')
        if keys is None:
            profiles = [grader, reviewer] if reviewer else [grader]
            keys = len({(v.get('url'), k) for v in profiles for k in parse_keys(v.get('key'))})
            grader['_pool_key_count'] = keys
        workers = grader.get('grading_max_workers', concurrency(keys, grader.get('parallel_limit', 0)))
        grader['grading_max_workers'] = workers
        if grader.get('_auto_max_calls', True):
            paper_count = sum(1 for s in session.project['submissions'] if s.get('batch_id') == batch_id and not s.get('excluded'))
            grader['max_calls'] = route_batch_budget(
                paper_count,
                len(qs),
                mode=mode,
                has_reviewer=bool(reviewer),
                has_tie_breaker=bool(grader.get('_tie_breaker')),
                disable_review=bool(grader.get('_disable_auto_review')),
            )

        route = [p.get('model') for p in (grader, reviewer, grader.get('_tie_breaker')) if p and p.get('model')]
        if grader.get('_text_grader') and grader['_text_grader'].get('model'):
            route.append('语义判分:' + grader['_text_grader']['model'])
        if grader.get('_adaptive_stage'):
            route.insert(0, '按题型分流')
        if grader.get('_card_judge'):
            route.insert(0, '疑点终审')
        signatures = grading_signatures(grader, reviewer, scope)
        cache_dirty = {'flag': False}
        if full:
            session.project['response_cache'] = {}
            grader['_cache_namespace'] = uuid.uuid4().hex
            grader['_cache_write'] = None
            grader['_cache'] = {}
        else:
            # Unchanged OCR can be reused when only a downstream model changes.
            # Each request key already includes the actual endpoint and payload.
            grader['_cache_namespace'] = f'beta22:{mode}'
            grader['_legacy_cache_namespace'] = f'beta21:{mode}:{",".join(route)}'
            saved_cache = session.project.get('response_cache')
            grader['_cache'] = copy.deepcopy(saved_cache) if isinstance(saved_cache, dict) else {}

        init_request_runtime(grader)

        rev = session.project['revision']
        target_project = session.project
        target_gen = session.project_generation
        target_pid = project_id(session.project)

        if not full:
            def _persist_cache_entry(cache_key, cache_entry):
                with session._lock:
                    if not _same_project_target(session, target_project, target_gen, target_pid):
                        return
                    if session.project.get('revision') != rev:
                        return
                    live_cache = session.project.setdefault('response_cache', {})
                    if cache_entry is None:
                        live_cache.pop(cache_key, None)
                    else:
                        live_cache[cache_key] = copy.deepcopy(cache_entry)
                    cache_dirty['flag'] = True

            grader['_cache_write'] = _persist_cache_entry
        started_q_versions = {q['id']: int(q.get('region_version', 0)) for q in qs}
        started_run_rows = {
            i: {r['id']: copy.deepcopy(r) for r in old.get('results', ()) if r.get('id')}
            for i, old, _ in requested if old
        }
        started_old_runs = {
            i: copy.deepcopy(old) for i, old, _ in requested if old
        }
        latest_prior_rev_runs: dict[int, dict] = {}
        all_subs_live = session.project.get('submissions', ())
        for prev_r in session.project.get('runs', ()):
            if not isinstance(prev_r, dict) or prev_r.get('comparison_only'):
                continue
            s_idx = prev_r.get('submission')
            if not isinstance(s_idx, int) or not (0 <= s_idx < len(all_subs_live)):
                continue
            s_obj = all_subs_live[s_idx]
            if s_obj.get('batch_id') == batch_id and not s_obj.get('excluded') and prev_r.get('revision') != rev:
                latest_prior_rev_runs[s_idx] = copy.deepcopy(prev_r)
        paper = session.project.setdefault('settings', {}).get('paper') or session.equipment['paper']
        subs = list(session.project['submissions']) if scan_batch else copy.deepcopy(session.project['submissions'])
        work_items = [(i, copy.deepcopy(old), targets) for i, old, targets in requested]
        _checkpoint(session)
        if scan_batch:
            scan_batch.bind(session, rev, paper, len(subs))

    def work(report, cancel):
        failures = []
        attempted = resolved = remaining = 0
        completed = failed = 0
        records_buf = []
        trial_records = []
        trial_run = None

        def record_fn(entry):
            records_buf.append(entry)
            if trial:
                trial_records.append(entry)

        def save_partial_run(run_obj, touched_ids: set[str] | None = None):
            nonlocal trial_run
            if scan_batch:
                return scan_batch.save_run(run_obj)
            with session._lock:
                if not _same_project_target(session, target_project, target_gen, target_pid):
                    cancel.set()
                    return False, None
                if session.project.get('revision') != rev:
                    cancel.set()
                    return False, None
                live_qs_by_id = {
                    q['id']: q for q in session.project.get('questions', ()) if q.get('id')
                }
                live_q_versions = {
                    qid: int(q.get('region_version', 0)) for qid, q in live_qs_by_id.items()
                }
                live_paper = (session.project.get('settings') or {}).get('paper') or session.equipment['paper']
                drifted = {
                    qid for qid, started_v in started_q_versions.items()
                    if live_q_versions.get(qid) != started_v
                }
                # Any question created or deleted mid-flight counts as drifted too
                drifted.update(qid for qid in live_q_versions if qid not in started_q_versions)

                runs = session.project.setdefault('runs', [])
                existing = next(
                    (idx for idx in reversed(range(len(runs))) for r in [runs[idx]]
                     if r.get('submission') == run_obj['submission']
                     and r.get('revision') == run_obj['revision']
                     and not r.get('comparison_only')),
                    None,
                )
                prev_run = runs[existing] if existing is not None else None
                check_ids = set(touched_ids) if touched_ids is not None else {
                    r.get('id') for r in run_obj.get('results', ()) if r.get('id')
                }
                if drifted and check_ids and check_ids <= drifted:
                    return False, None

                if prev_run is not None or drifted:
                    live_by_id = {
                        r['id']: copy.deepcopy(r)
                        for r in (prev_run.get('results', ()) if prev_run else ())
                        if r.get('id')
                    }
                    started_by_id = started_run_rows.get(run_obj['submission'], {})
                    new_results = []
                    seen_ids = set()
                    for r in run_obj.get('results', ()):
                        qid = r.get('id')
                        if qid:
                            seen_ids.add(qid)
                        live_row = live_by_id.get(qid)
                        started_row = started_by_id.get(qid)
                        if qid in drifted:
                            kept = copy.deepcopy(live_row) if live_row is not None else copy.deepcopy(r)
                            kept['region_stale'] = True
                            kept['reviewed'] = False
                            kept.pop('auto_approved', None)
                            new_results.append(kept)
                        elif live_row is not None and touched_ids is not None and qid not in touched_ids:
                            # Never overwrite untouched questions with stale task-start snapshots
                            new_results.append(live_row)
                        elif live_row is not None and started_row is not None and live_row != started_row:
                            merged_row = copy.deepcopy(r)
                            r_verdict = r.get('verdict')
                            r_trans = r.get('transcription')
                            r_blank = bool(r.get('is_blank'))
                            live_q = live_qs_by_id.get(qid, {})
                            teacher_edited_verdict = bool(
                                live_row.get('teacher_verdict') and (
                                    not started_row.get('teacher_verdict')
                                    or any(
                                        live_row.get(k) != started_row.get(k)
                                        for k in ('verdict', 'is_blank', 'score_ratio', 'reason')
                                    )
                                )
                            )
                            teacher_edited_transcription = bool(
                                live_row.get('teacher_transcription') and (
                                    not started_row.get('teacher_transcription')
                                    or live_row.get('transcription') != started_row.get('transcription')
                                )
                            )
                            teacher_moved_mark = bool(
                                live_row.get('manual_mark') and (
                                    not started_row.get('manual_mark')
                                    or live_row.get('mark_box') != started_row.get('mark_box')
                                )
                            )
                            if teacher_moved_mark and valid_box(live_row.get('mark_box')):
                                merged_row['mark_box'] = copy.deepcopy(live_row['mark_box'])
                                merged_row['manual_mark'] = True
                                if live_row.get('manual_omr_size'):
                                    merged_row['manual_omr_size'] = True
                                merged_row['mark_region_version'] = live_q_versions.get(qid, 0)
                                merged_row.pop('corner_target', None)
                                merged_row['position_pending'] = False
                                merged_row['geometry_review'] = False
                            if live_row.get('check_style') != started_row.get('check_style') and live_row.get('check_style'):
                                merged_row['check_style'] = live_row['check_style']

                            if teacher_edited_verdict:
                                for k in ('verdict', 'is_blank', 'score_ratio', 'reason', 'teacher_verdict', 'uncertain'):
                                    if k in live_row:
                                        merged_row[k] = copy.deepcopy(live_row[k])
                                    else:
                                        merged_row.pop(k, None)
                                merged_row['verdict_region_version'] = live_q_versions.get(qid, 0)
                                merged_row.pop('model_request_failed', None)
                                merged_row.pop('auto_approved', None)
                                merged_row.pop('transcription_needs_verdict', None)
                                if merged_row.get('is_blank') and not teacher_edited_transcription:
                                    merged_row['transcription'] = ''
                                    merged_row.pop('teacher_transcription', None)
                                    merged_row.pop('transcription_region_version', None)
                                    if not valid_box(merged_row.get('mark_box')) and valid_box(live_row.get('mark_box')):
                                        merged_row['mark_box'] = copy.deepcopy(live_row['mark_box'])
                                        merged_row['position_pending'] = False
                                        merged_row['geometry_review'] = False
                                if teacher_edited_transcription:
                                    merged_row['transcription'] = copy.deepcopy(live_row.get('transcription', ''))
                                    merged_row['teacher_transcription'] = True
                                    merged_row['transcription_region_version'] = live_q_versions.get(qid, 0)
                                reshape_mark_for_verdict(merged_row, r_verdict, live_q, live_paper,
                                                         run=run_obj, questions=live_qs_by_id.values())
                                merged_row['reviewed'] = bool(
                                    merged_row.get('verdict') in DECIDED
                                    and valid_box(merged_row.get('mark_box'))
                                    and not merged_row.get('position_pending')
                                    and not merged_row.get('geometry_review')
                                    and not merged_row.get('region_stale')
                                )
                            elif teacher_edited_transcription:
                                merged_row['transcription'] = copy.deepcopy(live_row.get('transcription', ''))
                                merged_row['teacher_transcription'] = True
                                merged_row['transcription_region_version'] = live_q_versions.get(qid, 0)
                                reconcile_teacher_transcription(
                                    merged_row,
                                    live_q,
                                    live_paper,
                                    run=run_obj,
                                    model_transcription=r_trans,
                                    model_is_blank=r_blank,
                                )
                            elif not merged_row.get('teacher_verdict'):
                                if (merged_row.get('verdict') in DECIDED
                                        and not review_issue(merged_row)
                                        and valid_box(merged_row.get('mark_box'))):
                                    merged_row['reviewed'] = True
                                    merged_row['auto_approved'] = True
                                else:
                                    merged_row['reviewed'] = False
                                    merged_row.pop('auto_approved', None)
                            new_results.append(merged_row)
                        else:
                            new_results.append(r)
                    for qid, live_row in live_by_id.items():
                        if qid not in seen_ids:
                            new_results.append(live_row)
                    if prev_run is not None:
                        keep_audit_ids = set(drifted)
                        if touched_ids is not None:
                            keep_audit_ids.update(qid for qid in live_by_id if qid not in touched_ids)
                        if keep_audit_ids:
                            prev_prim_m = ((prev_run.get('grading_connection') or {}).get('model')) or prev_run.get('model') or ''
                            prev_rev_m = (((prev_run.get('dual_review') or {}).get('reviewer') or {}).get('model')) or prev_run.get('auto_review_model') or ''
                            prev_arb_m = (((prev_run.get('precision_review') or {}).get('model') or {}).get('model')) or ''
                            for audit_field in ('dual_review', 'precision_review'):
                                prev_meta = prev_run.get(audit_field)
                                cur_meta = run_obj.get(audit_field)
                                if not isinstance(prev_meta, dict) and not isinstance(cur_meta, dict):
                                    continue
                                prev_items = (prev_meta or {}).get('items') or {}
                                merged_items = copy.deepcopy((cur_meta or {}).get('items') or {})
                                for qid in keep_audit_ids:
                                    if qid in prev_items:
                                        entry = copy.deepcopy(prev_items[qid])
                                        if audit_field == 'dual_review' and isinstance(entry, dict):
                                            if isinstance(entry.get('first'), dict) and prev_prim_m and not entry['first'].get('read_model'):
                                                entry['first']['read_model'] = prev_prim_m
                                            if isinstance(entry.get('second'), dict) and prev_rev_m and not entry['second'].get('read_model'):
                                                entry['second']['read_model'] = prev_rev_m
                                        elif audit_field == 'precision_review' and isinstance(entry, dict):
                                            if isinstance(entry.get('third'), dict) and prev_arb_m and not entry['third'].get('read_model'):
                                                entry['third']['read_model'] = prev_arb_m
                                        merged_items[qid] = entry
                                if merged_items or isinstance(cur_meta, dict):
                                    run_obj = {
                                        **run_obj,
                                        audit_field: {**(prev_meta or {}), **(cur_meta or {}), 'items': merged_items},
                                    }
                else:
                    new_results = list(run_obj.get('results', ()))
                run_obj = {**run_obj, 'results': new_results}
                enforce_run_review_holds(run_obj)
                new_results = list(run_obj.get('results', ()))
                base_summary = run_obj.get('auto_review_summary') if isinstance(run_obj.get('auto_review_summary'), dict) else {}
                final_summary = {
                    **base_summary,
                    'remaining': sum(bool(review_issue(r)) for r in new_results),
                }
                run_obj = {**run_obj, 'auto_review_summary': final_summary}

                # Invalidate print jobs (confirmed or unconfirmed) for faces whose result changed
                if prev_run is not None:
                    prev_by_id = {
                        r['id']: (
                            r.get('verdict'),
                            bool(r.get('is_blank')),
                            r.get('mark_box'),
                            bool(r.get('manual_mark')),
                            r.get('transcription'),
                            r.get('region_version', 0),
                            bool(r.get('region_stale')),
                        )
                        for r in prev_run.get('results', ())
                        if r.get('id')
                    }
                    changed_faces = set()
                    for r in new_results:
                        qid = r.get('id')
                        sig = (
                            r.get('verdict'),
                            bool(r.get('is_blank')),
                            r.get('mark_box'),
                            bool(r.get('manual_mark')),
                            r.get('transcription'),
                            r.get('region_version', 0),
                            bool(r.get('region_stale')),
                        )
                        if prev_by_id.get(qid) != sig and r.get('page') is not None:
                            changed_faces.add(int(r['page']))
                    if changed_faces:
                        sub_idx = run_obj.get('submission')
                        all_subs = session.project.get('submissions', ())
                        sub_bid = all_subs[sub_idx].get('batch_id') if isinstance(sub_idx, int) and 0 <= sub_idx < len(all_subs) else None
                        if sub_bid:
                            invalidate_print_jobs(
                                session.project,
                                faces=changed_faces,
                                batch_ids={sub_bid},
                                revision=run_obj.get('revision'),
                                reason='批改结果已更新，需重新打印',
                            )

                if existing is not None:
                    runs[existing] = run_obj
                else:
                    runs.append(run_obj)
                if records_buf:
                    session.project.setdefault('records', []).extend(records_buf)
                    records_buf.clear()
                cache_dirty['flag'] = False
                _checkpoint(session)
                if trial:
                    trial_run = run_obj
                return True, final_summary

        def _run_has_unfinished_requests(run_dict: dict) -> bool:
            d_map = ((run_dict.get('dual_review') or {}).get('items')) or {}
            p_map = ((run_dict.get('precision_review') or {}).get('items')) or {}
            is_prec = run_dict.get('grading_mode') == 'precise'
            for row in run_dict.get('results', ()):
                if row.get('teacher_verdict'):
                    continue
                if row.get('model_request_failed'):
                    return True
                qid = row.get('id')
                if is_prec and (d_map.get(qid) or {}).get('state') == 'missing':
                    return True
                if (p_map.get(qid) or {}).get('state') == 'missing':
                    return True
            return False

        def process(item):
            ordinal, (idx, old, targets) = item
            if cancel.is_set():
                return idx, None, RuntimeError('批改任务已取消')
            if request_stopped(grader):
                return idx, None, SpendingStop(
                    (grader.get('_meter') or {}).get('stop_reason')
                    or '达到本次请求次数或 Token 预算上限，已停止新的付费调用。'
                )
            label = subs[idx]['name']
            announce = lambda msg: report(f'第 {ordinal}/{len(work_items)} 份 · {label}：{msg}', completed / max(1, len(work_items)))
            if scan_batch:
                announce = lambda msg: scan_batch.progress(report, ordinal, msg)
            local = {**grader}
            try:
                if local.get('_math_audit') and preserve_teacher and old:
                    from core.regrade import math_audit_exclusions
                    local['_math_audit_skip'] = math_audit_exclusions(old, qs)
                prepared = None
                local_fixed = 0
                local_held = 0
                stale_ids: set[str] = set()
                if question_id:
                    side=next(q['page'] for q in qs if q['id']==question_id)
                    stored=old.get('review_pages',{}).get(str(side))
                    reg=old.get('registrations',{}).get(str(side),{})
                    if stored and reg.get('alignment_checked') and not reg.get('print_frame'):
                        prepared={side:(stored,reg.copy())}
                elif targets is not None and old:
                    stale_ids = {r['id'] for r in old.get('results', ()) if r.get('region_stale')}
                    replayable = targets - stale_ids
                    replayed = replay_scores(old, qs, replayable, paper) if replayable else set()
                    targets = targets - replayed
                    if replayed and not targets:
                        local_held = hold_unsupported_essays(old, essays, replayed, replayed=True)
                        saved, final_summary = save_partial_run(old, touched_ids=set(replayed))
                        if not saved:
                            return idx, None, RuntimeError('项目已切换、修订已变更或题框在批改期间已调整，本份结果未写入。')
                        return idx, {
                            'attempted': len(replayed),
                            'resolved': len(replayed) - local_held,
                            'remaining': final_summary['remaining'],
                            'partial_run': _run_has_unfinished_requests(old),
                        }, None
                    historical = needs_saved_choice_check(old, qs)
                    before_recheck = {
                        r['id']: copy.deepcopy(r) for r in old.get('results', ()) if r.get('id')
                    }
                    saved_stale_rows = {
                        i: copy.deepcopy(r) for i, r in enumerate(old.get('results', ())) if r.get('id') in stale_ids
                    }
                    checked = recheck_saved_choices(old, qs, templates, paper)
                    if saved_stale_rows:
                        for row_idx, prev_row in saved_stale_rows.items():
                            old['results'][row_idx] = prev_row
                    rechecked_ids = {
                        r['id'] for r in old.get('results', ())
                        if r.get('id') and r.get('id') not in stale_ids and r != before_recheck.get(r['id'])
                    }
                    if old.get('model_route') == route and (targets - stale_ids):
                        rem = targets - stale_ids
                        replayed2 = replay_scores(old, qs, rem, paper)
                        replayed2.update(replay_spelling(old, qs, rem - replayed2, paper))
                        replayed |= replayed2
                    local_fixed = checked + len(replayed)
                    local_touched = set(replayed) | rechecked_ids
                    final_summary = None
                    if local_fixed or historical:
                        targets = retry_ids(old, qs, subs[idx].get('mapping', ())) - replayed
                        local_held = hold_unsupported_essays(old, essays, replayed, replayed=True)
                        saved, final_summary = save_partial_run(
                            {**old, 'revision': rev, 'submission': idx},
                            touched_ids=local_touched,
                        )
                        if not saved:
                            return idx, None, RuntimeError('项目已切换、修订已变更或题框在批改期间已调整，本份结果未写入。')
                    if not targets:
                        rem_count = (
                            final_summary['remaining']
                            if final_summary is not None
                            else sum(bool(review_issue(r)) for r in old['results'])
                        )
                        return idx, {
                            'attempted': local_fixed,
                            'resolved': local_fixed - local_held,
                            'remaining': rem_count,
                            'partial_run': _run_has_unfinished_requests(old),
                        }, None
                    sides = {q['page'] for q in qs if q['id'] in targets}
                    stored = old.get('review_pages', {})
                    regs = old.get('registrations', {})
                    if all(str(side) in stored and regs.get(str(side), {}).get('alignment_checked')
                           and not regs[str(side)].get('print_frame') for side in sides):
                        prepared = {side: (stored[str(side)], regs[str(side)].copy()) for side in sides}
                    else:
                        targets = None

                resume_initial = None
                if not question_id and reviewer and not local.get('_card_judge') and old and targets and prepared is not None:
                    resume_initial = resume_review_input(old, targets, local, signatures)
                raw_result = grade_with_review(
                    local, qs, templates, subs[idx], paper, record_fn, announce,
                    reviewer=reviewer, scope=scope, only_ids=targets, prepared=prepared,
                    resume_initial=resume_initial,
                )
                if resume_initial and resume_initial.get('dual_review') and not local_fixed:
                    def state(run, field, qid):
                        return ((run.get(field) or {}).get('items') or {}).get(qid, {}).get('state')

                    advanced = any(
                        state(raw_result, field, qid) != state(old, field, qid)
                        for qid in targets for field in ('dual_review', 'precision_review')
                    )
                    if not advanced:
                        if request_stopped(grader):
                            return idx, None, SpendingStop(
                                (grader.get('_meter') or {}).get('stop_reason')
                                or '达到本次请求次数或 Token 预算上限，已停止新的付费调用。'
                            )
                        err_msg = (
                            (raw_result.get('dual_review') or {}).get('error')
                            or (raw_result.get('precision_review') or {}).get('error')
                            or (raw_result.get('auto_review_summary') or {}).get('error')
                            or '独立复判请求未完成，请检查模型配置或网络后重试。'
                        )
                        return idx, None, RuntimeError(err_msg)
                else:
                    fresh_rows = [
                        r for r in raw_result.get('results', ())
                        if targets is None or r.get('id') in targets
                    ]
                    if (not fresh_rows or all(r.get('model_request_failed') for r in fresh_rows)) and local_fixed == 0:
                        if request_stopped(grader):
                            return idx, None, SpendingStop(
                                (grader.get('_meter') or {}).get('stop_reason')
                                or '达到本次请求次数或 Token 预算上限，本份作业尚未开始识别。'
                            )
                        reason = next((r['reason'] for r in fresh_rows if r.get('reason')), None)
                        return idx, None, RuntimeError(reason or '模型请求未完成，未取得有效识别结果。')

                if question_id and {v.get('id') for v in raw_result.get('results',())}!={question_id}:
                    raise ValueError('未获得本题独立判分，保留原记录。')
                # Stamp before merging so untouched questions retain their own route.
                for first in raw_result.get('original_results', ()):
                    first['initial_signature'] = signatures[0]
                for item in ((raw_result.get('dual_review') or {}).get('items') or {}).values():
                    item['review_signature'] = signatures[1]
                raw_result.setdefault('auto_review_summary',{'attempted':len(raw_result.get('results',[])), 'resolved':0})
                result = merge_results(old, raw_result, targets, qs, paper, preserve_teacher=preserve_teacher)
                q_versions = {q['id']: q.get('region_version', 0) for q in qs}
                refreshed_ids = set(targets) if targets is not None else {r['id'] for r in result.get('results', [])}
                for r in result.get('results', []):
                    if r.get('id') in refreshed_ids:
                        r.pop('region_stale', None)
                        r.pop('answer_stale', None)
                        if r['id'] in q_versions:
                            r['region_version'] = q_versions[r['id']]
                if targets is not None and old:
                    result['auto_review_summary']['attempted'] += local_fixed
                    result['auto_review_summary']['resolved'] += local_fixed - local_held
                hold_unsupported_essays(result, essays, refreshed_ids)
                dual_items = ((result.get('dual_review') or {}).get('items')) or {}
                prec_items = ((result.get('precision_review') or {}).get('items')) or {}
                for r in result.get('results', []):
                    qid = r.get('id')
                    d_state = (dual_items.get(qid) or {}).get('state')
                    p_state = (prec_items.get(qid) or {}).get('state')
                    if ((mode == 'precise' and d_state == 'missing') or p_state == 'missing') and not r.get('teacher_verdict'):
                        r['verdict'] = 'needs_review'
                        r['reviewed'] = False
                        r.pop('auto_approved', None)
                        if not r.get('reason') or '未完成' not in str(r.get('reason')):
                            r['reason'] = '精确批改独立复判或仲裁未完成，请教师复核或提高限额后继续批改'
                        continue
                    if (
                        not r.get('reviewed')
                        and r.get('verdict') in DECIDED
                        and not review_issue(r)
                        and not row_incomplete_review_reason(result, r)
                        and valid_box(r.get('mark_box'))
                        and not r.get('model_request_failed')
                        and d_state != 'missing'
                        and (d_state not in ('conflict', 'uncertain') or p_state == 'resolved')
                        and p_state not in ('missing', 'conflict', 'uncertain')
                    ):
                        r['reviewed'] = True
                        r['auto_approved'] = True
                if isinstance(result.get('auto_review_summary'), dict):
                    result['auto_review_summary']['remaining'] = sum(
                        bool(review_issue(r)) for r in result.get('results', [])
                    )
                run_obj = {
                    **result,
                    'model_route': route,
                    'submission': idx,
                    'model': grader['model'],
                    'provider': grader['provider'],
                    'revision': rev,
                    'time': time.strftime('%Y-%m-%d %H:%M:%S'),
                }
                saved, final_summary = save_partial_run(run_obj, touched_ids=refreshed_ids)
                if not saved:
                    return idx, None, RuntimeError('项目已切换、修订已变更或题框在批改期间已调整，本份结果未写入。')
                final_summary = {
                    **final_summary,
                    'partial_run': _run_has_unfinished_requests(run_obj),
                }
                return idx, final_summary, None
            except Exception as exc:
                return idx, None, exc

        def live_scope_counts(fallback: int) -> tuple[int, int, int, int]:
            with session._lock:
                if not _same_project_target(session, target_project, target_gen, target_pid):
                    return fallback, fallback, 0, 0
                if session.project.get('revision') != rev:
                    return fallback, fallback, 0, 0
                cur_runs = latest_runs(session.project, batch_id)
                live_subs = session.project.get('submissions', ())
                if submission_index is not None:
                    scope_indices = [submission_index]
                else:
                    scope_indices = [
                        idx for idx, s in enumerate(live_subs)
                        if s.get('batch_id') == batch_id and not s.get('excluded')
                    ]
                cur_rem = 0
                legacy_rem = 0
                incomplete_regrade = 0
                for sub_idx in scope_indices:
                    run = cur_runs.get(sub_idx)
                    if run is not None:
                        cur_rem += sum(
                            bool(review_issue(r) or row_incomplete_review_reason(run, r))
                            for r in run.get('results', ())
                        )
                    else:
                        incomplete_regrade += 1
                        old_run = started_old_runs.get(sub_idx) or latest_prior_rev_runs.get(sub_idx)
                        if old_run is not None:
                            legacy_rem += sum(
                                bool(review_issue(r) or row_incomplete_review_reason(old_run, r))
                                for r in old_run.get('results', ())
                            )
                return cur_rem + legacy_rem, cur_rem, legacy_rem, incomplete_regrade

        def _progress_fingerprint() -> tuple:
            with session._lock:
                if not _same_project_target(session, target_project, target_gen, target_pid):
                    return ()
                cur_runs = latest_runs(session.project, batch_id)
                good_reads = sum(
                    1
                    for r_run in cur_runs.values()
                    for row in r_run.get('results', ())
                    if not row.get('model_request_failed')
                )
                done_duals = sum(
                    1
                    for r_run in cur_runs.values()
                    for d_v in (((r_run.get('dual_review') or {}).get('items')) or {}).values()
                    if isinstance(d_v, dict) and d_v.get('state') != 'missing'
                )
                done_precs = sum(
                    1
                    for r_run in cur_runs.values()
                    for p_v in (((r_run.get('precision_review') or {}).get('items')) or {}).values()
                    if isinstance(p_v, dict) and p_v.get('state') != 'missing'
                )
                cache_len = len(session.project.get('response_cache') or {})
                return (len(cur_runs), good_reads, done_duals, done_precs, cache_len)

        if scan_batch:
            return scan_batch.run(session, subs, work_items, process, grader, workers, records_buf,
                                  report, cancel, cache_dirty)
        initial_fp = _progress_fingerprint()
        # A stopped worker may have cached a new reading without finishing its
        # score. Keep the sheet's saved progress even if it wasn't scheduled.
        saved_partial = {
            idx for idx, old, targets in work_items
            if targets and old and _run_has_unfinished_requests(old)
            and any(not r.get('model_request_failed') and not r.get('region_stale')
                    for r in old.get('results', ()))
        }
        report(f'{MODE_LABELS[mode]} · 准备批改 {len(work_items)} 份作业…', 0.02)
        pending_iter = iter(enumerate(work_items, 1))
        pool_size = min(len(work_items), max(1, min(workers, 4 + workers // 8)))
        budget_stopped = False
        stop_detail: str | None = None
        fully_completed = partial = 0
        cur_rem = legacy_rem = incomplete_regrade = 0
        with ThreadPoolExecutor(max_workers=pool_size) as executor:
            active = set()
            while True:
                while (
                    len(active) < pool_size
                    and not cancel.is_set()
                    and not budget_stopped
                    and not request_stopped(grader)
                ):
                    nxt = next(pending_iter, None)
                    if nxt is None:
                        break
                    active.add(executor.submit(process, nxt))
                if not active:
                    break
                finished, active = wait(active, return_when=FIRST_COMPLETED)
                for fut in finished:
                    idx, counts, err = fut.result()
                    if not isinstance(err, SpendingStop):
                        saved_partial.discard(idx)
                    if err is not None:
                        if isinstance(err, SpendingStop):
                            budget_stopped = True
                            stop_detail = str(err)
                        else:
                            failed += 1
                            failures.append(f'{subs[idx]["name"]}：{err}')
                    else:
                        completed += 1
                        if counts.get('partial_run'):
                            partial += 1
                        else:
                            fully_completed += 1
                        attempted += counts.get('attempted', 0)
                        resolved += counts.get('resolved', 0)
                    remaining, cur_rem, legacy_rem, incomplete_regrade = live_scope_counts(remaining)
                    report(
                        f'已处理 {completed}/{len(work_items)} 份（失败 {failed} 份，待复核 {remaining} 题）',
                        (fully_completed + 0.5 * partial + failed) / max(1, len(work_items)),
                    )
        with session._lock:
            if _same_project_target(session, target_project, target_gen, target_pid):
                need_ckpt = bool(cache_dirty['flag'] or records_buf)
                if records_buf:
                    session.project.setdefault('records', []).extend(records_buf)
                    records_buf.clear()
                if need_ckpt:
                    cache_dirty['flag'] = False
                    _checkpoint(session)
        remaining, cur_rem, legacy_rem, incomplete_regrade = live_scope_counts(remaining)
        budget_hit = bool(budget_stopped or request_stopped(grader))
        # Previously saved sheets count toward coverage, not new work. A retry
        # that made no progress must still report an insufficient budget.
        made_progress = (_progress_fingerprint() != initial_fp) or completed > 0
        if budget_hit:
            partial += len(saved_partial)
            completed += len(saved_partial)
        unprocessed = max(0, len(work_items) - completed - failed)
        stop_reason: str | None = None
        if budget_hit and not made_progress:
            stop_reason = 'budget_too_low'
            stop_detail = '当前请求次数或 Token 预算上限过低，不足以完成下一道工序，请在模型中心调高限额后再继续批改。'
        elif budget_hit and (unprocessed > 0 or partial > 0 or cur_rem > 0 or completed < len(work_items)):
            stop_reason = 'budget_reached'
            stop_detail = (
                stop_detail
                or (grader.get('_meter') or {}).get('stop_reason')
                or '达到本次请求次数或 Token 预算上限，已停止新的付费调用。'
            )
        summary_message: str | None = None
        if stop_reason == 'budget_too_low':
            summary_message = '预算上限不足以推进下一道工序，请调高请求或 Token 上限后再继续批改'
        elif unprocessed > 0 or partial > 0:
            parts_msg = []
            if fully_completed > 0 or partial == 0:
                parts_msg.append(f'已完成 {fully_completed} 份')
            if partial > 0:
                parts_msg.append(f'部分完成 {partial} 份（初读已保存）')
            if failed > 0:
                parts_msg.append(f'失败 {failed} 份')
            if unprocessed > 0:
                parts_msg.append(f'剩余 {unprocessed} 份未批改')
            if remaining > 0:
                parts_msg.append(f'待复核 {remaining} 题')
            if stop_reason == 'budget_reached':
                summary_message = '已达预算上限暂停：' + '，'.join(parts_msg) + '，可继续批改'
            else:
                summary_message = '批改未完成：' + '，'.join(parts_msg) + '，请检查模型连接后继续批改'
        elif failed > 0 and completed == 0:
            summary_message = f'批改未完成：失败 {failed} 份，待复核 {remaining} 题'
        estimate = None
        if trial and completed and not failed and not cancel.is_set():
            with session._lock:
                if (_same_project_target(session, target_project, target_gen, target_pid)
                        and session.project.get('revision') == rev and session.project.get('questions') == trial_questions
                        and session.model_profile is trial_profile):
                    estimate = trial_summary(
                        session.project, batch_id, submission_index, trial_run, mode=mode,
                        records=trial_records, meter=grader.get('_meter', {}), token_limit=grader.get('token_stop'),
                        fresh=fully_completed == 1 and work_items[0][1] is None and not budget_hit,
                    )
        summary = {
            'completed': completed,
            'fully_completed': fully_completed,
            'partial': partial,
            'failed': failed,
            'unprocessed': unprocessed,
            'total': len(work_items),
            'attempted': attempted,
            'resolved': resolved,
            'remaining': remaining,
            'current_remaining': cur_rem,
            'legacy_remaining': legacy_rem,
            'incomplete_regrade': incomplete_regrade,
            'stop_reason': stop_reason,
            'stop_detail': stop_detail,
            'summary_message': summary_message,
            'failures': failures,
        }
        if estimate:
            summary['trial'] = {**estimate, 'project_id': target_pid}
        return summary

    return _submit_project_task(session, tasks, 'grade', work)


def scan_thumbnail(raw):
    from io import BytesIO
    from PIL import Image
    with Image.open(BytesIO(raw)) as im:
        im.thumbnail((240,320),Image.Resampling.BILINEAR)
        buf = BytesIO()
        im.convert('RGB').save(buf,format='JPEG',quality=83)
        return buf.getvalue(),'image/jpeg'


def read_extra_media(session, kind: str, a: int, b: int | None = None):
    with session._lock:
        if kind == 'submission':
            subs = session.project.get('submissions', [])
            if not (0 <= a < len(subs)):
                raise FileNotFoundError('找不到对应学生作业。')
            pages = subs[a].get('pages', [])
            page_idx = b or 0
            if not (0 <= page_idx < len(pages)):
                raise FileNotFoundError('找不到学生作业对应页面。')
            entry = pages[page_idx]
        elif kind in ('pending_front', 'pending_back'):
            pending = session.project.get('pending_scan') or {}
            duplex = len(session.project.get('blank', [])) == 2
            cols = pairing_columns(
                pending.get('fronts', []),
                pending.get('backs', []) if duplex else [],
                bool(pending.get('reverse', False)),
            )
            col = cols[1 if kind == 'pending_back' else 0]
            if not (0 <= a < len(col)) or col[a] is None:
                raise FileNotFoundError('找不到待配对扫描页。')
            entry = col[a]
        else:
            raise ValueError('不支持的媒体类型。')
        raw = image_bytes(entry)
        if not raw:
            raise FileNotFoundError('图片数据为空。')
        media_type = 'image/png' if raw.startswith(b'\x89PNG') else 'image/jpeg'
        return raw, media_type
